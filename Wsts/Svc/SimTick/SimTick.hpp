// ======================================================================
// \title  SimTick.hpp
// \brief  Simulation tick source
// ======================================================================
#ifndef WSTS_SIM_TICK_HPP
#define WSTS_SIM_TICK_HPP

#include <atomic>
#include <chrono>
#include <thread>

#include <Fw/Time/TimeInterval.hpp>
#include <Wsts/Svc/SimTick/SimTickComponentAc.hpp>

namespace Wsts {

class SimTick final : public SimTickComponentBase {
  public:
    explicit SimTick(const char* compName);
    ~SimTick();

    //! Called from generated topology code. Options:
    //!   "mode=block"   startTimer() cycles on the calling thread until quit() (Svc.LinuxTimer)
    //!   "mode=thread"  startTimer() returns at once and cycles on its own thread, like a timer
    //!                  that fires from an interrupt (VxWorks watchdog timer)
    //!   "mode=interrupt"  startTimer() (or start()) returns at once, and the main loop of flight
    //!                  software takes a tick each time it sleeps (`wfi`, Wsts/Core/MainLoop.hpp): a
    //!                  timer of a microcontroller without an operating system
    //!   "tick_hz=<n>"  system clock rate assumed by startTimerTick()
    void wstsBind(const char* endpoint, const char* options = "");

    // Stand-ins for the timer APIs this surrogate replaces
    void startTimer(const Fw::TimeInterval& interval);
    void startTimer(FwSizeType microseconds);
    template <typename Ticks>
    void startTimerTick(Ticks ticks) {
        this->startTimer(static_cast<FwSizeType>(ticks) * 1000000u / m_tickHz);
    }
    void quit();

    // Those of a driver whose topology code cycles it in a loop of its own, as the drivers of
    // microcontroller platforms are (Zephyr.ZephyrRateDriver): configure(), start(), then
    // cycle() for ever. A cycle() waits for the next tick and takes it.
    void configure(U32 intervalMs) { m_intervalUs = static_cast<U64>(intervalMs) * 1000u; }
    void start();
    void cycle();
    void stop() { this->quit(); }

  private:
    void begin(U64 microseconds);
    void loop(U64 microseconds);
    //! Wait until the next tick is due, and take it. Returns with none taken while the simulation
    //! is paused
    void tick(U64 microseconds);

    void cycleOut();

    bool m_threaded;
    bool m_interrupt;
    FwSizeType m_tickHz;
    std::atomic<bool> m_quit;
    U64 m_intervalUs;                              //!< as configure() was told
    std::chrono::steady_clock::time_point m_next;  //!< when the next tick is due (the cycling thread's)
    std::thread m_thread;
};

}  // namespace Wsts

#endif
