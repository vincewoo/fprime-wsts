// ======================================================================
// \title  HostClockTests.cpp
// \brief  Wsts/Os/HostClock.cpp: linked with its wrappers, as a simulated deployment is. Flight
//         software sets its own wall clock, never the host's, and its time-outs last as long
// ======================================================================
#include <gtest/gtest.h>

#include <atomic>
#include <cerrno>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <ctime>
#include <functional>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include <linux/capability.h>
#include <pthread.h>
#include <semaphore.h>
#include <sys/reboot.h>
#include <sys/syscall.h>
#include <sys/time.h>
#include <sys/timex.h>
#include <sys/wait.h>
#include <unistd.h>

#include "Wsts/Core/Activity.hpp"
#include "Wsts/Core/Boot.hpp"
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

namespace {

//! Runs `body` as a task of flight software, in stepped time at 10 Hz, for `ticks` ticks
void asSteppedTask(int ticks, const std::function<void()>& body) {
    using Wsts::Activity;
    Control& control = Control::get();
    std::string error;
    ASSERT_TRUE(control.execLine(R"({"op": "pause"})", error));
    control.setStepped(true);
    Activity::get().holdTasks(true);
    std::atomic<bool> done{false};
    Activity::get().expectTask(Activity::TASK_START_RANK);
    std::thread task([&]() {
        Activity::get().setTaskThread();
        (void)Activity::get().enter(Activity::TASK_START_RANK);
        body();
        done.store(true);
        Activity::get().abandon();
    });
    control.startInternalTicker(10);
    ASSERT_TRUE(control.execLine("{\"op\": \"step\", \"ticks\": " + std::to_string(ticks) + "}", error));
    for (int i = 0; i < 10000 && !(done.load() && control.paused()); i++) {
        ::usleep(1000);
    }
    EXPECT_TRUE(done.load()) << "after " << control.tick() << " ticks";
    control.stopInternalTicker();
    task.join();
}

std::int64_t simulatedMs() {
    return static_cast<std::int64_t>(Control::get().simTimeNs() / 1000000ull - Control::DEFAULT_EPOCH * 1000ull);
}

}  // namespace

TEST_F(HostClock, InSteppedTimeATaskSleepsInSimulatedTime) {
    std::vector<std::int64_t> at;
    const double took = millisecondsOf([&]() {
        asSteppedTask(400, [&]() {
            const auto mark = [&at]() { at.push_back(simulatedMs()); };
            (void)::usleep(20000);
            mark();
            (void)::sleep(2);
            mark();
            const struct timespec request = {1, 500000000};
            struct timespec remain = {7, 7};
            EXPECT_EQ(::nanosleep(&request, &remain), 0);
            EXPECT_EQ(ns(remain), 0);
            mark();
            std::this_thread::sleep_for(std::chrono::milliseconds(30));
            mark();
            // Until a time of its wall clock, and of its monotonic clock
            struct timespec until = {static_cast<time_t>(Control::DEFAULT_EPOCH) + 10, 0};
            EXPECT_EQ(::clock_nanosleep(CLOCK_REALTIME, TIMER_ABSTIME, &until, nullptr), 0);
            mark();
            const struct timespec tenSeconds = {10, 0};
            EXPECT_EQ(::clock_nanosleep(CLOCK_MONOTONIC, 0, &tenSeconds, nullptr), 0);
            mark();
        });
    });
    EXPECT_EQ(at, (std::vector<std::int64_t>{20, 2020, 3520, 3550, 10000, 20000}));
    EXPECT_LT(took, 5000.0) << "20 simulated seconds";
}

TEST_F(HostClock, InSteppedTimeAPollingLoopTimesOutInSimulatedTime) {
    // while (steady_clock::now() < deadline) { look; sleep }: the most common wait of a driver
    std::int64_t steady = 0;
    std::int64_t periodic = 0;
    int looks = 0;
    int cycles = 0;
    const double took = millisecondsOf([&]() {
        asSteppedTask(300, [&]() {
            const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(5);
            while (std::chrono::steady_clock::now() < deadline) {
                looks++;
                (void)::usleep(10000);
            }
            steady = simulatedMs();
            // A cycle kept on absolute times of the monotonic clock
            struct timespec next = {0, 0};
            (void)clock_gettime(CLOCK_MONOTONIC, &next);
            for (; cycles < 100; cycles++) {
                next.tv_nsec += 100000000;
                next.tv_sec += next.tv_nsec / SECOND;
                next.tv_nsec %= SECOND;
                (void)::clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, nullptr);
            }
            periodic = simulatedMs();
        });
    });
    // What the host takes to compute it counts too, so not to the look
    EXPECT_LE(steady, 5010);
    EXPECT_GE(static_cast<double>(steady), 5000.0 - took);
    EXPECT_LE(periodic - steady, 10001);
    EXPECT_GE(static_cast<double>(periodic - steady), 10000.0 - took);
    EXPECT_LT(took, 4000.0) << "15 simulated seconds";
}

TEST_F(HostClock, InSteppedTimeATimedWaitOfATaskEnds) {
    bool given = true;
    const double took = millisecondsOf([&]() {
        asSteppedTask(20, [&]() {
            (void)::sleep(1);  // its monotonic clock is a second ahead of the host's by now
            std::mutex mutex;
            std::condition_variable never;
            std::unique_lock<std::mutex> lock(mutex);
            given = never.wait_for(lock, std::chrono::milliseconds(150), []() { return false; });
        });
    });
    EXPECT_FALSE(given);
    EXPECT_GT(took, 20.0);
    EXPECT_LT(took, 3000.0);
}

TEST_F(HostClock, AThreadThatIsNoTaskReadsAndSleepsByTheHost) {
    Control& control = Control::get();
    control.setTickPeriod(1000000000);
    control.setStepped(true);
    const std::int64_t before = monotonicNs();
    control.onTick();
    control.onTick();
    EXPECT_LT(monotonicNs() - before, SECOND) << "two simulated seconds do not move it";
    EXPECT_GT(millisecondsOf([]() { (void)::usleep(30000); }), 29.0);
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

namespace {
//! The exit status of a child that does this
int inAChild(void (*body)()) {
    const pid_t child = ::fork();
    if (child == 0) {
        body();
        ::_exit(1);
    }
    int status = 0;
    (void)::waitpid(child, &status, 0);
    return WIFEXITED(status) ? WEXITSTATUS(status) : -1;
}
}  // namespace

// Flight software's reboot() (HostReboot.cpp): this process ends, for whoever starts it again, and
// the host never hears of it. In a child, and safe whoever runs it: the capability is gone
TEST_F(HostClock, RebootResetsTheSimulatedComputer) {
    EXPECT_EQ(inAChild([]() { (void)::reboot(RB_AUTOBOOT); }), Wsts::Boot::EXIT_CODE);
    EXPECT_EQ(inAChild([]() { (void)::reboot(RB_POWER_OFF); }), 0);
    EXPECT_EQ(::reboot(RB_DISABLE_CAD), 0);
    errno = 0;
    EXPECT_EQ(::reboot(12345), -1);
    EXPECT_EQ(errno, EINVAL);
}

TEST_F(HostClock, RebootDoesNotReturnToATaskInSteppedTime) {
    const int status = inAChild([]() { asSteppedTask(1, []() { (void)::reboot(RB_AUTOBOOT); }); });
    EXPECT_EQ(status, Wsts::Boot::EXIT_CODE);
}

TEST_F(HostClock, WhatEscapesTheWrappersCannotRestartTheHost) {
    // A command that would do nothing but turn a key combination on, which is refused all the same
    struct __user_cap_header_struct header = {_LINUX_CAPABILITY_VERSION_3, 0};
    struct __user_cap_data_struct data[_LINUX_CAPABILITY_U32S_3] = {};
    ASSERT_EQ(::syscall(SYS_capget, &header, data), 0);
    EXPECT_EQ(data[CAP_SYS_BOOT / 32].effective & (1u << (CAP_SYS_BOOT % 32)), 0u);
    EXPECT_EQ(data[CAP_SYS_BOOT / 32].permitted & (1u << (CAP_SYS_BOOT % 32)), 0u);
}

int main(int argc, char** argv) {
    ::testing::InitGoogleTest(&argc, argv);
    return RUN_ALL_TESTS();
}
