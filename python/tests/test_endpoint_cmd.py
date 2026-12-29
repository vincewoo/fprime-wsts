"""The commands that name a bus endpoint, with the deployment's endpoints as enumerations
(endpoint_cmd.py): which enumerations and commands a deployment gets, the generated component,
and what generating a deployment adds for it."""

import pytest

from fprime_wsts import endpoint_cmd
from fprime_wsts.fpp import WstsError
from fprime_wsts.generate import generate

from mission import MISSION, element_manifest, needs_fpp

ENDPOINTS = {"uart": "bytestream", "spw": "packet", "led": "gpio", "i2c-0": "i2c", "spi": "spi",
             "fpga": "register", "default": "other"}


def test_an_enumeration_per_kind_and_the_commands_there_is_an_endpoint_for():
    found = endpoint_cmd.plan("Payload", ENDPOINTS)
    assert {role: enum.name for role, enum in found.enums.items()} == {
        "fault": "PayloadFaultTargets", "bytestream": "PayloadByteStreams", "packet": "PayloadPacketEndpoints",
        "gpio": "PayloadGpioPins", "i2c": "PayloadI2cBuses", "register": "PayloadRegisterBlocks"}
    # Faults go on every endpoint, and on a register endpoint's interrupts
    fault = found.enums["fault"]
    assert fault.targets == ["default", "fpga", "fpga:irq", "i2c-0", "led", "spi", "spw", "uart"]
    assert fault.constants == ["default_", "fpga", "fpga_irq", "i2c_0", "led", "spi", "spw", "uart"]
    assert [c[0] for c in found.commands()] == [
        "FAULT_SET", "FAULT_CLEAR", "INJECT_BYTES", "INJECT_TEXT", "GPIO_FORCE", "I2C_REG_SET", "REG_SET",
        "IRQ_RAISE", "INJECT_PACKET", "FAULT_CLEAR_ALL"]
    assert endpoint_cmd.opcodes(found) == 10
    # Only what there is an endpoint for
    only = endpoint_cmd.plan("Board", {"busUart": "bytestream"})
    assert [c[0] for c in only.commands()] == ["FAULT_SET", "FAULT_CLEAR", "INJECT_BYTES", "INJECT_TEXT",
                                               "FAULT_CLEAR_ALL"]
    assert not endpoint_cmd.plan("Board", {})
    assert endpoint_cmd.plan("Board", {}).commands() == []


def test_rendered_component():
    found = endpoint_cmd.plan("Payload", ENDPOINTS)
    fpp = endpoint_cmd.render_fpp(found)
    assert "  enum PayloadFaultTargets {" in fpp
    assert "    fpga_irq = 2 @< fpga:irq" in fpp
    assert "    default_ = 0 @< default" in fpp
    assert "    sync command GPIO_FORCE(\n      endpoint: PayloadGpioPins\n      level: Fw.Logic\n    ) opcode 0x05" in fpp
    assert "    sync command FAULT_CLEAR_ALL opcode 0x0c" in fpp
    header = endpoint_cmd.render_header(found)
    assert 'static const char* const NAMES[] = {"default", "fpga", "fpga:irq", "i2c-0", "led", "spi", "spw", "uart"};' in header
    assert 'action.set("op", "inject_packet").set("endpoint", endpointName).set("data", data.toChar());' in header
    assert "Fw::CmdResponse::VALIDATION_ERROR" in header
    assert "Wsts::Control::get().exec(action, error)" in header
    assert endpoint_cmd.report(found, 0x100)["enums"]["WstsAdapted.PayloadGpioPins"] == [
        {"constant": "led", "endpoint": "led"}]


def test_two_endpoints_with_one_constant_are_an_error():
    with pytest.raises(ValueError, match="'a.b' and 'a_b' would both be a_b in DFaultTargets"):
        endpoint_cmd.plan("D", {"a.b": "spi", "a_b": "spi"})


@needs_fpp
def test_generated_deployment_has_the_commands_by_enumeration(tmp_path):
    result = generate(MISSION, element_manifest("payload"), tmp_path / "out")
    out = tmp_path / "out"
    top = out / "Payload" / "Top"
    assert f"instance {endpoint_cmd.INSTANCE}: WstsAdapted.EndpointControl base id" in (
        top / "wsts_instances.fpp").read_text()
    assert f"instance {endpoint_cmd.INSTANCE}\n" in (top / "topology.fpp").read_text()
    assert 'add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/WstsAdapted/EndpointControl")' in (
        out / "CMakeLists.txt").read_text()
    commands = result.report["control"]["endpoint_commands"]
    assert commands["base_id"] == result.report["control"]["setup_base_id"] + endpoint_cmd.BASE_OFFSET
    assert commands["enums"]["WstsAdapted.PayloadGpioPins"] == [
        {"constant": "heaterPin", "endpoint": "heaterPin"}, {"constant": "imuPower", "endpoint": "imuPower"},
        {"constant": "switchPin", "endpoint": "switchPin"}, {"constant": "watchdogPin", "endpoint": "watchdogPin"}]
    assert commands["enums"]["WstsAdapted.PayloadSupplies"] == [{"constant": "imuRail", "endpoint": "imuRail"}]
    assert [c["endpoint"] for c in commands["enums"]["WstsAdapted.PayloadRegisterBlocks"]] == ["fpgaRegs"]
    assert "fpgaRegs:irq" in [c["endpoint"] for c in commands["enums"]["WstsAdapted.PayloadFaultTargets"]]
    assert "linuxTimer" not in [c["endpoint"] for c in commands["enums"]["WstsAdapted.PayloadFaultTargets"]]
    assert "Payload.wstsEndpoints.GPIO_FORCE" in result.report["dictionary"]["added"]["commands"]
    assert "- `WstsAdapted.PayloadGpioPins`: `heaterPin`, `imuPower`, `switchPin`, `watchdogPin`" in (out / "wsts-report.md").read_text()


@needs_fpp
def test_no_control_no_component(tmp_path):
    result = generate(MISSION, element_manifest("payload", control=False), tmp_path / "bare")
    assert "endpoint_commands" not in result.report["control"]
    assert not (tmp_path / "bare" / "WstsAdapted" / "EndpointControl").exists()
