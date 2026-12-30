// ======================================================================
// \title  SimControl.cpp
// \brief  F Prime front end of the WSTS simulation control core
// ======================================================================
#include <Wsts/Svc/SimControl/SimControl.hpp>

#include <Wsts/Core/MainLoop.hpp>
#include <Wsts/Core/Memory.hpp>

namespace Wsts {

namespace {
const std::chrono::milliseconds NOTIFY_PERIOD(100);
const std::chrono::milliseconds TELEMETRY_PERIOD(1000);
}  // namespace

SimControl::SimControl(const char* compName)
    : SimControlComponentBase(compName),
      m_notifyPending(false),
      m_lastNotify(std::chrono::steady_clock::now()),
      m_lastTelemetry(std::chrono::steady_clock::now() - TELEMETRY_PERIOD) {}

void SimControl::wstsBind(const char* endpoint, const char* options) {
    (void)endpoint;
    (void)options;
    Memory::get().ignoreQueue(this, sizeof(*this));
    // Runs on the tick thread: hand the work to this component's own thread, at a bounded
    // rate so a fast tick cannot flood the queue.
    Control::get().addTickListener([this](std::uint64_t tick, bool paused) {
        (void)tick;
        (void)paused;
        const auto now = std::chrono::steady_clock::now();
        if (Control::get().stepped()) {
            // Stepped time: on every tick, and whenever the core says so while paused,
            // whatever the wall clock says: events of the simulation then fall in the
            // same place in every run
            if (!m_notifyPending.exchange(true)) {
                m_lastNotify = now;
                this->tickNotify_internalInterfaceInvoke();
            }
            return;
        }
        if (now - m_lastNotify < NOTIFY_PERIOD || m_notifyPending.exchange(true)) {
            return;
        }
        m_lastNotify = now;
        this->tickNotify_internalInterfaceInvoke();
    });
}

void SimControl::tickNotify_internalInterfaceHandler() {
    m_notifyPending.store(false);
    const MainLoop::Aside aside;  // flight software without an operating system knows no other thread
    this->drainEvents();
    const auto now = std::chrono::steady_clock::now();
    if (Control::get().stepped()) {
        // Once a simulated second
        const std::uint64_t simulated = Control::get().simTimeNs();
        if (simulated - m_lastTelemetrySim >= 1000000000ull || simulated < m_lastTelemetrySim) {
            m_lastTelemetrySim = simulated;
            m_lastTelemetry = now;
            this->publishTelemetry();
        }
        return;
    }
    if (now - m_lastTelemetry >= TELEMETRY_PERIOD) {
        m_lastTelemetry = now;
        this->publishTelemetry();
    }
}

void SimControl::publishTelemetry() {
    const SimStatus status = Control::get().status();
    this->tlmWrite_SimTicks(status.tick);
    this->tlmWrite_ActiveFaults(status.activeFaults);
    this->tlmWrite_FaultHits(static_cast<U32>(status.counters.faultHits));
    if (!status.stepped) {
        // How the run is driven, not what it simulates: pausing, stepping and a pace change
        // nothing for flight software in stepped time, and a replay of a recording runs a
        // scenario where the recorded run did not. In stepped time these stay out of flight
        // software, so that a replay gives it the same bytes (docs/snapshots.md)
        this->tlmWrite_SimRunState(status.paused ? SimRunState::PAUSED : SimRunState::RUNNING);
        this->tlmWrite_SimTimeScale(static_cast<F32>(status.rate));
        this->tlmWrite_ScenarioRunState(static_cast<SimScenarioState::T>(status.scenarioState));
        this->tlmWrite_ScenarioStep(status.scenarioStep);
        this->tlmWrite_ScenarioSteps(status.scenarioSteps);
        this->tlmWrite_Recording(status.recording);
    }
    this->tlmWrite_BusTransactions(static_cast<U32>(status.counters.transactions));
    this->tlmWrite_BusBytes(static_cast<U32>(status.counters.bytes));
    this->tlmWrite_BusErrors(static_cast<U32>(status.counters.errors));
    this->tlmWrite_BootNumber(static_cast<U32>(status.boot));
    this->tlmWrite_BootKind(static_cast<SimBootKind::T>(status.bootKind));
    this->tlmWrite_BootCause(Fw::String(status.bootCause.c_str()));
    // Telemetry written for the deployment (the registers of its models), at the same time
    Control::get().publishTelemetrySources();
}

namespace {

//! Events about how a run is driven (pause, resume, step and pace; its scenario and its
//! recording), which a replay does differently from the run it replays, and which change
//! nothing for flight software in stepped time. There they stay out of flight software,
//! whose event counters and downlink would otherwise differ (docs/snapshots.md)
bool drivenNotSimulated(SimEvent::Code code) {
    switch (code) {
        case SimEvent::PAUSED:
        case SimEvent::RESUMED:
        case SimEvent::RATE_SET:
        case SimEvent::SCENARIO_LOADED:
        case SimEvent::SCENARIO_STARTED:
        case SimEvent::SCENARIO_COMPLETED:
        case SimEvent::SCENARIO_STOPPED:
        case SimEvent::SCENARIO_ERROR:
        case SimEvent::RECORD_STARTED:
        case SimEvent::RECORD_STOPPED:
            return true;
        default:
            return false;
    }
}

}  // namespace

void SimControl::drainEvents() {
    SimEvent event;
    while (Control::get().popEvent(event)) {
        const Fw::String endpoint(event.endpoint.c_str());
        const Fw::String text(event.text.c_str());
        if (Control::get().stepped() && drivenNotSimulated(event.code)) {
            continue;  // in the simulation's log and to bridge clients, not to flight software
        }
        switch (event.code) {
            case SimEvent::PAUSED:
                this->log_ACTIVITY_HI_SimPaused(event.a);
                break;
            case SimEvent::RESUMED:
                this->log_ACTIVITY_HI_SimResumed(event.a);
                break;
            case SimEvent::RATE_SET:
                this->log_ACTIVITY_HI_SimRateSet(text);
                break;
            case SimEvent::BOOTED:
                this->log_WARNING_HI_SimBooted(event.a, text);
                break;
            case SimEvent::FAULT_ARMED:
                this->log_ACTIVITY_HI_FaultArmed(event.a, endpoint, text, event.b);
                break;
            case SimEvent::UNANSWERED:
                this->log_WARNING_LO_UnansweredTraffic(
                    endpoint, text, static_cast<U64>(event.a) | (static_cast<U64>(event.b) << 32));
                break;
            case SimEvent::FAULT_TRIGGERED:
                this->log_WARNING_LO_FaultTriggered(event.a, endpoint, text);
                break;
            case SimEvent::FAULT_EXPIRED:
                this->log_ACTIVITY_HI_FaultExpired(event.a, endpoint, text, event.b);
                break;
            case SimEvent::FAULTS_CLEARED:
                this->log_ACTIVITY_HI_FaultsCleared(endpoint, event.a);
                break;
            case SimEvent::INJECTED:
                this->log_ACTIVITY_LO_Injected(endpoint, text, event.a, event.b);
                break;
            case SimEvent::POWER:
                this->log_ACTIVITY_HI_SupplySwitched(endpoint, (event.a != 0) ? Fw::On::ON : Fw::On::OFF, text);
                break;
            case SimEvent::MEMORY_LOW:
                this->log_WARNING_HI_MemoryLow(event.a, event.b, text);
                break;
            case SimEvent::MEMORY_OVERFLOW:
                this->log_WARNING_HI_MemoryOverflow(event.a, event.b, text);
                break;
            case SimEvent::LATE_PASS:
                this->log_WARNING_HI_MainLoopLate(event.a, event.b, text);
                break;
            case SimEvent::SCENARIO_LOADED:
                this->log_ACTIVITY_HI_ScenarioLoaded(text, event.a);
                break;
            case SimEvent::SCENARIO_STARTED:
                this->log_ACTIVITY_HI_ScenarioStarted(text, event.a);
                break;
            case SimEvent::SCENARIO_COMPLETED:
                this->log_ACTIVITY_HI_ScenarioCompleted(text, event.a);
                break;
            case SimEvent::SCENARIO_STOPPED:
                this->log_ACTIVITY_HI_ScenarioStopped(text, event.a);
                break;
            case SimEvent::SCENARIO_ERROR:
                this->log_WARNING_HI_ScenarioError(text);
                break;
            case SimEvent::RECORD_STARTED:
                this->log_ACTIVITY_HI_RecordStarted(text);
                break;
            case SimEvent::RECORD_STOPPED:
                this->log_ACTIVITY_HI_RecordStopped(event.a);
                break;
            case SimEvent::ACTION_FAILED:
                this->log_WARNING_HI_ActionFailed(text);
                break;
            case SimEvent::LOG:
                this->log_ACTIVITY_LO_SimLog(text);
                break;
        }
    }
}

void SimControl::run(FwOpcodeType opCode, U32 cmdSeq, const JsonObj& action) {
    std::string error;
    const bool ok = Control::get().exec(action, error);
    const MainLoop::Aside aside;
    // Report the outcome before the command response so the two arrive in order
    this->drainEvents();
    this->publishTelemetry();
    this->cmdResponse_out(opCode, cmdSeq, ok ? Fw::CmdResponse::OK : Fw::CmdResponse::EXECUTION_ERROR);
}

// ----------------------------------------------------------------------
// Command handlers
// ----------------------------------------------------------------------

void SimControl::SIM_PAUSE_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
    JsonObj action;
    this->run(opCode, cmdSeq, action.set("op", "pause"));
}

void SimControl::SIM_RESUME_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
    JsonObj action;
    this->run(opCode, cmdSeq, action.set("op", "resume"));
}

void SimControl::SIM_SET_RATE_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, F32 rate) {
    JsonObj action;
    this->run(opCode, cmdSeq, action.set("op", "set_rate").setReal("rate", static_cast<double>(rate)));
}

void SimControl::SIM_STEP_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U32 ticks) {
    JsonObj action;
    this->run(opCode, cmdSeq, action.set("op", "step").setNum("ticks", ticks));
}

void SimControl::SIM_SET_STEPPED_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, bool stepped) {
    JsonObj action;
    this->run(opCode, cmdSeq, action.set("op", "set_stepped").setBool("stepped", stepped));
}

void SimControl::SIM_REBOOT_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, WSTS_ENUM_ARG(Wsts::SimRebootKind) kind) {
    JsonObj action;
    action.set("op", "reboot").setBool("reset", kind.e == SimRebootKind::RESET).set("cause", "ground command");
    this->run(opCode, cmdSeq, action);
}

void SimControl::FAULT_SET_cmdHandler(FwOpcodeType opCode,
                                      U32 cmdSeq,
                                      const Fw::CmdStringArg& endpoint,
                                      WSTS_ENUM_ARG(Wsts::SimFaultKind) kind,
                                      WSTS_ENUM_ARG(Wsts::SimFaultDir) direction,
                                      U32 arg,
                                      U32 count,
                                      U32 ticks) {
    JsonObj action;
    action.set("op", "fault_set").set("endpoint", endpoint.toChar());
    action.set("kind", faultKindName(static_cast<FaultKind>(kind.e)));
    action.set("dir", faultDirName(static_cast<FaultDir>(direction.e)));
    action.setNum("arg", arg).setNum("count", count).setNum("ticks", ticks);
    this->run(opCode, cmdSeq, action);
}

void SimControl::FAULT_CLEAR_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, const Fw::CmdStringArg& endpoint) {
    JsonObj action;
    this->run(opCode, cmdSeq, action.set("op", "fault_clear").set("endpoint", endpoint.toChar()));
}

void SimControl::INJECT_BYTES_cmdHandler(FwOpcodeType opCode,
                                         U32 cmdSeq,
                                         const Fw::CmdStringArg& endpoint,
                                         const Fw::CmdStringArg& data) {
    JsonObj action;
    action.set("op", "inject_bytes").set("endpoint", endpoint.toChar()).set("data", data.toChar());
    this->run(opCode, cmdSeq, action);
}

void SimControl::INJECT_PACKET_cmdHandler(FwOpcodeType opCode,
                                          U32 cmdSeq,
                                          const Fw::CmdStringArg& endpoint,
                                          const Fw::CmdStringArg& data) {
    JsonObj action;
    action.set("op", "inject_packet").set("endpoint", endpoint.toChar()).set("data", data.toChar());
    this->run(opCode, cmdSeq, action);
}

void SimControl::INJECT_TEXT_cmdHandler(FwOpcodeType opCode,
                                        U32 cmdSeq,
                                        const Fw::CmdStringArg& endpoint,
                                        const Fw::CmdStringArg& text) {
    JsonObj action;
    action.set("op", "inject_bytes").set("endpoint", endpoint.toChar()).set("text", text.toChar());
    this->run(opCode, cmdSeq, action);
}

void SimControl::GPIO_FORCE_cmdHandler(FwOpcodeType opCode,
                                       U32 cmdSeq,
                                       const Fw::CmdStringArg& endpoint,
                                       WSTS_ENUM_ARG(Fw::Logic) level) {
    JsonObj action;
    action.set("op", "gpio_force").set("endpoint", endpoint.toChar()).setBool("level", level == Fw::Logic::HIGH);
    this->run(opCode, cmdSeq, action);
}

void SimControl::I2C_REG_SET_cmdHandler(FwOpcodeType opCode,
                                        U32 cmdSeq,
                                        const Fw::CmdStringArg& endpoint,
                                        U32 addr,
                                        U8 reg,
                                        U8 value) {
    JsonObj action;
    action.set("op", "i2c_reg_set").set("endpoint", endpoint.toChar());
    action.setNum("addr", addr).setNum("reg", reg).setNum("value", value);
    this->run(opCode, cmdSeq, action);
}

void SimControl::REG_SET_cmdHandler(FwOpcodeType opCode,
                                    U32 cmdSeq,
                                    const Fw::CmdStringArg& endpoint,
                                    U64 offset,
                                    U64 value) {
    JsonObj action;
    action.set("op", "reg_set").set("endpoint", endpoint.toChar());
    action.setHex("offset", offset).setHex("value", value);
    this->run(opCode, cmdSeq, action);
}

void SimControl::IRQ_RAISE_cmdHandler(FwOpcodeType opCode,
                                      U32 cmdSeq,
                                      const Fw::CmdStringArg& endpoint,
                                      U32 number) {
    JsonObj action;
    action.set("op", "irq_raise").set("endpoint", endpoint.toChar()).setNum("number", number);
    this->run(opCode, cmdSeq, action);
}

void SimControl::MODEL_SET_cmdHandler(FwOpcodeType opCode,
                                      U32 cmdSeq,
                                      const Fw::CmdStringArg& model,
                                      const Fw::CmdStringArg& key,
                                      const Fw::CmdStringArg& value) {
    JsonObj action;
    action.set("op", "model_set").set("model", model.toChar()).set("key", key.toChar());
    this->run(opCode, cmdSeq, action.set("value", value.toChar()));
}

void SimControl::FILE_CORRUPT_cmdHandler(FwOpcodeType opCode,
                                         U32 cmdSeq,
                                         const Fw::CmdStringArg& path,
                                         I32 offset,
                                         U32 count,
                                         U8 mask) {
    JsonObj action;
    action.set("op", "file_corrupt").set("path", path.toChar());
    this->run(opCode, cmdSeq, action.setNum("offset", offset).setNum("count", count).setNum("mask", mask));
}

void SimControl::FILE_TRUNCATE_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, const Fw::CmdStringArg& path, U32 size) {
    JsonObj action;
    action.set("op", "file_truncate").set("path", path.toChar());
    this->run(opCode, cmdSeq, action.setNum("size", size));
}

void SimControl::POWER_SET_cmdHandler(FwOpcodeType opCode,
                                      U32 cmdSeq,
                                      const Fw::CmdStringArg& supply,
                                      WSTS_ENUM_ARG(Wsts::SimPowerState) state) {
    JsonObj action;
    action.set("op", "power_set").set("supply", supply.toChar());
    this->run(opCode, cmdSeq, action.set("state", (state == SimPowerState::ON)    ? "on"
                                                  : (state == SimPowerState::OFF) ? "off"
                                                                                  : "auto"));
}

void SimControl::SCENARIO_LOAD_cmdHandler(FwOpcodeType opCode,
                                          U32 cmdSeq,
                                          const Fw::CmdStringArg& path,
                                          WSTS_ENUM_ARG(Wsts::SimReplayMode) mode) {
    JsonObj action;
    action.set("op", "scenario_load").set("path", path.toChar());
    this->run(opCode, cmdSeq, action.set("mode", (mode == SimReplayMode::RESPONSES) ? "responses" : "stimulus"));
}

void SimControl::SCENARIO_START_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
    JsonObj action;
    this->run(opCode, cmdSeq, action.set("op", "scenario_start"));
}

void SimControl::SCENARIO_STOP_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
    JsonObj action;
    this->run(opCode, cmdSeq, action.set("op", "scenario_stop"));
}

void SimControl::RECORD_START_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, const Fw::CmdStringArg& path) {
    JsonObj action;
    this->run(opCode, cmdSeq, action.set("op", "record_start").set("path", path.toChar()));
}

void SimControl::RECORD_STOP_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
    JsonObj action;
    this->run(opCode, cmdSeq, action.set("op", "record_stop"));
}

}  // namespace Wsts
