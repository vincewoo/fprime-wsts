// ======================================================================
// \title  Bus.hpp
// \brief  WSTS simulation backplane
//
// The bus sits between surrogate components (the flight-software side) and device models
// (the simulated-hardware side). Endpoints are named: "uart0", "i2c1", "heaterPin". There
// are six kinds of traffic: byte streams, I2C, SPI, GPIO, memory-mapped registers and packets
// (a SpaceWire network). Every
// transaction passes through the fault table and is reported to the observer (recorder,
// bridge), which is what makes fault injection and record/replay independent of where a
// model lives.
// ======================================================================
#ifndef WSTS_CORE_BUS_HPP
#define WSTS_CORE_BUS_HPP

#include <atomic>
#include <cstdint>
#include <deque>
#include <functional>
#include <map>
#include <mutex>
#include <string>
#include <vector>

#include <Wsts/Core/Json.hpp>

namespace Wsts {

// ----------------------------------------------------------------------
// Faults
// ----------------------------------------------------------------------

enum class FaultKind : std::uint8_t {
    DROP = 0,       //!< Discard the data / write (I2C and SPI: fail the transaction; register: a
                    //!< write is lost, a read fails, an interrupt is lost)
    CORRUPT = 1,    //!< XOR every byte travelling in the fault direction with (arg & 0xFF);
                    //!< a register value with all 32 bits of arg
    DELAY = 2,      //!< Hold the transaction for arg milliseconds
    DUPLICATE = 3,  //!< Deliver byte stream data, or a register interrupt, twice
    ERROR = 4,      //!< Return status arg to flight software without reaching the device
    STUCK = 5,      //!< Reads return arg (GPIO level, fill byte, register value); writes are ignored
    BIT_ERRORS = 6,   //!< Byte streams and packets: flip single bits, one every arg bits on average
                      //!< (a bit error rate of 1/arg). `count` counts errors, not transactions
    BURST_ERRORS = 7, //!< Byte streams and packets: a burst every arg bytes on average, which
                      //!< replaces 1 to 16 consecutive bytes with random ones. `count` counts bursts
    SLOW = 8,       //!< A task of flight software (taskTarget()): each message it takes costs arg
                    //!< microseconds of processor time before it is handled. `count` counts messages
    // Faults of storage (Storage.hpp), on files only. DROP, CORRUPT, DELAY, ERROR, STUCK, BIT_ERRORS
    // and BURST_ERRORS act on them too: TO_DEVICE is what is written, TO_FLIGHT what is read
    FULL = 9,       //!< arg more bytes fit; what flight software deletes makes room again. The arg of
                    //!< an armed fault is what fits now. `count` counts writes that did not fit
    CUT_OFF = 10,   //!< The computer is reset when arg more bytes are written, in the middle of
                    //!< a write if they end there. Once
    UNSYNCED = 11,  //!< A reset loses what was written and not synced. `count` counts files that lost some
};
//! Number of fault kinds
constexpr std::uint8_t FAULT_KINDS = 12;
//! Whether a fault is one of storage alone
inline bool isStorageFault(FaultKind kind) {
    return kind == FaultKind::FULL || kind == FaultKind::CUT_OFF || kind == FaultKind::UNSYNCED;
}

enum class FaultDir : std::uint8_t {
    BOTH = 0,
    TO_DEVICE = 1,  //!< Flight software -> device
    TO_FLIGHT = 2,  //!< Device -> flight software
};

struct Fault {
    std::uint32_t id = 0;
    std::string endpoint;
    FaultKind kind = FaultKind::DROP;
    FaultDir dir = FaultDir::BOTH;
    std::uint32_t arg = 0;
    std::uint32_t count = 0;       //!< Remaining applications; 0 = unbounded
    std::uint64_t expireTick = 0;  //!< Tick at which the fault is removed; 0 = never
    std::uint32_t hits = 0;
    // Error faults (BIT_ERRORS, BURST_ERRORS): where the next error falls and the generator that
    // places them, seeded from the endpoint and the fault's id, so that a run that arms the
    // same faults in the same order makes the same errors
    std::uint64_t rng = 0;
    std::uint64_t untilNext = 0;  //!< bits (BIT_ERRORS) or bytes (BURST_ERRORS) before the next
};

const char* faultKindName(FaultKind kind);
bool faultKindFromName(const std::string& name, FaultKind& kind);
const char* faultDirName(FaultDir dir);
bool faultDirFromName(const std::string& name, FaultDir& dir);

// ----------------------------------------------------------------------
// Device model interfaces
// ----------------------------------------------------------------------

//! Where a device sends bytes back towards flight software
class ByteSink {
  public:
    virtual ~ByteSink() = default;
    virtual void send(const Bytes& data) = 0;
};

class ByteStreamDevice {
  public:
    virtual ~ByteStreamDevice() = default;
    //! Flight software transmitted `tx`. Reply (if any) through `reply`.
    virtual void onBytes(const Bytes& tx, ByteSink& reply) = 0;
    //! Whether this is the end of a link to another element of a system rather than a
    //! model. While recorded responses are replayed, models are bypassed, but what flight
    //! software sends still reaches a peer: that element is running live.
    virtual bool peer() const { return false; }
};

class I2cDevice {
  public:
    virtual ~I2cDevice() = default;
    //! One I2C transaction. `read` arrives sized to the requested length. Return 0 on success,
    //! otherwise a Drv::I2cStatus value.
    virtual int transact(std::uint32_t addr, const Bytes& write, Bytes& read) = 0;
    //! Directly set a device register (used by the i2c_reg_set action). False if unsupported.
    virtual bool pokeRegister(std::uint8_t reg, std::uint8_t value) {
        (void)reg;
        (void)value;
        return false;
    }
};

class SpiDevice {
  public:
    virtual ~SpiDevice() = default;
    //! One SPI transfer. `read` arrives sized to the requested length. Return 0 on success,
    //! otherwise a Drv::SpiStatus value.
    virtual int transfer(const Bytes& write, Bytes& read) = 0;
};

class GpioDevice {
  public:
    virtual ~GpioDevice() = default;
    //! Flight software drove the pin
    virtual void onWrite(bool level) = 0;
};

//! Where a packet device sends packets towards flight software
class PacketSink {
  public:
    virtual ~PacketSink() = default;
    virtual void send(const Bytes& packet) = 0;
};

//! A node of a packet network (SpaceWire): an instrument, an RMAP target, a router's far
//! side. The bus routes each packet flight software sends as SpaceWire routers do: the
//! leading path address bytes (0 to 31) are consumed on the way, and the first byte left,
//! the logical address (32 to 255), names the node. The node receives the packet from its
//! logical address on, which it keeps, as a SpaceWire node's receive buffer does.
//!
//! onPacket() is called on the flight thread that sent the packet. A node answers through
//! `reply`, during the call (an RMAP reply), and may also send unasked, at any time, with
//! Bus::packetInject (an instrument's science packets, from its onTick()).
class PacketDevice {
  public:
    virtual ~PacketDevice() = default;
    virtual void onPacket(const Bytes& packet, PacketSink& reply) = 0;
    //! As for byte streams: the end of a link to another element, which keeps answering
    //! while recorded responses are replayed
    virtual bool peer() const { return false; }
};

//! The logical address of a packet device that receives every logical address no other
//! device on the endpoint has
constexpr std::uint32_t PACKET_ANY_ADDRESS = 0xFFFFFFFFu;
//! The first logical address: lower bytes are path addresses (SpaceWire, ECSS-E-ST-50-12C)
constexpr std::uint8_t PACKET_FIRST_LOGICAL = 32;

//! Status of a register access: what a RegisterDevice returns, and what faults produce.
//! Flight register ports carry no status, so the surrogate sees it and flight software
//! does not: a failed read gives flight all ones (see Bus::registerRead).
struct RegisterStatus {
    enum : int {
        OK = 0,
        NO_DEVICE = 1,   //!< Nothing is attached to the endpoint, or nothing is mapped at the offset
        WRITE_ERR = 2,   //!< The write did not reach the device
        READ_ERR = 3,    //!< The read did not come back (a DROP fault)
        WIDTH_ERR = 4,   //!< The device does not support an access of this width
        OTHER_ERR = 5,   //!< An external model did not answer, or a recording is exhausted
        NO_POWER = 6,    //!< The block is there and has no power (Power.hpp): it reads as all ones
    };
};

//! A block of memory-mapped registers: an FPGA block or an SoC peripheral that flight
//! software reaches through a register interface component. There is one device per
//! endpoint (a register block has no address on a bus).
//!
//! read() and write() are called on the flight thread that made the port call, poke() on
//! the thread of whoever executes the action (bridge, scenario, command), and a model's own
//! onTick() on the tick thread: a model guards its own state. The bus holds no lock while
//! it calls the device.
class RegisterDevice {
  public:
    virtual ~RegisterDevice() = default;
    //! Flight software read `width` bytes (4 or 8) at `offset`. Return 0, or a nonzero
    //! RegisterStatus. A device that has no 64-bit accesses returns WIDTH_ERR for width 8.
    virtual int read(std::uint64_t offset, unsigned width, std::uint64_t& value) = 0;
    //! Flight software wrote `value` (`width` bytes) at `offset`.
    virtual int write(std::uint64_t offset, unsigned width, std::uint64_t value) = 0;
    //! Directly set a register without going through a flight write (the reg_set action):
    //! no write mask, no write hook. False if unsupported.
    virtual bool poke(std::uint64_t offset, std::uint64_t value) {
        (void)offset;
        (void)value;
        return false;
    }
    //! Read a register without a flight read (the reg_get query): no read hook, nothing
    //! cleared. False if unsupported or nothing is there.
    virtual bool peek(std::uint64_t offset, std::uint64_t& value) {
        (void)offset;
        (void)value;
        return false;
    }
    //! Whether it stands for a model outside the process, a bridge client's
    virtual bool remote() const { return false; }
};

// ----------------------------------------------------------------------
// Observation
// ----------------------------------------------------------------------

//! One bus transaction, as seen by the recorder and bridge subscribers
struct Record {
    std::uint64_t tick = 0;
    std::string type;      //!< bs_tx, bs_rx, i2c, spi, gpio_out, gpio_in, reg_rd, reg_wr, reg_irq, pkt_tx, pkt_rx
    std::string endpoint;
    std::string src;       //!< flight, model, link, inject, bridge, replay
    std::uint64_t addr = 0;  //!< I2C address; register offset (reg_rd, reg_wr); interrupt number (reg_irq);
                             //!< logical address a packet was routed to (pkt_tx)
    Bytes data;            //!< bytes towards the device (or bs_rx payload); a written register
                           //!< value, little-endian, as many bytes as the access is wide
    Bytes rdata;           //!< bytes read back (i2c, spi); a register value read, little-endian
    int status = 0;
    bool level = false;    //!< gpio level
    //! Nothing answered: no device on the endpoint, none at the I2C address, or nothing at the
    //! register offset (RegisterStatus::NO_DEVICE from the bus or the model). Counted in the
    //! endpoint's traffic; not part of a recording.
    bool unanswered = false;
    JsonObj toJson() const;
};

class BusObserver {
  public:
    virtual ~BusObserver() = default;
    virtual void onRecord(const Record& record) = 0;
    //! A fault was applied. `first` on its first application, `expired` when it was its last.
    virtual void onFaultHit(const Fault& fault, bool first, bool expired) = 0;
    //! Flight software drove a pin, and no fault kept it from doing so
    virtual void onPin(const std::string& endpoint, bool level) {
        (void)endpoint;
        (void)level;
    }
    //! What is left of an armed fault has changed, without an application of it (FULL, CUT_OFF)
    virtual void onFaultChanged() {}
};

struct BusCounters {
    std::uint64_t transactions = 0;
    std::uint64_t bytes = 0;
    std::uint64_t errors = 0;
    std::uint64_t faultHits = 0;
};

//! Traffic at one I2C address or register offset of an endpoint
struct AddressTraffic {
    std::uint64_t transactions = 0;
    std::uint64_t errors = 0;      //!< transactions that returned an error status
    std::uint64_t unanswered = 0;  //!< transactions nothing answered (Record::unanswered)
};

//! Traffic of one bus endpoint since start-up
struct EndpointTraffic {
    std::uint64_t transactions = 0;
    std::uint64_t toDevice = 0;       //!< transactions flight software made: sends, reads, writes, transfers, pin writes
    std::uint64_t toFlight = 0;       //!< what reached flight software unasked: received bytes, input levels, interrupts
    std::uint64_t bytesToDevice = 0;  //!< bytes sent, written or shifted out
    std::uint64_t bytesToFlight = 0;  //!< bytes received or read back
    std::uint64_t errors = 0;         //!< transactions that returned an error status
    std::uint64_t unanswered = 0;     //!< transactions nothing answered
    std::uint64_t faultHits = 0;      //!< transactions a fault was applied to (the endpoint's and its interrupts')
    std::uint64_t lastTick = 0;       //!< tick of the last transaction
    //! By I2C address (i2c), register offset (reg_rd, reg_wr) or logical address (pkt_tx)
    std::map<std::uint64_t, AddressTraffic> byAddress;
};

// ----------------------------------------------------------------------
// Bus
// ----------------------------------------------------------------------

//! The address of an I2C device that answers every address no other device on the endpoint has
constexpr std::uint32_t I2C_ANY_ADDRESS = 0xFFFFFFFFu;

class Bus {
  public:
    using RxHandler = std::function<void(const Bytes&)>;
    using EdgeHandler = std::function<void(bool)>;
    //! Called with the interrupt number when a register block raises an interrupt
    using InterruptHandler = std::function<void(std::uint32_t)>;

    static Bus& get();

    //! An address that stands for every device on an endpoint (setPowered)
    static constexpr std::uint32_t WHOLE_ENDPOINT = 0xFFFFFFFEu;

    // ---- Surrogate (flight software) side ----

    //! Register the handler that delivers device bytes to flight software
    void bindByteStream(const std::string& endpoint, RxHandler handler);
    //! Register the handler invoked when a GPIO input changes level
    void bindGpio(const std::string& endpoint, EdgeHandler handler);
    //! Register the handler invoked when the register block on an endpoint raises an
    //! interrupt. The handler runs on the thread that raised it: the model's (usually the
    //! simulation's tick thread), a bridge client's or a scenario's. That is never the flight
    //! thread that reads and writes the registers, as a real interrupt context is not. What
    //! the handler calls must be safe to call from another thread.
    void bindRegister(const std::string& endpoint, InterruptHandler handler);
    //! Register the handler that delivers packets to flight software, one whole packet a call
    void bindPacket(const std::string& endpoint, RxHandler handler);
    //! Remove surrogate handlers for an endpoint (surrogate teardown)
    void unbind(const std::string& endpoint);

    //! Flight software sends bytes. Returns 0, or a non-zero driver status from an ERROR fault.
    int byteStreamSend(const std::string& endpoint, const Bytes& data);
    int i2cTransact(const std::string& endpoint, std::uint32_t addr, const Bytes& write, Bytes& read);
    int spiTransfer(const std::string& endpoint, const Bytes& write, Bytes& read);
    //! For a driver that selects one of several chips itself: with the device at "<endpoint>_<chip>" where there
    //! is one, else with the device of the endpoint
    int spiTransfer(const std::string& endpoint, std::uint32_t chip, const Bytes& write, Bytes& read);
    int gpioWrite(const std::string& endpoint, bool level);
    int gpioRead(const std::string& endpoint, bool& level);
    //! Flight software reads `width` bytes (4 or 8) of the register block on an endpoint.
    //! Returns 0, or a nonzero RegisterStatus (or the status of an ERROR fault). On any
    //! failure `value` is all ones over the width, which is what the surrogate hands to
    //! flight software: its read port has no status. The failure is counted in the bus
    //! errors. Reads take the faults armed in direction TO_FLIGHT (or BOTH).
    int registerRead(const std::string& endpoint, std::uint64_t offset, unsigned width, std::uint64_t& value);
    //! Flight software writes a register. Writes take the faults armed in direction
    //! TO_DEVICE (or BOTH). A dropped or stuck write returns 0: flight cannot tell.
    int registerWrite(const std::string& endpoint, std::uint64_t offset, unsigned width, std::uint64_t value);
    //! Flight software sends one packet: routed by its address bytes to the device at its
    //! logical address (see PacketDevice). Returns 0, or a non-zero driver status from an
    //! ERROR fault. A packet nothing receives (no logical address, no device there) is
    //! recorded as unanswered and returns 0: on a network, as on the wire, a sender cannot
    //! tell. Faults: DROP loses it, CORRUPT XORs every byte (addresses too), DELAY holds it,
    //! DUPLICATE delivers it twice, ERROR fails the send, STUCK loses it.
    int packetSend(const std::string& endpoint, const Bytes& packet);

    // ---- Device (model) side ----

    void attachByteStream(const std::string& endpoint, ByteStreamDevice* device);
    //! A device at `addr`, or at I2C_ANY_ADDRESS: the device for every address that has none
    //! of its own (a model that is attached before the device's address is known)
    void attachI2c(const std::string& endpoint, std::uint32_t addr, I2cDevice* device);
    void attachSpi(const std::string& endpoint, SpiDevice* device);
    void attachGpio(const std::string& endpoint, GpioDevice* device);
    //! One register block per endpoint: attaching another replaces the one before
    //! Returns the block that was attached before, or nullptr.
    RegisterDevice* attachRegister(const std::string& endpoint, RegisterDevice* device);
    //! Put `replacement` (which may be nullptr) on an endpoint if `device` is still the
    //! block there: how a model that stood in for another one gives the endpoint back
    void replaceRegister(const std::string& endpoint, RegisterDevice* device, RegisterDevice* replacement);
    //! Whether a model outside the process (a bridge client's) answers on a register endpoint
    bool registerIsRemote(const std::string& endpoint);
    void detach(const std::string& endpoint);
    //! Remove `device` from an endpoint if it is still the byte stream device there
    void detachByteStream(const std::string& endpoint, ByteStreamDevice* device);
    //! Remove `device` from an endpoint if it is still the device at `addr` there. The other
    //! addresses of the bus keep their devices, as do the other kinds on the endpoint
    void detachI2c(const std::string& endpoint, std::uint32_t addr, I2cDevice* device);
    //! Remove `device` from an endpoint if it is still the SPI device there
    void detachSpi(const std::string& endpoint, SpiDevice* device);
    //! Remove `device` from an endpoint if it is still the GPIO device there
    void detachGpio(const std::string& endpoint, GpioDevice* device);
    //! A node at logical address `addr` (32 to 255), or at PACKET_ANY_ADDRESS. Returns the
    //! node that was at that address before, or nullptr.
    PacketDevice* attachPacket(const std::string& endpoint, std::uint32_t addr, PacketDevice* device);
    //! Remove `device` from an endpoint if it is still the node at `addr` there
    void detachPacket(const std::string& endpoint, std::uint32_t addr, PacketDevice* device);
    //! Put `replacement` (which may be nullptr) at `addr` if `device` is still the node there:
    //! how a node that stood in for another one gives the address back
    void replacePacket(const std::string& endpoint, std::uint32_t addr, PacketDevice* device,
                       PacketDevice* replacement);
    //! Whether a surrogate is bound to the flight side of a packet endpoint
    bool packetBound(const std::string& endpoint);
    //! Whether a surrogate is bound to the flight side of a byte stream endpoint
    bool byteStreamBound(const std::string& endpoint);

    //! Bytes from the device (or an injection) towards flight software
    void byteStreamInject(const std::string& endpoint, const Bytes& data, const char* src = "model");
    //! A packet towards flight software, from a node (or an injection). Faults in direction
    //! TO_FLIGHT apply as for packetSend.
    void packetInject(const std::string& endpoint, const Bytes& packet, const char* src = "model");
    //! Where a packet is routed: the index of its logical address after the path address
    //! bytes, and that address. False when no byte of it is a logical address.
    static bool packetRoute(const Bytes& packet, std::size_t& start, std::uint32_t& logical);
    //! Drive a GPIO input pin. Fires the surrogate's interrupt handler on a level change.
    void gpioSetInput(const std::string& endpoint, bool level, const char* src = "model");
    //! Last level flight software wrote to a pin
    bool gpioOutput(const std::string& endpoint);
    //! Poke a register on the I2C device at endpoint/addr
    bool i2cPoke(const std::string& endpoint, std::uint32_t addr, std::uint8_t reg, std::uint8_t value);

    //! Raise interrupt `number` of the register block on an endpoint: the surrogate's
    //! handler is called on this thread (see bindRegister). The interrupt is a record
    //! (reg_irq) and a fault target of its own, named "<endpoint>:irq": DROP loses it,
    //! DUPLICATE delivers it twice, DELAY holds it, CORRUPT XORs arg into the number. Faults
    //! on the endpoint itself act on register reads and writes only.
    void registerInterrupt(const std::string& endpoint, std::uint32_t number, const char* src = "model");
    //! Poke a register of the block on an endpoint (the reg_set action)
    bool registerPoke(const std::string& endpoint, std::uint64_t offset, std::uint64_t value);
    //! Read a register of the block on an endpoint without a flight read (RegisterDevice::peek)
    bool registerPeek(const std::string& endpoint, std::uint64_t offset, std::uint64_t& value);
    //! Name of the fault target for the interrupts of a register endpoint
    static std::string interruptTarget(const std::string& endpoint) { return endpoint + ":irq"; }

    // ---- Power (Power.hpp) ----

    //! Take the power from the device at `addr` of an endpoint (WHOLE_ENDPOINT: from all that is
    //! on it), or give it back. Without power it does not answer, whichever model stands for it,
    //! and what it sends is lost: a link's end and a ground relay too. What a test injects still
    //! arrives. An input pin reads low, and has its level back with the power.
    void setPowered(const std::string& endpoint, std::uint32_t addr, bool powered);
    //! An I2C bus whose lines a device without power holds low: every transaction fails
    void setJammed(const std::string& endpoint, bool jammed);
    //! Tell flight software of the input pins that have changed because their devices lost their
    //! power or have it back: at a tick, on the tick thread
    void powerEdges();

    bool known(const std::string& endpoint);
    std::vector<std::string> endpoints();

    // ---- Faults ----

    std::uint32_t addFault(const Fault& fault);
    //! Clear faults on an endpoint ("*" or "" clears all). Returns the number removed.
    std::uint32_t clearFaults(const std::string& endpoint);
    std::uint32_t activeFaults();
    //! The faults that are armed (`count`: the applications each has left)
    std::vector<Fault> faults();

    //! Name of the fault target for a task: "task:<name>", or "task:*" for every flight task
    static std::string taskTarget(const std::string& task) { return "task:" + task; }
    //! Whether any SLOW fault is armed: asked for every message a task takes
    bool tasksSlowed() const { return m_tasksSlowed.load(); }
    //! What the SLOW faults on `task` make the message it has just taken cost, in microseconds
    std::uint64_t slowTask(const std::string& task);
    // ---- Files of flight software (Storage.hpp) ----

    //! What faults do to an operation on a file
    struct FileOutcome {
        bool error = false;  //!< it fails, with this Os::File status (0: the general one)
        int status = 0;
        bool lost = false;   //!< a write goes nowhere and says it went well; a read finds the end of the file
    };
    //! Whether any fault is armed on files: asked on every operation
    bool filesFaulted() const { return m_filesFaulted.load(); }
    //! Something other than reading or writing is done to `target` (Storage::target, openTarget),
    //! and to `also` in the same operation: it may fail, or take its time
    FileOutcome fileAccess(const std::string& target, FaultDir dir, const std::string& also = "");
    //! `data` is written to a file, or was read from it: it is changed as it would arrive
    FileOutcome fileData(const std::string& path, FaultDir dir, Bytes& data);
    //! A file is to grow by `bytes`: how many of them fit, which are taken. With `whole` all or none
    std::uint64_t fileGrow(const std::string& path, std::uint64_t bytes, bool whole = false);
    //! ... and shrank, or is gone
    void fileFreed(const std::string& path, std::uint64_t bytes);
    //! What fits on the storage a file or directory is on. False: no fault says
    bool fileRoom(const std::string& path, std::uint64_t& bytes);
    //! `bytes` are to be written: how many until the computer is reset, if it is (`cut`)
    std::uint64_t fileCut(const std::string& path, std::uint64_t bytes, bool& cut);
    //! Whether a reset loses what was written to a file and not synced, and that it did
    bool fileUnsynced(const std::string& path);
    void fileLost(const std::string& path);

    //! Remove faults whose expiry tick has passed, reporting each to `expired`
    void expireFaults(std::uint64_t tick, std::vector<Fault>& expired);

    // ---- Replay of recorded device responses ----

    //! In replay mode device models are bypassed: I2C/SPI reads are served from the queued
    //! recorded responses, and byte stream / GPIO input comes only from injections.
    void setReplay(bool enabled);
    bool replay() const { return m_replay.load(); }
    //! Queue a recorded response. I2C responses are served in order per endpoint and
    //! address, so the devices sharing a bus each get their own; SPI uses address 0.
    void queueReplayResponse(const std::string& endpoint, std::uint32_t addr, int status, const Bytes& read);
    //! Queue a recorded register read. Reads are served in order per endpoint and offset,
    //! so a register polled in another order than it was recorded still gets its own
    //! values. When the values recorded for an offset are used up, a read of it fails with
    //! OTHER_ERR (all ones to flight). Writes are recorded and go nowhere while replaying;
    //! interrupts come from the recording, not from the model.
    void queueRegisterReplay(const std::string& endpoint, std::uint64_t offset, int status, std::uint64_t value);

    // ---- Housekeeping ----

    void setObserver(BusObserver* observer) { m_observer.store(observer); }
    void setTick(std::uint64_t tick) { m_tick.store(tick); }
    BusCounters counters();
    //! Traffic of every endpoint that has had any, by endpoint name
    std::map<std::string, EndpointTraffic> traffic();
    //! Drop all endpoints, devices, faults and counters (unit tests)
    void reset();

  private:
    struct Endpoint {
        RxHandler rx;
        EdgeHandler edge;
        InterruptHandler irq;
        RegisterDevice* reg = nullptr;
        ByteStreamDevice* byteStream = nullptr;
        std::map<std::uint32_t, I2cDevice*> i2c;
        SpiDevice* spi = nullptr;
        GpioDevice* gpio = nullptr;
        RxHandler packetRx;
        std::map<std::uint32_t, PacketDevice*> packet;
        bool outLevel = false;
        bool inLevel = false;
        bool inDriven = false;
        std::map<std::uint32_t, unsigned> unpowered;  //!< by address: supplies that are off
        unsigned jammed = 0;
        bool edgePending = false;  //!< power has changed since powerEdges()
        bool edgeFrom = false;     //!< ... and the level flight software knows of
        bool dead(std::uint32_t addr) const {
            return !unpowered.empty() && (unpowered.count(WHOLE_ENDPOINT) != 0 || unpowered.count(addr) != 0);
        }
        //! Recorded responses by device address (0 for SPI)
        std::map<std::uint32_t, std::deque<std::pair<int, Bytes>>> replayResponses;
        //! Recorded register reads by offset
        std::map<std::uint64_t, std::deque<std::pair<int, std::uint64_t>>> registerReplay;
    };

    //! What the active faults ask for on one transaction
    struct Effects {
        bool drop = false;
        bool error = false;
        int status = 0;
        bool corrupt = false;
        std::uint8_t mask = 0;
        std::uint32_t wideMask = 0;  //!< all of arg, for register values
        std::uint32_t delayMs = 0;
        bool duplicate = false;
        bool stuck = false;
        std::uint32_t stuckValue = 0;
    };

    class ReplySink;
    class PacketReplySink;

    Bus() = default;
    Endpoint& endpointLocked(const std::string& name);
    //! Whether the device at `addr` of an endpoint has no power
    bool dead(const std::string& endpoint, std::uint32_t addr = WHOLE_ENDPOINT);
    //! What an input pin reads (m_mutex held)
    bool inputLocked(const Endpoint& ep) const;
    struct Hit {
        Fault fault;
        bool first;
        bool expired;
    };
    //! A fault is applied: count it, and remove it after its last. Returns the next one (m_mutex held)
    std::vector<Fault>::iterator hitLocked(std::vector<Fault>::iterator it, std::vector<Hit>& hits, bool last = false);
    //! Tell the observer (m_mutex not held)
    void reportHits(const std::vector<Hit>& hits);
    //! `accessOnly`: only the faults that act on an operation without data (ERROR, DELAY)
    Effects applyFaults(const std::string& endpoint, FaultDir dir, const std::string& also = "", bool accessOnly = false);
    //! The error faults (BIT_ERRORS, BURST_ERRORS) on `data` travelling in `dir`
    void applyErrors(const std::string& endpoint, FaultDir dir, Bytes& data);
    void emit(Record& record);
    void deliverToFlight(const std::string& endpoint, Bytes data, const char* src);
    void deliverPacketToFlight(const std::string& endpoint, Bytes packet, const char* src);

    std::mutex m_mutex;
    std::map<std::string, Endpoint> m_endpoints;
    void noteFaults();  //!< m_tasksSlowed and m_filesFaulted again, after a change of m_faults (m_mutex held)
    std::vector<Fault> m_faults;
    std::atomic<bool> m_tasksSlowed{false};
    std::atomic<bool> m_filesFaulted{false};
    std::uint32_t m_nextFaultId = 1;
    std::atomic<BusObserver*> m_observer{nullptr};
    std::atomic<std::uint64_t> m_tick{0};
    std::atomic<bool> m_replay{false};
    std::atomic<std::uint64_t> m_transactions{0};
    std::atomic<std::uint64_t> m_bytes{0};
    std::atomic<std::uint64_t> m_errors{0};
    std::atomic<std::uint64_t> m_faultHits{0};
    //! Per endpoint; its own lock, taken on every transaction and never with m_mutex held
    std::mutex m_trafficMutex;
    std::map<std::string, EndpointTraffic> m_traffic;
};

}  // namespace Wsts

#endif
