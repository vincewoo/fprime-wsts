// ======================================================================
// \title  SimTick.cpp
// \brief  Simulation tick source
// ======================================================================
#include <Wsts/Svc/SimTick/SimTick.hpp>

#include <algorithm>
#include <chrono>
#include <csignal>
#include <cstdlib>
#include <cstring>

#include <Os/RawTime.hpp>
#include <Wsts/Core/Activity.hpp>
#include <Wsts/Core/Control.hpp>

namespace Wsts {

namespace {

//! Set by a signal that ends the run, where flight software's main() has no handler of its own
std::atomic<bool> s_interrupted{false};

extern "C" void wstsTickInterrupted(int) {
    s_interrupted.store(true);
}

//! A program for a microcontroller ends when the power does: its main() handles no signal, and
//! never leaves its loop. One that has a handler keeps it
void endOnSignal(int signal) {
    struct sigaction current;
    if (::sigaction(signal, nullptr, &current) != 0 || (current.sa_flags & SA_SIGINFO) != 0 ||
        current.sa_handler != SIG_DFL) {
        return;
    }
    struct sigaction ours;
    std::memset(&ours, 0, sizeof(ours));
    ours.sa_handler = wstsTickInterrupted;
    ours.sa_flags = SA_RESTART;
    (void)::sigemptyset(&ours.sa_mask);
    (void)::sigaction(signal, &ours, nullptr);
}

}  // namespace

SimTick::SimTick(const char* compName)
    : SimTickComponentBase(compName), m_threaded(false), m_tickHz(60), m_quit(true), m_intervalUs(1000) {
    // Registered at construction so the runtime knows not to start its fallback ticker
    Control::get().registerTickSource();
}

SimTick::~SimTick() {
    this->quit();
}

void SimTick::wstsBind(const char* endpoint, const char* options) {
    (void)endpoint;
    m_threaded = (std::strstr(options, "mode=thread") != nullptr);
    const char* hz = std::strstr(options, "tick_hz=");
    if (hz != nullptr) {
        const long value = std::strtol(hz + 8, nullptr, 0);
        if (value > 0) {
            m_tickHz = static_cast<FwSizeType>(value);
        }
    }
}

void SimTick::startTimer(const Fw::TimeInterval& interval) {
    this->begin(static_cast<U64>(interval.getSeconds()) * 1000000u + interval.getUSeconds());
}

void SimTick::startTimer(FwSizeType microseconds) {
    this->begin(microseconds);
}

void SimTick::begin(U64 microseconds) {
    m_quit.store(false);
    // Cycle sources with their own rate are fed from the simulated time of each tick
    Control::get().setTickPeriod(microseconds * 1000u);
    if (m_threaded) {
        if (!m_thread.joinable()) {
            m_thread = std::thread([this, microseconds]() { this->loop(microseconds); });
        }
    } else {
        this->loop(microseconds);
    }
}

void SimTick::loop(U64 microseconds) {
    m_next = std::chrono::steady_clock::now();
    while (!m_quit.load()) {
        this->tick(microseconds);
    }
}

void SimTick::tick(U64 microseconds) {
    Control& control = Control::get();
    // Real time: sleeps until the tick is due. Stepped time: returns as soon as the
    // last tick is finished and nothing from outside is waiting to be applied.
    if (!control.awaitTick(microseconds, m_next, m_quit)) {
        if (!m_quit.load()) {
            control.onIdle();
        }
        return;
    }
    {
        // Outstanding until the rate groups have been cycled: between the core's part
        // of the tick and theirs, nothing is on a queue yet
        Activity::Scope tickWork;
        control.onTick();
        if (this->isConnected_CycleOut_OutputPort(0)) {
            Os::RawTime cycleStart;
            (void)cycleStart.now();
            this->CycleOut_out(0, cycleStart);
        }
    }
    control.finishTick();
}

void SimTick::start() {
    m_quit.store(false);
    Control::get().setTickPeriod(m_intervalUs * 1000u);
    m_next = std::chrono::steady_clock::now();
    endOnSignal(SIGINT);
    endOnSignal(SIGTERM);
}

void SimTick::cycle() {
    if (s_interrupted.load()) {
        Control::get().endProcess();  // between two ticks
    }
    if (m_quit.load()) {
        // Stopped, or not started: on the target the calling thread would sleep on a timer that does not fire
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
        return;
    }
    this->tick(m_intervalUs);
}

void SimTick::quit() {
    m_quit.store(true);
    if (m_thread.joinable() && m_thread.get_id() != std::this_thread::get_id()) {
        m_thread.join();
    }
}

}  // namespace Wsts
