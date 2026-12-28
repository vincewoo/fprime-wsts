#ifndef COMPONENTS_HUB_GUARD_HPP
#define COMPONENTS_HUB_GUARD_HPP

#include "Components/HubGuard/HubGuardComponentAc.hpp"

#include <Os/Mutex.hpp>

namespace Components {

class HubGuard final : public HubGuardComponentBase {
  public:
    explicit HubGuard(const char* compName);
    ~HubGuard() = default;

    //! Set the limit, before any message comes. The buffer manager needs more buffers than that,
    //! for its other users, and the queue's task room for more messages.
    void configure(U32 limit  //!< Messages of the hub that may wait to be sent
    );

  private:
    void messageIn_handler(FwIndexType portNum, Fw::Buffer& fwBuffer) override;
    void messageReturnIn_handler(FwIndexType portNum, Fw::Buffer& fwBuffer) override;
    Drv::ByteStreamStatus sendIn_handler(FwIndexType portNum, Fw::Buffer& sendBuffer) override;

    Os::Mutex m_mutex;  //!< Messages come from any thread. Not held while calling a port
    U32 m_limit;        //!< 0 until configured
    U32 m_waiting;      //!< Messages let through and not returned yet
    U32 m_dropped;      //!< Since the last report
    U32 m_timedOut;     //!< Since the last report
};

}  // namespace Components

#endif
