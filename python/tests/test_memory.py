"""The memory of a microcontroller in a run (memory.py, docs/user-guide/memory.md): what is read from the program
built for the chip, and what the manifest, the overlay and the run make of it. The program is that of fprime-samd's
reference project (tests/chip); tests/e2e-samd compares a run with it."""

import json
import lzma

import pytest

from fprime_wsts import cli, memory, sim_tlm
from fprime_wsts.bridge import memory_status
from fprime_wsts.drift import diff_reports
from fprime_wsts.fpp import WstsError
from fprime_wsts.generate import generate
from fprime_wsts.manifest import parse_manifest

from mission import REPO, needs_fpp
from test_samd import MANIFEST, board  # noqa: F401 (a fixture)

CHIP = REPO / "tests" / "chip"


@pytest.fixture(scope="module")
def elf(tmp_path_factory):
    path = tmp_path_factory.mktemp("chip") / "CuriosityReference.elf"
    path.write_bytes(lzma.decompress((CHIP / "CuriosityReference.elf.xz").read_bytes()))
    return path


@pytest.fixture(scope="module")
def image(elf):
    return memory.Image(elf)


def test_the_memory_of_the_chip_is_read_from_its_program(image):
    summary = image.summary()
    assert (summary["ram"], summary["static"], summary["left"]) == (16384, 4132, 12248)
    assert summary["heap"] == {"used": False} and not summary["stack_reserved"]
    assert summary["largest"][0] == {"name": "CuriosityReference::comDriver", "size": 652}
    assert summary["assert_bytes"] == 616 and summary["variable_frames"] == []


def test_what_interrupts_take_is_followed_through_the_drivers(image):
    summary = image.summary()["interrupts"]
    deepest = summary["handlers"][0]
    assert (summary["bytes"], deepest["name"], deepest["bytes"]) == (1320, "EIC_Handler", 1320)
    assert deepest["chain"][1] == "Samd21::GpioDriver::gpioInterruptIsr"
    # What an interrupt takes in the emulator is within it
    assert json.loads((CHIP / "depths.json").read_text())["interrupts"] <= summary["bytes"]
    # A second level that may interrupt the first is added to it
    assert image.interrupt_need(2) > image.interrupt_need(1)


def test_frames_are_those_of_the_instructions(image):
    def frame(name):
        return {image.functions[at].frame for at in image.by_key[name]}
    assert frame("main") == {112}
    assert frame("Samd21::I2cDriver::write_handler") != {0}


def test_a_smaller_chip_is_a_number(elf):
    small = memory.Image(elf, ram=8192)
    assert small.ram == 8192 and small.budget == 12248 - 8192
    assert any("does not fit" in line for line in memory.describe(memory.Image(elf, ram=2048).summary()))
    assert not any("does not fit" in line for line in memory.describe(small.summary()))


@pytest.mark.parametrize("content", [b"", b"not a program", b"\x7fELF", b"\x7fELF\x01\x01\x01" + bytes(100)])
def test_a_file_that_is_no_program_for_the_chip_is_an_error(tmp_path, content):
    path = tmp_path / "x.elf"
    path.write_bytes(content)
    with pytest.raises(WstsError, match="x.elf"):
        memory.Image(path)


def test_a_program_without_names_or_cut_short_is_an_error(tmp_path, elf):
    data = elf.read_bytes()
    path = tmp_path / "cut.elf"
    path.write_bytes(data[:len(data) // 2])
    with pytest.raises(WstsError, match="cut.elf"):
        memory.Image(path)


def test_the_command_says_it_without_a_run(elf, tmp_path, capsys):
    assert cli.main(["memory", str(elf)]) == 0
    text = capsys.readouterr().out
    assert "left for the stack: 12,248 bytes" in text and "kept for interrupts: 1,320 bytes" in text
    assert cli.main(["memory", str(elf), "--ram", "32768", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["left"] == 12248 + 16384
    assert cli.main(["memory", str(tmp_path)]) != 0


def test_the_section_of_a_manifest():
    def parse(**section):
        return parse_manifest({"deployment": "D", "memory": section}).memory
    assert parse_manifest({"deployment": "D"}).memory == {}
    assert parse(elf="a.elf") == {"elf": "a.elf", "warn_below": 1024, "on_overflow": "stop"}
    assert parse(elf="a.elf", ram=32768, on_overflow="reset", warn_below=0)["ram"] == 32768
    for wrong, says in (({}, "memory.elf must name"), ({"elf": "a", "size": 1}, "unknown key"),
                        ({"elf": "a", "on_overflow": "crash"}, "on_overflow must be"),
                        ({"elf": "a", "ram": 10}, "at least 256"), ({"elf": "a", "warn_below": -1}, "at least 0")):
        with pytest.raises(WstsError, match=says):
            parse(**wrong)


@needs_fpp
def test_a_deployment_that_counts_its_memory(board, tmp_path):  # noqa: F811
    manifest = {**MANIFEST, "control": True, "memory": {"elf": "board.elf", "on_overflow": "reset"}}
    out = generate(board, parse_manifest(manifest)).output
    root = (out / "CMakeLists.txt").read_text()
    assert memory.COMPILE_OPTIONS in root and "needs GCC" in root
    assert "Wsts_Heap" in (out / "Board" / "CMakeLists.txt").read_text()
    report = json.loads((out / "wsts-report.json").read_text())
    # Whether the program is there is a matter of the machine it runs on: the report is the same without it
    assert report["memory"]["on_overflow"] == "reset" and report["memory"]["elf"].endswith("board.elf")
    assert ["Samd21.RtcDriver.CycleOut", "Svc.RateGroupDriver.CycleIn"] in report["memory"]["driver_calls"]
    assert report["sim_telemetry"]["memory"] is True
    assert "## Memory of the chip" in (out / "wsts-report.md").read_text()
    missing = memory.prepare(report, out, out / "none", tmp_path / "memory.table")
    assert "board.elf is not there" in missing["error"] and not (tmp_path / "memory.table").exists()


@needs_fpp
def test_without_the_section_nothing_is_counted(board):  # noqa: F811
    out = generate(board, parse_manifest(MANIFEST)).output
    assert "finstrument" not in (out / "CMakeLists.txt").read_text()
    assert "Wsts_Heap" not in (out / "Board" / "CMakeLists.txt").read_text()
    assert "memory" not in json.loads((out / "wsts-report.json").read_text())


def test_its_channels():
    plan = sim_tlm.Plan([], [], False, memory=True)
    assert plan and plan.channel_names() == ["MemoryFree", "MemoryLeastFree", "StackDeepest", "HeapEstimate"]
    assert "telemetry MemoryLeastFree: I32" in sim_tlm.render_fpp(plan)
    assert "Wsts/Core/Memory.hpp" in sim_tlm.render_header(plan)
    assert "Memory" not in sim_tlm.render_header(sim_tlm.Plan(["uart"], [], True))


def test_an_overflow_is_found_in_the_log():
    log = ("other\n[WSTS] memory: overflow at tick 5: 5000 of 4056 bytes, 944 too many. Calls: main 112 > Uart 176. "
           "In full: main > Uart::send\n")
    found = memory.overflow_in(log)
    assert (found["tick"], found["used"], found["left"], found["missing"]) == (5, 5000, 4056, 944)
    assert found["calls"] == "main 112 > Uart 176" and found["path"] == "main > Uart::send"
    assert found["message"] == "at tick 5: it takes 5,000 bytes of the 4,056 there are for the stack, in main 112 > Uart 176"
    assert memory.overflow_in("[WSTS] memory: low") is None


def test_a_status_is_told_in_words():
    status = memory_status({"tick": 1, "memory.left": 1000, "memory.least_free": 100, "memory.stack": 900,
                            "memory.tick": 3, "memory.calls": "main 900"})
    assert status["memory"]["least_free"] == 100 and "memory.left" not in status
    lines = memory.describe_status(status["memory"])
    assert lines[0] == "memory: at least 100 of 1,000 bytes free; stack 900" and "deepest at tick 3: main 900" in lines[1]
    assert memory.describe_status({}) == [] and "memory" not in memory_status({"tick": 1})


def test_drift_names_what_changed():
    old, new = {"memory": {"elf": "a.elf", "warn_below": 1024}}, {"memory": {"elf": "a.elf", "warn_below": 512}}
    assert [(c["area"], c["subject"], c["detail"]) for c in diff_reports(old, new)] == [("memory", "warn_below", "1024 -> 512")]
