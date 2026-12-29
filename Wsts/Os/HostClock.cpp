// ======================================================================
// \title  HostClock.cpp
// \brief  Flight software's wall clock, never the host's: the C library's clocks, wrapped
//
// Flight software may set its wall clock: a time manager that takes the time from the ground
// or a GPS receiver calls clock_settime() or settimeofday(). On the target that is its own
// clock. In a simulated deployment it would be the workstation's, and with the privilege to
// do it (run as root, a privileged container) the host's clock would jump.
//
// A simulated deployment is linked with `--wrap` for each call below (the link options of
// this module, which the overlay links whole). What flight software sets moves an offset in
// Wsts::Control instead (Control::setFlightTimeNs), and every read of the wall clock gives
// Control::flightTimeNs(): the host's clock, or simulated time in stepped time, moved by
// that offset. A time-out that flight software computed from its clock as an absolute time
// is waited for until the host's matching time (Control::hostDeadlineNs), so it lasts as
// long as it would have. Monotonic clocks are not moved by it, as on the target.
//
// In stepped time a sleep of one of flight software's tasks (sleep, usleep, nanosleep,
// clock_nanosleep, std::this_thread::sleep_for) is simulated time (Control::delay): the tick
// it ends in wakes the task. The monotonic clocks those tasks read run ahead of the host's by
// the simulated time stepped (Control::monotonicAheadNs), so that a loop that sleeps until a
// time-out has passed ends when it has, in simulated time.
//
// Wrapping reaches what is linked into the executable: flight modules, framework modules and
// static libraries. Code in a shared library is not wrapped; for that the process gives up
// the privilege to set the host's clock (CAP_SYS_TIME) before anything runs, so a call that
// is not caught fails (EPERM) instead of moving the host's clock.
// ======================================================================
#include <Wsts/Core/Activity.hpp>
#include <Wsts/Core/Control.hpp>

#include <cerrno>
#include <chrono>
#include <cstdint>
#include <ctime>

#include <linux/capability.h>
#include <pthread.h>
#include <semaphore.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <sys/time.h>
#include <sys/timex.h>
#include <unistd.h>

namespace {

constexpr std::uint64_t NS = 1000000000ull;

//! Set while a wrapper asks the simulation: a call of the C library it causes (the first
//! use of Control, say) is answered by the host, not by the simulation again
thread_local bool t_inside = false;

class Inside {
  public:
    Inside() : m_was(t_inside) { t_inside = true; }
    ~Inside() { t_inside = m_was; }
    bool nested() const { return m_was; }

  private:
    bool m_was;
};

std::uint64_t toNs(const struct timespec& time) {
    return time.tv_sec < 0 ? 0 : static_cast<std::uint64_t>(time.tv_sec) * NS + static_cast<std::uint64_t>(time.tv_nsec);
}

struct timespec toTimespec(std::uint64_t nanoseconds) {
    struct timespec time;
    time.tv_sec = static_cast<time_t>(nanoseconds / NS);
    time.tv_nsec = static_cast<long>(nanoseconds % NS);
    return time;
}

bool validTimespec(const struct timespec* time) {
    return time != nullptr && time->tv_nsec >= 0 && time->tv_nsec < static_cast<long>(NS) && time->tv_sec >= 0;
}

bool isWallClock(clockid_t clock) {
    return clock == CLOCK_REALTIME || clock == CLOCK_REALTIME_COARSE
#ifdef CLOCK_REALTIME_ALARM
           || clock == CLOCK_REALTIME_ALARM
#endif
        ;
}

bool isMonotonicClock(clockid_t clock) {
    return clock == CLOCK_MONOTONIC || clock == CLOCK_MONOTONIC_RAW || clock == CLOCK_MONOTONIC_COARSE ||
           clock == CLOCK_BOOTTIME;
}

//! How far the calling thread's monotonic clock is ahead of the host's: the simulated time
//! stepped so far, for a task of flight software; nothing for any other thread
std::uint64_t aheadOfHost() {
    Inside inside;
    if (inside.nested() || !Wsts::Activity::get().taskThread()) {
        return 0;
    }
    return Wsts::Control::get().monotonicAheadNs();
}

//! A deadline of the calling thread's monotonic clock, as the host's
struct timespec hostMonotonic(const struct timespec* flight) {
    if (flight->tv_nsec < 0 || flight->tv_nsec >= static_cast<long>(NS)) {
        return *flight;  // the C library reports EINVAL
    }
    const std::uint64_t ahead = aheadOfHost();
    const std::uint64_t deadline = toNs(*flight);
    return ahead == 0 ? *flight : toTimespec(deadline > ahead ? deadline - ahead : 0);
}

//! A sleep of a task of flight software in stepped time is simulated time. False: the host's
bool sleepSimulated(std::uint64_t nanoseconds) {
    Inside inside;
    return !inside.nested() && Wsts::Control::get().delay(nanoseconds);
}

//! An absolute time of flight software's wall clock, as the host's CLOCK_REALTIME
struct timespec hostDeadline(const struct timespec* flight) {
    if (flight == nullptr || flight->tv_nsec < 0 || flight->tv_nsec >= static_cast<long>(NS)) {
        return flight != nullptr ? *flight : toTimespec(0);  // the C library reports EINVAL
    }
    Inside inside;
    if (inside.nested()) {
        return *flight;  // a wait inside the simulation's own answer: the host's time, as it reads
    }
    return toTimespec(Wsts::Control::get().hostDeadlineNs(toNs(*flight)));
}

//! Whether a condition variable times its waits by CLOCK_REALTIME (pthread_condattr_setclock)
bool condUsesWallClock(const pthread_cond_t* cond) {
#if defined(__GLIBC__)
    // glibc keeps the clock in bit 1 of __wrefs (0: CLOCK_REALTIME, 1: CLOCK_MONOTONIC)
    return (cond->__data.__wrefs & 2u) == 0;
#else
    (void)cond;
    return true;
#endif
}

}  // namespace

extern "C" {

// ---- The C library's own calls (--wrap renames references to them to __real_*) ----

int __real_clock_gettime(clockid_t clock, struct timespec* time);
int __real_clock_settime(clockid_t clock, const struct timespec* time);
int __real_gettimeofday(struct timeval* time, void* zone);
time_t __real_time(time_t* time);
int __real_timespec_get(struct timespec* time, int base);
int __real_adjtimex(struct timex* buffer);
int __real_sem_timedwait(sem_t* sem, const struct timespec* deadline);
int __real_sem_clockwait(sem_t* sem, clockid_t clock, const struct timespec* deadline);
int __real_pthread_cond_timedwait(pthread_cond_t* cond, pthread_mutex_t* mutex, const struct timespec* deadline);
int __real_pthread_cond_clockwait(pthread_cond_t* cond, pthread_mutex_t* mutex, clockid_t clock,
                                  const struct timespec* deadline);
int __real_pthread_mutex_timedlock(pthread_mutex_t* mutex, const struct timespec* deadline);
int __real_pthread_mutex_clocklock(pthread_mutex_t* mutex, clockid_t clock, const struct timespec* deadline);
int __real_pthread_rwlock_timedrdlock(pthread_rwlock_t* lock, const struct timespec* deadline);
int __real_pthread_rwlock_timedwrlock(pthread_rwlock_t* lock, const struct timespec* deadline);
int __real_clock_nanosleep(clockid_t clock, int flags, const struct timespec* request, struct timespec* remain);
std::chrono::system_clock::time_point __real__ZNSt6chrono3_V212system_clock3nowEv() noexcept;
std::chrono::steady_clock::time_point __real__ZNSt6chrono3_V212steady_clock3nowEv() noexcept;
int __real_nanosleep(const struct timespec* request, struct timespec* remain);
int __real_usleep(useconds_t microseconds);
unsigned int __real_sleep(unsigned int seconds);

// ---- Reading the wall clock ----

int __wrap_clock_gettime(clockid_t clock, struct timespec* time) {
    if (time != nullptr && isMonotonicClock(clock)) {
        const int status = __real_clock_gettime(clock, time);
        const std::uint64_t ahead = status == 0 ? aheadOfHost() : 0;
        if (ahead != 0) {
            *time = toTimespec(toNs(*time) + ahead);
        }
        return status;
    }
    if (time == nullptr || !(isWallClock(clock) || clock == CLOCK_TAI)) {
        return __real_clock_gettime(clock, time);
    }
    Inside inside;
    if (inside.nested()) {
        return __real_clock_gettime(clock, time);
    }
    Wsts::Control& control = Wsts::Control::get();
    if (clock == CLOCK_TAI) {
        // TAI keeps its distance from UTC: moved as the wall clock is
        const int status = __real_clock_gettime(clock, time);
        if (status == 0) {
            const std::uint64_t host = Wsts::Control::hostRealtimeNs();
            const std::uint64_t flight = control.flightTimeNs();
            const std::uint64_t tai = toNs(*time);
            *time = toTimespec(flight >= host ? tai + (flight - host) : (tai > host - flight ? tai - (host - flight) : 0));
        }
        return status;
    }
    *time = toTimespec(control.flightTimeNs());
    return 0;
}

int __wrap_gettimeofday(struct timeval* time, void* zone) {
    if (zone != nullptr) {
        (void)__real_gettimeofday(nullptr, zone);
    }
    if (time != nullptr) {
        struct timespec now;
        (void)__wrap_clock_gettime(CLOCK_REALTIME, &now);
        time->tv_sec = now.tv_sec;
        time->tv_usec = static_cast<suseconds_t>(now.tv_nsec / 1000);
    }
    return 0;
}

time_t __wrap_time(time_t* time) {
    struct timespec now;
    (void)__wrap_clock_gettime(CLOCK_REALTIME, &now);
    if (time != nullptr) {
        *time = now.tv_sec;
    }
    return now.tv_sec;
}

int __wrap_timespec_get(struct timespec* time, int base) {
    if (base != TIME_UTC || time == nullptr) {
        return __real_timespec_get(time, base);
    }
    (void)__wrap_clock_gettime(CLOCK_REALTIME, time);
    return base;
}

//! std::chrono::system_clock::now() of libstdc++, which reads the clock inside the shared library
std::chrono::system_clock::time_point __wrap__ZNSt6chrono3_V212system_clock3nowEv() noexcept {
    struct timespec now;
    (void)__wrap_clock_gettime(CLOCK_REALTIME, &now);
    return std::chrono::system_clock::time_point(std::chrono::duration_cast<std::chrono::system_clock::duration>(
        std::chrono::seconds(now.tv_sec) + std::chrono::nanoseconds(now.tv_nsec)));
}

//! std::chrono::steady_clock::now(), which times the time-outs of C++ code
std::chrono::steady_clock::time_point __wrap__ZNSt6chrono3_V212steady_clock3nowEv() noexcept {
    return __real__ZNSt6chrono3_V212steady_clock3nowEv() +
           std::chrono::duration_cast<std::chrono::steady_clock::duration>(std::chrono::nanoseconds(aheadOfHost()));
}

// ---- Sleeping: simulated time for a task of flight software in stepped time ----

int __wrap_nanosleep(const struct timespec* request, struct timespec* remain) {
    if (validTimespec(request) && toNs(*request) > 0 && sleepSimulated(toNs(*request))) {
        if (remain != nullptr) {
            *remain = toTimespec(0);
        }
        return 0;
    }
    return __real_nanosleep(request, remain);
}

int __wrap_usleep(useconds_t microseconds) {
    if (microseconds > 0 && sleepSimulated(static_cast<std::uint64_t>(microseconds) * 1000ull)) {
        return 0;
    }
    return __real_usleep(microseconds);
}

unsigned int __wrap_sleep(unsigned int seconds) {
    if (seconds > 0 && sleepSimulated(static_cast<std::uint64_t>(seconds) * NS)) {
        return 0;
    }
    return __real_sleep(seconds);
}

// ---- Setting it: the offset in Control, never the host's clock ----

int __wrap_clock_settime(clockid_t clock, const struct timespec* time) {
    if (clock != CLOCK_REALTIME || !validTimespec(time)) {
        errno = EINVAL;  // as Linux answers for a clock that cannot be set, or a time that is not one
        return -1;
    }
    Inside inside;
    Wsts::Control::get().setFlightTimeNs(toNs(*time));
    return 0;
}

int __wrap_settimeofday(const struct timeval* time, const void* zone) {
    (void)zone;  // the kernel's time zone: nothing the simulation keeps
    if (time == nullptr) {
        return 0;
    }
    if (time->tv_usec < 0 || time->tv_usec >= 1000000 || time->tv_sec < 0) {
        errno = EINVAL;
        return -1;
    }
    const struct timespec as{time->tv_sec, static_cast<long>(time->tv_usec) * 1000L};
    return __wrap_clock_settime(CLOCK_REALTIME, &as);
}

//! adjtime() slews the clock by `delta` over time; the simulation moves it at once
int __wrap_adjtime(const struct timeval* delta, struct timeval* olddelta) {
    if (olddelta != nullptr) {
        olddelta->tv_sec = 0;
        olddelta->tv_usec = 0;
    }
    if (delta != nullptr) {
        Inside inside;
        Wsts::Control::get().shiftFlightTime(static_cast<std::int64_t>(delta->tv_sec) * 1000000000ll +
                                             static_cast<std::int64_t>(delta->tv_usec) * 1000ll);
    }
    return 0;
}

//! adjtimex() and its kin: a step (ADJ_SETOFFSET) or a single-shot offset moves flight software's
//! clock; the rest of the kernel's discipline is accepted and not kept. What is read back is the
//! host's state, with flight software's time
int __wrap_adjtimex(struct timex* buffer) {
    if (buffer == nullptr) {
        return __real_adjtimex(buffer);
    }
    Inside inside;
    Wsts::Control& control = Wsts::Control::get();
    const unsigned int modes = buffer->modes;
    if ((modes & ADJ_OFFSET_SINGLESHOT) == ADJ_OFFSET_SINGLESHOT) {
        control.shiftFlightTime(static_cast<std::int64_t>(buffer->offset) * 1000ll);
    } else if (modes & ADJ_SETOFFSET) {
        const std::int64_t fraction = (modes & ADJ_NANO) ? static_cast<std::int64_t>(buffer->time.tv_usec)
                                                         : static_cast<std::int64_t>(buffer->time.tv_usec) * 1000ll;
        control.shiftFlightTime(static_cast<std::int64_t>(buffer->time.tv_sec) * 1000000000ll + fraction);
    }
    struct timex read = {};
    const int state = __real_adjtimex(&read);  // modes 0: reading needs no privilege
    if (state < 0) {
        return state;
    }
    const struct timex asked = *buffer;
    *buffer = read;
    buffer->modes = asked.modes;
    const std::uint64_t now = control.flightTimeNs();
    buffer->time.tv_sec = static_cast<time_t>(now / NS);
    buffer->time.tv_usec = static_cast<suseconds_t>((read.status & STA_NANO) ? now % NS : (now % NS) / 1000);
    return state;
}

int __wrap_ntp_adjtime(struct timex* buffer) {
    return __wrap_adjtimex(buffer);
}

int __wrap_clock_adjtime(clockid_t clock, struct timex* buffer) {
    if (clock != CLOCK_REALTIME) {
        if (buffer != nullptr && buffer->modes == 0) {
            return static_cast<int>(::syscall(SYS_clock_adjtime, clock, buffer));
        }
        errno = EINVAL;
        return -1;
    }
    return __wrap_adjtimex(buffer);
}

// ---- Waiting until a time of the wall clock ----

int __wrap_sem_timedwait(sem_t* sem, const struct timespec* deadline) {
    if (deadline == nullptr) {
        return __real_sem_timedwait(sem, deadline);
    }
    const struct timespec host = hostDeadline(deadline);
    return __real_sem_timedwait(sem, &host);
}

int __wrap_sem_clockwait(sem_t* sem, clockid_t clock, const struct timespec* deadline) {
    if (clock == CLOCK_MONOTONIC && deadline != nullptr) {
        const struct timespec host = hostMonotonic(deadline);
        return __real_sem_clockwait(sem, clock, &host);
    }
    if (clock != CLOCK_REALTIME || deadline == nullptr) {
        return __real_sem_clockwait(sem, clock, deadline);
    }
    const struct timespec host = hostDeadline(deadline);
    return __real_sem_clockwait(sem, clock, &host);
}

int __wrap_pthread_cond_timedwait(pthread_cond_t* cond, pthread_mutex_t* mutex, const struct timespec* deadline) {
    if (deadline != nullptr && cond != nullptr && !condUsesWallClock(cond)) {
        const struct timespec host = hostMonotonic(deadline);
        return __real_pthread_cond_timedwait(cond, mutex, &host);
    }
    if (deadline == nullptr || cond == nullptr) {
        return __real_pthread_cond_timedwait(cond, mutex, deadline);
    }
    const struct timespec host = hostDeadline(deadline);
    return __real_pthread_cond_timedwait(cond, mutex, &host);
}

int __wrap_pthread_cond_clockwait(pthread_cond_t* cond, pthread_mutex_t* mutex, clockid_t clock,
                                  const struct timespec* deadline) {
    if (clock == CLOCK_MONOTONIC && deadline != nullptr) {
        const struct timespec host = hostMonotonic(deadline);
        return __real_pthread_cond_clockwait(cond, mutex, clock, &host);
    }
    if (clock != CLOCK_REALTIME || deadline == nullptr) {
        return __real_pthread_cond_clockwait(cond, mutex, clock, deadline);
    }
    const struct timespec host = hostDeadline(deadline);
    return __real_pthread_cond_clockwait(cond, mutex, clock, &host);
}

int __wrap_pthread_mutex_timedlock(pthread_mutex_t* mutex, const struct timespec* deadline) {
    if (deadline == nullptr) {
        return __real_pthread_mutex_timedlock(mutex, deadline);
    }
    const struct timespec host = hostDeadline(deadline);
    return __real_pthread_mutex_timedlock(mutex, &host);
}

int __wrap_pthread_mutex_clocklock(pthread_mutex_t* mutex, clockid_t clock, const struct timespec* deadline) {
    if (clock == CLOCK_MONOTONIC && deadline != nullptr) {
        const struct timespec host = hostMonotonic(deadline);
        return __real_pthread_mutex_clocklock(mutex, clock, &host);
    }
    if (clock != CLOCK_REALTIME || deadline == nullptr) {
        return __real_pthread_mutex_clocklock(mutex, clock, deadline);
    }
    const struct timespec host = hostDeadline(deadline);
    return __real_pthread_mutex_clocklock(mutex, clock, &host);
}

int __wrap_pthread_rwlock_timedrdlock(pthread_rwlock_t* lock, const struct timespec* deadline) {
    if (deadline == nullptr) {
        return __real_pthread_rwlock_timedrdlock(lock, deadline);
    }
    const struct timespec host = hostDeadline(deadline);
    return __real_pthread_rwlock_timedrdlock(lock, &host);
}

int __wrap_pthread_rwlock_timedwrlock(pthread_rwlock_t* lock, const struct timespec* deadline) {
    if (deadline == nullptr) {
        return __real_pthread_rwlock_timedwrlock(lock, deadline);
    }
    const struct timespec host = hostDeadline(deadline);
    return __real_pthread_rwlock_timedwrlock(lock, &host);
}

int __wrap_clock_nanosleep(clockid_t clock, int flags, const struct timespec* request, struct timespec* remain) {
    if (validTimespec(request) && (isWallClock(clock) || isMonotonicClock(clock))) {
        std::uint64_t length = toNs(*request);
        if (flags & TIMER_ABSTIME) {
            struct timespec now;
            (void)__wrap_clock_gettime(clock, &now);
            length = length > toNs(now) ? length - toNs(now) : 0;
        }
        if (length > 0 && sleepSimulated(length)) {
            if (!(flags & TIMER_ABSTIME) && remain != nullptr) {
                *remain = toTimespec(0);
            }
            return 0;
        }
    }
    if (request != nullptr && (flags & TIMER_ABSTIME) && isMonotonicClock(clock)) {
        const struct timespec monotonic = hostMonotonic(request);
        return __real_clock_nanosleep(clock, flags, &monotonic, remain);
    }
    if (!isWallClock(clock) || !(flags & TIMER_ABSTIME) || request == nullptr) {
        return __real_clock_nanosleep(clock, flags, request, remain);
    }
    const struct timespec host = hostDeadline(request);
    return __real_clock_nanosleep(CLOCK_REALTIME, flags, &host, remain);
}

}  // extern "C"

namespace {

void dropCapability(int capability) {
    (void)::prctl(PR_CAP_AMBIENT, PR_CAP_AMBIENT_LOWER, capability, 0, 0);
    (void)::prctl(PR_CAPBSET_DROP, capability, 0, 0, 0);  // needs CAP_SETPCAP; else nothing
    struct __user_cap_header_struct header = {_LINUX_CAPABILITY_VERSION_3, 0};
    struct __user_cap_data_struct data[_LINUX_CAPABILITY_U32S_3] = {};
    if (::syscall(SYS_capget, &header, data) == 0) {
        const std::uint32_t bit = 1u << (capability % 32);
        const int word = capability / 32;
        if ((data[word].effective | data[word].permitted | data[word].inheritable) & bit) {
            data[word].effective &= ~bit;
            data[word].permitted &= ~bit;
            data[word].inheritable &= ~bit;
            (void)::syscall(SYS_capset, &header, data);
        }
    }
}

//! Before anything else runs, on the main thread (capabilities are per thread, and threads
//! started later inherit them): the host's clock is read as it is, and can no longer be set,
//! nor the host restarted
__attribute__((constructor(101))) void takeOverTheWallClock() {
    Wsts::Control::setHostClockReader(&__real_clock_gettime);
    // Whatever escapes the wrappers (a shared library, a system call of its own) fails with
    // EPERM. Without the capability (any user but root, most containers) this changes nothing
    dropCapability(CAP_SYS_TIME);
    dropCapability(CAP_SYS_BOOT);  // HostReboot.cpp
}

}  // namespace
