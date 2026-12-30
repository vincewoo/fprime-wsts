"""A microcontroller's flight software without an operating system on a workstation: one loop that asks
each driver for work and sleeps (wfi), a ground link over a UART, I2C and GPIO drivers whose interrupts
the loop acts on, and commands and telemetry through tables made as it is built."""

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
EEPROM = 0x50


def command(gds, name, *args):
    """Send it and wait until it is done: this dispatcher reports only that"""
    gds.clear_histories()
    gds.send_command(f"{TOP}.{name}", list(args))
    gds.assert_event(f"{TOP}.cmdDisp.OpCodeCompleted", timeout=T)


@pytest.fixture
def eeprom(wsts):
    """A 24Cxx on the bus the I2C tester drives: a write sets the offset, a read goes on from there"""
    memory = bytearray(range(0x30, 0x40)) + bytearray(240)
    at = [0]

    def transact(write: bytes, read_length: int):
        if write:
            at[0] = write[0]
            memory[at[0]:at[0] + len(write) - 1] = write[1:]
        return 0, bytes(memory[at[0]:at[0] + read_length])

    wsts.serve_i2c("i2cDriver", EEPROM, transact)
    return memory


def test_flight_software_takes_a_command_over_its_uart(gds, wsts):
    command(gds, "cmdDisp.CMD_NO_OP")
    gds.assert_event(f"{TOP}.cmdDisp.NoOpReceived", timeout=T)
    traffic = wsts.bus_stats()["comDriver"]
    assert traffic["bytes_to_flight"] > 0 and traffic["bytes_to_device"] > 0


def test_telemetry_packets_come_down(gds):
    """This packetizer sends a packet when it is told to"""
    time.sleep(1.5)  # the drivers' channels are written once a second
    for packet in (0, 1, 2):
        gds.send_command(f"{TOP}.tlm.SEND_PKT", [packet])
    gds.assert_telemetry(f"{TOP}.rg8Hz.CycleCount", predicates.greater_than(0), timeout=T)
    gds.assert_telemetry(f"{TOP}.comDriver.rxBytes", predicates.greater_than(0), timeout=T)


def test_the_real_time_clock_is_the_tick(gds, wsts):
    wsts.pause()
    before = wsts.status()
    wsts.step(80)
    after = wsts.status()
    assert after["tick"] == before["tick"] + 80 and after["errors"] == 0
    assert after["tick_period_ns"] == 125_000_000, "the 8 Hz that rateDriver.configure() was told"
    wsts.resume()


def test_an_i2c_device_answers_through_the_main_loop(gds, eeprom):
    command(gds, "i2cTester.READ_ONCE")
    gds.assert_event(f"{TOP}.i2cTester.ReadComplete", timeout=T)
    gds.send_command(f"{TOP}.tlm.SEND_PKT", [1])
    gds.assert_telemetry(f"{TOP}.i2cTester.ReadData0", int.from_bytes(eeprom[:4], "big"), timeout=T)
    command(gds, "i2cTester.WRITE_ONCE", 0xA5)
    assert eeprom[0] == 0xA5


def test_an_empty_bus_is_an_error_of_the_drivers_kind(gds):
    gds.send_command(f"{TOP}.i2cTester.READ_ONCE")
    gds.assert_event(f"{TOP}.i2cTester.I2cError", timeout=T)


def test_edges_of_a_pin_reach_the_flight_handler(gds, wsts):
    wsts.gpio_force("inPA23", False)
    gds.clear_histories()
    wsts.gpio_force("inPA23", True)
    event = gds.await_event(f"{TOP}.pinIn.LevelTransitioned", timeout=T)
    assert event is not None and "HIGH" in event.get_display_text()


def test_flight_software_sets_a_pin(gds, wsts):
    for level in (True, False):
        command(gds, "pinOut.SET", "HIGH" if level else "LOW")
        assert wsts.gpio_get("outPA25") is level


def test_a_conversion_reads_the_register_of_its_input(gds, wsts):
    wsts.serve_register("adcDriver", lambda offset, width: 0x5A5 if offset == 4 * 3 else 0)
    command(gds, "probe.ADC")
    gds.assert_event(f"{TOP}.probe.AdcRead", [0x5A5, "ADC_OK"], timeout=T)


def test_an_spi_transfer_selects_its_device(gds, wsts, tmp_path):
    wsts.serve_spi("spiDriver", lambda write, read_length: (0, bytes(b ^ 0xFF for b in write)))
    recording = tmp_path / "spi.jsonl"
    wsts.record_start(str(recording))
    gds.send_command(f"{TOP}.probe.SPI", [0x1234])
    gds.assert_event(f"{TOP}.probe.SpiRead", [0xEDCB, "SPI_OK"], timeout=T)
    wsts.record_stop()
    records = [json.loads(line) for line in recording.read_text().splitlines()]
    seen = [r.get("level", "transfer") for r in records if r.get("endpoint") in ("outPA25", "spiDriver")]
    assert seen == [False, "transfer", True], "the chip select is low for the transfer"


def test_flight_software_resets_the_processor(gds, wsts_simulation, wsts):
    boot = wsts.status()["boot"]
    gds.send_command(f"{TOP}.systemInfo.RESET")
    deadline = time.monotonic() + T
    while wsts_simulation.boot != boot + 1 or wsts_simulation.down:
        assert time.monotonic() < deadline, "it did not boot again"
        time.sleep(0.1)
    wsts.reconnect(timeout=T)
    assert wsts.status()["boot_kind"] == "software"
    gds.assert_event(f"{TOP}.systemInfo.SystemInfo", ["SYSTEM", None, None, None], timeout=T)
    command(gds, "cmdDisp.CMD_NO_OP")


def test_a_reset_starts_the_loop_again(gds, wsts_simulation, wsts):
    boot = wsts.status()["boot"]
    wsts.reboot(reset=True)
    assert wsts.status()["boot"] == boot + 1
    gds.clear_histories()
    command(gds, "cmdDisp.CMD_NO_OP")


def uplink(dictionary: Path, name: str, *arguments: bytes) -> str:
    """A command as the GDS frames it for this deployment"""
    commands = {c["name"]: c["opcode"] for c in json.loads(dictionary.read_text())["commands"]}
    packet = struct.pack(">BI", 0, commands[f"{TOP}.{name}"]) + b"".join(arguments)
    frame = struct.pack(">II", 0xDEADBEEF, len(packet)) + packet
    return (frame + struct.pack(">I", zlib.crc32(frame))).hex()


def test_two_runs_in_stepped_time_send_the_same_bytes(request, tmp_path):
    """Runs of their own, which end although main() never leaves its loop"""
    dictionary = Path(request.config.getoption("--dictionary"))
    scenario = tmp_path / "commands.jsonl"
    actions = [(80, uplink(dictionary, "i2cTester.SET_POLLING", b"\xff"))] + [
        (at, uplink(dictionary, "tlm.SEND_PKT", struct.pack(">H", at // 100 % 3))) for at in range(100, 4700, 100)]
    scenario.write_text("".join(json.dumps(
        {"tick": tick, "op": "inject_bytes", "endpoint": "comDriver", "data": data}) + "\n" for tick, data in actions))
    recordings = []
    recording = tmp_path / "run.jsonl"
    for _ in range(2):
        began = time.monotonic()
        done = subprocess.run([sys.executable, "-m", "fprime_wsts", "run",
                               request.config.getoption("--wsts-deployment"), "--stepped", "--auto-ports",
                               "--duration", "600", "--log-dir", str(tmp_path / "logs"), "--json",
                               "--record", str(recording), "--scenario", str(scenario)], capture_output=True, text=True, timeout=120)
        assert done.returncode == 0, done.stderr
        summary = json.loads(done.stdout)
        assert summary["exit_code"] == 0 and not summary.get("stuck")
        assert summary["final_status"]["tick"] == 4800 and time.monotonic() - began < 60
        recordings.append(recording.read_bytes())
        recording.unlink()
    assert len(recordings[0].splitlines()) > 50, "there is something to compare"
    assert recordings[1] == recordings[0]
