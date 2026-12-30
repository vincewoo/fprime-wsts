"""Surrogates as `fprime-wsts scaffold` leaves them, under flight software that uses the drivers they stand in
for: nothing in them was written by hand."""

import json
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path

import pytest
from fprime_gds.common.testing_fw import predicates

T = 15  # seconds allowed for an event or channel to arrive
TOP = "CuriosityReference"
SENSOR = 0x29


def command(gds, name, *args):
    """Send it and wait until it is done: this dispatcher reports only that"""
    gds.clear_histories()
    gds.send_command(f"{TOP}.{name}", list(args))
    gds.assert_event(f"{TOP}.cmdDisp.OpCodeCompleted", timeout=T)


@pytest.fixture
def sensor(wsts):
    """A device on the I2C bus: the write is the register's number, the read its two bytes"""
    seen = []

    def transact(write: bytes, read_length: int):
        seen.append(bytes(write))
        return 0, bytes([write[0], 0x5A])[:read_length]

    wsts.serve_i2c("boardI2c", SENSOR, transact)
    return seen


def test_the_ground_link_runs_over_the_own_uart(gds, wsts):
    command(gds, "cmdDisp.CMD_NO_OP")
    gds.assert_event(f"{TOP}.cmdDisp.NoOpReceived", timeout=T)
    for _ in range(8):  # more than the driver has receive buffers: flight software gives each back
        command(gds, "cmdDisp.CMD_NO_OP")
    traffic = wsts.bus_stats()["comDriver"]
    assert traffic["bytes_to_flight"] > 0 and traffic["bytes_to_device"] > 0


def test_the_own_timer_is_the_tick(gds, wsts):
    wsts.pause()
    before = wsts.status()
    wsts.step(80)
    after = wsts.status()
    assert after["tick"] == before["tick"] + 80 and after["errors"] == 0
    assert after["tick_period_ns"] == 125_000_000, "the 8 Hz that rateDriver.configure(TC3, 8) was told"
    wsts.resume()


def test_an_i2c_transfer_is_reported_from_the_main_loop(gds, sensor):
    command(gds, "board.I2C", SENSOR, 0x17)
    gds.assert_event(f"{TOP}.board.I2cRead", ["SUCCESS", 0x175A], timeout=T)
    assert sensor[-1] == b"\x17"


def test_an_i2c_failure_has_the_drivers_own_status(gds, wsts, sensor):
    command(gds, "board.I2C", 0x33, 0)
    gds.assert_event(f"{TOP}.board.I2cRead", ["NACK", predicates.always_true()], timeout=T)
    wsts.fault_set("boardI2c", "error", arg=2)
    try:
        command(gds, "board.I2C", SENSOR, 0)
        gds.assert_event(f"{TOP}.board.I2cRead", ["BUS_FAULT", predicates.always_true()], timeout=T)
    finally:
        wsts.fault_clear("boardI2c")


def test_chips_of_one_spi_bus_have_a_device_each(gds, wsts):
    wsts.serve_spi("boardSpi", lambda write, length: (0, bytes(b ^ 0xFF for b in write)[:length]))
    command(gds, "board.SPI", "FLASH", 0x1234)
    gds.assert_event(f"{TOP}.board.SpiRead", ["SUCCESS", 0x1234 ^ 0xFFFF], timeout=T)
    wsts.serve_spi("boardSpi_1", lambda write, length: (0, bytes(reversed(write))[:length]))
    command(gds, "board.SPI", "RADIO", 0x1234)
    gds.assert_event(f"{TOP}.board.SpiRead", ["SUCCESS", 0x3412], timeout=T)
    command(gds, "board.SPI", "FLASH", 0x1234)
    gds.assert_event(f"{TOP}.board.SpiRead", ["SUCCESS", 0x1234 ^ 0xFFFF], timeout=T)
    wsts.fault_set("boardSpi", "error", arg=1)
    try:
        command(gds, "board.SPI", "FLASH", 0)
        gds.assert_event(f"{TOP}.board.SpiRead", ["FAILURE", predicates.always_true()], timeout=T)
    finally:
        wsts.fault_clear("boardSpi")


def test_the_simulations_own_events_do_not_run_beside_the_main_loop(gds, wsts, sensor):
    """Wsts.SimControl has a thread, and this flight software nothing that keeps two apart: its events and telemetry
    come between two passes of the loop. When they did not, a run like this one ended on an assert of flight's"""
    for _ in range(150):
        gds.send_command(f"{TOP}.cmdDisp.CMD_NO_OP")
        wsts.fault_set("boardI2c", "error", arg=2)
        wsts.fault_clear("boardI2c")
        time.sleep(0.03)
    command(gds, "cmdDisp.CMD_NO_OP")


def uplink(dictionary: Path, name: str, *arguments: bytes) -> str:
    """A command as the GDS frames it for this deployment"""
    commands = {c["name"]: c["opcode"] for c in json.loads(dictionary.read_text())["commands"]}
    packet = struct.pack(">BI", 0, commands[f"{TOP}.{name}"]) + b"".join(arguments)
    frame = struct.pack(">II", 0xDEADBEEF, len(packet)) + packet
    return (frame + struct.pack(">I", zlib.crc32(frame))).hex()


def test_two_runs_in_stepped_time_send_the_same_bytes(request, tmp_path):
    """The surrogates hand over in simulated time, on the main loop's thread"""
    dictionary = Path(request.config.getoption("--dictionary"))
    scenario = tmp_path / "commands.jsonl"
    actions = [(80 + 10 * i, uplink(dictionary, *(("board.I2C", bytes([SENSOR, i])) if i % 2 else (
        "board.SPI", struct.pack(">IH", 1, i))))) for i in range(40)]
    scenario.write_text("".join(json.dumps(
        {"tick": tick, "op": "inject_bytes", "endpoint": "comDriver", "data": data}) + "\n" for tick, data in actions))
    recordings = []
    recording = tmp_path / "run.jsonl"
    for _ in range(2):
        done = subprocess.run([sys.executable, "-m", "fprime_wsts", "run",
                               request.config.getoption("--wsts-deployment"), "--stepped", "--auto-ports",
                               "--duration", "100", "--log-dir", str(tmp_path / "logs"), "--json",
                               "--record", str(recording), "--scenario", str(scenario)], capture_output=True, text=True, timeout=120)
        assert done.returncode == 0, done.stderr
        summary = json.loads(done.stdout)
        assert summary["exit_code"] == 0 and not summary.get("stuck") and summary["final_status"]["tick"] == 800
        recordings.append(recording.read_bytes())
        recording.unlink()
    endpoints = [json.loads(line).get("endpoint") for line in recordings[0].splitlines()]
    assert endpoints.count("boardI2c") == 20 and endpoints.count("boardSpi") == 20, "each command reached its driver"
    assert recordings[1] == recordings[0]
