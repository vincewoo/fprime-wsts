// ======================================================================
// \title  Activity.cpp
// \brief  Count of the work flight software has been given and not yet finished
// ======================================================================
#include <Wsts/Core/Activity.hpp>

#include <algorithm>
#include <cstdio>
#include <cstdlib>

#if defined(__linux__)
#include <sys/syscall.h>
#include <unistd.h>
#endif

namespace Wsts {

namespace {
thread_local std::uint64_t t_rank = Activity::SIMULATION_RANK;  // rank this thread last took the turn with

constexpr std::chrono::milliseconds WATCH_PERIOD(4);
constexpr unsigned BLOCKED_LOOKS = 5;    // looks in a row that find a thread blocked in the same wait
constexpr unsigned BLOCKED_AGAIN = 2;    // ... for a thread that was found blocked before
constexpr unsigned STALLED_LOOKS = 25;   // ... that find nothing able to go on
constexpr std::int64_t AGAIN_LIMIT_MS = 100;  // the turn limit of a thread that has reached it before

//! What a thread is doing, as the kernel sees it
struct HostState {
    bool known = false;
    bool sleeping = false;       // waiting in the kernel, not running or ready to
    std::uint64_t waits = 0;     // how often it has waited: the same number is the same wait
    long call = -1;              // the system call it waits in; -1: not known
};

HostState hostState(long tid) {
    HostState state;
#if defined(__linux__)
    const std::string base = "/proc/self/task/" + std::to_string(tid) + "/";
    std::FILE* file = std::fopen((base + "status").c_str(), "r");
    if (file == nullptr) {
        return state;
    }
    char line[256];
    while (std::fgets(line, sizeof(line), file) != nullptr) {
        char letter = 0;
        unsigned long long count = 0;
        if (std::sscanf(line, "State: %c", &letter) == 1) {
            state.sleeping = letter == 'S';
            state.known = true;
        } else if (std::sscanf(line, "voluntary_ctxt_switches: %llu", &count) == 1) {
            state.waits = count;
        }
    }
    (void)std::fclose(file);
    if (state.sleeping) {
        file = std::fopen((base + "syscall").c_str(), "r");
        if (file != nullptr) {
            if (std::fgets(line, sizeof(line), file) != nullptr && line[0] >= '0' && line[0] <= '9') {
                state.call = std::strtol(line, nullptr, 10);
            }
            (void)std::fclose(file);
        }
    }
#else
    (void)tid;
#endif
    return state;
}

//! It waits for the clock alone, and comes back by itself
bool waitsForClock(long call) {
    bool is = false;
#if defined(SYS_nanosleep)
    is = is || call == SYS_nanosleep;
#endif
#if defined(SYS_clock_nanosleep)
    is = is || call == SYS_clock_nanosleep;
#endif
    (void)call;
    return is;
}

//! It waits for another thread (a lock, a semaphore, a condition variable)
bool waitsForThread(long call) {
#if defined(SYS_futex)
    return call == SYS_futex;
#else
    (void)call;
    return false;
#endif
}

std::string callName(long call) {
    if (call < 0) {
        return "a system call";
    }
    if (waitsForThread(call)) {
        return "a lock, semaphore or condition variable another thread has to give";
    }
    if (waitsForClock(call)) {
        return "a sleep";
    }
#if defined(SYS_read)
    if (call == SYS_read) {
        return "read";
    }
#endif
#if defined(SYS_recvfrom)
    if (call == SYS_recvfrom) {
        return "recv";
    }
#endif
#if defined(SYS_poll)
    if (call == SYS_poll) {
        return "poll";
    }
#endif
#if defined(SYS_ppoll)
    if (call == SYS_ppoll) {
        return "poll";
    }
#endif
#if defined(SYS_select)
    if (call == SYS_select) {
        return "select";
    }
#endif
#if defined(SYS_pselect6)
    if (call == SYS_pselect6) {
        return "select";
    }
#endif
    return "system call " + std::to_string(call);
}

std::string whatItDoes(const HostState& state) {
    return state.known && !state.sleeping ? "is still running" : "is blocked in the host (" + callName(state.call) + ")";
}
}  // namespace

// What the watch on the turn needs to know of a thread. Changed by the thread itself, except
// where the lock of the turn is named
struct Activity::ThreadInfo {
    std::string name;                        // set before the thread first takes the turn
    long tid = 0;
    bool task = false;                       // a task of flight software, which holds what it is handed
    std::uint64_t priority = NO_PRIORITY;    // the task's, as flight software gave it
    std::atomic<std::uint64_t> held{0};      // pieces handed to it (hold()); the watch may end them
    std::atomic<std::uint64_t> scopes{0};    // scopes it is in
    std::atomic<std::uint64_t> handling{0};  // messages it handles
    std::atomic<std::uint32_t> ownWaits{0};  // waits of the simulation's own it is in (OwnWait)
    std::atomic<bool> outside{false};        // the turn was taken away from it (lock of the turn)
    bool blockedBefore = false;              // ... at some time, because it blocked (lock of the turn)
    bool keptBefore = false;                 // ... because it kept it too long (lock of the turn)
    void* handlingList = nullptr;            // the counting queue's (lock of the turn)
    std::atomic<bool> hung{false};           // given up (lock of the turn)
    Parked parked;                           // ... with this work (lock of the turn)

    bool working() const { return scopes.load() > 0 || handling.load() > 0; }
};

// A thread that ends while it holds work gives it up, and is no longer looked at
struct Activity::ThreadGuard {
    ThreadInfo* info = nullptr;
    ~ThreadGuard();
};

namespace {
thread_local void* t_info = nullptr;  // plain: destructors of other thread-local objects may still ask
}

Activity::ThreadInfo& Activity::info() {
    if (t_info == nullptr) {
        thread_local ThreadGuard guard;
        ThreadInfo* created = new ThreadInfo;
#if defined(__linux__)
        created->tid = static_cast<long>(::syscall(SYS_gettid));
#endif
        guard.info = created;
        t_info = created;
    }
    return *static_cast<ThreadInfo*>(t_info);
}

Activity::ThreadGuard::~ThreadGuard() {
    if (info == nullptr) {
        return;
    }
    Activity& activity = Activity::get();
    activity.comeBack();
    activity.releaseHeld();
    {
        std::lock_guard<std::mutex> lock(activity.m_turnMutex);
        activity.rejoinLocked(*info);
        if (activity.m_ownerInfo == info) {
            activity.m_ownerInfo = nullptr;  // it ends with the turn: abandon() gives that up
        }
    }
    t_info = nullptr;
    delete info;
}

std::uint64_t Activity::rank() const {
    return t_rank;
}

void Activity::hold() {
    ThreadInfo& self = info();
    if (self.task) {
        self.held++;
    } else {
        this->end();
    }
}

void Activity::setTaskThread() {
    info().task = true;
}

void Activity::setTaskPriority(std::uint64_t priority) {
    info().priority = priority;
}

std::uint64_t Activity::taskPriority() const {
    return info().priority;
}

void Activity::releaseHeld() {
    this->comeBack();
    for (std::uint64_t held = info().held.exchange(0); held > 0; held--) {
        this->end();
    }
}

std::uint64_t Activity::held() const {
    return info().held.load();
}

bool Activity::taskThread() const {
    return info().task;
}

void Activity::setThreadName(const std::string& name) {
    ThreadInfo& self = info();
    std::lock_guard<std::mutex> lock(m_turnMutex);
    self.name = name;
}

void Activity::setHandlingList(void* list) {
    ThreadInfo& self = info();
    std::lock_guard<std::mutex> lock(m_turnMutex);
    self.handlingList = list;
}

void Activity::handling(int change) {
    if (change > 0) {
        info().handling++;
    } else {
        info().handling--;
    }
}

Activity::Parked Activity::park() {
    this->comeBack();
    Parked parked;
    ThreadInfo& self = info();
    if (!self.task) {
        return parked;
    }
    const ParkQueues queues = m_parkQueues.load();
    if (queues != nullptr) {
        parked.queues = queues(self.handlingList);
    }
    parked.scopes = self.scopes.load();
    for (std::uint64_t i = 0; i < parked.scopes; i++) {
        this->end();
    }
    return parked;
}

void Activity::unpark(Parked& parked) {
    for (; parked.scopes > 0; parked.scopes--) {
        this->begin();
    }
    const UnparkQueues queues = m_unparkQueues.load();
    if (parked.queues != nullptr && queues != nullptr) {
        queues(parked.queues);
        parked.queues = nullptr;
    }
}

void Activity::setQueueParking(ParkQueues park, UnparkQueues unpark) {
    m_unparkQueues.store(unpark);
    m_parkQueues.store(park);
}

Activity& Activity::get() {
    // Never destroyed: queues and threads report to it until the process is gone
    static Activity* instance = new Activity;
    return *instance;
}

void Activity::begin() {
    m_total++;
    m_pending++;
}

void Activity::end() {
    std::uint64_t now = m_pending.load();
    // Never below zero: work begun before a reset may end after it
    while (now > 0 && !m_pending.compare_exchange_weak(now, now - 1)) {
    }
    // Only when someone waits for this few (waitQuiescent): most ends have no one to tell. A
    // waiter says what it waits for before it looks at the count, and here the count changes
    // before that is read: one of the two sees the other
    const std::uint64_t left = now > 0 ? now - 1 : 0;
    if (static_cast<std::int64_t>(left) <= m_quietAt.load()) {
        // Taken so that a waiter cannot miss the notification between its check and its wait
        std::lock_guard<std::mutex> lock(m_mutex);
        m_quiet.notify_all();
    }
}

std::uint64_t Activity::pendingElsewhere() const {
    const std::uint64_t pending = m_pending.load();
    const std::uint64_t own = info().scopes.load();
    return pending > own ? pending - own : 0;
}

bool Activity::waitQuiescent(std::chrono::milliseconds timeout) {
    // This thread's own scopes end only after it has come back: they are not waited for
    const std::uint64_t own = info().scopes.load();
    std::unique_lock<std::mutex> lock(m_mutex);
    m_quietWaiters++;
    m_quietAt.store(std::max(m_quietAt.load(), static_cast<std::int64_t>(own)));
    const bool quiet = m_quiet.wait_for(lock, timeout, [this, own]() { return m_pending.load() <= own; });
    if (--m_quietWaiters == 0) {
        m_quietAt.store(-1);
    }
    return quiet;
}

void Activity::setReporter(Reporter reporter) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_reporter = std::move(reporter);
}

std::string Activity::holders() {
    Reporter reporter;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        reporter = m_reporter;
    }
    return reporter ? reporter() : std::string();
}

// ----------------------------------------------------------------------
// One at a time
// ----------------------------------------------------------------------

void Activity::setExclusive(bool exclusive) {
    {
        std::lock_guard<std::mutex> lock(m_turnMutex);
        m_exclusive.store(exclusive);
        if (exclusive && !m_watching) {
            m_watching = true;  // for the rest of the process: it rests while this is off
            std::thread([this]() { this->watch(); }).detach();
        }
        this->wakeNextLocked();
    }
    m_steppedAgain.notify_all();
}

void Activity::holdTasks(bool hold) {
    {
        std::lock_guard<std::mutex> lock(m_turnMutex);
        m_holdTasks.store(hold);
        this->wakeNextLocked();
    }
}

void Activity::expectTask(std::uint64_t rank) {
    std::lock_guard<std::mutex> lock(m_turnMutex);
    m_expected.push_back(rank);
}

void Activity::unexpectTask(std::uint64_t rank) {
    std::lock_guard<std::mutex> lock(m_turnMutex);
    const auto found = std::find(m_expected.begin(), m_expected.end(), rank);
    if (found != m_expected.end()) {
        m_expected.erase(found);
    }
    this->wakeNextLocked();
}

bool Activity::tasksSettled() {
    std::lock_guard<std::mutex> lock(m_turnMutex);
    if (m_holdTasks.load()) {
        return m_depth == 0;  // no task can run while start-up holds them
    }
    if (!m_expected.empty() || m_depth != 0) {
        return false;
    }
    for (const Contender* other : m_contenders) {
        // One that waits for something (a delay in its routine, before it ever came to a
        // queue) has begun, whatever its rank
        if (other->ready == nullptr && other->rank >= TASK_START_RANK && other->rank < TASK_RANK) {
            return false;  // a task that has not begun yet
        }
    }
    return true;
}

bool Activity::hasTurn() const {
    Activity* self = const_cast<Activity*>(this);
    std::lock_guard<std::mutex> lock(self->m_turnMutex);
    return m_depth > 0 && m_owner == std::this_thread::get_id();
}

void Activity::poke() {
    if (m_exclusive.load()) {
        // The lock is taken so that a contender cannot miss it between its check and its wait
        std::lock_guard<std::mutex> lock(m_turnMutex);
        this->wakeNextLocked();
    }
}

void Activity::releaseLocked() {
    if (m_depth > 0 && m_owner == std::this_thread::get_id() && --m_depth == 0) {
        m_owner = std::thread::id();
        m_ownerInfo = nullptr;
    }
}

bool Activity::grantedLocked(const Contender* self) {
    // The turn is free and this contender is the first of those that are ready
    if (m_depth != 0) {
        return false;
    }
    if (self->rank >= TASK_START_RANK && m_holdTasks.load()) {
        return false;  // start-up is not over
    }
    for (const std::uint64_t expected : m_expected) {
        if (expected < self->rank) {
            return false;  // a task started before this one has not come yet
        }
    }
    if (self->ready != nullptr && !(*self->ready)()) {
        return false;
    }
    for (const Contender* other : m_contenders) {
        if (other != self && other->rank < self->rank && (other->ready == nullptr || (*other->ready)())) {
            return false;
        }
    }
    return true;
}

void Activity::wakeNextLocked() {
    // Only the contender that will be given the turn is woken. Waking them all, for each to
    // find out whether it is the one, costs a deployment with N tasks N wake-ups per message
    if (!m_exclusive.load()) {
        for (Contender* contender : m_contenders) {
            contender->wake.notify_one();  // no one runs in turn any more: all go on
        }
        return;
    }
    if (m_depth != 0) {
        return;  // whoever has the turn gives it up, and looks then
    }
    Contender* next = nullptr;
    for (Contender* contender : m_contenders) {
        if ((next == nullptr || contender->rank < next->rank) &&
            (contender->ready == nullptr || (*contender->ready)())) {
            next = contender;
        }
    }
    if (next != nullptr && !next->woken && this->grantedLocked(next)) {
        next->woken = true;
        next->wake.notify_one();
    }
}

bool Activity::contendLocked(std::unique_lock<std::mutex>& lock, std::uint64_t rank, const Ready* ready) {
    Contender self(rank, ready);
    m_contenders.push_back(&self);
    while (m_exclusive.load() && !this->grantedLocked(&self)) {
        // Another may be the next: this one came with the turn free, or was woken and is not
        // the first any more
        this->wakeNextLocked();
        // Unless that is this one after all: what it waits for may come between the two looks
        // (a sender does not hold this lock), and it cannot be woken before it sleeps
        while (!self.woken && m_exclusive.load()) {
            self.wake.wait(lock);
        }
        self.woken = false;
    }
    m_contenders.erase(std::find(m_contenders.begin(), m_contenders.end(), &self));
    if (!m_exclusive.load()) {
        return false;
    }
    this->takeLocked();
    t_rank = rank;
    return true;
}

bool Activity::enter(std::uint64_t rank) {
    this->comeBack();
    const bool starting = rank >= TASK_START_RANK && rank < TASK_RANK;
    if (starting) {
        t_rank = rank;  // also when it does not take the turn: the mode may change while it runs
    }
    if (!m_exclusive.load() && !starting) {
        return false;
    }
    std::unique_lock<std::mutex> lock(m_turnMutex);
    if (starting) {
        // The task's thread has come: from here it is a contender like any other, in the
        // same step, so that no one of a higher rank slips in between
        const auto found = std::find(m_expected.begin(), m_expected.end(), rank);
        if (found != m_expected.end()) {
            m_expected.erase(found);
        }
        if (!m_exclusive.load()) {
            return false;
        }
    }
    if (m_depth > 0 && m_owner == std::this_thread::get_id()) {
        m_depth++;
        return true;
    }
    return this->contendLocked(lock, rank, nullptr);
}

void Activity::leave() {
    std::lock_guard<std::mutex> lock(m_turnMutex);
    this->releaseLocked();
    this->wakeNextLocked();
}

void Activity::abandon() {
    std::lock_guard<std::mutex> lock(m_turnMutex);
    if (m_depth > 0 && m_owner == std::this_thread::get_id()) {
        m_depth = 0;
        m_owner = std::thread::id();
        m_ownerInfo = nullptr;
    }
    this->wakeNextLocked();
}

bool Activity::awaitTurn(std::uint64_t rank, const Ready& ready) {
    this->comeBack();
    std::unique_lock<std::mutex> lock(m_turnMutex);
    // Whatever this thread held, from the message it has just finished, is given up here,
    // in the same step in which it queues for the next one
    if (m_depth > 0 && m_owner == std::this_thread::get_id()) {
        m_depth = 0;
        m_owner = std::thread::id();
        m_ownerInfo = nullptr;
    }
    if (!m_exclusive.load()) {
        return false;
    }
    return this->contendLocked(lock, rank, &ready);
}

// ----------------------------------------------------------------------
// The watch on the turn
// ----------------------------------------------------------------------

void Activity::takeLocked() {
    m_owner = std::this_thread::get_id();
    m_ownerInfo = &info();
    m_depth = 1;
    m_turns++;
    this->rejoinLocked(*m_ownerInfo);
}

void Activity::rejoinLocked(ThreadInfo& thread) {
    if (thread.outside.exchange(false)) {
        m_outside.erase(std::remove(m_outside.begin(), m_outside.end(), &thread), m_outside.end());
    }
}

void Activity::passOnLocked(ThreadInfo& thread, const std::string& why) {
    m_owner = std::thread::id();
    m_ownerInfo = nullptr;
    m_depth = 0;
    thread.outside.store(true);
    m_outside.push_back(&thread);
    const std::string name = thread.name.empty() ? "a thread of the simulation" : thread.name;
    if (++m_passedOn[name] == 1) {
        std::fprintf(stderr, "[WSTS] stepped time: %s %s, and the turn goes on without it. What it does until it "
                             "next waits for a message is not in a fixed order: two runs may differ\n",
                     name.c_str(), why.c_str());
    }
}

bool Activity::outsideTurn() const {
    return info().outside.load();
}

std::string Activity::turnPassedOn() {
    std::lock_guard<std::mutex> lock(m_turnMutex);
    std::string text;
    for (const auto& entry : m_passedOn) {
        text += (text.empty() ? "" : ", ") + entry.first + " (" + std::to_string(entry.second) + ")";
    }
    return text;
}

std::string Activity::blockedThreads() {
    std::lock_guard<std::mutex> lock(m_turnMutex);
    std::string text;
    for (const ThreadInfo* thread : m_outside) {
        if (!thread->working() || thread->hung.load()) {
            continue;  // a loop of its own, or given up: no tick waits for it
        }
        text += (text.empty() ? "" : ", ") + (thread->name.empty() ? "a thread of the simulation" : thread->name) +
                " " + whatItDoes(hostState(thread->tid));
    }
    if (m_ownerInfo != nullptr && m_ownerInfo != t_info) {
        text += (text.empty() ? "" : ", ") +
                (m_ownerInfo->name.empty() ? "a thread of the simulation" : m_ownerInfo->name) + " has the turn";
    }
    return text;
}

std::uint32_t Activity::turnDepth() {
    std::lock_guard<std::mutex> lock(m_turnMutex);
    return m_depth > 0 && m_owner == std::this_thread::get_id() ? m_depth : 0;
}

void Activity::restoreTurn(std::uint32_t depth) {
    std::lock_guard<std::mutex> lock(m_turnMutex);
    if (depth > 0 && m_depth > 0 && m_owner == std::this_thread::get_id()) {
        m_depth = depth;
    }
}

void Activity::setWatcher(Watcher watcher) {
    std::lock_guard<std::mutex> lock(m_turnMutex);
    m_watcher = std::move(watcher);
}

bool Activity::stalledLocked() const {
    if (m_pending.load() == 0 || m_depth != 0 || m_holdTasks.load() || !m_expected.empty()) {
        return false;
    }
    for (const Contender* contender : m_contenders) {
        if (contender->ready == nullptr || (*contender->ready)()) {
            return false;
        }
    }
    for (const ThreadInfo* thread : m_outside) {
        if (thread->working() && !thread->hung.load()) {
            const HostState state = hostState(thread->tid);
            if (!state.sleeping || (state.call >= 0 && !waitsForThread(state.call))) {
                return false;  // it runs, or it waits for the host and will come back
            }
        }
    }
    return true;
}

// ----------------------------------------------------------------------
// Tasks that hang
// ----------------------------------------------------------------------

std::vector<Activity::Hung> Activity::giveUp() {
    std::vector<Hung> given;
    std::uint64_t ended = 0;
    {
        std::lock_guard<std::mutex> lock(m_turnMutex);
        const auto hangs = [](const ThreadInfo& thread) {
            return thread.task && !thread.hung.load() && thread.working() && thread.ownWaits.load() == 0;
        };
        if (m_ownerInfo != nullptr && m_ownerInfo != t_info && hangs(*m_ownerInfo)) {
            this->passOnLocked(*m_ownerInfo, "does not come back from what it handles");
        }
        const ParkQueues queues = m_parkQueues.load();
        for (ThreadInfo* thread : m_outside) {
            if (!hangs(*thread)) {
                continue;
            }
            const HostState state = hostState(thread->tid);
            Hung hung;
            hung.thread = thread;
            hung.name = thread->name.empty() ? "a task" : thread->name;
            hung.doing = whatItDoes(state);
            hung.running = state.known && !state.sleeping;
            hung.priority = thread->priority;
            given.push_back(hung);
            thread->hung.store(true);
            thread->parked.scopes = thread->scopes.load();
            thread->parked.queues =
                queues != nullptr && thread->handlingList != nullptr ? queues(thread->handlingList) : nullptr;
            // What it was handed (a semaphore) is over for good: it is not handed it again
            ended += thread->parked.scopes + thread->held.exchange(0);
        }
        this->wakeNextLocked();
    }
    for (; ended > 0; ended--) {
        this->end();
    }
    return given;
}

void Activity::comeBack() {
    if (t_info == nullptr || !info().hung.load()) {
        return;
    }
    ThreadInfo& self = info();
    Parked parked;
    Returned returned;
    {
        std::lock_guard<std::mutex> lock(m_turnMutex);
        if (!self.hung.exchange(false)) {
            return;
        }
        std::swap(parked, self.parked);
        returned = m_returned;
    }
    this->unpark(parked);
    if (returned) {
        returned(&self);
    }
}

void Activity::setReturned(Returned returned) {
    std::lock_guard<std::mutex> lock(m_turnMutex);
    m_returned = std::move(returned);
}

void Activity::watch() {
    std::uint64_t turn = 0;    // the turn looked at last
    std::uint64_t waits = 0;   // ... and the wait its thread was found in
    unsigned blocked = 0;      // looks in a row that found it there
    unsigned stalled = 0;
    std::uint64_t total = 0;
    auto since = std::chrono::steady_clock::now();  // when this turn was first seen
    std::unique_lock<std::mutex> lock(m_turnMutex);
    for (;;) {
        if (!m_exclusive.load()) {
            turn = 0;
            blocked = stalled = 0;
            m_steppedAgain.wait(lock, [this]() { return m_exclusive.load(); });
        }
        lock.unlock();
        std::this_thread::sleep_for(WATCH_PERIOD);
        lock.lock();
        if (!m_exclusive.load()) {
            continue;
        }
        const auto now = std::chrono::steady_clock::now();
        if (m_depth == 0 || m_ownerInfo == nullptr) {
            blocked = 0;
            turn = 0;
        } else if (m_turns != turn) {
            turn = m_turns;
            blocked = 0;
            since = now;
        } else {
            // The same turn as at the last look. The kernel is asked with the lock released:
            // the thread may give the turn up meanwhile, and is then left alone
            const long tid = m_ownerInfo->tid;
            lock.unlock();
            const HostState state = hostState(tid);
            lock.lock();
            if (m_turns == turn && m_ownerInfo != nullptr && m_ownerInfo->ownWaits.load() > 0) {
                blocked = 0;
                since = now;
            } else if (m_turns == turn && m_depth != 0 && m_ownerInfo != nullptr) {
                ThreadInfo& owner = *m_ownerInfo;
                // A sleep in the middle of work ends by itself, and what comes after it is in
                // order: it keeps the turn (a task's own sleep is simulated time, Control::delay)
                const bool counts = state.sleeping && !(waitsForClock(state.call) && (owner.working() || !owner.task));
                blocked = counts ? (blocked > 0 && state.waits == waits ? blocked + 1 : 1) : 0;
                waits = state.waits;
                const std::int64_t kept = std::chrono::duration_cast<std::chrono::milliseconds>(now - since).count();
                const std::int64_t limit = m_turnLimitMs.load();
                std::string why;
                if (blocked >= (owner.blockedBefore ? BLOCKED_AGAIN : BLOCKED_LOOKS)) {
                    owner.blockedBefore = true;
                    why = "is blocked in the host (" + callName(state.call) + ")";
                } else if (!m_contenders.empty() && kept >= (owner.keptBefore ? std::min(limit, AGAIN_LIMIT_MS) : limit)) {
                    owner.keptBefore = true;
                    why = "has run for " + std::to_string(kept) + " ms without waiting for a message";
                }
                if (!why.empty()) {
                    this->passOnLocked(owner, why);
                    // A task in a loop of its own has nothing a tick has to wait for
                    const std::uint64_t held = owner.working() ? 0 : owner.held.exchange(0);
                    blocked = 0;
                    turn = 0;
                    this->wakeNextLocked();
                    lock.unlock();
                    for (std::uint64_t i = 0; i < held; i++) {
                        this->end();
                    }
                    lock.lock();
                }
            }
        }
        const bool same = m_total.load() == total;
        total = m_total.load();
        stalled = (this->stalledLocked() && same) ? stalled + 1 : 0;
        const bool report = stalled >= STALLED_LOOKS;
        if (report) {
            stalled = 0;
        }
        const Watcher watcher = m_watcher;
        lock.unlock();
        if (watcher) {
            watcher(report);
        }
        lock.lock();
    }
}

void Activity::reset() {
    {
        std::lock_guard<std::mutex> lock(m_turnMutex);
        m_exclusive.store(false);
        m_holdTasks.store(false);
        m_expected.clear();
        m_owner = std::thread::id();
        m_ownerInfo = nullptr;
        m_depth = 0;
        for (ThreadInfo* thread : m_outside) {
            thread->outside.store(false);
            thread->hung.store(false);
        }
        m_outside.clear();
        m_passedOn.clear();
        m_turnLimitMs.store(5000);
        this->wakeNextLocked();
    }
    m_pending.store(0);
    m_total.store(0);
    m_counting.store(false);
    std::lock_guard<std::mutex> lock(m_mutex);
    m_quiet.notify_all();
}

Activity::OwnWait::OwnWait() {
    info().ownWaits++;
}

Activity::OwnWait::~OwnWait() {
    info().ownWaits--;
}

Activity::Scope::Scope() : m_entered(false) {
    info().scopes++;
    Activity::get().begin();  // outstanding from here, also while it waits for the turn
    m_entered = Activity::get().enter();
}

Activity::Scope::~Scope() {
    Activity::get().comeBack();
    if (m_entered) {
        Activity::get().leave();
    }
    Activity::get().end();
    info().scopes--;
}

}  // namespace Wsts
