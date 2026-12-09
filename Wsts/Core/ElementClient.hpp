// ======================================================================
// \title  ElementClient.hpp
// \brief  A connection from one element of a system to another element's bridge
//
// The ground element of a system forwards commands for the simulation of an element the GDS
// cannot reach (`gds: false`, no hub in flight) to that element's bridge: the generated
// `WstsAdapted.<Element>Element` components (python/fprime_wsts/forward.py) hold one each.
// What is forwarded is an ordinary action of the other element, applied, recorded and
// journaled there as one from any other client of its bridge is.
//
// The address is the element's bridge as the run gives it: WSTS_ELEMENT_BRIDGES, set by
// `fprime-wsts run` for every element of a system, is a list of `<element>=<address>` joined
// by commas (tcp:<port>, tcp:<host>:<port>, unix:<path>). A request waits for its answer up to
// its time-out; a connection that fails is opened again by the next request.
// ======================================================================
#ifndef WSTS_CORE_ELEMENT_CLIENT_HPP
#define WSTS_CORE_ELEMENT_CLIENT_HPP

#include <cstdint>
#include <mutex>
#include <string>

#include <Wsts/Core/Json.hpp>

namespace Wsts {

class ElementClient {
  public:
    //! The client of `element`'s bridge. `address` overrides WSTS_ELEMENT_BRIDGES.
    explicit ElementClient(std::string element, std::string address = "");
    ~ElementClient();
    ElementClient(const ElementClient&) = delete;
    ElementClient& operator=(const ElementClient&) = delete;

    const std::string& element() const { return m_element; }

    //! Send one request (an action or a query, without "id") and wait for its answer. True
    //! when the element answered `ok`; otherwise `error` says why (the element's own error,
    //! or that it could not be reached). `answer` is the whole answer when there was one.
    bool request(const JsonObj& request, JsonObj& answer, std::string& error, unsigned timeoutMs = 5000);

    //! The address of `element` in a WSTS_ELEMENT_BRIDGES list, or "" when it has none
    static std::string addressIn(const std::string& list, const std::string& element);

  private:
    bool connectLocked(std::string& error);
    void closeLocked();

    std::string m_element;
    std::string m_address;
    std::mutex m_mutex;
    int m_fd = -1;
    std::string m_buffer;
    std::int64_t m_nextId = 1;
};

}  // namespace Wsts

#endif
