// ======================================================================
// \title  SimSamdProcTime.cpp
// \brief  Simulation surrogate for the time source of fprime-samd: the time since the boot
// ======================================================================
#include <Wsts/Samd21/SimSamdProcTime/SimSamdProcTime.hpp>

#include <Wsts/Core/Control.hpp>

namespace Wsts {

SimSamdProcTime::SimSamdProcTime(const char* compName)
    : SimSamdProcTimeComponentBase(compName), m_boot(std::chrono::steady_clock::now()) {}

void SimSamdProcTime::getTime_handler(FwIndexType portNum, Fw::Time& time) {
    (void)portNum;
    const Control& control = Control::get();
    const U64 us = control.stepped()
                       ? control.uptimeNs() / 1000u
                       : static_cast<U64>(std::chrono::duration_cast<std::chrono::microseconds>(
                                              std::chrono::steady_clock::now() - m_boot)
                                              .count());
    time = Fw::Time(TimeBase::TB_PROC_TIME, static_cast<U32>(us / 1000000u), static_cast<U32>(us % 1000000u));
}

}  // namespace Wsts
