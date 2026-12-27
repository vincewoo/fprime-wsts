// ======================================================================
// \title  LinkBus.cpp
// \brief  The master end of a multi-drop link
// ======================================================================
#include <Wsts/Core/LinkBus.hpp>

#include <sstream>

namespace Wsts {

LinkBus::~LinkBus() {
    this->stop();
}

bool LinkBus::get(const std::string& key, std::string& value) {
    return LinkTimer::isKey(key) && m_timer.get(key, value);
}

bool LinkBus::set(const std::string& key, const std::string& value) {
    // The timing may change while the bus runs: it holds for what is sent from then on
    if (LinkTimer::isKey(key)) {
        return m_timer.set(key, value);
    }
    if (m_started) {
        return false;  // configured before it starts
    }
    if (key == "endpoint") {
        m_endpoint = value;
    } else if (key == "link") {
        m_name = value;
    } else if (key == "role") {
        return value == "master";
    } else if (key == "branches") {
        std::vector<Branch> branches;
        std::stringstream names(value);
        std::string board;
        while (std::getline(names, board, ',')) {
            if (board.empty()) {
                return false;
            }
            for (const Branch& other : branches) {
                if (other.board == board) {
                    return false;  // each board once
                }
            }
            branches.push_back(Branch{board, std::unique_ptr<LinkByteStream>(new LinkByteStream())});
        }
        if (branches.empty()) {
            return false;
        }
        m_branches = std::move(branches);
    } else if (key == "line") {
        m_lineName = value;
    } else if (key == "duplex" && (value == "half" || value == "full")) {
        m_halfDuplex = (value == "half");
    } else if (key.compare(0, 8, "address.") == 0 && key.size() > 8) {
        m_addresses[key.substr(8)] = value;
    } else {
        return false;
    }
    return true;
}

void LinkBus::start() {
    if (m_started) {
        return;
    }
    m_started = true;
    LinkLine* line = (!m_lineName.empty() && m_line.open(linkPath(m_lineName, ".line"))) ? &m_line : nullptr;
    for (Branch& branch : m_branches) {
        LinkByteStream& link = *branch.link;
        (void)link.set("endpoint", m_endpoint);
        (void)link.set("link", m_name + "." + branch.board);
        (void)link.set("role", "listen");
        link.joinBus(m_timer, line, m_name + "." + branch.board);
        const auto address = m_addresses.find(branch.board);
        if (address != m_addresses.end()) {
            (void)link.set("address", address->second);
        }
        link.start();
    }
}

void LinkBus::stop() {
    if (!m_started) {
        return;
    }
    for (Branch& branch : m_branches) {
        branch.link->stop();
    }
    m_started = false;
}

void LinkBus::onBytes(const Bytes& tx, ByteSink& reply) {
    (void)reply;
    std::lock_guard<std::mutex> lock(m_sendMutex);
    // One transmission, whatever the number of boards
    LinkStamp stamp;
    if (!m_timer.plan(tx.size(), stamp)) {
        return;  // no room in the transmit buffer: counted by the timer
    }
    if (m_halfDuplex) {
        m_line.transmit(LinkLine::MASTER, stamp);  // full duplex: on a pair of its own
    }
    // Every board hears what the master sends, as on the wire; each filters for itself
    for (Branch& branch : m_branches) {
        branch.link->transmit(tx, stamp);
    }
}

LinkByteStream* LinkBus::branch(const std::string& board) {
    for (Branch& branch : m_branches) {
        if (branch.board == board) {
            return branch.link.get();
        }
    }
    return nullptr;
}

std::size_t LinkBus::up() const {
    std::size_t count = 0;
    for (const Branch& branch : m_branches) {
        count += branch.link->up() ? 1 : 0;
    }
    return count;
}

}  // namespace Wsts
