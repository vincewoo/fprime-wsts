"""A project for a microcontroller without an operating system (docs/samd.md): the drivers of
fprime-samd, and what such a project does that a host cannot. A small project with models as fprime-samd has
them; CI builds and runs the library's own reference (tests/e2e-samd)."""

import json

import pytest

from fprime_wsts import flight_cmake, fpp, hostcheck, samd, survey
from fprime_wsts.generate import generate, heap_operators, host_platform_config
from fprime_wsts.manifest import DEFAULT_CATALOG, load_catalog, parse_manifest

from mission import REPO, needs_fpp

FRAMEWORK = REPO / "lib" / "fprime"

DRIVERS = {
    "Drv/RtcDriver": "sync input port activeIn: Svc.ActiveSched\n    import Drv.Tick\n    import Fw.Channel\n"
                     "    time get port timeGetOut\n    telemetry CycleOverrun: U16 id 0",
    "Drv/GpioDriver": "import Drv.Gpio",
    "Drv/UsartDriver": """output port ready: Drv.ByteStreamReady
    output port $recv: Drv.ByteStreamData
    sync input port $send: Fw.BufferSend
    output port sendReturnOut: Drv.ByteStreamData
    sync input port recvReturnIn: Fw.BufferSend
    sync input port schedIn: Svc.Sched
    sync input port activeIn: Svc.ActiveSched
    sync input port sendSync: Drv.ByteStreamSend
    output port dmaQueueOut: [2] Fw.Signal
    output port dmaRxCircular: Fw.Signal
    output port dmaRxRead: Fw.Signal
    sync input port dmaReplyIn: [2] Fw.Signal
    import Fw.Channel
    time get port timeCaller
    telemetry rxOverflows: U32 id 0
    telemetry rxBytes: U32 id 1
    telemetry txBytes: U32 id 2
    telemetry rxOverruns: U32 id 3""",
    "Svc/PassiveCycler": "output port cycleOut: [2] Svc.ActiveSched",
}
TYPES = "module Svc {\n  port ActiveSched(ref processed: bool)\n}\n"

TOPOLOGY = """module Board {
  instance cycler: Samd21.PassiveCycler base id 0x100
  instance rtc: Samd21.RtcDriver base id 0x200
  instance rateGroupDriver: Svc.RateGroupDriver base id 0x300
  instance rateGroup: Svc.PassiveRateGroup base id 0x400
  instance uart: Samd21.UsartDriver base id 0x500
  instance led: Samd21.GpioDriver base id 0x600
  topology Board {
    instance cycler
    instance rtc
    instance rateGroupDriver
    instance rateGroup
    instance uart
    instance led
    connections Clock {
      cycler.cycleOut[0] -> rtc.activeIn
      cycler.cycleOut[1] -> uart.activeIn
      rtc.CycleOut -> rateGroupDriver.CycleIn
      rateGroupDriver.CycleOut[0] -> rateGroup.CycleIn
      rateGroup.RateGroupMemberOut[0] -> uart.schedIn
    }
  }
}
"""

MAIN = """#include <Board/Top/BoardTopology.hpp>
void* operator new(size_t size) { while (true) {} }
void operator delete(void* where) noexcept { while (true) {} }
int main() {
    Board::TopologyState state;
    Board::setupTopology(state);
    while (true) {
        Board::cycler.cycle();
        asm("wfi");
    }
}
"""

PINS = """static const unsigned pins[] = {PINMUX_PA22D_SERCOM5_PAD0, PINMUX_PB08C_SERCOM4_PAD0};
"""


def register(*lines):
    return "register_fprime_module(\n" + "\n".join(lines) + "\n)\n"


@pytest.fixture
def board(tmp_path):
    """The project's root"""
    root = tmp_path / "board"
    library = root / "lib" / "fprime-samd"
    added = ['add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/fprime-samd/Svc/Types/")\n']
    for path, body in DRIVERS.items():
        directory, name = library / "fprime-samd" / path, path.split("/")[1]
        directory.mkdir(parents=True)
        (directory / f"{name}.fpp").write_text(f"module Samd21 {{\n  passive component {name} {{\n    {body}\n  }}\n}}\n")
        for suffix in ("hpp", "cpp"):
            (directory / f"{name}.{suffix}").write_text("")
        (directory / "CMakeLists.txt").write_text(register(
            f'  AUTOCODER_INPUTS\n    "${{CMAKE_CURRENT_LIST_DIR}}/{name}.fpp"',
            f'  SOURCES\n    "${{CMAKE_CURRENT_LIST_DIR}}/{name}.cpp"'))
        added.append(f'add_fprime_subdirectory("${{CMAKE_CURRENT_LIST_DIR}}/fprime-samd/{path}/")\n')
    types = library / "fprime-samd" / "Svc" / "Types"
    types.mkdir()
    (types / "Types.fpp").write_text(TYPES)
    (types / "CMakeLists.txt").write_text(register('  AUTOCODER_INPUTS\n    "${CMAKE_CURRENT_LIST_DIR}/Types.fpp"'))
    pin_mux = library / samd.HEADER
    pin_mux.parent.mkdir()
    pin_mux.write_text("#error no device\n")
    (library / "library.cmake").write_text("".join(added))
    top = root / "Board" / "Top"
    top.mkdir(parents=True)
    (top / "topology.fpp").write_text(TOPOLOGY)
    (top / "BoardTopology.cpp").write_text(PINS)
    (top / "BoardTopology.hpp").write_text("")
    (top / "BoardTopologyDefs.hpp").write_text("")
    (top / "CMakeLists.txt").write_text(register(
        '  AUTOCODER_INPUTS\n    "${CMAKE_CURRENT_LIST_DIR}/topology.fpp"',
        '  SOURCES\n    "${CMAKE_CURRENT_LIST_DIR}/BoardTopology.cpp"'))
    (root / "Board" / "Main.cpp").write_text(MAIN)
    (root / "Board" / "CMakeLists.txt").write_text(
        'add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Top/")\n'
        'register_fprime_deployment(\n    ${FPRIME_CURRENT_MODULE}\n  SOURCES\n    "${CMAKE_CURRENT_LIST_DIR}/Main.cpp"\n'
        '  DEPENDS\n    ${FPRIME_CURRENT_MODULE}_Top\n)\n')
    config = root / "config"
    config.mkdir()
    (config / "PlatformCfg.fpp").write_text(small_handles())
    (config / "CMakeLists.txt").write_text(
        'set(OVERRIDES "${CMAKE_CURRENT_LIST_DIR}/PlatformCfg.fpp")\n'
        'register_fprime_config(\n    board-config\n  CONFIGURATION_OVERRIDES\n    ${OVERRIDES}\n  INTERFACE\n)\n')
    (root / "settings.ini").write_text(
        f"[fprime]\nproject_root: .\nframework_path: {FRAMEWORK}\nlibrary_locations: ./lib/fprime-samd\n"
        "default_toolchain: samd21\ndefault_cmake_options: FPRIME_EXCLUDE_LIBRARIES_FROM_ALL=OFF\n")
    (root / "CMakeLists.txt").write_text(
        'cmake_minimum_required(VERSION 3.16)\nproject(Board C CXX)\n'
        'add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/config/")\n'
        'add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Board/")\n')
    return root


def small_handles():
    """The framework's configuration, with storage for a target's Os objects"""
    text = (FRAMEWORK / "default" / "config" / "PlatformCfg.fpp").read_text()
    name = "constant FW_MUTEX_HANDLE_MAX_SIZE = "
    assert name in text
    head, tail = text.split(name)
    return head + name + "4" + tail.lstrip("0123456789")


MANIFEST = {"deployment": "Board", "control": False, "shims": ["cortex-m"]}


def test_each_hardware_component_of_fprime_samd_has_a_surrogate():
    replaced = {component: s for s in load_catalog(DEFAULT_CATALOG) for component in s.replaces if component.startswith("Samd21.")}
    assert {k.split(".")[1]: s.name for k, s in replaced.items()} == {
        "RtcDriver": "Wsts.SimSamdRtc", "ProcTime": "Wsts.SimSamdProcTime", "DmaDriver": "Wsts.SimSamdDma",
        "UsartDriver": "Wsts.SimSamdUsart", "I2cDriver": "Wsts.SimSamdI2c", "SpiDriver": "Wsts.SimSamdSpi",
        "AdcDriver": "Wsts.SimSamdAdc", "GpioDriver": "Wsts.SimGpio"}
    # One written in terms of the library is not looked at where the library is not there
    assert all(s.needs == [k] for k, s in replaced.items() if s.name != "Wsts.SimGpio")


@needs_fpp
def test_a_deployment_without_an_operating_system_is_generated(board):
    out = generate(board, parse_manifest(MANIFEST)).output
    report = json.loads((out / "wsts-report.json").read_text())
    assert {s["instance"].split(".")[-1]: s["surrogate"] for s in report["substitutions"]} == {
        "rtc": "Wsts.SimSamdRtc", "uart": "Wsts.SimSamdUsart", "led": "Wsts.SimGpio"}
    assert report["time"]["tick_source"].endswith("rtc")
    root, deployment = (out / "CMakeLists.txt").read_text(), (out / "Board" / "CMakeLists.txt").read_text()
    # The shim goes in front of every source, and is linked
    assert "-include" in root and "wsts-cortex-m.h" in root and "WHOLE_ARCHIVE,Wsts_CortexM>" in deployment
    assert not any("cortex-m" in w for w in report["warnings"])
    # A reset of the processor is the simulated computer's, whatever stands in for the drivers
    assert "PRIVATE Wsts_Samd21_Reset" in deployment
    # The heap operators of main() are its own
    assert "WstsHeap.hpp" in deployment and "TARGET_DIRECTORY" in deployment
    heap = (out / "Board" / "WstsHeap.hpp").read_text()
    assert 'void* operator new(size_t size) __asm__("wstsFlightHeap1_1");' in heap and "operator delete(void* where) noexcept" in heap
    # Handles as large as the host's need, registered after the framework's
    raised = report["platform_config"]["raised"]
    assert list(raised) == ["FW_MUTEX_HANDLE_MAX_SIZE"] and raised["FW_MUTEX_HANDLE_MAX_SIZE"][0] == 4
    assert (out / "wsts-config" / "PlatformCfg.fpp").read_text() == (FRAMEWORK / "default/config/PlatformCfg.fpp").read_text()
    assert root.index("wsts-config\")") > root.index("find_package(FPrime")
    # The pins that topology code names
    pins = (out / "wsts-include" / samd.DEVICE_HEADER).read_text()
    assert "#define PINMUX_PA22D_SERCOM5_PAD0 ((22UL << 16) | 3UL)" in pins and "PINMUX_PB08C" in pins
    # What flight builds beside its deployment may not compile for a host
    assert "FPRIME_EXCLUDE_LIBRARIES_FROM_ALL" not in (out / "settings.ini").read_text()
    text = (out / "wsts-report.md").read_text()
    assert "## Handle sizes" in text and "## Heap operators" in text and "docs/samd.md" in text


@needs_fpp
def test_without_the_shim_the_instruction_is_named(board):
    report = generate(board, parse_manifest({**MANIFEST, "shims": []})).report
    assert any("wfi" in w and "Main.cpp:9" in w and "shims: [cortex-m]" in w for w in report["warnings"]), report["warnings"]
    assert report["host_requirements"]["shims"] == ["cortex-m"]


@needs_fpp
def test_autocoders_of_a_library_are_carried_over(board):
    root = board / "CMakeLists.txt"
    call = "register_fprime_build_autocoder(cmd_dispatch_autocoder)"
    root.write_text(root.read_text().replace("add_fprime", call + "\nadd_fprime", 1))
    out = generate(board, parse_manifest(MANIFEST)).output
    text = (out / "CMakeLists.txt").read_text()
    assert text.index("find_package(FPrime") < text.index(call) < text.index("fprime_setup_included_code()")
    # What they write into the topology is called by the library
    assert "LINK_LIBRARY_OVERRIDE_" in (out / "Board" / "CMakeLists.txt").read_text()


@needs_fpp
def test_a_directory_added_outside_the_project_gets_a_place_to_build(board):
    library = board / "lib" / "fprime-samd" / "library.cmake"
    assert "macro(add_subdirectory" not in (generate(board, parse_manifest(MANIFEST)).output / "CMakeLists.txt").read_text()
    (library.parent / "cmsis").mkdir()
    (library.parent / "cmsis" / "CMakeLists.txt").write_text("")
    library.write_text(library.read_text() + 'add_subdirectory("${CMAKE_CURRENT_LIST_DIR}/cmsis")\n')
    assert "macro(add_subdirectory" in (generate(board, parse_manifest(MANIFEST)).output / "CMakeLists.txt").read_text()


@needs_fpp
def test_init_names_the_shim_and_finds_one_deployment(board, tmp_path):
    settings = fpp.read_settings(board)
    assert survey.find_deployments(board, settings) == [board / "Board"], "Top/ is its topology, not another"
    out = tmp_path / "sim"
    assert survey.main(["--starter-dir", str(out), "--no-submodule", str(board)]) == 0
    text = (out / "wsts.yaml").read_text()
    assert "shims: [cortex-m]" in text


def test_pin_names_say_their_values():
    assert samd.definitions("a PIN_PA05 b MUX_PA05D_SERCOM0_PAD1 c PORT_PB03 d PINMUX_PB10D_SERCOM4_PAD2") == {
        "PIN_PA05": "5UL", "PORT_PB03": "(1UL << 3)", "MUX_PA05D_SERCOM0_PAD1": "3UL",
        "PINMUX_PB10D_SERCOM4_PAD2": "((42UL << 16) | 3UL)"}
    assert samd.definitions("PINMUX_PA05 PIN_PA40 MY_PIN_PA05") == {}


def test_heap_operators_of_a_source(tmp_path):
    source = tmp_path / "Main.cpp"
    source.write_text("""// void* operator new(size_t) {
void *operator new[](std::size_t n) { trap(); }
void operator delete(void* p, size_t) noexcept
{ trap(); }
void* operator new(size_t n);
void* Pool::operator new(size_t n) { return nullptr; }
void* operator new(size_t n, Pool& pool) { return nullptr; }
""")
    assert heap_operators(source) == [
        "void *operator new[](std::size_t n)", "void operator delete(void* p, size_t) noexcept"]
    assert heap_operators(tmp_path / "none.cpp") == []


def test_handle_sizes_that_do_for_the_host_are_left(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    (config / "PlatformCfg.fpp").write_text((FRAMEWORK / "default/config/PlatformCfg.fpp").read_text())
    (config / "CMakeLists.txt").write_text("register_fprime_config(x INTERFACE)")
    assert host_platform_config([tmp_path], FRAMEWORK, None) is None
    (config / "PlatformCfg.fpp").write_text(small_handles())
    assert list(host_platform_config([tmp_path], FRAMEWORK, None).raised) == ["FW_MUTEX_HANDLE_MAX_SIZE"]
    (config / "CMakeLists.txt").write_text("")
    assert host_platform_config([tmp_path], FRAMEWORK, None) is None, "nothing registers it"


@pytest.mark.parametrize("line, found", [
    ('asm("wfi");', ["wfi"]),
    ('__asm__ volatile("WFI");', ["wfi"]),
    ('    __asm volatile ("cpsid i" : : : "memory");', ["cpsid"]),
    ('// asm("wfi");', []),
    ('asm("nop");', []),
    ('#if BOARD\nasm("wfi");\n#endif', []),
    ('#ifndef WSTS_SIM\nasm("wfi");\n#endif', []),
])
def test_instructions_of_the_target_in_a_source(tmp_path, line, found):
    source = tmp_path / "Main.cpp"
    source.write_text(line + "\n")
    lines = hostcheck.active_lines(source, {"WSTS_SIM"})
    assert [name for name, _ in hostcheck.target_assembly(lines)] == found


def test_a_restriction_holds_for_what_comes_after_it(tmp_path):
    """restrict_platforms() returns from the file it is in: what is above it is built"""
    library = tmp_path / "library"
    for name in ("above", "below"):
        (library / name).mkdir(parents=True)
        (library / name / "CMakeLists.txt").write_text(register("  SOURCES a.cpp"))
    (library / "library.cmake").write_text(
        'add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/above")\nrestrict_platforms(Samd21)\n'
        'add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/below")\n')
    assert flight_cmake.restricted_from_host(library / "above", [library]) is None
    assert flight_cmake.restricted_from_host(library / "below", [library])[0] == "Samd21"
    assert flight_cmake.restricted_from_host(library / "below", [library], [library / "below"]) is None


def test_what_another_platform_adds_is_not_read(tmp_path):
    for name in ("target", "host", "option"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "CMakeLists.txt").write_text(register(f"  SOURCES {name}.cpp"))
        (tmp_path / name / f"{name}.cpp").write_text("")
    root = tmp_path / "library.cmake"
    root.write_text("""if (FPRIME_PLATFORM STREQUAL "Samd21")
  add_subdirectory(${CMAKE_CURRENT_LIST_DIR}/target)
else()
  add_subdirectory(${CMAKE_CURRENT_LIST_DIR}/host)
endif()
if (WITH_OPTION)
  add_subdirectory(${CMAKE_CURRENT_LIST_DIR}/option)
endif()
""")
    tree = flight_cmake.read_tree(root)
    assert {d.name for d in tree.directories} == {"host", "option"}
    assert {file.name: under for file, _, under in hostcheck.module_sources(tree, lambda path: path.parent.name)} == {
        "host.cpp": "", "option.cpp": "if (WITH_OPTION)"}
