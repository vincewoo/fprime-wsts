// ======================================================================
// \title  Link.hpp
// \brief  Links between simulated deployments (multi-element systems)
//
// A system of several compute elements runs as one process per element. A link joins a
// byte stream endpoint of one element to an endpoint of another: what flight software
// sends on one side arrives on the other, as it would over a UART or a network connection
// between the two computers.
//
// A link may have the timing of the line it stands for, a baud rate and a latency
// (LinkTiming.hpp). Without, what is sent has arrived at once.
//
// The link is a device model, so it sits behind the bus like any other: faults on either
// endpoint act on the traffic, and each side's recorder sees it.
//
// Transport: a Unix stream socket named <WSTS_LINK_DIR>/<link>.sock, which `fprime-wsts run`
// sets for every element of a system. One side listens and the other connects; both keep
// trying, so elements may start in any order and may be restarted. Each send by flight
// software travels as one message and is delivered whole: a length, the times it is on the
// line and has arrived at (LinkStamp), the bytes.
//
// Lockstep (docs/stepped-time.md, phase 4): what arrives is held, and delivered at the start
// of the first tick of this element later than the time it has arrived at (the time it was sent
// at, for a link without timing). What flight
// software sends before the peer is connected waits for it rather than being lost. Each end
// counts what it sent and received; the conductor tells the receiving end how many messages
// will have arrived before a tick (expect()), so that a tick never starts before them.
// ======================================================================
#ifndef WSTS_CORE_LINK_HPP
#define WSTS_CORE_LINK_HPP

#include <atomic>
#include <deque>
#include <mutex>
#include <string>
#include <thread>

#include <Wsts/Core/Bus.hpp>
#include <Wsts/Core/Control.hpp>
#include <Wsts/Core/LinkLine.hpp>
#include <Wsts/Core/LinkRegistry.hpp>
#include <Wsts/Core/LinkTiming.hpp>

namespace Wsts {

//! One end of a byte stream link to another simulated deployment.
//! Parameters: endpoint, link (name), role ("listen" or "connect"), address (socket path;
//! default <WSTS_LINK_DIR>/<link>.sock), and those of its timing (LinkTiming.hpp), which may
//! change while it runs. merge_messages ("true": what has arrived is delivered as one run of bytes, in
//! reads of at most read_size, 1024 by default, as from a TCP connection; "false", the default: each
//! message whole) may change while it runs too. A board of a bus also: line (the bus's name, or a path: the line the
//! ends share, on which they collide) and duplex ("half", the default: a board hears its master
//! on the wire the boards send on; "full": on a pair of its own).
class LinkByteStream : public Model, public ByteStreamDevice, public Inbound, public LinkEnd {
  public:
    LinkByteStream() = default;
    ~LinkByteStream() override;
    LinkByteStream(const LinkByteStream&) = delete;
    LinkByteStream& operator=(const LinkByteStream&) = delete;

    bool set(const std::string& key, const std::string& value) override;
    //! Nothing to keep over a reset: the link is made again
    bool save(JsonObj& state) override {
        (void)state;
        return true;
    }
    bool get(const std::string& key, std::string& value) override;
    void onBytes(const Bytes& tx, ByteSink& reply) override;
    bool peer() const override { return true; }

    //! Start connecting. Without an address (WSTS_LINK_DIR unset and none given) the link
    //! stays down, so that an element can still be run on its own.
    void start();
    void stop();

    //! The peer is connected
    bool up() const { return m_up.load(); }
    //! Messages discarded because the peer was not connected
    std::uint64_t dropped() const { return m_dropped.load(); }

    //! Messages sent to the peer (or waiting for it, in lockstep), and received from it
    std::uint64_t sent() const override { return m_sent.load(); }
    std::uint64_t received() const override { return m_inbox.received(); }
    //! Lockstep: this many messages will have arrived before the next tick takes what is due
    void expect(std::uint64_t received) override { m_inbox.expect(received); }
    std::string deliverDue(std::uint64_t beforeNs, std::chrono::steady_clock::time_point limit) override;

    bool isUp() const override { return m_up.load(); }
    bool use(LinkUse& use) const override;

    //! This end is a bus's master's branch to `board` (its link's name), timed and on the line as
    //! the master is. `line` is null where collisions are not simulated.
    void joinBus(LinkTimer& timer, LinkLine* line, const std::string& board);
    //! Send a message that has been given its times
    void transmit(const Bytes& tx, const LinkStamp& stamp);
    const std::string& name() const override { return m_name; }
    bool peerDown(bool down, std::chrono::milliseconds limit) override;
    LinkByteStream* byteStream() override { return this; }

    //! Links started in this process, and how many of them have a connected peer (bridge
    //! status). Every kind of link counts, not only stream links.
    static std::uint32_t started();
    static std::uint32_t connected();
    //! The stream link of this name started in this process, or null (any link kind: see
    //! LinkRegistry::find)
    static LinkByteStream* find(const std::string& name);
    //! What each link started in this process sent and received, as `link.<name>.sent` and
    //! `link.<name>.received` (bridge status)
    static void traffic(JsonObj& out);

  private:
    //! Hand a message that has arrived to flight software
    void deliver(Bytes& data, const LinkStamp& stamp, bool simulated);
    void deliverArrived();
    void run();
    int listenSocket();
    int connectSocket();
    //! Receive from the peer until it disconnects or the link is stopped
    void serve(int fd);
    //! Take in one message. Its size on the socket, or 0: disconnected, stopped or corrupted
    std::size_t readMessage(int fd);
    bool readFully(int fd, std::uint8_t* data, std::size_t size);
    //! Write one message (m_sendMutex held). False if the peer is not there.
    bool writeMessage(const LinkStamp& stamp, const Bytes& data);

    struct Message {
        LinkStamp stamp;
        Bytes data;
    };

    std::string m_endpoint;
    std::string m_name;
    std::string m_address;
    bool m_listen = false;

    std::thread m_thread;
    std::atomic<bool> m_running{false};
    std::atomic<bool> m_peerDown{false};  //!< the other computer is down: what is sent is lost
    std::atomic<bool> m_up{false};
    std::atomic<std::uint64_t> m_dropped{0};
    std::atomic<std::uint64_t> m_sent{0};
    std::mutex m_timeMutex;  //!< held from timing a message to sending it
    std::mutex m_sendMutex;  //!< m_fd, writes to it, and m_outbox
    int m_fd = -1;
    std::deque<Message> m_outbox;  //!< lockstep: sent before the peer was connected

    LinkInbox m_inbox;  //!< arrived, not yet delivered
    std::atomic<bool> m_merge{false};  //!< merge what has arrived into reads of m_readSize
    std::size_t m_readSize = 1024;
    LinkTimer m_ownTimer;
    LinkTimer* m_timer = &m_ownTimer;  //!< a bus's master has one for all its branches
    LinkLine m_ownLine;
    LinkLine* m_line = nullptr;  //!< a bus: the line its ends share, while collisions are simulated
    std::string m_lineName;
    bool m_hearsLine = true;     //!< what others send garbles what this end receives
    std::uint32_t m_from = LinkLine::MASTER;  //!< who sends what this end receives, on the line
    std::atomic<std::uint64_t> m_collisions{0};
};

}  // namespace Wsts

#endif
