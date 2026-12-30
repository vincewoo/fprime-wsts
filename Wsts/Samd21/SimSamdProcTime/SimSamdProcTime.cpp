// ======================================================================
// \title  SimSamdProcTime.cpp
// \brief  Simulation surrogate for the time source of fprime-samd: the time since the boot
// ======================================================================
#include <Wsts/Samd21/SimSamdProcTime/SimSamdProcTime.hpp>

#include <Wsts/Core/Control.hpp>
#include <Wsts/Core/Processor.hpp>

namespace Wsts {

SimSamdProcTime::SimSamdProcTime(const char* compName)
    : SimSamdProcTimeComponentBase(compName), m_boot(std::chrono::steady_clock::now()) {}

void SimSamdProcTime::getTime_handler(FwIndexType portNum, Fw::Time& time) {
    (void)portNum;
    const Control& control = Control::get();
    // In the middle of a pass of the main loop: as far as the chip would be
    const I64 ahead = Processor::get().aheadNs() / 1000;
    const U64 clock = control.stepped()
                          ? control.uptimeNs() / 1000u
                          : static_cast<U64>(std::chrono::duration_cast<std::chrono::microseconds>(
                                                 std::chrono::steady_clock::now() - m_boot)
                                                 .count());
    const U64 us = (ahead < 0 && clock < static_cast<U64>(-ahead)) ? 0 : clock + static_cast<U64>(ahead);
    time = Fw::Time(TimeBase::TB_PROC_TIME, static_cast<U32>(us / 1000000u), static_cast<U32>(us % 1000000u));
}

}  // namespace Wsts
