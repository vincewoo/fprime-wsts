"""Switched power (docs/user-guide/power.md) in the Mission example: Payload switches its IMU
(imuSwitch, supply imuRail), and Cdh switches Payload (payloadSwitch, supply payload). Whole runs in
lockstep are started here, on ports of their own; the session's system is switched in real time from
the ground."""

import pytest

from conftest import T
from fprime_wsts.dynamics import parse_specs
from fprime_wsts.lockstep import Conductor
from test_reboots import mission, recordings, start, wait_for  # noqa: F401  (fixtures)

#: What ImuManager writes to the IMU's register 0x1A when it configures it
CONFIGURED = 3
CUT = "power switched off by cdh"


def configuration(payload):
    return int(payload.request("model_get", model="imu", key="reg.0x1A")["value"], 0)


# ---- Lockstep ----


def test_flight_software_loses_and_finds_what_is_switched_and_repeats_to_the_byte(start, tmp_path):  # noqa: F811
    runs = []
    for name in ("first", "second"):
        system = start(name)
        with system.connect() as client:
            payload, cdh = client["payload"], client["cdh"]
            client.step(seconds=2)
            assert payload.power() == {"imuRail": "on"} and cdh.power() == {"payload": "on"}
            assert configuration(payload) == CONFIGURED
            # Only the IMU: its settings are lost, and flight software writes them again
            payload.power_set("imuRail", "off")
            client.step(seconds=1)
            assert configuration(payload) == 0 and payload.status()["boot"] == 1
            assert payload.bus_stats()["i2cBus"]["addresses"]["0x40"]["errors"] == 0, "its neighbour has power"
            payload.power_set("imuRail", "auto")
            assert payload.power() == {"imuRail": "settling"}, "it answers 50 ms from now"
            client.step(seconds=1)
            assert payload.power() == {"imuRail": "on"} and configuration(payload) == CONFIGURED
            # The whole computer, with the IMU
            cdh.power_set("payload", "off")
            client.step(seconds=3)
            assert client.down() == ["payload"] and client.time() == pytest.approx(7.0, abs=0.1)
            cdh.power_set("payload", "auto")
            client.step(seconds=3)
            status = client["payload"].status()
            assert (status["boot"], status["boot_kind"], status["boot_cause"]) == (2, "power cycle", CUT)
            assert client.links_up() and configuration(client["payload"]) == CONFIGURED
        assert set(system.stop().values()) == {0}
        runs.append(recordings(tmp_path / name))
    assert set(runs[0]) == {"cdh.jsonl", "payload.jsonl", "payload.boot2.jsonl"}
    assert runs[0] == runs[1]


def test_a_plant_takes_the_supply_away(start, tmp_path):  # noqa: F811
    """A battery that is empty for a second: flight software has not switched the IMU off"""
    (tmp_path / "battery.py").write_text(
        "class Battery:\n    def step(self, t, dt, inputs):\n        return {'volts': 2.0 if 2 <= t + dt < 3 else 7.0}\n"
        "def create(params):\n    return Battery()\n")
    [spec] = parse_specs([{"name": "battery", "python": str(tmp_path / "battery.py"),
                           "outputs": {"volts": [{"element": "payload", "supply": "imuRail", "above": 5}]}}],
                         "test", elements=["cdh", "payload"])
    system = start()
    with Conductor(system.description, dynamics=[spec]) as conductor:
        conductor.wait_ready(20.0, alive=lambda: not system.exited())
        seen = []
        for seconds in (1.5, 2.5, 4.0):
            conductor.run(until_ns=int(seconds * 1e9))
            seen.append((conductor.state["payload"]["power"]["imuRail"], configuration(conductor.bridges["payload"])))
    assert seen == [("on", CONFIGURED), ("off", 0), ("on", CONFIGURED)]


def test_a_snapshot_of_a_run_that_switched_a_device(start, mission, tmp_path):  # noqa: F811
    """Only the computer's own power makes a boot, which a snapshot cannot have"""
    from fprime_wsts import snapshots
    from fprime_wsts.runner import SystemSimulation

    system = start(journal=True)
    with system.connect() as client:
        client.step(seconds=1)
        client["payload"].power_set("imuRail", "off")
        client.step(seconds=1)
        snapshot = snapshots.take(system.log_dir, tmp_path / "snapshot")
    system.stop()
    with SystemSimulation(snapshot.directory, auto_ports=True, restore=snapshot, log_dir=tmp_path / "restored") as restored:
        with Conductor(restored.description) as conductor:
            conductor.wait_ready(20.0, alive=lambda: not restored.exited())
            restored.complete_restore(conductor, keep_going=lambda: not restored.exited())
            payload = conductor.bridges["payload"]
            assert payload.power() == {"imuRail": "off"} and configuration(payload) == 0


# ---- The session's system, from the ground ----


def test_the_imu_loses_its_settings_when_only_its_supply_is_cut(gds, wsts_system):
    wsts_system.reboot("payload")  # a test before this one may have left the IMU without a model
    gds.assert_event("Payload.imu.ImuDetected", timeout=T)
    payload = wsts_system["payload"]
    wait_for(lambda: configuration(payload) == CONFIGURED)
    boot = payload.status()["boot"]
    gds.send_command("Payload.imuSwitch.POWER", ["OFF"])
    gds.assert_event("Payload.wstsControl.SupplySwitched", ["imuRail", "OFF", "imuPower low"], timeout=T)
    gds.assert_event("Payload.imu.ImuReadError", timeout=T)
    gds.assert_telemetry("Payload.wstsTlm.imuRail_Powered", False, timeout=T)
    assert configuration(payload) == 0
    gds.send_command("Payload.imuSwitch.POWER", ["ON"])
    gds.assert_event("Payload.imu.ImuRecovered", timeout=T)
    wait_for(lambda: configuration(payload) == CONFIGURED)
    assert payload.status()["boot"] == boot


def test_a_supply_is_held_from_the_ground_whatever_flight_software_does(gds, payload):
    gds.send_command("Payload.wstsEndpoints.POWER_SET", ["imuRail", "OFF"])
    wait_for(lambda: payload.power() == {"imuRail": "off"})
    gds.send_and_assert_command("Payload.imuSwitch.POWER", ["ON"], timeout=T)
    assert payload.power() == {"imuRail": "off"}
    gds.send_command("Payload.wstsEndpoints.POWER_SET", ["imuRail", "AUTO"])
    wait_for(lambda: payload.power() == {"imuRail": "on"})


def test_cdh_turns_payload_off_and_on(gds, wsts_system):
    before = wsts_system["payload"].status()["boot"]
    gds.send_command("Cdh.payloadSwitch.POWER", ["OFF"])
    gds.assert_event("Cdh.wstsControl.SupplySwitched", ["payload", "OFF", "payloadOff high"], timeout=T)
    wait_for(lambda: wsts_system.down() == ["payload"])
    gds.send_and_assert_command("CdhCore.cmdDisp.CMD_NO_OP", timeout=T)
    assert wsts_system.down() == ["payload"], "it stays off"
    gds.send_command("Cdh.payloadSwitch.POWER", ["ON"])
    gds.assert_event("Payload.wstsControl.SimBooted", [before + 1, CUT], timeout=T)
    wait_for(lambda: wsts_system.down() == [] and wsts_system.links_up())
    gds.clear_histories()
    gds.send_command("Payload.instrument.TAKE_SAMPLE", [5])
    gds.assert_event("Payload.instrument.SampleTaken", timeout=T)
