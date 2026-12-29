"""A ground link that is not a socket, carried to the GDS by a ground relay (docs/reference.md,
"Ground relay"): commands go up and telemetry comes down through the flight com stack, the
transceiver model and the relay; faults on the relay's endpoint act on it; and what the GDS
sent is journaled, so that a snapshot restores it."""

import signal
import subprocess
import sys
import time

from fprime_wsts import snapshots
from fprime_wsts.bridge import WstsBridge
from fprime_wsts.runner import read_run_file

T = 10  # seconds allowed for an event or channel to arrive
QUIET = 3  # seconds to watch for something that must not arrive
START = 60  # seconds allowed for a run to start, or to be restored


def test_commands_and_telemetry_cross_the_relay(gds, wsts):
    ground = wsts.status()["ground"]
    assert ground["up"] and ground["endpoint"] == "radioGround" and ground["connections"] == 1
    gds.send_and_assert_command("CdhCore.cmdDisp.CMD_NO_OP", max_delay=T)
    gds.assert_telemetry("CdhCore.cmdDisp.CommandsDispatched", timeout=T)
    ground = wsts.status()["ground"]
    assert ground["uplink_bytes"] > 0 and ground["downlink_bytes"] > 0
    assert ground["dropped_bytes"] == 0 and ground["held_bytes"] == 0
    # Both ways through the transceiver: the model the relay's endpoint ends at
    assert int(wsts.model_get("radio", "from_ground")) == ground["uplink_bytes"]
    assert int(wsts.model_get("radio", "to_ground")) == ground["downlink_bytes"]


def test_a_drop_fault_on_the_relays_endpoint_loses_the_command(gds, wsts):
    wsts.fault_set("radioGround", "drop", direction="to_flight")
    try:
        gds.send_command("CdhCore.cmdDisp.CMD_NO_OP")
        time.sleep(QUIET)
        names = [e.template.get_full_name() for e in gds.get_event_test_history().retrieve()]
        assert "CdhCore.cmdDisp.OpCodeDispatched" not in names, names
    finally:
        wsts.fault_clear()
    # The link is not broken: the next one gets through
    gds.send_and_assert_command("CdhCore.cmdDisp.CMD_NO_OP", max_delay=T)


def test_the_relay_connects_again_after_a_reboot(gds, wsts):
    """The computer with the ground link goes down, and its next boot is reached through the relay as
    the first one was (docs/user-guide/reboots.md)"""
    boot = wsts.status()["boot"]
    wsts.reboot()
    status = wsts.status()
    assert status["boot"] == boot + 1 and status["ground"]["up"]
    gds.clear_histories()
    gds.send_and_assert_command("CdhCore.cmdDisp.CMD_NO_OP", max_delay=T)


def sim_seconds(wsts):
    """The deployment's simulated time: what the relay's passes and rates are counted in"""
    status = wsts.status()
    return status["tick"] * status["tick_period_ns"] / 1e9


def start(command, log_dir):
    """`fprime-wsts run ...` in the background; returns the process and the run file once it is up"""
    process = subprocess.Popen([sys.executable, "-m", "fprime_wsts", "run", *command, "--auto-ports",
                                "--log-dir", str(log_dir)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + START
    while (found := read_run_file(log_dir)) is None:
        assert process.poll() is None and time.monotonic() < deadline, process.stderr.read() if process.poll() else ""
        time.sleep(0.1)
    return process, found


def stop(process):
    process.send_signal(signal.SIGINT)
    process.communicate(timeout=60)
    assert process.returncode == 0, "the deployment stops by itself, relay and all"


def command(run, dictionary, name, *arguments):
    """A command through the run's GDS, as an operator would send it"""
    sent = subprocess.run(["fprime-cli", "command-send", name, "--dictionary", str(dictionary),
                           "--zmq-transport", *run["zmq_transport"],
                           *(["--arguments", *arguments] if arguments else [])],
                          capture_output=True, text=True, timeout=START)
    assert sent.returncode == 0, sent.stderr


def no_op(run, dictionary):
    command(run, dictionary, "CdhCore.cmdDisp.CMD_NO_OP")


KEEPALIVE = b"sitting well".hex()  # what fprime-gds sends twice a second on its own


def commands_uplinked(log_dir):
    """What the GDS sent other than its keepalives, as the run's journal has it so far (written line by line)"""
    journal = log_dir / snapshots.JOURNAL
    lines = journal.read_text().splitlines() if journal.exists() else []
    return sum(1 for line in lines
               if '"op":"inject_bytes"' in line and '"via":"ground"' in line and KEEPALIVE not in line)


def wait_for_command(log_dir, count):
    deadline = time.monotonic() + T
    while commands_uplinked(log_dir) < count:
        assert time.monotonic() < deadline, "the command did not come through the relay"
        time.sleep(0.2)
    time.sleep(1)  # and is handled: flight software runs on meanwhile


def no_ops_received(log_dir):
    """Read once the run has stopped: the deployment's output reaches sim.log in blocks while it runs"""
    return (log_dir / "sim.log").read_text().count("NoOpReceived")


def test_a_command_from_the_gds_is_journaled_and_restored(deployment_dir, tmp_path):
    dictionary = deployment_dir / "build-artifacts/Linux/Cdh/dict/CdhTopologyDictionary.json"
    original = tmp_path / "original"
    process, run = start([str(deployment_dir), "--stepped", "--journal", "--gds"], original)
    try:
        no_op(run, dictionary)
        wait_for_command(original, 1)
        snapshot = snapshots.take(original, tmp_path / "snapshot")
    finally:
        stop(process)
    assert no_ops_received(original) == 1

    # Restored with a GDS of its own: the replay gives flight software the journal's command (the
    # restore's check fails at the first record that differs, a keepalive of the new GDS included),
    # and nothing of what the new GDS sends until the run is past the snapshot's tick
    restored_dir = tmp_path / "restored"
    restored, run = start(["--from", str(snapshot.path), "--gds"], restored_dir)
    try:
        with WstsBridge(run["bridge"], request_timeout=START) as sim:
            status = sim.status()
            assert status["paused"] and status["tick"] == snapshot.tick
            assert status["ground"]["up"], "the relay is connected to the new GDS meanwhile"
            sim.resume()
            no_op(run, dictionary)
            wait_for_command(restored_dir, 2)
    finally:
        stop(restored)
    assert no_ops_received(restored_dir) == 2, "the journal's NO_OP once, and the new one"


def test_a_run_whose_storage_failed_over_a_reboot_is_restored(deployment_dir, tmp_path):
    """Parameters are saved, never synced, then saved again and cut off by a reset. The restored run has the
    boots, the file and the armed faults of the original (docs/user-guide/storage.md)"""
    dictionary = deployment_dir / "build-artifacts/Linux/Cdh/dict/CdhTopologyDictionary.json"
    original, restored_dir = tmp_path / "original", tmp_path / "restored"
    database = "ram0/SensorSimPrmDb.dat"
    parameter = "SensorSim.sensorSim.TEMPERATURE_PRM"
    process, run = start([str(deployment_dir), "--stepped", "--journal", "--gds"], original)
    try:
        with WstsBridge(run["bridge"], request_timeout=START) as sim:
            sim.set_rate(1)
            sim.fault_set("file:/ram0/*", "full", arg=60)
            command(run, dictionary, f"{parameter}_SET", "30.5")
            command(run, dictionary, f"{parameter}_SAVE")
            command(run, dictionary, "SensorSim.prmDb.PRM_SAVE_FILE")
            wait_for_command(original, 3)
            sim.fault_set("file:*", "unsynced")
            sim.fault_set(f"file:/{database}", "cut_off", arg=10)
            command(run, dictionary, "SensorSim.prmDb.PRM_SAVE_FILE")
            deadline = time.monotonic() + T
            while not sim.lost:
                assert time.monotonic() < deadline, "the save was not cut off"
                time.sleep(0.1)
            sim.reconnect(timeout=T)
            time.sleep(1)
            snapshot = snapshots.take(original, tmp_path / "snapshot", resume=False)
            stored = (original / snapshots.SANDBOX / database).read_bytes()
    finally:
        stop(process)
    assert snapshot.boots == 2 and stored
    restored, run = start(["--from", str(snapshot.path)], restored_dir)
    try:
        with WstsBridge(run["bridge"], request_timeout=START) as sim:
            assert sim.status()["boot"] == 2 and sim.status()["tick"] == snapshot.tick
            assert (restored_dir / snapshots.SANDBOX / database).read_bytes() == stored
    finally:
        stop(restored)


def test_outside_a_pass_nothing_crosses_the_link(gds, wsts):
    """A pass schedule set while the deployment runs (model_set, a journaled action): the next pass
    is far ahead, so the station has lost the spacecraft"""
    now = sim_seconds(wsts)
    wsts.model_set("ground_relay", "passes", f"{now + 10000:.0f}-{now + 10600:.0f}")
    try:
        before = wsts.status()["ground"]
        assert not before["in_pass"]
        gds.send_command("CdhCore.cmdDisp.CMD_NO_OP")
        time.sleep(QUIET)
        ground = wsts.status()["ground"]
        assert ground["uplink_dropped_bytes"] > before["uplink_dropped_bytes"], "the command was discarded"
        assert ground["uplink_bytes"] == before["uplink_bytes"], "nothing reached flight software"
        assert ground["dropped_bytes"] > before["dropped_bytes"], "and the downlink was lost"
    finally:
        wsts.model_set("ground_relay", "passes", "")
    assert wsts.status()["ground"]["in_pass"]
    gds.send_and_assert_command("CdhCore.cmdDisp.CMD_NO_OP", max_delay=T)


def test_a_slow_uplink_hands_flight_software_a_command_over_several_ticks(gds, wsts):
    """At 300 bits a second a command frame takes the better part of a second of simulated time:
    the flight deframer is given it in pieces, as a radio would, and still dispatches it"""
    wsts.model_set("ground_relay", "uplink_bps", 300)
    try:
        assert wsts.model_get("ground_relay", "uplink_bps") == "300"
        start = sim_seconds(wsts)
        gds.send_and_assert_command("CdhCore.cmdDisp.CMD_NO_OP", max_delay=T)
        assert sim_seconds(wsts) - start > 0.3, "it took simulated time to cross"
    finally:
        wsts.model_set("ground_relay", "uplink_bps", 0)
    # What still waited (the GDS also sends a keep-alive text) goes out now, not during the next test
    deadline = time.monotonic() + T
    while int(wsts.model_get("ground_relay", "queued_uplink")):
        assert time.monotonic() < deadline, "the uplink's queue did not empty"
        time.sleep(0.05)


def test_bit_errors_on_the_link_lose_the_command(gds, wsts):
    """A bit error every 40 bits on the way up: the frame's check fails in the flight deframer"""
    wsts.fault_set("radioGround", "bit_errors", arg=40, direction="to_flight")
    try:
        gds.send_command("CdhCore.cmdDisp.CMD_NO_OP")
        time.sleep(QUIET)
        names = [e.template.get_full_name() for e in gds.get_event_test_history().retrieve()]
        assert "CdhCore.cmdDisp.OpCodeDispatched" not in names, names
        assert wsts.status()["active_faults"] >= 1
    finally:
        wsts.fault_clear()
    # An error in a frame's length field makes the flight deframer wait for as many bytes as it says now, up
    # to 1024, and take the next commands for them. Where the errors fall depends on when the GDS sent its
    # keep-alive text. Idle bytes fill such a frame; then the next command gets through
    wsts.inject_bytes("radioGround", bytes(1024))
    gds.send_and_assert_command("CdhCore.cmdDisp.CMD_NO_OP", max_delay=T)
