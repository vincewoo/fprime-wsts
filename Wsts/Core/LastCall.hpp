// ======================================================================
// \title  LastCall.hpp
// \brief  Work that still has to be done when the process ends by itself
//
// A crash of flight software ends the process in the middle of anything. What the devices around
// the computer hold is in this process too (Model::save), and has to outlast it. The thread that
// crashed cannot write it out: a signal handler may not take a lock or allocate memory. So a
// thread that was started beforehand does, and the handler waits for it, for a limited time: the
// crash may have happened with a lock held that the work needs.
// ======================================================================
#ifndef WSTS_CORE_LAST_CALL_HPP
#define WSTS_CORE_LAST_CALL_HPP

#include <atomic>

namespace Wsts {

class LastCall {
  public:
    static constexpr unsigned LIMIT_MS = 2000;

    //! From here on `work` runs before the process ends by a signal that flight software raises
    //! or causes (SIGABRT, SIGSEGV, SIGBUS, SIGFPE, SIGILL) or by exit(). Not when it is killed
    //! from outside, nor by _exit(). The signal's own handler, or its default action, comes after
    static void install(void (*work)());

    //! Have the work done now and wait for it, LIMIT_MS at most. Does nothing the second time.
    //! Safe in a signal handler. False: it did not finish
    static bool run();

    //! Wait for `done` in the host's time, `ms` at most, without blocking in the kernel: a
    //! thread of flight software that blocks gives its turn up in stepped time, and its sleeps
    //! and clocks are simulated. Safe in a signal handler
    static bool wait(const std::atomic<bool>& done, unsigned ms);
};

}  // namespace Wsts

#endif
