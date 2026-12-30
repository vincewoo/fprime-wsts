// ======================================================================
// \title  Memory.cpp
// \brief  How much of a microcontroller's memory a run takes
// ======================================================================
#include <Wsts/Core/Memory.hpp>

#include <algorithm>
#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <map>
#include <new>
#include <sstream>
#include <system_error>
#include <utility>

#include <sys/syscall.h>
#include <unistd.h>

#include <Wsts/Core/Control.hpp>

//! The first byte of this executable as it is loaded (the linker's): addresses of the table count from it
extern "C" const char __ehdr_start __attribute__((weak, visibility("hidden")));

namespace Wsts {

namespace {

//! Whether this is the thread main() runs on. Asked once per thread
bool onMainThread() {
    static thread_local const bool is = ::syscall(SYS_gettid) == static_cast<long>(::getpid());
    return is;
}

//! Toolkit code runs, or the bookkeeping here does: neither takes the chip's heap
thread_local unsigned t_outside = 0;

std::size_t hashed(const void* function) {
    const auto value = reinterpret_cast<std::uintptr_t>(function);
    return static_cast<std::size_t>((value >> 2) * 0x9E3779B1u);
}

//! A block of newlib's malloc on a 32-bit target: four bytes in front, in steps of eight, sixteen at least
std::uint32_t blockSize(std::size_t size) {
    return static_cast<std::uint32_t>(std::max<std::size_t>(16, (size + 4 + 7) & ~static_cast<std::size_t>(7)));
}

//! What a line of the event may take (Wsts.SimControl), kept from its end: the deepest calls
std::string lastOf(const std::string& path, std::size_t most) {
    return path.size() <= most ? path : "..." + path.substr(path.size() - most + 3);
}

//! "Svc::ComStub::dataIn_handler" and "Svc::ComStubComponentBase::..." are of "ComStub"; "main" is itself
std::string componentOf(const std::string& function) {
    static const std::string base = "ComponentBase";
    const std::size_t end = function.rfind("::");
    if (end == std::string::npos) {
        return function;
    }
    const std::size_t start = function.rfind("::", end - 1);
    std::string name = (start == std::string::npos || end == 0) ? function.substr(0, end)
                                                                : function.substr(start + 2, end - start - 2);
    if (name.size() > base.size() && name.compare(name.size() - base.size(), base.size(), base) == 0) {
        name.resize(name.size() - base.size());
    }
    return name;
}

}  // namespace

std::atomic<bool> Memory::s_active{false};
constexpr int Memory::EXIT_CODE;
constexpr std::size_t Memory::MOST_STEPS;

Memory& Memory::get() {
    // Never destroyed: destructors of flight objects are functions too. Not from the heap, whose calls come here
    alignas(Memory) static unsigned char storage[sizeof(Memory)];
    static Memory* memory = new (storage) Memory;
    return *memory;
}

Memory::Outside::Outside() {
    t_outside++;
}

Memory::Outside::~Outside() {
    t_outside--;
}

bool Memory::load(const std::string& path, std::error_code& error) {
    const Outside outside;
    this->reset();
    std::ifstream file(path);
    if (!file) {
        error = std::error_code(errno, std::generic_category());
        return false;
    }
    const auto base = reinterpret_cast<std::uintptr_t>(&__ehdr_start);
    std::vector<Entry> entries;
    std::string line;
    while (std::getline(file, line)) {
        std::istringstream words(line);
        std::string what;
        words >> what;
        if (what == "f") {
            std::uintptr_t offset = 0;
            Entry entry;
            words >> std::hex >> offset >> std::dec >> entry.frame >> entry.extra >> entry.flags;
            std::string name;
            std::getline(words >> std::ws, name);
            entry.function = reinterpret_cast<const void*>(base + offset);
            entry.name = static_cast<std::uint32_t>(m_names.size());
            m_names.push_back(name);
            entries.push_back(entry);
        } else if (what == "overflow") {
            words >> what;
            m_overflow = (what == "report") ? Overflow::REPORT : (what == "reset") ? Overflow::RESET : Overflow::STOP;
        } else if (!what.empty() && what[0] != '#') {
            std::int64_t value = 0;
            words >> value;
            const auto number = static_cast<std::uint32_t>(value);
            if (what == "budget") {
                m_left = value;
            } else if (what == "start") {
                m_start = number;
            } else if (what == "interrupts") {
                m_interrupts = number;
            } else if (what == "ram") {
                m_ram = number;
            } else if (what == "static") {
                m_static = number;
            } else if (what == "warn") {
                m_warnBelow = number;
            } else if (what == "heap") {
                m_countsHeap = value != 0;
            }
        }
    }
    if (entries.empty() || m_left <= 0) {
        error = std::make_error_code(std::errc::invalid_argument);
        return false;
    }
    std::size_t size = 16;
    while (size < entries.size() * 2) {
        size *= 2;
    }
    m_table.assign(size, Entry());
    for (const Entry& entry : entries) {
        std::size_t at = hashed(entry.function) & (size - 1);
        while (m_table[at].function != nullptr && m_table[at].function != entry.function) {
            at = (at + 1) & (size - 1);
        }
        if (m_table[at].function == nullptr || entry.frame > m_table[at].frame) {
            m_table[at] = entry;  // two names of one function: the one that says more
        }
    }
    m_steps.reserve(MOST_STEPS);
    m_deepest.reserve(MOST_STEPS);
    s_active.store(true);
    return true;
}

const Memory::Entry* Memory::find(const void* function) const {
    for (std::size_t at = hashed(function) & (m_table.size() - 1);; at = (at + 1) & (m_table.size() - 1)) {
        const Entry& entry = m_table[at];
        if (entry.function == function) {
            return &entry;
        }
        if (entry.function == nullptr) {
            return nullptr;
        }
    }
}

void Memory::enter(const void* function) {
    if (!active() || !onMainThread()) {
        return;
    }
    const Entry* entry = this->find(function);
    if (!m_counting) {
        if (entry == nullptr || (entry->flags & MAIN) == 0) {
            return;  // constructors of static objects: main() has not begun
        }
        m_counting = true;
    }
    if (m_steps.size() >= MOST_STEPS) {
        m_beyond++;
        return;
    }
    const std::uint32_t above = m_steps.empty() ? m_start : m_steps.back().depth;
    const std::uint32_t depth = above + ((entry != nullptr) ? entry->frame : 0u);
    m_steps.push_back(Step{function, entry, depth});
    if (entry != nullptr && (entry->frame | entry->extra) != 0) {
        this->check(depth + entry->extra);
    }
}

void Memory::leave(const void* function) {
    if (!m_counting || !onMainThread()) {
        return;
    }
    if (m_beyond > 0) {
        m_beyond--;
        return;
    }
    // Functions that ended without saying so (longjmp) end with the one that called them
    for (std::size_t at = m_steps.size(); at > 0; at--) {
        if (m_steps[at - 1].function == function) {
            m_steps.resize(at - 1, Step{nullptr, nullptr, 0});
            break;
        }
    }
    if (m_steps.empty()) {
        m_counting = false;  // main() is done: destructors, which a microcontroller never comes to
    }
}

void Memory::check(std::uint32_t stack) {
    if (stack > m_stack.load(std::memory_order_relaxed)) {
        m_stack.store(stack, std::memory_order_relaxed);
    }
    const std::int64_t used = static_cast<std::int64_t>(stack) + m_heap.load(std::memory_order_relaxed) + m_interrupts;
    if (used > m_recentUsed.load(std::memory_order_relaxed)) {
        m_recentUsed.store(used, std::memory_order_relaxed);
    }
    if (used <= m_mostUsed.load(std::memory_order_relaxed)) {
        return;
    }
    const Outside outside;
    m_mostUsed.store(used, std::memory_order_relaxed);
    m_deepestTick.store(Control::get().tick(), std::memory_order_relaxed);
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        m_deepest.clear();
        for (const Step& step : m_steps) {
            if (step.entry != nullptr && (step.entry->frame | step.entry->extra) != 0) {
                m_deepest.push_back(step.entry);
            }
        }
    }
    const std::int64_t left = m_left - used;
    if (left < static_cast<std::int64_t>(m_warnBelow) && !m_warned) {
        m_warned = true;
        m_tellLow.store(true);
    }
    if (left >= 0 || m_overflowed) {
        return;
    }
    m_overflowed = true;
    if (m_overflow == Overflow::REPORT) {
        m_tellOverflow.store(true);
        return;
    }
    const std::string where = this->calls();
    // `fprime-wsts run` reads this line (runner.py)
    std::fprintf(stderr, "[WSTS] memory: overflow at tick %llu: %lld of %lld bytes, %lld too many. Calls: %s. In full: %s\n",
                 static_cast<unsigned long long>(m_deepestTick.load()), static_cast<long long>(used),
                 static_cast<long long>(m_left), static_cast<long long>(-left), where.c_str(),
                 this->path().c_str());
    if (m_handler) {
        m_handler(m_overflow, where);
    } else if (m_overflow == Overflow::RESET) {
        Control::get().rebootNow(BootKind::RESET, "out of memory");
    } else {
        Control::get().endNow(EXIT_CODE);
    }
}

void Memory::taken(const void* memory, std::size_t size) {
    if (memory == nullptr || t_outside > 0 || !m_counting || !this->countsHeap() || !onMainThread()) {
        return;
    }
    // Whose it is: that of the last function that is known to be flight software's or the simulation's. One that the
    // chip's compiler has merged into its caller is as its caller
    std::uint32_t whose = 0;
    for (std::size_t at = m_steps.size(); at > 0 && whose == 0; at--) {
        whose = (m_steps[at - 1].entry != nullptr) ? m_steps[at - 1].entry->flags : 0;
    }
    if ((whose & FLIGHT) == 0) {
        return;
    }
    const Outside outside;
    const std::uint32_t block = blockSize(size);
    m_blocks[memory] = block;
    m_heapNow += block;
    if (m_heapNow > m_heap.load(std::memory_order_relaxed)) {
        m_heap.store(m_heapNow, std::memory_order_relaxed);
        this->check(m_steps.empty() ? 0 : m_steps.back().depth);
    }
}

void Memory::released(const void* memory) {
    if (memory == nullptr || t_outside > 0 || !this->countsHeap() || !onMainThread()) {
        return;
    }
    const Outside outside;
    const auto found = m_blocks.find(memory);
    if (found != m_blocks.end()) {
        m_heapNow -= found->second;
        (void)m_blocks.erase(found);
    }
}

void Memory::tell() {
    const auto bytes = [](std::int64_t value) { return static_cast<std::uint32_t>(std::max<std::int64_t>(0, value)); };
    if (m_tellLow.exchange(false)) {
        Control::get().onMemory(false, lastOf(this->calls(), 160), bytes(this->use().leastFree), bytes(m_left));
    }
    if (m_tellOverflow.exchange(false)) {
        Control::get().onMemory(true, lastOf(this->calls(), 160), bytes(-this->use().leastFree), bytes(m_left));
    }
}

Memory::Use Memory::use() const {
    Use use;
    use.left = m_left;
    use.leastFree = m_left - m_mostUsed.load();
    use.free = m_left - m_recentUsed.load();
    use.stack = m_stack.load();
    use.heap = m_heap.load();
    use.interrupts = m_interrupts;
    return use;
}

Memory::Use Memory::takeRecent() {
    Use use = this->use();
    const std::int64_t recent = m_recentUsed.exchange(0);
    // Nothing was entered since: what never goes away
    use.free = m_left - std::max<std::int64_t>(recent, static_cast<std::int64_t>(use.heap) + m_interrupts);
    return use;
}

std::vector<const Memory::Entry*> Memory::deepest() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_deepest;
}

std::string Memory::path() const {
    const std::vector<const Entry*> steps = this->deepest();
    std::string text;
    for (std::size_t at = 0; at < steps.size(); at++) {
        const Entry& entry = *steps[at];
        text += (text.empty() ? "" : " > ") + m_names[entry.name] + " (" + std::to_string(entry.frame);
        if (at + 1 == steps.size() && entry.extra > 0) {
            text += " and " + std::to_string(entry.extra) + " below";
        }
        text += ")";
    }
    return text;
}

std::string Memory::calls() const {
    std::vector<std::pair<std::string, std::uint32_t>> parts;
    const std::vector<const Entry*> steps = this->deepest();
    for (std::size_t at = 0; at < steps.size(); at++) {
        const Entry& entry = *steps[at];
        const std::uint32_t bytes = entry.frame + ((at + 1 == steps.size()) ? entry.extra : 0);
        // What a component calls that is none counts as its own
        if (parts.empty() || (entry.flags & (COMPONENT | MAIN)) != 0) {
            const std::string of = componentOf(m_names[entry.name]);
            if (parts.empty() || parts.back().first != of) {
                parts.emplace_back(of, 0);
            }
        }
        parts.back().second += bytes;
    }
    std::string text;
    for (const auto& part : parts) {
        text += (text.empty() ? "" : " > ") + part.first + " " + std::to_string(part.second);
    }
    return text;
}

void Memory::setQueues(std::function<std::vector<QueueUse>()> queues) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_queues = std::move(queues);
}

void Memory::ignoreQueue(const void* at, std::size_t size) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_ignored.emplace_back(at, size);
}

void Memory::addTo(JsonObj& status) const {
    if (!active()) {
        return;
    }
    const Use now = this->use();
    status.setNum("memory.ram", m_ram).setNum("memory.static", m_static).setNum("memory.left", now.left);
    status.setNum("memory.least_free", now.leastFree).setNum("memory.stack", now.stack);
    status.setNum("memory.interrupts", now.interrupts).setBool("memory.counts_heap", m_countsHeap);
    if (m_countsHeap) {
        status.setNum("memory.heap", now.heap);
    }
    status.setNum("memory.tick", static_cast<std::int64_t>(m_deepestTick.load())).set("memory.path", this->path());
    status.set("memory.calls", this->calls());
    std::function<std::vector<QueueUse>()> queues;
    std::vector<std::pair<const void*, std::size_t>> ignored;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        queues = m_queues;
        ignored = m_ignored;
    }
    if (queues) {
        std::map<std::string, unsigned> named;  // a build without object names calls them all the same
        for (const QueueUse& queue : queues()) {
            const char* at = static_cast<const char*>(queue.at);
            if (std::any_of(ignored.begin(), ignored.end(), [at](const std::pair<const void*, std::size_t>& own) {
                    return at >= static_cast<const char*>(own.first) &&
                           at < static_cast<const char*>(own.first) + own.second;
                })) {
                continue;
            }
            const unsigned number = ++named[queue.name];
            const std::string prefix =
                "memory.queue." + queue.name + ((number > 1) ? "#" + std::to_string(number) : "") + ".";
            status.setNum(prefix + "depth", static_cast<std::int64_t>(queue.depth));
            status.setNum(prefix + "most", static_cast<std::int64_t>(queue.most));
        }
    }
}

void Memory::setOverflowHandler(std::function<void(Overflow, const std::string&)> handler) {
    m_handler = std::move(handler);
}

void Memory::reset() {
    s_active.store(false);
    m_countsHeap = m_counting = m_warned = m_overflowed = false;
    m_table.clear();
    m_names.clear();
    m_steps.clear();
    m_blocks.clear();
    m_beyond = 0;
    m_left = 0;
    m_start = m_interrupts = m_ram = m_static = m_warnBelow = m_heapNow = 0;
    m_overflow = Overflow::STOP;
    m_stack.store(0);
    m_heap.store(0);
    m_mostUsed.store(0);
    m_recentUsed.store(0);
    m_deepestTick.store(0);
    m_tellLow.store(false);
    m_tellOverflow.store(false);
    std::lock_guard<std::mutex> lock(m_mutex);
    m_deepest.clear();
}

namespace {

//! Before main(), whose own frame counts too: the runtime starts only in the middle of it
__attribute__((constructor)) void loadMemoryTable() {
    const char* path = std::getenv("WSTS_MEMORY");
    if (path == nullptr || path[0] == '\0') {
        return;
    }
    std::error_code error;
    if (!Memory::get().load(path, error)) {
        std::fprintf(stderr, "[WSTS] memory: %s: %s. Nothing is measured\n", path, error.message().c_str());
    }
}

}  // namespace

}  // namespace Wsts

// What the compiler calls as a function is entered and left (-finstrument-functions). The C library has the same
// names, which do nothing: these come first in the link
extern "C" {
__attribute__((no_instrument_function)) void __cyg_profile_func_enter(void* function, void* /*caller*/) {
    if (Wsts::Memory::active()) {
        Wsts::Memory::get().enter(function);
    }
}
__attribute__((no_instrument_function)) void __cyg_profile_func_exit(void* function, void* /*caller*/) {
    if (Wsts::Memory::active()) {
        Wsts::Memory::get().leave(function);
    }
}
}
