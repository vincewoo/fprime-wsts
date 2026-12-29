// ======================================================================
// \title  Boot.cpp
// \brief  What a computer's next boot needs to know about this one
// ======================================================================
#include <Wsts/Core/Boot.hpp>

#include <fcntl.h>
#include <sys/mman.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <cstring>
#include <fstream>
#include <utility>

namespace Wsts {

namespace {

const std::size_t SPARE_LINES = 1000;  //!< written for nothing before the file of what is kept is rewritten

void copyPage(const BootPage& from, BootPage& to) {
    to.magic.store(from.magic.load());
    to.tick.store(from.tick.load());
    to.periodNs.store(from.periodNs.load());
    to.stepUntil.store(from.stepUntil.load());
    to.paused.store(from.paused.load());
    to.stepped.store(from.stepped.load());
    to.lockstep.store(from.lockstep.load());
    to.rateMicro.store(from.rateMicro.load());
    to.steppedRateMicro.store(from.steppedRateMicro.load());
    to.clockOffsetNs.store(from.clockOffsetNs.load());
    to.scenarioRunning.store(from.scenarioRunning.load());
    to.scenarioStartTick.store(from.scenarioStartTick.load());
    to.scenarioNext.store(from.scenarioNext.load());
    to.scenarioResponses.store(from.scenarioResponses.load());
    to.rebootKind.store(from.rebootKind.load());
    (void)std::memcpy(to.scenarioPath, from.scenarioPath, BootPage::PATH);
    to.scenarioPath[BootPage::PATH - 1] = '\0';
    (void)std::memcpy(to.rebootCause, from.rebootCause, BootPage::CAUSE);
    to.rebootCause[BootPage::CAUSE - 1] = '\0';
}

//! In a line of the devices' file, beside what the model saved
const char* const MODEL_KEY = "@model";
const char* const BOOT_KEY = "@boot";

}  // namespace

const char* bootKindName(BootKind kind) {
    static const char* const NAMES[] = {"power on", "power cycle", "reset", "watchdog", "software", "crash"};
    const auto index = static_cast<std::size_t>(kind);
    return index < sizeof(NAMES) / sizeof(NAMES[0]) ? NAMES[index] : "unknown";
}

BootPage Boot::s_none{};
constexpr std::size_t BootPage::PATH;
constexpr std::size_t BootPage::CAUSE;
constexpr std::uint64_t Boot::MAGIC;
constexpr int Boot::EXIT_CODE;

Boot& Boot::get() {
    // Never destroyed, as Control: written to until the process is gone
    static Boot* boot = new Boot;
    return *boot;
}

bool Boot::open(const std::string& path, std::uint64_t number, const std::string& cause) {
    static_assert(sizeof(BootPage) == 15 * 8 + BootPage::PATH + BootPage::CAUSE, "fprime_wsts/boots.py reads this layout");
    const int fd = ::open(path.c_str(), O_RDWR | O_CREAT | O_CLOEXEC, 0644);
    void* memory = MAP_FAILED;
    if (fd >= 0 && ::ftruncate(fd, static_cast<off_t>(sizeof(BootPage))) == 0) {
        memory = ::mmap(nullptr, sizeof(BootPage), PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    }
    const int failed = errno;
    if (fd >= 0) {
        (void)::close(fd);
    }
    if (memory == MAP_FAILED) {
        std::fprintf(stderr, "[WSTS] %s: %s: the simulation cannot be rebooted\n", path.c_str(), std::strerror(failed));
        return false;
    }
    m_page = static_cast<BootPage*>(memory);
    m_supervised = true;
    m_path = path;
    m_number = std::max<std::uint64_t>(1, number);
    m_cause = cause;
    const bool later = m_number > 1 && m_page->magic.load() == MAGIC;
    if (later) {
        copyPage(*m_page, m_before);
        const std::uint64_t asked = m_before.rebootKind.load();
        m_kind = asked == 0 ? BootKind::CRASH : static_cast<BootKind>(asked);
    }
    BootPage fresh{};
    copyPage(fresh, *m_page);
    m_page->magic.store(MAGIC);
    std::lock_guard<std::mutex> lock(m_mutex);
    m_keptPath = path + ".kept";
    m_devicesPath = path + ".devices";
    if (later) {
        this->load();
        this->loadDevices();
    }
    (void)::unlink(m_devicesPath.c_str());  // once only: should this boot leave none, there is none
    this->rewrite();
    return true;
}

void Boot::load() {
    std::ifstream file(m_keptPath);
    std::string line;
    while (std::getline(file, line)) {
        JsonObj entry;
        std::string error;
        if (!entry.parse(line, error)) {
            continue;  // cut off as the last boot ended
        }
        const std::string key = entry.str("kept");
        if (entry.has("op")) {
            m_kept[key] = Kept{m_order++, line};
        } else {
            (void)m_kept.erase(key);
        }
    }
}

void Boot::loadDevices() {
    std::ifstream file(m_devicesPath);
    std::string line;
    while (std::getline(file, line)) {
        JsonObj entry;
        std::string error;
        if (!entry.parse(line, error)) {
            continue;  // cut off: that device was being saved when the process ended
        }
        if (entry.has(BOOT_KEY)) {
            m_devicesSaved = entry.unum(BOOT_KEY) + 1 == m_number;
        } else if (m_devicesSaved) {
            const std::string model = entry.str(MODEL_KEY);
            entry.remove(MODEL_KEY);
            m_devices[model] = entry;
        }
    }
}

void Boot::saveDevices() {
    if (!m_supervised || m_devicesFile != nullptr) {
        return;
    }
    m_devicesFile = std::fopen(m_devicesPath.c_str(), "w");
    if (m_devicesFile != nullptr) {
        JsonObj entry;
        entry.setNum(BOOT_KEY, static_cast<std::int64_t>(m_number));
        (void)std::fprintf(m_devicesFile, "%s\n", entry.dump().c_str());
        (void)std::fflush(m_devicesFile);
    }
}

void Boot::saveDevice(const std::string& model, const JsonObj& state) {
    if (m_devicesFile != nullptr) {
        JsonObj entry = state;
        // Each is there from here on, should the next one never come
        (void)std::fprintf(m_devicesFile, "%s\n", entry.set(MODEL_KEY, model).dump().c_str());
        (void)std::fflush(m_devicesFile);
    }
}

void Boot::rewrite() {
    if (m_keptFile != nullptr) {
        (void)std::fclose(m_keptFile);
        m_keptFile = nullptr;
    }
    // Whole or not at all: the process may end at any moment
    const std::string next = m_keptPath + ".new";
    std::FILE* file = std::fopen(next.c_str(), "w");
    if (file == nullptr) {
        return;
    }
    std::vector<const Kept*> ordered;
    for (const auto& entry : m_kept) {
        ordered.push_back(&entry.second);
    }
    std::sort(ordered.begin(), ordered.end(), [](const Kept* a, const Kept* b) { return a->order < b->order; });
    for (const Kept* kept : ordered) {
        (void)std::fprintf(file, "%s\n", kept->line.c_str());
    }
    (void)std::fclose(file);
    (void)std::rename(next.c_str(), m_keptPath.c_str());
    m_keptFile = std::fopen(m_keptPath.c_str(), "a");
    m_lines = 0;
}

void Boot::append(const std::string& line) {
    if (m_lines++ > SPARE_LINES + 2 * m_kept.size()) {
        this->rewrite();  // it holds this one already
        return;
    }
    if (m_keptFile != nullptr) {
        (void)std::fprintf(m_keptFile, "%s\n", line.c_str());
        (void)std::fflush(m_keptFile);
    }
}

void Boot::keep(const std::string& key, const JsonObj& action) {
    if (!m_supervised) {
        return;
    }
    JsonObj entry = action;
    const std::string line = entry.set("kept", key).dump();
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto found = m_kept.find(key);
    if (found != m_kept.end() && found->second.line == line) {
        return;
    }
    m_kept[key] = Kept{m_order++, line};
    this->append(line);
}

void Boot::drop(const std::string& key) {
    if (!m_supervised) {
        return;
    }
    std::lock_guard<std::mutex> lock(m_mutex);
    if (m_kept.erase(key) > 0) {
        JsonObj entry;
        this->append(entry.set("kept", key).dump());
    }
}

std::vector<JsonObj> Boot::takeKept() {
    std::lock_guard<std::mutex> lock(m_mutex);
    std::vector<const Kept*> ordered;
    for (const auto& entry : m_kept) {
        ordered.push_back(&entry.second);
    }
    std::sort(ordered.begin(), ordered.end(), [](const Kept* a, const Kept* b) { return a->order < b->order; });
    std::vector<JsonObj> actions;
    for (const Kept* kept : ordered) {
        JsonObj entry;
        std::string error;
        if (!entry.parse(kept->line, error)) {
            continue;
        }
        actions.push_back(entry);
    }
    // Not from the file: should this boot end before all of them are applied, the next one still finds them
    m_kept.clear();
    return actions;
}

void Boot::settleKept() {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (m_supervised) {
        this->rewrite();
    }
}

void Boot::scenarioPath(const std::string& path) {
    if (path.size() >= BootPage::PATH) {
        m_page->scenarioPath[0] = '\0';  // the next boot goes on without it, and says so
        return;
    }
    (void)std::memcpy(m_page->scenarioPath, path.c_str(), path.size() + 1);
}

void Boot::rebootCause(const std::string& cause) {
    const std::string text = cause.substr(0, BootPage::CAUSE - 1);
    (void)std::memcpy(m_page->rebootCause, text.c_str(), text.size() + 1);
}

void Boot::reset() {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (m_page != &s_none) {
        (void)::munmap(m_page, sizeof(BootPage));
        m_page = &s_none;
    }
    BootPage fresh{};
    copyPage(fresh, s_none);
    copyPage(fresh, m_before);
    if (m_keptFile != nullptr) {
        (void)std::fclose(m_keptFile);
        m_keptFile = nullptr;
    }
    if (m_devicesFile != nullptr) {
        (void)std::fclose(m_devicesFile);
        m_devicesFile = nullptr;
    }
    m_devicesSaved = false;
    m_devices.clear();
    m_kind = BootKind::POWER_ON;
    m_kept.clear();
    m_order = 0;
    m_lines = 0;
    m_number = 1;
    m_cause.clear();
    m_path.clear();
    m_supervised = false;
}

}  // namespace Wsts
