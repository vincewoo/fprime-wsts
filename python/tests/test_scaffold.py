"""`fprime-wsts scaffold`: the surrogate it writes for a driver with ports of its own, and how a project with such
drivers gets from `init` to one that generates. What it writes for each of tests/release/own-shapes compiles, and
runs under flight software, in tests/release/samd-own-drivers.sh and tests/e2e-samd-own"""

import re
import shutil
from pathlib import Path

import pytest
import yaml

from fprime_wsts import samd, scaffold_cpp, survey
from fprime_wsts.cli import main
from fprime_wsts.fpp import WstsError
from fprime_wsts.generate import generate
from fprime_wsts.manifest import load_manifest, parse_manifest
from fprime_wsts.scaffold_cpp import read_api, status_of, words

from mission import REPO, needs_fpp
from test_samd import FRAMEWORK, board, register  # noqa: F401 (a fixture)

SHAPES = REPO / "tests" / "release" / "own-shapes"


# ---- What is read as text ----


@pytest.mark.parametrize("name, split", [
    ("uartReceivedReturn", ["uart", "received", "return"]), ("SPI_WRITE", ["spi", "write"]), ("$send", ["send"]),
    ("I2CDriver", ["i2", "c", "driver"]), ("txBuffer2", ["tx", "buffer2"])])
def test_words(name, split):
    assert words(name) == split


@pytest.mark.parametrize("constants, ok, failed, no_answer", [
    (["SUCCESS", "NACK", "BUS_FAULT"], "SUCCESS", "BUS_FAULT", "NACK"),
    (["OK", "BUSY", "NO_ACK", "BUS_ERROR"], "OK", "BUS_ERROR", "NO_ACK"),
    (["I2C_OK", "I2C_ADDRESS_ERR", "I2C_WRITE_ERR", "I2C_OTHER_ERR"], "I2C_OK", "I2C_OTHER_ERR", "I2C_ADDRESS_ERR"),
    (["noError", "timeoutError"], "noError", "timeoutError", ""),
    (["FAILURE", "SUCCESS"], "SUCCESS", "FAILURE", "")])
def test_which_enumerator_says_success(constants, ok, failed, no_answer):
    status = status_of(constants, "E")
    assert (status.ok, status.failed, status.no_answer, status.guessed) == (
        f"E::{ok}", f"E::{failed}", f"E::{no_answer}" if no_answer else "", False)


def test_an_enumeration_that_says_neither():
    assert status_of(["RED", "GREEN"], "E") is None
    assert status_of(["OK", "LATER"], "E").guessed


def test_the_public_members_of_a_class():
    api = read_api(SHAPES / "SpiMaster.hpp", "SpiMaster")
    methods = {m.name: m for m in api.methods}
    assert list(methods) == ["configure", "attach", "start", "isBusy", "timing", "onInterrupt", "hal"], \
        "no constructor, operator, handler or private member"
    assert methods["configure"].params == [
        ("hal_spi_t*", "hal", None), ("U32", "hz", "MAX_HZ"), ("Mode", "mode", "MODE_0"), ("const Timing&", "timing", "{}")]
    assert methods["onInterrupt"].static and methods["isBusy"].const and not methods["configure"].const
    assert api.names == {"Mode", "Timing", "Pin"}
    assert api.includes == ["<vendor_hal.h>", '"Fw/Types/SuccessEnumAc.hpp"', '"Shapes/SpiMasterComponentAc.hpp"']


def test_the_stand_in_for_the_devices_header(tmp_path):
    (tmp_path / "Top.cpp").write_text('#include <sam.h>\nvoid f() { uart.configure(SERCOM5, PIN_PA18); NVIC_EnableIRQ(TC3_IRQn); }\n')
    headers = samd.device_headers([tmp_path])
    assert set(headers) == {"sam.h"}
    text = headers["sam.h"]
    assert "#define SERCOM5 ((Sercom*)" in text and "#define PIN_PA18 18UL" in text and "TC3_IRQn = 0" in text
    assert "struct WstsSercom {" not in text, "a peripheral has no registers here"
    (tmp_path / "Top.cpp").write_text('#include "samples.h"\n')
    assert samd.device_headers([tmp_path]) == {}


# ---- A surrogate for each shape ----


@pytest.fixture
def shapes(board, tmp_path):  # noqa: F811
    """A simulation project of a flight project with tests/release/own-shapes"""
    shutil.copytree(SHAPES, board / "Shapes")
    simulation = tmp_path / "sim"
    simulation.mkdir()
    (simulation / "wsts.yaml").write_text("project: ../board\ndeployment: Board\n")

    def scaffold(component, *more):
        assert main(["scaffold", f"Shapes.{component}", "--project", str(simulation), *more]) == 0
        directory = simulation / "Surrogates" / f"Sim{component}"
        return (directory / f"Sim{component}.hpp").read_text(), (directory / f"Sim{component}.cpp").read_text()

    scaffold.simulation = simulation
    return scaffold


@needs_fpp
def test_a_driver_that_answers_within_the_call(shapes, capsys):
    hpp, cpp = shapes("RegisterI2c")
    assert "of kind 'i2c'" in capsys.readouterr().out
    assert "Shapes::BusStatus readRegister_handler(FwIndexType portNum, U8 address, U16 offset, Fw::Buffer& data) override;" in hpp
    assert "static_cast<std::uint8_t>(offset >> 8), static_cast<std::uint8_t>(offset)" in cpp, "the register's number goes first"
    assert "(error == 0) ? Shapes::BusStatus::OK : (error == 1) ? Shapes::BusStatus::NO_ACK : Shapes::BusStatus::BUS_ERROR" in cpp
    assert "TODO" not in cpp + hpp.replace("TODO marks", "")


@needs_fpp
def test_a_driver_that_reports_from_its_interrupt_handler(shapes):
    _, cpp = shapes("Sensors")
    start, read = cpp.index("::i2cStart_handler"), cpp.index("::i2cRead_handler")
    assert cpp.index("this->i2cDone_out(0, write, read, status)") > start
    assert cpp.index("this->i2cReadDone_out(0, write, read, status)") > read, "each on the port that has its name"
    assert cpp.count("Wsts::Completions::interrupt(") == 2, "nothing asks this driver for work"
    _, queued = shapes("QueuedI2c")
    assert "m_completions.later(" in queued and "return worked;" in queued


@needs_fpp
def test_topology_code_finds_the_public_methods_of_the_driver(shapes, capsys):
    hpp, cpp = shapes("SpiMaster")
    assert "template <typename T0>\n    void configure(const T0& /*hal_spi_t* hal*/, U32 /*hz*/ = MAX_HZ, " \
           "Mode /*mode*/ = MODE_0, const Timing& /*timing*/ = {}) {}" in hpp, "a type of the vendor's is not needed"
    assert "template <typename T0 = int>\n    void attach(" in hpp
    assert "struct Timing {\n        U32 setup_ns = 0;" in hpp and "#if __has_include(<vendor_hal.h>)" in hpp
    assert re.search(r"bool isBusy\(\) const \{\s+return false;", hpp) and "return Fw::Success::SUCCESS;" in hpp
    assert "TODO: hal(): it returns hal_spi_t&" in capsys.readouterr().out
    assert "spiTransfer(m_endpoint, static_cast<U32>(chip), out, in)" in cpp and "return error == 0;" in cpp


@needs_fpp
def test_byte_streams(shapes, capsys):
    hpp, cpp = shapes("Radio")
    assert "of kind 'bytestream'" in capsys.readouterr().out, "bytes in and out, and no address"
    assert "this->allocate_out(0, " in cpp and "while (this->receive())" in cpp
    assert "this->sendDone_out(0, data, status)" in cpp
    _, polled = shapes("PolledUart")
    assert "m_received.take(data.getData(), data.getSize())" in polled


@needs_fpp
def test_pins_timers_and_the_rest(shapes, capsys):
    _, cpp = shapes("Pin")
    assert "gpioWrite(m_endpoint, high)" in cpp and "return level ? Fw::Logic::HIGH : Fw::Logic::LOW;" in cpp
    assert "this->changed_out(0, state)" in cpp
    capsys.readouterr()
    _, cpp = shapes("Heart")
    out = capsys.readouterr().out
    assert "of kind 'timer'" in out and "TODO: the rate of the timer" in out
    assert "registerTickSource()" in cpp and "this->cycle_out(0, time)" in cpp
    _, cpp = shapes("Converter")
    out = capsys.readouterr().out
    assert "of kind 'other'" in out and "TODO: convert: what it does" in out
    assert "return Shapes::BusStatus::OK;" in cpp and "Fw::CmdResponse::OK" in cpp
    catalog = yaml.safe_load((shapes.simulation / "Surrogates" / "wsts-catalog.yaml").read_text())["surrogates"]
    assert catalog[0]["gpio_endpoint"] is True and "endpoint" not in catalog[1], "its rate comes through wstsBind()"


@needs_fpp
def test_the_simulation_project_builds_and_names_it(shapes, capsys):
    shapes("Radio", "--kind", "spi")
    assert "of kind 'spi':" in capsys.readouterr().out
    shapes("Pin")
    sim = shapes.simulation
    assert (sim / "library.cmake").read_text().count("add_fprime_subdirectory(") == 2
    assert load_manifest(sim / "wsts.yaml").catalogs == ["Surrogates/wsts-catalog.yaml"], "once"
    with pytest.raises(WstsError, match="exists and is not empty"):
        from argparse import Namespace

        from fprime_wsts.scaffold import scaffold_cli
        scaffold_cli(Namespace(component="Shapes.Pin", project=str(sim), output=None, name=None, manifest=None, kind="auto"))


@needs_fpp
def test_outside_a_simulation_project(board, tmp_path, capsys):  # noqa: F811
    out = tmp_path / "SimGpio"
    assert main(["scaffold", "Drv.LinuxGpioDriver", "--project", str(board), "--output", str(out), "--name", "Drv.SimGpio"]) == 0
    assert (out / "wsts-catalog.yaml").is_file() and "library.cmake" in (out / "README.md").read_text()
    assert "this->gpioInterrupt_out(0, time)" in (out / "SimGpio.cpp").read_text()
    assert main(["scaffold", "Drv.LinuxGpioDriver", "--project", str(board)]) != 0
    assert "--output is needed" in capsys.readouterr().err


# ---- From init to a simulated deployment ----


OWN_UART = """module Own {
  port Bytes(ref data: Fw.Buffer)
  passive component OwnUart {
    guarded input port transmit: Own.Bytes
    output port received: Own.Bytes
  }
}
"""
OWN_I2C = """module Own {
  port Transfer($address: U8, ref tx: Fw.Buffer, ref rx: Fw.Buffer) -> Fw.Success
  passive component OwnI2c {
    guarded input port transfer: Own.Transfer
  }
}
"""
ADAPTER = """module Own {
  passive component Adapter {
    sync input port $send: Fw.BufferSend
    output port $recv: Drv.ByteStreamData
    output port transmit: Own.Bytes
    sync input port received: Own.Bytes
  }
}
"""
SENSOR = """module Own {
  passive component Sensor {
    output port transfer: Own.Transfer
  }
}
"""
GROUND = """  instance uart: Own.OwnUart base id 0x700
  instance bus: Own.OwnI2c base id 0x800
  instance adapter: Own.Adapter base id 0x900
  instance comStub: Svc.ComStub base id 0xA00
  instance sensor: Own.Sensor base id 0xB00
  topology Board {
    instance uart
    instance bus
    instance adapter
    instance comStub
    instance sensor
    connections Ground {
      adapter.$recv -> comStub.drvReceiveIn
      adapter.transmit -> uart.transmit
      uart.received -> adapter.received
      sensor.transfer -> bus.transfer
    }
"""


@pytest.fixture
def own(board):  # noqa: F811
    """The project with drivers of its own: the UART restricted to its target, the I2C bus not"""
    for name, model, restrict, source in (
            ("OwnUart", OWN_UART, "restrict_platforms(samd21)\n", '#include <sam.h>\nvoid f() { SERCOM5->USART.DATA.reg = 1; }\n'),
            ("OwnI2c", OWN_I2C, "", '#include "OwnI2c.hpp"\nvoid g() { SERCOM3->I2CM.ADDR.reg = 1; }\n'),
            ("Adapter", ADAPTER, "", "int portable;\n"), ("Sensor", SENSOR, "", "int portable;\n")):
        directory = board / "Drivers" / name
        directory.mkdir(parents=True)
        (directory / f"{name}.fpp").write_text(model)
        (directory / f"{name}.cpp").write_text(source)
        (directory / f"{name}.hpp").write_text(
            f"namespace Own {{\nclass {name} final : public {name}ComponentBase {{\n  public:\n"
            f"    explicit {name}(const char* name);\n    void configure(Sercom* hw);\n}};\n}}\n")
        (directory / "CMakeLists.txt").write_text(restrict + register(
            f'  AUTOCODER_INPUTS\n    "${{CMAKE_CURRENT_LIST_DIR}}/{name}.fpp"',
            f'  SOURCES\n    "${{CMAKE_CURRENT_LIST_DIR}}/{name}.cpp"'))
        with (board / "CMakeLists.txt").open("a") as root:
            root.write(f'add_fprime_subdirectory("${{CMAKE_CURRENT_LIST_DIR}}/Drivers/{name}/")\n')
    topology = board / "Board" / "Top" / "topology.fpp"
    text = topology.read_text()
    ours = "\n".join(line for line in text.splitlines() if "uart" not in line)
    topology.write_text(ours.replace("  topology Board {\n", GROUND))
    return board


@needs_fpp
def test_from_init_to_a_deployment_that_generates(own, tmp_path, capsys, monkeypatch):
    sim = tmp_path / "sim"
    assert survey.main(["--starter-dir", str(sim), "--no-submodule", str(own)]) == 0
    text = (sim / "wsts.yaml").read_text()
    manifest = load_manifest(sim / "wsts.yaml")
    assert manifest.ground_relay == "uart", "the driver, not the component between it and the ground link"
    assert not manifest.substitutions and manifest.shims == ["cortex-m"], "the trial saw what comes after the drivers"
    commands = re.findall(r"^#\s+fprime-wsts (scaffold \S+)", text, re.M)
    assert commands == ["scaffold Own.OwnUart", "scaffold Own.OwnI2c"], "each driver, and not the adapter"
    with pytest.raises(WstsError, match=r"`fprime-wsts scaffold Own.OwnUart` writes one"):
        generate(own, load_manifest(sim / "wsts.yaml"), tmp_path / "early")

    monkeypatch.chdir(sim)
    for command in commands:
        assert main(command.split()) == 0
    result = generate(own, load_manifest(sim / "wsts.yaml"), sim / "wsts" / "Board")
    report, output = result.report, sim / "wsts" / "Board"
    assert {s["instance"].split(".")[-1]: (s["surrogate"], s["endpoint_kind"]) for s in report["substitutions"]
            if s["surrogate"].startswith("Own.")} == {
                "uart": ("Own.SimOwnUart", "bytestream"), "bus": ("Own.SimOwnI2c", "i2c")}
    # Others use the ports in the drivers' FPP: their modules are built, without the code for the target
    assert [(Path(e["module"]).name, e["without"]) for e in report["driver_types"]] == [
        ("OwnI2c", ["OwnI2c.cpp"]), ("OwnUart", ["OwnUart.cpp"])]
    cmake = (output / "CMakeLists.txt").read_text()
    assert "if (TARGET Drivers_OwnUart)" in cmake and r'EXCLUDE REGEX "(^|/)OwnUart\\.cpp$"' in cmake
    assert "macro(restrict_platforms)" in cmake and "for its ports and types" in cmake
    assert "SERCOM5" in (output / "wsts-include" / "sam.h").read_text()
    assert "sam.h" not in report["host_requirements"]["system_headers"]


@needs_fpp
def test_each_chip_of_a_bus_may_have_a_device(own, tmp_path):
    model = {"name": "flash", "class": "Wsts::SpiLoopback", "header": "Wsts/Core/Models.hpp", "kind": "spi"}

    def report(endpoint):
        (own.parent / "sim").mkdir(exist_ok=True)
        (own.parent / "sim" / "flash.hpp").write_text("")
        data = {"project": "../board", "deployment": "Board", "shims": ["cortex-m"],
                "keep": ["Board.uart"], "models": [{**model, "header": "flash.hpp", "endpoint": endpoint}],
                "substitute": [{"instance": "Board.bus", "with": "Wsts.SimI2c", "ports": {"transfer": None}, "spi_endpoint": True}]}
        return generate(own, parse_manifest(data, own.parent / "sim" / "wsts.yaml"), tmp_path / "out").report

    chip = report("bus_1")
    assert {s["instance"]: s["endpoint_kind"] for s in chip["substitutions"]}["Board.bus"] == "spi"
    assert "skipped" not in chip
    assert [entry["name"] for entry in report("bus_x")["skipped"]] == ["flash"], "no chip of that bus"
