// ======================================================================
// \title  SimSamdProcTime.hpp
// \brief  Simulation surrogate for the time source of fprime-samd: the time since the boot
// ======================================================================
#ifndef WSTS_SIM_SAMD_PROC_TIME_HPP
#define WSTS_SIM_SAMD_PROC_TIME_HPP

#include <chrono>

#include <Wsts/Samd21/SimSamdProcTime/SimSamdProcTimeComponentAc.hpp>

namespace Wsts {

class SimSamdProcTime final : public SimSamdProcTimeComponentBase {
  public:
    explicit SimSamdProcTime(const char* compName);
    ~SimSamdProcTime() = default;

  private:
    void getTime_handler(FwIndexType portNum, Fw::Time& time) override;

    std::chrono::steady_clock::time_point m_boot;
};

}  // namespace Wsts

#endif
