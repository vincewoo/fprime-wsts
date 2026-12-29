// ======================================================================
// \title  LinkBus.hpp
// \brief  The master end of a multi-drop link: one master, several boards on one wire
//
// A link of kind `bus` joins one byte stream endpoint of a master element (a flight computer
// on an RS-485-like line) to one endpoint of each of several board elements. On the wire
// every board hears what the master sends, and the master hears what any board sends.
//
// It is made of point-to-point links, one per board, named <bus>.<board>: each is an
// ordinary stream link (LinkByteStream) with its own socket, <WSTS_LINK_DIR>/<bus>.<board>.sock.
// A board's end is a plain LinkByteStream (role "connect"): a board cannot tell that it is on
// a bus. The master's end is this model, the one device on the master's endpoint: what
// flight software sends there is sent on every branch (in the order the branches were
// given), and what any branch receives is delivered to the master's endpoint, in the order
// it arrives. Boards do not hear one another.
//
// Each branch registers as a link of its own (LinkRegistry, Control's inbound links), so the
// bridge's status, the conductor's counts in lockstep and faults addressed to one branch work
// as for any link. A board that is not connected is silent: what the master sends it is
// dropped in real time (counted in that branch's dropped()), as on a wire with no board at
// that drop, and held for it in lockstep, as on any link.
//
// With a baud rate (LinkTiming.hpp) what the master sends takes its time on the line once, for
// all boards, and the ends share one line (LinkLine.hpp): what one sends while another is
// sending is garbled for whoever hears it. On a full duplex bus (two pairs: the master sends on
// one, the boards share the other) only boards collide with each other. Without a baud rate, or
// without `line`, two boards answering at once are both delivered, whole.
//
// Not modelled: drive-enable timing.
// ======================================================================
#ifndef WSTS_CORE_LINKBUS_HPP
#define WSTS_CORE_LINKBUS_HPP

#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

#include <Wsts/Core/Bus.hpp>
#include <Wsts/Core/Control.hpp>
#include <Wsts/Core/Link.hpp>

namespace Wsts {

//! The master's end of a multi-drop bus link.
//! Parameters: endpoint, link (the bus's name), role ("master"), branches (the boards'
//! names, comma-separated, each once), address.<board> (a branch's socket path; default
//! <WSTS_LINK_DIR>/<bus>.<board>.sock), line (the name of the line the ends collide on, or a
//! path; none: no collisions), duplex ("half", the default, or "full"), and those of the timing
//! of what the master sends (LinkTiming.hpp), which may change while the bus runs.
class LinkBus : public Model, public ByteStreamDevice {
  public:
    LinkBus() = default;
    ~LinkBus() override;
    LinkBus(const LinkBus&) = delete;
    LinkBus& operator=(const LinkBus&) = delete;

    bool set(const std::string& key, const std::string& value) override;
    //! Nothing to keep over a reset: the link is made again
    bool save(JsonObj& state) override {
        (void)state;
        return true;
    }
    bool get(const std::string& key, std::string& value) override;
    void onBytes(const Bytes& tx, ByteSink& reply) override;
    bool peer() const override { return true; }

    //! Start every branch (each listens for its board)
    void start();
    void stop();

    //! The branch to this board, or null
    LinkByteStream* branch(const std::string& board);
    //! Branches whose board is connected
    std::size_t up() const;
    std::size_t branches() const { return m_branches.size(); }

  private:
    struct Branch {
        std::string board;
        std::unique_ptr<LinkByteStream> link;
    };

    std::string m_endpoint;
    std::string m_name;
    std::map<std::string, std::string> m_addresses;  //!< address.<board>, until the branches exist
    std::vector<Branch> m_branches;
    bool m_started = false;
    std::mutex m_sendMutex;  //!< held from timing a message to sending it on every branch
    LinkTimer m_timer;
    LinkLine m_line;
    std::string m_lineName;
    bool m_halfDuplex = true;
};

}  // namespace Wsts

#endif
