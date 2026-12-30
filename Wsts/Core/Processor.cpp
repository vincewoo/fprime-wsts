// ======================================================================
// \title  Processor.cpp
// \brief  How long the main loop of flight software takes on the processor of its chip
// ======================================================================
#include <Wsts/Core/Processor.hpp>

#include <algorithm>
#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <new>
#include <numeric>
#include <sstream>
#include <utility>

#include <sys/syscall.h>
#include <unistd.h>

#include <Wsts/Core/Control.hpp>
#include <Wsts/Core/Memory.hpp>

//! The first byte of this executable as it is loaded (the linker's): addresses of the file count from it
extern "C" const char __ehdr_start __attribute__((weak, visibility("hidden")));

namespace Wsts {

namespace {

bool onMainThread() {
    static thread_local const bool is = ::syscall(SYS_gettid) == static_cast<long>(::getpid());
    return is;
}

std::size_t hashed(const void* at) {
    return static_cast<std::size_t>((reinterpret_cast<std::uintptr_t>(at) * 0x9E3779B97F4A7C15ull) >> 40);
}

double percent(std::uint64_t busyNs, std::uint64_t ticks) {
    const double whole = static_cast<double>(ticks) * static_cast<double>(Control::get().tickPeriodNs());
    return whole > 0.0 ? std::min(100.0, 100.0 * static_cast<double>(busyNs) / whole) : 0.0;
}

}  // namespace

std::atomic<bool> Processor::s_active{false};
constexpr std::size_t Processor::BLOCKS;
constexpr std::size_t Processor::MOST_PASSES;
constexpr std::uint32_t Processor::NOT_COUNTED;
constexpr std::uint32_t Processor::SHARED;
constexpr std::uint32_t Processor::MAIN;

Processor& Processor::get() {
    // Never destroyed: destructors of flight objects have steps too
    alignas(Processor) static unsigned char storage[sizeof(Processor)];
    static Processor* processor = new (storage) Processor;
    return *processor;
}

bool Processor::load(const std::string& path, std::error_code& error) {
    const Memory::Outside outside;
    this->reset();
    std::ifstream file(path);
    if (!file) {
        error = std::error_code(errno, std::generic_category());
        return false;
    }
    const auto base = reinterpret_cast<std::uintptr_t>(&__ehdr_start);
    m_owners = {"-", "~", "main"};
    std::string line;
    while (std::getline(file, line)) {
        std::istringstream words(line);
        std::string what;
        words >> what;
        if (what == "f") {
            // f <offset> <owner>: in the order of the addresses. "-" is the simulation, "~" shared code
            std::uintptr_t offset = 0;
            std::string owner;
            words >> std::hex >> offset >> owner;
            const auto found = std::find(m_owners.begin(), m_owners.end(), owner);
            const auto index = static_cast<std::uint32_t>(found - m_owners.begin());
            if (found == m_owners.end()) {
                m_owners.push_back(owner);
            }
            m_functions.push_back(Function{base + offset, index});
        } else if (what == "step_ps") {
            words >> m_stepPs;
        }
    }
    if (m_functions.empty()) {
        error = std::make_error_code(std::errc::invalid_argument);
        return false;
    }
    std::sort(m_functions.begin(), m_functions.end(),
              [](const Function& a, const Function& b) { return a.start < b.start; });
    m_blocks.assign(BLOCKS, Block{nullptr, NOT_COUNTED});
    m_ofPass.assign(m_owners.size(), 0);
    m_longest.assign(m_owners.size(), 0);
    s_active.store(true);
    return true;
}

std::uint32_t Processor::ownerOf(const void* at) const {
    const auto address = reinterpret_cast<std::uintptr_t>(at);
    auto after = std::upper_bound(m_functions.begin(), m_functions.end(), address,
                                  [](std::uintptr_t value, const Function& function) { return value < function.start; });
    return (after == m_functions.begin()) ? NOT_COUNTED : (after - 1)->owner;
}

void Processor::step(const void* at) {
    if (!m_running || !onMainThread()) {
        return;
    }
    for (std::size_t slot = hashed(at) % BLOCKS;; slot = (slot + 1) % BLOCKS) {
        Block& block = m_blocks[slot];
        if (block.at == nullptr) {
            if (m_known >= BLOCKS / 2) {
                m_steps += (this->ownerOf(at) != NOT_COUNTED) ? 1 : 0;  // no room to remember another
                return;
            }
            m_known++;
            block = Block{at, this->ownerOf(at)};
        }
        if (block.at == at) {
            if (block.owner != NOT_COUNTED) {
                m_owner = (block.owner == SHARED) ? m_owner : block.owner;
                m_steps++;
                m_ofPass[m_owner]++;
            }
            return;
        }
    }
}

void Processor::begin(std::uint64_t lateNs) {
    if (m_startTick.load() == 0) {
        m_startTick.store(std::max<std::uint64_t>(1, Control::get().tick()));
    }
    m_baseNs = lateNs;
    m_owner = MAIN;
    m_steps = 0;
    m_idle = false;
    m_began = std::chrono::steady_clock::now();
    m_running = true;
}

std::uint64_t Processor::positionNs() const {
    return m_baseNs + m_steps * m_stepPs / 1000u;
}

void Processor::idle() {
    if (!m_idle) {
        m_idle = true;
        m_idleSteps = m_steps;
    }
}

std::uint64_t Processor::endPass(std::uint64_t extraNs, bool polledOnly) {
    m_running = false;
    if (polledOnly && m_idle) {
        m_steps = m_idleSteps;
    }
    const std::uint64_t spent = m_steps * m_stepPs / 1000u + extraNs;
    m_busyNs += spent;
    m_lastNs.store(spent);
    const std::uint64_t tick = Control::get().tick();
    if (spent >= Control::get().tickPeriodNs()) {
        m_latePasses++;
    }
    const Memory::Outside outside;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        if (spent > m_longestNs.load()) {
            m_longestNs.store(spent);
            m_longestTick.store(tick);
            m_longest = m_ofPass;
        }
        if (m_passes.size() < MOST_PASSES) {
            m_passes.push_back(static_cast<std::uint32_t>(std::min<std::uint64_t>(m_steps, UINT32_MAX)));
        }
    }
    std::fill(m_ofPass.begin(), m_ofPass.end(), 0u);
    return m_baseNs + spent;
}

std::int64_t Processor::aheadNs() const {
    if (!active() || !onMainThread() || !m_running || m_stepPs == 0) {
        return 0;
    }
    const auto position = static_cast<std::int64_t>(this->positionNs());
    const Control& control = Control::get();
    if (control.stepped()) {
        return position;
    }
    // Real time: the host's clock went on since the tick. Flight software's is to be as far as it would be on its chip
    const double rate = std::max(0.001, control.rate());
    const auto host = std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now() - m_began);
    return static_cast<std::int64_t>(static_cast<double>(position) / rate) - host.count();
}

void Processor::tell() {
    if (m_told || m_latePasses.load() == 0) {
        return;
    }
    m_told = true;
    const Memory::Outside outside;
    const auto us = [](std::uint64_t ns) {
        return static_cast<std::uint32_t>(std::min<std::uint64_t>(ns / 1000u, UINT32_MAX));
    };
    Control::get().onLatePass(this->longestPass(), us(m_longestNs.load()), us(Control::get().tickPeriodNs()));
}

Processor::Use Processor::use() const {
    Use use;
    const std::uint64_t tick = Control::get().tick();
    const std::uint64_t start = m_startTick.load();
    std::lock_guard<std::mutex> lock(m_mutex);
    use.loadOfBoot = percent(m_busyNs.load(), (start == 0 || tick < start) ? 0 : tick - start + 1);
    const std::uint64_t since = std::max(m_recentTick, start == 0 ? 0 : start - 1);
    use.load = percent(m_busyNs.load() - m_recentBusyNs, tick > since ? tick - since : 0);
    use.lastNs = m_lastNs.load();
    use.longestNs = m_longestNs.load();
    use.longestTick = m_longestTick.load();
    use.latePasses = m_latePasses.load();
    use.ticksLost = m_ticksLost.load();
    return use;
}

Processor::Use Processor::takeRecent() {
    const Use use = this->use();
    std::lock_guard<std::mutex> lock(m_mutex);
    m_recentBusyNs = m_busyNs.load();
    m_recentTick = Control::get().tick();
    return use;
}

std::string Processor::longestPass() const {
    std::vector<std::uint32_t> steps;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        steps = m_longest;
    }
    const std::uint64_t all = std::accumulate(steps.begin(), steps.end(), std::uint64_t{0});
    std::vector<std::uint32_t> order(steps.size());
    std::iota(order.begin(), order.end(), 0u);
    std::stable_sort(order.begin(), order.end(), [&steps](std::uint32_t a, std::uint32_t b) { return steps[a] > steps[b]; });
    std::string text;
    for (std::size_t at = 0; at < order.size() && at < 5; at++) {
        const std::uint64_t share = (all == 0) ? 0 : (100ull * steps[order[at]] + all / 2) / all;
        if (share > 0) {
            text += (text.empty() ? "" : ", ") + m_owners[order[at]] + " " + std::to_string(share) + "%";
        }
    }
    return text.empty() ? "nothing counted: a fault slows the loop" : text;
}

std::uint64_t Processor::ordinarySteps() const {
    std::vector<std::uint32_t> passes;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        passes = m_passes;
    }
    // Not the first, which has what is done once
    if (passes.size() > 2) {
        passes.erase(passes.begin(), passes.begin() + 2);
    }
    if (passes.empty()) {
        return 0;
    }
    const auto middle = passes.begin() + static_cast<std::ptrdiff_t>(passes.size() / 2);
    std::nth_element(passes.begin(), middle, passes.end());
    return *middle;
}

void Processor::addTo(JsonObj& status) const {
    if (!active() && m_busyNs.load() == 0) {
        return;  // no steps are counted, and no fault has slowed the loop
    }
    const Use now = this->use();
    std::size_t passes = 0;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        passes = m_passes.size();
    }
    status.setReal("cpu.load", now.loadOfBoot).setReal("cpu.longest_us", static_cast<double>(now.longestNs) / 1000.0);
    status.setReal("cpu.last_us", static_cast<double>(now.lastNs) / 1000.0);
    status.setNum("cpu.longest_tick", static_cast<std::int64_t>(now.longestTick)).set("cpu.longest", this->longestPass());
    status.setNum("cpu.late_passes", static_cast<std::int64_t>(now.latePasses));
    status.setNum("cpu.ticks_lost", static_cast<std::int64_t>(now.ticksLost));
    status.setNum("cpu.step_ps", static_cast<std::int64_t>(m_stepPs));
    status.setNum("cpu.ordinary_steps", static_cast<std::int64_t>(this->ordinarySteps()));
    status.setNum("cpu.passes_seen", static_cast<std::int64_t>(passes));
}

void Processor::reset() {
    s_active.store(false);
    m_running = m_idle = m_told = false;
    m_stepPs = m_baseNs = m_steps = m_idleSteps = 0;
    m_functions.clear();
    m_owners.clear();
    m_blocks.clear();
    m_known = 0;
    m_ofPass.clear();
    m_busyNs.store(0);
    m_lastNs.store(0);
    m_longestNs.store(0);
    m_longestTick.store(0);
    m_latePasses.store(0);
    m_ticksLost.store(0);
    m_startTick.store(0);
    std::lock_guard<std::mutex> lock(m_mutex);
    m_longest.clear();
    m_passes.clear();
    m_recentBusyNs = m_recentTick = 0;
}

namespace {

__attribute__((constructor)) void loadProcessorTable() {
    const char* path = std::getenv("WSTS_CPU");
    if (path == nullptr || path[0] == '\0') {
        return;
    }
    std::error_code error;
    if (!Processor::get().load(path, error)) {
        std::fprintf(stderr, "[WSTS] cpu: %s: %s. The main loop takes no time\n", path, error.message().c_str());
    }
}

}  // namespace

}  // namespace Wsts

// What the compiler calls in every basic block (-fsanitize-coverage=trace-pc). This file is compiled without it
// (CMakeLists.txt), but what it takes from headers may be the copy of a file that was compiled with it
extern "C" __attribute__((no_instrument_function)) void __sanitizer_cov_trace_pc() {
    static __thread bool within = false;
    if (within) {
        return;
    }
    within = true;
    if (Wsts::Processor::active()) {
        Wsts::Processor::get().step(__builtin_return_address(0));
    }
    within = false;
}
