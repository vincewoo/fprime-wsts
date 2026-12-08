// ======================================================================
// \title  SimTime.cpp
// \brief  Time source of a simulated deployment: the host's clock, or simulated time
// ======================================================================
#include <Wsts/Svc/SimTime/SimTime.hpp>

#include <Fw/Time/TimeInterval.hpp>
#include <Wsts/Core/Control.hpp>

namespace Wsts {

SimTime::SimTime(const char* compName)
    : SimTimeComponentBase(compName), m_epoch(Fw::ZERO_TIME), m_epochRaw(), m_epochValid(false) {}

void SimTime::timeGetPort_handler(FwIndexType portNum, Fw::Time& time) {
    (void)portNum;
    // The same time base either way: ground tools take both for a workstation's clock
    std::uint32_t seconds = 0;
    std::uint32_t microseconds = 0;
    Fw::Time epoch;
    Os::RawTime epochRaw;
    bool epochValid = false;
    {
        Os::ScopeLock lock(m_epochLock);
        epoch = m_epoch;
        epochRaw = m_epochRaw;
        epochValid = m_epochValid;
    }
    Os::RawTime now;
    Fw::TimeInterval elapsed;
    if (epochValid && now.now() == Os::RawTime::OP_OK &&
        now.getTimeInterval(epochRaw, elapsed) == Os::RawTime::OP_OK) {
        // Svc.OsTime's time: the epoch plus the raw time since (an interval has no sign, as there)
        Fw::Time kept = epoch;
        kept.add(elapsed.getSeconds(), elapsed.getUSeconds());
        seconds = kept.getSeconds();
        microseconds = kept.getUSeconds();
    } else {
        Control::get().flightTime(seconds, microseconds);
    }
    time.set(TimeBase::TB_WORKSTATION_TIME, seconds, microseconds);
}

void SimTime::set_epoch(const Fw::Time& fw_time, const Os::RawTime& os_time) {
    Os::ScopeLock lock(m_epochLock);
    m_epoch = fw_time;
    m_epochRaw = os_time;
    m_epochValid = true;
}

void SimTime::setEpoch_handler(FwIndexType portNum, const Fw::Time& fw_time, const Os::RawTime& os_time) {
    (void)portNum;
    this->set_epoch(fw_time, os_time);
}

void SimTime::SetCurrentTime_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 seconds_now) {
    // As Svc.OsTime: an epoch of this component from now on. The host's clock is not touched
    Os::RawTime now;
    const Os::RawTime::Status status = now.now();
    if (status != Os::RawTime::OP_OK) {
        this->log_WARNING_HI_SetCurrentTimeError(static_cast<U32>(status));
        this->cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::EXECUTION_ERROR);
        return;
    }
    this->set_epoch(Fw::Time(seconds_now, 0), now);
    this->cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK);
}

}  // namespace Wsts
