// ======================================================================
// \title  LinkLine.cpp
// \brief  The one line the ends of a bus link share
// ======================================================================
#include <Wsts/Core/LinkLine.hpp>

#include <fcntl.h>
#include <sys/file.h>
#include <sys/mman.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <utility>
#include <vector>

#include <Wsts/Core/Activity.hpp>

namespace Wsts {

struct LinkLine::Slot {
    std::uint64_t startNs;
    std::uint64_t durationNs;
    std::uint64_t hostStartNs;
    std::uint64_t hostDurationNs;
    std::uint64_t sender;
};

struct LinkLine::Ring {
    std::uint64_t count;  //!< transmissions so far
    Slot slots[SLOTS];
};

namespace {

//! Holds the file's lock
class Locked {
  public:
    explicit Locked(int fd) : m_fd(fd) {
        const Activity::OwnWait wait;
        while (::flock(m_fd, LOCK_EX) != 0 && errno == EINTR) {
        }
    }
    ~Locked() { (void)::flock(m_fd, LOCK_UN); }
    Locked(const Locked&) = delete;
    Locked& operator=(const Locked&) = delete;

  private:
    int m_fd;
};

//! A number that looks random and depends on nothing but its arguments (splitmix64)
std::uint64_t mix(std::uint64_t seed, std::uint64_t index) {
    std::uint64_t z = seed + (index + 1) * 0x9E3779B97F4A7C15ull;
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBull;
    return z ^ (z >> 31);
}

}  // namespace

std::string linkPath(const std::string& name, const std::string& suffix) {
    if (name.find('/') != std::string::npos) {
        return name;
    }
    const char* directory = std::getenv("WSTS_LINK_DIR");
    return std::string(directory == nullptr ? "." : directory) + "/" + name + suffix;
}

LinkLine::~LinkLine() {
    this->close();
}

std::uint32_t LinkLine::sender(const std::string& name) {
    std::uint32_t hash = 2166136261u;  // FNV-1a
    for (const char c : name) {
        hash = (hash ^ static_cast<std::uint8_t>(c)) * 16777619u;
    }
    return hash == MASTER ? 1 : hash;
}

bool LinkLine::open(const std::string& path) {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (m_ring != nullptr) {
        return true;
    }
    const int fd = ::open(path.c_str(), O_RDWR | O_CREAT | O_CLOEXEC, 0600);
    // Whichever end is first makes the file; its new bytes are zeros
    void* memory = MAP_FAILED;
    if (fd >= 0 && ::ftruncate(fd, static_cast<off_t>(sizeof(Ring))) == 0) {
        memory = ::mmap(nullptr, sizeof(Ring), PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    }
    if (memory == MAP_FAILED) {
        std::fprintf(stderr, "[WSTS] bus line %s: %s: collisions are not simulated\n", path.c_str(),
                     std::strerror(errno));
        if (fd >= 0) {
            (void)::close(fd);
        }
        return false;
    }
    m_fd = fd;
    m_ring = static_cast<Ring*>(memory);
    return true;
}

void LinkLine::close() {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (m_ring != nullptr) {
        (void)::munmap(m_ring, sizeof(Ring));
        (void)::close(m_fd);
        m_ring = nullptr;
        m_fd = -1;
    }
}

void LinkLine::transmit(std::uint32_t sender, const LinkStamp& stamp) {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (m_ring == nullptr || (stamp.durationNs == 0 && stamp.hostDurationNs == 0)) {
        return;
    }
    const Locked locked(m_fd);
    m_ring->slots[m_ring->count % SLOTS] =
        Slot{stamp.startNs, stamp.durationNs, stamp.hostStartNs, stamp.hostDurationNs, sender};
    m_ring->count++;
}

bool LinkLine::garble(std::uint32_t sender, const LinkStamp& stamp, bool simulated, Bytes& data) {
    const std::uint64_t start = simulated ? stamp.startNs : stamp.hostStartNs;
    const std::uint64_t duration = simulated ? stamp.durationNs : stamp.hostDurationNs;
    if (duration == 0 || data.empty()) {
        return false;
    }
    std::vector<std::pair<std::uint64_t, std::uint64_t>> others;  // [start, end) of what overlapped it
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        if (m_ring == nullptr) {
            return false;
        }
        const Locked locked(m_fd);
        const std::size_t used = static_cast<std::size_t>(std::min(m_ring->count, std::uint64_t{SLOTS}));
        for (std::size_t i = 0; i < used; i++) {
            const Slot& slot = m_ring->slots[i];
            const std::uint64_t from = simulated ? slot.startNs : slot.hostStartNs;
            const std::uint64_t to = from + (simulated ? slot.durationNs : slot.hostDurationNs);
            if (slot.sender != sender && from < to && from < start + duration && start < to) {
                others.emplace_back(from, to);
            }
        }
    }
    if (others.empty()) {
        return false;
    }
    const double perByte = static_cast<double>(duration) / static_cast<double>(data.size());
    const std::uint64_t seed = mix(start, sender);
    for (std::size_t i = 0; i < data.size(); i++) {
        const std::uint64_t from = start + static_cast<std::uint64_t>(static_cast<double>(i) * perByte);
        const std::uint64_t to = std::max(from + 1, start + static_cast<std::uint64_t>(static_cast<double>(i + 1) * perByte));
        const bool hit = std::any_of(others.begin(), others.end(), [from, to](const auto& other) {
            return other.first < to && from < other.second;
        });
        if (hit) {
            // Never left as it was: 1 to 255
            data[i] = static_cast<std::uint8_t>(data[i] ^ (mix(seed, i) % 255 + 1));
        }
    }
    return true;
}

}  // namespace Wsts
