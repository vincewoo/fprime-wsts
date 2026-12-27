// ======================================================================
// \title  LinkLine.hpp
// \brief  The one line the ends of a bus link share: who was sending when, and collisions
//
// On a multi-drop line (LinkBus) two ends that send at the same time garble each other. Whether
// that happened is known only when both transmissions are, and the ends are processes of their
// own. They share a file, <WSTS_LINK_DIR>/<bus>.line, that each end writes its transmissions to
// as it sends. When a message has arrived, its receiver looks there for what others sent while
// it was on the line, and garbles the bytes that were under way at the same time.
//
// In lockstep that is the same in every run. A message is delivered at a tick later than its end
// on the line, so whatever overlapped it was sent before that tick, in instants the conductor
// has seen finished; and which bytes are garbled, and into what, depends only on the times.
//
// The file is a ring of the last SLOTS transmissions, mapped by every end and locked with
// flock(), which the kernel releases if an element is killed.
// ======================================================================
#ifndef WSTS_CORE_LINKLINE_HPP
#define WSTS_CORE_LINKLINE_HPP

#include <cstdint>
#include <mutex>
#include <string>

#include <Wsts/Core/Bus.hpp>
#include <Wsts/Core/LinkTiming.hpp>

namespace Wsts {

class LinkLine {
  public:
    static constexpr std::size_t SLOTS = 4096;
    static constexpr std::uint32_t MASTER = 0;

    LinkLine() = default;
    ~LinkLine();
    LinkLine(const LinkLine&) = delete;
    LinkLine& operator=(const LinkLine&) = delete;

    //! What an end is known by on the line: MASTER, or this for a board (its link's name)
    static std::uint32_t sender(const std::string& name);

    bool open(const std::string& path);
    void close();

    //! `sender` transmits a message with this stamp
    void transmit(std::uint32_t sender, const LinkStamp& stamp);
    //! Garble the bytes of a message from `sender` that were on the line while another end was
    //! sending. True when there were any. `simulated`: the clock to read the stamps on.
    bool garble(std::uint32_t sender, const LinkStamp& stamp, bool simulated, Bytes& data);

  private:
    struct Slot;
    struct Ring;

    std::mutex m_mutex;  //!< flock() does not keep threads that share m_fd apart
    int m_fd = -1;
    Ring* m_ring = nullptr;
};

//! Where a file the ends of a link share is: `name` itself if it is a path, else
//! <WSTS_LINK_DIR>/<name><suffix>
std::string linkPath(const std::string& name, const std::string& suffix);

}  // namespace Wsts

#endif
