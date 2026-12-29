"""Snapshots (docs/snapshots.md): runs in stepped time that keep a journal, snapshotted between
two ticks, and runs restored from them, checked record by record against what was snapshotted.

Every run here is a process of its own on free ports: the system of the session runs in real
time without a journal."""

import json
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from fprime_wsts import boots, snapshots
from fprime_wsts.bridge import WstsBridge, WstsSystem
from fprime_wsts.runner import Simulation, SystemSimulation, read_run_file

T = 60


def start(command, log_dir):
    """`fprime-wsts run ...` in the background; returns the process and the run file once it is up"""
    process = subprocess.Popen([sys.executable, "-m", "fprime_wsts", "run", *command, "--auto-ports",
                                "--log-dir", str(log_dir)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + T
    while (found := read_run_file(log_dir)) is None:
        assert process.poll() is None and time.monotonic() < deadline, process.stderr.read() if process.poll() else ""
        time.sleep(0.1)
    return process, found


def stop(process):
    process.send_signal(signal.SIGINT)
    process.communicate(timeout=60)


@pytest.fixture
def payload_dir(request):
    return Path(request.config.getoption("--wsts-system")) / "payload"


@pytest.fixture
def payload_snapshot(payload_dir, tmp_path):
    """A journaled Payload run that a client drove (pauses, steps, a fault, injected bytes),
    snapshotted while it ran on, then stopped"""
    process, run = start([str(payload_dir), "--stepped", "--journal"], tmp_path / "original")
    try:
        with WstsBridge(run["bridge"], request_timeout=T) as sim:
            sim.pause()
            sim.step(40)
            sim.fault_set("spw", "drop", direction="to_flight", count=2)
            sim.step(30)
            sim.inject_text("sensorUart", "$TEMP,95.5\n")
            sim.step(50)
            sim.resume()
            time.sleep(0.3)
        snapshot = snapshots.take(tmp_path / "original", tmp_path / "snapshot")
        with WstsBridge(run["bridge"]) as sim:
            status = sim.status()
            assert not status["paused"] and status["tick"] >= snapshot.tick, "it was running: it goes on"
    finally:
        stop(process)
    return snapshot


def test_a_deployment_is_restored_where_it_was_snapshotted(payload_snapshot, wsts_restore):
    assert payload_snapshot.tick > 120 and payload_snapshot.meta["records"] > 1000
    with wsts_restore(payload_snapshot) as sim:
        status = sim.status()
        assert status["paused"] and status["tick"] == payload_snapshot.tick, "held at the snapshot's tick"
        # It goes on from there, as any stepped run does
        sim.step(20)
        assert sim.status()["tick"] == payload_snapshot.tick + 20


def test_two_runs_branch_from_one_snapshot(payload_snapshot, wsts_restore, tmp_path):
    """The same state twice, at once: a fault in one branch and not in the other"""
    with wsts_restore(payload_snapshot) as calm, wsts_restore(payload_snapshot) as faulty:
        faulty.fault_set("i2cBus", "error", arg=3)
        for branch in (calm, faulty):
            branch.subscribe()
            branch.step(10)
        errors = [m for m in faulty.events() if m.get("rec") == "i2c" and m.get("status")]
        assert errors and not [m for m in calm.events() if m.get("rec") == "i2c" and m.get("status")]
        # Each keeps a journal of its own: a snapshot of a snapshot, restored in turn
        again = snapshots.take(calm.log_dir, tmp_path / "again")
        assert again.tick == payload_snapshot.tick + 10
    with wsts_restore(again) as sim:
        assert sim.status()["tick"] == again.tick


def test_a_restore_that_differs_names_where(payload_snapshot, wsts_restore, tmp_path):
    """A journal that does not hold everything flight software was given: the replay differs,
    and the check names the first record that does"""
    journal = payload_snapshot.journal
    lines = journal.read_text().splitlines()
    index = next(i for i, line in enumerate(lines) if '"rec":"bs_rx"' in line and '"src":"inject"' not in line
                 and '"sensorUart"' in line)
    removed = lines.pop(index)  # as if the sensor had said nothing then
    journal.write_text("\n".join(lines) + "\n")
    with pytest.raises(snapshots.RestoreMismatch) as error:
        with wsts_restore(payload_snapshot):
            pass
    # The first record that differs is the one taken out: the restored run has it, the journal not
    assert error.value.index == sum(1 for line in lines[:index] if '"rec"' in line)
    assert error.value.found == removed and "bus record" in str(error.value)


def test_another_build_is_refused(payload_snapshot, wsts_restore):
    meta = json.loads((payload_snapshot.path / snapshots.SNAPSHOT_META).read_text())
    meta["binary_sha256"] = "f" * 64
    (payload_snapshot.path / snapshots.SNAPSHOT_META).write_text(json.dumps(meta))
    with pytest.raises(snapshots.SnapshotError, match="another build"):
        with wsts_restore(payload_snapshot.path):
            pass


def test_a_system_is_restored_at_one_instant(request, wsts_restore, tmp_path):
    """The whole system in lockstep: both elements, and what the hub carries between them"""
    system_dir = Path(request.config.getoption("--wsts-system"))
    process, _ = start([str(system_dir), "--stepped", "--journal"], tmp_path / "original")
    try:
        time.sleep(2)
        subprocess.run([sys.executable, "-m", "fprime_wsts", "ctl", str(tmp_path / "original"), "--element", "payload",
                        "fault_set", "endpoint=spw", "kind=drop", "dir=to_flight", "count=3"], check=False)
        time.sleep(1)
        snapshot = snapshots.take(tmp_path / "original", tmp_path / "snapshot")
    finally:
        stop(process)
    assert snapshot.is_system and set(snapshot.elements) == {"cdh", "payload"}
    ticks = snapshot.meta["elements"]
    # Cdh at 10 Hz, Payload at 20 Hz: one instant
    assert abs(ticks["payload"] - 2 * ticks["cdh"]) <= 2
    with wsts_restore(snapshot) as system:
        assert isinstance(system, WstsSystem)
        statuses = system.status()
        assert {name: s["tick"] for name, s in statuses.items()} == ticks
        assert all(s["paused"] for s in statuses.values())


# ---- Runs that have rebooted (docs/user-guide/reboots.md) ----


def bus_records(log_dir):
    """What went over the buses of a journaled run so far, by boot"""
    return [snapshots.bus_records(path) for path in boots.files(snapshots.read_journal_meta(log_dir)["journal"])]


def test_a_deployment_that_has_rebooted_is_restored(payload_dir, tmp_path):
    """A reset, a missed watchdog and a power cycle, asked for while it runs freely and while it is stepped.
    Both runs then go on alike"""
    original = Simulation(payload_dir, auto_ports=True, log_dir=tmp_path / "original", stepped=True, journal=True)
    restored = None
    try:
        with original.start().connect() as sim:
            sim.fault_set("spw", "drop", direction="to_flight", count=2)
            sim.gpio_force("switchPin", True)
            time.sleep(0.1)
            sim.reboot("one", reset=True)
            sim.pause()
            sim.step(30)
            sim.inject_text("sensorUart", "$TEMP,95.5\n")
            sim.fault_set("watchdogPin", "drop", ticks=80)
            sim.resume()
            deadline = time.monotonic() + T
            while original.boot < 3:
                assert time.monotonic() < deadline, "the watchdog did not reset it"
                time.sleep(0.01)
            sim.reconnect(timeout=T)
            sim.reboot("three")
            sim.pause()
            sim.step(30)
            snapshot = snapshots.take(tmp_path / "original", tmp_path / "snapshot")
            assert snapshot.boots == 4 and [boot.get("cause") for boot in original.boots] == [
                None, "one", "watchdog on watchdogPin not serviced for 3000 ms", "three"]
            sim.step(100)
            restored = Simulation(snapshot.directory, auto_ports=True, log_dir=tmp_path / "restored", restore=snapshot)
            with restored.start().connect() as again:
                assert again.status()["tick"] == snapshot.tick and again.status()["boot"] == 4
                assert restored.boots == original.boots
                again.step(100)
                assert bus_records(tmp_path / "original") == bus_records(tmp_path / "restored")
    finally:
        for simulation in (restored, original):
            if simulation is not None:
                assert simulation.stop() == 0


@pytest.mark.parametrize("ends", ["up", "down", "about to reboot"])
def test_a_system_whose_computers_have_rebooted_is_restored(request, tmp_path, monkeypatch, ends):
    """Each computer reboots, one cuts the other's power, and a task hangs until the watchdog catches it. The
    snapshot is taken with both up, with one down, or with one that was just asked to reboot"""
    monkeypatch.setenv("WSTS_STEP_LIMIT_MS", "1000")
    system_dir = Path(request.config.getoption("--wsts-system")).resolve()
    original = SystemSimulation(system_dir, auto_ports=True, log_dir=tmp_path / "original", stepped=True, journal=True)
    restored = None
    try:
        with original.start().connect() as client:
            client.step(seconds=1)
            client["payload"].gpio_force("switchPin", True)
            client.reboot("payload", reset=True)
            client.step(seconds=1)  # up to the instant it boots at
            client["payload"].inject_text("sensorUart", "$TEMP,95.5\n")
            client.reboot("cdh")
            client["payload"].inject_text("sensorUart", "$TEMP,9.5\n")
            client.step(seconds=2)
            client["payload"].model_set("imu", "holds_bus", "1")  # in every boot from here on
            client.step(seconds=2)
            assert "Payload.rateGroup10Hz since tick" in client["payload"].status()["hung"]
            client["cdh"].request("power_set", supply="payload", state="off")
            client.step(seconds=0.4)
            assert client.down() == ["payload"]
            if ends != "down":
                client["cdh"].request("power_set", supply="payload", state="auto")
                client.step(seconds=3)
                assert client.down() == [] and client["payload"].status()["boot"] == 3
            if ends == "about to reboot":
                client.reboot("cdh")
            snapshot = snapshots.take(tmp_path / "original", tmp_path / "snapshot")
            assert [name for name, element in snapshot.elements.items() if element.down] == client.down()
            client.step(seconds=3)
            restored = SystemSimulation(snapshot.directory, auto_ports=True, log_dir=tmp_path / "restored",
                                        restore=snapshot).start()
            with WstsSystem(restored.description) as again:
                conductor = again.conductor()
                conductor.wait_ready(T)
                restored.complete_restore(conductor)
                assert again.time() == pytest.approx(snapshot.meta["sim_seconds"])
                again.step(seconds=3)
                for name in snapshot.elements:
                    assert bus_records(tmp_path / "original" / name) == bus_records(tmp_path / "restored" / name)
                    assert restored.elements[name].boots == original.elements[name].boots
    finally:
        for system in (restored, original):
            if system is not None:
                assert set(system.stop().values()) == {0}
