// ======================================================================
// \title  SimSamdRtc.cpp
// \brief  Simulation surrogate for the real time clock of fprime-samd: the tick source
// ======================================================================
#include <Wsts/Samd21/SimSamdRtc/SimSamdRtc.hpp>

#include <Os/RawTime.hpp>
#include <Wsts/Core/Control.hpp>
#include <Wsts/Core/MainLoop.hpp>

namespace Wsts {

SimSamdRtc::SimSamdRtc(const char* compName)
    : SimSamdRtcComponentBase(compName), m_rateHz(0), m_pending(false), m_overruns(0) {
    // Registered at construction so the runtime knows not to start its fallback ticker
    Control::get().registerTickSource();
}

void SimSamdRtc::configure(ClockSource source, TickRate rate) {
    (void)source;
    m_rateHz = static_cast<U32>(rate);
}

void SimSamdRtc::enable() {
    FW_ASSERT(m_rateHz != 0);
    MainLoop::get().start(1000000000u / m_rateHz, [this]() {
        if (m_pending) {
            m_overruns++;  // the loop slept without calling activeIn
        }
        m_pending = true;
    });
}

bool SimSamdRtc::activeIn_handler(FwIndexType portNum, U32 context) {
    (void)portNum;
    (void)context;
    if (!m_pending) {
        MainLoop::get().polled();  // a loop that never sleeps would find nothing here for ever
        return false;
    }
    m_pending = false;
    MainLoop::get().worked();
    Os::RawTime cycleStart;
    (void)cycleStart.now();
    this->tlmWrite_CycleOverrun(m_overruns);
    if (this->isConnected_CycleOut_OutputPort(0)) {
        this->CycleOut_out(0, cycleStart);
    }
    return true;
}

}  // namespace Wsts
