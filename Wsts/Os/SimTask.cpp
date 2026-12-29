// ======================================================================
// \title  SimTask.cpp
// \brief  The Os::Task of a simulated deployment: a POSIX task that takes its turn
// ======================================================================
#include <Wsts/Os/SimTask.hpp>

#include <atomic>
#include <cstddef>
#include <cstdio>
#include <string>

#if defined(__linux__)
#include <sched.h>
#endif

#include <Drv/Ip/SocketComponentHelper.hpp>
#include <Os/Task.hpp>
#include <Wsts/Core/Activity.hpp>
#include <Wsts/Core/Control.hpp>

namespace Wsts {

namespace {

struct Started {
    Os::TaskInterface::taskRoutine routine;
    void* argument;
    std::string name;
    std::uint64_t order;  // among the tasks, as they were started
    std::uint64_t priority;
};

std::atomic<std::uint64_t> s_started{0};

// The routines of the framework's socket drivers (Drv.TcpClient, Drv.TcpServer, Drv.Udp). Their
// own threads block in the host (accept, recv) with nothing to do until bytes arrive from
// outside, so they cannot take the turn: a thread that blocks in a system call with the turn
// held keeps every other task, and the tick, from running. What they receive is outside input
// (docs/stepped-time.md): it reaches flight software through queues, which count it. The
// routines are protected members of the helper, reachable from a class derived from it.
struct SocketRoutines : Drv::SocketComponentHelper {
    static bool isSocketRoutine(Os::TaskInterface::taskRoutine routine) {
        return routine == &SocketComponentHelper::readTask || routine == &SocketComponentHelper::reconnectTask;
    }
};

void run(void* pointer) {
    Started* started = static_cast<Started*>(pointer);
    const Started task = *started;
    delete started;
    Activity::get().setTaskThread();
    Activity::get().setThreadName(task.name);
    Activity::get().setTaskPriority(task.priority);
    // While flight code runs one at a time: wait for this task's turn. It is given up when
    // the task first waits for a message, and at the latest when its routine returns.
    (void)Activity::get().enter(Activity::TASK_START_RANK + task.order);
    task.routine(task.argument);
    Activity::get().abandon();
}

}  // namespace

Os::TaskInterface::Status SimTask::start(const Arguments& requested) {
#if defined(__linux__)
    // Flight pins a task to a core of its target (which may have more cores than a workstation or a
    // container offers): the kernel refuses a thread whose only allowed core does not exist (EINVAL), and the task
    // would not start. Which core a thread runs on is not part of what is simulated, so the task is
    // started without the pin, and the first time it is said.
    if (requested.m_cpuAffinity != Os::Task::TASK_DEFAULT) {
        cpu_set_t allowed;
        CPU_ZERO(&allowed);
        const bool known = sched_getaffinity(0, sizeof(allowed), &allowed) == 0;
        if (known && (requested.m_cpuAffinity >= CPU_SETSIZE ||
                      !CPU_ISSET(static_cast<int>(requested.m_cpuAffinity), &allowed))) {
            static std::atomic<bool> s_said{false};
            if (!s_said.exchange(true)) {
                std::fprintf(stderr,
                             "[WSTS] task %s is pinned to cpu %zu, which this host does not offer to the process "
                             "(%d cpus): it, and any other task in that case, starts without the pin\n",
                             requested.m_name.toChar(), static_cast<std::size_t>(requested.m_cpuAffinity),
                             CPU_COUNT(&allowed));
            }
            const Arguments unpinned(requested.m_name, requested.m_routine, requested.m_routine_argument,
                                     requested.m_priority, requested.m_stackSize, Os::Task::TASK_DEFAULT,
                                     requested.m_identifier);
            return this->start(unpinned);
        }
    }
#endif
    const Arguments& arguments = requested;
    // Os::Task hands its delegate a wrapper object, which the POSIX task passes to the new
    // thread and which calls the routine the task was given. That routine is exchanged
    // here for one that takes the turn first. Anything else is started as it is.
    if (arguments.m_routine != Os::Task::TaskRoutineWrapper::run || arguments.m_routine_argument == nullptr) {
        return Os::Posix::Task::PosixTask::start(arguments);
    }
    auto* wrapper = static_cast<Os::Task::TaskRoutineWrapper*>(arguments.m_routine_argument);
    if (SocketRoutines::isSocketRoutine(wrapper->m_user_function)) {
        return Os::Posix::Task::PosixTask::start(arguments);  // outside the turn: see SocketRoutines
    }
    Started* started = new Started{wrapper->m_user_function, wrapper->m_user_argument, requested.m_name.toChar(),
                                   s_started.fetch_add(1),
                                   requested.m_priority == Os::Task::TASK_PRIORITY_DEFAULT
                                       ? Activity::NO_PRIORITY
                                       : static_cast<std::uint64_t>(requested.m_priority)};
    wrapper->m_user_function = run;
    wrapper->m_user_argument = started;
    // Known before its thread exists: the tasks begin in the order they were started,
    // however soon the host runs each thread
    const std::uint64_t rank = Activity::TASK_START_RANK + started->order;
    Activity::get().expectTask(rank);
    const Status status = Os::Posix::Task::PosixTask::start(arguments);
    if (status != Status::OP_OK) {
        Activity::get().unexpectTask(rank);
        wrapper->m_user_function = started->routine;
        wrapper->m_user_argument = started->argument;
        delete started;
    }
    return status;
}

Os::TaskInterface::Status SimTask::_delay(
    DelayParameter<decltype(&Os::TaskInterface::_delay)>::Type interval) {
    // Stepped time: a delay is simulated time, and the tick it ends in wakes the task
    if (Control::get().delay(static_cast<std::uint64_t>(interval.getSeconds()) * 1000000000ull +
                             static_cast<std::uint64_t>(interval.getUSeconds()) * 1000ull)) {
        return Status::OP_OK;
    }
    Activity& activity = Activity::get();
    // Where there is no stepper to wake it, the host's clock. Only where flight code runs one at a time, and only a thread that has the turn: in real
    // time, or for a thread that never took it, this is the POSIX delay as it was
    const bool hadTurn = activity.exclusive() && activity.hasTurn();
    const std::uint64_t rank = hadTurn ? activity.rank() : 0;
    if (hadTurn) {
        activity.abandon();  // however often this thread took it: it takes it back once
    }
    const Status status = Os::Posix::Task::PosixTask::_delay(interval);
    if (hadTurn) {
        (void)activity.enter(rank);
    }
    return status;
}

}  // namespace Wsts
