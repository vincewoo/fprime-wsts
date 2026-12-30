// ======================================================================
// \title  Bus.cpp
// \brief  WSTS simulation backplane implementation
// ======================================================================
#include <Wsts/Core/Bus.hpp>

#include <Wsts/Core/Activity.hpp>
#include <Wsts/Core/Storage.hpp>

#include <algorithm>
#include <cctype>
#include <cmath>
#include <chrono>
#include <thread>

namespace Wsts {

namespace {

const char* const KIND_NAMES[] = {"drop", "corrupt", "delay", "duplicate", "error", "stuck", "bit_errors", "burst_errors",
                                 "slow", "full", "cut_off", "unsynced"};
const char* const DIR_NAMES[] = {"both", "to_device", "to_flight"};

std::string lower(const std::string& in) {
    std::string out = in;
    for (char& c : out) {
        c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    }
    return out;
}

bool isErrorFault(FaultKind kind) {
    return kind == FaultKind::BIT_ERRORS || kind == FaultKind::BURST_ERRORS;
}

std::uint64_t splitmix(std::uint64_t& state) {
    std::uint64_t z = (state += 0x9E3779B97F4A7C15ull);
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBull;
    return z ^ (z >> 31);
}

//! Distance to the next error: exponential with the given mean, at least 1
std::uint64_t nextGap(std::uint64_t& rng, std::uint32_t mean) {
    const double u = (static_cast<double>(splitmix(rng) >> 11) + 0.5) / 9007199254740992.0;  // (0, 1)
    const double gap = -std::log(u) * static_cast<double>(mean == 0 ? 1 : mean);
    return gap < 1.0 ? 1 : (gap > 1e18 ? 1000000000000000000ull : static_cast<std::uint64_t>(gap));
}

void corrupt(Bytes& data, std::uint8_t mask) {
    for (std::uint8_t& b : data) {
        b = static_cast<std::uint8_t>(b ^ mask);
    }
}

//! Little-endian bytes of a register value, as many as the access is wide
Bytes registerBytes(std::uint64_t value, unsigned width) {
    Bytes bytes(width, 0);
    for (unsigned i = 0; i < width && i < 8; i++) {
        bytes[i] = static_cast<std::uint8_t>(value >> (8 * i));
    }
    return bytes;
}

std::uint64_t widthMask(unsigned width) {
    return (width >= 8) ? ~0ull : ((1ull << (8 * width)) - 1);
}

//! Whether what comes to flight software is sent by a device on the endpoint, which needs power for
//! it, and not by a test or a recording
bool fromDevice(const std::string& src) {
    return src != "inject" && src != "replay";
}

bool isFileTarget(const std::string& target) {
    return target.compare(0, 5, "file:") == 0;
}

//! Whether a fault armed on `armed` acts on `target`: the same name, or files that it names
bool aimedAt(const std::string& armed, const std::string& target) {
    if (armed == target) {
        return true;
    }
    std::string pattern;
    std::string path;
    bool opening = false;
    bool opened = false;
    return isFileTarget(target) && Storage::isTarget(armed, pattern, opening) &&
           Storage::isTarget(target, path, opened) && opening == opened && Storage::matches(pattern, path);
}

void delay(std::uint32_t ms) {
    if (ms > 0) {
        std::this_thread::sleep_for(std::chrono::milliseconds(ms));
    }
}

}  // namespace

const char* faultKindName(FaultKind kind) {
    return KIND_NAMES[static_cast<std::uint8_t>(kind) % FAULT_KINDS];
}

bool faultKindFromName(const std::string& name, FaultKind& kind) {
    const std::string n = lower(name);
    for (std::uint8_t i = 0; i < FAULT_KINDS; i++) {
        if (n == KIND_NAMES[i] || n == std::to_string(i)) {
            kind = static_cast<FaultKind>(i);
            return true;
        }
    }
    return false;
}

const char* faultDirName(FaultDir dir) {
    return DIR_NAMES[static_cast<std::uint8_t>(dir) % 3];
}

bool faultDirFromName(const std::string& name, FaultDir& dir) {
    const std::string n = lower(name);
    for (std::uint8_t i = 0; i < 3; i++) {
        if (n == DIR_NAMES[i] || n == std::to_string(i)) {
            dir = static_cast<FaultDir>(i);
            return true;
        }
    }
    return false;
}

JsonObj Record::toJson() const {
    JsonObj obj;
    obj.setNum("tick", static_cast<std::int64_t>(tick)).set("rec", type).set("endpoint", endpoint).set("src", src);
    if (type == "bs_tx" || type == "bs_rx" || type == "pkt_rx") {
        obj.set("data", toHex(data));
    } else if (type == "pkt_tx") {
        // The logical address it was routed to; none for a packet without one
        obj.set("data", toHex(data)).setNum("status", status);
        if (addr <= 0xFF) {
            obj.setNum("addr", static_cast<std::int64_t>(addr));
        }
    } else if (type == "i2c") {
        obj.setNum("addr", static_cast<std::int64_t>(addr)).set("write", toHex(data)).set("read", toHex(rdata));
        obj.setNum("status", status);
    } else if (type == "spi") {
        obj.set("write", toHex(data)).set("read", toHex(rdata)).setNum("status", status);
    } else if (type == "reg_rd") {
        // The offset is a quoted hex string: it may use all 64 bits
        obj.setHex("offset", addr).setNum("width", static_cast<std::int64_t>(rdata.size()));
        obj.set("read", toHex(rdata)).setNum("status", status);
    } else if (type == "reg_wr") {
        obj.setHex("offset", addr).setNum("width", static_cast<std::int64_t>(data.size()));
        obj.set("write", toHex(data)).setNum("status", status);
    } else if (type == "reg_irq") {
        obj.setNum("number", static_cast<std::int64_t>(addr));
    } else {
        obj.setBool("level", level);
    }
    return obj;
}

//! Sink handed to byte stream devices so that replies flow back through the bus
class Bus::ReplySink : public ByteSink {
  public:
    ReplySink(Bus& bus, const std::string& endpoint) : m_bus(bus), m_endpoint(endpoint) {}
    void send(const Bytes& data) override { m_bus.byteStreamInject(m_endpoint, data, "model"); }

  private:
    Bus& m_bus;
    const std::string& m_endpoint;
};

//! Sink handed to packet devices so that their replies flow back through the bus
class Bus::PacketReplySink : public PacketSink {
  public:
    PacketReplySink(Bus& bus, const std::string& endpoint) : m_bus(bus), m_endpoint(endpoint) {}
    void send(const Bytes& packet) override { m_bus.packetInject(m_endpoint, packet, "model"); }

  private:
    Bus& m_bus;
    const std::string& m_endpoint;
};

constexpr std::uint32_t Bus::WHOLE_ENDPOINT;

Bus& Bus::get() {
    // Never destroyed: surrogates unbind from it in their destructors, which run when a deployment keeps its
    // components in globals, after function-local statics are gone
    static Bus* bus = new Bus;
    return *bus;
}

Bus::Endpoint& Bus::endpointLocked(const std::string& name) {
    return m_endpoints[name];
}

void Bus::bindByteStream(const std::string& endpoint, RxHandler handler) {
    std::lock_guard<std::mutex> lock(m_mutex);
    this->endpointLocked(endpoint).rx = std::move(handler);
}

void Bus::bindGpio(const std::string& endpoint, EdgeHandler handler) {
    std::lock_guard<std::mutex> lock(m_mutex);
    this->endpointLocked(endpoint).edge = std::move(handler);
}

void Bus::bindRegister(const std::string& endpoint, InterruptHandler handler) {
    std::lock_guard<std::mutex> lock(m_mutex);
    this->endpointLocked(endpoint).irq = std::move(handler);
}

void Bus::bindPacket(const std::string& endpoint, RxHandler handler) {
    std::lock_guard<std::mutex> lock(m_mutex);
    this->endpointLocked(endpoint).packetRx = std::move(handler);
}

void Bus::unbind(const std::string& endpoint) {
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto it = m_endpoints.find(endpoint);
    if (it != m_endpoints.end()) {
        it->second.rx = nullptr;
        it->second.edge = nullptr;
        it->second.irq = nullptr;
        it->second.packetRx = nullptr;
    }
}

void Bus::attachByteStream(const std::string& endpoint, ByteStreamDevice* device) {
    std::lock_guard<std::mutex> lock(m_mutex);
    this->endpointLocked(endpoint).byteStream = device;
}

void Bus::attachI2c(const std::string& endpoint, std::uint32_t addr, I2cDevice* device) {
    std::lock_guard<std::mutex> lock(m_mutex);
    this->endpointLocked(endpoint).i2c[addr] = device;
}

void Bus::attachSpi(const std::string& endpoint, SpiDevice* device) {
    std::lock_guard<std::mutex> lock(m_mutex);
    this->endpointLocked(endpoint).spi = device;
}

void Bus::attachGpio(const std::string& endpoint, GpioDevice* device) {
    std::lock_guard<std::mutex> lock(m_mutex);
    this->endpointLocked(endpoint).gpio = device;
}

RegisterDevice* Bus::attachRegister(const std::string& endpoint, RegisterDevice* device) {
    std::lock_guard<std::mutex> lock(m_mutex);
    Endpoint& ep = this->endpointLocked(endpoint);
    RegisterDevice* previous = ep.reg;
    ep.reg = device;
    return previous;
}

void Bus::replaceRegister(const std::string& endpoint, RegisterDevice* device, RegisterDevice* replacement) {
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto it = m_endpoints.find(endpoint);
    if (it != m_endpoints.end() && it->second.reg == device) {
        it->second.reg = replacement;
    }
}

bool Bus::registerIsRemote(const std::string& endpoint) {
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto it = m_endpoints.find(endpoint);
    return it != m_endpoints.end() && it->second.reg != nullptr && it->second.reg->remote();
}

void Bus::detach(const std::string& endpoint) {
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto it = m_endpoints.find(endpoint);
    if (it != m_endpoints.end()) {
        it->second.byteStream = nullptr;
        it->second.i2c.clear();
        it->second.spi = nullptr;
        it->second.gpio = nullptr;
        it->second.reg = nullptr;
        it->second.packet.clear();
    }
}

void Bus::detachByteStream(const std::string& endpoint, ByteStreamDevice* device) {
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto it = m_endpoints.find(endpoint);
    if (it != m_endpoints.end() && it->second.byteStream == device) {
        it->second.byteStream = nullptr;
    }
}

void Bus::detachI2c(const std::string& endpoint, std::uint32_t addr, I2cDevice* device) {
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto it = m_endpoints.find(endpoint);
    if (it == m_endpoints.end()) {
        return;
    }
    const auto deviceIt = it->second.i2c.find(addr);
    if (deviceIt != it->second.i2c.end() && deviceIt->second == device) {
        it->second.i2c.erase(deviceIt);
    }
}

void Bus::detachSpi(const std::string& endpoint, SpiDevice* device) {
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto it = m_endpoints.find(endpoint);
    if (it != m_endpoints.end() && it->second.spi == device) {
        it->second.spi = nullptr;
    }
}

void Bus::detachGpio(const std::string& endpoint, GpioDevice* device) {
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto it = m_endpoints.find(endpoint);
    if (it != m_endpoints.end() && it->second.gpio == device) {
        it->second.gpio = nullptr;
    }
}

PacketDevice* Bus::attachPacket(const std::string& endpoint, std::uint32_t addr, PacketDevice* device) {
    std::lock_guard<std::mutex> lock(m_mutex);
    std::map<std::uint32_t, PacketDevice*>& nodes = this->endpointLocked(endpoint).packet;
    const auto it = nodes.find(addr);
    PacketDevice* previous = (it != nodes.end()) ? it->second : nullptr;
    nodes[addr] = device;
    return previous;
}

void Bus::replacePacket(const std::string& endpoint, std::uint32_t addr, PacketDevice* device,
                        PacketDevice* replacement) {
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto it = m_endpoints.find(endpoint);
    if (it == m_endpoints.end()) {
        return;
    }
    const auto node = it->second.packet.find(addr);
    if (node == it->second.packet.end() || node->second != device) {
        return;
    }
    if (replacement != nullptr) {
        node->second = replacement;
    } else {
        it->second.packet.erase(node);
    }
}

void Bus::detachPacket(const std::string& endpoint, std::uint32_t addr, PacketDevice* device) {
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto it = m_endpoints.find(endpoint);
    if (it == m_endpoints.end()) {
        return;
    }
    const auto deviceIt = it->second.packet.find(addr);
    if (deviceIt != it->second.packet.end() && deviceIt->second == device) {
        it->second.packet.erase(deviceIt);
    }
}

bool Bus::packetBound(const std::string& endpoint) {
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto it = m_endpoints.find(endpoint);
    return it != m_endpoints.end() && static_cast<bool>(it->second.packetRx);
}

bool Bus::byteStreamBound(const std::string& endpoint) {
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto it = m_endpoints.find(endpoint);
    return it != m_endpoints.end() && static_cast<bool>(it->second.rx);
}

bool Bus::known(const std::string& endpoint) {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_endpoints.find(endpoint) != m_endpoints.end();
}

std::vector<std::string> Bus::endpoints() {
    std::lock_guard<std::mutex> lock(m_mutex);
    std::vector<std::string> names;
    for (const auto& entry : m_endpoints) {
        names.push_back(entry.first);
    }
    return names;
}

// ----------------------------------------------------------------------
// Faults
// ----------------------------------------------------------------------

std::uint32_t Bus::addFault(const Fault& fault) {
    std::lock_guard<std::mutex> lock(m_mutex);
    Fault copy = fault;
    copy.id = m_nextFaultId++;
    copy.hits = 0;
    if (isErrorFault(copy.kind)) {
        std::uint64_t seed = 0xCBF29CE484222325ull;  // FNV-1a of the endpoint, then the id
        for (const char c : copy.endpoint) {
            seed = (seed ^ static_cast<unsigned char>(c)) * 0x100000001B3ull;
        }
        copy.rng = seed ^ (static_cast<std::uint64_t>(copy.id) << 32);
        copy.untilNext = nextGap(copy.rng, copy.arg);
    }
    m_faults.push_back(copy);
    this->noteFaults();
    return copy.id;
}

std::uint32_t Bus::clearFaults(const std::string& endpoint) {
    std::lock_guard<std::mutex> lock(m_mutex);
    std::uint32_t removed = 0;
    for (auto it = m_faults.begin(); it != m_faults.end();) {
        if (endpoint.empty() || endpoint == "*" || it->endpoint == endpoint) {
            it = m_faults.erase(it);
            removed++;
        } else {
            ++it;
        }
    }
    this->noteFaults();
    return removed;
}

void Bus::noteFaults() {
    m_tasksSlowed.store(std::any_of(m_faults.begin(), m_faults.end(),
                                    [](const Fault& fault) { return fault.kind == FaultKind::SLOW; }));
    m_filesFaulted.store(std::any_of(m_faults.begin(), m_faults.end(),
                                     [](const Fault& fault) { return isFileTarget(fault.endpoint); }));
}

std::vector<Fault>::iterator Bus::hitLocked(std::vector<Fault>::iterator it, std::vector<Hit>& hits, bool last) {
    Fault& fault = *it;
    fault.hits++;
    bool expired = last;
    if (fault.count > 0) {
        fault.count--;
        expired = expired || (fault.count == 0);
    }
    hits.push_back(Hit{fault, fault.hits == 1, expired});
    return expired ? m_faults.erase(it) : it + 1;
}

void Bus::reportHits(const std::vector<Hit>& hits) {
    m_faultHits += hits.size();
    BusObserver* observer = m_observer.load();
    if (observer != nullptr) {
        for (const Hit& hit : hits) {
            observer->onFaultHit(hit.fault, hit.first, hit.expired);
        }
    }
}

std::uint64_t Bus::slowTask(const std::string& task) {
    std::vector<Hit> hits;
    std::uint64_t microseconds = 0;
    {
        const std::string own = taskTarget(task);
        const std::string every = taskTarget("*");
        std::lock_guard<std::mutex> lock(m_mutex);
        for (auto it = m_faults.begin(); it != m_faults.end();) {
            Fault& fault = *it;
            if (fault.kind != FaultKind::SLOW || (fault.endpoint != own && fault.endpoint != every)) {
                ++it;
                continue;
            }
            microseconds += fault.arg;
            it = this->hitLocked(it, hits);
        }
        this->noteFaults();
    }
    this->reportHits(hits);
    return microseconds;
}

std::uint32_t Bus::activeFaults() {
    std::lock_guard<std::mutex> lock(m_mutex);
    return static_cast<std::uint32_t>(m_faults.size());
}

std::vector<Fault> Bus::faults() {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_faults;
}

void Bus::expireFaults(std::uint64_t tick, std::vector<Fault>& expired) {
    std::lock_guard<std::mutex> lock(m_mutex);
    for (auto it = m_faults.begin(); it != m_faults.end();) {
        if (it->expireTick != 0 && tick >= it->expireTick) {
            expired.push_back(*it);
            it = m_faults.erase(it);
        } else {
            ++it;
        }
    }
    this->noteFaults();
}

Bus::Effects Bus::applyFaults(const std::string& endpoint, FaultDir dir, const std::string& also, bool accessOnly) {
    Effects effects;
    std::vector<Hit> hits;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        for (auto it = m_faults.begin(); it != m_faults.end();) {
            Fault& fault = *it;
            const bool dirMatch = (fault.dir == FaultDir::BOTH) || (fault.dir == dir);
            if (!(aimedAt(fault.endpoint, endpoint) || (!also.empty() && aimedAt(fault.endpoint, also))) || !dirMatch ||
                isErrorFault(fault.kind) || isStorageFault(fault.kind) ||
                (accessOnly && fault.kind != FaultKind::ERROR && fault.kind != FaultKind::DELAY)) {
                ++it;  // error faults act on the data, in applyErrors; those of storage in file...()
                continue;
            }
            switch (fault.kind) {
                case FaultKind::DROP:
                    effects.drop = true;
                    break;
                case FaultKind::CORRUPT:
                    effects.corrupt = true;
                    effects.mask = static_cast<std::uint8_t>(effects.mask ^ (fault.arg & 0xFF));
                    effects.wideMask ^= fault.arg;
                    break;
                case FaultKind::DELAY:
                    effects.delayMs += fault.arg;
                    break;
                case FaultKind::DUPLICATE:
                    effects.duplicate = true;
                    break;
                case FaultKind::ERROR:
                    effects.error = true;
                    effects.status = (fault.arg == 0 && !isFileTarget(endpoint)) ? 1 : static_cast<int>(fault.arg);
                    break;
                case FaultKind::STUCK:
                    effects.stuck = true;
                    effects.stuckValue = fault.arg;
                    break;
                case FaultKind::BIT_ERRORS:
                case FaultKind::BURST_ERRORS:
                case FaultKind::SLOW:
                case FaultKind::FULL:
                case FaultKind::CUT_OFF:
                case FaultKind::UNSYNCED:
                    break;
            }
            it = this->hitLocked(it, hits);
        }
        this->noteFaults();
    }
    if (!hits.empty()) {
        if (!isFileTarget(endpoint)) {
            // An endpoint's interrupts ("<endpoint>:irq") count with the endpoint
            const std::size_t irq = endpoint.rfind(":irq");
            const std::string name = (irq != std::string::npos && irq + 4 == endpoint.size()) ? endpoint.substr(0, irq) : endpoint;
            std::lock_guard<std::mutex> lock(m_trafficMutex);
            m_traffic[name].faultHits += hits.size();
        }
        this->reportHits(hits);
    }
    return effects;
}

void Bus::applyErrors(const std::string& endpoint, FaultDir dir, Bytes& data) {
    if (data.empty()) {
        return;
    }
    std::vector<Hit> hits;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        for (auto it = m_faults.begin(); it != m_faults.end();) {
            Fault& fault = *it;
            const bool dirMatch = (fault.dir == FaultDir::BOTH) || (fault.dir == dir);
            if (!aimedAt(fault.endpoint, endpoint) || !dirMatch || !isErrorFault(fault.kind)) {
                ++it;
                continue;
            }
            const bool bits = fault.kind == FaultKind::BIT_ERRORS;
            // In bits or bytes: the errors fall where the stream has got to, across sends
            const std::uint64_t length = bits ? data.size() * 8u : data.size();
            std::uint64_t at = 0;
            bool expired = false;
            while (!expired && fault.untilNext <= length - at) {
                at += fault.untilNext;
                const std::uint64_t place = at - 1;
                if (bits) {
                    data[place / 8] = static_cast<std::uint8_t>(data[place / 8] ^ (0x80u >> (place % 8)));
                } else {
                    const std::uint64_t span = 1 + splitmix(fault.rng) % 16;
                    for (std::uint64_t i = place; i < place + span && i < data.size(); i++) {
                        data[i] = static_cast<std::uint8_t>(splitmix(fault.rng));
                    }
                }
                fault.untilNext = nextGap(fault.rng, fault.arg);
                fault.hits++;
                if (fault.count > 0) {
                    fault.count--;
                    expired = (fault.count == 0);
                }
                hits.push_back(Hit{fault, fault.hits == 1, expired});
            }
            if (!expired) {
                fault.untilNext -= length - at;
            }
            if (expired) {
                it = m_faults.erase(it);
            } else {
                ++it;
            }
        }
        this->noteFaults();
    }
    if (!hits.empty()) {
        if (!isFileTarget(endpoint)) {
            std::lock_guard<std::mutex> lock(m_trafficMutex);
            m_traffic[endpoint].faultHits += hits.size();
        }
        this->reportHits(hits);
    }
}

// ----------------------------------------------------------------------
// Files (Storage.hpp)
// ----------------------------------------------------------------------

Bus::FileOutcome Bus::fileAccess(const std::string& target, FaultDir dir, const std::string& also) {
    const Effects effects = this->applyFaults(target, dir, also, true);
    delay(effects.delayMs);
    FileOutcome outcome;
    outcome.error = effects.error;
    outcome.status = effects.status;
    return outcome;
}

Bus::FileOutcome Bus::fileData(const std::string& path, FaultDir dir, Bytes& data) {
    const std::string target = Storage::target(path);
    const Effects effects = this->applyFaults(target, dir);
    delay(effects.delayMs);
    FileOutcome outcome;
    outcome.error = effects.error;
    outcome.status = effects.status;
    outcome.lost = effects.drop || (effects.stuck && dir == FaultDir::TO_DEVICE);
    if (outcome.error || outcome.lost) {
        return outcome;
    }
    if (effects.stuck) {
        std::fill(data.begin(), data.end(), static_cast<std::uint8_t>(effects.stuckValue));
    }
    if (effects.corrupt) {
        corrupt(data, effects.mask);
    }
    this->applyErrors(target, dir, data);
    return outcome;
}

std::uint64_t Bus::fileGrow(const std::string& path, std::uint64_t bytes, bool whole) {
    if (bytes == 0) {
        return 0;
    }
    const std::string target = Storage::target(path);
    std::uint64_t fits = bytes;
    bool changed = false;
    std::vector<Hit> hits;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        for (const Fault& fault : m_faults) {
            if (fault.kind == FaultKind::FULL && aimedAt(fault.endpoint, target)) {
                fits = std::min<std::uint64_t>(fits, fault.arg);
            }
        }
        if (whole && fits < bytes) {
            fits = 0;
        }
        for (auto it = m_faults.begin(); it != m_faults.end();) {
            if (it->kind != FaultKind::FULL || !aimedAt(it->endpoint, target)) {
                ++it;
                continue;
            }
            const bool refused = it->arg < bytes;
            it->arg -= static_cast<std::uint32_t>(fits);
            changed = changed || fits > 0;
            it = refused ? this->hitLocked(it, hits) : it + 1;
        }
        this->noteFaults();
    }
    this->reportHits(hits);
    BusObserver* observer = m_observer.load();
    if (changed && observer != nullptr) {
        observer->onFaultChanged();
    }
    return fits;
}

void Bus::fileFreed(const std::string& path, std::uint64_t bytes) {
    if (bytes == 0 || !m_filesFaulted.load()) {
        return;
    }
    const std::string target = Storage::target(path);
    bool changed = false;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        for (Fault& fault : m_faults) {
            if (fault.kind == FaultKind::FULL && aimedAt(fault.endpoint, target)) {
                fault.arg = static_cast<std::uint32_t>(std::min<std::uint64_t>(0xFFFFFFFFull, fault.arg + bytes));
                changed = true;
            }
        }
    }
    BusObserver* observer = m_observer.load();
    if (changed && observer != nullptr) {
        observer->onFaultChanged();
    }
}

bool Bus::fileRoom(const std::string& path, std::uint64_t& bytes) {
    // A directory is on the storage that a fault on what is in it is about
    const std::string target = Storage::target(path);
    const std::string inside = target + (path.empty() || path.back() != '/' ? "/" : "");
    bool found = false;
    std::lock_guard<std::mutex> lock(m_mutex);
    for (const Fault& fault : m_faults) {
        if (fault.kind == FaultKind::FULL && (aimedAt(fault.endpoint, target) || aimedAt(fault.endpoint, inside))) {
            bytes = found ? std::min<std::uint64_t>(bytes, fault.arg) : fault.arg;
            found = true;
        }
    }
    return found;
}

std::uint64_t Bus::fileCut(const std::string& path, std::uint64_t bytes, bool& cut) {
    cut = false;
    if (bytes == 0) {
        return 0;
    }
    const std::string target = Storage::target(path);
    std::uint64_t until = bytes;
    bool changed = false;
    std::vector<Hit> hits;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        for (const Fault& fault : m_faults) {
            if (fault.kind == FaultKind::CUT_OFF && aimedAt(fault.endpoint, target) && fault.arg <= until) {
                until = fault.arg;
                cut = true;
            }
        }
        for (auto it = m_faults.begin(); it != m_faults.end();) {
            if (it->kind != FaultKind::CUT_OFF || !aimedAt(it->endpoint, target)) {
                ++it;
                continue;
            }
            it->arg -= static_cast<std::uint32_t>(until);
            changed = true;
            it = (cut && it->arg == 0) ? this->hitLocked(it, hits, true) : it + 1;
        }
        this->noteFaults();
    }
    this->reportHits(hits);
    BusObserver* observer = m_observer.load();
    if (changed && observer != nullptr) {
        observer->onFaultChanged();
    }
    return until;
}

bool Bus::fileUnsynced(const std::string& path) {
    if (!m_filesFaulted.load()) {
        return false;
    }
    const std::string target = Storage::target(path);
    std::lock_guard<std::mutex> lock(m_mutex);
    return std::any_of(m_faults.begin(), m_faults.end(), [&](const Fault& fault) {
        return fault.kind == FaultKind::UNSYNCED && aimedAt(fault.endpoint, target);
    });
}

void Bus::fileLost(const std::string& path) {
    const std::string target = Storage::target(path);
    std::vector<Hit> hits;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        for (auto it = m_faults.begin(); it != m_faults.end();) {
            const bool lost = it->kind == FaultKind::UNSYNCED && aimedAt(it->endpoint, target);
            it = lost ? this->hitLocked(it, hits) : it + 1;
        }
        this->noteFaults();
    }
    this->reportHits(hits);
}

void Bus::emit(Record& record) {
    record.tick = m_tick.load();
    m_transactions++;
    m_bytes += record.data.size() + record.rdata.size();
    if (record.status != 0) {
        m_errors++;
    }
    {
        // Received bytes, input levels and interrupts come to flight software; the rest is
        // what flight software did
        const bool toFlight = (record.type == "bs_rx" || record.type == "gpio_in" || record.type == "reg_irq" ||
                               record.type == "pkt_rx");
        std::lock_guard<std::mutex> lock(m_trafficMutex);
        EndpointTraffic& traffic = m_traffic[record.endpoint];
        traffic.transactions++;
        (toFlight ? traffic.toFlight : traffic.toDevice)++;
        traffic.bytesToDevice += toFlight ? 0 : record.data.size();
        traffic.bytesToFlight += record.rdata.size() + (toFlight ? record.data.size() : 0);
        traffic.errors += (record.status != 0) ? 1 : 0;
        traffic.unanswered += record.unanswered ? 1 : 0;
        traffic.lastTick = record.tick;
        if (record.type == "i2c" || record.type == "reg_rd" || record.type == "reg_wr" ||
            (record.type == "pkt_tx" && record.addr <= 0xFF)) {
            AddressTraffic& at = traffic.byAddress[record.addr];
            at.transactions++;
            at.errors += (record.status != 0) ? 1 : 0;
            at.unanswered += record.unanswered ? 1 : 0;
        }
    }
    BusObserver* observer = m_observer.load();
    if (observer != nullptr) {
        observer->onRecord(record);
    }
}

// ----------------------------------------------------------------------
// Byte stream
// ----------------------------------------------------------------------

int Bus::byteStreamSend(const std::string& endpoint, const Bytes& data) {
    const Effects effects = this->applyFaults(endpoint, FaultDir::TO_DEVICE);
    delay(effects.delayMs);

    Record record;
    record.type = "bs_tx";
    record.endpoint = endpoint;
    record.src = "flight";
    record.data = data;
    if (effects.error) {
        record.status = effects.status;
        this->emit(record);
        return effects.status;
    }
    if (effects.corrupt) {
        corrupt(record.data, effects.mask);
    }
    if (!effects.drop && !effects.stuck) {
        this->applyErrors(endpoint, FaultDir::TO_DEVICE, record.data);
    }
    this->emit(record);
    if (effects.drop || effects.stuck) {
        return 0;
    }
    ByteStreamDevice* device = nullptr;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        const Endpoint& ep = this->endpointLocked(endpoint);
        device = ep.dead(WHOLE_ENDPOINT) ? nullptr : ep.byteStream;  // without power it hears nothing
    }
    // While responses are replayed a model is bypassed; the other end of a link is not
    if (device != nullptr && (!m_replay.load() || device->peer())) {
        ReplySink sink(*this, endpoint);
        device->onBytes(record.data, sink);
        if (effects.duplicate) {
            device->onBytes(record.data, sink);
        }
    }
    return 0;
}

void Bus::deliverToFlight(const std::string& endpoint, Bytes data, const char* src) {
    Record record;
    record.type = "bs_rx";
    record.endpoint = endpoint;
    record.src = src;
    record.data = std::move(data);
    this->emit(record);
    RxHandler handler;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        handler = this->endpointLocked(endpoint).rx;
    }
    if (handler) {
        handler(record.data);
    }
}

void Bus::byteStreamInject(const std::string& endpoint, const Bytes& data, const char* src) {
    Activity::Scope delivery;  // flight handlers may run on the calling thread
    // Recorded model output is replaced by the recording while replaying responses. What a
    // linked element sent is part of that recording too.
    if (m_replay.load() && (std::string(src) == "model" || std::string(src) == "link")) {
        return;
    }
    if (fromDevice(src) && this->dead(endpoint)) {
        return;
    }
    const Effects effects = this->applyFaults(endpoint, FaultDir::TO_FLIGHT);
    delay(effects.delayMs);
    if (effects.drop || effects.error || effects.stuck) {
        return;
    }
    Bytes copy = data;
    if (effects.corrupt) {
        corrupt(copy, effects.mask);
    }
    this->applyErrors(endpoint, FaultDir::TO_FLIGHT, copy);
    this->deliverToFlight(endpoint, copy, src);
    if (effects.duplicate) {
        this->deliverToFlight(endpoint, copy, src);
    }
}

// ----------------------------------------------------------------------
// Packets (SpaceWire)
// ----------------------------------------------------------------------

bool Bus::packetRoute(const Bytes& packet, std::size_t& start, std::uint32_t& logical) {
    // Path address bytes are consumed by the routers on the way; the first byte that is not
    // one is the logical address of the node
    start = 0;
    while (start < packet.size() && packet[start] < PACKET_FIRST_LOGICAL) {
        start++;
    }
    if (start >= packet.size()) {
        return false;
    }
    logical = packet[start];
    return true;
}

int Bus::packetSend(const std::string& endpoint, const Bytes& packet) {
    const Effects effects = this->applyFaults(endpoint, FaultDir::TO_DEVICE);
    delay(effects.delayMs);

    Record record;
    record.type = "pkt_tx";
    record.endpoint = endpoint;
    record.src = "flight";
    record.data = packet;
    record.addr = 0x100;  // none, until routed
    if (effects.error) {
        record.status = effects.status;
        this->emit(record);
        return effects.status;
    }
    if (effects.corrupt) {
        corrupt(record.data, effects.mask);  // addresses too: a corrupted packet may go astray
    }
    if (!effects.drop && !effects.stuck) {
        this->applyErrors(endpoint, FaultDir::TO_DEVICE, record.data);  // addresses too
    }
    std::size_t start = 0;
    std::uint32_t logical = 0;
    const bool routed = packetRoute(record.data, start, logical);
    bool dead = false;  // the node is there and has no power
    PacketDevice* device = nullptr;
    if (routed) {
        record.addr = logical;
        std::lock_guard<std::mutex> lock(m_mutex);
        Endpoint& ep = this->endpointLocked(endpoint);
        auto it = ep.packet.find(logical);
        if (it == ep.packet.end()) {
            it = ep.packet.find(PACKET_ANY_ADDRESS);
        }
        device = (it != ep.packet.end()) ? it->second : nullptr;
        dead = it != ep.packet.end() ? ep.dead(it->first) : ep.dead(WHOLE_ENDPOINT);
    }
    const bool lost = effects.drop || effects.stuck || dead;
    record.unanswered = !lost && device == nullptr;
    this->emit(record);
    if (lost || device == nullptr) {
        return 0;
    }
    // While responses are replayed a model is bypassed; the other end of a link is not
    if (!m_replay.load() || device->peer()) {
        const Bytes delivered(record.data.begin() + static_cast<std::ptrdiff_t>(start), record.data.end());
        PacketReplySink sink(*this, endpoint);
        device->onPacket(delivered, sink);
        if (effects.duplicate) {
            device->onPacket(delivered, sink);
        }
    }
    return 0;
}

void Bus::deliverPacketToFlight(const std::string& endpoint, Bytes packet, const char* src) {
    Record record;
    record.type = "pkt_rx";
    record.endpoint = endpoint;
    record.src = src;
    record.data = std::move(packet);
    this->emit(record);
    RxHandler handler;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        handler = this->endpointLocked(endpoint).packetRx;
    }
    if (handler) {
        handler(record.data);
    }
}

void Bus::packetInject(const std::string& endpoint, const Bytes& packet, const char* src) {
    Activity::Scope delivery;  // flight handlers may run on the calling thread
    // A node's output is replaced by the recording while replaying responses, as a link's is
    if (m_replay.load() && (std::string(src) == "model" || std::string(src) == "link")) {
        return;
    }
    // Here only a network that has no power as a whole: a node without power is not called
    if (fromDevice(src) && this->dead(endpoint)) {
        return;
    }
    const Effects effects = this->applyFaults(endpoint, FaultDir::TO_FLIGHT);
    delay(effects.delayMs);
    if (effects.drop || effects.error || effects.stuck) {
        return;
    }
    Bytes copy = packet;
    if (effects.corrupt) {
        corrupt(copy, effects.mask);
    }
    this->applyErrors(endpoint, FaultDir::TO_FLIGHT, copy);
    this->deliverPacketToFlight(endpoint, copy, src);
    if (effects.duplicate) {
        this->deliverPacketToFlight(endpoint, copy, src);
    }
}

// ----------------------------------------------------------------------
// I2C and SPI
// ----------------------------------------------------------------------

int Bus::i2cTransact(const std::string& endpoint, std::uint32_t addr, const Bytes& write, Bytes& read) {
    const Effects toDevice = this->applyFaults(endpoint, FaultDir::TO_DEVICE);
    delay(toDevice.delayMs);

    Record record;
    record.type = "i2c";
    record.endpoint = endpoint;
    record.src = "flight";
    record.addr = addr;
    record.data = write;

    if (toDevice.error || toDevice.drop) {
        // 2 = I2C_WRITE_ERR: a dropped transaction looks like a failed write to flight software
        record.status = toDevice.error ? toDevice.status : 2;
    } else if (m_replay.load()) {
        std::lock_guard<std::mutex> lock(m_mutex);
        auto& responses = this->endpointLocked(endpoint).replayResponses[addr];
        if (responses.empty()) {
            record.status = 5;  // I2C_OTHER_ERR: recording exhausted
        } else {
            record.status = responses.front().first;
            const Bytes& recorded = responses.front().second;
            for (std::size_t i = 0; i < read.size() && i < recorded.size(); i++) {
                read[i] = recorded[i];
            }
            responses.pop_front();
        }
        record.src = "replay";
    } else {
        I2cDevice* device = nullptr;
        bool jammed = false;
        bool dead = false;
        {
            std::lock_guard<std::mutex> lock(m_mutex);
            Endpoint& ep = this->endpointLocked(endpoint);
            auto it = ep.i2c.find(addr);
            if (it == ep.i2c.end()) {
                it = ep.i2c.find(I2C_ANY_ADDRESS);
            }
            device = (it == ep.i2c.end()) ? nullptr : it->second;
            jammed = ep.jammed > 0;
            dead = (it == ep.i2c.end()) ? ep.dead(WHOLE_ENDPOINT) : ep.dead(it->first);
        }
        if (toDevice.corrupt) {
            corrupt(record.data, toDevice.mask);
        }
        if (jammed) {
            record.status = 5;  // I2C_OTHER_ERR: the lines are held low
        } else {
            // 1 = I2C_ADDRESS_ERR: nothing answers at this address
            record.status = (device == nullptr || dead) ? 1 : device->transact(addr, record.data, read);
            record.unanswered = (device == nullptr && !dead);
        }
    }

    if (record.status == 0 && !read.empty()) {
        const Effects toFlight = this->applyFaults(endpoint, FaultDir::TO_FLIGHT);
        delay(toFlight.delayMs);
        if (toFlight.error || toFlight.drop) {
            record.status = toFlight.error ? toFlight.status : 3;  // 3 = I2C_READ_ERR
        }
        if (toFlight.corrupt) {
            corrupt(read, toFlight.mask);
        }
        if (toFlight.stuck) {
            read.assign(read.size(), static_cast<std::uint8_t>(toFlight.stuckValue & 0xFF));
        }
    }
    record.rdata = read;
    this->emit(record);
    return record.status;
}

int Bus::spiTransfer(const std::string& endpoint, std::uint32_t chip, const Bytes& write, Bytes& read) {
    const std::string own = endpoint + "_" + std::to_string(chip);
    bool there = false;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        const auto it = m_endpoints.find(own);
        // A replay has no devices, but responses where one was
        there = it != m_endpoints.end() && (it->second.spi != nullptr || it->second.replayResponses.count(0) != 0);
    }
    return this->spiTransfer(there ? own : endpoint, write, read);
}

int Bus::spiTransfer(const std::string& endpoint, const Bytes& write, Bytes& read) {
    const Effects toDevice = this->applyFaults(endpoint, FaultDir::TO_DEVICE);
    delay(toDevice.delayMs);

    Record record;
    record.type = "spi";
    record.endpoint = endpoint;
    record.src = "flight";
    record.data = write;

    if (toDevice.error || toDevice.drop) {
        record.status = toDevice.error ? toDevice.status : 4;  // 4 = SPI_WRITE_ERR
    } else if (m_replay.load()) {
        std::lock_guard<std::mutex> lock(m_mutex);
        auto& responses = this->endpointLocked(endpoint).replayResponses[0];
        if (responses.empty()) {
            record.status = 5;  // SPI_OTHER_ERR: recording exhausted
        } else {
            record.status = responses.front().first;
            const Bytes& recorded = responses.front().second;
            for (std::size_t i = 0; i < read.size() && i < recorded.size(); i++) {
                read[i] = recorded[i];
            }
            responses.pop_front();
        }
        record.src = "replay";
    } else {
        SpiDevice* device = nullptr;
        bool dead = false;
        {
            std::lock_guard<std::mutex> lock(m_mutex);
            const Endpoint& ep = this->endpointLocked(endpoint);
            device = ep.spi;
            dead = ep.dead(WHOLE_ENDPOINT);
        }
        if (toDevice.corrupt) {
            corrupt(record.data, toDevice.mask);
        }
        // With no device attached, or one without power, MISO floats: the read comes back as zeros
        record.status = (device == nullptr || dead) ? 0 : device->transfer(record.data, read);
        record.unanswered = (device == nullptr && !dead);
    }

    if (record.status == 0 && !read.empty()) {
        const Effects toFlight = this->applyFaults(endpoint, FaultDir::TO_FLIGHT);
        delay(toFlight.delayMs);
        if (toFlight.error || toFlight.drop) {
            record.status = toFlight.error ? toFlight.status : 5;
        }
        if (toFlight.corrupt) {
            corrupt(read, toFlight.mask);
        }
        if (toFlight.stuck) {
            read.assign(read.size(), static_cast<std::uint8_t>(toFlight.stuckValue & 0xFF));
        }
    }
    record.rdata = read;
    this->emit(record);
    return record.status;
}

void Bus::queueReplayResponse(const std::string& endpoint, std::uint32_t addr, int status, const Bytes& read) {
    std::lock_guard<std::mutex> lock(m_mutex);
    this->endpointLocked(endpoint).replayResponses[addr].emplace_back(status, read);
}

void Bus::setReplay(bool enabled) {
    m_replay.store(enabled);
    if (!enabled) {
        std::lock_guard<std::mutex> lock(m_mutex);
        for (auto& entry : m_endpoints) {
            entry.second.replayResponses.clear();
            entry.second.registerReplay.clear();
        }
    }
}

bool Bus::i2cPoke(const std::string& endpoint, std::uint32_t addr, std::uint8_t reg, std::uint8_t value) {
    I2cDevice* device = nullptr;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        const auto ep = m_endpoints.find(endpoint);
        if (ep == m_endpoints.end()) {
            return false;
        }
        auto it = ep->second.i2c.find(addr);
        if (it == ep->second.i2c.end()) {
            it = ep->second.i2c.find(I2C_ANY_ADDRESS);
        }
        device = (it == ep->second.i2c.end()) ? nullptr : it->second;
    }
    return (device != nullptr) && device->pokeRegister(reg, value);
}

// ----------------------------------------------------------------------
// Registers
// ----------------------------------------------------------------------

int Bus::registerRead(const std::string& endpoint, std::uint64_t offset, unsigned width, std::uint64_t& value) {
    const Effects effects = this->applyFaults(endpoint, FaultDir::TO_FLIGHT);
    delay(effects.delayMs);

    Record record;
    record.type = "reg_rd";
    record.endpoint = endpoint;
    record.src = "flight";
    record.addr = offset;
    value = 0;

    if (width != 4 && width != 8) {
        record.status = RegisterStatus::WIDTH_ERR;
        width = (width > 8 || width == 0) ? 4 : width;
    } else if (effects.error || effects.drop) {
        record.status = effects.error ? effects.status : RegisterStatus::READ_ERR;
    } else if (effects.stuck) {
        value = effects.stuckValue;  // the register is not reached
    } else if (m_replay.load()) {
        std::lock_guard<std::mutex> lock(m_mutex);
        auto& recorded = this->endpointLocked(endpoint).registerReplay[offset];
        if (recorded.empty()) {
            record.status = RegisterStatus::OTHER_ERR;  // recording exhausted
        } else {
            record.status = recorded.front().first;
            value = recorded.front().second;
            recorded.pop_front();
        }
        record.src = "replay";
    } else {
        RegisterDevice* device = nullptr;
        bool dead = false;
        {
            std::lock_guard<std::mutex> lock(m_mutex);
            const Endpoint& ep = this->endpointLocked(endpoint);
            device = ep.reg;
            dead = ep.dead(WHOLE_ENDPOINT);
        }
        // The device is called without the bus lock: it may raise an interrupt from here
        record.status = dead                  ? static_cast<int>(RegisterStatus::NO_POWER)
                        : (device == nullptr) ? static_cast<int>(RegisterStatus::NO_DEVICE)
                                              : device->read(offset, width, value);
        record.unanswered = (record.status == RegisterStatus::NO_DEVICE);
    }
    if (record.status == 0 && effects.corrupt) {
        value ^= effects.wideMask;
    }
    // The port flight software reads through has no status: a failed read is all ones,
    // which is what a bus that nothing answers on usually gives
    value = (record.status == 0) ? (value & widthMask(width)) : widthMask(width);
    record.rdata = registerBytes(value, width);
    this->emit(record);
    return record.status;
}

int Bus::registerWrite(const std::string& endpoint, std::uint64_t offset, unsigned width, std::uint64_t value) {
    const Effects effects = this->applyFaults(endpoint, FaultDir::TO_DEVICE);
    delay(effects.delayMs);

    Record record;
    record.type = "reg_wr";
    record.endpoint = endpoint;
    record.src = "flight";
    record.addr = offset;

    const bool badWidth = (width != 4 && width != 8);
    if (badWidth) {
        width = (width > 8 || width == 0) ? 4 : width;
    }
    if (effects.corrupt) {
        value ^= effects.wideMask;
    }
    value &= widthMask(width);
    record.data = registerBytes(value, width);
    if (badWidth) {
        record.status = RegisterStatus::WIDTH_ERR;
    } else if (effects.error) {
        record.status = effects.status;
    } else if (effects.drop || effects.stuck || m_replay.load()) {
        // Lost on the way, ignored by a stuck register, or the model is bypassed by a
        // replay: flight software cannot tell any of these from a write that arrived
    } else {
        RegisterDevice* device = nullptr;
        bool dead = false;
        {
            std::lock_guard<std::mutex> lock(m_mutex);
            const Endpoint& ep = this->endpointLocked(endpoint);
            device = ep.reg;
            dead = ep.dead(WHOLE_ENDPOINT);
        }
        record.status = dead                  ? static_cast<int>(RegisterStatus::NO_POWER)
                        : (device == nullptr) ? static_cast<int>(RegisterStatus::NO_DEVICE)
                                              : device->write(offset, width, value);
        record.unanswered = (record.status == RegisterStatus::NO_DEVICE);
    }
    this->emit(record);
    return record.status;
}

void Bus::registerInterrupt(const std::string& endpoint, std::uint32_t number, const char* src) {
    Activity::Scope delivery;  // flight handlers may run on the calling thread
    // While responses are replayed the interrupts come from the recording
    if (m_replay.load() && std::string(src) == "model") {
        return;
    }
    if (fromDevice(src) && this->dead(endpoint)) {
        return;
    }
    const Effects effects = this->applyFaults(interruptTarget(endpoint), FaultDir::TO_FLIGHT);
    delay(effects.delayMs);
    if (effects.drop || effects.error || effects.stuck) {
        return;
    }
    if (effects.corrupt) {
        number ^= effects.wideMask;
    }
    InterruptHandler handler;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        handler = this->endpointLocked(endpoint).irq;
    }
    for (int delivery = 0; delivery < (effects.duplicate ? 2 : 1); delivery++) {
        Record record;
        record.type = "reg_irq";
        record.endpoint = endpoint;
        record.src = src;
        record.addr = number;
        this->emit(record);
        if (handler) {
            handler(number);
        }
    }
}

bool Bus::registerPoke(const std::string& endpoint, std::uint64_t offset, std::uint64_t value) {
    RegisterDevice* device = nullptr;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        const auto it = m_endpoints.find(endpoint);
        device = (it == m_endpoints.end()) ? nullptr : it->second.reg;
    }
    return (device != nullptr) && device->poke(offset, value);
}

bool Bus::registerPeek(const std::string& endpoint, std::uint64_t offset, std::uint64_t& value) {
    RegisterDevice* device = nullptr;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        const auto it = m_endpoints.find(endpoint);
        device = (it == m_endpoints.end()) ? nullptr : it->second.reg;
    }
    return (device != nullptr) && device->peek(offset, value);
}

void Bus::queueRegisterReplay(const std::string& endpoint, std::uint64_t offset, int status, std::uint64_t value) {
    std::lock_guard<std::mutex> lock(m_mutex);
    this->endpointLocked(endpoint).registerReplay[offset].emplace_back(status, value);
}

// ----------------------------------------------------------------------
// GPIO
// ----------------------------------------------------------------------

int Bus::gpioWrite(const std::string& endpoint, bool level) {
    const Effects effects = this->applyFaults(endpoint, FaultDir::TO_DEVICE);
    delay(effects.delayMs);

    Record record;
    record.type = "gpio_out";
    record.endpoint = endpoint;
    record.src = "flight";
    record.level = level;
    if (effects.error) {
        record.status = effects.status;
        this->emit(record);
        return effects.status;
    }
    this->emit(record);
    if (effects.drop || effects.stuck) {
        return 0;
    }
    GpioDevice* device = nullptr;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        Endpoint& ep = this->endpointLocked(endpoint);
        ep.outLevel = level;
        device = ep.dead(WHOLE_ENDPOINT) ? nullptr : ep.gpio;
    }
    BusObserver* observer = m_observer.load();
    if (observer != nullptr) {
        observer->onPin(endpoint, level);
    }
    if (device != nullptr && !m_replay.load()) {
        device->onWrite(level);
    }
    return 0;
}

int Bus::gpioRead(const std::string& endpoint, bool& level) {
    const Effects effects = this->applyFaults(endpoint, FaultDir::TO_FLIGHT);
    delay(effects.delayMs);
    if (effects.error) {
        m_errors++;
        std::lock_guard<std::mutex> lock(m_trafficMutex);
        m_traffic[endpoint].errors++;
        return effects.status;
    }
    if (effects.stuck) {
        level = (effects.stuckValue != 0);
        return 0;
    }
    std::lock_guard<std::mutex> lock(m_mutex);
    const Endpoint& ep = this->endpointLocked(endpoint);
    level = this->inputLocked(ep);
    return 0;
}

bool Bus::inputLocked(const Endpoint& ep) const {
    // A pin nobody drives reads back what flight software last wrote. One whose device has no
    // power is low (while responses are replayed the recording says so)
    return !ep.inDriven ? ep.outLevel : ep.inLevel && (m_replay.load() || !ep.dead(WHOLE_ENDPOINT));
}

bool Bus::dead(const std::string& endpoint, std::uint32_t addr) {
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto it = m_endpoints.find(endpoint);
    return it != m_endpoints.end() && it->second.dead(addr);
}

void Bus::setPowered(const std::string& endpoint, std::uint32_t addr, bool powered) {
    std::lock_guard<std::mutex> lock(m_mutex);
    Endpoint& ep = this->endpointLocked(endpoint);
    if (!ep.edgePending) {
        ep.edgePending = true;
        ep.edgeFrom = this->inputLocked(ep);
    }
    if (!powered) {
        ep.unpowered[addr]++;
        return;
    }
    const auto off = ep.unpowered.find(addr);
    if (off != ep.unpowered.end() && --off->second == 0) {
        ep.unpowered.erase(off);
    }
}

void Bus::setJammed(const std::string& endpoint, bool jammed) {
    std::lock_guard<std::mutex> lock(m_mutex);
    Endpoint& ep = this->endpointLocked(endpoint);
    if (jammed) {
        ep.jammed++;
    } else if (ep.jammed > 0) {
        ep.jammed--;
    }
}

void Bus::powerEdges() {
    Activity::Scope delivery;  // flight handlers may run on the calling thread
    struct Edge {
        std::string endpoint;
        bool level;
        EdgeHandler handler;
    };
    std::vector<Edge> edges;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        for (auto& entry : m_endpoints) {
            Endpoint& ep = entry.second;
            if (!ep.edgePending) {
                continue;
            }
            ep.edgePending = false;
            const bool level = this->inputLocked(ep);
            if (ep.inDriven && level != ep.edgeFrom && !m_replay.load()) {
                edges.push_back(Edge{entry.first, level, ep.edge});
            }
        }
    }
    for (const Edge& edge : edges) {
        Record record;
        record.type = "gpio_in";
        record.endpoint = edge.endpoint;
        record.src = "model";
        record.level = edge.level;
        this->emit(record);
        if (edge.handler) {
            edge.handler(edge.level);
        }
    }
}

void Bus::gpioSetInput(const std::string& endpoint, bool level, const char* src) {
    Activity::Scope delivery;  // flight handlers may run on the calling thread
    if (m_replay.load() && std::string(src) == "model") {
        return;
    }
    const Effects effects = this->applyFaults(endpoint, FaultDir::TO_FLIGHT);
    delay(effects.delayMs);
    if (effects.drop || effects.error || effects.stuck) {
        return;
    }
    EdgeHandler handler;
    bool changed = false;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        Endpoint& ep = this->endpointLocked(endpoint);
        const bool before = this->inputLocked(ep);
        ep.inLevel = level;
        ep.inDriven = true;
        if (ep.dead(WHOLE_ENDPOINT) && !m_replay.load()) {
            return;  // it reads low, and this level is there when its device has power again
        }
        if (ep.edgePending) {
            ep.edgeFrom = level;  // told here
        }
        changed = (before != level);
        handler = ep.edge;
    }
    Record record;
    record.type = "gpio_in";
    record.endpoint = endpoint;
    record.src = src;
    record.level = level;
    this->emit(record);
    if (changed && handler) {
        handler(level);
    }
}

bool Bus::gpioOutput(const std::string& endpoint) {
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto it = m_endpoints.find(endpoint);
    return (it != m_endpoints.end()) && it->second.outLevel;
}

// ----------------------------------------------------------------------
// Housekeeping
// ----------------------------------------------------------------------

BusCounters Bus::counters() {
    BusCounters counters;
    counters.transactions = m_transactions.load();
    counters.bytes = m_bytes.load();
    counters.errors = m_errors.load();
    counters.faultHits = m_faultHits.load();
    return counters;
}

std::map<std::string, EndpointTraffic> Bus::traffic() {
    std::lock_guard<std::mutex> lock(m_trafficMutex);
    return m_traffic;
}

void Bus::reset() {
    {
        std::lock_guard<std::mutex> lock(m_trafficMutex);
        m_traffic.clear();
    }
    std::lock_guard<std::mutex> lock(m_mutex);
    m_endpoints.clear();
    m_faults.clear();
    m_tasksSlowed.store(false);
    m_nextFaultId = 1;
    m_tick.store(0);
    m_replay.store(false);
    m_transactions.store(0);
    m_bytes.store(0);
    m_errors.store(0);
    m_faultHits.store(0);
}

}  // namespace Wsts
