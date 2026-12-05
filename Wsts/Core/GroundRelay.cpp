// ======================================================================
// \title  GroundRelay.cpp
// \brief  Carries a simulated byte stream endpoint to the ground system over TCP
// ======================================================================
#include <Wsts/Core/GroundRelay.hpp>

#include <netdb.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>

#include <Wsts/Core/Activity.hpp>

namespace Wsts {

namespace {

const int POLL_MS = 100;  //!< How often blocked calls look at the stop flag
//! Between two attempts to connect, as F Prime's Drv.TcpClient waits (SOCKET_RETRY_INTERVAL)
const int RETRY_MS = 1000;
const int SEND_TIMEOUT_S = 2;  //!< A ground system that stops reading for this long is given up
const int PACE_MS = 5;  //!< How often the link's rates and passes are looked at, in host time
const std::uint64_t NS = 1000000000ull;

//! Bits a link of `bps` carries in `ns` nanoseconds
std::uint64_t bitsIn(std::uint64_t ns, std::uint64_t bps) {
    return static_cast<std::uint64_t>(static_cast<unsigned __int128>(ns) * bps / NS);
}

//! Seconds (a decimal number, not negative) as nanoseconds
bool parseSeconds(const std::string& text, std::uint64_t& ns) {
    if (text.empty()) {
        return false;
    }
    char* end = nullptr;
    const double seconds = std::strtod(text.c_str(), &end);
    if (end == nullptr || *end != '\0' || !(seconds >= 0.0) || seconds > 1e9) {
        return false;
    }
    ns = static_cast<std::uint64_t>(seconds * 1e9 + 0.5);
    return true;
}

//! "start-end,start-end" in seconds; empty: no list
bool parsePasses(const std::string& text, std::vector<std::pair<std::uint64_t, std::uint64_t>>& passes) {
    passes.clear();
    std::size_t at = 0;
    while (at < text.size()) {
        std::size_t comma = text.find(',', at);
        if (comma == std::string::npos) {
            comma = text.size();
        }
        std::string window = text.substr(at, comma - at);
        while (!window.empty() && window.front() == ' ') {
            window.erase(window.begin());
        }
        while (!window.empty() && window.back() == ' ') {
            window.pop_back();
        }
        const std::size_t dash = window.find('-');
        std::uint64_t start = 0;
        std::uint64_t end = 0;
        if (dash == std::string::npos || !parseSeconds(window.substr(0, dash), start) ||
            !parseSeconds(window.substr(dash + 1), end) || end <= start) {
            passes.clear();
            return false;
        }
        passes.emplace_back(start, end);
        at = comma + 1;
    }
    return true;
}

std::mutex s_activeMutex;
GroundRelay* s_active = nullptr;

//! "host:port", with an optional "tcp:" in front
bool splitAddress(const std::string& text, std::string& host, std::uint16_t& port) {
    std::string address = text;
    if (address.rfind("tcp:", 0) == 0) {
        address = address.substr(4);
    }
    const std::size_t colon = address.rfind(':');
    if (colon == std::string::npos || colon == 0 || colon + 1 >= address.size()) {
        return false;
    }
    std::uint64_t number = 0;
    if (!parseUInt(address.substr(colon + 1), number) || number == 0 || number > 65535) {
        return false;
    }
    host = address.substr(0, colon);
    port = static_cast<std::uint16_t>(number);
    return true;
}

bool writeFully(int fd, const std::uint8_t* data, std::size_t size) {
    std::size_t done = 0;
    while (done < size) {
        const ssize_t sent = ::send(fd, data + done, size - done, MSG_NOSIGNAL);
        if (sent < 0 && errno == EINTR) {
            continue;
        }
        if (sent <= 0) {
            return false;
        }
        done += static_cast<std::size_t>(sent);
    }
    return true;
}

}  // namespace

GroundRelay::~GroundRelay() {
    this->stop();
}

GroundRelay* GroundRelay::active() {
    std::lock_guard<std::mutex> lock(s_activeMutex);
    return s_active;
}

void GroundRelay::status(JsonObj& out) {
    std::lock_guard<std::mutex> lock(s_activeMutex);
    if (s_active == nullptr) {
        return;
    }
    out.setBool("ground.up", s_active->up());
    out.set("ground.endpoint", s_active->endpoint());
    out.setNum("ground.connections", static_cast<std::int64_t>(s_active->connections()));
    out.setNum("ground.uplink_bytes", static_cast<std::int64_t>(s_active->uplinkBytes()));
    out.setNum("ground.downlink_bytes", static_cast<std::int64_t>(s_active->downlinkBytes()));
    out.setNum("ground.held_bytes", static_cast<std::int64_t>(s_active->heldBytes()));
    out.setNum("ground.dropped_bytes", static_cast<std::int64_t>(s_active->droppedBytes()));
    out.setBool("ground.in_pass", s_active->inPass());
    out.setNum("ground.queued_uplink", static_cast<std::int64_t>(s_active->queuedUplink()));
    out.setNum("ground.queued_downlink", static_cast<std::int64_t>(s_active->queuedDownlink()));
    out.setNum("ground.uplink_dropped_bytes", static_cast<std::int64_t>(s_active->uplinkDroppedBytes()));
}

bool GroundRelay::setLink(const std::string& key, const std::string& value) {
    std::uint64_t number = 0;
    if (key == "uplink_bps" || key == "downlink_bps" || key == "downlink_buffer") {
        if (!parseUInt(value, number) || number > (std::uint64_t(1) << 40)) {
            return false;
        }
        if (key == "uplink_bps") {
            m_uplinkBps = number;
        } else if (key == "downlink_bps") {
            m_downlinkBps = number;
        } else {
            m_downlinkBuffer = static_cast<std::size_t>(number);
        }
        return true;
    }
    if (key == "passes") {
        std::vector<std::pair<std::uint64_t, std::uint64_t>> passes;
        if (!parsePasses(value, passes)) {
            return false;
        }
        m_passes = std::move(passes);
        return true;
    }
    if (key == "pass_period" || key == "pass_duration" || key == "pass_offset") {
        if (!parseSeconds(value, number)) {
            return false;
        }
        (key == "pass_period" ? m_passPeriodNs : key == "pass_duration" ? m_passDurationNs : m_passOffsetNs) = number;
        return true;
    }
    return false;
}

bool GroundRelay::inPassLocked(std::uint64_t ns) const {
    if (!m_passes.empty()) {
        for (const auto& pass : m_passes) {
            if (ns >= pass.first && ns < pass.second) {
                return true;
            }
        }
        return false;
    }
    if (m_passPeriodNs > 0) {
        return ns >= m_passOffsetNs && (ns - m_passOffsetNs) % m_passPeriodNs < m_passDurationNs;
    }
    return true;
}

bool GroundRelay::inPass() const {
    std::lock_guard<std::mutex> lock(m_sendMutex);
    return this->inPassLocked(Control::get().elapsedNs());
}

std::uint64_t GroundRelay::queuedUplink() const {
    std::lock_guard<std::mutex> lock(m_sendMutex);
    return m_upQueue.size();
}

std::uint64_t GroundRelay::queuedDownlink() const {
    std::lock_guard<std::mutex> lock(m_sendMutex);
    return m_downQueue.size();
}

bool GroundRelay::set(const std::string& key, const std::string& value) {
    {
        // The link's parameters may change while the deployment runs
        std::lock_guard<std::mutex> lock(m_sendMutex);
        if (this->setLink(key, value)) {
            return true;
        }
        if (key == "uplink_bps" || key == "downlink_bps" || key == "downlink_buffer" || key == "passes" ||
            key == "pass_period" || key == "pass_duration" || key == "pass_offset") {
            return false;
        }
    }
    if (m_running.load()) {
        return false;  // configured before it starts
    }
    if (key == "endpoint") {
        m_endpoint = value;
    } else if (key == "address") {
        std::string host;
        std::uint16_t port = 0;
        if (!splitAddress(value, host, port)) {
            return false;
        }
        m_address = value;
    } else if (key == "backlog") {
        std::uint64_t bytes = 0;
        if (!parseUInt(value, bytes) || bytes > (std::uint64_t(1) << 32)) {
            return false;
        }
        std::lock_guard<std::mutex> lock(m_sendMutex);
        m_backlog = static_cast<std::size_t>(bytes);
    } else {
        return false;
    }
    return true;
}

std::uint64_t GroundRelay::heldBytes() const {
    std::lock_guard<std::mutex> lock(m_sendMutex);
    return m_heldBytes;
}

void GroundRelay::dropHeld() {
    m_dropped += m_heldBytes;
    m_held.clear();
    m_heldBytes = 0;
}

bool GroundRelay::get(const std::string& key, std::string& value) {
    if (key == "up") {
        value = m_up.load() ? "1" : "0";
    } else if (key == "connections") {
        value = std::to_string(m_connections.load());
    } else if (key == "uplink_bytes") {
        value = std::to_string(m_uplink.load());
    } else if (key == "downlink_bytes") {
        value = std::to_string(m_downlink.load());
    } else if (key == "held_bytes") {
        value = std::to_string(this->heldBytes());
    } else if (key == "dropped_bytes") {
        value = std::to_string(m_dropped.load());
    } else if (key == "in_pass") {
        value = this->inPass() ? "1" : "0";
    } else if (key == "queued_uplink") {
        value = std::to_string(this->queuedUplink());
    } else if (key == "queued_downlink") {
        value = std::to_string(this->queuedDownlink());
    } else if (key == "uplink_dropped_bytes") {
        value = std::to_string(m_uplinkDropped.load());
    } else {
        std::lock_guard<std::mutex> lock(m_sendMutex);
        if (key == "uplink_bps") {
            value = std::to_string(m_uplinkBps);
        } else if (key == "downlink_bps") {
            value = std::to_string(m_downlinkBps);
        } else if (key == "downlink_buffer") {
            value = std::to_string(m_downlinkBuffer);
        } else {
            return false;
        }
    }
    return true;
}

bool GroundPort::open(const std::string& endpoint, Handler fromGround) {
    if (endpoint.empty() || (!m_endpoint.empty() && m_endpoint != endpoint)) {
        return false;
    }
    m_endpoint = endpoint;
    Bus::get().bindByteStream(endpoint, std::move(fromGround));
    return true;
}

int GroundPort::send(const Bytes& data) const {
    if (m_endpoint.empty()) {
        return 0;
    }
    return Bus::get().byteStreamSend(m_endpoint, data);
}

void GroundPort::close() {
    if (!m_endpoint.empty()) {
        Bus::get().unbind(m_endpoint);
        m_endpoint.clear();
    }
}

void GroundRelay::start() {
    if (m_running.load()) {
        return;
    }
    if (m_address.empty()) {
        const char* address = std::getenv("WSTS_GROUND_ADDRESS");
        if (address == nullptr || address[0] == '\0') {
            std::fprintf(stderr,
                         "[WSTS] ground relay on %s: no ground system (WSTS_GROUND_ADDRESS is not set; "
                         "`fprime-wsts run --gds` sets it): downlink is dropped\n",
                         m_endpoint.c_str());
            std::lock_guard<std::mutex> lock(m_sendMutex);
            m_noGround = true;
            this->dropHeld();
            return;
        }
        m_address = address;
    }
    if (!splitAddress(m_address, m_host, m_port)) {
        std::fprintf(stderr, "[WSTS] ground relay on %s: '%s' is not host:port\n", m_endpoint.c_str(),
                     m_address.c_str());
        std::lock_guard<std::mutex> lock(m_sendMutex);
        m_noGround = true;
        this->dropHeld();
        return;
    }
    {
        std::lock_guard<std::mutex> lock(s_activeMutex);
        if (s_active != nullptr && s_active != this) {
            std::fprintf(stderr, "[WSTS] ground relay on %s: a relay on %s is already started; this one is not\n",
                         m_endpoint.c_str(), s_active->endpoint().c_str());
            std::lock_guard<std::mutex> sendLock(m_sendMutex);
            m_noGround = true;
            this->dropHeld();
            return;
        }
        s_active = this;
    }
    std::uint64_t hold = 0;
    const char* holdTick = std::getenv("WSTS_GROUND_HOLD_TICK");
    if (holdTick != nullptr && parseUInt(holdTick, hold)) {
        m_holdTick = hold;
    }
    {
        std::lock_guard<std::mutex> lock(m_sendMutex);
        m_lastPaceNs = Control::get().elapsedNs();
        m_wasInPass = this->inPassLocked(m_lastPaceNs);
    }
    m_running.store(true);
    m_thread = std::thread([this]() { this->run(); });
    m_pacer = std::thread([this]() {
        while (m_running.load()) {
            this->pace();
            std::this_thread::sleep_for(std::chrono::milliseconds(PACE_MS));
        }
    });
}

void GroundRelay::stop() {
    if (!m_running.exchange(false)) {
        return;
    }
    if (m_thread.joinable()) {
        m_thread.join();
    }
    if (m_pacer.joinable()) {
        m_pacer.join();
    }
    std::lock_guard<std::mutex> lock(s_activeMutex);
    if (s_active == this) {
        s_active = nullptr;
    }
}

void GroundRelay::onBytes(const Bytes& tx, ByteSink& reply) {
    (void)reply;
    std::lock_guard<std::mutex> lock(m_sendMutex);
    if (!this->inPassLocked(Control::get().elapsedNs())) {
        m_dropped += tx.size();  // no station in view
        return;
    }
    if (m_downlinkBps > 0 || !m_downQueue.empty()) {
        // Waits for the air; a send that does not fit in the radio's buffer is lost whole
        if (m_downQueue.size() + tx.size() > m_downlinkBuffer) {
            m_dropped += tx.size();
        } else {
            m_downQueue.insert(m_downQueue.end(), tx.begin(), tx.end());
        }
        return;
    }
    this->toGround(tx);
}

void GroundRelay::toGround(const Bytes& tx) {
    if (m_fd >= 0) {
        if (writeFully(m_fd, tx.data(), tx.size())) {
            m_downlink += tx.size();
            return;
        }
        // The stream may hold part of this write: the reading side closes the connection, and
        // the relay connects again. This write is lost: a ground system that comes back reads a
        // stream that starts afresh.
        m_fd = -1;
        m_dropped += tx.size();
        return;
    }
    if (m_noGround || m_backlog == 0 || tx.size() > m_backlog) {
        // No ground station in view: the bytes go nowhere
        m_dropped += tx.size();
        return;
    }
    // Held for the ground system, whole sends; the oldest go when the backlog is full
    m_held.push_back(tx);
    m_heldBytes += tx.size();
    while (m_heldBytes > m_backlog) {
        m_heldBytes -= m_held.front().size();
        m_dropped += m_held.front().size();
        m_held.pop_front();
    }
}

int GroundRelay::connectSocket() const {
    addrinfo hints;
    std::memset(&hints, 0, sizeof(hints));
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;
    addrinfo* found = nullptr;
    if (::getaddrinfo(m_host.c_str(), std::to_string(m_port).c_str(), &hints, &found) != 0) {
        return -1;
    }
    int fd = -1;
    for (addrinfo* entry = found; entry != nullptr && fd < 0; entry = entry->ai_next) {
        fd = ::socket(entry->ai_family, entry->ai_socktype, entry->ai_protocol);
        if (fd < 0) {
            continue;
        }
        if (::connect(fd, entry->ai_addr, entry->ai_addrlen) != 0) {
            (void)::close(fd);
            fd = -1;
        }
    }
    ::freeaddrinfo(found);
    if (fd >= 0) {
        const int one = 1;
        (void)::setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
        timeval timeout{SEND_TIMEOUT_S, 0};
        (void)::setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout));
    }
    return fd;
}

void GroundRelay::fromGround(const Bytes& data) {
    {
        std::lock_guard<std::mutex> lock(m_sendMutex);
        if (!this->inPassLocked(Control::get().elapsedNs())) {
            m_uplinkDropped += data.size();  // the spacecraft is not in view
            return;
        }
        if (m_uplinkBps > 0 || !m_upQueue.empty()) {
            m_upQueue.insert(m_upQueue.end(), data.begin(), data.end());  // in order behind what waits
            return;
        }
    }
    this->uplink(data);
}

void GroundRelay::pace() {
    Bytes up;
    {
        std::lock_guard<std::mutex> lock(m_sendMutex);
        const std::uint64_t now = Control::get().elapsedNs();
        const std::uint64_t elapsed = now > m_lastPaceNs ? now - m_lastPaceNs : 0;
        m_lastPaceNs = now;
        const bool inPass = this->inPassLocked(now);
        if (inPass != m_wasInPass) {
            m_wasInPass = inPass;
            std::fprintf(stderr, "[WSTS] ground relay on %s: %s at %.3f s of simulated time\n", m_endpoint.c_str(),
                         inPass ? "acquisition of signal" : "loss of signal", static_cast<double>(now) / 1e9);
        }
        if (!inPass) {
            // What was still waiting for the air does not cross it
            m_dropped += m_downQueue.size();
            m_uplinkDropped += m_upQueue.size();
            m_downQueue.clear();
            m_upQueue.clear();
            m_downCredit = 0;
            m_upCredit = 0;
            return;
        }
        // Credit only builds while something waits: a link does not save up the time it was idle.
        // A rate set back to 0 lets out what waits at once, before anything newer.
        if (!m_downQueue.empty()) {
            m_downCredit = m_downlinkBps == 0 ? std::uint64_t(8) * m_downQueue.size()
                                              : m_downCredit + bitsIn(elapsed, m_downlinkBps);
            const std::size_t n = std::min<std::uint64_t>(m_downQueue.size(), m_downCredit / 8);
            if (n > 0) {
                const Bytes piece(m_downQueue.begin(), m_downQueue.begin() + static_cast<std::ptrdiff_t>(n));
                m_downQueue.erase(m_downQueue.begin(), m_downQueue.begin() + static_cast<std::ptrdiff_t>(n));
                m_downCredit -= n * 8;
                this->toGround(piece);
            }
        } else {
            m_downCredit = 0;
        }
        if (!m_upQueue.empty()) {
            m_upCredit = m_uplinkBps == 0 ? std::uint64_t(8) * m_upQueue.size() : m_upCredit + bitsIn(elapsed, m_uplinkBps);
            const std::size_t n = std::min<std::uint64_t>(m_upQueue.size(), m_upCredit / 8);
            if (n > 0) {
                up.assign(m_upQueue.begin(), m_upQueue.begin() + static_cast<std::ptrdiff_t>(n));
                m_upQueue.erase(m_upQueue.begin(), m_upQueue.begin() + static_cast<std::ptrdiff_t>(n));
                m_upCredit -= n * 8;
            }
        } else {
            m_upCredit = 0;
        }
    }
    if (!up.empty()) {
        this->uplink(up);  // outside the lock: an action, which may wait for the tick
    }
}

void GroundRelay::uplink(const Bytes& data) {
    if (!m_running.load()) {
        return;  // the deployment is stopping: its tasks may not be there to take it
    }
    JsonObj action;
    action.set("op", "inject_bytes").set("endpoint", m_endpoint).set("data", toHex(data)).set("via", "ground");
    std::string error;
    {
        // As a bridge client's action: between two ticks in stepped time, recorded and journaled
        Control::ActionGate gate;
        Activity::Scope work;  // the flight driver's receive handler may run on this thread
        if (!Control::get().exec(action, error)) {
            std::fprintf(stderr, "[WSTS] ground relay on %s: uplink of %zu bytes not delivered: %s\n",
                         m_endpoint.c_str(), data.size(), error.c_str());
            return;
        }
    }
    m_uplink += data.size();
}

void GroundRelay::serve(int fd) {
    {
        std::lock_guard<std::mutex> lock(m_sendMutex);
        // What was held goes first, in order
        bool written = true;
        while (written && !m_held.empty()) {
            written = writeFully(fd, m_held.front().data(), m_held.front().size());
            if (written) {
                m_downlink += m_held.front().size();
                m_heldBytes -= m_held.front().size();
                m_held.pop_front();
            }
        }
        if (!written) {
            this->dropHeld();
            (void)::close(fd);
            return;
        }
        m_fd = fd;
    }
    m_up.store(true);
    m_connections++;
    std::fprintf(stderr, "[WSTS] ground relay on %s: connected to %s\n", m_endpoint.c_str(), m_address.c_str());

    Bytes buffer(CHUNK);
    while (m_running.load()) {
        {
            // A downlink write failed: this connection is given up
            std::lock_guard<std::mutex> lock(m_sendMutex);
            if (m_fd < 0) {
                break;
            }
        }
        if (m_holdTick > 0 && Control::get().tick() <= m_holdTick) {
            // A restore's replay: the ground's commands up to here are in the journal
            std::this_thread::sleep_for(std::chrono::milliseconds(POLL_MS));
            continue;
        }
        pollfd waiting{fd, POLLIN, 0};
        const int ready = ::poll(&waiting, 1, POLL_MS);
        if (ready == 0 || (ready < 0 && errno == EINTR)) {
            continue;
        }
        if (ready < 0) {
            break;
        }
        const ssize_t got = ::recv(fd, buffer.data(), buffer.size(), 0);
        if (got < 0 && errno == EINTR) {
            continue;
        }
        if (got <= 0) {
            break;
        }
        this->fromGround(Bytes(buffer.begin(), buffer.begin() + got));
    }

    m_up.store(false);
    {
        std::lock_guard<std::mutex> lock(m_sendMutex);
        m_fd = -1;
    }
    (void)::close(fd);
    if (m_running.load()) {
        std::fprintf(stderr, "[WSTS] ground relay on %s: disconnected from %s\n", m_endpoint.c_str(),
                     m_address.c_str());
    }
}

void GroundRelay::run() {
    bool reported = false;
    while (m_running.load()) {
        const int fd = this->connectSocket();
        if (fd < 0) {
            if (!reported) {
                std::fprintf(stderr, "[WSTS] ground relay on %s: waiting for the ground system at %s\n",
                             m_endpoint.c_str(), m_address.c_str());
                reported = true;
            }
            for (int waited = 0; waited < RETRY_MS && m_running.load(); waited += POLL_MS) {
                std::this_thread::sleep_for(std::chrono::milliseconds(POLL_MS));
            }
            continue;
        }
        reported = false;
        this->serve(fd);
    }
}

}  // namespace Wsts
