// ======================================================================
// \title  LinkTiming.cpp
// \brief  When what a link carries is on the wire, and when it has arrived
// ======================================================================
#include <Wsts/Core/LinkTiming.hpp>

#include <poll.h>
#include <sys/syscall.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <utility>

#include <Wsts/Core/Activity.hpp>
#include <Wsts/Core/Control.hpp>
#include <Wsts/Core/Json.hpp>

namespace Wsts {

namespace {

const std::uint64_t NS = 1000000000ull;
const std::uint64_t MAX_BAUD = 1000000000000ull;        //!< 1 Tbit/s
const double MAX_LATENCY_MS = 24.0 * 3600.0 * 1000.0;   //!< a day

//! Time `bits` take at `baud`, rounded up
std::uint64_t timeOnLine(std::uint64_t bits, std::uint64_t baud) {
    // Whole seconds apart, so that a long message does not overflow
    return (bits / baud) * NS + ((bits % baud) * NS + baud - 1) / baud;
}

//! Simulated nanoseconds as nanoseconds of the host's clock, at the rate the simulation runs at
std::uint64_t onHost(std::uint64_t ns) {
    return static_cast<std::uint64_t>(static_cast<double>(ns) / std::max(0.001, Control::get().rate()));
}

}  // namespace

std::uint64_t hostMonotonicNs() {
    struct timespec now = {0, 0};
    (void)::syscall(SYS_clock_gettime, CLOCK_MONOTONIC, &now);
    return static_cast<std::uint64_t>(now.tv_sec) * NS + static_cast<std::uint64_t>(now.tv_nsec);
}

int waitReadable(int fd, std::chrono::nanoseconds longest) {
    const auto ns = std::max<std::int64_t>(0, longest.count());
    struct timespec timeout;
    timeout.tv_sec = static_cast<time_t>(ns / static_cast<std::int64_t>(NS));
    timeout.tv_nsec = static_cast<long>(ns % static_cast<std::int64_t>(NS));
    pollfd waiting{fd, POLLIN, 0};
    return ::ppoll(&waiting, 1, &timeout, nullptr);
}

// ----------------------------------------------------------------------
// LinkHeader
// ----------------------------------------------------------------------

void LinkHeader::encode(std::uint32_t size, const LinkStamp& stamp, std::uint8_t (&out)[SIZE]) {
    std::size_t at = 0;
    const auto put = [&out, &at](std::uint64_t value, std::size_t bytes) {
        for (std::size_t i = 0; i < bytes; i++) {
            out[at++] = static_cast<std::uint8_t>(value >> (8 * i));
        }
    };
    put(size, 4);
    for (const std::uint64_t value : {stamp.timeNs, stamp.startNs, stamp.durationNs, stamp.hostNs, stamp.hostStartNs,
                                      stamp.hostDurationNs}) {
        put(value, 8);
    }
}

void LinkHeader::decode(const std::uint8_t* in, std::uint32_t& size, LinkStamp& stamp) {
    const auto take = [&in](std::size_t bytes) {
        std::uint64_t value = 0;
        for (std::size_t i = 0; i < bytes; i++) {
            value |= static_cast<std::uint64_t>(*in++) << (8 * i);
        }
        return value;
    };
    size = static_cast<std::uint32_t>(take(4));
    for (std::uint64_t* value : {&stamp.timeNs, &stamp.startNs, &stamp.durationNs, &stamp.hostNs, &stamp.hostStartNs,
                                 &stamp.hostDurationNs}) {
        *value = take(8);
    }
}

// ----------------------------------------------------------------------
// LinkTimer
// ----------------------------------------------------------------------

bool LinkTimer::isKey(const std::string& key) {
    return key == "baud" || key == "bits_per_byte" || key == "latency_ms" || key == "tx_buffer";
}

bool LinkTimer::set(const std::string& key, const std::string& value) {
    std::lock_guard<std::mutex> lock(m_mutex);
    std::uint64_t number = 0;
    if (key == "latency_ms") {
        char* end = nullptr;
        const double ms = std::strtod(value.c_str(), &end);
        if (value.empty() || *end != '\0' || !std::isfinite(ms) || ms < 0.0 || ms > MAX_LATENCY_MS) {
            return false;
        }
        m_latencyNs = static_cast<std::uint64_t>(std::llround(ms * 1e6));
    } else if (!parseUInt(value, number)) {
        return false;
    } else if (key == "baud" && number <= MAX_BAUD) {
        m_baud = number;
    } else if (key == "bits_per_byte" && number >= 1 && number <= 64) {
        m_bitsPerByte = number;
    } else if (key == "tx_buffer") {
        m_buffer = number;
    } else {
        return false;
    }
    m_timed = true;
    return true;
}

bool LinkTimer::get(const std::string& key, std::string& value) const {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (key == "baud") {
        value = std::to_string(m_baud);
    } else if (key == "bits_per_byte") {
        value = std::to_string(m_bitsPerByte);
    } else if (key == "latency_ms") {
        char text[32];
        (void)std::snprintf(text, sizeof(text), "%.10g", static_cast<double>(m_latencyNs) / 1e6);
        value = text;
    } else if (key == "tx_buffer") {
        value = std::to_string(m_buffer);
    } else {
        return false;
    }
    return true;
}

bool LinkTimer::timed() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_timed;
}

std::uint64_t LinkTimer::remaining(bool simulated) const {
    if (simulated) {
        const std::uint64_t now = Control::get().sendInstantNs();
        return m_freeNs > now ? m_freeNs - now : 0;
    }
    const std::uint64_t now = hostMonotonicNs();
    return m_hostFreeNs > now ? static_cast<std::uint64_t>(static_cast<double>(m_hostFreeNs - now) *
                                                           std::max(0.001, Control::get().rate()))
                              : 0;
}

bool LinkTimer::plan(std::size_t bytes, LinkStamp& stamp) {
    Control& control = Control::get();
    const bool simulated = control.lockstep();
    std::lock_guard<std::mutex> lock(m_mutex);
    stamp = LinkStamp();
    stamp.timeNs = stamp.startNs = control.sendTimeNs();
    if (!m_timed) {
        return true;
    }
    const std::uint64_t wait = this->remaining(simulated);
    if (wait > 0 && m_baud > 0) {
        const std::uint64_t perByte = std::max<std::uint64_t>(1, timeOnLine(m_bitsPerByte, m_baud));
        if (wait / perByte + bytes > m_buffer) {
            m_lost++;
            return false;
        }
    }
    const std::uint64_t duration =
        m_baud == 0 ? 0 : timeOnLine(static_cast<std::uint64_t>(bytes) * m_bitsPerByte, m_baud);
    m_onLineNs += duration;
    m_longestWaitNs = std::max(m_longestWaitNs, wait);
    if (simulated) {
        stamp.startNs = std::max(control.sendInstantNs(), m_freeNs);
        stamp.durationNs = duration;
        m_freeNs = stamp.startNs + duration;
        // A latency made shorter does not let a message overtake those before it
        stamp.timeNs = m_arrivedNs = std::max(m_arrivedNs, m_freeNs + m_latencyNs);
        m_hostFreeNs = m_hostArrivedNs = 0;
    } else {
        stamp.hostStartNs = std::max(hostMonotonicNs(), m_hostFreeNs);
        stamp.hostDurationNs = onHost(duration);
        m_hostFreeNs = stamp.hostStartNs + stamp.hostDurationNs;
        stamp.hostNs = m_hostArrivedNs = std::max(m_hostArrivedNs, m_hostFreeNs + onHost(m_latencyNs));
        m_freeNs = m_arrivedNs = 0;
    }
    return true;
}

LinkUse LinkTimer::use() const {
    const bool simulated = Control::get().lockstep();
    std::lock_guard<std::mutex> lock(m_mutex);
    LinkUse use;
    use.queueNs = this->remaining(simulated);
    use.busyNs = m_onLineNs - std::min(m_onLineNs, use.queueNs);
    use.longestWaitNs = m_longestWaitNs;
    use.lost = m_lost;
    return use;
}

// ----------------------------------------------------------------------
// LinkInbox
// ----------------------------------------------------------------------

void LinkInbox::put(const LinkStamp& stamp, Bytes data) {
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        m_received++;
        m_messages.push_back(Message{stamp, std::move(data)});
    }
    m_arrived.notify_all();
}

void LinkInbox::add(const LinkStamp& stamp, Bytes data) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_messages.push_back(Message{stamp, std::move(data)});
}

void LinkInbox::restart() {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_received = 0;
    m_expected = 0;
}

std::uint64_t LinkInbox::received() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_received;
}

void LinkInbox::expect(std::uint64_t received) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_expected = received;
}

bool LinkInbox::empty() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_messages.empty();
}

std::string LinkInbox::deliverDue(const std::string& link,
                                  std::uint64_t beforeNs,
                                  std::chrono::steady_clock::time_point limit,
                                  const Deliver& deliver) {
    std::deque<Message> due;
    std::string late;
    {
        std::unique_lock<std::mutex> lock(m_mutex);
        const Activity::OwnWait wait;
        if (!m_arrived.wait_until(lock, limit, [this]() { return m_received >= m_expected; })) {
            late = "link " + link + ": " + std::to_string(m_received) + " of the " + std::to_string(m_expected) +
                   " messages the other element sent had arrived";
        }
        while (!m_messages.empty() && m_messages.front().stamp.timeNs < beforeNs) {
            due.push_back(std::move(m_messages.front()));
            m_messages.pop_front();
        }
    }
    for (Message& message : this->reads(std::move(due))) {
        deliver(message.data, message.stamp, true);
        Control::get().settleDelivery();
    }
    return late;
}

void LinkInbox::deliverArrived(const Deliver& deliver) {
    while (true) {
        std::deque<Message> arrived;
        {
            std::lock_guard<std::mutex> lock(m_mutex);
            // Lockstep: held for the tick it belongs to. Decided under the lock, so that the end
            // of lockstep, which delivers what is held, misses nothing.
            const bool merging = m_readSize.load() > 0;
            while (!Control::get().lockstep() && !m_messages.empty() &&
                   m_messages.front().stamp.hostNs <= hostMonotonicNs()) {
                arrived.push_back(std::move(m_messages.front()));
                m_messages.pop_front();
                if (!merging) {
                    break;  // one at a time
                }
            }
        }
        if (arrived.empty()) {
            return;
        }
        for (Message& message : this->reads(std::move(arrived))) {
            deliver(message.data, message.stamp, false);
        }
    }
}

std::deque<LinkInbox::Message> LinkInbox::reads(std::deque<Message> messages) const {
    const std::size_t readSize = m_readSize.load();
    if (readSize == 0) {
        return messages;
    }
    std::deque<Message> reads;
    for (const Message& message : messages) {
        std::size_t taken = 0;
        while (taken < message.data.size()) {
            if (reads.empty() || reads.back().data.size() >= readSize) {
                reads.push_back(Message{message.stamp, Bytes()});
            }
            Message& read = reads.back();
            const std::size_t size = std::min(readSize - read.data.size(), message.data.size() - taken);
            const auto from = message.data.begin() + static_cast<Bytes::difference_type>(taken);
            read.data.insert(read.data.end(), from, from + static_cast<Bytes::difference_type>(size));
            read.stamp = message.stamp;
            taken += size;
        }
    }
    return reads;
}

std::chrono::nanoseconds LinkInbox::untilNext(std::chrono::nanoseconds longest) const {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (m_messages.empty() || Control::get().lockstep()) {
        return longest;
    }
    const std::uint64_t now = hostMonotonicNs();
    const std::uint64_t at = m_messages.front().stamp.hostNs;
    return at <= now ? std::chrono::nanoseconds(0)
                     : std::min(longest, std::chrono::nanoseconds(static_cast<std::int64_t>(at - now)));
}

}  // namespace Wsts
