// ======================================================================
// \title  Link.cpp
// \brief  Links between simulated deployments (multi-element systems)
// ======================================================================
#include <Wsts/Core/Link.hpp>

#include <poll.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

namespace Wsts {

namespace {

const int POLL_MS = 100;                           //!< How often blocked calls look at the stop flag
const std::uint32_t MAX_MESSAGE = 16 * 1024 * 1024;  //!< Larger lengths mean a corrupted stream
const std::size_t MAX_WAITING = 65536;               //!< Lockstep: messages kept for a peer not yet connected
const std::size_t HEADER = LinkHeader::SIZE;           //!< The message's length and its times

bool unixAddress(const std::string& path, sockaddr_un& address) {
    std::memset(&address, 0, sizeof(address));
    address.sun_family = AF_UNIX;
    if (path.size() >= sizeof(address.sun_path)) {
        return false;
    }
    (void)std::memcpy(address.sun_path, path.c_str(), path.size());
    return true;
}

bool writeFully(int fd, const std::uint8_t* data, std::size_t size) {
    std::size_t done = 0;
    while (done < size) {
        const Activity::OwnWait wait;
        const ssize_t sent = ::send(fd, data + done, size - done, MSG_NOSIGNAL);
        if (sent <= 0) {
            return false;
        }
        done += static_cast<std::size_t>(sent);
    }
    return true;
}

}  // namespace

LinkByteStream::~LinkByteStream() {
    this->stop();
}

std::uint32_t LinkByteStream::started() {
    return LinkRegistry::started();
}

std::uint32_t LinkByteStream::connected() {
    return LinkRegistry::connected();
}

LinkByteStream* LinkByteStream::find(const std::string& name) {
    LinkEnd* link = LinkRegistry::find(name);
    return link == nullptr ? nullptr : link->byteStream();
}

void LinkByteStream::traffic(JsonObj& out) {
    LinkRegistry::traffic(out);
}

std::string LinkByteStream::deliverDue(std::uint64_t beforeNs, std::chrono::steady_clock::time_point limit) {
    return m_inbox.deliverDue(m_name, beforeNs, limit, [this](Bytes& data, const LinkStamp& stamp, bool simulated) {
        this->deliver(data, stamp, simulated);
    });
}

void LinkByteStream::deliverArrived() {
    m_inbox.deliverArrived([this](Bytes& data, const LinkStamp& stamp, bool simulated) {
        this->deliver(data, stamp, simulated);
    });
}

bool LinkByteStream::get(const std::string& key, std::string& value) {
    if (key == "merge_messages") {
        value = m_merge.load() ? "true" : "false";
        return true;
    }
    return LinkTimer::isKey(key) && m_timer->get(key, value);
}

bool LinkByteStream::set(const std::string& key, const std::string& value) {
    // The timing may change while the link runs: it holds for what is sent from then on
    if (LinkTimer::isKey(key)) {
        return m_timer->set(key, value);
    }
    if (key == "merge_messages") {
        if (value != "true" && value != "false") {
            return false;
        }
        m_merge.store(value == "true");
        m_inbox.merge(m_merge.load() ? m_readSize : 0);
        return true;
    }
    if (m_running.load()) {
        return false;  // the link is configured before it starts
    }
    if (key == "endpoint") {
        m_endpoint = value;
    } else if (key == "link") {
        m_name = value;
    } else if (key == "address") {
        m_address = value;
    } else if (key == "role" && (value == "listen" || value == "connect")) {
        m_listen = (value == "listen");
    } else if (key == "read_size") {
        std::uint64_t size = 0;
        if (!parseUInt(value, size) || size == 0) {
            return false;
        }
        m_readSize = static_cast<std::size_t>(size);
        m_inbox.merge(m_merge.load() ? m_readSize : 0);
    } else if (key == "line") {
        m_lineName = value;
    } else if (key == "duplex" && (value == "half" || value == "full")) {
        m_hearsLine = (value == "half");
    } else {
        return false;
    }
    return true;
}

void LinkByteStream::start() {
    if (m_running.load()) {
        return;
    }
    if (m_address.empty()) {
        const char* directory = std::getenv("WSTS_LINK_DIR");
        if (directory == nullptr || directory[0] == '\0') {
            std::fprintf(stderr,
                         "[WSTS] link %s: not connected, WSTS_LINK_DIR is not set "
                         "(start the whole system with `fprime-wsts run`)\n",
                         m_name.c_str());
            return;
        }
        m_address = std::string(directory) + "/" + m_name + ".sock";
    }
    sockaddr_un address;
    if (!unixAddress(m_address, address)) {
        std::fprintf(stderr, "[WSTS] link %s: socket path is too long: %s\n", m_name.c_str(), m_address.c_str());
        return;
    }
    if (!m_lineName.empty() && m_ownLine.open(linkPath(m_lineName, ".line"))) {
        m_line = &m_ownLine;
    }
    m_running.store(true);
    LinkRegistry::add(this);
    Control::get().addInbound(this);
    m_thread = std::thread([this]() { this->run(); });
}

void LinkByteStream::stop() {
    if (!m_running.exchange(false)) {
        return;
    }
    if (m_thread.joinable()) {
        m_thread.join();
    }
    Control::get().removeInbound(this);
    LinkRegistry::remove(this);
    if (m_listen) {
        (void)::unlink(m_address.c_str());
    }
}

bool LinkByteStream::writeMessage(const LinkStamp& stamp, const Bytes& data) {
    if (m_fd < 0) {
        return false;
    }
    std::uint8_t header[HEADER];
    LinkHeader::encode(static_cast<std::uint32_t>(data.size()), stamp, header);
    return writeFully(m_fd, header, sizeof(header)) && writeFully(m_fd, data.data(), data.size());
}

void LinkByteStream::deliver(Bytes& data, const LinkStamp& stamp, bool simulated) {
    if (m_line != nullptr && m_hearsLine && m_line->garble(m_from, stamp, simulated, data)) {
        m_collisions++;
    }
    Bus::get().byteStreamInject(m_endpoint, data, "link");
}

bool LinkByteStream::use(LinkUse& use) const {
    if (!m_timer->timed()) {
        return false;
    }
    use = m_timer->use();
    use.collisions = m_collisions.load();
    return true;
}

void LinkByteStream::joinBus(LinkTimer& timer, LinkLine* line, const std::string& board) {
    m_timer = &timer;
    m_line = line;
    m_from = LinkLine::sender(board);
}

void LinkByteStream::onBytes(const Bytes& tx, ByteSink& reply) {
    (void)reply;
    std::lock_guard<std::mutex> lock(m_timeMutex);  // on the line in the order it is stamped in
    LinkStamp stamp;
    if (!m_timer->plan(tx.size(), stamp)) {
        return;  // no room in the transmit buffer: counted by the timer
    }
    if (m_line != nullptr) {
        m_line->transmit(LinkLine::sender(m_name), stamp);
    }
    this->transmit(tx, stamp);
}

bool LinkByteStream::peerDown(bool down, std::chrono::milliseconds limit) {
    // The connection says so: it ends once everything the other end had sent has been read
    const auto until = std::chrono::steady_clock::now() + limit;
    while (m_running.load() && m_up.load() == down) {
        if (std::chrono::steady_clock::now() >= until) {
            return false;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    std::lock_guard<std::mutex> lock(m_sendMutex);
    if (down) {
        m_outbox.clear();
        m_sent = 0;
        m_inbox.restart();
    }
    m_peerDown.store(down);
    return true;
}

void LinkByteStream::transmit(const Bytes& tx, const LinkStamp& stamp) {
    std::lock_guard<std::mutex> lock(m_sendMutex);
    if (m_peerDown.load()) {
        m_dropped++;
        return;
    }
    if (this->writeMessage(stamp, tx)) {
        m_sent++;
        return;
    }
    if (Control::get().lockstep() && m_running.load() && m_outbox.size() < MAX_WAITING) {
        // Lockstep: whether the peer is there yet must not decide what it gets. It is
        // connected before the conductor takes the first instant.
        m_outbox.push_back(Message{stamp, tx});
        m_sent++;
        return;
    }
    // With no peer the bytes go nowhere, as on a cable with nothing at the far end
    m_dropped++;
}

int LinkByteStream::listenSocket() {
    sockaddr_un address;
    (void)unixAddress(m_address, address);
    const int fd = ::socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) {
        return -1;
    }
    (void)::unlink(m_address.c_str());
    if (::bind(fd, reinterpret_cast<sockaddr*>(&address), sizeof(address)) != 0 || ::listen(fd, 1) != 0) {
        std::fprintf(stderr, "[WSTS] link %s: cannot listen on %s: %s\n", m_name.c_str(), m_address.c_str(),
                     std::strerror(errno));
        (void)::close(fd);
        return -1;
    }
    return fd;
}

int LinkByteStream::connectSocket() {
    sockaddr_un address;
    (void)unixAddress(m_address, address);
    const int fd = ::socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) {
        return -1;
    }
    if (::connect(fd, reinterpret_cast<sockaddr*>(&address), sizeof(address)) != 0) {
        (void)::close(fd);
        return -1;
    }
    return fd;
}

bool LinkByteStream::readFully(int fd, std::uint8_t* data, std::size_t size) {
    std::size_t done = 0;
    while (done < size) {
        pollfd waiting{fd, POLLIN, 0};
        const int ready = ::poll(&waiting, 1, POLL_MS);
        if (!m_running.load()) {
            return false;
        }
        if (ready == 0 || (ready < 0 && errno == EINTR)) {
            continue;
        }
        if (ready < 0) {
            return false;
        }
        const ssize_t got = ::recv(fd, data + done, size - done, 0);
        if (got == 0 || (got < 0 && errno != EINTR)) {
            return false;
        }
        if (got > 0) {
            done += static_cast<std::size_t>(got);
        }
    }
    return true;
}

std::size_t LinkByteStream::readMessage(int fd) {
    std::uint8_t header[HEADER];
    if (!this->readFully(fd, header, sizeof(header))) {
        return 0;
    }
    std::uint32_t size = 0;
    LinkStamp stamp;
    LinkHeader::decode(header, size, stamp);
    if (size > MAX_MESSAGE) {
        return 0;
    }
    Bytes data(size);
    if (size > 0 && !this->readFully(fd, data.data(), size)) {
        return 0;
    }
    m_inbox.put(stamp, std::move(data));
    return sizeof(header) + size;
}

void LinkByteStream::serve(int fd) {
    {
        std::lock_guard<std::mutex> lock(m_sendMutex);
        m_fd = fd;
        // What waited for the peer goes first, in order
        while (!m_outbox.empty() && this->writeMessage(m_outbox.front().stamp, m_outbox.front().data)) {
            m_outbox.pop_front();
        }
    }
    m_up.store(true);
    std::fprintf(stderr, "[WSTS] link %s: up\n", m_name.c_str());

    while (m_running.load()) {
        // What came in is delivered when it has arrived: at once, but for a link with timing
        this->deliverArrived();
        const int ready = waitReadable(fd, m_inbox.untilNext(std::chrono::milliseconds(POLL_MS)));
        if (ready == 0 || (ready < 0 && errno == EINTR)) {
            continue;
        }
        // One message, or for a link that merges all that is there now, as a read of a TCP
        // connection takes: what comes in meanwhile is for the next one
        int there = 0;
        if (m_merge.load() && ::ioctl(fd, FIONREAD, &there) != 0) {
            there = 0;
        }
        std::size_t taken = 0;
        std::size_t size = 0;
        do {
            size = this->readMessage(fd);
            taken += size;
        } while (size > 0 && taken < static_cast<std::size_t>(there));
        if (size == 0) {
            break;  // what came before is still delivered, below
        }
    }

    m_up.store(false);
    {
        std::lock_guard<std::mutex> lock(m_sendMutex);
        m_fd = -1;
    }
    (void)::close(fd);
    if (m_running.load()) {
        std::fprintf(stderr, "[WSTS] link %s: down\n", m_name.c_str());
    }
    // The peer is gone, but not what it had put on the line
    while (m_running.load() && !Control::get().lockstep() && !m_inbox.empty()) {
        std::this_thread::sleep_for(m_inbox.untilNext(std::chrono::milliseconds(POLL_MS)));
        this->deliverArrived();
    }
}

void LinkByteStream::run() {
    int listener = -1;
    while (m_running.load()) {
        int fd = -1;
        if (m_listen) {
            if (listener < 0) {
                listener = this->listenSocket();
            }
            if (listener >= 0) {
                pollfd waiting{listener, POLLIN, 0};
                if (::poll(&waiting, 1, POLL_MS) > 0) {
                    fd = ::accept(listener, nullptr, nullptr);
                }
                if (fd < 0) {
                    continue;
                }
            }
        } else {
            fd = this->connectSocket();
        }
        if (fd < 0) {
            std::this_thread::sleep_for(std::chrono::milliseconds(POLL_MS));
            continue;
        }
        this->serve(fd);
    }
    if (listener >= 0) {
        (void)::close(listener);
    }
}

}  // namespace Wsts
