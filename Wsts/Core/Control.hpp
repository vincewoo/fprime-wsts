// ======================================================================
// \title  Control.hpp
// \brief  WSTS simulation control core
//
// Owns simulation state (run/pause, tick, time scale), executes actions, plays scenarios
// and records bus traffic. Every front end -- the Wsts.SimControl F Prime component, the
// socket bridge and scenario files -- funnels into Control::exec with the same action
// objects, so they can all do exactly the same things.
//
// Action reference (flat JSON objects, "op" selects the action):
//   pause | resume
//   set_rate        rate
//   fault_set       endpoint kind [dir] [arg] [count] [ticks]
//   fault_clear     [endpoint]            ("*" or missing clears all)
//   inject_bytes    endpoint (data: hex | text: string)
//   gpio_force      endpoint level
//   i2c_reg_set     endpoint addr reg value
//   reg_set         endpoint offset value
//   irq_raise       endpoint [number]
//   model_set       model key value
//   reboot          [cause] [reset]: the computer alone, its devices stay powered
//   file_corrupt    path [offset] [count] [mask]: damage a file of flight software, as it is stored
//   file_truncate   path size
//   power_set       supply state (on, off, auto): hold a supply, or let its pin switch it again
//   power_feed      supply on: whether a plant has anything for the supply to switch
//
// The bridge also answers model_get (model key), reg_get (endpoint offset) and gpio_get,
// which read without acting, and batch (actions: one action per line), which applies
// several actions in order between the same two ticks.
//   record_start    path | record_stop
//   scenario_load   path [mode: stimulus|responses] | scenario_start | scenario_stop
//   log             text
// ======================================================================
#ifndef WSTS_CORE_CONTROL_HPP
#define WSTS_CORE_CONTROL_HPP

#include <atomic>
#include <condition_variable>
#include <chrono>
#include <cstdint>
#include <deque>
#include <fstream>
#include <functional>
#include <map>
#include <mutex>
#include <set>
#include <string>
#include <thread>
#include <vector>

#include <ctime>

#include <Wsts/Core/Activity.hpp>
#include <Wsts/Core/Boot.hpp>
#include <Wsts/Core/Bus.hpp>

namespace Wsts {

class CycleClock;

//! Base class for device models that take parameters or need a tick
class Model {
  public:
    virtual ~Model() = default;
    //! Set a named parameter. Return false if the key or value is not accepted.
    virtual bool set(const std::string& key, const std::string& value) {
        (void)key;
        (void)value;
        return false;
    }
    //! Called once per simulation tick
    virtual void onTick(std::uint64_t tick) { (void)tick; }
    //! The current value of a named quantity, as text (the bridge's model_get: what a dynamics
    //! coupling reads, docs/dynamics.md). Return false if the key is not known. Reading
    //! changes nothing.
    virtual bool get(const std::string& key, std::string& value) {
        (void)key;
        (void)value;
        return false;
    }
    //! Write what the device holds into `state` (registers, a pointer, a counter; any keys): a
    //! reset of the computer leaves the device powered, and the next boot, a new process, gives it
    //! back with restore() (docs/user-guide/reboots.md). Not its parameters, which are set again.
    //! After a crash a thread of its own calls it. Return false if the model cannot (the
    //! default): it starts afresh after a reset, and the simulation's log says so.
    virtual bool save(JsonObj& state) {
        (void)state;
        return false;
    }
    //! Take up what save() of the last boot wrote. The parameters are set by now
    virtual void restore(const JsonObj& state) { (void)state; }
    //! The computer boots, for this reason: called on every boot, the first (POWER_ON) included,
    //! after restore() and before flight software starts. For a register that shows why
    virtual void onBoot(BootKind kind) { (void)kind; }
    //! The device's power went, or came back: the supply it is on was switched (Power.hpp). When it
    //! goes, on the thread that switched it and after restore() has given the model back what it
    //! held when it was set up: all a model that has save() and restore() needs. When it comes
    //! back, at the start of the tick from which it answers. A device without power is not
    //! called otherwise: no transactions, no onTick()
    virtual void onPower(bool on) { (void)on; }
    //! Whether it resets the computer when flight software does not service it, now: a watchdog
    //! that is on. In stepped time a task that hangs is then left behind, for simulated time to go
    //! on until the watchdog's is up (Control::giveUpHung); without one the simulation stops there
    virtual bool watches() { return false; }
};

//! What arrives from another element of a system (the far end of a link). In lockstep it is
//! held until the tick it belongs to: Control delivers it at the start of each tick.
class Inbound {
  public:
    virtual ~Inbound() = default;
    //! Deliver to flight software, in the order it arrived, what was sent before `beforeNs`
    //! of simulated time. First wait, until `limit` at most, for what the conductor said will
    //! have arrived by now. Returns why that did not come, or an empty string.
    virtual std::string deliverDue(std::uint64_t beforeNs, std::chrono::steady_clock::time_point limit) = 0;
};

enum class ScenarioState : std::uint8_t { IDLE = 0, LOADED = 1, RUNNING = 2, COMPLETED = 3, FAILED = 4 };
enum class ReplayMode : std::uint8_t {
    STIMULUS = 0,   //!< Re-apply recorded actions against live models
    RESPONSES = 1,  //!< Also replay recorded device responses, with models bypassed
    JOURNAL = 2,    //!< STIMULUS, from the journal of a whole run that a snapshot holds: all of its boots
};

//! Something that happened in the simulation, surfaced as WSTS events
struct SimEvent {
    enum Code : std::uint8_t {
        PAUSED,
        RESUMED,
        RATE_SET,
        FAULT_ARMED,
        FAULT_TRIGGERED,
        FAULT_EXPIRED,
        FAULTS_CLEARED,
        SCENARIO_LOADED,
        SCENARIO_STARTED,
        SCENARIO_COMPLETED,
        SCENARIO_STOPPED,
        SCENARIO_ERROR,
        RECORD_STARTED,
        RECORD_STOPPED,
        INJECTED,
        ACTION_FAILED,
        LOG,
        BOOTED,      //!< the computer has booted again (Boot.hpp)
        UNANSWERED,  //!< flight software's first access nothing answered, per endpoint and address
        POWER,       //!< a supply was switched on (a = 1) or off (Power.hpp)
        MEMORY_LOW,       //!< a bytes of the chip's memory are left, of b (Memory.hpp)
        MEMORY_OVERFLOW,  //!< ... or it takes a bytes more than the b there are
        LATE_PASS,        //!< a pass of the main loop took a us, a tick is b (Processor.hpp)
    };
    Code code = LOG;
    std::string endpoint;
    std::string text;
    std::uint32_t a = 0;
    std::uint32_t b = 0;
    JsonObj toJson() const;
};

struct SimStatus {
    std::uint64_t tick = 0;
    bool paused = false;
    std::uint64_t stepping = 0;  //!< ticks left of a `step`, after which the simulation pauses
    bool counting = false;       //!< the deployment's queues count outstanding work (Wsts_Os_Queue)
    std::uint64_t activity = 0;  //!< work flight software has been given and not finished
    std::uint64_t work = 0;      //!< pieces of work since start-up
    std::string turnPassedOn;    //!< stepped time: threads that blocked with the turn, and how often
    std::uint64_t busyTicks = 0; //!< ticks taken while work of an earlier one was outstanding
    std::uint64_t lateTicks = 0; //!< real time: ticks taken after the next was already due (the host fell behind)
    bool stepped = false;        //!< stepped time: a tick is taken when the last one is finished
    bool lockstep = false;       //!< lockstep: a tick is taken when the system's conductor grants one
    bool settled = false;        //!< stepped time: start-up has settled, the first tick may be taken
    std::uint64_t tickPeriodNs = 0; //!< simulated time one tick covers; 0 while not known
    double simSeconds = 0.0;     //!< simulated time: ticks times the tick period
    std::int64_t clockOffsetNs = 0; //!< how far flight software has set its wall clock from where it would be
    std::string stuck;           //!< stepped time: where the work of a tick that did not finish is
    std::string hung;            //!< stepped time: tasks that hang, which simulated time goes on without
    double rate = 1.0;
    std::uint32_t activeFaults = 0;
    ScenarioState scenarioState = ScenarioState::IDLE;
    std::uint32_t scenarioStep = 0;
    std::uint32_t scenarioSteps = 0;
    bool scenarioDue = false;    //!< the scenario has steps to apply before the next tick, or an action is being applied
    bool recording = false;
    std::uint64_t boot = 1;      //!< which boot of the computer this is
    BootKind bootKind = BootKind::POWER_ON;
    std::string bootCause;       //!< what the reboot that led to it was for
    std::string reboot;          //!< asked to reboot, for this cause: it ends when the tick is finished
    BusCounters counters;
    JsonObj toJson() const;
};

//! Stepped time: how long ticks took in host time, from onTick() until finishTick() found
//! their work finished (docs/stepped-time.md, decision 4). A hint at what would overrun on
//! the target, where stepped time hides it: never a failure, and never seen by flight
//! software, so two runs stay the same.
struct TickTimes {
    static constexpr std::size_t SLOWEST = 5;  //!< ticks kept in `slowest`
    struct Slow {
        std::uint64_t tick = 0;
        std::uint64_t ns = 0;
    };
    std::uint64_t ticks = 0;       //!< ticks timed: those taken in stepped time that finished
    std::uint64_t totalNs = 0;
    std::uint64_t maxNs = 0;
    std::uint64_t overPeriod = 0;  //!< ticks that took longer than the tick period
    std::vector<Slow> slowest;     //!< the slowest ticks, slowest first; the earlier tick of two equal ones
    void add(std::uint64_t tick, std::uint64_t ns, std::uint64_t periodNs);
    //! Flat, as every bridge message is: `ticks`, `mean_us`, `max_us`, `over_period`, and
    //! `slowest.<i>.tick`, `slowest.<i>.us` (fprime_wsts.bridge.tick_times nests them)
    void addTo(JsonObj& obj) const;
};

class Control : public BusObserver {
  public:
    using TickListener = std::function<void(std::uint64_t tick, bool paused)>;
    using RecordTap = std::function<void(const JsonObj&)>;
    using EventTap = std::function<void(const SimEvent&)>;

    static Control& get();

    // ---- Time ----

    //! Advance the simulation by one tick. Called by the tick source (Wsts.SimTick or the
    //! internal ticker) before it cycles flight software.
    void onTick();
    //! Called by the tick source instead of onTick while paused, so listeners keep running
    void onIdle();
    std::uint64_t tick() const { return m_tick.load(); }
    bool paused() const { return m_paused.load(); }
    double rate() const { return m_rate.load(); }
    // ---- Stepped time (docs/stepped-time.md) ----
    //
    // In stepped time the wall clock does not decide when a tick is taken: the next one is
    // taken when flight software has finished what the last one caused. A tick source
    // brackets each tick with awaitTick() and finishTick(); Wsts.SimTick and the internal
    // ticker do. Actions from outside (the bridge) run between two ticks, never inside one.

    using Clock = std::chrono::steady_clock;
    static constexpr std::uint64_t DEFAULT_EPOCH = 946684800ull;  //!< 2000-01-01T00:00:00Z
    bool stepped() const { return m_stepped.load(); }
    void setStepped(bool stepped);
    //! For a tick source: wait until the next tick is due. `next` is the source's own
    //! schedule, which this advances. Returns false when no tick is to be taken now (the
    //! simulation is paused, or `quit` became true): call onIdle() and ask again.
    bool awaitTick(std::uint64_t periodUs, Clock::time_point& next, const std::atomic<bool>& quit);
    //! For a tick source, after onTick() and after it has cycled flight software: in
    //! stepped time, wait until the work of the tick is finished.
    void finishTick();
    //! Simulated time: the epoch plus the ticks taken so far, in nanoseconds
    std::uint64_t simTimeNs() const;
    //! Simulated time since start-up: the ticks taken so far times the tick period
    std::uint64_t elapsedNs() const;
    //! Simulated time since the computer booted: elapsedNs(), but from zero after each reboot
    std::uint64_t uptimeNs() const;
    //! The time a link stamps what it sends with: elapsedNs(), except in lockstep while an
    //! action holds the gate (ActionGate), between two ticks. The action is recorded in the
    //! next tick, and so is what flight software sends while handling it: a receiver due at
    //! that tick does not take it, and its tick after does, whichever process gets there
    //! first (docs/darts.md, phase 0). The same holds for what is finished between the grant of a
    //! tick and its start (delays that end before its instant): the others may be taking the
    //! same instant already
    std::uint64_t sendTimeNs() const;
    //! sendTimeNs(), to the cycle or the end of a delay being issued within the tick where that
    //! is later: what a link with a baud rate counts the time on its line from (LinkTimer)
    std::uint64_t sendInstantNs() const;
    //! Where simulated time starts, in seconds since 1970 (default: 2000-01-01T00:00:00Z)
    void setEpoch(std::uint64_t seconds) { m_epochSeconds.store(seconds); }
    std::uint64_t epoch() const { return m_epochSeconds.load(); }
    //! The time flight software is given: simulated time in stepped time, else the host's clock
    void flightTime(std::uint32_t& seconds, std::uint32_t& microseconds) const;

    // ---- Flight software's wall clock (docs/user-guide/control.md, "Flight software's clock") ----
    //
    // Flight software may set its wall clock (`clock_settime`, `settimeofday`, a time
    // component's command). On the target that is its own clock; on a workstation it would be
    // the host's. A simulated deployment never sets the host's clock: it keeps an offset here
    // instead, which every view of the wall clock flight software has takes into account
    // (Wsts.SimTime, Os::RawTime and, through the wrappers of Wsts/Os/HostClock.cpp, the C
    // library's clocks and std::chrono::system_clock). Simulated time and elapsedNs() are not
    // moved by it: links, signals, pacing and the conductor keep their own time.

    //! Flight software's wall clock in nanoseconds since 1970: simulated time in stepped time,
    //! else the host's clock, plus the offset flight software has set it by
    std::uint64_t flightTimeNs() const;
    //! Set flight software's wall clock to `nanoseconds` since 1970, now: the offset moves by
    //! the difference
    void setFlightTimeNs(std::uint64_t nanoseconds);
    //! Move flight software's wall clock by `deltaNs` (adjtime, ADJ_SETOFFSET)
    void shiftFlightTime(std::int64_t deltaNs);
    std::int64_t clockOffsetNs() const { return m_clockOffsetNs.load(); }
    //! Where flight software's wall clock reaches `flightNs`, as a time of the host's
    //! CLOCK_REALTIME: what an absolute time-out flight software computed from its clock is
    //! waited for until (0 if that is before 1970 on the host)
    std::uint64_t hostDeadlineNs(std::uint64_t flightNs) const;
    //! The host's CLOCK_REALTIME in nanoseconds, never moved by flight software. Read through
    //! the C library's clock_gettime() as it is before any wrapping (setHostClockReader), or
    //! by the system call itself when nothing set one
    static std::uint64_t hostRealtimeNs();
    using HostClockReader = int (*)(clockid_t, struct timespec*);
    static void setHostClockReader(HostClockReader reader);
    //! Stepped time: a task of flight software waits `nanoseconds` of simulated time
    //! (Os::Task::delay, and the C library's sleeps in a deployment). It is woken at its
    //! instant, in the tick that instant lies in, and the tick waits for what it does then; a
    //! handler that waits past the end of a tick does not keep that tick from finishing. At
    //! once false, and nothing waited, where time is not stepped for the calling thread: in
    //! real time, on a thread that is no task or that runs outside the turn, before the
    //! first tick is asked for and once the deployment is stopping. The caller then waits for
    //! the host's clock.
    bool delay(std::uint64_t nanoseconds);
    //! Shortest delay in simulated time: what a kernel's timer makes of a shorter one
    static constexpr std::uint64_t SHORTEST_DELAY_NS = 50000;
    // ---- Slowed tasks (FaultKind::SLOW) ----
    //
    // In stepped time the tasks share one simulated processor while a task is slowed. A message a
    // task takes costs what the faults on it say (nothing, without one), and is handled when the
    // processor has done that much for it: the most urgent task first, whatever a less urgent one
    // was at. So a task is held up by more urgent ones that are slow, its queue fills meanwhile, and
    // simulated time goes on. In real time the task keeps its processor busy for as long instead,
    // and who waits for whom is the host's scheduler's.

    //! A task with a queue has come to it. The task may be slowed by this name
    void addTask(const std::string& name);
    //! A task of the simulation (Wsts.SimControl, a simulator component): never slowed, nor held up
    void addSimulationTask(const std::string& name);
    //! Whether the lowest number is the most urgent priority, as on VxWorks (default: the highest)
    void setLowestPriorityFirst(bool lowest) { m_lowestFirst.store(lowest); }
    //! Whether spendTaskTime() has anything to do
    bool tasksSlowed() const { return Bus::get().tasksSlowed() || m_jobs.load() > 0; }
    //! On the task's thread, between taking a message and handling it
    void spendTaskTime(const std::string& name);

    //! How far the monotonic clock of flight software's tasks is ahead of the host's: the
    //! simulated time that has been stepped. A loop that sleeps until such a clock reaches a
    //! time-out then ends when as much simulated time has passed. Never decreases.
    std::uint64_t monotonicAheadNs();
    //! Longest a tick may take to finish in stepped time before it is reported and the
    //! simulation pauses (wall-clock milliseconds)
    void setStepLimit(std::uint32_t milliseconds);
    //! What becomes of a tick that a task keeps from being finished, one that never comes back from
    //! what it handles (a deadlock, a loop without end)
    enum class HungTask : std::uint8_t {
        WATCHDOG,  //!< simulated time goes on without the task if a model is a watchdog that is on
                   //!< (Model::watches()): that resets the computer if it is not serviced any more
        STOP,      //!< the tick is reported as stuck, and the simulation pauses
        GO_ON,     //!< simulated time goes on: for flight software that watches its tasks itself
    };
    void setHungTask(HungTask what) { m_hungTask.store(what); }
    //! "watchdog", "stop" or "go_on". False for anything else
    static bool parseHungTask(const std::string& text, HungTask& what);
    //! The tasks that hang now, as "<task> since tick <n>, ..."; empty: none
    std::string hung();
    //! The name of the one that has hung for longest, or an empty string. Returns how many others hang
    std::size_t firstHung(std::string& name);
    //! Where the work of a tick that did not finish is; empty when none has been stuck
    std::string stuck();
    //! Wait until flight software has finished what it was given and, in stepped time, the
    //! tick being taken is finished: between two of the instants within a tick (cycles, ends of
    //! delays) nothing is outstanding either. False if the time came first.
    bool waitQuiescent(std::chrono::milliseconds timeout);
    //! How long the ticks taken in stepped time took in host time
    TickTimes tickTimes();

    //! Held around an action that comes from outside the simulation (a bridge client). In
    //! stepped time it waits for the tick being taken to finish, keeps the next one from
    //! starting, and lets go when what the action caused is finished. Nothing in real time.
    //! Stepped time: let flight software finish what one delivered link message caused
    //! before the next is delivered (Inbound::deliverDue). In lockstep what another element
    //! sent between two ticks is delivered at once, by a thread that holds the turn; without
    //! this, no task could run between the messages, and a burst would fill a task's queue
    //! (Cdh's event manager, ten deep, dropping a health ping) where on the hardware the task
    //! would have taken each message as it came. Gives up the turn meanwhile, if the caller
    //! holds it, and takes it back; waits the step limit at most. Nothing in real time,
    //! where the tasks run alongside.
    void settleDelivery();

    //! The deployment is stopping: its tasks are being told to exit. What comes from outside
    //! after this (a ground relay's uplink, a bridge action) is applied without waiting for
    //! work no task may be left to finish. Called by the generated set-up before the tasks are
    //! stopped (where a ground relay is: WstsGenerated::stopTasks).
    void beginStop();
    bool stopping() const { return m_stopping.load(); }

    class ActionGate {
      public:
        //! Once the deployment is stopping (beginStop), it neither waits nor holds: the tasks
        //! that would finish the work it waits for may be gone
        ActionGate();
        ~ActionGate();
        ActionGate(const ActionGate&) = delete;
        ActionGate& operator=(const ActionGate&) = delete;

      private:
        bool m_held;
    };

    // ---- Lockstep (docs/stepped-time.md, phase 4) ----
    //
    // The elements of a system are stepped together by a conductor (fprime-wsts run, or a
    // WstsSystem client) that advances simulated time instant by instant. An element in
    // lockstep takes a tick only when the conductor grants one, and what its links bring
    // in is held until the first tick later than the time it was sent at.

    bool lockstep() const { return m_lockstep.load(); }
    //! Lockstep needs stepped time: turning it on turns that on too. Turning it off delivers
    //! whatever the links hold.
    void setLockstep(bool lockstep);
    //! Grant ticks (the conductor). False, and nothing granted, when not in lockstep.
    bool grant(std::uint64_t ticks);
    //! Wait until the ticks granted are taken and finished. False if the time came first.
    bool awaitGranted(std::chrono::milliseconds timeout);
    void addInbound(Inbound* inbound);
    void removeInbound(Inbound* inbound);

    //! Mark that a surrogate tick source exists, so no internal ticker is needed
    void registerTickSource() { m_hasTickSource.store(true); }
    bool hasTickSource() const { return m_hasTickSource.load(); }
    //! Start a wall-clock ticker thread (deployments without a substituted tick source)
    void startInternalTicker(std::uint32_t hz);
    void stopInternalTicker();

    //! Simulated time one tick covers, in nanoseconds. A tick source that knows its period
    //! says so (Wsts.SimTick and the internal ticker do); otherwise the core measures the
    //! interval between ticks. Cycle clocks are fed from this.
    void setTickPeriod(std::uint64_t nanoseconds) { m_tickPeriodNs.store(nanoseconds); }
    //! The declared period, else the measured one, else 0 while it is not known yet
    std::uint64_t tickPeriodNs() const;
    //! Cycle sources with a rate of their own (see Clock.hpp). They are granted their
    //! cycles on each tick, so they stop while paused.
    void addClock(CycleClock* clock);
    void removeClock(CycleClock* clock);
    //! Stop every registered clock (runtime shutdown)
    void stopClocks();

    // ---- Reboots (Boot.hpp, docs/user-guide/reboots.md) ----
    //
    // The `reboot` action ends this process, uncleanly, once the tick it falls in is finished;
    // whoever started the deployment starts it again. In lockstep the conductor ends it, between
    // two instants (the bridge's power_off): until then only the status says that it is asked for.

    //! A later boot: go on from where the last one left the run (Boot::before()), at this tick.
    //! First of all, before anything reads the time. `clockEpoch`: flight software's clock starts
    //! again from the epoch
    void resumeRun(std::uint64_t tick, bool clockEpoch);
    //! Say that the computer has booted again
    void booted();
    //! ... then, once the models are there: the faults that were armed, what was set from outside,
    //! and the scenario
    void resumeWorld();
    //! End the process as a power cut does: nothing is shut down, but what the simulation has
    //! logged is written out
    [[noreturn]] void powerOff();
    //! Have the computer reboot once the tick is finished, as the `reboot` action does: what a
    //! model that resets it calls (Watchdog)
    void requestReboot(BootKind kind, const std::string& cause);
    //! Flight software resets the computer itself: the process ends here, in the middle of the tick
    [[noreturn]] void rebootNow(BootKind kind, const std::string& cause);
    //! Flight software switches the computer off, and nothing in it starts it again: the
    //! deployment ends here
    [[noreturn]] void switchOff(const std::string& how);

    //! End the process as a run that was stopped does, from flight software that never returns from
    //! its main loop (SimTick::cycle)
    [[noreturn]] void endProcess();
    //! End the process with `code` from the middle of a handler of flight software, whatever that holds.
    //! `keepDevices`: what they hold is written out, for a next boot
    [[noreturn]] void endNow(int code, bool keepDevices = false);
    //! Little is left of the chip's memory, or it has run out (Memory::tell)
    void onMemory(bool overflow, const std::string& calls, std::uint32_t bytes, std::uint32_t total);
    //! A pass of the main loop was longer than a tick, for the first time (Processor::tell)
    void onLatePass(const std::string& what, std::uint32_t us, std::uint32_t periodUs);
    //! It is to reboot once the tick is finished
    bool rebootRequested() const { return m_reboot.load(); }
    //! Write out what the devices hold, for the next boot (Model::save). Once in a process
    void saveDevices();
    //! Tell every model that the computer boots, and why
    void bootModels();
    //! Take no tick, and nothing of a scenario, until go(): what a later boot needs from outside
    //! (device models in Python) is not in its place yet
    void hold() { m_held.store(true); }
    void go() { m_held.store(false); }
    //! The conductor has told a link of this computer that its peer went down or is up again
    //! (LinkEnd::peerDown). Recorded, so that a journal says what came before it and what after:
    //! a journal that replays waits here until the conductor says it again
    void linkPeer(const std::string& link, const std::string& state);
    //! Whoever asked for a reboot is told so before the process ends: held while true
    void holdPowerOff(bool hold) { m_powerOffHeld += hold ? 1 : -1; }

    // ---- Actions ----

    //! Execute one action. Returns false and fills `error` on failure.
    bool exec(const JsonObj& action, std::string& error);
    //! Parse and execute one JSON action line
    bool execLine(const std::string& line, std::string& error);

    // ---- Models ----

    void addModel(const std::string& name, Model* model);
    std::map<std::string, Model*> models();
    //! A model's value (Model::get). False, with `error`, for an unknown model or key.
    bool modelGet(const std::string& name, const std::string& key, std::string& value, std::string& error);

    // ---- Observation ----

    SimStatus status();
    //! Next queued event for the F Prime front end. False when the queue is empty.
    bool popEvent(SimEvent& event);
    void addTickListener(TickListener listener);
    //! Something that writes telemetry of its own when the WSTS telemetry is published (the
    //! channels of the models' registers): called by Wsts.SimControl, on its thread
    void addTelemetrySource(std::function<void()> source);
    //! Call every telemetry source (Wsts.SimControl, after writing its own channels)
    void publishTelemetrySources();
    //! Bus records and executed actions, as JSON (bridge subscribers)
    //! `wanted`, if given, is asked before a bus record is written out for the tap: most runs have
    //! no one who reads them, and writing them out costs more than the transactions themselves.
    //! It is not asked for actions
    void setRecordTap(RecordTap tap, std::function<bool()> wanted = nullptr);
    void setEventTap(EventTap tap);

    // ---- BusObserver ----

    void onRecord(const Record& record) override;
    void onFaultHit(const Fault& fault, bool first, bool expired) override;
    void onPin(const std::string& endpoint, bool level) override;
    void onFaultChanged() override { this->keepFaults(); }
    //! A supply was switched (Power)
    void powerSwitched(const std::string& supply, bool on, const std::string& why);

    //! Return to the initial state and reset the bus (unit tests)
    void reset();

  private:
    struct Step {
        std::uint64_t tick;
        JsonObj action;
        std::uint64_t boot;  //!< a journal: the boot it was recorded in; otherwise 0
    };

    Control();
    void post(SimEvent::Code code,
              const std::string& endpoint = "",
              const std::string& text = "",
              std::uint32_t a = 0,
              std::uint32_t b = 0);
    bool dispatch(const JsonObj& action, std::string& error);
    bool faultSet(const JsonObj& action, std::string& error);
    bool injectBytes(const JsonObj& action, std::string& error);
    bool injectPacket(const JsonObj& action, std::string& error);
    bool recordStart(const std::string& path, std::uint64_t startTick, std::string& error);
    void recordStop();
    void recordLine(JsonObj line);
    bool scenarioLoad(const std::string& path, ReplayMode mode, std::string& error);
    bool scenarioStart(std::string& error);
    void scenarioStop(bool completed);
    void scenarioRun();
    //! Stepped time: whether the scenario has steps due before the next tick is taken
    bool scenarioDue();
    //! Stepped time: apply the scenario's actions that are due before the next tick, between
    //! two ticks as an action from outside is (the caller holds an ActionGate)
    void scenarioBetween();
    //! Responses mode: hand the bus the recorded answers, from this step on (m_scenarioMutex held)
    void queueResponses(std::size_t from);
    //! Go on with the scenario the last boot was playing
    void scenarioResume();
    //! Let the next boot know how the run is driven, what an action has set, which faults are armed
    void saveRun();
    void keepAction(const JsonObj& action);
    void keepFaults();
    void restoreFault(const JsonObj& kept);
    void recordAction(const JsonObj& action);
    //! Whether the scenario's step `next` is to be applied before tick `coming` (counted from its
    //! start) is taken (m_scenarioMutex held)
    bool stepDueLocked(std::uint32_t next, std::uint64_t coming) const;
    void notifyListeners(bool paused);
    void grantClocks();
    bool waitFinished(Clock::time_point limit);
    //! Simulated time since start-up, to the cycle or delay being issued within the tick
    std::uint64_t instantNs() const;
    struct Sleeper {
        std::uint64_t dueNs = 0;
        std::uint64_t order = 0;  //!< among those due at one instant
        Activity::Parked parked;
        std::atomic<bool> woken{false};
        // A message that waits for the simulated processor instead (spendTaskTime): due when that
        // has done `remainingNs` for it, which it does only while none of a lower `urgency` waits
        bool job = false;
        std::uint64_t urgency = 0;
        std::uint64_t remainingNs = 0;
    };
    //! Wait, as a task in the middle of a handler, until the stepper wakes this sleeper.
    //! `enlist` sets its instant and puts it among the sleepers (m_sleepMutex held)
    void sleep(Sleeper& self, const std::function<void()>& enlist);
    //! Charge the time since the last call to the messages that had the processor (m_sleepMutex held)
    void runProcessorLocked();
    //! The sleeper to wake first, its `dueNs` set; nullptr: none (m_sleepMutex held)
    Sleeper* firstSleeperLocked(bool any = false);
    //! Whether a hung task keeps the processor from one of this urgency (m_sleepMutex held)
    bool starvedLocked(std::uint64_t urgency) const;
    std::uint64_t urgencyOf(std::uint64_t priority) const;
    //! Work was not finished within the step limit: go on without the tasks that hang, if that is
    //! wanted. False: there are none, or it is not
    bool giveUpHung();
    void cameBack(const void* thread);
    //! waitFinished(), and each time the limit is reached giveUpHung(): the limit then starts again
    bool finishWork(Clock::time_point& limit);
    Clock::time_point stepLimit() const {
        return Clock::now() + std::chrono::milliseconds(m_stepLimitMs.load());
    }
    //! The delay that ends first, if it ends before `beforeNs`
    bool nextSleeper(std::uint64_t beforeNs, std::uint64_t& dueNs);
    //! Wake the task whose delay ends first. False when none is waiting.
    //! `any`: also one that a hung task keeps from the processor for ever
    //! `abandoned`: only while there is no tick source that would end the delay
    bool wakeSleeper(bool any = false, bool abandoned = false);
    //! Whether a tick source that brackets its ticks is there to end a delay
    bool stepperPresent() const;
    void watch(bool stalled);
    bool awaitTickOpen(std::uint64_t periodUs, Clock::time_point& next, const std::atomic<bool>& quit);
    std::mutex m_sleepMutex;
    std::vector<Sleeper*> m_sleepers;
    struct HungTaskInfo {
        std::string name;
        std::uint64_t tick = 0;
        std::uint32_t order = 0;    //!< among all that were given up
        bool running = false;       //!< in a loop: it keeps the processor from less urgent tasks
        std::uint64_t urgency = 0;
    };
    std::map<const void*, HungTaskInfo> m_hung;    //!< tasks given up, by thread (m_sleepMutex)
    std::atomic<HungTask> m_hungTask{HungTask::WATCHDOG};
    std::atomic<std::uint32_t> m_givenUp{0};       //!< how many have been
    Clock::time_point m_leftSince;                 //!< the tick source has gone, and a task hangs (watch thread)
    bool m_left = false;
    std::atomic<std::uint32_t> m_cuts{0};          //!< delays cut short in this tick
    std::uint64_t m_sleeps = 0;
    std::uint64_t m_processorNs = 0;               //!< simulated time the processor has been charged up to
    std::atomic<std::uint32_t> m_jobs{0};          //!< sleepers that wait for the processor
    std::atomic<bool> m_lowestFirst{false};
    std::mutex m_taskMutex;
    std::set<std::string> m_tasks;                 //!< tasks that have come to their queue
    std::set<std::string> m_simulationTasks;
    std::atomic<std::uint64_t> m_instantNs{0};     //!< last cycle or delay issued within a tick
    std::atomic<bool> m_awaiting{false};           //!< the tick source is in awaitTick()
    std::atomic<std::int64_t> m_lastAwait{0};      //!< ... or left it then (steady clock, ns)
    std::atomic<bool> m_tickTaken{false};          //!< ... which let a tick be taken that has not finished
    std::atomic<bool> m_cutSaid{false};
    std::atomic<std::uint64_t> m_ahead{0};         //!< monotonicAheadNs() so far
    std::atomic<std::int64_t> m_aheadBase{0};      //!< taken from the simulated time for it
    std::atomic<std::uint64_t> m_pacedNs{0};       //!< host time waited to keep the pace of stepped time
    //! Wait until nothing is outstanding and every task that was started has come to its
    //! queue (Activity::tasksSettled()). False if the limit came first.
    bool waitSettled(Clock::time_point limit);
    struct PendingCycle {
        std::uint64_t offsetNs;  //!< from the start of the tick
        std::size_t order;       //!< of the clock, among the clocks
        CycleClock* clock;
    };
    std::vector<PendingCycle> m_cycles;  //!< stepped time: granted by this tick, to issue (tick thread only)

    std::atomic<std::uint64_t> m_tick{0};
    std::atomic<std::uint64_t> m_bootTick{0};  //!< the tick this boot of the computer began at
    std::atomic<bool> m_reboot{false};  //!< asked for: at the end of the tick
    std::atomic<bool> m_held{false};    //!< hold()
    std::atomic<int> m_powerOffHeld{0};
    std::mutex m_rebootMutex;           //!< the cause
    std::string m_rebootCause;
    BootKind m_rebootKind = BootKind::POWER_CYCLE;
    std::atomic<bool> m_devicesSaved{false};
    std::set<std::uint32_t> m_keptFaults;  //!< those the next boot arms again (m_rebootMutex)
    std::atomic<bool> m_paused{false};
    std::atomic<bool> m_stepped{false};
    std::atomic<bool> m_lockstep{false};
    std::atomic<double> m_steppedRate{0.0};  //!< pace of stepped time against the wall clock; 0: as fast as it goes
    std::atomic<std::uint32_t> m_stepLimitMs{10000};
    std::atomic<bool> m_stopping{false};  //!< beginStop(): the flight tasks are being stopped
    std::atomic<bool> m_startedUp{false};  //!< stepped time: the tasks were let go before the first tick
    std::atomic<bool> m_settled{false};    //!< ... and had settled
    std::atomic<std::uint64_t> m_epochSeconds{DEFAULT_EPOCH};
    std::atomic<std::int64_t> m_clockOffsetNs{0};  //!< flight software's wall clock, set by it
    std::mutex m_gateMutex;  //!< the three below, and m_stuck
    std::condition_variable m_gate;
    bool m_tickOpen = false;       //!< a tick is being taken and has not finished
    bool m_actionOpen = false;     //!< an action from outside is being applied
    std::atomic<bool> m_actionHeld{false};  //!< m_actionOpen, read without the mutex (sendTimeNs)
    std::atomic<bool> m_grantTaken{false};  //!< lockstep: a grant is taken and its tick has not begun (sendTimeNs)
    std::uint32_t m_actionsWaiting = 0;
    std::uint64_t m_granted = 0;   //!< lockstep: ticks granted and not taken yet
    std::string m_stuck;
    std::string m_late;            //!< lockstep: what a link did not bring in time for this tick (tick thread)
    std::mutex m_inboundMutex;
    std::vector<Inbound*> m_inbound;
    std::atomic<std::uint64_t> m_busyTicks{0};  //!< ticks taken before the work of the last one was finished
    std::atomic<std::uint64_t> m_lateTicks{0};  //!< real time: ticks taken after the next was already due
    Clock::time_point m_tickStarted;  //!< stepped time: when onTick() began this tick (tick thread only)
    bool m_tickTimed = false;         //!< ... and it is to be timed (tick thread only)
    std::mutex m_tickTimesMutex;
    TickTimes m_tickTimes;
    //! Real time: the last awaitTick() let a tick be taken (a tick after a pause is behind
    //! its schedule, and is not late)
    std::atomic<bool> m_lastTickTaken{false};
    std::atomic<std::uint64_t> m_stepUntil{0};  //!< tick at which a `step` pauses; 0: not stepping
    std::atomic<double> m_rate{1.0};
    std::atomic<bool> m_hasTickSource{false};

    std::mutex m_mutex;  //!< models, events, listeners, taps
    std::map<std::string, Model*> m_models;
    void restoreDevices();
    [[noreturn]] void leave(BootKind kind);
    std::deque<SimEvent> m_events;
    //! Endpoints and addresses an UNANSWERED event has been posted for
    std::set<std::pair<std::string, std::uint64_t>> m_unanswered;
    std::vector<TickListener> m_listeners;
    std::vector<std::function<void()>> m_telemetrySources;
    RecordTap m_recordTap;
    std::function<bool()> m_recordWanted;
    EventTap m_eventTap;

    std::mutex m_recordMutex;
    std::ofstream m_recordFile;
    std::atomic<bool> m_recording{false};
    std::uint64_t m_recordStartTick = 0;
    std::uint32_t m_recordCount = 0;

    std::mutex m_scenarioMutex;
    std::vector<Step> m_steps;
    std::atomic<ScenarioState> m_scenarioState{ScenarioState::IDLE};
    ReplayMode m_scenarioMode = ReplayMode::STIMULUS;
    //! Stepped time: recorded device answers due at the start of the next tick (responses
    //! mode), collected between ticks with the actions (tick thread only)
    std::vector<JsonObj> m_dueRecords;
    bool m_scenarioFinishing = false;  //!< ... and the last of them ends the scenario (tick thread only)
    std::uint64_t m_scenarioStartTick = 0;
    std::atomic<std::uint32_t> m_scenarioNext{0};
    std::atomic<std::uint32_t> m_scenarioSize{0};
    std::string m_scenarioPath;

    std::atomic<std::uint64_t> m_tickPeriodNs{0};   //!< declared by the tick source
    std::atomic<std::uint64_t> m_measuredPeriodNs{0};
    std::chrono::steady_clock::time_point m_lastTick;
    bool m_lastTickValid = false;  //!< tick thread only
    std::mutex m_clockMutex;
    std::vector<CycleClock*> m_clocks;

    std::thread m_ticker;
    std::atomic<bool> m_tickerQuit{false};
};

// ----------------------------------------------------------------------
// Helpers for generated set-up code. A device class may or may not derive from Model:
// overload resolution picks the Model* overloads when it does (derived-to-base beats
// conversion to void*).
// ----------------------------------------------------------------------

inline void registerModel(const std::string& name, Model* model) {
    Control::get().addModel(name, model);
}
inline void registerModel(const std::string& name, void* model) {
    (void)name;
    (void)model;
}
//! Set a model parameter at start-up. Returns false if the model rejected it.
inline bool configureModel(Model* model, const std::string& key, const std::string& value) {
    return model->set(key, value);
}
inline bool configureModel(void* model, const std::string& key, const std::string& value) {
    (void)model;
    (void)key;
    (void)value;
    return false;
}

}  // namespace Wsts

#endif
