// ======================================================================
// \title  CortexMTests.cpp
// \brief  Cortex-M instructions in inline assembly, and the main loop they sleep in
//
// The loop is a singleton of the process and is started once: the tests run in the order they are in.
// ======================================================================
// First, as the overlay puts it in front of every source
#include "../../include/wsts-cortex-m.h"

#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <string>
#include <system_error>
#include <thread>

#include <Wsts/Core/Control.hpp>
#include <Wsts/Core/MainLoop.hpp>
#include <Wsts/Core/Processor.hpp>

#include <sys/wait.h>
#include <unistd.h>

using Wsts::Control;
using Wsts::MainLoop;
using Wsts::Processor;

extern "C" const char __ehdr_start __attribute__((weak, visibility("hidden")));

int main(int argc, char** argv) {
    ::testing::InitGoogleTest(&argc, argv);
    return RUN_ALL_TESTS();
}

namespace {

constexpr std::uint64_t PERIOD_NS = 1000000;
unsigned s_interrupts = 0;

void startLoop() {
    Control::get().registerTickSource();
    MainLoop::get().start(PERIOD_NS, []() { s_interrupts++; });
}

//! Code of the simulation, of a component, and that components share, as Processor knows them: by address
const char s_code[30] = {};
const char* const OURS = &s_code[0];
const char* const COMPONENT = &s_code[10];
const char* const SHARED = &s_code[20];

//! Each step takes a microsecond: a thousandth of a tick
void countSteps() {
    const std::string path = "wsts-cpu-ut.table";
    {
        std::ofstream file(path);
        const auto offset = [](const char* at) {
            return reinterpret_cast<std::uintptr_t>(at) - reinterpret_cast<std::uintptr_t>(&__ehdr_start);
        };
        file << "# a comment\nstep_ps 1000000\n"
             << std::hex << "f " << offset(OURS) << " -\nf " << offset(COMPONENT) << " Pump\nf " << offset(SHARED) << " ~\n";
    }
    std::error_code error;
    ASSERT_TRUE(Processor::get().load(path, error)) << error.message();
    (void)std::remove(path.c_str());
}

void work(unsigned steps, const char* at = nullptr) {
    for (unsigned i = 0; i < steps; i++) {
        Processor::get().step((at != nullptr ? at : COMPONENT) + i % 10);
    }
}

//! The status of a child that does this
int inAChild(void (*body)()) {
    const pid_t child = ::fork();
    if (child == 0) {
        body();
        ::_exit(1);
    }
    int status = 0;
    (void)::waitpid(child, &status, 0);
    return status;
}

//! Sleeps with values in as many registers as the compiler likes to use, and in the red zone
__attribute__((noinline)) std::uint64_t mixAcrossSleep(std::uint64_t a, std::uint64_t b, double x) {
    const std::uint64_t c = a * 3, d = b * 5, e = a ^ b, f = a + 7, g = b - 9, h = c + d;
    const double y = x * 1.5, z = x + 0.25;
    __asm__ volatile("wfi");
    return a + 2 * b + 3 * c + 4 * d + 5 * e + 6 * f + 7 * g + 8 * h + static_cast<std::uint64_t>(y * z);
}

std::uint64_t mixed(std::uint64_t a, std::uint64_t b, double x) {
    const std::uint64_t c = a * 3, d = b * 5;
    return a + 2 * b + 3 * c + 4 * d + 5 * (a ^ b) + 6 * (a + 7) + 7 * (b - 9) + 8 * (c + d) +
           static_cast<std::uint64_t>((x * 1.5) * (x + 0.25));
}

}  // namespace

TEST(Loop, HasNoTicksBeforeATimerRuns) {
    EXPECT_FALSE(MainLoop::get().active());
    EXPECT_FALSE(MainLoop::get().post([]() { FAIL() << "nobody takes it"; }));
    // It returns all the same
    EXPECT_EQ(inAChild([]() {
        __asm__ volatile("wfi");
        ::_exit(0);
    }), 0);
    EXPECT_EQ(Control::get().tick(), 0u);
}

TEST(Loop, ThatPollsWaitsAfterEnoughIdlePasses) {
    startLoop();
    MainLoop& loop = MainLoop::get();
    for (int i = 0; i < 9; i++) {
        loop.polled(10);
    }
    EXPECT_EQ(s_interrupts, 0u);
    loop.worked();  // counts from the start again
    for (int i = 0; i < 9; i++) {
        loop.polled(10);
    }
    EXPECT_EQ(s_interrupts, 0u);
    loop.polled(10);
    EXPECT_EQ(s_interrupts, 1u);
}

TEST(Instructions, SleepTakesOneTickEach) {
    const unsigned before = s_interrupts;
    const std::uint64_t tick = Control::get().tick();
    __asm__ volatile("wfi");
    __asm__("WFI");  // the assembler does not mind the case
    __asm__ volatile("wfe\n\twfi");
    EXPECT_EQ(s_interrupts, before + 4);
    EXPECT_EQ(Control::get().tick(), tick + 4);
}

TEST(Instructions, SleepKeepsWhatIsInRegisters) {
    for (std::uint64_t i = 1; i <= 20; i++) {
        const double x = 0.5 * static_cast<double>(i);
        ASSERT_EQ(mixAcrossSleep(i, i * i, x), mixed(i, i * i, x));
    }
}

TEST(Instructions, OthersDoNothing) {
    const unsigned before = s_interrupts;
#if defined(__aarch64__)
    __asm__ volatile("cpsid i\n\tdsb sy\n\tisb\n\tcpsie i\n\tsev" ::: "memory");
#else
    __asm__ volatile("cpsid i\n\tdsb\n\tdmb 0xF\n\tisb 0xF\n\tcpsie i\n\tsev" ::: "memory");
#endif
    EXPECT_EQ(s_interrupts, before);
}

TEST(Instructions, ABreakpointEndsTheProcess) {
    const int status = inAChild([]() { __asm__ volatile("bkpt #1"); });
    ASSERT_TRUE(WIFSIGNALED(status));
    EXPECT_EQ(WTERMSIG(status), SIGTRAP);
}

TEST(Loop, DoesWhatIsPostedOnItsOwnThreadInTheNextTick) {
    std::thread::id ran;
    unsigned atInterrupt = 0;
    std::thread other([&]() {
        EXPECT_TRUE(MainLoop::get().post([&]() {
            ran = std::this_thread::get_id();
            atInterrupt = s_interrupts;
        }));
    });
    other.join();
    EXPECT_EQ(ran, std::thread::id());
    const unsigned before = s_interrupts;
    MainLoop::get().wait();
    EXPECT_EQ(ran, std::this_thread::get_id());
    EXPECT_EQ(atInterrupt, before) << "before the timer's interrupt";
}

TEST(Loop, IsNotRunningFlightCodeWhileAnotherThreadIs) {
    MainLoop& loop = MainLoop::get();
    std::atomic<bool> inLoop{true}, quit{false}, done{false};
    std::atomic<unsigned> asides{0}, together{0};
    std::thread other([&]() {
        while (!quit.load()) {
            const MainLoop::Aside aside;
            together += inLoop.load() ? 1 : 0;
            std::this_thread::sleep_for(std::chrono::microseconds(300));
            together += inLoop.load() ? 1 : 0;
            asides++;
        }
        done.store(true);
    });
    for (int i = 0; i < 100; i++) {
        inLoop.store(false);
        loop.wait();
        inLoop.store(true);
        std::this_thread::sleep_for(std::chrono::microseconds(300));
    }
    inLoop.store(false);
    quit.store(true);
    while (!done.load()) {
        loop.wait();
    }
    other.join();
    EXPECT_GT(asides.load(), 0u);
    EXPECT_EQ(together.load(), 0u);
}

TEST(Loop, ThatSleepsIsNotMadeToWaitForPolling) {
    const unsigned before = s_interrupts;
    for (int i = 0; i < 1000; i++) {
        MainLoop::get().polled(10);
    }
    EXPECT_EQ(s_interrupts, before);
}

TEST(Loop, EndsWithStatusZeroBetweenTwoTicksOnASignal) {
    const int status = inAChild([]() {
        (void)::raise(SIGTERM);
        MainLoop::get().wait();
    });
    ASSERT_TRUE(WIFEXITED(status));
    EXPECT_EQ(WEXITSTATUS(status), 0);
}

TEST(Time, OfAPassShorterThanATickChangesNothing) {
    countSteps();
    MainLoop& loop = MainLoop::get();
    loop.wait();  // counting begins
    const unsigned before = s_interrupts;
    work(100, SHARED);  // of the main loop: no component has run
    work(400);
    work(300, SHARED);
    work(5000, OURS);  // the simulation's own takes no time
    EXPECT_EQ(Processor::get().positionNs(), 800000u);
    loop.wait();
    EXPECT_EQ(s_interrupts, before + 1);
    EXPECT_EQ(Processor::get().positionNs(), 0u) << "it slept until the tick";
    const Processor::Use use = Processor::get().use();
    EXPECT_EQ(use.lastNs, 800000u);
    EXPECT_EQ(use.latePasses + use.ticksLost, 0u);
    EXPECT_EQ(Processor::get().longestPass(), "Pump 88%, main 13%");
}

TEST(Time, OfAPassLongerThanATickMakesTheNextOneLate) {
    MainLoop& loop = MainLoop::get();
    unsigned before = s_interrupts;
    work(1300);
    loop.wait();
    EXPECT_EQ(s_interrupts, before + 1);
    EXPECT_EQ(Processor::get().positionNs(), 300000u) << "the tick came before the loop would have slept";
    work(600);
    EXPECT_EQ(Processor::get().positionNs(), 900000u);
    loop.wait();
    EXPECT_EQ(Processor::get().positionNs(), 0u);
    const Processor::Use use = Processor::get().use();
    EXPECT_EQ(use.latePasses, 1u);
    EXPECT_EQ(use.ticksLost, 0u);
    EXPECT_EQ(use.longestNs, 1300000u);
}

TEST(Time, OfSeveralTicksLosesAllButTheLast) {
    MainLoop& loop = MainLoop::get();
    const unsigned before = s_interrupts;
    const std::uint64_t tick = Control::get().tick();
    unsigned atPost = 0;
    EXPECT_TRUE(loop.post([&]() { atPost = s_interrupts; }));
    work(3400);
    loop.wait();
    EXPECT_EQ(s_interrupts, before + 3) << "the timer's handler sees each";
    EXPECT_EQ(Control::get().tick(), tick + 3);
    EXPECT_EQ(atPost, before + 2) << "what arrived waited for the loop";
    EXPECT_EQ(Processor::get().positionNs(), 400000u);
    EXPECT_EQ(Processor::get().use().ticksLost, 2u);
    loop.wait();
}

TEST(Time, IsWhatFlightSoftwaresClockShows) {
    MainLoop::get().wait();
    const std::uint64_t before = Control::get().flightTimeNs();
    work(500000);
    const std::uint64_t after = Control::get().flightTimeNs();
    EXPECT_NEAR(static_cast<double>(after - before), 5e8, 2e6) << "however long the workstation took";
    std::int64_t elsewhere = 1;
    std::thread([&]() { elsewhere = Processor::get().aheadNs(); }).join();
    EXPECT_EQ(elsewhere, 0);
    Processor::get().begin(0);
}

TEST(Time, CanBeAddedByAFault) {
    Processor::get().reset();  // also where nothing is counted
    MainLoop& loop = MainLoop::get();
    loop.wait();
    const unsigned before = s_interrupts;
    Wsts::JsonObj action;
    action.set("op", "fault_set").set("endpoint", "task:main_loop").set("kind", "slow").setNum("arg", 2500).setNum("count", 1);
    std::string error;
    ASSERT_TRUE(Control::get().exec(action, error)) << error;
    loop.wait();
    EXPECT_EQ(s_interrupts, before + 2);
    EXPECT_EQ(Processor::get().use().ticksLost, 1u);
    loop.wait();
    EXPECT_EQ(s_interrupts, before + 3) << "once";
}
