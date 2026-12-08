// ======================================================================
// \title  HostClockTests.cpp
// \brief  Wsts/Os/HostClock.cpp: linked with its wrappers, as a simulated deployment is. Flight
//         software sets its own wall clock, never the host's, and its time-outs last as long
// ======================================================================
#include <gtest/gtest.h>

#include <cerrno>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <ctime>
#include <mutex>

#include <pthread.h>
#include <semaphore.h>
#include <sys/syscall.h>
#include <sys/time.h>
#include <sys/timex.h>
#include <unistd.h>

#include "Wsts/Core/Control.hpp"

using Wsts::Control;

namespace {

constexpr std::int64_t SECOND = 1000000000ll;
constexpr std::int64_t DAY = 86400ll * SECOND;

std::int64_t ns(const struct timespec& time) {
    return static_cast<std::int64_t>(time.tv_sec) * SECOND + time.tv_nsec;
}

//! The host's clock, by the system call: nothing in the process can move what it reads
std::int64_t hostNs() {
    struct timespec now = {0, 0};
    (void)::syscall(SYS_clock_gettime, CLOCK_REALTIME, &now);
    return ns(now);
}

std::int64_t wallNs() {
    struct timespec now = {0, 0};
    EXPECT_EQ(clock_gettime(CLOCK_REALTIME, &now), 0);
    return ns(now);
}

std::int64_t monotonicNs() {
    struct timespec now = {0, 0};
    EXPECT_EQ(clock_gettime(CLOCK_MONOTONIC, &now), 0);
    return ns(now);
}

//! Host time a call takes, in milliseconds
template <typename F>
double millisecondsOf(F call) {
    const auto start = std::chrono::steady_clock::now();
    call();
    return std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - start).count();
}

class HostClock : public ::testing::Test {
  protected:
    void SetUp() override { Control::get().reset(); }
    void TearDown() override { Control::get().reset(); }
};

}  // namespace

TEST_F(HostClock, SettingTheClockMovesFlightSoftwaresClockAndNotTheHosts) {
    const std::int64_t host = hostNs();
    const std::int64_t monotonic = monotonicNs();
    struct timespec ahead = {0, 0};
    ahead.tv_sec = static_cast<time_t>((host + DAY) / SECOND);
    ASSERT_EQ(clock_settime(CLOCK_REALTIME, &ahead), 0) << "succeeds, as on the target";
    EXPECT_LT(std::llabs(hostNs() - host), 2 * SECOND) << "the host's clock did not jump";
    EXPECT_NEAR(static_cast<double>(wallNs() - hostNs()), static_cast<double>(DAY), 2e9);
    EXPECT_NEAR(static_cast<double>(Control::get().clockOffsetNs()), static_cast<double>(DAY), 2e9);
    EXPECT_LT(monotonicNs() - monotonic, 2 * SECOND) << "CLOCK_MONOTONIC is not set, on the target either";

    // Every view of the wall clock agrees
    const std::int64_t wall = wallNs();
    struct timeval tv = {0, 0};
    ASSERT_EQ(gettimeofday(&tv, nullptr), 0);
    EXPECT_NEAR(static_cast<double>(tv.tv_sec), static_cast<double>(wall / SECOND), 2.0);
    EXPECT_NEAR(static_cast<double>(time(nullptr)), static_cast<double>(wall / SECOND), 2.0);
    struct timespec utc = {0, 0};
    ASSERT_EQ(timespec_get(&utc, TIME_UTC), TIME_UTC);
    EXPECT_NEAR(static_cast<double>(utc.tv_sec), static_cast<double>(wall / SECOND), 2.0);
    const auto chrono = std::chrono::system_clock::now().time_since_epoch();
    EXPECT_NEAR(static_cast<double>(std::chrono::duration_cast<std::chrono::seconds>(chrono).count()),
                static_cast<double>(wall / SECOND), 2.0);
    struct timespec tai = {0, 0};
    ASSERT_EQ(clock_gettime(CLOCK_TAI, &tai), 0);
    EXPECT_NEAR(static_cast<double>(ns(tai) - wall), 37e9, 40e9) << "TAI keeps its distance from the wall clock";
    std::uint32_t seconds = 0;
    std::uint32_t microseconds = 0;
    Control::get().flightTime(seconds, microseconds);
    EXPECT_NEAR(static_cast<double>(seconds), static_cast<double>(wall / SECOND), 2.0) << "time stamps too";

    // And back: settimeofday to an hour before the host
    struct timeval back = {static_cast<time_t>((host - 3600 * SECOND) / SECOND), 0};
    ASSERT_EQ(settimeofday(&back, nullptr), 0);
    EXPECT_NEAR(static_cast<double>(wallNs() - hostNs()), -3600e9, 2e9);
    EXPECT_LT(std::llabs(hostNs() - host), 2 * SECOND);
}

TEST_F(HostClock, OnlyTheWallClockCanBeSet) {
    struct timespec now = {0, 0};
    ASSERT_EQ(clock_gettime(CLOCK_MONOTONIC, &now), 0);
    errno = 0;
    EXPECT_EQ(clock_settime(CLOCK_MONOTONIC, &now), -1);
    EXPECT_EQ(errno, EINVAL);
    struct timespec wrong = {1, 1000000000};
    errno = 0;
    EXPECT_EQ(clock_settime(CLOCK_REALTIME, &wrong), -1);
    EXPECT_EQ(errno, EINVAL);
    EXPECT_EQ(Control::get().clockOffsetNs(), 0);
}

TEST_F(HostClock, AdjtimeAndAdjtimexStepTheClock) {
    struct timeval delta = {5, 250000};
    ASSERT_EQ(adjtime(&delta, nullptr), 0);
    EXPECT_EQ(Control::get().clockOffsetNs(), 5 * SECOND + 250000000);
    struct timex step = {};
    step.modes = ADJ_SETOFFSET | ADJ_NANO;
    step.time.tv_sec = -10;
    step.time.tv_usec = 500000000;  // nanoseconds with ADJ_NANO: -9.5 s
    ASSERT_GE(adjtimex(&step), 0);
    EXPECT_EQ(Control::get().clockOffsetNs(), 5 * SECOND + 250000000 - 9 * SECOND - 500000000);
    EXPECT_NEAR(static_cast<double>(step.time.tv_sec), static_cast<double>(wallNs() / SECOND), 2.0)
        << "what is read back is flight software's time";
    struct timex read = {};
    ASSERT_GE(adjtimex(&read), 0);
    EXPECT_EQ(Control::get().clockOffsetNs(), -4 * SECOND - 250000000) << "reading changes nothing";
}

TEST_F(HostClock, ATimeOutOfTheWallClockLastsAsLongAfterAJump) {
    for (const std::int64_t jump : {DAY, -DAY}) {
        Control::get().reset();
        Control::get().shiftFlightTime(jump);
        // F Prime's Os::Posix counting semaphore: a deadline of clock_gettime(CLOCK_REALTIME) + 100 ms
        sem_t sem;
        ASSERT_EQ(sem_init(&sem, 0, 0), 0);
        struct timespec deadline = {0, 0};
        ASSERT_EQ(clock_gettime(CLOCK_REALTIME, &deadline), 0);
        deadline.tv_nsec += 100000000;
        if (deadline.tv_nsec >= SECOND) {
            deadline.tv_sec += 1;
            deadline.tv_nsec -= SECOND;
        }
        int status = 0;
        const double took = millisecondsOf([&]() { status = sem_timedwait(&sem, &deadline); });
        EXPECT_EQ(status, -1);
        EXPECT_EQ(errno, ETIMEDOUT);
        EXPECT_GT(took, 80.0) << "not at once, after a jump forward";
        EXPECT_LT(took, 2000.0) << "not a day, after a jump back";
        (void)sem_destroy(&sem);

        // std::condition_variable, until a time of std::chrono::system_clock
        std::mutex mutex;
        std::condition_variable changed;
        std::unique_lock<std::mutex> lock(mutex);
        const auto until = std::chrono::system_clock::now() + std::chrono::milliseconds(100);
        const double waited = millisecondsOf([&]() { (void)changed.wait_until(lock, until); });
        EXPECT_GT(waited, 80.0);
        EXPECT_LT(waited, 2000.0);

        // A condition variable on CLOCK_MONOTONIC is not translated
        pthread_condattr_t attributes;
        pthread_condattr_init(&attributes);
        pthread_condattr_setclock(&attributes, CLOCK_MONOTONIC);
        pthread_cond_t cond;
        pthread_cond_init(&cond, &attributes);
        pthread_mutex_t plain = PTHREAD_MUTEX_INITIALIZER;
        pthread_mutex_lock(&plain);
        struct timespec soon = {0, 0};
        ASSERT_EQ(clock_gettime(CLOCK_MONOTONIC, &soon), 0);
        soon.tv_sec += 0;
        soon.tv_nsec += 100000000;
        if (soon.tv_nsec >= SECOND) {
            soon.tv_sec += 1;
            soon.tv_nsec -= SECOND;
        }
        const double monotonic = millisecondsOf([&]() { status = pthread_cond_timedwait(&cond, &plain, &soon); });
        EXPECT_EQ(status, ETIMEDOUT);
        EXPECT_GT(monotonic, 80.0);
        EXPECT_LT(monotonic, 2000.0);
        pthread_mutex_unlock(&plain);
        pthread_cond_destroy(&cond);
        pthread_condattr_destroy(&attributes);

        // clock_nanosleep until a time of the wall clock
        struct timespec wake = {0, 0};
        ASSERT_EQ(clock_gettime(CLOCK_REALTIME, &wake), 0);
        wake.tv_nsec += 100000000;
        if (wake.tv_nsec >= SECOND) {
            wake.tv_sec += 1;
            wake.tv_nsec -= SECOND;
        }
        const double slept = millisecondsOf([&]() { (void)clock_nanosleep(CLOCK_REALTIME, TIMER_ABSTIME, &wake, nullptr); });
        EXPECT_GT(slept, 80.0);
        EXPECT_LT(slept, 2000.0);
    }
}

TEST_F(HostClock, InSteppedTimeTheWallClockIsSimulatedTime) {
    Control& control = Control::get();
    control.setTickPeriod(50000000);
    control.setStepped(true);
    EXPECT_EQ(wallNs(), static_cast<std::int64_t>(Control::DEFAULT_EPOCH) * SECOND);
    EXPECT_EQ(time(nullptr), static_cast<time_t>(Control::DEFAULT_EPOCH));
    struct timespec set = {1893456000, 0};  // 2030-01-01
    ASSERT_EQ(clock_settime(CLOCK_REALTIME, &set), 0);
    control.onTick();
    EXPECT_EQ(wallNs(), 1893456000ll * SECOND + 50000000) << "the same in every run";
    EXPECT_EQ(control.simTimeNs(), Control::DEFAULT_EPOCH * 1000000000ull + 50000000ull);
    // A time-out of 100 ms of simulated time is waited for 100 ms of the host's
    sem_t sem;
    ASSERT_EQ(sem_init(&sem, 0, 0), 0);
    struct timespec deadline = {1893456000, 150000000};
    const double took = millisecondsOf([&]() { (void)sem_timedwait(&sem, &deadline); });
    EXPECT_GT(took, 80.0);
    EXPECT_LT(took, 2000.0);
    (void)sem_destroy(&sem);
    control.setStepped(false);
}

TEST_F(HostClock, WhatEscapesTheWrappersCannotSetTheHostsClock) {
    // A system call of its own, as a shared library might make: the process gave up CAP_SYS_TIME
    // before anything ran, so this fails whoever runs the test. The time asked for is the
    // host's own, in case it did not
    struct timespec now = {0, 0};
    (void)::syscall(SYS_clock_gettime, CLOCK_REALTIME, &now);
    errno = 0;
    EXPECT_EQ(::syscall(SYS_clock_settime, CLOCK_REALTIME, &now), -1);
    EXPECT_EQ(errno, EPERM);
}

int main(int argc, char** argv) {
    ::testing::InitGoogleTest(&argc, argv);
    return RUN_ALL_TESTS();
}
