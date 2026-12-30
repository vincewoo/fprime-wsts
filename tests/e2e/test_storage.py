"""Faults of storage (docs/user-guide/storage.md) on a flight component as it is: `SensorSim.prmDb` in Cdh,
F Prime's parameter database, which keeps its file at /ram0/SensorSimPrmDb.dat."""

import json
from pathlib import Path

import pytest

from conftest import T
from fprime_wsts.runner import SystemSimulation
from fprime_wsts.snapshots import SANDBOX

DATABASE = "/ram0/SensorSimPrmDb.dat"
PRM_DB = "SensorSim.prmDb"
TEMPERATURE = "SensorSim.sensorSim.TEMPERATURE_PRM"


def save(gds, value):
    """The parameter to its database, and that to its file"""
    gds.send_and_assert_command(f"{TEMPERATURE}_SET", [value], timeout=T)
    gds.send_and_assert_command(f"{TEMPERATURE}_SAVE", [], timeout=T)
    gds.send_and_assert_command(f"{PRM_DB}.PRM_SAVE_FILE", [], timeout=T)


@pytest.fixture
def database(gds, cdh, wsts_system_simulation):
    """The file as the host has it, saved, and gone after the test"""
    path = wsts_system_simulation.elements["cdh"].directory / "wsts-files" / DATABASE[1:]
    path.unlink(missing_ok=True)
    save(gds, 30.0)
    gds.clear_histories()
    yield path
    cdh.fault_clear()
    path.unlink(missing_ok=True)
    gds.send_and_assert_command(f"{TEMPERATURE}_SET", [21.5], timeout=T)


def test_a_full_storage(gds, cdh, database):
    database.unlink()
    cdh.fault_set("file:/ram0/*", "full", arg=6)
    gds.send_command(f"{PRM_DB}.PRM_SAVE_FILE", [])
    gds.assert_event("Cdh.wstsControl.FaultTriggered", timeout=T)
    gds.assert_event(f"{PRM_DB}.PrmFileWriteError", timeout=T)
    assert database.stat().st_size == 6


def test_a_file_that_cannot_be_opened_by_command(gds, cdh, database):
    gds.send_command("Cdh.wstsControl.FAULT_SET", [f"file:{DATABASE}:open", "ERROR", "TO_DEVICE", 3, 1, 0])
    gds.assert_event("Cdh.wstsControl.FaultArmed", timeout=T)
    before = database.read_bytes()
    gds.send_command(f"{PRM_DB}.PRM_SAVE_FILE", [])
    gds.assert_event(f"{PRM_DB}.PrmFileWriteError", ["OPEN", 0, 3], timeout=T)
    assert database.read_bytes() == before
    gds.send_and_assert_command(f"{PRM_DB}.PRM_SAVE_FILE", [], timeout=T)


def test_saved_parameters_are_there_after_a_reboot(gds, wsts_system, database):
    boot = wsts_system["cdh"].status()["boot"]
    wsts_system.reboot("cdh")
    gds.assert_event(f"{PRM_DB}.PrmFileLoadComplete", timeout=T)
    assert wsts_system["cdh"].status()["boot"] == boot + 1
    # The simulated sensor reports the saved 30 degrees, not its default of 21.5
    gds.clear_histories()
    gds.assert_telemetry("SensorLink.sensor.Temperature", value=30.0, timeout=T)


def test_a_save_that_a_reset_cuts_off_costs_the_parameters(gds, wsts_system, database):
    """The database writes over the file in place, its CRC last: what was good is gone"""
    cdh = wsts_system["cdh"]
    boot = cdh.status()["boot"]
    saved = database.read_bytes()
    cdh.fault_set(f"file:{DATABASE}", "cut_off", arg=10)
    gds.send_command(f"{PRM_DB}.PRM_SAVE_FILE", [])
    gds.assert_event("Cdh.wstsControl.SimBooted", [boot + 1, f"cut off while it wrote {DATABASE}"], timeout=T)
    assert wsts_system["cdh"].status()["boot_kind"] == "reset"
    assert wsts_system["cdh"].status()["active_faults"] == 0
    left = database.read_bytes()
    assert left[:4] == b"\xff\xff\xff\xff" and left[4:] == saved[4:]
    gds.send_command(f"{PRM_DB}.PRM_LOAD_FILE", [DATABASE, "MERGE"])
    gds.assert_event(f"{PRM_DB}.PrmFileBadCrc", timeout=T)


def test_damage_from_outside_in_runs_that_repeat(request, tmp_path, database):
    """Without the ground. With a journal each run has files of its own, a copy of the manifest's"""
    mission = Path(request.config.getoption("--wsts-system")).resolve()
    good = database.read_bytes()
    scenario = tmp_path / "damage.jsonl"
    scenario.write_text("\n".join(json.dumps({"element": "cdh", **step}) for step in (
        {"time": 1.0, "op": "file_corrupt", "path": DATABASE, "offset": -1, "mask": 1},
        {"time": 1.2, "op": "fault_set", "endpoint": "file:/ram0/*", "kind": "full", "arg": 100},
        {"time": 1.5, "op": "reboot", "reset": True},
        {"time": 3.0, "op": "file_truncate", "path": DATABASE, "size": len(good) - 1})) + "\n")
    runs = []
    for name in ("first", "second"):
        directory = tmp_path / name
        system = SystemSimulation(mission, auto_ports=True, log_dir=directory / "logs", stepped=True, journal=True,
                                  records={"cdh": str(directory / "cdh.jsonl")})
        system.start()
        try:
            with system.connect() as client:
                client.step(seconds=0.5)
                client.run_scenario(scenario)
                client.step(seconds=2)
                damaged = (directory / "logs" / "cdh" / SANDBOX / DATABASE[1:])
                assert damaged.read_bytes() == good[:-1] and database.read_bytes() == good
                client["cdh"].file_corrupt(DATABASE, offset=0, count=4)
                assert damaged.read_bytes()[:4] == bytes(b ^ 0xFF for b in good[:4])
                status = client.status()["cdh"]
                assert status["boot"] == 2 and status["active_faults"] == 1
        finally:
            system.stop()
        runs.append({path.name: path.read_bytes() for path in directory.glob("*.jsonl")})
    assert len(runs[0]) == 2 and runs[0] == runs[1]
    assert b"file_truncate" in runs[0]["cdh.boot2.jsonl"]
