// ======================================================================
// \title  GroundRelay.hpp
// \brief  Carries a simulated byte stream endpoint to the ground system over TCP
//
// A deployment whose ground link is a socket keeps its socket driver, and the GDS connects
// to it as in flight. A deployment whose ground link is not a socket (a radio behind a
// UART, say) has its driver replaced by a surrogate, and nothing would carry the bytes on
// that endpoint to a GDS. The relay does: it is the device on the endpoint, and connects to
// the ground system as Drv.TcpClient would (`fprime-wsts run --gds` gives it the GDS's port
// in WSTS_GROUND_ADDRESS). The flight software above the endpoint (the driver, a radio
// manager, the framer and deframer) runs as in flight.
//
// The relay carries bytes, not frames: it neither adds nor removes anything. A ground
// system that expects the frames the flight framer writes receives exactly those.
//
// Downlink (what flight software sends) is written to the socket from the sending thread.
// While no ground system is connected it is held, up to `backlog` bytes (default 4 MiB; the
// oldest sends go first when it is full), and written first when one connects. A socket ground
// link does this by itself: Drv.TcpClient tells the com stack it is not ready until it is
// connected, so the GDS reads the downlink from its first byte. A byte stream surrogate is
// always ready, and a GDS that joins a frame stream in the middle of a packet can lose every
// packet after it. With `backlog` 0 the bytes are dropped instead, as with no station in view
// (a `drop` fault on the endpoint does the same at chosen times). Either way flight software
// sees nothing of it, so runs record the same bytes whenever the ground system connects.
//
// Uplink (what the ground system sends) is not handed to flight software by the relay's
// own thread. Each read is applied as an `inject_bytes` action marked `"via": "ground"`, under a
// Control::ActionGate, as a bridge client's action is: so it is recorded with every other
// action, journaled (a snapshot restores the commands the ground sent), and in stepped
// time it falls between two ticks. Faults on the endpoint act on both directions.
//
// A run restored from a snapshot replays its journal, the ground's commands included, up to the
// snapshot's tick. Meanwhile the ground system of the restored run is not heard: what it sends
// waits in the socket until the run moves past that tick (WSTS_GROUND_HOLD_TICK, which
// `fprime-wsts run --from` sets), so that the replay, and the check of it at the snapshot's
// pause, are given exactly what the journal holds.
//
// The flight side of the relay's endpoint is usually a surrogate: the replaced driver of the
// ground link. It may instead be a model of the simulation that stands between flight software
// and the ground, when what flight software talks to is not a byte stream (a DMA engine, a radio
// with a command protocol of its own, on a register endpoint). Such a model opens a GroundPort on
// the relay's endpoint (the manifest's `ground_relay: {endpoint, model}` tells it which, as its
// parameter `ground_endpoint`), sends the ground what it would put on the air, and is handed what
// the ground sends. Recording, faults on the endpoint, journaling and restores are the same.
//
// The link itself (all in simulated time, so stepped runs and their replays agree):
// - `uplink_bps`: what the ground sends is applied no faster than this, in pieces as simulated
//   time passes, so flight software receives a command over several ticks as from a radio.
// - `downlink_bps`: what flight software sends reaches the ground no faster than this; up to
//   `downlink_buffer` bytes wait for the air (a radio's transmit buffer), and the rest is lost.
//   Flight software is not slowed: the driver or radio model in front of the relay decides that.
// - passes: windows of simulated time in which the link is up (`passes`: "start-end,..." in
//   seconds; or `pass_period`, `pass_duration`, `pass_offset`). Outside them downlink is lost and
//   what the ground sends is discarded, as with no station in view.
// Each may be changed while the deployment runs (model_set on "ground_relay", an action that is
// journaled). Bit errors on the link are faults on the endpoint (`bit_errors`, `burst_errors`).
// ======================================================================
#ifndef WSTS_CORE_GROUNDRELAY_HPP
#define WSTS_CORE_GROUNDRELAY_HPP

#include <atomic>
#include <deque>
#include <functional>
#include <mutex>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <Wsts/Core/Bus.hpp>
#include <Wsts/Core/Control.hpp>

namespace Wsts {

//! The flight side of a ground relay's endpoint, for a model that stands between flight software
//! and the ground (a DMA engine or radio model). Open it from the model's `set("ground_endpoint",
//! ...)`, which the generated set-up calls with the endpoint of `ground_relay`.
class GroundPort {
  public:
    using Handler = std::function<void(const Bytes&)>;

    GroundPort() = default;
    //! Leaves the endpoint bound: a model is a static of the generated set-up, which may outlive
    //! the bus at exit. Call close() to unbind.
    ~GroundPort() = default;
    GroundPort(const GroundPort&) = delete;
    GroundPort& operator=(const GroundPort&) = delete;

    //! Bind the endpoint: what the ground sends is handed to `fromGround`, on the thread that
    //! applies it (the relay's, between two ticks in stepped time, or a scenario's). False when
    //! the endpoint is empty or the port is already open on another one.
    bool open(const std::string& endpoint, Handler fromGround);
    //! Towards the ground. Returns 0, or the driver status of an `error` fault on the endpoint.
    //! Downlink sent before the relay connects is held by it, as from a surrogate.
    int send(const Bytes& data) const;
    bool isOpen() const { return !m_endpoint.empty(); }
    const std::string& endpoint() const { return m_endpoint; }
    void close();

  private:
    std::string m_endpoint;
};

//! The ground end of a deployment's ground link, over TCP.
//! Parameters: endpoint, address ("host:port"; default: WSTS_GROUND_ADDRESS), backlog (bytes
//! of downlink held while no ground system is connected; default 4 MiB, 0 drops them), and the
//! link's: uplink_bps, downlink_bps (0: as fast as they come), downlink_buffer (default 64 KiB),
//! passes, pass_period, pass_duration, pass_offset (seconds of simulated time).
class GroundRelay : public Model, public ByteStreamDevice {
  public:
    //! Largest read from the ground system applied as one action
    static constexpr std::size_t CHUNK = 4096;
    //! Default of `backlog`
    static constexpr std::size_t BACKLOG = 4 * 1024 * 1024;
    //! Default of `downlink_buffer`
    static constexpr std::size_t DOWNLINK_BUFFER = 64 * 1024;

    GroundRelay() = default;
    ~GroundRelay() override;
    GroundRelay(const GroundRelay&) = delete;
    GroundRelay& operator=(const GroundRelay&) = delete;

    bool set(const std::string& key, const std::string& value) override;
    //! Nothing to keep over a reset: the ground relay is made again
    bool save(JsonObj& state) override {
        (void)state;
        return true;
    }
    //! `up` (0 or 1), `connections`, `uplink_bytes`, `downlink_bytes`, `held_bytes`, `dropped_bytes`,
    //! `in_pass` (0 or 1), `queued_uplink`, `queued_downlink`, `uplink_dropped_bytes`, and the
    //! link's parameters
    bool get(const std::string& key, std::string& value) override;
    void onBytes(const Bytes& tx, ByteSink& reply) override;
    //! Downlink still reaches the ground while recorded responses are replayed
    bool peer() const override { return true; }

    //! Start connecting. Without an address (none given and WSTS_GROUND_ADDRESS unset) the
    //! relay stays down and downlink is dropped (what was held before is too), so a deployment
    //! can run without a ground.
    void start();
    void stop();

    bool up() const { return m_up.load(); }
    std::uint64_t uplinkBytes() const { return m_uplink.load(); }
    std::uint64_t downlinkBytes() const { return m_downlink.load(); }
    std::uint64_t droppedBytes() const { return m_dropped.load(); }
    //! Downlink held for a ground system that is not connected
    std::uint64_t heldBytes() const;
    //! Connections made to the ground system so far
    std::uint64_t connections() const { return m_connections.load(); }
    //! What the ground sent that was discarded (outside a pass)
    std::uint64_t uplinkDroppedBytes() const { return m_uplinkDropped.load(); }
    //! Whether the link is up at this instant of simulated time (the pass schedule)
    bool inPass() const;
    //! Bytes waiting for the link: from the ground, and for it
    std::uint64_t queuedUplink() const;
    std::uint64_t queuedDownlink() const;
    const std::string& endpoint() const { return m_endpoint; }
    const std::string& address() const { return m_address; }

    //! The relay started in this process, or null (bridge status)
    static GroundRelay* active();
    //! As `ground.up`, `ground.endpoint`, `ground.connections`, `ground.uplink_bytes`,
    //! `ground.downlink_bytes`, `ground.held_bytes`, `ground.dropped_bytes`, when a relay is
    //! started (bridge status)
    static void status(JsonObj& out);

  private:
    void run();
    int connectSocket() const;
    //! Read from the ground system until it disconnects or the relay is stopped
    void serve(int fd);
    //! Apply what the ground system sent, as an action from outside
    void uplink(const Bytes& data);
    //! Drop what is held (m_sendMutex held)
    void dropHeld();
    //! Downlink that has crossed the link: to the ground system, or held for it (m_sendMutex held)
    void toGround(const Bytes& data);
    //! The link's parameters (m_sendMutex held)
    bool setLink(const std::string& key, const std::string& value);
    bool inPassLocked(std::uint64_t ns) const;
    //! Release what the link's rates allow since the last call, in simulated time
    void pace();
    //! What the ground sent, read from the socket: applied, queued for the link, or discarded
    void fromGround(const Bytes& data);

    std::string m_endpoint;
    std::string m_address;
    std::string m_host;
    std::uint16_t m_port = 0;

    std::thread m_thread;
    std::atomic<bool> m_running{false};
    std::atomic<bool> m_up{false};
    std::atomic<std::uint64_t> m_uplink{0};
    std::atomic<std::uint64_t> m_downlink{0};
    std::atomic<std::uint64_t> m_dropped{0};
    std::atomic<std::uint64_t> m_connections{0};
    std::uint64_t m_holdTick = 0;  //!< uplink is not read up to this tick (a restore's replay)
    std::atomic<std::uint64_t> m_uplinkDropped{0};
    std::thread m_pacer;
    // The link (m_sendMutex)
    std::uint64_t m_uplinkBps = 0;
    std::uint64_t m_downlinkBps = 0;
    std::size_t m_downlinkBuffer = DOWNLINK_BUFFER;
    std::vector<std::pair<std::uint64_t, std::uint64_t>> m_passes;  //!< [start, end) in ns
    std::uint64_t m_passPeriodNs = 0;
    std::uint64_t m_passDurationNs = 0;
    std::uint64_t m_passOffsetNs = 0;
    Bytes m_upQueue;    //!< from the ground, waiting for the uplink's rate
    Bytes m_downQueue;  //!< from flight software, waiting for the downlink's rate
    std::uint64_t m_lastPaceNs = 0;
    std::uint64_t m_upCredit = 0;    //!< bits the uplink may still carry
    std::uint64_t m_downCredit = 0;  //!< bits the downlink may still carry
    bool m_wasInPass = true;
    mutable std::mutex m_sendMutex;  //!< m_fd, writes to it, and what is held
    int m_fd = -1;
    std::size_t m_backlog = BACKLOG;
    std::deque<Bytes> m_held;  //!< downlink waiting for a ground system, whole sends in order
    std::size_t m_heldBytes = 0;
    bool m_noGround = false;  //!< started without an address: nothing is held
};

}  // namespace Wsts

#endif
