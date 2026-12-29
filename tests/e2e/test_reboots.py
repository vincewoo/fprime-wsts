"""Reboots (docs/user-guide/reboots.md): a computer of the Mission system power-cycled in the middle
of a run. Whole runs in lockstep are started here, on ports of their own; the session's system is
rebooted in real time, with the ground system connected."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import T, events_seen
from fprime_wsts.bridge import BridgeError
from fprime_wsts.runner import Simulation, SystemSimulation

ELEMENTS = ("cdh", "payload")
#: Flight work slow enough to fill the queue of Payload's FPGA monitor, on whose overflow it asserts
OVERLOAD = {"op": "fault_set", "endpoint": "task:Payload.fpga", "kind": "slow", "arg": 400_000}


#: What the log of a boot says when the devices have kept what they held: every one of Payload's but the IMU,
#: whose supply a pin of the computer switches (test_power.py)
KEPT = "devices that kept what they held: PayloadSim.powerSim, fpga, sunSensor, tempSensor, watchdog"


@pytest.fixture
def mission(request):
    return Path(request.config.getoption("--wsts-system")).resolve()


@pytest.fixture
def start(mission, tmp_path):
    """Start a Mission system in lockstep, recording: start(name, **options)"""
    running = []

    def begin(name="run", **options):
        directory = tmp_path / name
        options.setdefault("stepped", True)
        system = SystemSimulation(mission, auto_ports=True, log_dir=directory / "logs",
                                  records={e: str(directory / f"{e}.jsonl") for e in ELEMENTS}, **options)
        running.append(system)
        return system.start()

    yield begin
    for system in running:
        system.stop()


def wait_for(condition, seconds=T):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "it did not happen in time"
        time.sleep(0.05)


def recordings(directory):
    return {path.name: path.read_bytes() for path in directory.glob("*.jsonl")}


def lines(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines()]


@pytest.mark.parametrize("element", ELEMENTS)
def test_a_run_with_two_reboots_repeats_to_the_byte(start, tmp_path, element):
    runs = []
    for name in ("first", "second"):
        system = start(name)
        with system.connect() as client:
            client.step(seconds=2)
            client.reboot(element)
            client.step(seconds=0.5)
            assert client.down() == [element] and client.status()[element] == {"down": True}
            with pytest.raises(BridgeError, match="is down: it is rebooting"):
                client[element].status()
            client.step(seconds=1.5)
            client.reboot(element, cause="again")
            client.step(seconds=3)
            status = client.status()
            assert client.time() == pytest.approx(7)
        assert status[element]["boot"] == 3 and status[element]["links_up"] == 1
        other = next(e for e in ELEMENTS if e != element)
        assert status[other]["boot"] == 1 and not status[other].get("stuck")
        # A boot joins at the tick the system's time has got to
        for name_, entry in status.items():
            assert entry["tick"] * entry["tick_period_ns"] == pytest.approx(7e9)
        assert [boot.get("cause") for boot in system.elements[element].boots] == [None, "requested", "again"]
        assert set(system.stop().values()) == {0}
        runs.append(recordings(tmp_path / name))
    assert set(runs[0]) == {"cdh.jsonl", "payload.jsonl", f"{element}.boot2.jsonl", f"{element}.boot3.jsonl"}
    assert runs[0] == runs[1]
    # One recording and one log per boot, on the ticks of the run
    period = 0.1 if element == "cdh" else 0.05
    for boot, begins, ends in ((2, 3, 4), (3, 5, 7)):
        ticks = [line["tick"] * period for line in lines(tmp_path / "first" / f"{element}.boot{boot}.jsonl")]
        assert begins <= min(ticks) and max(ticks) <= ends + period + 1e-6  # the reboot itself goes in the next tick
        log = tmp_path / "first" / "logs" / element / f"sim.boot{boot}.log"
        assert f"[WSTS] boot {boot} " in log.read_text()


def test_what_is_outside_the_computer_stays_as_it_was(start):
    """Files and armed faults stay, and a level a test has set on a pin; a model starts fresh"""
    with start().connect() as client:
        payload = client["payload"]
        payload.gpio_force("switchPin", True)
        payload.fault_set("i2cBus", "error", arg=3)
        payload.fault_set("sensorUart", "drop", ticks=30)
        client.step(seconds=1)
        assert payload.status()["active_faults"] == 2
        client.reboot("payload")
        client.step(seconds=1)  # the second fault wears off while the computer is down
        client.step(seconds=1)
        assert client["payload"] is payload, "the client goes on with the next boot"
        status = payload.status()
        assert status["boot"] == 2 and status["active_faults"] == 1 and status["fault_hits"] > 0


def test_a_system_scenario_reboots_a_computer_and_what_it_sets_meanwhile_is_kept(start, tmp_path):
    scenario = tmp_path / "scenario.jsonl"
    scenario.write_text("\n".join(json.dumps(line) for line in (
        {"time": 1.0, "element": "payload", "op": "reboot", "cause": "brown-out"},
        {"time": 1.5, "element": "payload", "op": "fault_set", "endpoint": "i2cBus", "kind": "error", "arg": 3},
        {"time": 1.6, "element": "payload", "op": "inject_bytes", "endpoint": "sensorUart", "text": "$TEMP,1\n"},
        {"time": 1.7, "element": "payload", "op": "reboot"},
        {"time": 3.0, "element": "payload", "op": "log", "text": "end"})) + "\n")
    system = start()
    with system.connect() as client:
        client.run_scenario(scenario)
        assert client["payload"].status()["active_faults"] == 1
    assert [boot.get("cause") for boot in system.elements["payload"].boots] == [None, "brown-out"]


def test_a_crash_stops_the_run_unless_the_manifest_says_otherwise(mission, tmp_path):
    scenario = tmp_path / "overload.jsonl"
    scenario.write_text(json.dumps({"time": 1.0, "element": "payload", **OVERLOAD}) + "\n")
    done = subprocess.run([sys.executable, "-m", "fprime_wsts.cli", "run", str(mission), "--stepped", "--json",
                           "--auto-ports", "--duration", "10", "--log-dir", str(tmp_path / "logs"),
                           "--scenario", str(scenario)], capture_output=True, text=True, timeout=60)
    summary = json.loads(done.stdout)
    assert done.returncode == 1 and summary["exited_early"] == ["payload"]
    assert "boots" not in summary["elements"]["payload"] and summary["elements"]["payload"]["assert"]


def test_a_crash_is_a_reboot_where_the_manifest_says_so(start, tmp_path):
    runs = []
    for name in ("first", "second"):
        system = start(name, reboot={"payload": {"on_exit": "reboot", "boot_ms": 500}})
        with system.connect() as client:
            client.step(seconds=1)
            client["payload"].request(**{**OVERLOAD, "ticks": 100})
            client.step(seconds=9)
            assert client.down() == [] and not system.exited()
            assert client["payload"].status()["active_faults"] == 0, "the overload has passed"
        assert set(system.stop().values()) == {0}
        causes = [boot["cause"] for boot in system.elements["payload"].boots[1:]]
        assert causes and all("assert" in cause and "FpgaMonitor" in cause for cause in causes)
        log = (tmp_path / name / "logs" / "payload" / "sim.boot2.log").read_text()
        assert KEPT in log, "the devices had power all along"
        runs.append((causes, recordings(tmp_path / name)))
    assert runs[0] == runs[1]


def test_a_missed_watchdog_resets_the_computer_and_repeats_to_the_byte(start, tmp_path):
    runs = []
    for name in ("first", "second"):
        system = start(name)
        with system.connect() as client:
            client.step(seconds=10)
            assert client["payload"].status()["boot"] == 1, "flight software services it"
            # What flight software writes to the pin no longer arrives, until the computer has been reset
            client["payload"].fault_set("watchdogPin", "drop", ticks=80)
            client.step(seconds=8)
            status = client["payload"].status()
            assert status["boot"] == 2 and status["boot_kind"] == "watchdog"
            assert status["boot_cause"] == "watchdog on watchdogPin not serviced for 3000 ms"
        assert set(system.stop().values()) == {0}
        assert KEPT in (tmp_path / name / "logs" / "payload" / "sim.boot2.log").read_text()
        runs.append(recordings(tmp_path / name))
    assert runs[0] == runs[1]


def test_a_power_cycle_takes_the_devices_power_too_and_a_reset_does_not(mission, tmp_path):
    with Simulation(mission / "payload", auto_ports=True, log_dir=tmp_path / "logs", stepped=True) as simulation:
        with simulation.connect() as sim:
            sim.pause()

            def heartbeat():
                return int(sim.request("reg_get", endpoint="fpgaRegs", offset=0x10)["value"], 0)

            sim.step(100)
            before = heartbeat()
            assert before >= 40, "the driver has written it ten times a second"
            for reset, kept in ((True, before), (False, 0)):
                sim.reboot(reset=reset)
                assert heartbeat() == kept, "paused: flight software has not written it again"
                sim.request("reg_set", endpoint="fpgaRegs", offset=0x14, value=1)


def test_a_computer_that_keeps_crashing_is_a_boot_loop(start):
    system = start(reboot={"payload": {"on_exit": "reboot", "boot_ms": 100, "max_boots": 2}})
    with system.connect() as client:
        client["payload"].request(**OVERLOAD)  # it stays armed: every boot crashes as the first one did
        with pytest.raises(BridgeError, match="payload at .* s of simulated time"):
            client.step(seconds=60)
    assert system.exited() == ["payload"]
    simulation = system.elements["payload"]
    assert simulation.crashes == 2 and "boot loop" in simulation.boot_loop
    assert simulation.assertion(), "the log of the last boot ends with its assert"


def test_a_task_that_hangs_is_caught_by_the_watchdog_and_repeats_to_the_byte(start, tmp_path, monkeypatch):
    """An IMU that holds its bus: the task that reads it never comes back, and what services the watchdog waits
    for that task"""
    monkeypatch.setenv("WSTS_STEP_LIMIT_MS", "1000")
    runs = []
    for name in ("first", "second"):
        system = start(name)
        with system.connect() as client:
            payload = client["payload"]
            client.step(seconds=2)
            payload.model_set("imu", "holds_bus", "1")
            client.step(seconds=2)
            status = payload.status()
            assert status["boot"] == 1 and "stuck" not in status and "Payload.rateGroup10Hz since tick 41" in status["hung"]
            client.step(seconds=1.5)
            assert client.down() == ["payload"]
            client.step(seconds=2)  # it hangs again: a reset of the computer does not power-cycle the device
            status = client["payload"].status()
            assert status["boot"] == 2 and status["boot_kind"] == "watchdog" and status["hung"]
            assert status["boot_cause"].startswith("watchdog on watchdogPin not serviced for 3000 ms: Payload.rateGroup10Hz "
                                                   "hangs")
            assert client["cdh"].status()["boot"] == 1
        assert set(system.stop().values()) == {0}, "though its tasks cannot be joined"
        runs.append(recordings(tmp_path / name))
    assert runs[0] == runs[1]


def test_a_task_that_is_at_one_message_for_an_hour_is_caught_too(mission, tmp_path):
    """A hang in simulated time alone, with a fault: less urgent tasks do not run meanwhile"""
    with Simulation(mission / "payload", auto_ports=True, log_dir=tmp_path / "logs", stepped=True) as simulation:
        with simulation.connect() as sim:
            sim.pause()
            before = sim.step(40)
            sim.fault_set("task:Payload.rateGroup10Hz", "slow", arg=3_600_000_000, count=1)
            sim.request("step", ticks=120)
            wait_for(lambda: simulation.boot == 2 and not simulation.down)
            sim.reconnect(timeout=T)
            wait_for(lambda: sim.status()["paused"])  # the rest of the step
            status = sim.status()
            assert status["tick"] == before + 120 and status["boot"] == 2
            assert status["boot_cause"] == "watchdog on watchdogPin not serviced for 3000 ms"
            assert status["active_faults"] == 0 and "hung" not in status and "turn_passed_on" not in status
        assert simulation.stop() == 0


@pytest.mark.parametrize("what", ["watchdog", "stop"])
def test_the_run_command_says_which_task_hung(mission, tmp_path, what):
    """At the end of a run that nothing had reset the computer in, or at once"""
    scenario = tmp_path / "scenario.jsonl"
    scenario.write_text('{"tick": 40, "op": "model_set", "model": "imu", "key": "holds_bus", "value": "1"}\n')
    done = subprocess.run([sys.executable, "-m", "fprime_wsts.cli", "run", str(mission / "payload"), "--stepped",
                           "--json", "--auto-ports", "--duration", "4", "--log-dir", str(tmp_path / "logs"),
                           "--scenario", str(scenario)], capture_output=True, text=True, timeout=60,
                          env={**os.environ, "WSTS_STEP_LIMIT_MS": "1000", "WSTS_HUNG_TASK": what})
    summary = json.loads(done.stdout)
    assert done.returncode == 1
    if what == "stop":
        assert "Payload.rateGroup10Hz is blocked in the host" in summary["stuck"] and "hung" not in summary
    else:
        assert summary["sim_seconds"] == 4 and summary["hung"].startswith("Payload.rateGroup10Hz since tick 41")
        assert "a task hung" in done.stderr


@pytest.mark.parametrize("stepped", [True, False])
def test_a_single_deployment_reboots_in_the_middle_of_a_step(mission, tmp_path, stepped):
    with Simulation(mission / "payload", auto_ports=True, log_dir=tmp_path / "logs", stepped=stepped) as simulation:
        with simulation.connect() as sim:
            sim.pause()
            before = sim.step(20)
            assert simulation.boot == 1
            sim.resume()
            sim.reboot("requested by a test")
            status = sim.status()
            assert status["boot"] == 2 and status["tick"] >= before + 20, "down for a second: 20 ticks"
            assert not status["paused"]
            sim.pause()
            assert sim.step(5)
    assert (tmp_path / "logs" / "sim.boot2.log").is_file()


def test_the_run_command_reboots_and_says_so(mission, tmp_path):
    scenario = tmp_path / "scenario.jsonl"
    scenario.write_text('{"tick": 40, "op": "reboot", "cause": "watchdog"}\n'
                        '{"tick": 45, "op": "fault_set", "endpoint": "task:Payload.fpga", "kind": "slow", "arg": 3}\n')
    done = subprocess.run([sys.executable, "-m", "fprime_wsts.cli", "run", str(mission / "payload"), "--stepped",
                           "--json", "--auto-ports", "--duration", "6", "--log-dir", str(tmp_path / "logs"),
                           "--scenario", str(scenario), "--record", str(tmp_path / "record.jsonl")],
                          capture_output=True, text=True, timeout=60)
    summary = json.loads(done.stdout)
    assert done.returncode == 0, done.stderr
    assert summary["sim_seconds"] == 6 and summary["final_status"]["scenario_state"] == "completed"
    assert summary["final_status"]["active_faults"] == 1, "set while it was down"
    assert summary["boots"] == [{"boot": 1, "tick": 0}, {"boot": 2, "tick": 59, "kind": "power cycle", "cause": "watchdog"}]


# ---- The session's system, with the ground system connected ----


@pytest.mark.parametrize("element", ELEMENTS)
def test_commands_get_through_after_a_reboot(gds, wsts_system, element):
    before = wsts_system[element].status()["boot"]
    wsts_system.reboot(element)
    assert wsts_system.down() == [] and wsts_system.links_up()
    assert wsts_system[element].status()["boot"] == before + 1
    gds.assert_event("wstsControl.SimBooted", [before + 1, "requested"], timeout=T)
    gds.clear_histories()
    gds.send_and_assert_command("CdhCore.cmdDisp.CMD_NO_OP", timeout=T)
    gds.send_command("Payload.instrument.TAKE_SAMPLE", [5])
    gds.assert_event("Payload.instrument.SampleTaken", timeout=T)


def test_a_command_from_the_ground_reboots_the_computer(gds, wsts_system):
    before = wsts_system["payload"].status()["boot"]
    gds.send_command("Payload.wstsControl.SIM_REBOOT", ["POWER_CYCLE"])
    gds.assert_event("Payload.wstsControl.SimBooted", [before + 1, "ground command"], timeout=T)


@pytest.mark.parametrize("command, kind, cause", [
    ("Payload.watchdog.STOP_SERVICE", "WATCHDOG", "watchdog on watchdogPin not serviced for 3000 ms"),
    ("Payload.watchdog.RESTART", "SOFTWARE", "flight software called reboot()"),
    ("Payload.wstsControl.SIM_REBOOT", "RESET", "ground command"),
])
def test_a_reset_leaves_the_registers_flight_software_wrote(gds, wsts_system, command, kind, cause):
    """A missed watchdog, flight software's own reboot(), and a command: the FPGA's LEDs stay as they were set"""
    before = wsts_system["payload"].status()["boot"]
    pattern = 0x50 + before
    gds.send_command("Payload.fpga.FPGA_SET_LEDS", [pattern])
    leds = lambda: int(wsts_system["payload"].request("reg_get", endpoint="fpgaRegs", offset=0x14)["value"], 0)  # noqa: E731
    wait_for(lambda: leds() == pattern)
    gds.send_command(command, ["RESET"] if "SIM_REBOOT" in command else [])
    gds.assert_event("Payload.wstsControl.SimBooted", [before + 1, cause], timeout=T)
    gds.assert_telemetry("Payload.wstsControl.BootKind", kind, timeout=T)
    gds.assert_telemetry("Payload.wstsControl.BootNumber", before + 1, timeout=T)
    # F Prime cuts the text of a channel at FW_TLM_STRING_MAX_SIZE
    gds.assert_telemetry("Payload.wstsControl.BootCause", cause[:40], timeout=T)
    wait_for(lambda: wsts_system.down() == [] and wsts_system.links_up())
    assert leds() == pattern


def test_a_reboot_in_lockstep_of_the_running_system(gds, wsts_system):
    wsts_system.pause()
    wsts_system.set_stepped(True)
    try:
        before = wsts_system["cdh"].status()["boot"]
        wsts_system.step(seconds=0.5)
        wsts_system.reboot("cdh")
        wsts_system.step(seconds=2)
        assert wsts_system["cdh"].status()["boot"] == before + 1
        gds.send_command("CdhCore.cmdDisp.CMD_NO_OP", [])
        for _ in range(50):
            wsts_system.step(seconds=0.2)
            if events_seen(gds, "NoOpReceived"):
                break
        gds.assert_event("CdhCore.cmdDisp.NoOpReceived", timeout=T)
    finally:
        wsts_system.set_stepped(False)
        wsts_system.resume()
