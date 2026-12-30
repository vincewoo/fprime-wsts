"""What a simulation does, on a deployment of an older F Prime release: flight software takes
commands and reports, and the simulation's clock drives it."""

import time
from pathlib import Path

from fprime_wsts.bridge import WstsBridge
from fprime_wsts.runner import Simulation

T = 10  # seconds allowed for an event or channel to arrive


def test_flight_software_takes_a_command(gds):
    gds.send_and_assert_command("CdhCore.cmdDisp.CMD_NO_OP", max_delay=T)
    gds.assert_event("CdhCore.cmdDisp.NoOpReceived", timeout=T)


def test_telemetry_comes_down(gds):
    # The channel is written with a command alone: the value of the last test's may have come down before this one began
    gds.send_and_assert_command("CdhCore.cmdDisp.CMD_NO_OP", max_delay=T)
    gds.assert_telemetry("CdhCore.cmdDisp.CommandsDispatched", timeout=T)


def test_the_simulations_own_commands_and_channels_are_there(gds, wsts):
    wsts.pause()  # which stops the downlink, but not the uplink
    gds.send_command("Ref.wstsControl.SIM_RESUME")
    deadline = time.monotonic() + T
    while wsts.status()["paused"]:
        assert time.monotonic() < deadline, "the command did not resume the simulation"
        time.sleep(0.1)
    gds.assert_telemetry("Ref.wstsControl.SimTicks", timeout=T)


def test_the_clock_drives_the_rate_groups(wsts_simulation, wsts):
    wsts.pause()
    before = wsts.status()["tick"]
    wsts.step(3)
    wsts.wait_quiescent()
    status = wsts.status()
    assert status["tick"] == before + 3 and status["errors"] == 0
    wsts.resume()


def test_it_runs_in_stepped_time(request, tmp_path):
    """In a run of its own, without a GDS: rate groups, tasks and timers follow simulated time"""
    simulation = Simulation(Path(request.config.getoption("--wsts-deployment")), auto_ports=True, stepped=True,
                            log_dir=tmp_path / "logs", files_dir=tmp_path / "files")
    simulation.start()
    try:
        with WstsBridge(simulation.bridge) as bridge:
            bridge.pause()
            before = bridge.status()
            began = time.monotonic()
            bridge.step(20)
            bridge.wait_quiescent()
            after = bridge.status()
            assert after["stepped"] and after["tick"] == before["tick"] + 20
            simulated = 20 * after["tick_period_ns"] / 1e9
            assert time.monotonic() - began < simulated / 2, "simulated time was waited for"
            assert not after.get("stuck")
    finally:
        simulation.stop()
