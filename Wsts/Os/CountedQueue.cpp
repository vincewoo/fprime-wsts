// ======================================================================
// \title  CountedQueue.cpp
// \brief  The F Prime generic priority queue, counting the messages that are outstanding
// ======================================================================
#include <Wsts/Os/CountedQueue.hpp>

#include <algorithm>
#include <map>
#include <mutex>
#include <string>
#include <vector>

#include <Wsts/Core/Activity.hpp>
#include <Wsts/Core/Control.hpp>
#include <Wsts/Core/Memory.hpp>

namespace Wsts {

namespace {

// The queues this thread has taken a message from and not come back to. An active
// component's task has its own queue here while a handler runs. A queued component is
// dispatched on its caller's thread, which may be inside a handler of its own: hence a
// list and not a flag. Changed only by the thread, and with the registry's mutex held, so that
// another thread may read it (a task that hangs: Activity::giveUp).
using Handling = std::vector<const CountedQueue*>;
struct HandlingList {
    Handling queues;
    HandlingList() { Activity::get().setHandlingList(&queues); }
    ~HandlingList() { Activity::get().setHandlingList(nullptr); }
};
Handling& handling() {
    thread_local HandlingList list;
    return list.queues;
}

// Every queue, beside the queues and not in them: a queue must fit the storage F Prime
// gives it.
//
// A queue is either waited on by a task of its own (an active component: BLOCKING
// receive) or polled by whoever dispatches it (a queued component: NONBLOCKING receive,
// typically from a rate group). A message waiting on a task's queue is work under way.
// A message waiting on a polled queue is not: nothing will touch it until the next
// dispatch, which is a later tick. It counts from the moment it is taken.
struct Entry {
    std::string name;
    std::int64_t waiting = 0;   // sent, not yet received
    std::int64_t most = 0;      // ... at the worst moment
    std::uint64_t depth = 0;
    std::int64_t handling = 0;  // received, handler not yet returned
    bool polled = false;
    bool announced = false;     // Control knows its task
    std::uint32_t parked = 0;   // its task waits for a later moment in the middle of a handler (Activity::park)
    std::uint64_t index = 0;    // in order of creation: the order tasks take their turn in
};
// Neither is ever destroyed: the queues are members of components with static storage,
// which are destroyed after anything created here on first use, and tasks may still be
// at their queues while the process exits
std::mutex& registryMutex() {
    static std::mutex* mutex = new std::mutex;
    return *mutex;
}
#define s_mutex registryMutex()
std::map<const CountedQueue*, Entry>& entries() {
    static std::map<const CountedQueue*, Entry>* all = new std::map<const CountedQueue*, Entry>;
    return *all;
}

std::string report() {
    std::lock_guard<std::mutex> lock(s_mutex);
    std::string text;
    for (const auto& item : entries()) {
        const Entry& entry = item.second;
        if (entry.parked > 0) {
            continue;
        }
        const std::int64_t outstanding = entry.handling + (entry.polled ? 0 : entry.waiting);
        if (outstanding > 0) {
            text += (text.empty() ? "" : ", ") + (entry.name.empty() ? "(unnamed)" : entry.name) + ": " +
                    std::to_string(outstanding);
        }
    }
    return text;
}

//! How full each queue has been, for the memory of a chip (Wsts/Core/Memory.hpp)
std::vector<Memory::QueueUse> queueUses() {
    std::lock_guard<std::mutex> lock(s_mutex);
    std::vector<Memory::QueueUse> uses;
    for (const auto& item : entries()) {
        Memory::QueueUse use;
        use.at = item.first;
        use.name = item.second.name;
        use.depth = item.second.depth;
        use.most = static_cast<std::uint64_t>(item.second.most);
        uses.push_back(use);
    }
    return uses;
}

// A task ends by returning from the handler of its exit message, without asking for
// another: when its thread goes, what it still held goes with it. (The count of that last
// message is left: the deployment is shutting down.)
struct TaskEnd {
    ~TaskEnd() { Activity::get().abandon(); }
};

bool finished(const CountedQueue* queue) {
    Handling& queues = handling();
    const auto it = std::find(queues.begin(), queues.end(), queue);
    if (it == queues.end()) {
        return false;
    }
    queues.erase(it);
    Activity::get().handling(-1);
    return true;
}

//! What counts of a queue whose task is not parked
std::uint64_t outstanding(const Entry& entry) {
    return static_cast<std::uint64_t>(entry.handling + (entry.polled ? 0 : entry.waiting));
}

// A thread waits for a later moment (Activity::park), or hangs: the messages it handles, and
// those that wait on its queues, are not outstanding until it goes on
void* parkQueues(void* list) {
    if (list == nullptr) {
        return nullptr;
    }
    std::lock_guard<std::mutex> lock(s_mutex);
    if (static_cast<Handling*>(list)->empty()) {
        return nullptr;
    }
    auto* queues = new Handling(*static_cast<Handling*>(list));
    for (const CountedQueue* queue : *queues) {
        Entry& entry = entries()[queue];
        if (entry.parked++ == 0) {
            for (std::uint64_t i = outstanding(entry); i > 0; i--) {
                Activity::get().end();
            }
        }
    }
    return queues;
}

void unparkQueues(void* parked) {
    auto* queues = static_cast<Handling*>(parked);
    {
        std::lock_guard<std::mutex> lock(s_mutex);
        for (const CountedQueue* queue : *queues) {
            const auto found = entries().find(queue);
            if (found != entries().end() && found->second.parked > 0 && --found->second.parked == 0) {
                for (std::uint64_t i = outstanding(found->second); i > 0; i--) {
                    Activity::get().begin();
                }
            }
        }
    }
    delete queues;
}

}  // namespace

CountedQueue::CountedQueue() {
    Activity::get().setCounting();
    Activity::get().setReporter(report);
    Memory::get().setQueues(queueUses);
    Activity::get().setQueueParking(parkQueues, unparkQueues);
}

CountedQueue::~CountedQueue() {
    std::lock_guard<std::mutex> lock(s_mutex);
    entries().erase(this);
}

Os::QueueInterface::Status CountedQueue::create(FwEnumStoreType id,
                                                const Fw::ConstStringBase& name,
                                                FwSizeType depth,
                                                FwSizeType messageSize) {
    {
        static std::uint64_t created = 0;
        std::lock_guard<std::mutex> lock(s_mutex);
        Entry& entry = entries()[this];
        entry.name = name.toChar();
        entry.depth = static_cast<std::uint64_t>(depth);
        entry.index = created++;
    }
    return Os::Generic::PriorityQueue::create(id, name, depth, messageSize);
}

Os::QueueInterface::Status CountedQueue::send(const U8* buffer,
                                              FwSizeType size,
                                              FwQueuePriorityType priority,
                                              BlockingType blockType) {
    // Counted before the message can be received: the receiver may finish it at once
    std::int64_t full = 0;
    {
        std::lock_guard<std::mutex> lock(s_mutex);
        Entry& entry = entries()[this];
        full = ++entry.waiting;
        if (!entry.polled && entry.parked == 0) {
            Activity::get().begin();
        }
    }
    Status status = Os::Generic::PriorityQueue::send(buffer, size, priority, BlockingType::NONBLOCKING);
    if (status == Os::QueueInterface::Status::FULL && blockType == BlockingType::BLOCKING) {
        // The sender waits for room, which only the receiver can make: while flight code
        // runs one at a time the sender lets go of the turn meanwhile
        const bool had = Activity::get().hasTurn();
        if (had) {
            Activity::get().leave();
        }
        status = Os::Generic::PriorityQueue::send(buffer, size, priority, BlockingType::BLOCKING);
        if (had) {
            (void)Activity::get().enter();
        }
    }
    if (status != Os::QueueInterface::Status::OP_OK) {
        // Full, or refused: nothing to handle
        std::lock_guard<std::mutex> lock(s_mutex);
        Entry& entry = entries()[this];
        entry.waiting--;
        if (!entry.polled && entry.parked == 0) {
            Activity::get().end();
        }
    } else {
        {
            std::lock_guard<std::mutex> lock(s_mutex);
            Entry& entry = entries()[this];
            entry.most = std::max(entry.most, full);
        }
        Activity::get().poke();  // a task that waits for its turn may have something to do now
    }
    return status;
}

Os::QueueInterface::Status CountedQueue::receive(U8* destination,
                                                 FwSizeType capacity,
                                                 BlockingType blockType,
                                                 FwSizeType& actualSize,
                                                 FwQueuePriorityType& priority) {
    std::uint64_t index = 0;
    (void)handling();  // before the registry's mutex: it tells Activity of itself, under the turn's
    {
        std::lock_guard<std::mutex> lock(s_mutex);
        Entry& entry = entries()[this];
        index = entry.index;
        if (finished(this)) {
            entry.handling--;
            if (entry.parked == 0) {
                Activity::get().end();
            }
        }
        if (blockType == BlockingType::NONBLOCKING && !entry.polled) {
            // First seen to be polled: what waits on it was counted as work under way
            entry.polled = true;
            for (std::int64_t i = 0; entry.parked == 0 && i < entry.waiting; i++) {
                Activity::get().end();
            }
        }
    }
    Status status = Os::QueueInterface::Status::EMPTY;
    bool received = false;
    if (blockType == BlockingType::BLOCKING) {
        thread_local TaskEnd taskEnd;
        (void)taskEnd;
        std::string task;
        {
            std::lock_guard<std::mutex> lock(s_mutex);
            Entry& entry = entries()[this];
            if (!entry.announced) {
                entry.announced = true;
                task = entry.name;
            }
        }
        if (!task.empty()) {
            Control::get().addTask(task);  // it can be slowed from now on
        }
        // What was handed to this task meanwhile (a VxWorks semaphore its handler took) is
        // finished too, now that it waits for its next message
        Activity::get().releaseHeld();
        // A task between two messages. While flight code runs one at a time (stepped time)
        // it gives up its turn and waits until there is a message and the turn is its own
        // again; tasks take their turns in the order their queues were created.
        const Activity::Ready ready = [this]() {
            std::lock_guard<std::mutex> lock(s_mutex);
            return entries()[this].waiting > 0;
        };
        while (!received && Activity::get().awaitTurn(Activity::TASK_RANK + index, ready)) {
            status = Os::Generic::PriorityQueue::receive(destination, capacity, BlockingType::NONBLOCKING, actualSize,
                                                         priority);
            if (status == Os::QueueInterface::Status::EMPTY) {
                continue;  // taken by someone else meanwhile: wait again (the turn is given up there)
            }
            received = true;
        }
    }
    if (!received) {
        status = Os::Generic::PriorityQueue::receive(destination, capacity, blockType, actualSize, priority);
    }
    if (status == Os::QueueInterface::Status::OP_OK) {
        std::lock_guard<std::mutex> lock(s_mutex);
        Entry& entry = entries()[this];
        entry.waiting--;
        entry.handling++;
        if (entry.polled && entry.parked == 0) {
            Activity::get().begin();  // a waiting message of a polled queue counts from here
        }
        Activity::get().handling(1);
        handling().push_back(this);  // outstanding until this thread asks for the next one
    } else if (received) {
        Activity::get().leave();  // nothing to handle after all (a message that does not fit)
    }
    if (blockType == BlockingType::BLOCKING && status == Os::QueueInterface::Status::OP_OK &&
        Control::get().tasksSlowed()) {
        std::string task;
        {
            std::lock_guard<std::mutex> lock(s_mutex);
            task = entries()[this].name;
        }
        Control::get().spendTaskTime(task);  // a slowed processor: the handler runs once it has got to it
    }
    return status;
}

}  // namespace Wsts
