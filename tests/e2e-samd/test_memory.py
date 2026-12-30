"""The memory of the chip in a run (docs/user-guide/memory.md): the simulation of the reference project says how
deep the stack gets on a SAMD21, and the program built for that chip, run in an emulator, says how deep it really
does (tests/chip)."""
import binascii
import json
import shutil
import struct
import time
from pathlib import Path

import pytest

from fprime_wsts.runner import Simulation

DEPTHS = json.loads((Path(__file__).resolve().parents[1] / "chip" / "depths.json").read_text())
#: What the driver of the I2C bus does with a transfer that no device answers is not known here: it counts with the
#: worst its program can do
ROUGH = {"CuriosityReference.i2cTester.WRITE_ONCE": 400}


@pytest.fixture(scope="module")
def deployment(request):
    return Path(request.config.getoption("--wsts-deployment")).resolve()


@pytest.fixture(scope="module")
def dictionary(request):
    return json.loads(Path(request.config.getoption("--dictionary")).read_text())


def frame(dictionary, name):
    """A command as the ground sends it, its arguments zeros and `true`, as tests/chip/emulate.py sends it"""
    size = {t["qualifiedName"]: t["underlyingType"].get("size", 0) // 8
            for t in dictionary["typeDefinitions"] if t["kind"] == "alias"}
    command = next(c for c in dictionary["commands"] if c["name"] == name)
    arguments = b"".join(b"\xff" if p["type"]["name"] == "bool" else bytes(p["type"].get("size", 32) // 8)
                         for p in command["formalParams"])
    packet = bytes(size["FwPacketDescriptorType"]) + command["opcode"].to_bytes(size["FwOpcodeType"], "big") + arguments
    framed = struct.pack(">II", 0xDEADBEEF, len(packet)) + packet
    return framed + struct.pack(">I", binascii.crc32(framed))


def step(bridge, ticks):
    bridge.request("step", ticks=ticks)
    while bridge.status()["stepping"]:
        time.sleep(0.005)
    bridge.wait_quiescent()


def run(directory, tmp_path, data=None):
    """A run of its own, stepped: some ticks, the command, some more. Returns (simulation, status or None)"""
    simulation = Simulation(directory, stepped=True, auto_ports=True, log_dir=tmp_path / "logs")
    simulation.hold = True
    with simulation, simulation.connect() as bridge:
        while not bridge.status().get("tick_period_ns"):
            time.sleep(0.005)
        step(bridge, 4)
        if data:
            bridge.inject_bytes("comDriver", data)
            try:
                step(bridge, 16)
            except Exception:
                simulation.sim.wait(5)
                return simulation, None
        return simulation, bridge.status()


@pytest.mark.parametrize("name", [name for name in DEPTHS if "." in name])
def test_the_stack_is_as_deep_as_on_the_chip(deployment, dictionary, tmp_path, name):
    _, status = run(deployment, tmp_path, frame(dictionary, name))
    memory = status["memory"]
    assert DEPTHS[name] <= memory["stack"] <= DEPTHS[name] + ROUGH.get(name, 40), memory["path"]
    assert memory["least_free"] == memory["left"] - memory["stack"] - memory["interrupts"]


def test_an_idle_run_and_what_interrupts_need(deployment, tmp_path):
    _, status = run(deployment, tmp_path)
    memory = status["memory"]
    assert DEPTHS["ticks"] <= memory["stack"] <= DEPTHS["ticks"] + 100
    # The emulator's interrupts came while the loop slept, at a depth of 120 bytes
    assert memory["interrupts"] >= DEPTHS["interrupts"] - 120
    assert memory["left"] == 12248 and memory["static"] == 4132


@pytest.fixture
def smaller(deployment, tmp_path):
    """The same simulation, with a chip of half the memory"""
    def make(on_overflow):
        directory = tmp_path / "small"
        directory.mkdir()
        for entry in deployment.iterdir():
            if entry.name not in ("wsts-logs", "wsts-report.json"):
                (directory / entry.name).symlink_to(entry)
        report = json.loads((deployment / "wsts-report.json").read_text())
        elf = (deployment / report["memory"]["elf"]).resolve()
        shutil.copy(elf, tmp_path / "chip.elf")
        report["memory"].update(ram=8192, on_overflow=on_overflow, elf="../chip.elf")
        (directory / "wsts-report.json").write_text(json.dumps(report))
        return directory
    return make


def test_an_overflow_stops_the_run_and_says_where(smaller, dictionary, tmp_path):
    simulation, status = run(smaller("stop"), tmp_path, frame(dictionary, "CuriosityReference.cmdDisp.CMD_NO_OP"))
    assert status is None and simulation.sim.returncode == 87
    overflow = simulation.memory_overflow()
    assert overflow["missing"] > 0 and overflow["calls"].startswith("main 112 > UsartDriver 176 > ComStub 48 > ")
    assert "StaticCmdDispatcher" in overflow["calls"]


def test_an_overflow_can_be_reported_only(smaller, dictionary, tmp_path):
    _, status = run(smaller("report"), tmp_path, frame(dictionary, "CuriosityReference.cmdDisp.CMD_NO_OP"))
    assert status["memory"]["least_free"] < 0


def test_an_overflow_can_reset_the_computer(smaller, dictionary, tmp_path):
    simulation = Simulation(smaller("reset"), auto_ports=True, log_dir=tmp_path / "logs")
    with simulation:
        with simulation.connect() as bridge:
            bridge.inject_bytes("comDriver", frame(dictionary, "CuriosityReference.cmdDisp.CMD_NO_OP"))
        deadline = time.monotonic() + 15
        while simulation.boot < 2 or simulation.down:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        assert simulation.boots[-1]["cause"] == "out of memory"
        assert simulation.memory_overflow()["boot"] == 1
