"""A Zephyr project (docs/zephyr.md): its drivers, how it registers its deployment, and the header
its main() needs. A small project with models as fprime-zephyr has them; CI builds and runs
F Prime's own reference (tests/e2e-zephyr)."""

import json

import pytest

from fprime_wsts import flight_cmake, fpp, hostcheck
from fprime_wsts.generate import generate
from fprime_wsts.manifest import DEFAULT_CATALOG, load_catalog, parse_manifest

from mission import REPO, needs_fpp

DRIVERS = {
    "Drv/ZephyrUartDriver": """import Drv.ByteStreamDriver
    guarded input port schedIn: Svc.Sched
    output port allocate: Fw.BufferGet
    output port deallocate: Fw.BufferSend""",
    "Drv/ZephyrRateDriver": "import Drv.Tick\n    output port error: [1] Drv.GpioWrite",
    "Drv/ZephyrGpioDriver": "import Drv.Gpio",
    "Svc/ZephyrTime": "import Svc.Time",
    "Svc/ZephyrTouchReset": "",
}

TOPOLOGY = """module Board {
  instance timer: Zephyr.ZephyrRateDriver base id 0x100
  instance time: Zephyr.ZephyrTime base id 0x200
  instance rateGroupDriver: Svc.RateGroupDriver base id 0x300
  instance rateGroup: Svc.PassiveRateGroup base id 0x400
  instance uart: Zephyr.ZephyrUartDriver base id 0x500
  instance led: Zephyr.ZephyrGpioDriver base id 0x600
  instance touchReset: Zephyr.ZephyrTouchReset base id 0x700
  topology Board {
    instance timer
    instance $time
    instance rateGroupDriver
    instance rateGroup
    instance uart
    instance led
    instance touchReset
    time connections instance $time
    connections Clock {
      timer.CycleOut -> rateGroupDriver.CycleIn
      rateGroupDriver.CycleOut[0] -> rateGroup.CycleIn
      rateGroup.RateGroupMemberOut[0] -> uart.schedIn
    }
  }
}
""".replace("instance time:", "instance $time:")

MAIN = """#include <zephyr/kernel.h>
#include <zephyr/drivers/uart.h>
const struct device* serial = DEVICE_DT_GET(DT_NODELABEL(uart0));
int main() {
    k_sleep(K_MSEC(10));
    Board::TopologyState state;
    Board::setupTopology(state);
    Board::startRateGroups();
    return 0;
}
"""

DEPLOYMENT = """add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Top/")
set(FPRIME_TLM_PACKETIZER_OMIT_LIST OFF)
if (FPRIME_PLATFORM STREQUAL "Zephyr")
    set(FPRIME_ONLY_ON_THE_BOARD ON)
    register_fprime_zephyr_deployment(
            ${FPRIME_CURRENT_MODULE}
        SOURCES
            "${CMAKE_CURRENT_LIST_DIR}/Main.cpp"
        DEPENDS
            ${FPRIME_CURRENT_MODULE}_Top
    )
endif()
"""


@pytest.fixture
def board(tmp_path):
    """The project's root"""
    root = tmp_path / "board"
    library = root / "lib" / "fprime-zephyr"
    added = []
    for path, body in DRIVERS.items():
        directory, name = library / "fprime-zephyr" / path, path.split("/")[1]
        directory.mkdir(parents=True)
        (directory / f"{name}.fpp").write_text(f"module Zephyr {{\n  passive component {name} {{\n    {body}\n  }}\n}}\n")
        (directory / f"{name}.hpp").write_text("#include <zephyr/kernel.h>\n")
        (directory / f"{name}.cpp").write_text("")
        (directory / "CMakeLists.txt").write_text(
            f'register_fprime_module(\n  AUTOCODER_INPUTS\n    "${{CMAKE_CURRENT_LIST_DIR}}/{name}.fpp"\n'
            f'  SOURCES\n    "${{CMAKE_CURRENT_LIST_DIR}}/{name}.cpp"\n)\n')
        added.append(f'add_fprime_subdirectory("${{CMAKE_CURRENT_LIST_DIR}}/fprime-zephyr/{path}/")\n')
    (library / "library.cmake").write_text("".join(added))
    top = root / "Board" / "Top"
    top.mkdir(parents=True)
    (top / "topology.fpp").write_text(TOPOLOGY)
    (top / "BoardTopology.cpp").write_text("")
    (top / "BoardTopology.hpp").write_text("")
    (top / "BoardTopologyDefs.hpp").write_text("")
    (top / "CMakeLists.txt").write_text(
        'register_fprime_module(\n  AUTOCODER_INPUTS\n    "${CMAKE_CURRENT_LIST_DIR}/topology.fpp"\n'
        '  SOURCES\n    "${CMAKE_CURRENT_LIST_DIR}/BoardTopology.cpp"\n)\n')
    (root / "Board" / "Main.cpp").write_text(MAIN)
    (root / "Board" / "CMakeLists.txt").write_text(DEPLOYMENT)
    (root / "settings.ini").write_text(
        f"[fprime]\nproject_root: .\nframework_path: {REPO / 'lib' / 'fprime'}\nlibrary_locations: ./lib/fprime-zephyr\n"
        "default_toolchain: zephyr\n")
    (root / "CMakeLists.txt").write_text(
        'cmake_minimum_required(VERSION 3.16)\nproject(Board C CXX)\n'
        'add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Board/")\n')
    return root


def test_each_driver_of_fprime_zephyr_has_a_surrogate():
    replaced = {component: s.name for s in load_catalog(DEFAULT_CATALOG) for component in s.replaces}
    assert {k.split(".")[1]: v for k, v in replaced.items() if k.startswith("Zephyr.")} == {
        "ZephyrUartDriver": "Wsts.SimByteStream", "ZephyrTime": "Wsts.SimTime", "ZephyrI2cDriver": "Wsts.SimI2c",
        "ZephyrSpiDriver": "Wsts.SimSpi", "ZephyrGpioDriver": "Wsts.SimGpio", "ZephyrRateDriver": "Wsts.SimTick",
        "ZephyrTouchReset": "Wsts.SimTouchReset"}


def test_the_shims_headers_are_known_by_the_path_they_are_included_by():
    headers = hostcheck.shim_headers()
    assert headers["zephyr/kernel.h"] == headers["zephyr/drivers/uart.h"] == headers["zephyr/sys/reboot.h"] == "zephyr"
    assert headers["vxWorks.h"] == "vxworks" and "kernel.h" not in headers


@pytest.mark.parametrize("text, function", [
    ("register_fprime_deployment(\n SOURCES a.cpp)", "register_fprime_deployment"),
    ("register_fprime_zephyr_deployment(X)", "register_fprime_zephyr_deployment"),
    ("if (A)\nregister_fprime_zephyr_deployment(X)\nelse()\nregister_fprime_deployment(X)\nendif()", "register_fprime_deployment"),
    ("register_fprime_module(X)\nregister_fprime_deployments_later(X)", None),
])
def test_a_platforms_own_way_to_register_a_deployment(tmp_path, text, function):
    (tmp_path / "CMakeLists.txt").write_text(text)
    assert fpp.deployment_function(tmp_path / "CMakeLists.txt") == function
    assert fpp.deployment_function(tmp_path / "none.txt") is None


def test_what_a_deployment_sets_for_the_framework(tmp_path):
    file = tmp_path / "CMakeLists.txt"
    file.write_text(DEPLOYMENT + "set(OWN 1)\nset(FPRIME_PLATFORM Zephyr)\nset(FPRIME_LIST ${OWN})\nset(FPRIME_MORE a b)\n")
    assert [c.text for c in flight_cmake.deployment_settings(file)] == [
        "set(FPRIME_TLM_PACKETIZER_OMIT_LIST OFF)", "set(FPRIME_MORE a b)"]
    assert flight_cmake.deployment_settings(tmp_path / "none.txt") == []


@needs_fpp
def test_a_zephyr_deployment_is_generated(board):
    out = generate(board, parse_manifest({"deployment": "Board", "control": False, "shims": ["zephyr"]})).output
    report = json.loads((out / "wsts-report.json").read_text())
    assert {s["instance"].split(".")[-1]: s["surrogate"] for s in report["substitutions"]} == {
        "timer": "Wsts.SimTick", "time": "Wsts.SimTime", "uart": "Wsts.SimByteStream", "led": "Wsts.SimGpio",
        "touchReset": "Wsts.SimTouchReset"}
    # The rate group still polls the UART, by the name the surrogate has for it
    model = "".join(f.read_text() for f in (out / "Board" / "Top").glob("*.fpp"))
    assert "rateGroup.RateGroupMemberOut[0] -> uart.run" in model and "schedIn" not in model
    deployment = (out / "Board" / "CMakeLists.txt").read_text()
    assert "register_fprime_deployment(" in deployment and "Main.cpp" in deployment
    assert deployment.index("set(FPRIME_TLM_PACKETIZER_OMIT_LIST OFF)") < deployment.index("register_fprime_deployment(")
    assert "WHOLE_ARCHIVE,Wsts_Zephyr>" in deployment and "Wsts_VxWorks" not in deployment
    assert "Wsts/Zephyr/include" in (out / "CMakeLists.txt").read_text()
    assert "setLowestPriorityFirst" in (out / "Board" / "Top" / "WstsSetup.cpp").read_text(), "0 is the most urgent"
    assert "docs/zephyr.md" in (out / "wsts-report.md").read_text()


@needs_fpp
def test_without_the_shim_it_is_named(board):
    result = generate(board, parse_manifest({"deployment": "Board", "control": False}))
    assert any("shims: [zephyr]" in w and "docs/zephyr.md" in w for w in result.report["warnings"]), result.report["warnings"]
