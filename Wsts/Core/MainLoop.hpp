// ======================================================================
// \title  MainLoop.hpp
// \brief  The main loop of flight software that runs without an operating system
//
// A microcontroller's program is one loop: it does the work there is, then sleeps until the next
// interrupt (`wfi`). Interrupt handlers note what has happened, and the loop acts on it. Here the
// interrupt that wakes it is the tick: wait() is the `wfi` (Wsts/CortexM puts it there), and the work
// of a tick is what flight software does from one wait() to the next, all on the thread of the loop.
//
// What arrives from outside (bytes, edges of a pin) must not run flight code on a thread of the
// simulation beside that loop: a surrogate hands it over with post(), and the loop's thread takes it at
// the next tick, as an interrupt handler would. A component of the simulation with a thread of its own
// (Wsts.SimControl) calls flight code only within an Aside.
//
// A pass may take time (Processor.hpp, or a fault that slows the loop). A tick that comes before it ends is taken
// all the same: its interrupt is seen by the timer's handler, and the loop goes on at once when it would have
// slept. Of several such ticks, all but the last are lost to the loop.
// ======================================================================
#ifndef WSTS_CORE_MAIN_LOOP_HPP
#define WSTS_CORE_MAIN_LOOP_HPP

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>
#include <vector>

#include <Wsts/Core/Activity.hpp>

namespace Wsts {

class MainLoop {
  public:
    using Work = std::function<void()>;

    static MainLoop& get();

    //! What the fault `slow` knows the loop by: "task:main_loop"
    static constexpr const char* TASK = "main_loop";

    //! The timer runs: from now on wait() takes a tick each time, `periodNs` apart, and calls
    //! `interrupt` in it. What starts a timer has called Control::registerTickSource() before
    void start(std::uint64_t periodNs, Work interrupt);
    //! A timer has been started: flight software runs on the thread of its main loop alone
    bool active() const { return m_active.load(); }
    //! Do this on the thread of the main loop, at the next tick. False, with nothing done, where
    //! there is no main loop to do it
    bool post(Work work);

    //! `wfi`: the work of the last tick is done. Returns in the next one
    void wait();
    //! For a loop that polls and never sleeps: called when a pass has found nothing to do, it waits
    //! after `limit` of them in a row. Does nothing once wait() has been called from outside
    void polled(unsigned limit = 100);
    //! A pass has found something to do
    void worked() { m_idle = 0; }

    //! For a thread of the simulation that calls flight code itself (events, telemetry, a command's
    //! response): the constructor waits until the loop sleeps, and the loop does not take its next tick
    //! before the destructor. Such flight software has nothing that keeps two threads apart: on the target
    //! it masks interrupts. Does nothing where no main loop runs, and in stepped time, where threads
    //! take turns
    class Aside {
      public:
        Aside();
        ~Aside();
        Aside(const Aside&) = delete;
        Aside& operator=(const Aside&) = delete;

      private:
        bool m_held = false;
    };

    //! For the signals that end a run (SIGINT, SIGTERM), where flight software handles none itself: a
    //! microcontroller's program ends when the power does
    static void endOnSignals();
    //! One has arrived: end the process between two ticks (Control::endProcess)
    static bool ended();

  private:
    MainLoop() = default;
    void take(bool polled);
    void sleep(std::vector<Work>& posted);

    std::atomic<bool> m_active{false};
    std::uint64_t m_periodNs = 0;
    Work m_interrupt;
    std::chrono::steady_clock::time_point m_next;
    std::unique_ptr<Activity::Scope> m_tick;  //!< the tick being worked on (the loop's thread only)
    bool m_slept = false;                     //!< the loop waits by itself
    unsigned m_idle = 0;
    std::mutex m_mutex;
    std::vector<Work> m_posted;
    std::mutex m_flightMutex;
    std::condition_variable m_flightFree;
    bool m_inFlight = false;  //!< flight software's code is being run, by the loop or by an Aside
};

}  // namespace Wsts

#endif
