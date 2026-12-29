// ======================================================================
// \title  SimTaskTests.cpp
// \brief  What Wsts::SimTask adds to the POSIX task: a task takes its turn before its
//         routine runs. (The framework's own task tests are built against it as
//         Wsts_Os_SimTask_ut; they count the tasks of their process, so these tests have
//         an executable of their own.)
// ======================================================================
#include <gtest/gtest.h>

#include <unistd.h>

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <deque>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include "Fw/Types/String.hpp"
#include "Os/Queue.hpp"
#include "Os/Task.hpp"
#include "Wsts/Core/Activity.hpp"
#include "Wsts/Core/Control.hpp"
#include "Wsts/Core/Watchdog.hpp"

using Wsts::Activity;

int main(int argc, char** argv) {
    ::testing::InitGoogleTest(&argc, argv);
    return RUN_ALL_TESTS();
}

namespace {

std::mutex s_orderMutex;
std::vector<int> s_order;
std::atomic<int> s_running{0};
std::atomic<int> s_mostAtOnce{0};

void routine(void* argument) {
    const int now = ++s_running;
    int most = s_mostAtOnce.load();
    while (now > most && !s_mostAtOnce.compare_exchange_weak(most, now)) {
    }
    {
        std::lock_guard<std::mutex> lock(s_orderMutex);
        s_order.push_back(static_cast<int>(reinterpret_cast<std::intptr_t>(argument)));
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(5));
    --s_running;
}

void startAll(Os::Task* tasks, int count) {
    for (int i = 0; i < count; i++) {
        const Os::Task::Arguments arguments(Fw::String("turn"), routine, reinterpret_cast<void*>(static_cast<std::intptr_t>(i)));
        ASSERT_EQ(tasks[i].start(arguments), Os::Task::Status::OP_OK);
    }
}

}  // namespace

TEST(SimTask, TasksRunOneAtATimeAndInTheOrderTheyWereStarted) {
    Activity::get().reset();
    Activity::get().setExclusive(true);  // stepped time
    Activity::get().holdTasks(true);     // the deployment is still starting up
    s_order.clear();
    s_mostAtOnce.store(0);
    Os::Task tasks[6];
    startAll(tasks, 6);
    std::this_thread::sleep_for(std::chrono::milliseconds(30));
    EXPECT_TRUE(s_order.empty()) << "no task runs before start-up is over";
    Activity::get().holdTasks(false);
    for (Os::Task& task : tasks) {
        ASSERT_EQ(task.join(), Os::Task::Status::OP_OK);
    }
    EXPECT_EQ(s_order, (std::vector<int>{0, 1, 2, 3, 4, 5}));
    EXPECT_EQ(s_mostAtOnce.load(), 1);
    EXPECT_FALSE(Activity::get().hasTurn());
    EXPECT_TRUE(Activity::get().enter()) << "the last task gave the turn up when it ended";
    Activity::get().leave();
    Activity::get().reset();
}

TEST(SimTask, InRealTimeTasksRunAsTheHostSchedulesThem) {
    Activity::get().reset();
    s_order.clear();
    s_mostAtOnce.store(0);
    Os::Task tasks[6];
    startAll(tasks, 6);
    for (Os::Task& task : tasks) {
        ASSERT_EQ(task.join(), Os::Task::Status::OP_OK);
    }
    EXPECT_EQ(s_order.size(), 6u);
    EXPECT_GT(s_mostAtOnce.load(), 1) << "six tasks of 5 ms each were not held apart";
}

// ----------------------------------------------------------------------
// A pin to a core the host does not have
// ----------------------------------------------------------------------

TEST(SimTask, ATaskPinnedToACoreTheHostLacksStartsUnpinned) {
    Activity::get().reset();
    s_order.clear();
    Os::Task task;
    // Far above any host's cores, but below the size of a cpu set (1024), so the pin itself can be built
    const Os::Task::Arguments arguments(Fw::String("pinned"), routine, reinterpret_cast<void*>(7),
                                        Os::Task::TASK_PRIORITY_DEFAULT, Os::Task::TASK_DEFAULT, 1000);
    ASSERT_EQ(task.start(arguments), Os::Task::Status::OP_OK);
    ASSERT_EQ(task.join(), Os::Task::Status::OP_OK);
    EXPECT_EQ(s_order, (std::vector<int>{7}));
}

// ----------------------------------------------------------------------
// Os::Task::delay does not keep the turn
// ----------------------------------------------------------------------

namespace {

std::atomic<bool> s_sleeping{false};
std::atomic<bool> s_sleeperBack{false};
std::atomic<bool> s_hadTurnAfter{false};

void sleeper(void*) {
    // A socket driver's reconnect loop: it polls with delay()
    s_sleeping.store(true);
    (void)Os::Task::delay(Fw::TimeInterval(0, 300000));  // 300 ms
    s_hadTurnAfter.store(Activity::get().hasTurn());
    s_sleeperBack.store(true);
}

}  // namespace

TEST(SimTask, ASleepingTaskDoesNotKeepTheTurn) {
    Activity::get().reset();
    Activity::get().setExclusive(true);
    Activity::get().holdTasks(false);
    s_sleeping.store(false);
    s_sleeperBack.store(false);
    s_hadTurnAfter.store(false);
    Os::Task task;
    const Os::Task::Arguments arguments(Fw::String("sleeper"), sleeper, nullptr);
    ASSERT_EQ(task.start(arguments), Os::Task::Status::OP_OK);
    while (!s_sleeping.load()) {
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(30));  // it is in delay() by now
    ASSERT_FALSE(s_sleeperBack.load());
    // The test's thread, a thread of the simulation like the tick source, takes the turn
    // while the task sleeps: with the old delay it would wait the whole 300 ms
    const auto before = std::chrono::steady_clock::now();
    ASSERT_TRUE(Activity::get().enter());
    const auto waited = std::chrono::steady_clock::now() - before;
    EXPECT_LT(std::chrono::duration_cast<std::chrono::milliseconds>(waited).count(), 100);
    EXPECT_FALSE(s_sleeperBack.load()) << "the turn was taken while the task was still asleep";
    Activity::get().leave();
    ASSERT_EQ(task.join(), Os::Task::Status::OP_OK);
    EXPECT_TRUE(s_sleeperBack.load());
    EXPECT_TRUE(s_hadTurnAfter.load()) << "the task has the turn again when delay() returns";
    EXPECT_FALSE(Activity::get().hasTurn());
    Activity::get().reset();
}

TEST(SimTask, InRealTimeDelayIsThePosixOne) {
    Activity::get().reset();  // not one at a time
    s_sleeping.store(false);
    s_sleeperBack.store(false);
    Os::Task task;
    const Os::Task::Arguments arguments(Fw::String("sleeper"), sleeper, nullptr);
    const auto before = std::chrono::steady_clock::now();
    ASSERT_EQ(task.start(arguments), Os::Task::Status::OP_OK);
    ASSERT_EQ(task.join(), Os::Task::Status::OP_OK);
    const auto took = std::chrono::steady_clock::now() - before;
    EXPECT_GE(std::chrono::duration_cast<std::chrono::milliseconds>(took).count(), 290);
    EXPECT_TRUE(s_sleeperBack.load());
}

// ----------------------------------------------------------------------
// A deployment of tasks, stepped: what blocks, sleeps or spins does not stop the ticks
// ----------------------------------------------------------------------

namespace {

using Wsts::Control;

//! A message queue and the task that handles what comes to it, as an active component
class Worker {
  public:
    using Handler = std::function<void(int)>;

    Worker(const char* name, Handler handler, FwTaskPriorityType priority = Os::Task::TASK_PRIORITY_DEFAULT)
        : m_handler(std::move(handler)) {
        const Fw::String text(name);
        EXPECT_EQ(m_queue.create(0, text, 10, sizeof(int)), Os::QueueInterface::Status::OP_OK);
        const Os::Task::Arguments arguments(text, loop, this, priority);
        EXPECT_EQ(m_task.start(arguments), Os::Task::Status::OP_OK);
    }
    ~Worker() {
        this->send(-1);
        (void)m_task.join();
        m_queue.teardown();
    }
    void send(int value) {
        EXPECT_EQ(m_queue.send(reinterpret_cast<const U8*>(&value), sizeof(value), 0, Os::QueueInterface::BLOCKING),
                  Os::QueueInterface::Status::OP_OK);
    }

  private:
    static void loop(void* self) { static_cast<Worker*>(self)->run(); }
    void run() {
        for (;;) {
            int value = 0;
            FwSizeType size = 0;
            FwQueuePriorityType priority = 0;
            (void)m_queue.receive(reinterpret_cast<U8*>(&value), sizeof(value), Os::QueueInterface::BLOCKING, size,
                                  priority);
            if (value < 0) {
                return;
            }
            m_handler(value);
        }
    }

    Handler m_handler;
    Os::Queue m_queue;
    Os::Task m_task;
};

class Stepped : public ::testing::Test {
  protected:
    void SetUp() override {
        Control::get().reset();
        Control::get().setStepLimit(3000);
        Control::get().setStepped(true);
        this->act(R"({"op": "pause"})");
        Activity::get().holdTasks(true);
    }
    void TearDown() override {
        s_quit.store(true);
        Control::get().beginStop();
        Control::get().stopInternalTicker();
        for (Os::Task& task : m_tasks) {
            (void)task.join();
        }
        Control::get().reset();
    }
    void act(const char* action) {
        std::string error;
        EXPECT_TRUE(Control::get().execLine(action, error)) << error;
    }
    void startTask(const char* name, void (*routine)(void*), void* argument = nullptr) {
        m_tasks.emplace_back();
        const Os::Task::Arguments arguments(Fw::String(name), routine, argument);
        ASSERT_EQ(m_tasks.back().start(arguments), Os::Task::Status::OP_OK);
    }
    //! 10 Hz, paused. What each tick does is `onTick`
    void startTicks(std::function<void(std::uint64_t)> onTick = nullptr) {
        s_quit.store(false);
        if (onTick) {
            auto last = std::make_shared<std::uint64_t>(0);
            Control::get().addTickListener([onTick, last](std::uint64_t tick, bool) {
                if (tick > *last) {  // listeners are told between ticks too
                    *last = tick;
                    onTick(tick);
                }
            });
        }
        Control::get().startInternalTicker(10);
    }
    //! False if the ticks were not all taken and finished
    bool step(int ticks, int withinMs = 8000) {
        const std::uint64_t target = Control::get().status().tick + static_cast<std::uint64_t>(ticks);
        std::string error;
        if (!Control::get().execLine("{\"op\": \"step\", \"ticks\": " + std::to_string(ticks) + "}", error)) {
            return false;
        }
        const auto limit = std::chrono::steady_clock::now() + std::chrono::milliseconds(withinMs);
        while (std::chrono::steady_clock::now() < limit) {
            const Wsts::SimStatus status = Control::get().status();
            if (!Control::get().stuck().empty()) {
                return false;
            }
            if (status.tick >= target && status.paused && Control::get().waitQuiescent(std::chrono::milliseconds(1000))) {
                return true;
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        return false;
    }

    std::deque<Os::Task> m_tasks;
    static std::atomic<bool> s_quit;
};
std::atomic<bool> Stepped::s_quit{false};

int s_pipe[2] = {-1, -1};
std::atomic<int> s_loops{0};
std::atomic<bool> s_stop{false};
std::vector<std::uint64_t> s_instants;  // ms of simulated time
std::mutex s_deviceMutex;

std::uint64_t nowMs() {
    return Control::get().simTimeNs() / 1000000ull - Control::DEFAULT_EPOCH * 1000ull;
}

Fw::TimeInterval milliseconds(U32 ms) {
    return Fw::TimeInterval(ms / 1000, (ms % 1000) * 1000);
}

}  // namespace

TEST_F(Stepped, ATaskThatWaitsOnADeviceDoesNotStopTheTicks) {
    // A project's own driver: its task reads a device, and nothing ever comes
    ASSERT_EQ(::pipe(s_pipe), 0);
    this->startTask("uartRead", [](void*) {
        char byte = 0;
        (void)!::read(s_pipe[0], &byte, 1);
    });
    std::atomic<int> handled{0};
    {
        Worker worker("worker", [&](int) { handled++; });
        this->startTicks([&](std::uint64_t) { worker.send(1); });
        EXPECT_TRUE(this->step(50)) << Control::get().stuck();
        EXPECT_EQ(handled.load(), 50);
        EXPECT_EQ(Control::get().status().toJson().str("turn_passed_on"), "uartRead (1)");
        ASSERT_EQ(::write(s_pipe[1], "x", 1), 1);
        Control::get().beginStop();
        Control::get().stopInternalTicker();
    }
    (void)m_tasks.back().join();
    m_tasks.clear();
    (void)::close(s_pipe[0]);
    (void)::close(s_pipe[1]);
}

TEST_F(Stepped, AHandlerMayWaitForAnotherTask) {
    // One gives the semaphore the other waits for, in the same tick
    std::mutex mutex;
    std::condition_variable given;
    int ready = 0;
    std::atomic<int> done{0};
    Worker waits("waits", [&](int) {
        std::unique_lock<std::mutex> lock(mutex);
        given.wait(lock, [&]() { return ready > 0; });
        ready--;
        done++;
    });
    Worker gives("gives", [&](int) {
        std::lock_guard<std::mutex> lock(mutex);
        ready++;
        given.notify_one();
    });
    this->startTicks([&](std::uint64_t) {
        waits.send(1);
        gives.send(1);
    });
    EXPECT_TRUE(this->step(20)) << Control::get().stuck();
    EXPECT_EQ(done.load(), 20);
    Control::get().beginStop();
    Control::get().stopInternalTicker();
}

TEST_F(Stepped, AHandlerThatIsNeverAnsweredIsNamed) {
    std::mutex mutex;
    std::condition_variable given;
    bool ready = false;
    Control::get().setStepLimit(500);
    Worker waits("camera", [&](int) {
        std::unique_lock<std::mutex> lock(mutex);
        given.wait(lock, [&]() { return ready; });
    });
    this->startTicks([&](std::uint64_t) { waits.send(1); });
    EXPECT_FALSE(this->step(3));
    EXPECT_NE(Control::get().stuck().find("camera: 1; camera is blocked in the host (a lock"), std::string::npos)
        << Control::get().stuck();
    {
        std::lock_guard<std::mutex> lock(mutex);
        ready = true;
    }
    given.notify_all();
    Control::get().beginStop();
    Control::get().stopInternalTicker();
}

//! A lock that whoever asks for it waits for until open() is called
struct Gate {
    std::mutex mutex;
    std::condition_variable given;
    bool ready = false;
    void wait() {
        std::unique_lock<std::mutex> lock(mutex);
        given.wait(lock, [this]() { return ready; });
    }
    void open() {
        {
            std::lock_guard<std::mutex> lock(mutex);
            ready = true;
        }
        given.notify_all();
    }
};

TEST_F(Stepped, SimulatedTimeGoesOnWithoutATaskThatHangs) {
    Gate gate;
    std::atomic<int> handled{0};
    std::vector<int> camera;
    Control::get().setStepLimit(400);
    Control::get().setHungTask(Control::HungTask::GO_ON);
    Worker hangs("camera", [&](int value) {
        if (value == 3) {
            gate.wait();
        }
        camera.push_back(value);
    });
    Worker other("other", [&](int) { handled++; });
    this->startTicks([&](std::uint64_t tick) {
        if (tick <= 8) {
            hangs.send(static_cast<int>(tick));
        }
        other.send(1);
    });
    EXPECT_TRUE(this->step(2));
    EXPECT_EQ(Control::get().hung(), "");
    EXPECT_TRUE(this->step(18)) << Control::get().stuck();
    EXPECT_EQ(handled.load(), 20);
    EXPECT_EQ(Control::get().status().toJson().str("hung"), "camera since tick 3");
    EXPECT_EQ(Control::get().stuck(), "");
    EXPECT_EQ(Activity::get().pending(), 0u) << "what waits for the task is not outstanding";
    EXPECT_EQ(camera, std::vector<int>({1, 2}));

    // It comes back after all: it handles what has waited, and that counts again
    gate.open();
    const auto limit = std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (!Control::get().hung().empty() && std::chrono::steady_clock::now() < limit) {
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    EXPECT_EQ(Control::get().hung(), "");
    EXPECT_TRUE(this->step(5)) << Control::get().stuck();
    EXPECT_EQ(camera, std::vector<int>({1, 2, 3, 4, 5, 6, 7, 8}));
    EXPECT_EQ(handled.load(), 25);
    EXPECT_EQ(Activity::get().pending(), 0u);
    Control::get().beginStop();
    Control::get().stopInternalTicker();
}

TEST_F(Stepped, AWatchdogCatchesATaskThatHangs) {
    // The task that services the pin waits for one that hangs, as a rate group does for a lock
    Gate gate;
    std::mutex shared;
    Control::get().setStepLimit(400);
    Wsts::Watchdog watchdog;
    ASSERT_TRUE(watchdog.set("endpoint", "wdt"));
    ASSERT_TRUE(watchdog.set("timeout_ms", "2000"));
    Control::get().addModel("watchdog", &watchdog);
    Worker hangs("camera", [&](int value) {
        std::lock_guard<std::mutex> lock(shared);
        if (value == 5) {
            gate.wait();
        }
    });
    bool level = false;
    Worker services("services", [&](int) {
        std::lock_guard<std::mutex> lock(shared);
        level = !level;
        watchdog.onWrite(level);
    });
    this->startTicks([&](std::uint64_t tick) {
        if (tick <= 5) {
            hangs.send(static_cast<int>(tick));
        }
        if (tick <= 7) {
            services.send(1);
        }
    });
    // In lockstep, where the conductor takes the computer down and not the tick source
    Control::get().setLockstep(true);
    EXPECT_TRUE(Control::get().grant(23));
    EXPECT_TRUE(Control::get().awaitGranted(std::chrono::seconds(10)));
    EXPECT_EQ(Control::get().hung(), "camera since tick 5, services since tick 5") << Control::get().stuck();
    EXPECT_FALSE(Control::get().rebootRequested());
    EXPECT_TRUE(Control::get().grant(1));
    EXPECT_TRUE(Control::get().awaitGranted(std::chrono::seconds(10)));
    EXPECT_TRUE(Control::get().rebootRequested()) << "serviced last in tick 4, 2 s before";
    EXPECT_EQ(Control::get().status().toJson().str("reboot"),
              "watchdog on wdt not serviced for 2000 ms: camera hangs, and 1 more");
    gate.open();
    Control::get().beginStop();
    Control::get().stopInternalTicker();
}

TEST_F(Stepped, AWatchdogThatIsOffDoesNot) {
    Gate gate;
    Control::get().setStepLimit(400);
    Wsts::Watchdog watchdog;
    ASSERT_TRUE(watchdog.set("timeout_ms", "0"));
    Control::get().addModel("watchdog", &watchdog);
    Worker hangs("camera", [&](int) { gate.wait(); });
    this->startTicks([&](std::uint64_t tick) {
        if (tick == 1) {
            hangs.send(1);
        }
    });
    EXPECT_FALSE(this->step(3));
    EXPECT_NE(Control::get().stuck(), "");
    EXPECT_EQ(Control::get().hung(), "");
    gate.open();
    Control::get().beginStop();
    Control::get().stopInternalTicker();
}

TEST_F(Stepped, ALoopWithoutEndKeepsTheProcessorFromLessUrgentTasks) {
    std::atomic<bool> end{false};
    std::atomic<int> urgent{0};
    std::atomic<int> less{0};
    Control::get().setStepLimit(400);
    Control::get().setHungTask(Control::HungTask::GO_ON);
    Worker loops("loops", [&](int) {
        while (!end.load()) {
        }
    }, 50);
    Worker high("high", [&](int) { urgent++; }, 60);
    Worker low("low", [&](int) { less++; }, 40);
    this->startTicks([&](std::uint64_t tick) {
        if (tick == 3) {
            loops.send(1);
        }
        if (tick <= 10) {
            high.send(1);
            low.send(1);
        }
    });
    EXPECT_TRUE(this->step(2));
    EXPECT_EQ(less.load(), 2);
    EXPECT_TRUE(this->step(18)) << Control::get().stuck();
    EXPECT_EQ(Control::get().hung(), "loops since tick 3");
    EXPECT_EQ(urgent.load(), 10);
    EXPECT_LE(less.load(), 3) << "what it had before the loop was found to have no end";
    end.store(true);
    const auto limit = std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (!Control::get().hung().empty() && std::chrono::steady_clock::now() < limit) {
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    EXPECT_TRUE(this->step(5)) << Control::get().stuck();
    EXPECT_EQ(less.load(), 10);
    Control::get().beginStop();
    Control::get().stopInternalTicker();
}

TEST_F(Stepped, ALoopThatDelaysRunsInSimulatedTime) {
    s_loops.store(0);
    s_stop.store(false);
    this->startTask("poll", [](void*) {
        while (!s_stop.load()) {
            s_loops++;
            (void)Os::Task::delay(milliseconds(250));
        }
    });
    this->startTicks();
    const auto before = std::chrono::steady_clock::now();
    ASSERT_TRUE(this->step(600)) << Control::get().stuck();  // a simulated minute
    EXPECT_LT(std::chrono::steady_clock::now() - before, std::chrono::seconds(5));
    // At 0, 250, ... 59750 ms after start-up, and 60000 ms (in the tick at 60 s)
    EXPECT_EQ(s_loops.load(), 241);
    EXPECT_EQ(Control::get().status().turnPassedOn, "");
    s_stop.store(true);
    Control::get().stopInternalTicker();  // no more ticks: the delay ends all the same
    (void)m_tasks.back().join();
    m_tasks.clear();
}

TEST_F(Stepped, ADelayWithinATickEndsAtItsInstantInThatTick) {
    s_instants.clear();
    Worker driver("driver", [&](int) {
        for (int i = 0; i < 3; i++) {
            (void)Os::Task::delay(milliseconds(5));
            s_instants.push_back(nowMs());
        }
    });
    this->startTicks([&](std::uint64_t) { driver.send(1); });
    ASSERT_TRUE(this->step(2)) << Control::get().stuck();
    EXPECT_EQ(s_instants, (std::vector<std::uint64_t>{105, 110, 115, 205, 210, 215}));
    Control::get().beginStop();
    Control::get().stopInternalTicker();
}

TEST_F(Stepped, AHandlerThatDelaysPastItsTickOverrunsAsItWouldInFlight) {
    // 250 ms of work in a handler asked every 100 ms: the ticks go on, the messages wait
    s_instants.clear();
    Worker slow("slow", [&](int) {
        (void)Os::Task::delay(milliseconds(250));
        s_instants.push_back(nowMs());
    });
    this->startTicks([&](std::uint64_t tick) {
        if (tick <= 3) {
            slow.send(1);
        }
    });
    ASSERT_TRUE(this->step(12)) << Control::get().stuck();
    EXPECT_EQ(s_instants, (std::vector<std::uint64_t>{350, 600, 850}));
    Control::get().beginStop();
    Control::get().stopInternalTicker();
}

TEST_F(Stepped, ADelayWithALockHeldDoesNotStopTheTickThatWantsTheLock) {
    // A guarded driver that sleeps in the middle of a transaction, and another user of it
    std::atomic<int> used{0};
    Worker holder("holder", [&](int) {
        std::lock_guard<std::mutex> lock(s_deviceMutex);
        (void)Os::Task::delay(milliseconds(1000));
    });
    Worker user("user", [&](int) {
        std::lock_guard<std::mutex> lock(s_deviceMutex);
        used++;
    });
    this->startTicks([&](std::uint64_t tick) {
        if (tick == 1) {
            holder.send(1);
        }
        user.send(1);
    });
    ASSERT_TRUE(this->step(5)) << Control::get().stuck();
    EXPECT_EQ(used.load(), 5);
    Control::get().beginStop();
    Control::get().stopInternalTicker();
}

TEST_F(Stepped, ATaskThatNeverWaitsDoesNotKeepTheTurnForEver) {
    Control::get().setStepLimit(1000);  // the turn: 500 ms
    s_stop.store(false);
    this->startTask("spin", [](void*) {
        while (!s_stop.load()) {
        }
    });
    this->startTicks();
    EXPECT_TRUE(this->step(10)) << Control::get().stuck();
    s_stop.store(true);
}

TEST_F(Stepped, TwoRunsWithDelaysHandleTheSameInTheSameOrder) {
    const auto run = [this]() {
        std::vector<std::pair<std::uint64_t, int>> trace;
        Control::get().reset();
        this->SetUp();
        {
            std::vector<std::unique_ptr<Worker>> workers;
            for (int id = 0; id < 4; id++) {
                workers.push_back(std::make_unique<Worker>("w", [id, &trace](int value) {
                    for (int i = 0; i < 3; i++) {
                        trace.emplace_back(nowMs(), id * 100 + i);  // one at a time: no lock
                        (void)Os::Task::delay(milliseconds(static_cast<U32>(7 * (id + 1) + value % 5)));
                    }
                }));
            }
            this->startTicks([&](std::uint64_t tick) {
                for (auto& worker : workers) {
                    if (tick <= 60) {
                        worker->send(static_cast<int>(tick));
                    }
                }
            });
            EXPECT_TRUE(this->step(200)) << Control::get().stuck();
            Control::get().beginStop();
            Control::get().stopInternalTicker();
        }
        return trace;
    };
    const auto first = run();
    EXPECT_EQ(first.size(), 4u * 3u * 60u);
    EXPECT_EQ(run(), first);
    EXPECT_EQ(run(), first);
}

// ----------------------------------------------------------------------
// Slowed tasks
// ----------------------------------------------------------------------

TEST_F(Stepped, ASlowedTaskHandlesItsMessagesLate) {
    s_instants.clear();
    Worker slow("slow", [&](int) { s_instants.push_back(nowMs()); });
    this->startTicks([&](std::uint64_t tick) {
        if (tick >= 2 && tick <= 4) {
            slow.send(1);
        }
    });
    ASSERT_TRUE(this->step(1)) << Control::get().stuck();
    this->act(R"({"op": "fault_set", "endpoint": "task:slow", "kind": "slow", "arg": 250000})");
    ASSERT_TRUE(this->step(12)) << Control::get().stuck();
    EXPECT_EQ(s_instants, (std::vector<std::uint64_t>{450, 700, 950}));
    EXPECT_EQ(Control::get().status().turnPassedOn, "");
    Control::get().beginStop();
    Control::get().stopInternalTicker();
}

TEST_F(Stepped, SlowedTasksShareAProcessorTheMostUrgentFirst) {
    using Seen = std::vector<std::pair<std::string, std::uint64_t>>;
    const auto run = [this](bool lowestFirst) {
        Seen seen;
        const auto note = [&seen](const char* name) { return [&seen, name](int) { seen.emplace_back(name, nowMs()); }; };
        Control::get().setLowestPriorityFirst(lowestFirst);
        Worker low("low", note("low"), 10);
        Worker high("high", note("high"), 40);
        Worker idle("idle", note("idle"), 5);      // costs nothing: less urgent than either
        Worker urgent("urgent", note("urgent"), 90);  // costs nothing: more urgent than either
        Worker model("model", note("model"), 1);   // a task of the simulation
        Control::get().addSimulationTask("model");
        this->startTicks([&](std::uint64_t tick) {
            if (tick == 2) {
                for (Worker* worker : {&low, &idle, &urgent, &model}) {
                    worker->send(1);
                }
            }
            if (tick == 3) {
                high.send(1);  // in the middle of what `low` costs
            }
        });
        EXPECT_TRUE(this->step(1)) << Control::get().stuck();
        this->act(R"({"op": "fault_set", "endpoint": "task:low", "kind": "slow", "arg": 150000})");
        this->act(R"({"op": "fault_set", "endpoint": "task:high", "kind": "slow", "arg": 20000})");
        EXPECT_TRUE(this->step(8)) << Control::get().stuck();
        Control::get().beginStop();
        Control::get().stopInternalTicker();
        return seen;
    };
    EXPECT_EQ(run(false), (Seen{{"urgent", 200}, {"model", 200}, {"high", 320}, {"low", 370}, {"idle", 370}}));
    this->TearDown();
    this->SetUp();
    // As on VxWorks: 0 first
    EXPECT_EQ(run(true), (Seen{{"idle", 200}, {"model", 200}, {"low", 350}, {"high", 370}, {"urgent", 370}}));
}

TEST_F(Stepped, ASlowFaultEndsWithItsCountAndNamesTheTasksThereAre) {
    s_instants.clear();
    Worker worker("worker", [&](int) { s_instants.push_back(nowMs()); });
    Worker model("model", [](int) {});
    Control::get().addSimulationTask("model");
    this->startTicks([&](std::uint64_t tick) {
        if (tick >= 2) {
            worker.send(1);
        }
    });
    ASSERT_TRUE(this->step(1)) << Control::get().stuck();
    const auto refused = [](const char* action) {
        std::string error;
        EXPECT_FALSE(Control::get().execLine(action, error)) << action;
        return error;
    };
    EXPECT_EQ(refused(R"({"op": "fault_set", "endpoint": "task:nobody", "kind": "slow", "arg": 5})"),
              "no flight task 'nobody' that takes messages from a queue. There are: worker");
    EXPECT_NE(refused(R"({"op": "fault_set", "endpoint": "task:model", "kind": "slow", "arg": 5})"), "");
    EXPECT_NE(refused(R"({"op": "fault_set", "endpoint": "task:worker", "kind": "slow"})"), "");
    EXPECT_NE(refused(R"({"op": "fault_set", "endpoint": "task:worker", "kind": "drop"})"), "");
    EXPECT_NE(refused(R"({"op": "fault_set", "endpoint": "uart", "kind": "slow", "arg": 5})"), "");
    this->act(R"({"op": "fault_set", "endpoint": "task:*", "kind": "slow", "arg": 30000, "count": 2})");
    EXPECT_EQ(Control::get().status().activeFaults, 1u);
    ASSERT_TRUE(this->step(4)) << Control::get().stuck();
    EXPECT_EQ(s_instants, (std::vector<std::uint64_t>{230, 330, 400, 500}));
    EXPECT_EQ(Control::get().status().activeFaults, 0u);
    Control::get().beginStop();
    Control::get().stopInternalTicker();
}

TEST(SlowTask, InRealTimeItKeepsItsProcessorBusy) {
    Control::get().reset();
    std::atomic<int> handled{0};
    {
        Worker worker("worker", [&](int) { handled++; });
        worker.send(1);
        while (handled.load() < 1) {
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        std::string error;
        ASSERT_TRUE(Control::get().execLine(
            R"({"op": "fault_set", "endpoint": "task:worker", "kind": "slow", "arg": 50000, "count": 1})", error))
            << error;
        const auto before = std::chrono::steady_clock::now();
        worker.send(1);
        while (handled.load() < 2) {
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        EXPECT_GE(std::chrono::steady_clock::now() - before, std::chrono::milliseconds(50));
    }
    Control::get().reset();
}
