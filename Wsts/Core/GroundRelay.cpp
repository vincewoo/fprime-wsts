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
}

bool GroundRelay::set(const std::string& key, const std::string& value) {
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
    } else {
        return false;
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
    m_running.store(true);
    m_thread = std::thread([this]() { this->run(); });
}

void GroundRelay::stop() {
    if (!m_running.exchange(false)) {
        return;
    }
    if (m_thread.joinable()) {
        m_thread.join();
    }
    std::lock_guard<std::mutex> lock(s_activeMutex);
    if (s_active == this) {
        s_active = nullptr;
    }
}

void GroundRelay::onBytes(const Bytes& tx, ByteSink& reply) {
    (void)reply;
    std::lock_guard<std::mutex> lock(m_sendMutex);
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
        this->uplink(Bytes(buffer.begin(), buffer.begin() + got));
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
