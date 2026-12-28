#ifndef COMPONENTS_COMMAND_GATE_HPP
#define COMPONENTS_COMMAND_GATE_HPP

#include "Components/CommandGate/CommandGateComponentAc.hpp"

#include <Os/Mutex.hpp>
#include <Os/RawTime.hpp>

namespace Components {

class CommandGate final : public CommandGateComponentBase {
  public:
    explicit CommandGate(const char* compName);
    ~CommandGate() = default;

    //! Set the limit, before any command comes. A command in progress takes at most one place
    //! in its dispatcher's queue, so a queue with room for `limit` messages and the
    //! dispatcher's other calls cannot fill up.
    void configure(U32 limit,         //!< Commands that may wait for their responses
                   U32 timeoutSeconds  //!< Without a command let through or a response for so long, none is waited for
    );

  private:
    void cmdIn_handler(FwIndexType portNum, Fw::ComBuffer& data, U32 context) override;
    void statusIn_handler(FwIndexType portNum,
                          FwOpcodeType opCode,
                          U32 cmdSeq,
                          const Fw::CmdResponse& response) override;

    Os::Mutex m_mutex;     //!< Commands and responses come on different threads. Not held while calling a port
    U32 m_limit;           //!< 0 until configured
    U32 m_timeoutUs;
    U32 m_waiting;         //!< Commands let through and not answered yet
    U32 m_refused;
    Os::RawTime m_latest;  //!< When a command was last let through or answered
};

}  // namespace Components

#endif
