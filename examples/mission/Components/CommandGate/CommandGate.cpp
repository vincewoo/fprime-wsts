#include "Components/CommandGate/CommandGate.hpp"

#include <Fw/Cmd/CmdPacket.hpp>
#include <Fw/Types/Assert.hpp>

namespace Components {

CommandGate::CommandGate(const char* compName)
    : CommandGateComponentBase(compName), m_limit(0), m_timeoutUs(0), m_waiting(0), m_refused(0) {}

void CommandGate::configure(U32 limit, U32 timeoutSeconds) {
    FW_ASSERT(limit > 0);
    FW_ASSERT(timeoutSeconds <= 4000, static_cast<FwAssertArgType>(timeoutSeconds));  // microseconds in a U32
    m_limit = limit;
    m_timeoutUs = timeoutSeconds * 1000000;
}

void CommandGate::cmdIn_handler(FwIndexType portNum, Fw::ComBuffer& data, U32 context) {
    (void)portNum;
    FW_ASSERT(m_limit > 0);
    Os::RawTime now;
    (void)now.now();
    U32 missing = 0;
    U32 refused = 0;
    m_mutex.lock();
    if (m_waiting > 0) {
        U32 quietUs = 0;
        // An interval too long for the result is a long one too
        if (now.getDiffUsec(m_latest, quietUs) != Os::RawTime::OP_OK || quietUs >= m_timeoutUs) {
            missing = m_waiting;
            m_waiting = 0;
        }
    }
    const U32 waiting = m_waiting;
    const bool pass = waiting < m_limit;
    if (pass) {
        m_waiting++;
        m_latest = now;
    } else {
        refused = ++m_refused;
    }
    m_mutex.unLock();

    if (missing > 0) {
        this->log_WARNING_HI_CommandRefused_ThrottleClear();
        this->log_WARNING_LO_ResponsesMissing(missing);
    }
    if (pass) {
        this->cmdOut_out(0, data, context);
        return;
    }
    data.resetDeser();  // the command splitter has read it
    Fw::CmdPacket packet;
    const FwOpcodeType opCode = (packet.deserializeFrom(data) == Fw::FW_SERIALIZE_OK) ? packet.getOpCode() : 0;
    this->log_WARNING_HI_CommandRefused(opCode, waiting);
    this->tlmWrite_CommandsRefused(refused);
    this->statusOut_out(0, opCode, context, Fw::CmdResponse::BUSY);
}

void CommandGate::statusIn_handler(FwIndexType portNum,
                                   FwOpcodeType opCode,
                                   U32 cmdSeq,
                                   const Fw::CmdResponse& response) {
    (void)portNum;
    m_mutex.lock();
    // A response that comes after its command was given up is passed on, not counted
    bool eased = false;
    if (m_waiting > 0) {
        m_waiting--;
        eased = (m_waiting == m_limit / 2);  // not 0: a command whose response was lost still counts
    }
    (void)m_latest.now();
    m_mutex.unLock();
    if (eased) {
        this->log_WARNING_HI_CommandRefused_ThrottleClear();
    }
    this->statusOut_out(0, opCode, cmdSeq, response);
}

}  // namespace Components
