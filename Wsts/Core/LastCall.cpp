// ======================================================================
// \title  LastCall.cpp
// \brief  Work that still has to be done when the process ends by itself
// ======================================================================
#include <Wsts/Core/LastCall.hpp>

#include <cerrno>
#include <csignal>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <ctime>
#include <thread>

#include <sched.h>
#include <semaphore.h>
#include <sys/syscall.h>
#include <unistd.h>

namespace Wsts {

namespace {

const int SIGNALS[] = {SIGABRT, SIGSEGV, SIGBUS, SIGFPE, SIGILL};
const std::size_t SIGNAL_COUNT = sizeof(SIGNALS) / sizeof(SIGNALS[0]);

// Plain globals that nothing destroys: used while the process ends
struct sigaction s_before[SIGNAL_COUNT];
sem_t s_wanted;
std::atomic<bool> s_installed{false};
std::atomic<bool> s_asked{false};
std::atomic<bool> s_done{false};
std::atomic<long> s_worker{0};
void (*s_work)() = nullptr;

//! The host's monotonic clock itself: the C library's call may be flight software's (Wsts/Os/HostClock.cpp)
std::int64_t hostMs() {
    struct timespec now = {0, 0};
    (void)::syscall(SYS_clock_gettime, CLOCK_MONOTONIC, &now);
    return static_cast<std::int64_t>(now.tv_sec) * 1000 + now.tv_nsec / 1000000;
}

void onSignal(int number) {
    const int error = errno;
    (void)LastCall::run();
    for (std::size_t i = 0; i < SIGNAL_COUNT; i++) {
        if (SIGNALS[i] == number) {
            (void)::sigaction(number, &s_before[i], nullptr);
        }
    }
    errno = error;
    (void)::raise(number);  // taken when this handler returns, as if it had never been here
}

void onExit() {
    (void)LastCall::run();
}

void worker() {
    s_worker.store(::syscall(SYS_gettid));
    while (::sem_wait(&s_wanted) != 0) {
    }
    s_work();
    s_done.store(true);
}

}  // namespace

constexpr unsigned LastCall::LIMIT_MS;

void LastCall::install(void (*work)()) {
    if (s_installed.exchange(true) || ::sem_init(&s_wanted, 0, 0) != 0) {
        return;
    }
    s_work = work;
    // Signals sent to the process go to flight software's threads, as without this one
    sigset_t all;
    sigset_t before;
    (void)::sigfillset(&all);
    (void)::pthread_sigmask(SIG_SETMASK, &all, &before);
    std::thread(worker).detach();
    (void)::pthread_sigmask(SIG_SETMASK, &before, nullptr);
    struct sigaction action = {};
    action.sa_handler = onSignal;
    (void)::sigemptyset(&action.sa_mask);
    for (std::size_t i = 0; i < SIGNAL_COUNT; i++) {
        (void)::sigaction(SIGNALS[i], &action, &s_before[i]);
    }
    (void)std::atexit(onExit);
}

bool LastCall::run() {
    if (!s_installed.load()) {
        return true;
    }
    if (::syscall(SYS_gettid) == s_worker.load()) {
        return false;  // it is the work that crashed
    }
    if (!s_asked.exchange(true)) {
        (void)::sem_post(&s_wanted);
    }
    return wait(s_done, LIMIT_MS);
}

bool LastCall::wait(const std::atomic<bool>& done, unsigned ms) {
    const std::int64_t limit = hostMs() + ms;
    while (!done.load()) {
        if (hostMs() >= limit) {
            return false;
        }
        (void)::sched_yield();
    }
    return true;
}

}  // namespace Wsts
