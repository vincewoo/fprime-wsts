"""A microcontroller's flight software on a workstation: the ground link is a UART that a rate group
polls, main() cycles the timer for ever, and a command reboots the board by a call to Zephyr."""

import json
import subprocess
import sys
import time

T = 15  # seconds allowed for an event or channel to arrive; main() sleeps for the first three


def test_flight_software_takes_a_command_over_its_uart(gds, wsts):
    gds.send_and_assert_command("CdhCore.cmdDisp.CMD_NO_OP", max_delay=T)
    gds.assert_event("CdhCore.cmdDisp.NoOpReceived", timeout=T)
    traffic = wsts.bus_stats()["comDriver"]
    assert traffic["bytes_to_flight"] > 0 and traffic["bytes_to_device"] > 0


def test_telemetry_packets_come_down(gds):
    # Written with a command alone: the value of the last test's may have come down before this one began
    gds.send_and_assert_command("CdhCore.cmdDisp.CMD_NO_OP", max_delay=T)
    gds.assert_telemetry("CdhCore.cmdDisp.CommandsDispatched", timeout=T)


def test_the_timer_that_main_cycles_is_the_clock(wsts):
    wsts.pause()
    before = wsts.status()
    wsts.step(300)
    wsts.wait_quiescent()
    after = wsts.status()
    assert after["tick"] == before["tick"] + 300 and after["errors"] == 0
    assert after["tick_period_ns"] == 1_000_000, "as timer.configure() was told"
    wsts.resume()


def test_a_command_reboots_the_board(gds, wsts_simulation, wsts):
    boot = wsts.status()["boot"]
    gds.send_command("CdhCore.fatalHandler.RESTART")
    deadline = time.monotonic() + T
    while wsts_simulation.boot != boot + 1 or wsts_simulation.down:
        assert time.monotonic() < deadline, "it did not boot again"
        time.sleep(0.1)
    wsts.reconnect(timeout=T)
    assert wsts.status()["boot_kind"] == "software"
    gds.clear_histories()
    gds.send_and_assert_command("CdhCore.cmdDisp.CMD_NO_OP", max_delay=T)


def test_two_runs_in_stepped_time_send_the_same_bytes(request, tmp_path):
    """Runs of their own, which end although main() never leaves its loop"""
    recordings = []
    recording = tmp_path / "run.jsonl"
    for _ in range(2):
        began = time.monotonic()
        done = subprocess.run([sys.executable, "-m", "fprime_wsts", "run",
                               request.config.getoption("--wsts-deployment"), "--stepped", "--auto-ports",
                               "--duration", "60", "--log-dir", str(tmp_path / "logs"), "--json",
                               "--record", str(recording)], capture_output=True, text=True, timeout=120)
        assert done.returncode == 0, done.stderr
        summary = json.loads(done.stdout)
        assert summary["exit_code"] == 0 and not summary.get("stuck")
        assert summary["final_status"]["tick"] == 60_000 and time.monotonic() - began < 60
        recordings.append(recording.read_bytes())
        recording.unlink()
    assert len(recordings[0].splitlines()) > 50, "there is something to compare"
    assert recordings[1] == recordings[0]
