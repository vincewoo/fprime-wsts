// ======================================================================
// \title  ElementClient.cpp
// \brief  A connection from one element of a system to another element's bridge
// ======================================================================
#include <Wsts/Core/ElementClient.hpp>

#include <Wsts/Core/Activity.hpp>

#include <arpa/inet.h>
#include <netdb.h>
#include <netinet/in.h>
#include <poll.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#include <cerrno>
#include <chrono>
#include <cstdlib>
#include <cstring>
#include <utility>

namespace Wsts {

ElementClient::ElementClient(std::string element, std::string address)
    : m_element(std::move(element)), m_address(std::move(address)) {}

ElementClient::~ElementClient() {
    std::lock_guard<std::mutex> lock(m_mutex);
    this->closeLocked();
}

std::string ElementClient::addressIn(const std::string& list, const std::string& element) {
    std::size_t start = 0;
    while (start <= list.size()) {
        std::size_t end = list.find(',', start);
        if (end == std::string::npos) {
            end = list.size();
        }
        const std::string entry = list.substr(start, end - start);
        const std::size_t equals = entry.find('=');
        if (equals != std::string::npos && entry.substr(0, equals) == element) {
            return entry.substr(equals + 1);
        }
        start = end + 1;
    }
    return "";
}

void ElementClient::closeLocked() {
    if (m_fd >= 0) {
        ::close(m_fd);
        m_fd = -1;
    }
    m_buffer.clear();
}

bool ElementClient::connectLocked(std::string& error) {
    std::string address = m_address;
    if (address.empty()) {
        const char* list = std::getenv("WSTS_ELEMENT_BRIDGES");
        address = list ? addressIn(list, m_element) : "";
    }
    if (address.empty() || address == "none") {
        error = "element '" + m_element + "' has no bridge in this run (WSTS_ELEMENT_BRIDGES; `fprime-wsts run` sets it "
                "for the elements of a system)";
        return false;
    }
    if (address.rfind("unix:", 0) == 0) {
        const std::string path = address.substr(5);
        sockaddr_un where{};
        if (path.size() >= sizeof(where.sun_path)) {
            error = "bridge path too long: " + path;
            return false;
        }
        where.sun_family = AF_UNIX;
        std::memcpy(where.sun_path, path.c_str(), path.size() + 1);
        const int fd = ::socket(AF_UNIX, SOCK_STREAM, 0);
        if (fd < 0 || ::connect(fd, reinterpret_cast<sockaddr*>(&where), sizeof(where)) != 0) {
            error = "cannot connect to element '" + m_element + "' at " + address + ": " + std::strerror(errno);
            if (fd >= 0) {
                ::close(fd);
            }
            return false;
        }
        m_fd = fd;
        return true;
    }
    if (address.rfind("tcp:", 0) != 0) {
        error = "unrecognized bridge address '" + address + "' of element '" + m_element + "'";
        return false;
    }
    std::string host = "127.0.0.1";
    std::string port = address.substr(4);
    const std::size_t colon = port.rfind(':');
    if (colon != std::string::npos) {
        host = port.substr(0, colon);
        port = port.substr(colon + 1);
    }
    addrinfo hints{};
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;
    addrinfo* found = nullptr;
    if (::getaddrinfo(host.c_str(), port.c_str(), &hints, &found) != 0 || found == nullptr) {
        error = "cannot resolve the bridge address " + address + " of element '" + m_element + "'";
        return false;
    }
    int fd = -1;
    for (addrinfo* candidate = found; candidate != nullptr; candidate = candidate->ai_next) {
        fd = ::socket(candidate->ai_family, candidate->ai_socktype, candidate->ai_protocol);
        // While the element is down nothing listens there. This side must not take the port from its next
        // boot: neither by a connection to itself, which TCP makes when the local port the system picks is
        // that one, nor by holding its local port for a minute after it is closed
        const int one = 1;
        if (fd >= 0) {
            (void)::setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
        }
        if (fd >= 0 && ::connect(fd, candidate->ai_addr, candidate->ai_addrlen) == 0) {
            sockaddr_storage here{};
            socklen_t length = sizeof here;
            if (::getsockname(fd, reinterpret_cast<sockaddr*>(&here), &length) != 0 ||
                length != candidate->ai_addrlen || std::memcmp(&here, candidate->ai_addr, length) != 0) {
                break;
            }
            errno = ECONNREFUSED;
        }
        if (fd >= 0) {
            ::close(fd);
            fd = -1;
        }
    }
    ::freeaddrinfo(found);
    if (fd < 0) {
        error = "cannot connect to element '" + m_element + "' at " + address + ": " + std::strerror(errno);
        return false;
    }
    m_fd = fd;
    return true;
}

bool ElementClient::request(const JsonObj& request, JsonObj& answer, std::string& error, unsigned timeoutMs) {
    using Clock = std::chrono::steady_clock;
    const Activity::OwnWait wait;  // bounded by the time-out: a command keeps the turn while it is answered
    std::lock_guard<std::mutex> lock(m_mutex);
    if (m_fd >= 0) {
        // The element has rebooted since the last request: its new process is at the same address
        pollfd gone{m_fd, POLLIN, 0};
        char byte = 0;
        if (::poll(&gone, 1, 0) > 0 && ::recv(m_fd, &byte, 1, MSG_PEEK | MSG_DONTWAIT) == 0) {
            this->closeLocked();
        }
    }
    if (m_fd < 0 && !this->connectLocked(error)) {
        return false;
    }
    JsonObj message = request;
    const std::int64_t id = m_nextId++;
    message.setNum("id", id);
    const std::string line = message.dump() + "\n";
    std::size_t sent = 0;
    while (sent < line.size()) {
        const ssize_t n = ::send(m_fd, line.data() + sent, line.size() - sent, MSG_NOSIGNAL);
        if (n < 0 && errno == EINTR) {
            continue;
        }
        if (n <= 0) {
            error = "lost the connection to element '" + m_element + "': " + std::strerror(errno);
            this->closeLocked();
            return false;
        }
        sent += static_cast<std::size_t>(n);
    }
    const Clock::time_point limit = Clock::now() + std::chrono::milliseconds(timeoutMs);
    while (true) {
        // Whole lines first: what is not the answer (an event, another answer) is passed over
        std::size_t newline;
        while ((newline = m_buffer.find('\n')) != std::string::npos) {
            const std::string text = m_buffer.substr(0, newline);
            m_buffer.erase(0, newline + 1);
            JsonObj parsed;
            std::string parseError;
            if (!parsed.parse(text, parseError) || !parsed.has("id") || parsed.num("id", -1) != id) {
                continue;
            }
            answer = parsed;
            if (!parsed.flag("ok")) {
                error = parsed.str("error", "refused");
                return false;
            }
            return true;
        }
        const auto left = std::chrono::duration_cast<std::chrono::milliseconds>(limit - Clock::now()).count();
        if (left <= 0) {
            error = "element '" + m_element + "' did not answer within " + std::to_string(timeoutMs) + " ms";
            this->closeLocked();  // a late answer must not be taken for the next request's
            return false;
        }
        pollfd waiting{m_fd, POLLIN, 0};
        const int ready = ::poll(&waiting, 1, static_cast<int>(left));
        if (ready < 0 && errno == EINTR) {
            continue;
        }
        if (ready <= 0) {
            continue;  // the limit is checked above
        }
        char chunk[4096];
        const ssize_t n = ::recv(m_fd, chunk, sizeof(chunk), 0);
        if (n < 0 && errno == EINTR) {
            continue;
        }
        if (n <= 0) {
            error = "element '" + m_element + "' closed the connection";
            this->closeLocked();
            return false;
        }
        m_buffer.append(chunk, static_cast<std::size_t>(n));
    }
}

}  // namespace Wsts
