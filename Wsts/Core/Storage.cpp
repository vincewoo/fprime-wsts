// ======================================================================
// \title  Storage.cpp
// \brief  Faults of the storage flight software keeps its files on
// ======================================================================
#include <Wsts/Core/Storage.hpp>

#include <algorithm>
#include <cerrno>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <vector>

#include <dirent.h>
#include <sys/stat.h>
#include <unistd.h>

#include <Wsts/Core/Boot.hpp>
#include <Wsts/Core/Bus.hpp>

namespace Wsts {

namespace {

const std::string PREFIX = "file:";
const std::string OPENING = ":open";
const char* const INDEX = "/index";

bool fileSize(const std::string& host, std::uint64_t& size) {
    struct stat status = {};
    if (::stat(host.c_str(), &status) != 0 || !S_ISREG(status.st_mode)) {
        return false;
    }
    size = static_cast<std::uint64_t>(status.st_size);
    return true;
}

//! The first `size` bytes of `from`, as the whole content of `to`
bool copyBytes(const std::string& from, const std::string& to, std::uint64_t size) {
    std::ifstream in(from, std::ios::binary);
    std::ofstream out(to, std::ios::binary | std::ios::trunc);
    std::vector<char> block(65536);
    while (size > 0 && in && out) {
        (void)in.read(block.data(), static_cast<std::streamsize>(std::min<std::uint64_t>(size, block.size())));
        const std::streamsize got = in.gcount();
        if (got <= 0) {
            break;
        }
        (void)out.write(block.data(), got);
        size -= static_cast<std::uint64_t>(got);
    }
    out.close();
    return size == 0 && !out.fail();
}

}  // namespace

Storage& Storage::get() {
    // Never destroyed, as Control: files are closed by the destructors of static objects
    static Storage* storage = new Storage;
    return *storage;
}

bool Storage::isTarget(const std::string& target, std::string& pattern, bool& opening) {
    if (target.compare(0, PREFIX.size(), PREFIX) != 0) {
        return false;
    }
    pattern = target.substr(PREFIX.size());
    opening = pattern.size() >= OPENING.size() &&
              pattern.compare(pattern.size() - OPENING.size(), OPENING.size(), OPENING) == 0;
    if (opening) {
        pattern.resize(pattern.size() - OPENING.size());
    }
    return true;
}

bool Storage::matches(const std::string& pattern, const std::string& path) {
    std::size_t p = 0;
    std::size_t at = 0;
    std::size_t star = std::string::npos;  // the last `*`, and where what it stands for ends
    std::size_t resume = 0;
    while (at < path.size()) {
        if (p < pattern.size() && pattern[p] == '*') {
            star = p++;
            resume = at;
        } else if (p < pattern.size() && pattern[p] == path[at]) {
            p++;
            at++;
        } else if (star != std::string::npos) {
            p = star + 1;
            at = ++resume;
        } else {
            return false;
        }
    }
    while (p < pattern.size() && pattern[p] == '*') {
        p++;
    }
    return p == pattern.size();
}

// ----------------------------------------------------------------------
// Open files
// ----------------------------------------------------------------------

void Storage::opened(int descriptor, const Open& file) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_open[descriptor] = file;
}

void Storage::duplicated(int from, int to) {
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto found = m_open.find(from);
    if (found != m_open.end()) {
        const Open file = found->second;
        m_open[to] = file;
    }
}

void Storage::closed(int descriptor) {
    std::lock_guard<std::mutex> lock(m_mutex);
    (void)m_open.erase(descriptor);
}

bool Storage::find(int descriptor, Open& file) {
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto found = m_open.find(descriptor);
    if (found == m_open.end()) {
        return false;
    }
    file = found->second;
    return true;
}

// ----------------------------------------------------------------------
// Damage from outside
// ----------------------------------------------------------------------

namespace {
//! The host's file of a path that an action names, and its size
bool locate(Storage::Mapper mapper, const std::string& path, std::string& canonical, std::string& host,
            std::uint64_t& size, std::string& error) {
    if (mapper == nullptr) {
        error = "flight software here has no files of the simulation";
        return false;
    }
    if (path.empty() || !mapper(path, canonical, host)) {
        error = "'" + path + "' cannot name a file of flight software";
        return false;
    }
    if (!fileSize(host, size)) {
        error = "flight software has no file '" + canonical + "'";
        return false;
    }
    return true;
}
}  // namespace

bool Storage::corrupt(const std::string& path, std::int64_t offset, std::uint64_t count, std::uint8_t mask,
                      std::string& error) {
    std::string canonical;
    std::string host;
    std::uint64_t size = 0;
    if (!locate(m_mapper, path, canonical, host, size, error)) {
        return false;
    }
    if (count == 0 || mask == 0) {
        error = "file_corrupt: count and mask must be at least 1";
        return false;
    }
    const std::int64_t begin = (offset < 0) ? static_cast<std::int64_t>(size) + offset : offset;
    if (begin < 0 || static_cast<std::uint64_t>(begin) >= size || count > size - static_cast<std::uint64_t>(begin)) {
        error = "'" + canonical + "' has " + std::to_string(size) + " bytes: there are not " + std::to_string(count) +
                " at offset " + std::to_string(offset);
        return false;
    }
    std::fstream file(host, std::ios::binary | std::ios::in | std::ios::out);
    std::vector<char> bytes(static_cast<std::size_t>(count));
    (void)file.seekg(begin);
    (void)file.read(bytes.data(), static_cast<std::streamsize>(bytes.size()));
    for (char& byte : bytes) {
        byte = static_cast<char>(static_cast<std::uint8_t>(byte) ^ mask);
    }
    (void)file.seekp(begin);
    (void)file.write(bytes.data(), static_cast<std::streamsize>(bytes.size()));
    file.close();
    if (file.fail()) {
        error = "cannot change " + host;
        return false;
    }
    return true;
}

bool Storage::truncate(const std::string& path, std::uint64_t size, std::string& error) {
    std::string canonical;
    std::string host;
    std::uint64_t before = 0;
    if (!locate(m_mapper, path, canonical, host, before, error)) {
        return false;
    }
    if (size > before) {
        error = "'" + canonical + "' has " + std::to_string(before) + " bytes, fewer than " + std::to_string(size);
        return false;
    }
    if (::truncate(host.c_str(), static_cast<off_t>(size)) != 0) {
        error = host + ": " + std::strerror(errno);
        return false;
    }
    Bus::get().fileFreed(canonical, before - size);
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto found = m_unsynced.find(host);
    if (found != m_unsynced.end() && found->second.size > size) {
        found->second.size = size;
        this->writeIndex();
    }
    return true;
}

// ----------------------------------------------------------------------
// Unsynced data
// ----------------------------------------------------------------------

std::string Storage::directory() {
    const std::string& boot = Boot::get().path();
    return boot.empty() ? "" : boot + ".unsynced";
}

bool Storage::tracked(const std::string& path) {
    return Boot::get().supervised() && Bus::get().fileUnsynced(path);
}

void Storage::willWrite(const Open& file, std::uint64_t offset, std::uint64_t size) {
    if (!this->tracked(file.path)) {
        return;
    }
    std::lock_guard<std::mutex> lock(m_mutex);
    auto found = m_unsynced.find(file.host);
    const bool added = found == m_unsynced.end();
    if (added) {
        found = m_unsynced.emplace(file.host, Unsynced{file.path, size, ""}).first;
    }
    Unsynced& entry = found->second;
    const bool overwrites = entry.copy.empty() && offset < entry.size;
    if (overwrites) {
        // Up to here nothing but bytes after these has been written
        (void)::mkdir(directory().c_str(), 0755);
        const std::string copy = std::to_string(++m_copies);
        if (copyBytes(file.host, directory() + "/" + copy, entry.size)) {
            entry.copy = copy;
        } else {
            std::fprintf(stderr, "[WSTS] storage: no copy of %s could be made: a reset does not lose what is written "
                                 "over it\n", file.path.c_str());
        }
    }
    if (added || overwrites) {
        this->writeIndex();
    }
}

void Storage::truncated(const Open& file) {
    if (!this->tracked(file.path)) {
        return;
    }
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto found = m_unsynced.find(file.host);
    if (found != m_unsynced.end()) {
        this->drop(found);
    }
    m_unsynced[file.host] = Unsynced{file.path, 0, ""};
    this->writeIndex();
}

void Storage::drop(std::map<std::string, Unsynced>::iterator entry) {
    if (!entry->second.copy.empty()) {
        (void)::unlink((directory() + "/" + entry->second.copy).c_str());
    }
    (void)m_unsynced.erase(entry);
}

void Storage::synced(const std::string& host) {
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto found = m_unsynced.find(host);
    if (found != m_unsynced.end()) {
        this->drop(found);
        this->writeIndex();
    }
}

void Storage::removed(const std::string& host) {
    this->synced(host);  // there is nothing left to put back
}

void Storage::renamed(const std::string& fromHost, const std::string& toPath, const std::string& toHost) {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (m_unsynced.empty() || fromHost == toHost) {
        return;
    }
    const auto replaced = m_unsynced.find(toHost);
    if (replaced != m_unsynced.end()) {
        this->drop(replaced);
    }
    std::map<std::string, Unsynced> moved;
    for (auto it = m_unsynced.begin(); it != m_unsynced.end();) {
        const std::string& host = it->first;
        const bool itself = host == fromHost;
        if (itself || host.compare(0, fromHost.size() + 1, fromHost + "/") == 0) {
            const std::string rest = host.substr(fromHost.size());
            it->second.path = toPath + rest;
            moved[toHost + rest] = it->second;
            it = m_unsynced.erase(it);
        } else {
            ++it;
        }
    }
    m_unsynced.insert(moved.begin(), moved.end());
    this->writeIndex();
}

void Storage::faultsChanged() {
    std::lock_guard<std::mutex> lock(m_mutex);
    bool changed = false;
    for (auto it = m_unsynced.begin(); it != m_unsynced.end();) {
        const auto entry = it++;
        if (!Bus::get().fileUnsynced(entry->second.path)) {
            this->drop(entry);
            changed = true;
        }
    }
    if (changed) {
        this->writeIndex();
    }
}

void Storage::writeIndex() {
    // Whole or not at all: the process may end at any moment
    (void)::mkdir(directory().c_str(), 0755);
    const std::string path = directory() + INDEX;
    {
        std::ofstream file(path + ".new", std::ios::trunc);
        for (const auto& entry : m_unsynced) {
            JsonObj line;
            line.set("host", entry.first).set("path", entry.second.path).set("copy", entry.second.copy);
            file << line.setNum("size", static_cast<std::int64_t>(entry.second.size)).dump() << "\n";
        }
    }
    (void)std::rename((path + ".new").c_str(), path.c_str());
}

void Storage::readIndex(std::map<std::string, Unsynced>& entries) {
    std::ifstream file(directory() + INDEX);
    std::string line;
    while (std::getline(file, line)) {
        JsonObj entry;
        std::string error;
        if (entry.parse(line, error)) {
            entries[entry.str("host")] = Unsynced{entry.str("path"), entry.unum("size"), entry.str("copy")};
        }
    }
}

void Storage::rollBack() {
    if (directory().empty()) {
        return;
    }
    std::map<std::string, Unsynced> entries;
    if (Boot::get().number() > 1) {
        this->readIndex(entries);
    }
    for (const auto& found : entries) {
        const std::string& host = found.first;
        const Unsynced& entry = found.second;
        std::uint64_t size = 0;
        if (!Bus::get().fileUnsynced(entry.path) || !fileSize(host, size)) {
            continue;
        }
        if (entry.copy.empty() && size <= entry.size) {
            continue;  // nothing was written after all
        }
        // A copy may be longer than what is left of the file, if it was truncated from outside
        const bool done = entry.copy.empty()
                              ? ::truncate(host.c_str(), static_cast<off_t>(entry.size)) == 0
                              : copyBytes(directory() + "/" + entry.copy, host, entry.size);
        if (!done) {
            std::fprintf(stderr, "[WSTS] storage: cannot put %s back as it was synced\n", host.c_str());
            continue;
        }
        std::fprintf(stderr, "[WSTS] storage: what was written to %s since its last sync is lost: it had %llu bytes, "
                             "and has %llu\n", entry.path.c_str(), static_cast<unsigned long long>(size),
                     static_cast<unsigned long long>(entry.size));
        if (size > entry.size) {
            Bus::get().fileFreed(entry.path, size - entry.size);
        }
        Bus::get().fileLost(entry.path);
    }
    // Nothing is left of the last boot, or of an earlier run
    if (DIR* listing = ::opendir(directory().c_str())) {
        while (const dirent* file = ::readdir(listing)) {
            if (file->d_name[0] != '.') {
                (void)::unlink((directory() + "/" + file->d_name).c_str());
            }
        }
        (void)::closedir(listing);
        (void)::rmdir(directory().c_str());
    }
}

void Storage::reset() {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_open.clear();
    m_unsynced.clear();
    m_copies = 0;
}

}  // namespace Wsts
