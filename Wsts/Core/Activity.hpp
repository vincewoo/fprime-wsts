// ======================================================================
// \title  Activity.hpp
// \brief  Count of the work flight software has been given and not yet finished
//
// The basis of stepped time (docs/stepped-time.md): a tick is finished when this count is
// back to zero. A piece of work is a message on a component's queue, from the moment it is
// sent until its handler has returned, or anything a thread of the simulation does on
// flight software's behalf outside a queue (delivering injected bytes, issuing a cycle),
// for as long as an Activity::Scope is held.
//
// Plain C++, no F Prime dependencies. The queue that counts is Wsts/Os.
// ======================================================================
#ifndef WSTS_CORE_ACTIVITY_HPP
#define WSTS_CORE_ACTIVITY_HPP

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <functional>
#include <map>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

namespace Wsts {

class Activity {
  public:
    static Activity& get();

    //! One more piece of work is outstanding
    void begin();
    //! One piece of work is finished
    void end();

    //! Work outstanding now
    std::uint64_t pending() const { return m_pending.load(); }
    //! Work outstanding that is not this thread's own scopes
    std::uint64_t pendingElsewhere() const;
    //! Pieces of work begun since start-up
    std::uint64_t total() const { return m_total.load(); }
    //! Whether anything counts at all: false until the counting queue has been used, as in
    //! a deployment built with another queue implementation
    bool counting() const { return m_counting.load(); }
    void setCounting() { m_counting.store(true); }

    //! Block until no work is outstanding but this thread's own scopes, or the time is up.
    //! True when quiescent.
    bool waitQuiescent(std::chrono::milliseconds timeout);

    //! Who can say where the outstanding work is: the counting queue, by queue name
    using Reporter = std::function<std::string()>;
    void setReporter(Reporter reporter);
    //! Where the outstanding work is, as "<queue>: <messages>, ...". Empty when nobody can say.
    std::string holders();

    // ---- One at a time (stepped time) ----
    //
    // In stepped time flight code runs on one thread at a time, so that what a tick does
    // happens in the same order in every run. A thread takes the turn before it runs
    // flight code and gives it up afterwards. When the turn is free it goes to the
    // contender of lowest rank that is ready: threads of the simulation (a tick, a
    // delivery) before tasks, and tasks in the order their queues were created.

    using Ready = std::function<bool()>;
    static constexpr std::uint64_t SIMULATION_RANK = 1;  //!< a thread of the simulation
    static constexpr std::uint64_t TASK_START_RANK = 1000;  //!< a task that starts, plus its order among the tasks
    static constexpr std::uint64_t TASK_RANK = 1000000;  //!< a task at its queue, plus the index of the queue

    bool exclusive() const { return m_exclusive.load(); }
    void setExclusive(bool exclusive);
    //! Take the turn (again, if this thread has it: it is counted). False, and nothing
    //! taken, when flight code is not run one at a time.
    bool enter(std::uint64_t rank = SIMULATION_RANK);
    //! Give up what enter() or awaitTurn() took
    void leave();
    //! For a task between two messages: give up the turn if this thread has it, and wait
    //! until `ready` says there is something to do and it is this contender's turn. Both
    //! in one step: who runs next does not depend on how quickly this thread comes back.
    //! `ready` is called with the turn's lock held and must not call back into the turn.
    //! False when flight code is no longer run one at a time (nothing is held then).
    bool awaitTurn(std::uint64_t rank, const Ready& ready);
    //! While set, no task is given the turn: the deployment's start-up code runs alone on
    //! its own thread, and the tasks it starts begin together, in their order, once the
    //! first tick is asked for. Only while flight code runs one at a time.
    void holdTasks(bool hold);
    bool holdingTasks() const { return m_holdTasks.load(); }
    //! A task of this rank (TASK_START_RANK plus its order) has been started, on the thread
    //! that starts it, and its own thread is not there yet. Until that thread first takes
    //! the turn, no contender of a higher rank is given it: the order in which tasks begin
    //! does not depend on how quickly the host schedules their threads.
    void expectTask(std::uint64_t rank);
    //! The task will not come after all (its thread could not be started)
    void unexpectTask(std::uint64_t rank);
    //! Start-up has settled: every task that was started has come to its queue (or is held
    //! there by holdTasks()), and no one has the turn. With nothing outstanding as well,
    //! the deployment is in the same state in every run.
    bool tasksSettled();
    //! Give up the turn however often this thread took it (a task that ends inside its
    //! last handler never comes back to give it up)
    void abandon();
    //! Something a contender waits for may have changed (a message was sent)
    void poke();
    //! Whether this thread has the turn
    bool hasTurn() const;
    //! The rank this thread last took the turn with (SIMULATION_RANK if it never has): the
    //! rank to wait with when it blocks somewhere other than at its queue
    std::uint64_t rank() const;

    // ---- Work handed to a thread ----
    //
    // Whoever wakes a waiting thread (a VxWorks semaphore given, a delay that is over) counts
    // a piece of work for it with begin(); the woken thread takes it over with hold(). The
    // thread holds it until it waits again (releaseHeld(): the shim's blocking calls and
    // the counting queue do that) or until it ends.

    //! This thread takes over one piece of work begun on its behalf. Only a task holds it
    //! (it comes back to wait, and gives it up there); for any other thread (start-up code
    //! on the main thread, a thread of the host) the piece ends at once.
    void hold();
    //! This thread is a task of flight software (Wsts_Os_Task, the shim's tasks)
    void setTaskThread();
    //! The priority this task was started with, and what no priority given reads as
    static constexpr std::uint64_t NO_PRIORITY = UINT64_MAX;
    void setTaskPriority(std::uint64_t priority);
    std::uint64_t taskPriority() const;
    //! End every piece this thread holds
    void releaseHeld();
    //! Pieces this thread holds
    std::uint64_t held() const;
    //! Whether this thread is a task of flight software
    bool taskThread() const;
    //! What this thread is called in reports: the task's name
    void setThreadName(const std::string& name);
    //! The counting queue: this thread took a message (+1), or is finished with one (-1)
    void handling(int change);

    // ---- Threads that wait ----
    //
    // A task that waits for a later moment of simulated time (Control::delay, a VxWorks
    // semaphore) in the middle of a handler has not finished its work, and nothing can be
    // done about it now: a tick that waited for it would never end. While it waits, its work
    // is parked: neither what it handles nor what waits on its queue is outstanding. Whoever
    // wakes it unparks it first.

    struct Parked {
        std::uint64_t scopes = 0;  //!< scopes the thread was in
        void* queues = nullptr;    //!< what the counting queue parked
    };
    //! Park this thread's work. Nothing for a thread that is not a task: a tick, or a
    //! delivery, is not put off.
    Parked park();
    //! From any thread: the work is outstanding again
    void unpark(Parked& parked);
    //! ... of the thread that called setHandlingList() with `list`
    using ParkQueues = void* (*)(void* list);
    using UnparkQueues = void (*)(void* queues);
    void setQueueParking(ParkQueues park, UnparkQueues unpark);
    //! The counting queue: what this thread handles is in `list` (null: no more, the thread ends)
    void setHandlingList(void* list);

    //! How often this thread has taken the turn over: 0 without it. A thread that gives the
    //! turn up to wait takes it back once; restoreTurn() makes that as often as it had it.
    std::uint32_t turnDepth();
    void restoreTurn(std::uint32_t depth);

    // ---- The watch on the turn ----
    //
    // A thread that has the turn and blocks in the host (a read of a device, a lock or a
    // semaphore another thread has to give) would keep every other thread, and the tick,
    // from ever running. A thread of the simulation looks at the one that has the turn, and
    // passes the turn on when it is blocked: it goes on outside the turn once the host lets
    // it, until it next waits for a message. What it does then is not in a fixed order.

    //! Held around a wait of the simulation's own that ends by itself (an answer of a bridge
    //! client, what a link brings), on a thread that may have the turn: it keeps it, however
    //! long the host takes, so that a slow host does not change the order of things.
    class OwnWait {
      public:
        OwnWait();
        ~OwnWait();
        OwnWait(const OwnWait&) = delete;
        OwnWait& operator=(const OwnWait&) = delete;
    };

    //! Whether the turn was taken away from this thread and it has not had it again
    bool outsideTurn() const;
    //! The threads the turn was taken away from, as "<task> (<times>), ...". Empty: none.
    std::string turnPassedOn();
    //! Where the threads are that keep work from being finished outside the turn, as
    //! "<task> is blocked in the host (<what>)"
    std::string blockedThreads();
    //! Wall-clock time a thread may keep the turn while others want it, blocked or not
    void setTurnLimit(std::chrono::milliseconds limit) { m_turnLimitMs.store(limit.count()); }
    //! Called every few milliseconds while flight code runs one at a time. `stalled`: work is
    //! outstanding, and for a while no thread has been able to go on with any of it.
    using Watcher = std::function<void(bool stalled)>;
    void setWatcher(Watcher watcher);

    // ---- Tasks that hang ----
    //
    // A task that never comes back from what it handles (a lock nobody gives, a loop without end)
    // keeps a tick from being finished for ever. Control may give it up (Control::giveUpHung): its
    // work is parked as that of a waiting task is, and what is sent to it waits on its queue. Should
    // it come back after all, its work counts again from the moment it does.

    struct Hung {
        const void* thread = nullptr;  //!< tells it from others while it is hung
        std::string name;
        std::string doing;             //!< "is blocked in the host (...)" or "is still running"
        bool running = false;          //!< it keeps the processor, rather than being blocked
        std::uint64_t priority = NO_PRIORITY;
    };
    //! Give up the tasks that keep work from being finished now: those outside the turn, and the one
    //! that has it. Not a thread of the simulation, nor a task in an OwnWait. Empty when there is none
    std::vector<Hung> giveUp();
    //! Told, on its own thread, when a task that was given up comes back
    using Returned = std::function<void(const void* thread)>;
    void setReturned(Returned returned);

    //! Back to the initial state (unit tests)
    void reset();

    //! Work done on a thread of the simulation for as long as this lives
    class Scope {
      public:
        Scope();
        ~Scope();
        Scope(const Scope&) = delete;
        Scope& operator=(const Scope&) = delete;

      private:
        bool m_entered;  //!< this scope took the turn (flight code runs one at a time)
    };

  private:
    Activity() = default;

    std::atomic<std::uint64_t> m_pending{0};
    std::atomic<std::uint64_t> m_total{0};
    std::atomic<bool> m_counting{false};
    std::mutex m_mutex;
    std::condition_variable m_quiet;
    std::uint32_t m_quietWaiters = 0;         //!< threads in waitQuiescent() (m_mutex)
    std::atomic<std::int64_t> m_quietAt{-1};  //!< the most work left that one of them waits for; -1: no one waits
    Reporter m_reporter;

    struct ThreadInfo;
    struct ThreadGuard;
    static ThreadInfo& info();
    void takeLocked();
    void passOnLocked(ThreadInfo& thread, const std::string& why);
    void rejoinLocked(ThreadInfo& thread);
    void watch();
    bool stalledLocked() const;
    void comeBack();

    struct Contender {
        std::uint64_t rank;
        const Ready* ready;  //!< null: ready as soon as the turn is free
        std::condition_variable wake;  //!< its own, so that it can be woken alone
        bool woken = false;            //!< woken and not come back yet
        Contender(std::uint64_t itsRank, const Ready* itsReady) : rank(itsRank), ready(itsReady) {}
    };
    //! Wake the contender the turn goes to now, if it is free (all, when no one runs in turn
    //! any more). Called wherever that may have changed
    void wakeNextLocked();
    //! Wait for the turn and take it. False when flight code is not run one at a time any more
    bool contendLocked(std::unique_lock<std::mutex>& lock, std::uint64_t rank, const Ready* ready);
    void releaseLocked();
    bool grantedLocked(const Contender* self);
    std::atomic<bool> m_exclusive{false};
    std::atomic<bool> m_holdTasks{false};
    std::mutex m_turnMutex;  //!< the turn: all below
    std::condition_variable m_steppedAgain;  //!< the watch rests while flight code is not run one at a time
    std::thread::id m_owner;
    std::uint32_t m_depth = 0;
    ThreadInfo* m_ownerInfo = nullptr;
    std::uint64_t m_turns = 0;             //!< turns taken: tells one from the next
    std::vector<ThreadInfo*> m_outside;    //!< threads the turn was taken away from
    std::map<std::string, std::uint64_t> m_passedOn;  //!< ... how often, by name
    bool m_watching = false;               //!< the watching thread has been started
    std::atomic<std::int64_t> m_turnLimitMs{5000};
    Watcher m_watcher;
    Returned m_returned;
    std::atomic<ParkQueues> m_parkQueues{nullptr};
    std::atomic<UnparkQueues> m_unparkQueues{nullptr};
    std::vector<Contender*> m_contenders;
    std::vector<std::uint64_t> m_expected;  //!< ranks of tasks started whose thread has not taken the turn yet
};

}  // namespace Wsts

#endif
