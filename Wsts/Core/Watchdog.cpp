// ======================================================================
// \title  Watchdog.cpp
// \brief  A watchdog that resets the simulated computer when flight software does not service it
// ======================================================================
#include <Wsts/Core/Watchdog.hpp>

namespace Wsts {

namespace {

const std::uint64_t NS_PER_MS = 1000000;

}  // namespace

void WatchdogTimer::timeout(std::uint64_t ms, std::uint64_t now) {
    m_timeoutMs = ms;
    m_last = now;  // what has passed under another setting does not count
}

void WatchdogTimer::first(std::uint64_t ms, std::uint64_t now) {
    m_firstMs = ms;
    m_hasFirst = true;
    m_last = now;
}

void WatchdogTimer::start(std::uint64_t now) {
    m_last = now;
    m_serviced = false;
    m_expired = false;
}

void WatchdogTimer::service(std::uint64_t now) {
    m_last = now;
    m_serviced = true;
}

std::uint64_t WatchdogTimer::limitMs() const {
    return m_timeoutMs == 0 ? 0 : (m_serviced || !m_hasFirst) ? m_timeoutMs : m_firstMs;
}

std::uint64_t WatchdogTimer::left(std::uint64_t now) const {
    const std::uint64_t limit = this->limitMs() * NS_PER_MS;
    const std::uint64_t passed = now - m_last;
    return limit > passed ? (limit - passed) / NS_PER_MS : 0;
}

bool WatchdogTimer::expired(std::uint64_t now) {
    const std::uint64_t limit = this->limitMs() * NS_PER_MS;
    if (limit == 0 || m_expired || now - m_last < limit) {
        return false;
    }
    m_expired = true;
    return true;
}

void WatchdogTimer::reset(const std::string& endpoint, std::uint64_t limitMs) {
    if (Control::get().rebootRequested()) {
        return;  // it is going down already, for another reason
    }
    // The first that hung, and how many more: the room for a cause is short (BootPage::CAUSE)
    std::string hung;
    const std::size_t others = Control::get().firstHung(hung);
    Control::get().requestReboot(BootKind::WATCHDOG, "watchdog on " + endpoint + " not serviced for " +
                                                         std::to_string(limitMs) + " ms" +
                                                         (hung.empty() ? "" : ": " + hung + " hangs") +
                                                         (others == 0 ? "" : ", and " + std::to_string(others) + " more"));
}

Watchdog::Watchdog() {
    m_timer.timeout(1000, 0);
}

bool Watchdog::set(const std::string& key, const std::string& value) {
    const std::uint64_t now = Control::get().elapsedNs();
    std::lock_guard<std::mutex> lock(m_mutex);
    if (key == "endpoint") {
        m_endpoint = value;
        return true;
    }
    if (key == "edge") {
        if (value != "any" && value != "rising" && value != "falling") {
            return false;
        }
        m_edge = value == "any" ? Edge::ANY : value == "rising" ? Edge::RISING : Edge::FALLING;
        return true;
    }
    std::uint64_t ms = 0;
    if (!parseUInt(value, ms) || ms > UINT64_MAX / NS_PER_MS) {
        return false;
    }
    if (key == "timeout_ms") {
        m_timer.timeout(ms, now);
    } else if (key == "first_ms") {
        m_timer.first(ms, now);
    } else {
        return false;
    }
    return true;
}

bool Watchdog::get(const std::string& key, std::string& value) {
    const std::uint64_t now = Control::get().elapsedNs();
    std::lock_guard<std::mutex> lock(m_mutex);
    if (key == "timeout_ms") {
        value = std::to_string(m_timer.timeoutMs());
    } else if (key == "left_ms") {
        value = std::to_string(m_timer.left(now));
    } else if (key == "services") {
        value = std::to_string(m_services);
    } else {
        return false;
    }
    return true;
}

void Watchdog::onTick(std::uint64_t tick) {
    (void)tick;
    std::string endpoint;
    std::uint64_t limit = 0;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        if (Bus::get().replay()) {
            m_timer.hold(Control::get().elapsedNs());
            return;
        }
        if (!m_timer.expired(Control::get().elapsedNs())) {
            return;
        }
        endpoint = m_endpoint;
        limit = m_timer.limitMs();
    }
    WatchdogTimer::reset(endpoint, limit);
}

void Watchdog::onWrite(bool level) {
    std::lock_guard<std::mutex> lock(m_mutex);
    const bool changed = level != m_level;
    m_level = level;
    if (changed && (m_edge == Edge::ANY || (m_edge == Edge::RISING) == level)) {
        m_timer.service(Control::get().elapsedNs());
        m_services++;
    }
}

bool Watchdog::watches() {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_timer.limitMs() > 0;
}

bool Watchdog::save(JsonObj& state) {
    std::lock_guard<std::mutex> lock(m_mutex);
    state.setNum("services", static_cast<std::int64_t>(m_services));
    return true;
}

void Watchdog::restore(const JsonObj& state) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_services = state.unum("services");
}

void Watchdog::onBoot(BootKind kind) {
    (void)kind;
    std::lock_guard<std::mutex> lock(m_mutex);
    m_timer.start(Control::get().elapsedNs());
}

void Watchdog::onPower(bool on) {
    if (on) {
        this->onBoot(BootKind::POWER_CYCLE);  // its time begins again
    }
}

}  // namespace Wsts
