#include "Components/HubGuard/HubGuard.hpp"

#include <Fw/Types/Assert.hpp>

namespace Components {

HubGuard::HubGuard(const char* compName)
    : HubGuardComponentBase(compName), m_limit(0), m_waiting(0), m_dropped(0), m_timedOut(0) {}

void HubGuard::configure(U32 limit) {
    FW_ASSERT(limit > 0);
    m_limit = limit;
}

void HubGuard::messageIn_handler(FwIndexType portNum, Fw::Buffer& fwBuffer) {
    (void)portNum;
    FW_ASSERT(m_limit > 0);
    m_mutex.lock();
    const bool pass = m_waiting < m_limit;
    if (pass) {
        m_waiting++;
    } else {
        m_dropped++;
    }
    m_mutex.unLock();
    if (pass) {
        this->messageOut_out(0, fwBuffer);
    } else {
        this->messageReturnOut_out(0, fwBuffer);
    }
}

void HubGuard::messageReturnIn_handler(FwIndexType portNum, Fw::Buffer& fwBuffer) {
    (void)portNum;
    this->messageReturnOut_out(0, fwBuffer);
    U32 dropped = 0;
    U32 timedOut = 0;
    m_mutex.lock();
    FW_ASSERT(m_waiting > 0);
    m_waiting--;
    // Not before the messages that waited are through: the report needs a place too
    if (m_waiting <= m_limit / 2) {
        dropped = m_dropped;
        timedOut = m_timedOut;
        m_dropped = 0;
        m_timedOut = 0;
    }
    m_mutex.unLock();
    if (dropped > 0 || timedOut > 0) {
        this->log_WARNING_HI_MessagesLost(dropped, timedOut);
    }
}

Drv::ByteStreamStatus HubGuard::sendIn_handler(FwIndexType portNum, Fw::Buffer& sendBuffer) {
    (void)portNum;
    const Drv::ByteStreamStatus status = this->sendOut_out(0, sendBuffer);
    if (status != Drv::ByteStreamStatus::SEND_RETRY) {
        return status;
    }
    // Part of the frame may be on its way: the receiver finds the next frame by its start word
    m_mutex.lock();
    m_timedOut++;
    m_mutex.unLock();
    return Drv::ByteStreamStatus::OP_OK;
}

}  // namespace Components
