// ======================================================================
// \title  SimTime.hpp
// \brief  Time source of a simulated deployment: the host's clock, or simulated time
// ======================================================================
#ifndef WSTS_SIM_TIME_HPP
#define WSTS_SIM_TIME_HPP

#include <Os/Mutex.hpp>
#include <Os/RawTime.hpp>
#include <Wsts/Svc/SimTime/SimTimeComponentAc.hpp>

namespace Wsts {

class SimTime final : public SimTimeComponentBase {
  public:
    explicit SimTime(const char* compName);
    ~SimTime() = default;

    //! Stand-in for Svc.OsTime's set_epoch(), which a flight topology's set-up code calls
    //! directly. From then on time is the epoch plus the raw time elapsed since `os_time`, as
    //! Svc.OsTime gives it. The raw time is flight software's wall clock (Wsts::SimRawTime):
    //! simulated time in stepped time, so two runs stamp alike
    void set_epoch(const Fw::Time& fw_time, const Os::RawTime& os_time);

  private:
    void timeGetPort_handler(FwIndexType portNum, Fw::Time& time) override;
    void setEpoch_handler(FwIndexType portNum, const Fw::Time& fw_time, const Os::RawTime& os_time) override;
    void SetCurrentTime_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 seconds_now) override;

    Os::Mutex m_epochLock;
    Fw::Time m_epoch;        //!< the time at m_epochRaw
    Os::RawTime m_epochRaw;
    bool m_epochValid;       //!< an epoch was set: time is kept from it, as Svc.OsTime does
};

}  // namespace Wsts

#endif
