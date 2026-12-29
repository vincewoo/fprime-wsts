"""Commands for the simulation of the elements the GDS does not reach (forward.py): the ground
element is given a component per element with `gds: false`, whose commands go to that element's
bridge. The generator tests need the FPP tools on PATH."""

import pytest

from fprime_wsts import forward
from fprime_wsts.forward import Forward
from fprime_wsts.system import generate_system
from mission import needs_fpp
from test_system import bus_system, mission_system


def test_a_component_per_element_in_wstsControls_block():
    planned = forward.plan([Forward("nodeA", "Board"), Forward("sensor", "Sensor", ["imu", "state"])], 0x10000)
    assert [(p.instance, p.component, p.base_id) for p in planned] == [
        ("wstsNodeA", "WstsAdapted.NodeAElement", 0x10100),
        ("wstsSensor", "WstsAdapted.SensorElement", 0x10200)]
    # MODEL_SET only where the element has models, by an enumeration named after its deployment
    assert "MODEL_SET" not in [c[0] for c in planned[0].commands()]
    assert planned[1].commands()[0][:2] == ("MODEL_SET", 0x00)
    assert planned[1].models.enum == "SensorModels"
    # Without endpoints, only what the element's simulation as a whole does
    assert [c[0] for c in planned[0].commands()] == ["SIM_PAUSE", "SIM_RESUME", "SIM_REBOOT",
                                                        "FILE_CORRUPT", "FILE_TRUNCATE"]
    assert forward.opcodes(planned[1]) == len(forward.COMMANDS) + 1


def test_commands_that_name_an_endpoint_take_the_elements_endpoints_of_their_kind():
    [item] = forward.plan([Forward("nodeA", "Board", [], {"busUart": "bytestream", "led": "gpio",
                                                           "fpga": "register"})], 0)
    commands = {c[0]: c for c in item.commands()}
    assert set(commands) == {"FAULT_SET", "FAULT_CLEAR", "FAULT_CLEAR_ALL", "INJECT_BYTES", "INJECT_TEXT",
                             "GPIO_FORCE", "REG_SET", "IRQ_RAISE", "SIM_PAUSE", "SIM_RESUME", "SIM_REBOOT",
                             "FILE_CORRUPT", "FILE_TRUNCATE"}
    assert [c[1] for c in item.commands()] == sorted(c[1] for c in item.commands()), "in opcode order"
    assert commands["INJECT_BYTES"][2] == "endpoint: BoardByteStreams, data: string size 200"
    assert commands["GPIO_FORCE"][2] == "endpoint: BoardGpioPins, level: Fw.Logic"
    assert item.endpoints.enums["fault"].targets == ["busUart", "fpga", "fpga:irq", "led"]
    fpp = forward.render_fpp([item])
    assert "enum BoardFaultTargets {" in fpp and "    fpga_irq = 2 @< fpga:irq" in fpp
    assert "      endpoint: BoardRegisterBlocks" in fpp
    header = forward.render_header(item)
    assert 'static const char* const NAMES[] = {"busUart", "fpga", "fpga:irq", "led"};' in header
    assert 'action.set("op", "fault_clear").set("endpoint", "*");' in header
    assert "WSTS_ADAPTED_ENUM_ARG(BoardGpioPins) endpoint, WSTS_ADAPTED_ENUM_ARG(Fw::Logic) level" in header
    assert forward.report([item])[0]["endpoint_enums"]["WstsAdapted.BoardGpioPins"] == [
        {"constant": "led", "endpoint": "led"}]


def test_the_elements_simulation_as_telemetry():
    [item] = forward.plan([Forward("nodeA", "Board", [], {"busUart": "bytestream", "spi-0": "spi"})], 0)
    assert item.channel_names() == [
        "Reachable", "Tick", "SimSeconds", "Paused", "ActiveFaults", "LinksUp",
        "busUart_BytesOut", "busUart_BytesIn", "busUart_Errors", "busUart_Unanswered",
        "spi_0_BytesOut", "spi_0_BytesIn", "spi_0_Errors", "spi_0_Unanswered"]
    fpp = forward.render_fpp([item])
    assert "    telemetry Reachable: bool" in fpp and "    telemetry spi_0_Unanswered: U64" in fpp
    header = forward.render_header(item)
    assert "if (Wsts::Control::get().stepped()) {" in header, "real time only"
    assert 'this->tlmWrite_spi_0_BytesIn(static_cast<U64>(traffic.num("bus.spi-0.bytes_to_flight")));' in header
    assert 'this->tlmWrite_Tick(static_cast<U64>(status.num("tick")));' in header
    assert forward.setup_lines([item], lambda name: f"::Host::{name}")[-1] == (
        "    Wsts::Control::get().addTelemetrySource([] { ::Host::wstsNodeA.wstsPublish(); });")
    with pytest.raises(ValueError, match="more channels"):
        forward.plan([Forward("nodeA", "Board", [], {f"e{i}": "spi" for i in range(70)})], 0)
    with pytest.raises(ValueError, match="would both be a_b in BoardFaultTargets"):
        forward.plan([Forward("nodeA", "Board", [], {"a.b": "spi", "a_b": "spi"})], 0)


def test_names_and_room():
    assert forward.capitalized("node-a") == "Node_a"
    assert forward.capitalized("2nd") == "E2nd"
    with pytest.raises(ValueError, match="would both be wstsNodeA"):
        forward.plan([Forward("nodeA", "Board"), Forward("NodeA", "Board")], 0)
    with pytest.raises(ValueError, match="more than the 7"):
        forward.plan([Forward(f"n{i}", "Board") for i in range(8)], 0)


def test_rendered_component_and_its_handlers():
    planned = forward.plan([Forward("sensor", "Sensor", ["imu"]), Forward("other", "Sensor", ["imu"])], 0)
    fpp = forward.render_fpp(planned)
    assert fpp.count("enum SensorModels {") == 1, "an enumeration once, for every element of the deployment"
    assert "passive component SensorElement {" in fpp and "passive component OtherElement {" in fpp
    assert "      model: SensorModels" in fpp
    assert '      format "sensor: {} failed: {}"' in fpp
    # Defined by the deployment already (its own models, model_cmd.py): not again
    assert "enum SensorModels" not in forward.render_fpp(planned, {"SensorModels": ["imu"]})
    header = forward.render_header(planned[0])
    assert 'm_client("sensor")' in header
    assert 'static const char* const NAMES[] = {"imu"};' in header
    assert "FAULT_SET" not in header, "no endpoints, no commands that name one"
    assert 'this->forward(opCode, cmdSeq, "SIM_PAUSE", action);' in header
    # Every command makes its action
    assert all(any(line.startswith("action.set(") for line in c[4]) for c in planned[0].commands())


def test_one_enumeration_per_deployment_with_one_list_of_models():
    planned = forward.plan([Forward("a", "Board", ["x"]), Forward("b", "Board", ["x", "y"])], 0)
    assert "another element of deployment Board" in forward.check_enums(planned, {})
    planned = forward.plan([Forward("a", "Board", ["x"])], 0)
    assert forward.check_enums(planned, {"BoardModels": ["x"]}) is None
    assert forward.check_enums(planned, {"BoardModels": ["y"]})
    # The same for the endpoints' enumerations: the deployment's own (endpoint_cmd.py) and the element's
    planned = forward.plan([Forward("a", "Board", [], {"u": "bytestream"})], 0)
    assert forward.check_enums(planned, {"BoardByteStreams": ["u"]}) is None
    assert "the endpoints" in forward.check_enums(planned, {"BoardByteStreams": ["v"]})
    assert "enum BoardByteStreams" not in forward.render_fpp(planned, {"BoardByteStreams": ["u"]})


@needs_fpp
def test_the_ground_element_commands_an_element_the_gds_does_not_reach(tmp_path):
    result = generate_system(mission_system(tmp_path, payload={"gds": False}), tmp_path / "out")
    control = result.elements["cdh"].report["control"]
    [item] = control["forwards"]
    assert item["element"] == "payload" and item["instance"] == "wstsPayload"
    assert item["enum"] == "WstsAdapted.PayloadModels"
    assert item["base_id"] == control["control_base_id"] + forward.BASE_OFFSET
    assert item["commands"][0] == "MODEL_SET"
    assert "GPIO_FORCE" in item["commands"] and "INJECT_PACKET" in item["commands"]
    assert item["endpoint_enums"]["WstsAdapted.PayloadGpioPins"] == [
        {"constant": "heaterPin", "endpoint": "heaterPin"}, {"constant": "imuPower", "endpoint": "imuPower"},
        {"constant": "switchPin", "endpoint": "switchPin"}, {"constant": "watchdogPin", "endpoint": "watchdogPin"}]
    assert "POWER_SET" in item["commands"]
    assert item["endpoint_enums"]["WstsAdapted.PayloadSupplies"] == [{"constant": "imuRail", "endpoint": "imuRail"}]
    out = tmp_path / "out" / "cdh"
    assert "instance wstsPayload: WstsAdapted.PayloadElement base id" in (out / "Cdh" / "Top" / "wsts_instances.fpp").read_text()
    fpp = (out / "WstsAdapted" / "Elements" / "Elements.fpp").read_text()
    payload_models = [m["model"] for m in result.elements["payload"].report["control"]["model_commands"]["models"]]
    for index, name in enumerate(payload_models):
        assert f"    {name} = {index} @< Model {name}" in fpp, "Payload's models, as its own report has them"
    assert (out / "WstsAdapted" / "Elements" / "PayloadElement.hpp").is_file()
    added = result.elements["cdh"].report["dictionary"]["added"]
    assert "Cdh.wstsPayload.MODEL_SET" in added["commands"] and "Cdh.wstsPayload.Failed" in added["events"]
    assert "Cdh.wstsPayload.i2cBus_BytesIn" in added["channels"], "Payload's endpoints"
    assert "::Cdh::wstsPayload.wstsPublish();" in (out / "Cdh" / "Top" / "WstsSetup.cpp").read_text()
    assert "## Other elements" in (out / "wsts-report.md").read_text()
    # The element itself is generated as before; nothing is forwarded to an element the GDS reaches
    assert "forwards" not in result.elements["payload"].report["control"]
    result = generate_system(mission_system(tmp_path), tmp_path / "plain")
    assert "forwards" not in result.elements["cdh"].report["control"]


@needs_fpp
def test_without_room_in_the_command_dispatcher_they_are_left_out_with_a_warning(tmp_path):
    # Payload's command table holds 36 opcodes: no room for two more components of commands
    result = generate_system(bus_system(tmp_path), tmp_path / "out")
    report = result.elements["one"].report
    assert "forwards" not in report["control"]
    [warning] = [w for w in report["warnings"] if "the GDS does not reach" in w]
    assert warning.startswith("the commands for the elements the GDS does not reach (three, two) are left out: "
                              "the simulated topology registers")
    assert "Their bridges still take every action" in warning and "CommandDispatcherImplCfg.hpp" in warning
    assert not (tmp_path / "out" / "one" / "WstsAdapted" / "Elements").exists()
