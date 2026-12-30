// ======================================================================
// \title  Control.cpp
// \brief  WSTS simulation control core implementation
// ======================================================================
#include <Wsts/Core/Control.hpp>

#include <Wsts/Core/Activity.hpp>
#include <Wsts/Core/Boot.hpp>
#include <Wsts/Core/Clock.hpp>
#include <Wsts/Core/LastCall.hpp>
#include <Wsts/Core/Memory.hpp>
#include <Wsts/Core/Processor.hpp>
#include <Wsts/Core/Power.hpp>
#include <Wsts/Core/Storage.hpp>

#include <algorithm>
#include <chrono>
#include <climits>
#include <cstdint>
#include <cstdio>
#include <cstdlib>

#include <sys/syscall.h>
#include <unistd.h>

namespace Wsts {

namespace {

const std::size_t MAX_QUEUED_EVENTS = 256;

const char* const EVENT_NAMES[] = {
    "paused",           "resumed",           "rate_set",         "fault_armed",      "fault_triggered",
    "fault_expired",    "faults_cleared",    "scenario_loaded",  "scenario_started", "scenario_completed",
    "scenario_stopped", "scenario_error",    "record_started",   "record_stopped",   "injected",
    "action_failed",    "log",               "booted",           "unanswered",       "power",
    "memory_low",       "memory_overflow",  "late_pass",
};

const char* const SCENARIO_STATE_NAMES[] = {"idle", "loaded", "running", "completed", "failed"};

//! Scenario and recording paths may be given relative to the directory named by WSTS_DIR.
//! F Prime command strings are short by default (FW_CMD_STRING_MAX_SIZE), so operators
//! name files, not full paths.
std::string resolvePath(const std::string& path) {
    const char* base = std::getenv("WSTS_DIR");
    if (path.empty() || path[0] == '/' || base == nullptr || base[0] == '\0') {
        return path;
    }
    return std::string(base) + "/" + path;
}

//! Whether an action sets something outside the computer that a reboot does not change: the next
//! boot applies it again. Faults are kept by themselves (Control::keepFaults), since they wear off
bool staysSet(const std::string& op) {
    return op == "gpio_force" || op == "model_set" || op == "i2c_reg_set" || op == "reg_set" ||
           op == "power_set";
}

//! The tick thread is applying scenario steps inside a tick (Control::scenarioRun)
thread_local bool t_insideTick = false;
//! What this thread applies was set before the computer booted, and is kept for it (Boot::takeKept)
thread_local bool t_kept = false;
//! Actions this thread has recorded under the ActionGate it holds; -1: it holds none
thread_local int t_gateActions = -1;
//! Delays that are cut short in one tick, for it to finish (Control::watch)
constexpr std::uint32_t MOST_CUTS = 50;
//! How long a deployment that stops may take while a task hangs, which its tear-down waits for in vain
constexpr std::int64_t STOP_LIMIT_MS = 2000;
//! In a recorded action: applied under the same gate as the one before it (a batch), so that what
//! those before it caused had not been finished
const char* const TOGETHER = "together";

}  // namespace

JsonObj SimEvent::toJson() const {
    JsonObj obj;
    obj.set("ev", "sim_event").set("event", EVENT_NAMES[code]).set("endpoint", endpoint).set("text", text);
    obj.setNum("a", a).setNum("b", b);
    return obj;
}

JsonObj SimStatus::toJson() const {
    JsonObj obj;
    obj.setNum("tick", static_cast<std::int64_t>(tick)).setBool("paused", paused).setReal("rate", rate);
    obj.setNum("stepping", static_cast<std::int64_t>(stepping));
    obj.setBool("counting", counting).setNum("activity", static_cast<std::int64_t>(activity));
    obj.setNum("work", static_cast<std::int64_t>(work)).setNum("busy_ticks", static_cast<std::int64_t>(busyTicks));
    obj.setNum("late_ticks", static_cast<std::int64_t>(lateTicks));
    obj.setBool("stepped", stepped).setReal("sim_seconds", simSeconds);
    obj.setNum("clock_offset_ns", clockOffsetNs);
    obj.setBool("lockstep", lockstep).setBool("settled", settled);
    obj.setNum("tick_period_ns", static_cast<std::int64_t>(tickPeriodNs));
    if (!stuck.empty()) {
        obj.set("stuck", stuck);
    }
    if (!hung.empty()) {
        obj.set("hung", hung);
    }
    if (!turnPassedOn.empty()) {
        obj.set("turn_passed_on", turnPassedOn);
    }
    obj.setNum("boot", static_cast<std::int64_t>(boot)).set("boot_kind", bootKindName(bootKind));
    if (!bootCause.empty()) {
        obj.set("boot_cause", bootCause);
    }
    if (!reboot.empty()) {
        obj.set("reboot", reboot);
    }
    obj.setNum("active_faults", activeFaults);
    obj.set("scenario_state", SCENARIO_STATE_NAMES[static_cast<std::uint8_t>(scenarioState)]);
    obj.setNum("scenario_step", scenarioStep).setNum("scenario_steps", scenarioSteps);
    if (scenarioDue) {
        obj.setBool("scenario_due", true);
    }
    obj.setBool("recording", recording);
    obj.setNum("transactions", static_cast<std::int64_t>(counters.transactions));
    obj.setNum("bytes", static_cast<std::int64_t>(counters.bytes));
    obj.setNum("errors", static_cast<std::int64_t>(counters.errors));
    obj.setNum("fault_hits", static_cast<std::int64_t>(counters.faultHits));
    return obj;
}

constexpr std::size_t TickTimes::SLOWEST;

void TickTimes::add(std::uint64_t tick, std::uint64_t ns, std::uint64_t periodNs) {
    ticks++;
    totalNs += ns;
    maxNs = std::max(maxNs, ns);
    if (periodNs > 0 && ns > periodNs) {
        overPeriod++;
    }
    if (slowest.size() == SLOWEST && ns <= slowest.back().ns) {
        return;
    }
    Slow slow;
    slow.tick = tick;
    slow.ns = ns;
    // After the ones at least as slow: of two equal ticks the earlier stays ahead
    const auto at = std::find_if(slowest.begin(), slowest.end(), [ns](const Slow& s) { return s.ns < ns; });
    slowest.insert(at, slow);
    if (slowest.size() > SLOWEST) {
        slowest.pop_back();
    }
}

void TickTimes::addTo(JsonObj& obj) const {
    obj.setNum("ticks", static_cast<std::int64_t>(ticks));
    obj.setReal("mean_us", ticks > 0 ? static_cast<double>(totalNs) / static_cast<double>(ticks) / 1e3 : 0.0);
    obj.setReal("max_us", static_cast<double>(maxNs) / 1e3);
    obj.setNum("over_period", static_cast<std::int64_t>(overPeriod));
    for (std::size_t i = 0; i < slowest.size(); i++) {
        const std::string prefix = "slowest." + std::to_string(i) + ".";
        obj.setNum(prefix + "tick", static_cast<std::int64_t>(slowest[i].tick));
        obj.setReal(prefix + "us", static_cast<double>(slowest[i].ns) / 1e3);
    }
}

Control& Control::get() {
    // Never destroyed, as the Bus: tick sources and clocks of the deployment's components report to it until the
    // process is gone
    static Control* control = new Control;
    return *control;
}

Control::Control() {
    Bus::get().setObserver(this);
    Activity::get().setWatcher([this](bool stalled) { this->watch(stalled); });
    Activity::get().setReturned([this](const void* thread) { this->cameBack(thread); });
}

void Control::reset() {
    this->stopInternalTicker();
    this->recordStop();
    {
        std::lock_guard<std::mutex> lock(m_scenarioMutex);
        m_steps.clear();
        m_scenarioState.store(ScenarioState::IDLE);
        m_scenarioNext.store(0);
        m_scenarioSize.store(0);
    }
    m_dueRecords.clear();
    m_scenarioFinishing = false;
    m_stopping.store(false);
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        m_models.clear();
        m_events.clear();
        m_unanswered.clear();
        m_listeners.clear();
        m_telemetrySources.clear();
        m_recordTap = nullptr;
        m_recordWanted = nullptr;
        m_eventTap = nullptr;
    }
    m_tick.store(0);
    m_bootTick.store(0);
    m_reboot.store(false);
    m_held.store(false);
    m_powerOffHeld.store(0);
    m_devicesSaved.store(false);
    {
        std::lock_guard<std::mutex> lock(m_rebootMutex);
        m_rebootCause.clear();
        m_rebootKind = BootKind::POWER_CYCLE;
        m_keptFaults.clear();
    }
    Boot::get().reset();
    m_paused.store(false);
    m_stepUntil.store(0);
    m_busyTicks.store(0);
    m_lateTicks.store(0);
    m_tickTimed = false;
    {
        std::lock_guard<std::mutex> lock(m_tickTimesMutex);
        m_tickTimes = TickTimes();
    }
    m_lastTickTaken.store(false);
    m_startedUp = false;
    m_settled = false;
    m_stepped.store(false);
    m_lockstep.store(false);
    m_steppedRate.store(0.0);
    m_stepLimitMs.store(10000);
    m_epochSeconds.store(DEFAULT_EPOCH);
    m_clockOffsetNs.store(0);
    {
        std::lock_guard<std::mutex> lock(m_gateMutex);
        m_tickOpen = false;
        m_actionOpen = false;
        m_grantTaken.store(false);
        m_granted = 0;
        m_stuck.clear();
    }
    {
        std::lock_guard<std::mutex> lock(m_sleepMutex);
        m_hung.clear();
    }
    m_hungTask.store(HungTask::WATCHDOG);
    m_cuts.store(0);
    while (this->wakeSleeper(true)) {
    }
    m_jobs.store(0);
    m_instantNs.store(0);
    m_processorNs = 0;
    m_lowestFirst.store(false);
    {
        std::lock_guard<std::mutex> lock(m_taskMutex);
        m_tasks.clear();
        m_simulationTasks.clear();
    }
    m_awaiting.store(false);
    m_lastAwait.store(0);
    m_cutSaid.store(false);
    m_ahead.store(0);
    m_aheadBase.store(0);
    m_pacedNs.store(0);
    m_late.clear();
    {
        std::lock_guard<std::mutex> lock(m_inboundMutex);
        m_inbound.clear();
    }
    Activity::get().reset();
    m_rate.store(1.0);
    m_hasTickSource.store(false);
    {
        std::lock_guard<std::mutex> lock(m_clockMutex);
        m_clocks.clear();
    }
    m_tickPeriodNs.store(0);
    m_measuredPeriodNs.store(0);
    m_lastTickValid = false;
    Power::get().reset();
    Storage::get().reset();
    Bus::get().reset();
    Bus::get().setObserver(this);
}

// ----------------------------------------------------------------------
// Time
// ----------------------------------------------------------------------

void Control::onTick() {
    // Stepped time: the tick is timed from here until finishTick() finds its work finished
    m_tickTimed = m_stepped.load();
    if (m_tickTimed) {
        m_tickStarted = Clock::now();
    }
    Memory::get().tell();
    Processor::get().tell();
    // Whatever the last tick caused should be finished by now. In real time nothing waits
    // for that: counted here, it says how far a deployment is from being steppable.
    if (Activity::get().pendingElsewhere() > 0) {
        m_busyTicks++;
    }
    // The tick is work itself, from here until its source has cycled the rate groups
    Activity::Scope tickWork;
    const std::uint64_t tick = ++m_tick;
    m_cuts.store(0);
    m_grantTaken.store(false);
    Boot::get().page().tick.store(tick);
    Bus::get().setTick(tick);

    std::vector<Fault> expired;
    Bus::get().expireFaults(tick, expired);
    for (const Fault& fault : expired) {
        this->post(SimEvent::FAULT_EXPIRED, fault.endpoint, faultKindName(fault.kind), fault.id, fault.hits);
    }
    if (!expired.empty()) {
        this->keepFaults();
    }

    if (m_lockstep.load()) {
        // What the other elements sent before this tick's instant, and only that: what they
        // send at the same instant, while this element ticks too, belongs to the next tick
        std::vector<Inbound*> inbound;
        {
            std::lock_guard<std::mutex> lock(m_inboundMutex);
            inbound = m_inbound;
        }
        const std::uint64_t now = this->elapsedNs();
        const auto limit = Clock::now() + std::chrono::milliseconds(m_stepLimitMs.load());
        for (Inbound* link : inbound) {
            const std::string late = link->deliverDue(now, limit);
            if (!late.empty()) {
                m_late += (m_late.empty() ? "" : "; ") + late;
            }
        }
    }

    this->scenarioRun();

    Power::get().onTick();
    std::vector<Model*> models;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        for (const auto& entry : m_models) {
            models.push_back(entry.second);
        }
    }
    for (Model* model : models) {
        if (Power::get().powered(model)) {
            model->onTick(tick);
        }
    }
    this->notifyListeners(false);
    this->grantClocks();

    // The last tick of a `step`: pause here, so that the next tick is not taken. A pause,
    // a resume or another step that arrives meanwhile sets the target itself.
    std::uint64_t until = m_stepUntil.load();
    if (until != 0 && tick >= until && m_stepUntil.compare_exchange_strong(until, 0)) {
        m_paused.store(true);
        this->post(SimEvent::PAUSED, "", "", static_cast<std::uint32_t>(tick));
    }
    this->saveRun();
}

// ----------------------------------------------------------------------
// Reboots
// ----------------------------------------------------------------------

namespace {

std::uint64_t micro(double value) {
    return static_cast<std::uint64_t>(value * 1e6 + 0.5);
}

}  // namespace

void Control::saveRun() {
    BootPage& page = Boot::get().page();
    page.periodNs.store(this->tickPeriodNs());
    page.stepUntil.store(m_stepUntil.load());
    page.paused.store(m_paused.load() ? 1 : 0);
    page.stepped.store(m_stepped.load() ? 1 : 0);
    page.lockstep.store(m_lockstep.load() ? 1 : 0);
    page.rateMicro.store(micro(m_rate.load()));
    page.steppedRateMicro.store(micro(m_steppedRate.load()));
    page.clockOffsetNs.store(m_clockOffsetNs.load());
}

void Control::keepAction(const JsonObj& action) {
    const std::string op = action.str("op");
    if (!staysSet(op) || !(Boot::get().supervised() || Power::get().any())) {
        return;
    }
    std::string key = op;
    for (const char* field : {"endpoint", "model", "key", "addr", "reg", "offset", "supply"}) {
        if (action.has(field)) {
            key += "|" + action.str(field);
        }
    }
    Power::get().keepAction(key, action);
    // What a plant sets, or the ground, comes again by itself
    if (!Boot::get().supervised() || action.has("via")) {
        return;
    }
    JsonObj kept = action;
    kept.remove("id");
    kept.remove("tick");
    kept.remove("time");
    Boot::get().keep(key, kept);
}

void Control::keepFaults() {
    Storage::get().faultsChanged();
    if (!Boot::get().supervised()) {
        return;
    }
    const std::vector<Fault> faults = Bus::get().faults();
    std::lock_guard<std::mutex> lock(m_rebootMutex);
    std::set<std::uint32_t> armed;
    for (const Fault& fault : faults) {
        JsonObj kept;
        kept.set("op", "fault_set").set("endpoint", fault.endpoint).set("kind", faultKindName(fault.kind));
        kept.set("dir", faultDirName(fault.dir)).setNum("arg", fault.arg).setNum("count", fault.count);
        kept.setNum("until", static_cast<std::int64_t>(fault.expireTick));
        Boot::get().keep("fault|" + std::to_string(fault.id), kept);
        (void)armed.insert(fault.id);
    }
    for (const std::uint32_t id : m_keptFaults) {
        if (armed.count(id) == 0) {
            Boot::get().drop("fault|" + std::to_string(id));
        }
    }
    m_keptFaults = armed;
}

void Control::restoreFault(const JsonObj& kept) {
    Fault fault;
    const std::uint64_t tick = m_tick.load();
    fault.expireTick = kept.unum("until");
    if (!faultKindFromName(kept.str("kind"), fault.kind) || !faultDirFromName(kept.str("dir", "both"), fault.dir) ||
        (fault.expireTick != 0 && fault.expireTick <= tick)) {
        return;  // it wore off while the computer was down
    }
    // Not through faultSet(): the endpoints and tasks it checks for may not be there yet
    fault.endpoint = kept.str("endpoint");
    fault.arg = static_cast<std::uint32_t>(kept.num("arg"));
    fault.count = static_cast<std::uint32_t>(kept.num("count"));
    const std::uint32_t id = Bus::get().addFault(fault);
    this->post(SimEvent::FAULT_ARMED, fault.endpoint, faultKindName(fault.kind), id, fault.arg);
    JsonObj action = kept;
    action.remove("kept");
    action.remove("until");
    action.remove("tick");
    action.setNum("ticks", static_cast<std::int64_t>(fault.expireTick != 0 ? fault.expireTick - tick : 0));
    this->recordAction(action);
}

void Control::resumeRun(std::uint64_t tick, bool clockEpoch) {
    const BootPage& before = Boot::get().before();
    m_measuredPeriodNs.store(before.periodNs.load());
    m_tick.store(tick);
    m_bootTick.store(tick);
    Boot::get().page().tick.store(tick);
    Bus::get().setTick(tick);
    // Before stepped time begins, which takes the simulated time it starts at for the monotonic clock
    this->setStepped(before.stepped.load() != 0);
    if (before.lockstep.load() != 0) {
        this->setLockstep(true);
    }
    const double rate = static_cast<double>(before.rateMicro.load()) / 1e6;
    m_rate.store(rate > 0.0 ? rate : 1.0);
    m_steppedRate.store(static_cast<double>(before.steppedRateMicro.load()) / 1e6);
    const std::uint64_t until = before.stepUntil.load();
    m_paused.store(before.paused.load() != 0 || (until != 0 && until <= tick));
    m_stepUntil.store(until > tick ? until : 0);
    if (clockEpoch) {
        const std::uint64_t base = m_stepped.load() ? this->simTimeNs() : hostRealtimeNs();
        m_clockOffsetNs.store(static_cast<std::int64_t>(m_epochSeconds.load() * 1000000000ull) -
                              static_cast<std::int64_t>(base));
    } else {
        m_clockOffsetNs.store(before.clockOffsetNs.load());
    }
    this->saveRun();
}

void Control::booted() {
    this->post(SimEvent::BOOTED, "", Boot::get().cause(), static_cast<std::uint32_t>(Boot::get().number()));
    std::fprintf(stderr, "[WSTS] boot %llu at tick %llu (%s: %s)\n",
                 static_cast<unsigned long long>(Boot::get().number()), static_cast<unsigned long long>(m_tick.load()),
                 bootKindName(Boot::get().kind()), Boot::get().cause().c_str());
}

void Control::resumeWorld() {
    t_kept = true;  // a journal that replays has them from the boot that set them
    for (const JsonObj& kept : Boot::get().takeKept()) {
        if (kept.str("op") == "fault_set") {
            this->restoreFault(kept);
            continue;
        }
        JsonObj action = kept;
        action.remove("kept");
        std::string error;
        if (!this->exec(action, error)) {
            std::fprintf(stderr, "[WSTS] boot %llu: %s failed: %s\n",
                         static_cast<unsigned long long>(Boot::get().number()), action.str("op").c_str(), error.c_str());
        }
    }
    t_kept = false;
    this->keepFaults();
    Boot::get().settleKept();
    Storage::get().rollBack();   // what flight software finds in its files, before it starts
    this->restoreDevices();  // over the parameters, and under what a scenario set meanwhile
    this->scenarioResume();
}

std::map<std::string, Model*> Control::models() {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_models;
}

void Control::saveDevices() {
    if (!Boot::get().supervised() || m_devicesSaved.exchange(true)) {
        return;
    }
    Boot::get().saveDevices();
    for (const auto& entry : this->models()) {
        JsonObj state;
        if (entry.second->save(state)) {
            Boot::get().saveDevice(entry.first, state);
        }
    }
}

void Control::restoreDevices() {
    const Boot& boot = Boot::get();
    if (boot.kind() == BootKind::POWER_CYCLE) {
        return;  // the devices' power went too
    }
    const auto number = static_cast<unsigned long long>(boot.number());
    if (!boot.devicesSaved()) {
        const std::string text = "what the devices held was lost with the last boot: they start afresh";
        std::fprintf(stderr, "[WSTS] boot %llu: %s\n", number, text.c_str());
        this->post(SimEvent::LOG, "", text);
        return;
    }
    std::string kept;
    std::string afresh;
    std::string off;
    for (const auto& entry : this->models()) {
        if (Power::get().unpowered(entry.first)) {
            off += (off.empty() ? "" : ", ") + entry.first;  // its supply's pin fell with the computer
            continue;
        }
        const auto found = boot.devices().find(entry.first);
        if (found == boot.devices().end()) {
            afresh += (afresh.empty() ? "" : ", ") + entry.first;
        } else if (!found->second.keys().empty()) {
            entry.second->restore(found->second);
            kept += (kept.empty() ? "" : ", ") + entry.first;
        }
    }
    if (!kept.empty()) {
        std::fprintf(stderr, "[WSTS] boot %llu: devices that kept what they held: %s\n", number, kept.c_str());
    }
    if (!off.empty()) {
        std::fprintf(stderr, "[WSTS] boot %llu: devices that lost their power, since the computer's pins fell: %s\n",
                     number, off.c_str());
    }
    if (!afresh.empty()) {
        std::fprintf(stderr, "[WSTS] boot %llu: devices that start afresh, though the reset left them powered (their "
                             "models do not save what they hold: Wsts::Model::save): %s\n", number, afresh.c_str());
    }
}

void Control::bootModels() {
    for (const auto& entry : this->models()) {
        entry.second->onBoot(Boot::get().kind());
    }
}

void Control::requestReboot(BootKind kind, const std::string& cause) {
    {
        std::lock_guard<std::mutex> lock(m_rebootMutex);
        m_rebootCause = cause;
        m_rebootKind = kind;
    }
    Boot::get().rebootCause(cause);
    this->post(SimEvent::LOG, "", std::string(bootKindName(kind)) + " (" + cause + ")" +
                                      (Boot::get().supervised() ? "" : ": nothing here starts the simulation again"));
    m_reboot.store(true);
}

void Control::rebootNow(BootKind kind, const std::string& cause) {
    Boot::get().rebootCause(cause);
    std::fprintf(stderr, "[WSTS] %s (%s) at tick %llu%s\n", bootKindName(kind), cause.c_str(),
                 static_cast<unsigned long long>(m_tick.load()),
                 Boot::get().supervised() ? "" : ": nothing here starts the simulation again");
    this->leave(kind);
}

void Control::switchOff(const std::string& how) {
    std::fprintf(stderr, "[WSTS] flight software switched the computer off (%s) at tick %llu\n", how.c_str(),
                 static_cast<unsigned long long>(m_tick.load()));
    this->endProcess();
}

void Control::endProcess() {
    (void)LastCall::run();
    (void)std::fflush(nullptr);
    ::_exit(0);
}

void Control::leave(BootKind kind) {
    Boot::get().page().rebootKind.store(static_cast<std::uint64_t>(kind));
    this->endNow(Boot::EXIT_CODE, kind != BootKind::POWER_CYCLE);
}

void Control::endNow(int code, bool keepDevices) {
    // The log is flight software's output in blocks: what is in one is not lost. Written by a
    // thread of its own, as the devices are, since a thread that ended in the middle of printing,
    // or of an access to a device, may hold it up
    static std::atomic<bool> saved{false};
    static std::atomic<bool> never{false};
    std::thread([code, keepDevices]() {
        if (keepDevices) {
            Control::get().saveDevices();
        }
        saved.store(true);
        (void)std::fflush(nullptr);
        ::_exit(code);
    }).detach();
    (void)LastCall::wait(saved, LastCall::LIMIT_MS);
    (void)LastCall::wait(never, 1000);
    ::_exit(code);
}

void Control::powerOff() {
    // Whoever asked hears that it was taken, and in real time what is on its way out (a command's
    // response) goes; a second at most
    const auto limit = Clock::now() + std::chrono::seconds(1);
    while (m_powerOffHeld.load() > 0 && Clock::now() < limit) {
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    if (!m_stepped.load()) {
        (void)Activity::get().waitQuiescent(std::chrono::milliseconds(200));
    }
    BootKind kind;
    {
        std::lock_guard<std::mutex> lock(m_rebootMutex);
        kind = m_rebootKind;
    }
    this->leave(kind);
}

// ----------------------------------------------------------------------
// Stepped time
// ----------------------------------------------------------------------

void Control::setStepLimit(std::uint32_t milliseconds) {
    m_stepLimitMs.store(milliseconds);
    // Before the tick is given up: a thread that never waits for a message then lets others
    // go on, and the tick may still finish
    Activity::get().setTurnLimit(std::chrono::milliseconds(milliseconds / 2));
}

void Control::setStepped(bool stepped) {
    const std::uint64_t ahead = this->monotonicAheadNs();
    if (m_stepped.exchange(stepped) == stepped) {
        return;
    }
    m_aheadBase.store(static_cast<std::int64_t>(this->instantNs()) - static_cast<std::int64_t>(ahead) -
                      static_cast<std::int64_t>(m_pacedNs.load()));
    m_steppedRate.store(0.0);
    {
        std::lock_guard<std::mutex> lock(m_gateMutex);
        m_stuck.clear();
    }
    m_gate.notify_all();
    if (!stepped) {
        this->setLockstep(false);
    }
    // In stepped time flight code runs on one thread at a time, in a fixed order
    Activity::get().setExclusive(stepped);
    while (!stepped && this->wakeSleeper()) {
        // What is left of a delay is not waited for
    }
    this->post(SimEvent::LOG, "", stepped ? "stepped time: a tick is taken when the last one is finished"
                                          : "real time: ticks are paced by the wall clock");
}

std::uint64_t Control::simTimeNs() const {
    return m_epochSeconds.load() * 1000000000ull + this->instantNs();
}

std::uint64_t Control::instantNs() const {
    return std::max(this->elapsedNs(), m_instantNs.load());
}

std::uint64_t Control::monotonicAheadNs() {
    std::uint64_t ahead = m_ahead.load();
    if (!m_stepped.load()) {
        return ahead;
    }
    const std::int64_t now = static_cast<std::int64_t>(this->instantNs()) - m_aheadBase.load() -
                             static_cast<std::int64_t>(m_pacedNs.load());
    const std::uint64_t reached = now > 0 ? static_cast<std::uint64_t>(now) : 0;
    while (ahead < reached && !m_ahead.compare_exchange_weak(ahead, reached)) {
    }
    return std::max(ahead, reached);
}

// ----------------------------------------------------------------------
// Delays in simulated time
// ----------------------------------------------------------------------

bool Control::stepperPresent() const {
    if (!m_startedUp.load() || m_stopping.load() || this->tickPeriodNs() == 0) {
        return false;
    }
    if (m_awaiting.load() || m_tickTaken.load()) {
        return true;
    }
    // Between two calls of the tick source, or it has been stopped
    const std::int64_t now = std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now().time_since_epoch()).count();
    return now - m_lastAwait.load() < 1000000000ll;
}

bool Control::delay(std::uint64_t nanoseconds) {
    Activity& activity = Activity::get();
    if (!m_stepped.load() || !activity.taskThread() || activity.outsideTurn() || !this->stepperPresent()) {
        return false;
    }
    Sleeper self;
    this->sleep(self, [this, &self, nanoseconds]() {
        self.dueNs = this->instantNs() + std::max(nanoseconds, std::uint64_t(SHORTEST_DELAY_NS));
    });
    return true;
}

void Control::sleep(Sleeper& self, const std::function<void()>& enlist) {
    Activity& activity = Activity::get();
    const std::uint32_t depth = activity.turnDepth();
    const std::uint64_t rank = activity.rank();
    // First, so that work is outstanding until this one is among the sleepers: with nothing
    // outstanding in between, the tick could finish without it, and wake it a tick late
    activity.begin();
    activity.releaseHeld();
    self.parked = activity.park();
    {
        std::lock_guard<std::mutex> lock(m_sleepMutex);
        enlist();
        self.order = m_sleeps++;
        m_sleepers.push_back(&self);
        m_jobs += self.job ? 1 : 0;
    }
    activity.end();
    const Activity::Ready ready = [&self]() { return self.woken.load(); };
    const bool turn = activity.awaitTurn(rank, ready);
    bool woken = false;
    {
        // Taken also when it was woken: whoever woke it is done with it then
        std::lock_guard<std::mutex> lock(m_sleepMutex);
        const auto found = std::find(m_sleepers.begin(), m_sleepers.end(), &self);
        woken = found == m_sleepers.end();
        if (!woken) {
            m_sleepers.erase(found);
            m_jobs -= self.job ? 1 : 0;
        }
    }
    if (woken) {
        activity.hold();  // the piece it was woken with: until it waits again
    } else {
        activity.unpark(self.parked);  // the end of stepped time came first
    }
    if (turn) {
        activity.restoreTurn(depth);
    }
}

void Control::runProcessorLocked() {
    const std::uint64_t now = this->instantNs();
    std::uint64_t passed = now > m_processorNs ? now - m_processorNs : 0;
    m_processorNs = now;
    while (passed > 0) {
        Sleeper* running = nullptr;
        for (Sleeper* sleeper : m_sleepers) {
            if (sleeper->job && sleeper->remainingNs > 0 && !this->starvedLocked(sleeper->urgency) &&
                (running == nullptr || sleeper->urgency < running->urgency ||
                 (sleeper->urgency == running->urgency && sleeper->order < running->order))) {
                running = sleeper;
            }
        }
        if (running == nullptr) {
            return;
        }
        const std::uint64_t spent = std::min(passed, running->remainingNs);
        running->remainingNs -= spent;
        passed -= spent;
    }
}

Control::Sleeper* Control::firstSleeperLocked(bool any) {
    this->runProcessorLocked();
    Sleeper* delayed = nullptr;
    Sleeper* running = nullptr;
    for (Sleeper* sleeper : m_sleepers) {
        if (sleeper->job && !any && this->starvedLocked(sleeper->urgency)) {
            continue;  // a task in a loop without end has the processor
        }
        Sleeper*& best = sleeper->job ? running : delayed;
        const std::uint64_t rank = sleeper->job ? sleeper->urgency : sleeper->dueNs;
        const std::uint64_t bestRank = best == nullptr ? 0 : (sleeper->job ? best->urgency : best->dueNs);
        if (best == nullptr || rank < bestRank || (rank == bestRank && sleeper->order < best->order)) {
            best = sleeper;
        }
    }
    if (running != nullptr) {
        running->dueNs = m_processorNs + running->remainingNs;
    }
    if (delayed == nullptr || running == nullptr) {
        return delayed == nullptr ? running : delayed;
    }
    return running->dueNs < delayed->dueNs ? running : delayed;
}

bool Control::nextSleeper(std::uint64_t beforeNs, std::uint64_t& dueNs) {
    std::lock_guard<std::mutex> lock(m_sleepMutex);
    const Sleeper* first = this->firstSleeperLocked();
    if (first == nullptr || first->dueNs >= beforeNs) {
        return false;
    }
    dueNs = first->dueNs;
    return true;
}

bool Control::wakeSleeper(bool any, bool abandoned) {
    {
        std::lock_guard<std::mutex> lock(m_sleepMutex);
        if (abandoned && this->stepperPresent()) {
            return false;  // there is one again since the caller looked, and it ends the delays in their order
        }
        Sleeper* sleeper = this->firstSleeperLocked(any);
        if (sleeper == nullptr) {
            return false;
        }
        m_sleepers.erase(std::find(m_sleepers.begin(), m_sleepers.end(), sleeper));
        m_jobs -= sleeper->job ? 1 : 0;
        // At work from here until it waits again, and what it left in the middle counts again
        Activity::get().begin();
        Activity::get().unpark(sleeper->parked);
        sleeper->woken.store(true);
    }
    Activity::get().poke();
    return true;
}

// ----------------------------------------------------------------------
// Slowed tasks
// ----------------------------------------------------------------------

void Control::addTask(const std::string& name) {
    std::lock_guard<std::mutex> lock(m_taskMutex);
    m_tasks.insert(name);
}

void Control::addSimulationTask(const std::string& name) {
    std::lock_guard<std::mutex> lock(m_taskMutex);
    m_simulationTasks.insert(name);
}

void Control::spendTaskTime(const std::string& name) {
    {
        std::lock_guard<std::mutex> lock(m_taskMutex);
        if (m_simulationTasks.count(name) != 0) {
            return;
        }
    }
    const std::uint64_t cost = Bus::get().tasksSlowed() ? Bus::get().slowTask(name) * 1000ull : 0;
    Activity& activity = Activity::get();
    if (!m_stepped.load()) {
        // Real time: the task keeps its processor busy for as long, by its own processor time (the
        // host may give the processor to another meanwhile)
        struct timespec at = {0, 0};
        const auto spent = [&at]() {
            (void)::clock_gettime(CLOCK_THREAD_CPUTIME_ID, &at);
            return static_cast<std::uint64_t>(at.tv_sec) * 1000000000ull + static_cast<std::uint64_t>(at.tv_nsec);
        };
        if (cost > 0) {
            const std::uint64_t end = spent() + cost;
            while (spent() < end && !m_stopping.load() && !m_stepped.load()) {
            }
        }
        return;
    }
    if (!activity.taskThread() || activity.outsideTurn() || !this->stepperPresent()) {
        return;
    }
    Sleeper self;
    self.job = true;
    self.remainingNs = cost;
    self.urgency = this->urgencyOf(activity.taskPriority());
    if (cost == 0) {
        // Nothing to spend: it waits only for a task at least as urgent that has the processor
        std::lock_guard<std::mutex> lock(m_sleepMutex);
        if (!this->starvedLocked(self.urgency) &&
            std::none_of(m_sleepers.begin(), m_sleepers.end(), [&self](const Sleeper* sleeper) {
                return sleeper->job && sleeper->urgency <= self.urgency;
            })) {
            return;
        }
    }
    this->sleep(self, [this]() { this->runProcessorLocked(); });  // up to now, without this one
}

std::uint64_t Control::urgencyOf(std::uint64_t priority) const {
    return (priority == Activity::NO_PRIORITY || m_lowestFirst.load()) ? priority
                                                                      : Activity::NO_PRIORITY - 1 - priority;
}

// ----------------------------------------------------------------------
// Tasks that hang
// ----------------------------------------------------------------------

bool Control::parseHungTask(const std::string& text, HungTask& what) {
    if (text == "watchdog") {
        what = HungTask::WATCHDOG;
    } else if (text == "stop") {
        what = HungTask::STOP;
    } else if (text == "go_on") {
        what = HungTask::GO_ON;
    } else {
        return false;
    }
    return true;
}

std::string Control::hung() {
    std::lock_guard<std::mutex> lock(m_sleepMutex);
    std::map<std::string, std::uint64_t> named;  // by name, not by thread: the same in every run
    for (const auto& entry : m_hung) {
        named[entry.second.name] = entry.second.tick;
    }
    std::string text;
    for (const auto& entry : named) {
        text += (text.empty() ? "" : ", ") + entry.first + " since tick " + std::to_string(entry.second);
    }
    return text;
}

std::size_t Control::firstHung(std::string& name) {
    std::lock_guard<std::mutex> lock(m_sleepMutex);
    const HungTaskInfo* first = nullptr;
    for (const auto& entry : m_hung) {
        if (first == nullptr || entry.second.order < first->order) {
            first = &entry.second;
        }
    }
    name = first == nullptr ? "" : first->name;
    return m_hung.empty() ? 0 : m_hung.size() - 1;
}

bool Control::starvedLocked(std::uint64_t urgency) const {
    return std::any_of(m_hung.begin(), m_hung.end(), [urgency](const std::pair<const void* const, HungTaskInfo>& entry) {
        return entry.second.running && entry.second.urgency <= urgency;
    });
}

bool Control::giveUpHung() {
    const HungTask what = m_hungTask.load();
    if (!m_stepped.load() || m_stopping.load() || what == HungTask::STOP) {
        return false;
    }
    if (what == HungTask::WATCHDOG) {
        std::map<std::string, Model*> models;
        {
            std::lock_guard<std::mutex> lock(m_mutex);
            models = m_models;
        }
        if (std::none_of(models.begin(), models.end(), [](const std::pair<const std::string, Model*>& entry) {
                return entry.second->watches();
            })) {
            return false;
        }
    }
    const std::vector<Activity::Hung> tasks = Activity::get().giveUp();
    if (tasks.empty()) {
        return false;
    }
    for (const Activity::Hung& task : tasks) {
        // One without a priority shares the processor with the others, as on Linux
        HungTaskInfo info;
        info.name = task.name;
        info.tick = m_tick.load();
        info.order = m_givenUp++;
        info.running = task.running && task.priority != Activity::NO_PRIORITY;
        info.urgency = this->urgencyOf(task.priority);
        {
            std::lock_guard<std::mutex> lock(m_sleepMutex);
            m_jobs += info.running ? 1 : 0;
            m_hung[task.thread] = info;
        }
        const std::string said = "stepped time: " + task.name + " hangs: it " + task.doing +
                                 ". Simulated time goes on without it";
        std::fprintf(stderr, "[WSTS] %s from tick %llu on\n", said.c_str(), static_cast<unsigned long long>(info.tick));
        this->post(SimEvent::LOG, "", said);
    }
    return true;
}

void Control::cameBack(const void* thread) {
    std::string name;
    {
        std::lock_guard<std::mutex> lock(m_sleepMutex);
        const auto found = m_hung.find(thread);
        if (found == m_hung.end()) {
            return;
        }
        name = found->second.name;
        m_jobs -= found->second.running ? 1 : 0;
        m_hung.erase(found);
    }
    std::fprintf(stderr, "[WSTS] stepped time: %s, which hung, has come back in tick %llu. When it did depends on the "
                         "host: two runs may differ\n",
                 name.c_str(), static_cast<unsigned long long>(m_tick.load()));
    this->post(SimEvent::LOG, "", "stepped time: " + name + ", which hung, has come back");
}

bool Control::finishWork(Clock::time_point& limit) {
    bool finished = this->waitFinished(limit);
    while (!finished && this->giveUpHung()) {
        limit = this->stepLimit();
        finished = this->waitFinished(limit);
    }
    return finished;
}

void Control::watch(bool stalled) {
    if (!m_stepped.load()) {
        return;
    }
    if (!this->stepperPresent()) {
        // The tick source has been stopped, or the deployment stops: no tick will end a delay
        while (this->wakeSleeper(true, true)) {
        }
        std::string name;
        (void)this->firstHung(name);
        const auto now = Clock::now();
        if (name.empty() || !m_left) {
            m_left = !name.empty();
            m_leftSince = now;
        } else if (now - m_leftSince >= std::chrono::milliseconds(STOP_LIMIT_MS)) {
            // Its tear-down joins every task, and this one never ends
            std::fprintf(stderr, "[WSTS] the deployment cannot stop in good order, since %s hangs: it ends here\n",
                         name.c_str());
            this->recordStop();
            std::_Exit(0);
        }
        return;
    }
    m_left = false;
    // Not without end: when that does not help, a task hangs, and the others are to go on as if they
    // had not been woken early all that time
    if (stalled && m_cuts.load() < MOST_CUTS && this->wakeSleeper() && ++m_cuts > 0 && !m_cutSaid.exchange(true)) {
        // What is to be finished waits for something a sleeping task has (a lock it holds, room
        // in its queue), and simulated time stands until it is finished: the task goes on now
        std::fprintf(stderr, "[WSTS] stepped time: tick %llu waits for a task that is in a delay; the delay is cut "
                             "short so that the tick can finish (said once)\n",
                     static_cast<unsigned long long>(m_tick.load()));
    }
}

std::uint64_t Control::elapsedNs() const {
    return m_tick.load() * this->tickPeriodNs();
}

std::uint64_t Control::uptimeNs() const {
    return (m_tick.load() - m_bootTick.load()) * this->tickPeriodNs();
}

std::uint64_t Control::sendTimeNs() const {
    const std::uint64_t now = this->elapsedNs();
    const bool betweenTicks = m_actionHeld.load() || m_grantTaken.load();
    return (m_lockstep.load() && betweenTicks) ? now + this->tickPeriodNs() : now;
}

std::uint64_t Control::sendInstantNs() const {
    const std::uint64_t now = this->sendTimeNs();
    return m_lockstep.load() ? std::max(now, m_instantNs.load()) : now;
}

void Control::setLockstep(bool lockstep) {
    if (lockstep) {
        this->setStepped(true);
    }
    if (m_lockstep.exchange(lockstep) == lockstep) {
        return;
    }
    {
        std::lock_guard<std::mutex> lock(m_gateMutex);
        m_granted = 0;
    }
    m_gate.notify_all();
    if (!lockstep) {
        // Nothing holds what the links brought in any more: it goes to flight software now
        std::vector<Inbound*> inbound;
        {
            std::lock_guard<std::mutex> lock(m_inboundMutex);
            inbound = m_inbound;
        }
        for (Inbound* link : inbound) {
            (void)link->deliverDue(UINT64_MAX, Clock::now());
        }
    }
    this->post(SimEvent::LOG, "", lockstep ? "lockstep: a tick is taken when the system's conductor grants one"
                                           : "lockstep ended: this element takes its own ticks");
}

bool Control::grant(std::uint64_t ticks) {
    {
        std::lock_guard<std::mutex> lock(m_gateMutex);
        if (!m_lockstep.load()) {
            return false;
        }
        m_granted += ticks;
    }
    m_gate.notify_all();
    return true;
}

bool Control::awaitGranted(std::chrono::milliseconds timeout) {
    std::unique_lock<std::mutex> lock(m_gateMutex);
    return m_gate.wait_for(lock, timeout, [this]() { return m_granted == 0 && !m_tickOpen; });
}

void Control::addInbound(Inbound* inbound) {
    std::lock_guard<std::mutex> lock(m_inboundMutex);
    if (std::find(m_inbound.begin(), m_inbound.end(), inbound) == m_inbound.end()) {
        m_inbound.push_back(inbound);
    }
}

void Control::removeInbound(Inbound* inbound) {
    std::lock_guard<std::mutex> lock(m_inboundMutex);
    m_inbound.erase(std::remove(m_inbound.begin(), m_inbound.end(), inbound), m_inbound.end());
}

namespace {

int realtimeBySystemCall(clockid_t clock, struct timespec* time) {
    return static_cast<int>(::syscall(SYS_clock_gettime, clock, time));
}

std::atomic<Control::HostClockReader> g_hostClockReader{&realtimeBySystemCall};

std::uint64_t addSigned(std::uint64_t base, std::int64_t delta) {
    if (delta < 0) {
        const std::uint64_t back = static_cast<std::uint64_t>(-(delta + 1)) + 1u;
        return back > base ? 0 : base - back;
    }
    return base + static_cast<std::uint64_t>(delta);
}

}  // namespace

void Control::setHostClockReader(HostClockReader reader) {
    g_hostClockReader.store(reader != nullptr ? reader : &realtimeBySystemCall);
}

std::uint64_t Control::hostRealtimeNs() {
    struct timespec now = {0, 0};
    if (g_hostClockReader.load()(CLOCK_REALTIME, &now) != 0 || now.tv_sec < 0) {
        return 0;
    }
    return static_cast<std::uint64_t>(now.tv_sec) * 1000000000ull + static_cast<std::uint64_t>(now.tv_nsec);
}

std::uint64_t Control::flightTimeNs() const {
    const std::uint64_t base = m_stepped.load() ? this->simTimeNs() : hostRealtimeNs();
    return addSigned(addSigned(base, m_clockOffsetNs.load()), Processor::get().aheadNs());
}

void Control::setFlightTimeNs(std::uint64_t nanoseconds) {
    const std::uint64_t now = this->flightTimeNs();
    const std::int64_t delta = nanoseconds >= now ? static_cast<std::int64_t>(nanoseconds - now)
                                                  : -static_cast<std::int64_t>(now - nanoseconds);
    this->shiftFlightTime(delta);
}

void Control::shiftFlightTime(std::int64_t deltaNs) {
    if (deltaNs == 0) {
        return;
    }
    const std::int64_t offset = m_clockOffsetNs.fetch_add(deltaNs) + deltaNs;
    Boot::get().page().clockOffsetNs.store(offset);
    char text[160];
    std::snprintf(text, sizeof text,
                  "flight software set its clock by %+.6f s (now %+.6f s from the simulation's); the host's is untouched",
                  static_cast<double>(deltaNs) / 1e9, static_cast<double>(offset) / 1e9);
    this->post(SimEvent::LOG, "", text);
}

std::uint64_t Control::hostDeadlineNs(std::uint64_t flightNs) const {
    if (!m_stepped.load()) {
        // The same clock, moved: exact, whatever the time of the call
        const std::int64_t offset = m_clockOffsetNs.load();
        return addSigned(flightNs, offset == INT64_MIN ? INT64_MAX : -offset);
    }
    // Simulated time: what is left of the wait, from now on the host's clock
    const std::uint64_t now = this->flightTimeNs();
    const std::uint64_t host = hostRealtimeNs();
    return flightNs >= now ? host + (flightNs - now) : host;
}

void Control::flightTime(std::uint32_t& seconds, std::uint32_t& microseconds) const {
    const std::uint64_t nanoseconds = this->flightTimeNs();
    seconds = static_cast<std::uint32_t>(nanoseconds / 1000000000ull);
    microseconds = static_cast<std::uint32_t>((nanoseconds % 1000000000ull) / 1000ull);
}

bool Control::waitSettled(Clock::time_point limit) {
    Activity& activity = Activity::get();
    while (!(activity.pendingElsewhere() == 0 && activity.tasksSettled())) {
        if (Clock::now() >= limit) {
            return false;
        }
        (void)activity.waitQuiescent(std::chrono::milliseconds(1));
        if (activity.pendingElsewhere() == 0) {
            std::this_thread::sleep_for(std::chrono::microseconds(200));  // a task on its way to its queue
        }
    }
    return true;
}

std::string Control::stuck() {
    std::lock_guard<std::mutex> lock(m_gateMutex);
    return m_stuck;
}

bool Control::waitQuiescent(std::chrono::milliseconds timeout) {
    const auto limit = Clock::now() + timeout;
    if (m_stepped.load()) {
        std::unique_lock<std::mutex> lock(m_gateMutex);
        if (!m_gate.wait_until(lock, limit, [this]() { return !m_tickOpen; })) {
            return false;
        }
    }
    const auto left = std::chrono::duration_cast<std::chrono::milliseconds>(limit - Clock::now());
    return Activity::get().waitQuiescent(std::max(left, std::chrono::milliseconds(0)));
}

TickTimes Control::tickTimes() {
    std::lock_guard<std::mutex> lock(m_tickTimesMutex);
    return m_tickTimes;
}

bool Control::awaitTick(std::uint64_t periodUs, Clock::time_point& next, const std::atomic<bool>& quit) {
    m_awaiting.store(true);
    const bool take = this->awaitTickOpen(periodUs, next, quit);
    m_tickTaken.store(take);
    m_lastAwait.store(std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now().time_since_epoch()).count());
    m_awaiting.store(false);
    return take;
}

bool Control::awaitTickOpen(std::uint64_t periodUs, Clock::time_point& next, const std::atomic<bool>& quit) {
    if (m_reboot.load() && !m_lockstep.load() && !m_stopping.load() && !quit.load()) {
        this->powerOff();  // between two ticks. In lockstep the conductor does it, between two instants
    }
    if (!m_stepped.load()) {
        if (m_held.load()) {
            std::this_thread::sleep_for(std::chrono::milliseconds(2));
            next = Clock::now();
            return false;
        }
        // Real time: simulated time advances `rate` times faster than the wall clock
        const double rate = std::max(0.001, m_rate.load());
        next += std::chrono::microseconds(static_cast<std::int64_t>(static_cast<double>(periodUs) / rate));
        const auto now = Clock::now();
        const bool behind = (next < now);
        if (behind) {
            next = now;  // fell behind (host load, long pause): do not burst to catch up
        }
        std::this_thread::sleep_until(next);
        const bool take = !quit.load() && !m_paused.load();
        // A tick taken behind schedule right after another is late: the host did not keep
        // up. One behind after a pause is not.
        if (take && behind && m_lastTickTaken.load()) {
            m_lateTicks++;
        }
        m_lastTickTaken.store(take);
        return take;
    }
    if (!m_startedUp) {
        // The tick source is up: start-up is over, and the tasks may begin. They begin
        // before the first tick, and what they do then (their routines up to the first
        // wait for a message, what start-up left on the queues) is finished before it, so
        // that the first tick meets the same state in every run.
        m_startedUp = true;
        Activity::get().holdTasks(false);
        const auto limit = Clock::now() + std::chrono::milliseconds(m_stepLimitMs.load());
        bool settled = this->waitSettled(limit);
        // Then what the simulation has to say about start-up (Wsts.SimControl's first
        // events and telemetry), before any action from outside can come in
        this->notifyListeners(true);  // not a tick
        settled = this->waitSettled(limit) && settled;
        if (!settled) {
            std::fprintf(stderr, "[WSTS] stepped time: the tasks did not settle within %u ms of start-up (work "
                                 "outstanding: %s); the first tick is taken all the same\n",
                         m_stepLimitMs.load(), Activity::get().holders().c_str());
        }
        m_settled = true;
    }
    if (m_held.load()) {
        std::this_thread::sleep_for(std::chrono::milliseconds(2));
        next = Clock::now();
        return false;
    }
    if (this->scenarioDue()) {
        // A scenario's actions due before the next tick go in between two ticks, as they did
        // when they came from outside and were recorded: a step after a pause takes the same
        // ticks, and injected bytes are handled before the tick, not during it. In lockstep
        // too, before the conductor's grant is waited for: an element's journal replays there
        // (docs/snapshots.md)
        ActionGate gate;
        this->scenarioBetween();
    }
    while (m_scenarioMode == ReplayMode::JOURNAL && this->scenarioDue()) {
        ActionGate gate;  // one for each that had its own when it was recorded
        this->scenarioBetween();
    }
    if (m_reboot.load() && !m_lockstep.load()) {
        next = Clock::now();
        return false;  // it goes down before this tick, whoever asked for it
    }
    if (m_lockstep.load()) {
        // Lockstep: the conductor decides when, not the pause. A granted tick waits for
        // actions from outside like any other.
        std::unique_lock<std::mutex> lock(m_gateMutex);
        const bool granted = m_gate.wait_for(lock, std::chrono::milliseconds(50), [this, &quit]() {
            return quit.load() || !m_lockstep.load() || (m_granted > 0 && !m_actionOpen && m_actionsWaiting == 0);
        });
        if (!granted || quit.load() || !m_lockstep.load() || !m_stepped.load()) {
            next = Clock::now();
            return false;
        }
        // A scenario started while this waited (a restore's journal, started from outside as
        // the run settled) has actions due before this tick: they go first. The grant stays,
        // and the next call applies them and then takes it.
        lock.unlock();
        if (this->scenarioDue()) {
            next = Clock::now();
            return false;
        }
        lock.lock();
        if (quit.load() || !m_lockstep.load() || !(m_granted > 0 && !m_actionOpen && m_actionsWaiting == 0)) {
            next = Clock::now();
            return false;
        }
        m_granted--;
        m_grantTaken.store(true);
        m_tickOpen = true;
    } else if (m_paused.load()) {
        // Nothing to wait for but a step or a resume: look again shortly
        std::this_thread::sleep_for(std::chrono::milliseconds(2));
        next = Clock::now();
        return false;
    } else {
        // Actions from outside go first: a client that pauses a simulation running flat
        // out must not have to win a race against the next tick
        std::unique_lock<std::mutex> lock(m_gateMutex);
        const bool free = m_gate.wait_for(lock, std::chrono::milliseconds(50),
                                          [this]() { return !m_actionOpen && m_actionsWaiting == 0; });
        if (!free || quit.load() || m_paused.load() || !m_stepped.load() || m_reboot.load()) {
            return false;
        }
        m_tickOpen = true;
    }
    // What was done between two ticks is finished before the next one starts, like the
    // work of the last tick (an action waits for its own work, but whatever else reached
    // flight software meanwhile, the ground link's commands for one, is waited for here)
    auto limit = this->stepLimit();
    bool finished = this->finishWork(limit);
    // Delays asked for since the last tick was finished (as the tasks began, or in what an
    // action caused) may end before this one's instant
    const std::uint64_t instant = this->elapsedNs() + this->tickPeriodNs();
    std::uint64_t due = 0;
    while (finished && m_stepped.load() && !m_stopping.load() && this->nextSleeper(instant, due)) {
        m_instantNs.store(std::max(m_instantNs.load(), due));
        (void)this->wakeSleeper();
        finished = this->finishWork(limit);
    }
    const double rate = m_steppedRate.load();
    if (rate > 0.0) {
        // An operator's pace: no faster than this, however quickly ticks finish
        next += std::chrono::microseconds(static_cast<std::int64_t>(static_cast<double>(periodUs) / rate));
        const auto now = Clock::now();
        if (next < now) {
            next = now;
        }
        std::this_thread::sleep_until(next);
        m_pacedNs += static_cast<std::uint64_t>(std::max<std::int64_t>(
            0, std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - now).count()));
    } else {
        next = Clock::now();
    }
    return true;
}

void Control::finishTick() {
    m_lastAwait.store(std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now().time_since_epoch()).count());
    {
        std::lock_guard<std::mutex> lock(m_gateMutex);
        if (!m_tickOpen) {
            m_tickTaken.store(false);
            return;  // real time, or the mode changed while this tick was being taken
        }
    }
    // The tick is finished when nothing it caused is outstanding. This thread's own scopes
    // are not waited for.
    auto limit = this->stepLimit();
    Activity& activity = Activity::get();
    bool finished = this->finishWork(limit);
    // Then what lies within this tick, one by one in the order of the instants: the cycles of
    // the simulation's own clocks, and the ends of the delays flight software's tasks are in
    // (which may ask for the next one, still within this tick)
    std::vector<PendingCycle> cycles;
    cycles.swap(m_cycles);
    const std::uint64_t start = this->elapsedNs();
    const std::uint64_t end = start + this->tickPeriodNs();
    std::size_t nextCycle = 0;
    while (finished && m_stepped.load() && !m_stopping.load()) {
        std::uint64_t due = 0;
        const bool sleeper = this->nextSleeper(end, due);
        if (sleeper && (nextCycle >= cycles.size() || due < start + cycles[nextCycle].offsetNs)) {
            m_instantNs.store(std::max(m_instantNs.load(), due));
            (void)this->wakeSleeper();
            finished = this->finishWork(limit);
            continue;
        }
        if (nextCycle >= cycles.size()) {
            break;
        }
        const PendingCycle& cycle = cycles[nextCycle++];
        m_instantNs.store(std::max(m_instantNs.load(), start + cycle.offsetNs));
        bool registered = false;
        {
            std::lock_guard<std::mutex> lock(m_clockMutex);
            registered = std::find(m_clocks.begin(), m_clocks.end(), cycle.clock) != m_clocks.end();
        }
        if (registered) {
            cycle.clock->issue();
            finished = this->finishWork(limit);
        }
    }
    std::string stuck;
    if (!finished && m_stepped.load()) {
        // Something never comes back for its next message: a handler that blocks, or a
        // task that waits on the host. Stop here rather than run on with work piling up.
        stuck = activity.holders();
        if (stuck.empty()) {
            stuck = std::to_string(activity.pendingElsewhere()) + " piece(s) of work outside the queues";
        }
        const std::string blocked = activity.blockedThreads();
        if (!blocked.empty()) {
            stuck += "; " + blocked;
        }
    }
    if (!m_late.empty() && m_lockstep.load()) {
        // A link did not bring what the other element had sent: this tick did not see it,
        // and the run is no longer the same as another
        stuck += (stuck.empty() ? "" : "; ") + m_late;
    }
    m_late.clear();
    if (m_tickTimed && stuck.empty() && m_stepped.load()) {
        // A tick that did not finish is reported as stuck, not timed
        const auto ns = std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - m_tickStarted).count();
        std::lock_guard<std::mutex> lock(m_tickTimesMutex);
        m_tickTimes.add(m_tick.load(), static_cast<std::uint64_t>(std::max<std::int64_t>(0, ns)), this->tickPeriodNs());
    }
    m_tickTimed = false;
    if (!stuck.empty()) {
        {
            // Before the pause shows: whoever sees it paused finds the reason
            std::lock_guard<std::mutex> lock(m_gateMutex);
            m_stuck = stuck;
            m_granted = 0;  // the conductor stops here
        }
        m_stepUntil.store(0);
        m_paused.store(true);
        std::fprintf(stderr, "[WSTS] stepped time: tick %llu did not finish within %u ms (work outstanding: %s). "
                             "The simulation is paused.\n",
                     static_cast<unsigned long long>(m_tick.load()), m_stepLimitMs.load(), stuck.c_str());
        this->post(SimEvent::LOG, "", "stepped time: a tick did not finish, paused: " + stuck);
        this->post(SimEvent::PAUSED, "", "", static_cast<std::uint32_t>(m_tick.load()));
        this->saveRun();
    }
    if (m_stepped.load() && m_paused.load() && (!m_lockstep.load() || !stuck.empty())) {
        // The tick left the simulation paused (the last tick of a step, or one that did not
        // finish): listeners hear of it now, and that is part of the tick. In lockstep a
        // pause is the conductor's, between two instants: an action, which tells them itself.
        this->notifyListeners(true);
        (void)this->waitFinished(Clock::now() + std::chrono::milliseconds(m_stepLimitMs.load()));
    }
    {
        std::lock_guard<std::mutex> lock(m_gateMutex);
        m_tickOpen = false;
    }
    m_tickTaken.store(false);
    m_gate.notify_all();
}

void Control::settleDelivery() {
    Activity& activity = Activity::get();
    if (!activity.exclusive()) {
        return;
    }
    auto limit = this->stepLimit();
    const bool hadTurn = activity.hasTurn();
    const std::uint64_t rank = hadTurn ? activity.rank() : 0;
    if (hadTurn) {
        activity.abandon();  // however often this thread took it: it takes it back once
    }
    while (activity.pendingElsewhere() > 0 && !m_stopping.load()) {
        if (Clock::now() >= limit) {
            if (!this->giveUpHung()) {
                break;
            }
            limit = this->stepLimit();
        }
        (void)activity.waitQuiescent(std::chrono::milliseconds(1));
    }
    if (hadTurn) {
        (void)activity.enter(rank);
    }
}

void Control::beginStop() {
    {
        std::lock_guard<std::mutex> lock(m_gateMutex);
        m_stopping.store(true);
    }
    m_gate.notify_all();
}

Control::ActionGate::ActionGate() : m_held(false) {
    Control& control = Control::get();
    if (!control.m_stepped.load() || control.m_stopping.load()) {
        return;
    }
    std::unique_lock<std::mutex> lock(control.m_gateMutex);
    control.m_actionsWaiting++;
    // Bounded: a tick that cannot finish is reported by its own limit; an action is not
    // held up for ever behind it
    const auto free = [&control]() {
        return (!control.m_tickOpen && !control.m_actionOpen) || control.m_stopping.load();
    };
    std::uint32_t givenUp = control.m_givenUp.load();
    while (!control.m_gate.wait_for(lock, std::chrono::milliseconds(control.m_stepLimitMs.load() + 1000), free) &&
           control.m_givenUp.load() != givenUp) {
        givenUp = control.m_givenUp.load();  // the tick goes on without a task that hangs: it has its limit again
    }
    control.m_actionsWaiting--;
    if (!control.m_tickOpen && !control.m_actionOpen && !control.m_stopping.load()) {
        control.m_actionOpen = true;
        control.m_actionHeld.store(true);
        m_held = true;
        t_gateActions = 0;
    }
    lock.unlock();
    if (m_held) {
        // Between two ticks is not enough: whatever else is under way (start-up, an
        // earlier delivery) is finished first, so that the action meets the same state
        // in every run
        const auto limit = Clock::now() + std::chrono::milliseconds(control.m_stepLimitMs.load());
        // Not in the middle of start-up either: an action that arrives while the tasks are
        // held, or while they are beginning, is applied once they have settled. Where the
        // tasks were let go without a tick (no tick source came), there is nothing to wait for.
        while (!control.m_settled.load() && (Activity::get().holdingTasks() || control.m_startedUp.load()) &&
               Clock::now() < limit) {
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        (void)control.waitSettled(limit);
    }
}

Control::ActionGate::~ActionGate() {
    if (!m_held) {
        return;
    }
    Control& control = Control::get();
    t_gateActions = -1;
    // What the action caused (injected bytes being handled, an interrupt) is part of it,
    // and so is what the simulation has to say about it (SimPaused, FaultArmed): listeners
    // are told now, so that it is said before the next tick and not at some moment after
    control.notifyListeners(true);
    auto limit = control.stepLimit();
    while (Activity::get().pendingElsewhere() > 0 && !control.m_stopping.load()) {
        if (Clock::now() >= limit) {
            if (!control.giveUpHung()) {
                break;
            }
            limit = control.stepLimit();
        }
        (void)Activity::get().waitQuiescent(std::chrono::milliseconds(1));
    }
    {
        std::lock_guard<std::mutex> lock(control.m_gateMutex);
        control.m_actionHeld.store(false);
        control.m_actionOpen = false;
    }
    control.m_gate.notify_all();
}

void Control::onIdle() {
    m_lastTickValid = false;  // the interval across a pause says nothing about the period
    if (m_stepped.load()) {
        // Stepped time: listeners are told at fixed points instead (when start-up has
        // settled, on every tick, after every action, when a tick leaves the simulation
        // paused), not whenever the wall clock lets the tick source look again
        return;
    }
    this->notifyListeners(true);
}

std::uint64_t Control::tickPeriodNs() const {
    const std::uint64_t declared = m_tickPeriodNs.load();
    return (declared != 0) ? declared : m_measuredPeriodNs.load();
}

void Control::grantClocks() {
    const auto now = std::chrono::steady_clock::now();
    const double rate = std::max(0.001, m_rate.load());
    if (m_tickPeriodNs.load() == 0 && m_lastTickValid) {
        // No tick source declared its period: take it from the ticks themselves. Wall
        // time between two ticks, times the time scale, is the simulated time of one.
        const double measured = static_cast<double>(
            std::chrono::duration_cast<std::chrono::nanoseconds>(now - m_lastTick).count()) * rate;
        const std::uint64_t previous = m_measuredPeriodNs.load();
        m_measuredPeriodNs.store(previous == 0 ? static_cast<std::uint64_t>(measured)
                                               : static_cast<std::uint64_t>(0.9 * static_cast<double>(previous) + 0.1 * measured));
    }
    m_lastTick = now;
    m_lastTickValid = true;
    const std::uint64_t period = this->tickPeriodNs();
    if (period == 0) {
        return;
    }
    std::vector<CycleClock*> clocks;
    {
        std::lock_guard<std::mutex> lock(m_clockMutex);
        clocks = m_clocks;
    }
    bool stepperIssues = false;
    if (m_stepped.load()) {
        std::lock_guard<std::mutex> lock(m_gateMutex);
        stepperIssues = m_tickOpen;  // the tick source brackets its ticks: finishTick() will come
    }
    if (stepperIssues) {
        // Stepped time: no clock thread and no wall clock. The cycles of this tick are
        // issued by the stepper, in the order of their instants, each when the one before
        // is finished (finishTick).
        for (std::size_t index = 0; index < clocks.size(); index++) {
            std::vector<std::uint64_t> offsets;
            clocks[index]->schedule(period, offsets);
            for (const std::uint64_t offset : offsets) {
                m_cycles.push_back(PendingCycle{offset, index, clocks[index]});
            }
        }
        std::stable_sort(m_cycles.begin(), m_cycles.end(), [](const PendingCycle& a, const PendingCycle& b) {
            return a.offsetNs != b.offsetNs ? a.offsetNs < b.offsetNs : a.order < b.order;
        });
        return;
    }
    for (CycleClock* clock : clocks) {
        clock->grant(period, rate, now);
    }
}

bool Control::waitFinished(Clock::time_point limit) {
    Activity& activity = Activity::get();
    bool finished = activity.pendingElsewhere() == 0;
    while (!finished && Clock::now() < limit && m_stepped.load()) {
        (void)activity.waitQuiescent(std::chrono::milliseconds(1));
        finished = activity.pendingElsewhere() == 0;
    }
    return finished;
}

void Control::addClock(CycleClock* clock) {
    std::lock_guard<std::mutex> lock(m_clockMutex);
    if (std::find(m_clocks.begin(), m_clocks.end(), clock) == m_clocks.end()) {
        m_clocks.push_back(clock);
    }
}

void Control::removeClock(CycleClock* clock) {
    std::lock_guard<std::mutex> lock(m_clockMutex);
    m_clocks.erase(std::remove(m_clocks.begin(), m_clocks.end(), clock), m_clocks.end());
}

void Control::stopClocks() {
    std::vector<CycleClock*> clocks;
    {
        std::lock_guard<std::mutex> lock(m_clockMutex);
        clocks = m_clocks;
    }
    for (CycleClock* clock : clocks) {
        clock->stop();
    }
}

void Control::notifyListeners(bool paused) {
    std::vector<TickListener> listeners;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        listeners = m_listeners;
    }
    for (const TickListener& listener : listeners) {
        listener(m_tick.load(), paused);
    }
}

void Control::startInternalTicker(std::uint32_t hz) {
    if (m_ticker.joinable() || hz == 0) {
        return;
    }
    m_tickerQuit.store(false);
    this->setTickPeriod(1000000000ull / hz);
    m_ticker = std::thread([this, hz]() {
        Clock::time_point next = Clock::now();
        while (!m_tickerQuit.load()) {
            if (!this->awaitTick(1000000ull / hz, next, m_tickerQuit)) {
                if (!m_tickerQuit.load()) {
                    this->onIdle();
                }
                continue;
            }
            this->onTick();
            this->finishTick();
        }
    });
}

void Control::stopInternalTicker() {
    m_tickerQuit.store(true);
    if (m_ticker.joinable()) {
        m_ticker.join();
    }
}

// ----------------------------------------------------------------------
// Events, models, observation
// ----------------------------------------------------------------------

void Control::post(SimEvent::Code code,
                   const std::string& endpoint,
                   const std::string& text,
                   std::uint32_t a,
                   std::uint32_t b) {
    SimEvent event;
    event.code = code;
    event.endpoint = endpoint;
    event.text = text;
    event.a = a;
    event.b = b;
    EventTap tap;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        if (m_events.size() >= MAX_QUEUED_EVENTS) {
            m_events.pop_front();
        }
        m_events.push_back(event);
        tap = m_eventTap;
    }
    if (tap) {
        tap(event);
    }
}

bool Control::popEvent(SimEvent& event) {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (m_events.empty()) {
        return false;
    }
    event = m_events.front();
    m_events.pop_front();
    return true;
}

void Control::addModel(const std::string& name, Model* model) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_models[name] = model;
}

bool Control::modelGet(const std::string& name, const std::string& key, std::string& value, std::string& error) {
    Model* model = nullptr;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        const auto it = m_models.find(name);
        model = (it == m_models.end()) ? nullptr : it->second;
    }
    if (model == nullptr) {
        error = "unknown model '" + name + "'";
        return false;
    }
    if (!model->get(key, value)) {
        error = "model '" + name + "' has no value '" + key + "' to read";
        return false;
    }
    return true;
}

void Control::addTickListener(TickListener listener) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_listeners.push_back(std::move(listener));
}

void Control::addTelemetrySource(std::function<void()> source) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_telemetrySources.push_back(std::move(source));
}

void Control::publishTelemetrySources() {
    std::vector<std::function<void()>> sources;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        sources = m_telemetrySources;
    }
    for (const auto& source : sources) {
        source();
    }
}

void Control::setRecordTap(RecordTap tap, std::function<bool()> wanted) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_recordTap = std::move(tap);
    m_recordWanted = std::move(wanted);
}

void Control::setEventTap(EventTap tap) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_eventTap = std::move(tap);
}

SimStatus Control::status() {
    SimStatus status;
    status.tick = m_tick.load();
    status.paused = m_paused.load();
    const std::uint64_t until = m_stepUntil.load();
    status.stepping = until > status.tick ? until - status.tick : 0;
    status.counting = Activity::get().counting();
    status.activity = Activity::get().pending();
    status.work = Activity::get().total();
    status.busyTicks = m_busyTicks.load();
    status.turnPassedOn = Activity::get().turnPassedOn();
    status.lateTicks = m_lateTicks.load();
    status.stepped = m_stepped.load();
    status.lockstep = m_lockstep.load();
    status.settled = m_settled.load();
    if (status.lockstep) {
        std::lock_guard<std::mutex> lock(m_gateMutex);
        status.stepping = m_granted;
    }
    status.tickPeriodNs = this->tickPeriodNs();
    status.simSeconds = static_cast<double>(status.tick) * static_cast<double>(status.tickPeriodNs) / 1e9;
    status.clockOffsetNs = m_clockOffsetNs.load();
    status.stuck = this->stuck();
    status.hung = this->hung();
    status.rate = m_rate.load();
    if (m_stepped.load()) {
        status.rate = m_steppedRate.load();  // a limit in stepped time; 0: none
    }
    status.boot = Boot::get().number();
    status.bootKind = Boot::get().kind();
    status.bootCause = Boot::get().cause();
    if (m_reboot.load()) {
        std::lock_guard<std::mutex> lock(m_rebootMutex);
        status.reboot = m_rebootCause;
    }
    status.activeFaults = Bus::get().activeFaults();
    status.scenarioState = m_scenarioState.load();
    status.scenarioStep = m_scenarioNext.load();
    status.scenarioSteps = m_scenarioSize.load();
    // In this order: its steps are taken off the scenario before they are applied
    status.scenarioDue = this->scenarioDue() || m_actionHeld.load();
    status.recording = m_recording.load();
    status.counters = Bus::get().counters();
    return status;
}

void Control::onMemory(bool overflow, const std::string& calls, std::uint32_t bytes, std::uint32_t total) {
    this->post(overflow ? SimEvent::MEMORY_OVERFLOW : SimEvent::MEMORY_LOW, "", calls, bytes, total);
}

void Control::onLatePass(const std::string& what, std::uint32_t us, std::uint32_t periodUs) {
    this->post(SimEvent::LATE_PASS, "", what, us, periodUs);
}

void Control::onRecord(const Record& record) {
    if (record.unanswered) {
        // Once per endpoint and address: a polled device with no model would otherwise give an
        // event per transaction. The counts are in the bus traffic (bus_stats).
        const std::uint64_t at = (record.type == "spi") ? 0 : record.addr;
        bool first = false;
        {
            std::lock_guard<std::mutex> lock(m_mutex);
            first = m_unanswered.emplace(record.endpoint, at).second;
        }
        if (first) {
            const char* kind = (record.type == "i2c")      ? "i2c"
                               : (record.type == "spi")    ? "spi"
                               : (record.type == "pkt_tx") ? "packet"
                                                           : "register";
            this->post(SimEvent::UNANSWERED, record.endpoint, kind, static_cast<std::uint32_t>(at),
                       static_cast<std::uint32_t>(at >> 32));
        }
    }
    RecordTap tap;
    std::function<bool()> wanted;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        tap = m_recordTap;
        wanted = m_recordWanted;
    }
    if (tap && wanted && !wanted()) {
        tap = nullptr;
    }
    if (!tap && !m_recording.load()) {
        return;
    }
    const JsonObj line = record.toJson();
    if (tap) {
        tap(line);
    }
    this->recordLine(line);
}

void Control::onPin(const std::string& endpoint, bool level) {
    Power::get().onPin(endpoint, level);
}

void Control::powerSwitched(const std::string& supply, bool on, const std::string& why) {
    this->post(SimEvent::POWER, supply, why, on ? 1 : 0);
}

void Control::onFaultHit(const Fault& fault, bool first, bool expired) {
    // Report the first application only: a persistent fault on a polled bus would otherwise
    // produce an event per transaction. The running total is in telemetry.
    if (first) {
        this->post(SimEvent::FAULT_TRIGGERED, fault.endpoint, faultKindName(fault.kind), fault.id, fault.hits);
    }
    if (expired) {
        this->post(SimEvent::FAULT_EXPIRED, fault.endpoint, faultKindName(fault.kind), fault.id, fault.hits);
    }
    if (expired || fault.count > 0) {
        this->keepFaults();  // one fewer to go
    }
}

// ----------------------------------------------------------------------
// Actions
// ----------------------------------------------------------------------

bool Control::execLine(const std::string& line, std::string& error) {
    JsonObj action;
    if (!action.parse(line, error)) {
        this->post(SimEvent::ACTION_FAILED, "", error);
        return false;
    }
    return this->exec(action, error);
}

bool Control::exec(const JsonObj& action, std::string& error) {
    const std::string op = action.str("op");
    const bool ok = this->dispatch(action, error);
    if (!ok) {
        this->post(SimEvent::ACTION_FAILED, action.str("endpoint"), op + ": " + error);
        return false;
    }
    this->keepAction(action);
    this->saveRun();
    this->recordAction(action);
    return true;
}

void Control::recordAction(const JsonObj& action) {
    const std::string op = action.str("op");
    // Record what was done so that a recording can be replayed as a scenario. Recorder and
    // scenario management actions are not part of the scenario itself.
    if (op.rfind("record_", 0) != 0 && op.rfind("scenario_", 0) != 0) {
        JsonObj line = action;
        // The number of a client's request is no part of the action: how often a client has asked for the status
        // before depends on the host's timing, and two runs would record different bytes
        line.remove("id");
        // At the tick it takes effect in: a scenario step applied inside a tick, at that
        // tick; an action from outside, between two ticks, at the next one, where a scenario
        // applies it again (before that tick is taken, in stepped time)
        line.setNum("tick", static_cast<std::int64_t>(m_tick.load() + (t_insideTick ? 0 : 1)));
        if (t_kept) {
            line.set("src", "kept");
        }
        line.remove(TOGETHER);
        if (t_gateActions >= 0 && t_gateActions++ > 0) {
            line.setBool(TOGETHER, true);
        }
        RecordTap tap;
        {
            std::lock_guard<std::mutex> lock(m_mutex);
            tap = m_recordTap;
        }
        if (tap) {
            tap(line);
        }
        this->recordLine(line);
    }
}

bool Control::dispatch(const JsonObj& action, std::string& error) {
    const std::string op = action.str("op");
    Bus& bus = Bus::get();

    if (op == "step") {
        if (m_lockstep.load()) {
            error = "in lockstep the system's conductor takes the ticks: step the system (WstsSystem.step, or "
                    "fprime-wsts run --stepped)";
            return false;
        }
        const std::int64_t ticks = action.num("ticks", 1);
        if (ticks < 1 || ticks > 1000000000) {
            error = "ticks must be between 1 and 1000000000";
            return false;
        }
        // Run until the tick count is this much higher, then pause. Counted from the tick
        // the simulation is at: exact from a paused simulation and from a scenario step.
        m_stepUntil.store(m_tick.load() + static_cast<std::uint64_t>(ticks));
        m_paused.store(false);
        this->post(SimEvent::RESUMED, "", "", static_cast<std::uint32_t>(m_tick.load()));
        return true;
    }
    if (op == "pause") {
        m_stepUntil.store(0);
        m_paused.store(true);
        this->post(SimEvent::PAUSED, "", "", static_cast<std::uint32_t>(m_tick.load()));
        return true;
    }
    if (op == "resume") {
        {
            std::lock_guard<std::mutex> lock(m_gateMutex);
            m_stuck.clear();
        }
        m_stepUntil.store(0);
        m_paused.store(false);
        this->post(SimEvent::RESUMED, "", "", static_cast<std::uint32_t>(m_tick.load()));
        return true;
    }
    if (op == "set_stepped") {
        const bool stepped = action.flag("stepped", true);
        this->setStepped(stepped);
        if (action.has("lockstep")) {
            this->setLockstep(stepped && action.flag("lockstep"));
        }
        return true;
    }
    if (op == "set_rate") {
        const double rate = action.real("rate", 0.0);
        if (m_stepped.load()) {
            // In stepped time the rate is a limit for someone who is watching: 0 takes it away
            if (rate != 0.0 && (rate < 0.01 || rate > 1000.0)) {
                error = "rate must be 0 (as fast as it goes) or between 0.01 and 1000";
                return false;
            }
            m_steppedRate.store(rate);
            this->post(SimEvent::RATE_SET, "", action.str("rate"));
            return true;
        }
        if (rate < 0.01 || rate > 1000.0) {
            error = "rate must be between 0.01 and 1000";
            return false;
        }
        m_rate.store(rate);
        this->post(SimEvent::RATE_SET, "", action.str("rate"));
        return true;
    }
    if (op == "fault_set") {
        return this->faultSet(action, error);
    }
    if (op == "fault_clear") {
        const std::string endpoint = action.str("endpoint", "*");
        const std::uint32_t removed = bus.clearFaults(endpoint);
        this->keepFaults();
        this->post(SimEvent::FAULTS_CLEARED, endpoint, "", removed);
        return true;
    }
    if (op == "inject_bytes") {
        return this->injectBytes(action, error);
    }
    if (op == "inject_packet") {
        return this->injectPacket(action, error);
    }
    if (op == "gpio_force") {
        const std::string endpoint = action.str("endpoint");
        if (!bus.known(endpoint)) {
            error = "unknown endpoint '" + endpoint + "'";
            return false;
        }
        const bool level = action.flag("level");
        bus.gpioSetInput(endpoint, level, "inject");
        this->post(SimEvent::INJECTED, endpoint, level ? "gpio high" : "gpio low", 1);
        return true;
    }
    if (op == "i2c_reg_set") {
        const std::string endpoint = action.str("endpoint");
        const auto addr = static_cast<std::uint32_t>(action.num("addr"));
        const auto reg = static_cast<std::uint8_t>(action.num("reg"));
        const auto value = static_cast<std::uint8_t>(action.num("value"));
        if (!bus.i2cPoke(endpoint, addr, reg, value)) {
            error = "no register-addressable I2C device at '" + endpoint + "' address " + std::to_string(addr);
            return false;
        }
        this->post(SimEvent::INJECTED, endpoint, "i2c register", reg, value);
        return true;
    }
    if (op == "reg_set") {
        const std::string endpoint = action.str("endpoint");
        if (!action.has("offset") || !action.has("value")) {
            error = "reg_set needs 'offset' and 'value'";
            return false;
        }
        const std::uint64_t offset = action.unum("offset");
        const std::uint64_t value = action.unum("value");
        if (!bus.registerPoke(endpoint, offset, value)) {
            error = "no register block at '" + endpoint + "' that accepts a value at offset " + action.str("offset");
            return false;
        }
        this->post(SimEvent::INJECTED, endpoint, "register", static_cast<std::uint32_t>(offset),
                   static_cast<std::uint32_t>(value));
        return true;
    }
    if (op == "irq_raise") {
        const std::string endpoint = action.str("endpoint");
        if (!bus.known(endpoint)) {
            error = "unknown endpoint '" + endpoint + "'";
            return false;
        }
        const auto number = static_cast<std::uint32_t>(action.unum("number"));
        bus.registerInterrupt(endpoint, number, "inject");
        this->post(SimEvent::INJECTED, endpoint, "interrupt", number);
        return true;
    }
    if (op == "model_set") {
        const std::string name = action.str("model");
        Model* model = nullptr;
        {
            std::lock_guard<std::mutex> lock(m_mutex);
            const auto it = m_models.find(name);
            model = (it == m_models.end()) ? nullptr : it->second;
        }
        if (model == nullptr) {
            error = "unknown model '" + name + "'";
            return false;
        }
        if (!model->set(action.str("key"), action.str("value"))) {
            error = "model '" + name + "' rejected " + action.str("key") + "=" + action.str("value");
            return false;
        }
        return true;
    }
    if (op == "record_start") {
        // `from`: the tick the recording counts from, where that is not now (the recording of a later
        // boot counts on from the first one's)
        return this->recordStart(resolvePath(action.str("path")), action.unum("from", m_tick.load()), error);
    }
    if (op == "record_stop") {
        this->recordStop();
        return true;
    }
    if (op == "scenario_load") {
        ReplayMode mode = ReplayMode::STIMULUS;
        const std::string modeName = action.str("mode", "stimulus");
        if (modeName == "journal") {
            return this->scenarioLoad(resolvePath(action.str("path")), ReplayMode::JOURNAL, error);
        }
        if (modeName == "responses" || modeName == "RESPONSES" || modeName == "1") {
            mode = ReplayMode::RESPONSES;
        } else if (modeName != "stimulus" && modeName != "STIMULUS" && modeName != "0") {
            error = "unknown replay mode '" + modeName + "'";
            return false;
        }
        return this->scenarioLoad(resolvePath(action.str("path")), mode, error);
    }
    if (op == "scenario_start") {
        return this->scenarioStart(error);
    }
    if (op == "scenario_stop") {
        this->scenarioStop(false);
        return true;
    }
    if (op == "reboot") {
        this->requestReboot(action.flag("reset") ? BootKind::RESET : BootKind::POWER_CYCLE,
                            action.str("cause", "requested"));
        return true;
    }
    if (op == "file_corrupt" || op == "file_truncate") {
        const std::string path = action.str("path");
        const bool cut = op == "file_truncate";
        const std::int64_t at = cut ? action.num("size", 0) : action.num("offset", 0);
        const std::int64_t count = action.num("count", 1);
        const std::int64_t mask = action.num("mask", 0xFF);
        if (cut ? at < 0 : (count < 1 || mask < 1 || mask > 0xFF)) {
            error = cut ? "size must not be negative" : "count must be at least 1, and mask 1 to 255";
            return false;
        }
        if (cut ? !Storage::get().truncate(path, static_cast<std::uint64_t>(at), error)
                : !Storage::get().corrupt(path, at, static_cast<std::uint64_t>(count), static_cast<std::uint8_t>(mask),
                                          error)) {
            return false;
        }
        this->post(SimEvent::INJECTED, Storage::target(path), cut ? "file truncated" : "file corrupted",
                   static_cast<std::uint32_t>(at), cut ? 0 : static_cast<std::uint32_t>(count));
        return true;
    }
    if (op == "power_set") {
        return Power::get().set(action.str("supply"), action.str("state"), error);
    }
    if (op == "power_feed") {
        return Power::get().feed(action.str("supply"), action.flag("on"), error);
    }
    if (op == "log") {
        this->post(SimEvent::LOG, "", action.str("text"));
        return true;
    }
    error = op.empty() ? "missing 'op'" : "unknown op '" + op + "'";
    return false;
}

bool Control::faultSet(const JsonObj& action, std::string& error) {
    Fault fault;
    fault.endpoint = action.str("endpoint");
    // The interrupts of a register endpoint are a fault target of their own: "<endpoint>:irq"
    const std::string suffix = Bus::interruptTarget("");
    const bool interrupts = fault.endpoint.size() > suffix.size() &&
                            fault.endpoint.compare(fault.endpoint.size() - suffix.size(), suffix.size(), suffix) == 0;
    const std::string endpoint = interrupts ? fault.endpoint.substr(0, fault.endpoint.size() - suffix.size()) : fault.endpoint;
    if (!faultKindFromName(action.str("kind"), fault.kind)) {
        error = "unknown fault kind '" + action.str("kind") + "'";
        return false;
    }
    // A task of flight software: "task:<name>", or "task:*" for all of them. It can only be slowed
    const std::string prefix = Bus::taskTarget("");
    const bool task = fault.endpoint.compare(0, prefix.size(), prefix) == 0;
    if (task != (fault.kind == FaultKind::SLOW)) {
        error = task ? "a task takes the fault 'slow' only, not '" + std::string(faultKindName(fault.kind)) + "'"
                     : "'slow' is a fault of a task: the endpoint is task:<name>, or task:* for every flight task";
        return false;
    }
    // Files of flight software: "file:<path>", and "file:<path>:open" for opening them
    std::string pattern;
    bool opening = false;
    const bool file = Storage::isTarget(fault.endpoint, pattern, opening);
    if (isStorageFault(fault.kind) && !file) {
        error = std::string("'") + faultKindName(fault.kind) + "' is a fault of files: the endpoint is file:<path>, in "
                "which * stands for any characters";
        return false;
    }
    if (task) {
        const std::string name = fault.endpoint.substr(prefix.size());
        std::lock_guard<std::mutex> lock(m_taskMutex);
        if (name != "*" && (m_tasks.count(name) == 0 || m_simulationTasks.count(name) != 0)) {
            error = "no flight task '" + name + "' that takes messages from a queue. There are:";
            for (const std::string& known : m_tasks) {
                error += m_simulationTasks.count(known) == 0 ? " " + known : "";
            }
            return false;
        }
    } else if (file) {
        if (!Storage::get().available()) {
            error = "flight software here has no files of the simulation";
            return false;
        }
        if (pattern.empty() || (pattern[0] != '/' && pattern[0] != '*')) {
            error = "'" + fault.endpoint + "': the path of a file starts with / (or *), as in file:/PrmDb.dat for a file "
                    "that flight software names PrmDb.dat in its first working directory";
            return false;
        }
        const bool access = fault.kind == FaultKind::ERROR || fault.kind == FaultKind::DELAY;
        if (fault.kind == FaultKind::DUPLICATE || (opening && !access)) {
            error = std::string("'") + faultKindName(fault.kind) + "' is no fault of " +
                    (opening ? "opening a file: that takes error and delay" : "a file");
            return false;
        }
        if (fault.kind == FaultKind::ERROR && action.num("arg", 0) > 11) {
            error = "error: arg is a status of Os::File, 1 to 11 (2: no space, 3: no permission, 11: other), or 0 for other";
            return false;
        }
    } else if (!Bus::get().known(endpoint)) {
        error = "unknown endpoint '" + fault.endpoint + "'";
        return false;
    }
    if (!faultDirFromName(action.str("dir", "both"), fault.dir)) {
        error = "unknown fault direction '" + action.str("dir") + "'";
        return false;
    }
    fault.arg = static_cast<std::uint32_t>(action.num("arg", 0));
    if ((fault.kind == FaultKind::BIT_ERRORS || fault.kind == FaultKind::BURST_ERRORS) && fault.arg == 0) {
        error = std::string(faultKindName(fault.kind)) + ": arg is the mean distance between errors (" +
                (fault.kind == FaultKind::BIT_ERRORS ? "bits: 1000000 is a bit error rate of 1e-6" : "bytes") +
                "), and must be at least 1";
        return false;
    }
    if (task && fault.arg == 0) {
        error = "slow: arg is the processor time each message costs, in microseconds, and must be at least 1";
        return false;
    }
    fault.count = static_cast<std::uint32_t>(action.num("count", 0));
    const std::int64_t ticks = action.num("ticks", 0);
    fault.expireTick = (ticks > 0) ? (m_tick.load() + static_cast<std::uint64_t>(ticks)) : 0;
    const std::uint32_t id = Bus::get().addFault(fault);
    this->keepFaults();
    this->post(SimEvent::FAULT_ARMED, fault.endpoint, faultKindName(fault.kind), id, fault.arg);
    return true;
}

bool Control::injectBytes(const JsonObj& action, std::string& error) {
    const std::string endpoint = action.str("endpoint");
    if (!Bus::get().known(endpoint)) {
        error = "unknown endpoint '" + endpoint + "'";
        return false;
    }
    Bytes data;
    if (action.has("text")) {
        const std::string text = action.str("text");
        data.assign(text.begin(), text.end());
    } else if (!fromHex(action.str("data"), data)) {
        error = "'data' is not valid hex";
        return false;
    }
    if (data.empty()) {
        error = "nothing to inject";
        return false;
    }
    // `via: ground`: what the ground system uplinked, through a ground relay (GroundRelay.hpp).
    // It is part of the simulated ground link, not a tester's injection: its records say where
    // it came from, and no INJECTED event is posted for every command the ground sends.
    const bool ground = action.str("via") == "ground";
    Bus::get().byteStreamInject(endpoint, data, ground ? "ground" : "inject");
    if (!ground) {
        this->post(SimEvent::INJECTED, endpoint, "bytes", static_cast<std::uint32_t>(data.size()));
    }
    return true;
}

bool Control::injectPacket(const JsonObj& action, std::string& error) {
    const std::string endpoint = action.str("endpoint");
    if (!Bus::get().known(endpoint)) {
        error = "unknown endpoint '" + endpoint + "'";
        return false;
    }
    Bytes packet;
    if (!fromHex(action.str("data"), packet)) {
        error = "'data' is not valid hex";
        return false;
    }
    if (packet.empty()) {
        error = "nothing to inject: a packet has at least one byte";
        return false;
    }
    Bus::get().packetInject(endpoint, packet, "inject");
    this->post(SimEvent::INJECTED, endpoint, "packet", static_cast<std::uint32_t>(packet.size()));
    return true;
}

// ----------------------------------------------------------------------
// Recorder
// ----------------------------------------------------------------------

bool Control::recordStart(const std::string& path, std::uint64_t startTick, std::string& error) {
    std::lock_guard<std::mutex> lock(m_recordMutex);
    if (m_recording.load()) {
        error = "already recording";
        return false;
    }
    m_recordFile.open(path, std::ios::out | std::ios::trunc);
    if (!m_recordFile.is_open()) {
        error = "cannot open '" + path + "' for writing";
        return false;
    }
    m_recordStartTick = startTick;
    m_recordCount = 0;
    m_recording.store(true);
    this->post(SimEvent::RECORD_STARTED, "", path);
    return true;
}

void Control::recordStop() {
    std::lock_guard<std::mutex> lock(m_recordMutex);
    if (!m_recording.load()) {
        return;
    }
    m_recording.store(false);
    m_recordFile.close();
    this->post(SimEvent::RECORD_STOPPED, "", "", m_recordCount);
}

void Control::recordLine(JsonObj line) {
    if (!m_recording.load()) {
        return;
    }
    std::lock_guard<std::mutex> lock(m_recordMutex);
    if (!m_recording.load()) {
        return;
    }
    // Ticks in a recording are relative to its start, so it can be replayed at any time
    const std::int64_t absolute = line.num("tick", static_cast<std::int64_t>(m_recordStartTick));
    line.setNum("tick", absolute - static_cast<std::int64_t>(m_recordStartTick));
    m_recordFile << line.dump() << "\n";
    m_recordFile.flush();
    m_recordCount++;
}

// ----------------------------------------------------------------------
// Scenario player
// ----------------------------------------------------------------------

bool Control::scenarioLoad(const std::string& path, ReplayMode mode, std::string& error) {
    std::ifstream file(path);
    if (!file.is_open()) {
        error = "cannot open scenario '" + path + "'";
        this->post(SimEvent::SCENARIO_ERROR, "", error);
        return false;
    }
    const bool journal = mode == ReplayMode::JOURNAL;
    std::uint64_t boot = journal ? 1 : 0;
    std::vector<Step> steps;
    std::string line;
    std::uint32_t lineNumber = 0;
    while (std::getline(file, line)) {
        lineNumber++;
        const std::size_t first = line.find_first_not_of(" \t\r");
        if (first == std::string::npos || line[first] == '#') {
            continue;
        }
        JsonObj action;
        std::string parseError;
        if (!action.parse(line, parseError)) {
            error = path + ":" + std::to_string(lineNumber) + ": " + parseError;
            this->post(SimEvent::SCENARIO_ERROR, "", error);
            return false;
        }
        if (action.str("op") == "boot") {
            boot = action.unum("boot", boot);  // what follows was recorded in this one
            continue;
        }
        if (journal ? action.str("src") == "kept" : action.str("op") == "link_peer") {
            // Set in an earlier boot, which has left it to this one. And only the replay of a whole
            // system's journals has someone who says how the peers are
            continue;
        }
        const bool isOp = action.has("op");
        const bool isRec = action.has("rec");
        if (!isOp && !isRec) {
            error = path + ":" + std::to_string(lineNumber) + ": line has neither 'op' nor 'rec'";
            this->post(SimEvent::SCENARIO_ERROR, "", error);
            return false;
        }
        // Recorded transactions only matter when replaying device responses. Injections, and
        // what a ground relay uplinked, are already present as actions, so their transaction
        // records are skipped.
        if (isRec && (mode != ReplayMode::RESPONSES || action.str("src") == "inject" || action.str("src") == "ground")) {
            continue;
        }
        steps.push_back(Step{static_cast<std::uint64_t>(std::max<std::int64_t>(0, action.num("tick", 0))), action,
                             journal ? boot : 0});
    }
    std::stable_sort(steps.begin(), steps.end(), [](const Step& a, const Step& b) {
        return a.boot != b.boot ? a.boot < b.boot : a.tick < b.tick;
    });

    std::lock_guard<std::mutex> lock(m_scenarioMutex);
    if (m_scenarioState.load() == ScenarioState::RUNNING) {
        error = "a scenario is running";
        return false;
    }
    m_steps = std::move(steps);
    m_scenarioMode = mode;
    m_scenarioPath = path;
    m_scenarioNext.store(0);
    m_scenarioSize.store(static_cast<std::uint32_t>(m_steps.size()));
    m_scenarioState.store(ScenarioState::LOADED);
    this->post(SimEvent::SCENARIO_LOADED, "", path, static_cast<std::uint32_t>(m_steps.size()));
    return true;
}

void Control::queueResponses(std::size_t from) {
    if (m_scenarioMode != ReplayMode::RESPONSES) {
        return;
    }
    // Recorded I2C/SPI responses are served in order, per endpoint and I2C address, from
    // the first poll on; recorded register reads per endpoint and offset
    Bus& bus = Bus::get();
    bus.setReplay(true);
    for (std::size_t index = from; index < m_steps.size(); index++) {
        const JsonObj& action = m_steps[index].action;
        const std::string rec = action.str("rec");
        Bytes read;
        if (rec == "i2c" || rec == "spi") {
            (void)fromHex(action.str("read"), read);
            const auto addr = rec == "i2c" ? static_cast<std::uint32_t>(action.num("addr")) : 0U;
            bus.queueReplayResponse(action.str("endpoint"), addr, static_cast<int>(action.num("status")), read);
        } else if (rec == "reg_rd") {
            (void)fromHex(action.str("read"), read);
            std::uint64_t value = 0;
            for (std::size_t i = 0; i < read.size() && i < 8; i++) {
                value |= static_cast<std::uint64_t>(read[i]) << (8 * i);
            }
            bus.queueRegisterReplay(action.str("endpoint"), action.unum("offset"),
                                    static_cast<int>(action.num("status")), value);
        }
    }
}

void Control::scenarioResume() {
    const BootPage& before = Boot::get().before();
    if (before.scenarioRunning.load() == 0) {
        return;
    }
    std::string error;
    const auto mode = static_cast<ReplayMode>(before.scenarioMode.load());
    if (!this->scenarioLoad(before.scenarioPath, mode, error)) {
        std::fprintf(stderr, "[WSTS] the scenario that was running does not go on: %s\n", error.c_str());
        return;
    }
    // What was due while the computer was down: what it sets is there when it boots, and the rest
    // (bytes, packets, interrupts) went to nobody
    std::vector<JsonObj> missed;
    {
        std::lock_guard<std::mutex> lock(m_scenarioMutex);
        m_scenarioStartTick = before.scenarioStartTick.load();
        const std::uint64_t reached = m_tick.load() - m_scenarioStartTick;
        auto next = static_cast<std::uint32_t>(std::min<std::uint64_t>(before.scenarioNext.load(), m_steps.size()));
        const std::uint64_t boot = Boot::get().number();
        while (next < m_steps.size() && m_steps[next].boot != 0 && m_steps[next].boot < boot) {
            next++;  // the last boot ended without it: it did in the run that is replayed too, or differs
        }
        while (next < m_steps.size() && m_steps[next].tick <= reached &&
               (m_steps[next].boot == 0 || m_steps[next].boot == boot)) {
            const JsonObj& action = m_steps[next].action;
            const std::string op = action.str("op");
            if (staysSet(op) || op == "fault_set" || op == "fault_clear") {
                missed.push_back(action);
                if (op == "fault_set" && action.num("ticks") > 0) {
                    // It lasts from when it was due
                    missed.back().setNum("until", static_cast<std::int64_t>(m_scenarioStartTick + m_steps[next].tick) +
                                                      action.num("ticks"));
                }
            }
            next++;
        }
        this->queueResponses(next);
        m_scenarioNext.store(next);
        m_scenarioState.store(ScenarioState::RUNNING);
        BootPage& page = Boot::get().page();
        Boot::get().scenarioPath(m_scenarioPath);
        page.scenarioMode.store(before.scenarioMode.load());
        page.scenarioStartTick.store(m_scenarioStartTick);
        page.scenarioNext.store(next);
        page.scenarioRunning.store(1);
        m_scenarioFinishing = next >= m_steps.size();  // nothing left: completed with the first tick
    }
    // In a recording they are at the tick the computer boots at, where a replay finds them as this did
    t_insideTick = true;
    for (const JsonObj& action : missed) {
        if (action.str("op") == "fault_set") {
            this->restoreFault(action);  // on a task too, and those have not started yet
        } else if (!this->exec(action, error)) {
            this->post(SimEvent::SCENARIO_ERROR, action.str("endpoint"), action.str("op") + ": " + error);
        }
    }
    t_insideTick = false;
}

bool Control::scenarioStart(std::string& error) {
    std::lock_guard<std::mutex> lock(m_scenarioMutex);
    const ScenarioState state = m_scenarioState.load();
    if (state == ScenarioState::IDLE) {
        error = "no scenario loaded";
        return false;
    }
    if (state == ScenarioState::RUNNING) {
        error = "scenario already running";
        return false;
    }
    this->queueResponses(0);
    m_scenarioStartTick = m_tick.load();
    m_scenarioNext.store(0);
    m_scenarioState.store(ScenarioState::RUNNING);
    BootPage& page = Boot::get().page();
    Boot::get().scenarioPath(m_scenarioPath);
    page.scenarioMode.store(static_cast<std::uint64_t>(m_scenarioMode));
    page.scenarioStartTick.store(m_scenarioStartTick);
    page.scenarioNext.store(0);
    page.scenarioRunning.store(1);
    this->post(SimEvent::SCENARIO_STARTED, "", m_scenarioPath, static_cast<std::uint32_t>(m_steps.size()));
    return true;
}

void Control::scenarioStop(bool completed) {
    std::lock_guard<std::mutex> lock(m_scenarioMutex);
    if (m_scenarioState.load() != ScenarioState::RUNNING) {
        return;
    }
    Bus::get().setReplay(false);
    Boot::get().page().scenarioRunning.store(0);
    m_scenarioState.store(completed ? ScenarioState::COMPLETED : ScenarioState::LOADED);
    this->post(completed ? SimEvent::SCENARIO_COMPLETED : SimEvent::SCENARIO_STOPPED, "", m_scenarioPath,
               m_scenarioNext.load());
}

bool Control::scenarioDue() {
    if (m_scenarioState.load() != ScenarioState::RUNNING) {
        return false;
    }
    std::lock_guard<std::mutex> lock(m_scenarioMutex);
    return this->stepDueLocked(m_scenarioNext.load(), m_tick.load() + 1 - m_scenarioStartTick);
}

bool Control::stepDueLocked(std::uint32_t next, std::uint64_t coming) const {
    if (next >= m_steps.size() || m_steps[next].tick > coming) {
        return false;
    }
    // A journal: what a later boot was given waits for that boot, and what came after the conductor
    // had told of a link's peer, for the conductor
    const Step& step = m_steps[next];
    return step.boot == 0 || (step.boot <= Boot::get().number() && step.action.str("op") != "link_peer");
}

void Control::linkPeer(const std::string& link, const std::string& state) {
    JsonObj told;
    told.set("op", "link_peer").set("link", link).set("state", state);
    this->recordAction(told);
    if (m_scenarioState.load() != ScenarioState::RUNNING) {
        return;
    }
    bool finished = false;
    {
        std::lock_guard<std::mutex> lock(m_scenarioMutex);
        const std::uint32_t next = m_scenarioNext.load();
        if (m_scenarioMode != ReplayMode::JOURNAL || next >= m_steps.size() ||
            m_steps[next].boot != Boot::get().number() || m_steps[next].action.str("op") != "link_peer" ||
            m_steps[next].action.str("link") != link || m_steps[next].action.str("state") != state) {
            return;
        }
        m_scenarioNext.store(next + 1);
        Boot::get().page().scenarioNext.store(next + 1);
        finished = next + 1 >= m_steps.size();
    }
    if (finished) {
        this->scenarioStop(true);
    }
}

void Control::scenarioBetween() {
    if (m_scenarioState.load() != ScenarioState::RUNNING) {
        return;
    }
    // Due before the next tick: those whose tick is the next one's (or earlier)
    std::vector<JsonObj> due;
    bool finished = false;
    {
        std::lock_guard<std::mutex> lock(m_scenarioMutex);
        const std::uint64_t coming = m_tick.load() + 1 - m_scenarioStartTick;
        std::uint32_t next = m_scenarioNext.load();
        while (this->stepDueLocked(next, coming) &&
               (due.empty() || m_scenarioMode != ReplayMode::JOURNAL || m_steps[next].action.flag(TOGETHER))) {
            due.push_back(m_steps[next].action);
            next++;
        }
        m_scenarioNext.store(next);
        Boot::get().page().scenarioNext.store(next);  // before they are applied: one that crashes flight software is not tried again
        finished = (next >= m_steps.size());
    }
    for (const JsonObj& step : due) {
        if (!step.has("op")) {
            m_dueRecords.push_back(step);  // a device's answer: at the start of the tick, as recorded
            continue;
        }
        std::string error;
        if (!this->exec(step, error)) {
            this->post(SimEvent::SCENARIO_ERROR, step.str("endpoint"), step.str("op") + ": " + error);
        }
    }
    if (finished) {
        if (m_dueRecords.empty()) {
            this->scenarioStop(true);
        } else {
            m_scenarioFinishing = true;
        }
    }
}

void Control::scenarioRun() {
    if (m_scenarioState.load() != ScenarioState::RUNNING) {
        m_dueRecords.clear();
        m_scenarioFinishing = false;
        return;
    }
    Bus& bus = Bus::get();
    const auto replayRecord = [&bus](const JsonObj& step) {
        const std::string rec = step.str("rec");
        if (rec == "bs_rx") {
            Bytes data;
            (void)fromHex(step.str("data"), data);
            bus.byteStreamInject(step.str("endpoint"), data, "replay");
        } else if (rec == "gpio_in") {
            bus.gpioSetInput(step.str("endpoint"), step.flag("level"), "replay");
        } else if (rec == "reg_irq") {
            bus.registerInterrupt(step.str("endpoint"), static_cast<std::uint32_t>(step.unum("number")), "replay");
        } else if (rec == "pkt_rx") {
            Bytes data;
            (void)fromHex(step.str("data"), data);
            bus.packetInject(step.str("endpoint"), data, "replay");
        }
    };
    // What was collected between ticks for this one
    std::vector<JsonObj> records;
    records.swap(m_dueRecords);
    for (const JsonObj& step : records) {
        replayRecord(step);
    }
    if (m_scenarioFinishing) {
        m_scenarioFinishing = false;
        this->scenarioStop(true);
        return;
    }
    if (m_stepped.load()) {
        return;  // the rest is applied between ticks (scenarioBetween), in lockstep too
    }
    // Collect the steps that are due, then run them without holding the scenario lock so a
    // step is free to stop or reload the scenario.
    std::vector<JsonObj> due;
    bool finished = false;
    {
        std::lock_guard<std::mutex> lock(m_scenarioMutex);
        const std::uint64_t elapsed = m_tick.load() - m_scenarioStartTick;
        std::uint32_t next = m_scenarioNext.load();
        while (next < m_steps.size() && m_steps[next].tick <= elapsed) {
            due.push_back(m_steps[next].action);
            next++;
        }
        m_scenarioNext.store(next);
        Boot::get().page().scenarioNext.store(next);  // before they are applied: one that crashes flight software is not tried again
        finished = (next >= m_steps.size());
    }
    t_insideTick = true;
    for (const JsonObj& step : due) {
        if (step.has("op")) {
            std::string error;
            if (!this->exec(step, error)) {
                this->post(SimEvent::SCENARIO_ERROR, step.str("endpoint"), step.str("op") + ": " + error);
            }
            continue;
        }
        replayRecord(step);
    }
    t_insideTick = false;
    if (finished) {
        this->scenarioStop(true);
    }
}

}  // namespace Wsts
