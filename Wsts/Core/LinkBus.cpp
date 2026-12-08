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

bool LinkBus::set(const std::string& key, const std::string& value) {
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
    for (Branch& branch : m_branches) {
        LinkByteStream& link = *branch.link;
        (void)link.set("endpoint", m_endpoint);
        (void)link.set("link", m_name + "." + branch.board);
        (void)link.set("role", "listen");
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
    // Every board hears what the master sends, as on the wire; each filters for itself
    for (Branch& branch : m_branches) {
        branch.link->onBytes(tx, reply);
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
