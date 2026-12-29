// ======================================================================
// \title  LinkTiming.hpp
// \brief  When what a link carries is on the wire, and when it has arrived
//
// A link between two elements carries messages as fast as the host does, unless it is given
// the timing of the line it stands for:
//
// - `baud`: bits a second. A message occupies the line for its bytes times `bits_per_byte`
//   (10 by default: a start bit, eight data bits and a stop bit) and has arrived when its last
//   bit has. What is sent while the line is busy waits for it, so a sender that asks for more
//   than the line carries sees its messages arrive later and later.
// - `latency_ms`: from a bit leaving the sender to its arrival (propagation, a switch, a modem).
// - `tx_buffer`: bytes that may wait for the line (default 64 KiB). A message that does not fit
//   behind what already waits is lost whole. One sent on an idle line always goes.
//
// Each end times what it sends (LinkTimer) and stamps the message with the result (LinkStamp).
// The receiving end holds it until it has arrived (LinkInbox). In lockstep all of it is simulated
// time: a message is delivered at the receiver's first tick later than its arrival, the same in
// every run. In real time the elements' tick counts do not agree with each other, so the stamps
// are of the host's monotonic clock, which every process on it shares, and durations are divided
// by the rate the simulation runs at.
//
// A message is delivered whole, when its last byte has arrived. A link may be told to merge messages
// instead (LinkInbox::merge), as a TCP connection does: what has arrived is then one run of bytes.
// ======================================================================
#ifndef WSTS_CORE_LINKTIMING_HPP
#define WSTS_CORE_LINKTIMING_HPP

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <functional>
#include <mutex>
#include <string>

#include <Wsts/Core/Bus.hpp>
#include <Wsts/Core/LinkRegistry.hpp>

namespace Wsts {

//! When a message is on the wire and when it has arrived. Only one of the two clocks is in use
//! at a time (simulated time in lockstep, else the host's); in the other the message takes no
//! time and has arrived at once.
struct LinkStamp {
    std::uint64_t timeNs = 0;          //!< simulated time it has arrived at
    std::uint64_t startNs = 0;         //!< ... its first bit is sent at
    std::uint64_t durationNs = 0;      //!< ... it occupies the line for
    std::uint64_t hostNs = 0;          //!< the same three on the host's monotonic clock
    std::uint64_t hostStartNs = 0;
    std::uint64_t hostDurationNs = 0;
};

//! What precedes each message between two ends: its length and its stamp
struct LinkHeader {
    static constexpr std::size_t SIZE = 4 + 6 * 8;
    static void encode(std::uint32_t size, const LinkStamp& stamp, std::uint8_t (&out)[SIZE]);
    static void decode(const std::uint8_t* in, std::uint32_t& size, LinkStamp& stamp);
};

//! Times what one end of a link sends
class LinkTimer {
  public:
    static constexpr std::uint64_t TX_BUFFER = 64 * 1024;

    //! Whether `key` is a parameter of the timing: baud, bits_per_byte, latency_ms, tx_buffer.
    //! They may be set while the link runs: they hold for what is sent from then on.
    static bool isKey(const std::string& key);
    bool set(const std::string& key, const std::string& value);
    bool get(const std::string& key, std::string& value) const;

    //! A parameter was set: the link reports its use
    bool timed() const;
    //! Place a message of this many bytes on the line, now. False when it is lost: the transmit
    //! buffer has no room for it.
    bool plan(std::size_t bytes, LinkStamp& stamp);
    //! How the line has been used by this end (collisions are the receiver's to count)
    LinkUse use() const;

  private:
    //! What still waits for the line, or is on it, in simulated nanoseconds (m_mutex held)
    std::uint64_t remaining(bool simulated) const;

    mutable std::mutex m_mutex;
    bool m_timed = false;
    std::uint64_t m_baud = 0;  //!< 0: no time on the line
    std::uint64_t m_bitsPerByte = 10;
    std::uint64_t m_latencyNs = 0;
    std::uint64_t m_buffer = TX_BUFFER;
    std::uint64_t m_freeNs = 0;         //!< simulated time the line is free from
    std::uint64_t m_arrivedNs = 0;      //!< ... the last message has arrived at: none overtakes it
    std::uint64_t m_hostFreeNs = 0;     //!< the same on the host's clock
    std::uint64_t m_hostArrivedNs = 0;
    std::uint64_t m_onLineNs = 0;       //!< simulated time all messages take on the line
    std::uint64_t m_longestWaitNs = 0;
    std::uint64_t m_lost = 0;
};

//! Holds what one end of a link has received until it is to be delivered to flight software
class LinkInbox {
  public:
    //! Hands a message to flight software. `simulated`: the clock its stamp is read on.
    using Deliver = std::function<void(Bytes& data, const LinkStamp& stamp, bool simulated)>;

    //! Merge messages (0, the default: do not): those that have arrived by the time they are
    //! delivered are handed on as one run of bytes, cut into reads of at most this many. Where one
    //! message ends and the next begins is lost, and a cut may fall inside one, as on a TCP
    //! connection. May change while the link runs.
    void merge(std::size_t readSize) { m_readSize.store(readSize); }

    //! A message came in from the other end
    void put(const LinkStamp& stamp, Bytes data);
    std::uint64_t received() const;
    //! The other end boots again: count from 0. What it had sent before is still delivered
    void restart();
    //! A message the other end did not send (not counted)
    void add(const LinkStamp& stamp, Bytes data);
    void expect(std::uint64_t received);
    //! Lockstep (Inbound::deliverDue), for the link of this name
    std::string deliverDue(const std::string& link,
                           std::uint64_t beforeNs,
                           std::chrono::steady_clock::time_point limit,
                           const Deliver& deliver);
    //! Real time: deliver what has arrived by the host's clock. Nothing in lockstep.
    void deliverArrived(const Deliver& deliver);
    //! Real time: how long until the next message has arrived, `longest` at most
    std::chrono::nanoseconds untilNext(std::chrono::nanoseconds longest) const;
    bool empty() const;

  private:
    struct Message {
        LinkStamp stamp;
        Bytes data;
    };
    //! The reads these messages make: themselves, unless they are merged
    std::deque<Message> reads(std::deque<Message> messages) const;

    std::atomic<std::size_t> m_readSize{0};  //!< 0: messages are not merged
    mutable std::mutex m_mutex;
    std::condition_variable m_arrived;
    std::deque<Message> m_messages;  //!< in the order they were sent in, and so of their arrival
    std::uint64_t m_received = 0;
    std::uint64_t m_expected = 0;
};

//! The host's monotonic clock as the kernel gives it, on any thread: flight software's tasks read
//! one that runs ahead with simulated time (Wsts/Os/HostClock.cpp)
std::uint64_t hostMonotonicNs();

//! Wait until `fd` can be read or this time has passed. As poll(): > 0 when it can be read.
int waitReadable(int fd, std::chrono::nanoseconds longest);

}  // namespace Wsts

#endif
