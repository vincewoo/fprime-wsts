// ======================================================================
// \title  MainLoop.cpp
// \brief  The main loop of flight software that runs without an operating system
// ======================================================================
#include <Wsts/Core/MainLoop.hpp>

#include <csignal>
#include <cstring>
#include <thread>
#include <utility>

#include <Wsts/Core/Control.hpp>
#include <Wsts/Core/Memory.hpp>
#include <Wsts/Core/Processor.hpp>

namespace Wsts {

namespace {

std::atomic<bool> s_ended{false};

extern "C" void wstsRunEnded(int) {
    s_ended.store(true);
}

}  // namespace

MainLoop& MainLoop::get() {
    static MainLoop* loop = new MainLoop();  // never destroyed: the process may end in the middle of a tick
    return *loop;
}

void MainLoop::endOnSignals() {
    for (const int signal : {SIGINT, SIGTERM}) {
        struct sigaction current;
        if (::sigaction(signal, nullptr, &current) != 0 || (current.sa_flags & SA_SIGINFO) != 0 ||
            current.sa_handler != SIG_DFL) {
            continue;  // flight software has a handler: it keeps it
        }
        struct sigaction ours;
        std::memset(&ours, 0, sizeof(ours));
        ours.sa_handler = wstsRunEnded;
        ours.sa_flags = SA_RESTART;
        (void)::sigemptyset(&ours.sa_mask);
        (void)::sigaction(signal, &ours, nullptr);
    }
}

constexpr const char* MainLoop::TASK;

bool MainLoop::ended() {
    return s_ended.load();
}

void MainLoop::start(std::uint64_t periodNs, Work interrupt) {
    m_periodNs = periodNs;
    m_interrupt = std::move(interrupt);
    m_next = std::chrono::steady_clock::now();
    Control::get().setTickPeriod(periodNs);
    Control::get().addTask(TASK);
    endOnSignals();
    {
        // Topology code goes on after this, up to the loop's first wait
        std::lock_guard<std::mutex> lock(m_flightMutex);
        m_inFlight = true;
    }
    m_active.store(true);
    Processor::get().begin(0);
}

bool MainLoop::post(Work work) {
    if (!m_active.load()) {
        return false;
    }
    std::lock_guard<std::mutex> lock(m_mutex);
    m_posted.push_back(std::move(work));
    return true;
}

MainLoop::Aside::Aside() {
    MainLoop& loop = MainLoop::get();
    if (!loop.active() || Control::get().stepped()) {
        return;
    }
    std::unique_lock<std::mutex> lock(loop.m_flightMutex);
    loop.m_flightFree.wait(lock, [&loop]() { return !loop.m_inFlight; });
    loop.m_inFlight = true;
    m_held = true;
}

MainLoop::Aside::~Aside() {
    if (!m_held) {
        return;
    }
    MainLoop& loop = MainLoop::get();
    {
        std::lock_guard<std::mutex> lock(loop.m_flightMutex);
        loop.m_inFlight = false;
    }
    loop.m_flightFree.notify_all();
}

void MainLoop::wait() {
    m_slept = true;
    this->take(false);
}

void MainLoop::polled(unsigned limit) {
    if (m_slept) {
        return;
    }
    Processor::get().idle();
    if (++m_idle >= limit) {
        m_idle = 0;
        this->take(true);
    }
}

void MainLoop::take(bool polled) {
    if (!m_active.load()) {
        // No timer runs: on the target too nothing would wake the loop up
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
        return;
    }
    std::vector<Work> posted;
    Processor& processor = Processor::get();
    const std::uint64_t slowedNs = Bus::get().tasksSlowed() ? Bus::get().slowTask(TASK) * 1000ull : 0;
    std::uint64_t atNs = processor.endPass(slowedNs, polled);
    for (;;) {
        // The pass ended `atNs` after its tick. When the next tick came before, it did not have to wait for one
        this->sleep(posted);
        atNs = (atNs > m_periodNs) ? atNs - m_periodNs : 0;
        processor.begin(atNs);
        if (atNs < m_periodNs) {
            break;
        }
        // Nor for this one, which found the loop at work and another tick waiting: only the interrupt handler sees it
        processor.lostTick();
        if (m_interrupt) {
            m_interrupt();
        }
        atNs = processor.endPass(0, false);
    }
    for (const Work& work : posted) {
        work();
    }
    if (m_interrupt) {
        m_interrupt();
    }
}

void MainLoop::sleep(std::vector<Work>& posted) {
    Control& control = Control::get();
    const Memory::Outside outside;  // what this takes from the heap is not flight software's
    if (m_tick) {
        m_tick.reset();
        control.finishTick();
    }
    {
        std::lock_guard<std::mutex> lock(m_flightMutex);
        m_inFlight = false;
    }
    m_flightFree.notify_all();
    static const std::atomic<bool> never{false};
    for (;;) {
        if (ended()) {
            control.endProcess();  // between two ticks
        }
        if (control.awaitTick(m_periodNs / 1000u, m_next, never)) {
            break;
        }
        control.onIdle();
    }
    {
        std::unique_lock<std::mutex> lock(m_flightMutex);
        m_flightFree.wait(lock, [this]() { return !m_inFlight; });
        m_inFlight = true;
    }
    m_tick.reset(new Activity::Scope());
    control.onTick();
    std::lock_guard<std::mutex> lock(m_mutex);
    // After what earlier ticks have brought, when the loop did not get to it
    for (Work& work : m_posted) {
        posted.push_back(std::move(work));
    }
    m_posted.clear();
}

}  // namespace Wsts
