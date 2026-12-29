"""Switched power (docs/user-guide/power.md): the manifest's `power` section, what is generated for it,
and computers that another one switches, against stand-ins for the deployments (test_reboots.py).
The real ones are in tests/e2e/test_power.py."""

import copy
import json
import threading
import time

import pytest

from fprime_wsts import boots
from fprime_wsts.bridge import BridgeError, WstsBridge, WstsSystem, power_status
from fprime_wsts.drift import diff_reports
from fprime_wsts.dynamics import DynamicsError, Output, check_targets, parse_specs
from fprime_wsts.fpp import MissingFlightName, WstsError
from fprime_wsts.generate import generate
from fprime_wsts.manifest import I2C_ANY_ADDRESS, parse_manifest
from fprime_wsts.power import plan_supplies, setup_lines
from fprime_wsts.runner import Simulation, SystemSimulation
from fprime_wsts.simulators import SimulatorPlan
from fprime_wsts.system import generate_system, load_system, parse_system
from mission import MISSION, copy_sim, element_manifest, needs_fpp
from test_reboots import eventually, make_stand_in

KINDS = {"i2cBus": "i2c", "enable": "gpio", "uart": "bytestream", "fpga": "register", "led": "gpio"}


def manifest(*supplies, models=()):
    return parse_manifest({"deployment": "D", "power": list(supplies), "models": [
        {"name": "imu", "class": "Sim::Imu", "endpoint": "i2cBus", "kind": "i2c", "address": 0x68},
        {"name": "monitor", "class": "Sim::Monitor", "endpoint": "i2cBus", "kind": "i2c", "address": "any"},
        {"name": "block", "class": "Sim::Block", "endpoint": "fpga", "kind": "register"},
        {"name": "ticker", "class": "Sim::Ticker", "endpoint": "none", "kind": "none"}, *models]})


def plan(*supplies):
    return plan_supplies(manifest(*supplies), SimulatorPlan(), KINDS)


# ---- The manifest ----


def test_a_supply_and_its_defaults():
    (supply,) = manifest({"name": "rail", "devices": "imu"}).power
    assert (supply.switch, supply.on_when, supply.settle_ms, supply.devices, supply.unpowered) == \
        (None, "high", 0, ["imu"], "absent")
    (supply,) = manifest({"name": "rail", "switch": "enable", "on_when": "low", "settle_ms": 5, "devices": ["imu"],
                          "unpowered": "jams_bus"}).power
    assert (supply.switch, supply.on_when, supply.settle_ms, supply.unpowered) == ("enable", "low", 5, "jams_bus")


@pytest.mark.parametrize("power, message", [
    ({"name": "rail"}, "must be a list of supplies"),
    ([{"devices": ["imu"]}], "needs a 'name'"),
    ([{"name": "a b", "devices": ["imu"]}], "'a b' is not one"),
    ([{"name": "a", "devices": ["imu"]}, {"name": "a", "devices": ["fpga"]}], "two supplies are called 'a'"),
    ([{"name": "a", "devices": ["imu"], "pin": "x"}], r"unknown key\(s\): pin"),
    ([{"name": "a"}], "'devices' must list what it powers"),
    ([{"name": "a", "devices": ["imu", "imu"]}], "named twice"),
    ([{"name": "a", "devices": ["imu"], "on_when": "low"}], "there is none"),
    ([{"name": "a", "devices": ["imu"], "switch": "x", "on_when": "up"}], "must be 'high' or 'low'"),
    ([{"name": "a", "devices": ["imu"], "settle_ms": -1}], "settle_ms must be"),
    ([{"name": "a", "devices": ["imu"], "unpowered": "melts"}], "'absent'"),
])
def test_a_power_section_that_is_wrong(power, message):
    with pytest.raises(WstsError, match=message):
        parse_manifest({"deployment": "D", "power": power})


# ---- Where the devices are ----


def test_devices_are_models_endpoints_or_what_has_no_endpoint():
    supply, other = plan({"name": "rail", "switch": "enable", "devices": ["imu", "fpga", "ticker"], "settle_ms": 20},
                         {"name": "rest", "devices": ["monitor", "uart"]})
    assert [(d.name, d.endpoint, d.address, d.models) for d in supply.devices] == [
        ("imu", "i2cBus", 0x68, ["imu"]), ("fpga", "fpga", None, ["block"]), ("ticker", None, None, ["ticker"])]
    assert other.devices[0].address == I2C_ANY_ADDRESS
    code = "\n".join(setup_lines([supply, other], json.dumps, str))
    for line in ('power.addSupply("rail", "enable", true, 20);', 'power.addDevice("rail", "i2cBus", 0x68);',
                 'power.addDevice("rail", "fpga");', 'power.addModel("rail", "ticker");',
                 'power.addSupply("rest", "", true, 0);', 'power.addDevice("rest", "i2cBus", Wsts::I2C_ANY_ADDRESS);'):
        assert line in code
    assert setup_lines([], json.dumps, str) == []


def test_a_device_that_jams_its_bus():
    (supply,) = plan({"name": "rail", "devices": ["imu"], "unpowered": "jams_bus"})
    assert supply.jams == ["i2cBus"]
    with pytest.raises(WstsError, match="is for I2C devices, and 'uart' is on a bytestream endpoint"):
        plan({"name": "rail", "devices": ["uart"], "unpowered": "jams_bus"})


@pytest.mark.parametrize("supplies, message", [
    ([{"name": "a", "switch": "uart", "devices": ["imu"]}], "'uart' is a bytestream endpoint"),
    ([{"name": "a", "devices": ["imu"]}, {"name": "b", "devices": ["i2cBus"]}], "its power from supply 'a' already"),
    ([{"name": "a", "devices": ["imu", "i2cBus"]}], "named twice"),
    ([{"name": "a", "devices": ["ticker"]}, {"name": "b", "devices": ["ticker"]}], "another supply already"),
    ([{"name": "a", "switch": "enable", "devices": ["enable"]}], "the pin that switches the supply"),
])
def test_supplies_that_cannot_be(supplies, message):
    with pytest.raises(WstsError, match=message):
        plan(*supplies)


def test_names_that_are_not_there_can_be_left_out():
    """A flight branch without the pin, or without the device: MissingFlightName, for generate to drop"""
    with pytest.raises(MissingFlightName, match="GPIO endpoints: enable, led"):
        plan({"name": "a", "switch": "ghost", "devices": ["imu"]})
    with pytest.raises(MissingFlightName, match="there is no device 'ghost'"):
        plan({"name": "a", "devices": ["ghost"]})


# ---- Generated ----


def payload_power(**changes):
    (supply,) = element_manifest("payload").power
    data = {"name": supply.name, "switch": supply.switch, "devices": list(supply.devices)}
    return [{**data, **changes}]


@needs_fpp
def test_the_example_is_generated_with_its_supply(tmp_path):
    result = generate(MISSION, element_manifest("payload"), tmp_path / "out")
    (supply,) = result.report["power"]
    assert supply == {"name": "imuRail", "switch": "imuPower", "on_when": "high", "settle_ms": 50, "unpowered": "absent",
                      "devices": [{"name": "imu", "kind": "i2c", "endpoint": "i2cBus", "address": 0x68}]}
    assert "imuRail" in result.report["sim_telemetry"]["supplies"]
    assert any("Inrush" in note for note in result.report["fidelity_notes"])


@needs_fpp
def test_what_a_flight_branch_lacks_is_left_out_of_the_supplies(tmp_path):
    """The supply without its pin goes; a device that is gone goes alone, and with the last the supply does"""
    def skipped(power):
        report = generate(MISSION, element_manifest("payload", power=power), tmp_path / "out").report
        return [s["name"] for s in report["skipped"]], [[d["name"] for d in s["devices"]] for s in report.get("power", [])]

    assert skipped(payload_power(switch="ghost")) == (["imuRail"], [])
    assert skipped(payload_power(devices=["imu", "ghost"])) == (["imuRail: ghost"], [["imu"]])
    assert skipped(payload_power(devices=["ghost"])) == (["imuRail"], [])
    with pytest.raises(WstsError, match="no device 'ghost'"):
        generate(MISSION, element_manifest("payload", power=payload_power(devices=["ghost"])), tmp_path / "out", strict=True)


# ---- A computer on a supply ----


def system(power, **more):
    return {"system": "S", "elements": {"a": "a.yaml", "b": {"manifest": "b.yaml", "power": power}, **more}}


def test_an_element_that_another_one_switches():
    spec = parse_system(system({"switch": "a.Sub.enable", "on_when": "low"})).element("b")
    assert spec.power == ("a", "Sub.enable") and spec.power_on_when == "low"


@pytest.mark.parametrize("data, message", [
    (system({"switch": "enable"}), "must be <element>.<endpoint>"),
    (system({"switch": "c.enable"}), "the elements are a, b"),
    (system({"switch": "b.enable"}), "a pin of the computer it would switch"),
    (system({"switch": "a.enable", "settle_ms": 3}), r"unknown key\(s\): settle_ms"),
    (system({"switch": "a.enable", "on_when": True}), "must be 'high' or 'low'"),
    (system({"switch": "a.x"}, a={"manifest": "a.yaml", "power": {"switch": "b.x"}}), "their power from each other"),
])
def test_an_element_power_that_is_wrong(data, message):
    with pytest.raises(WstsError, match=message):
        parse_system(data)


@needs_fpp
def test_the_switching_computer_has_the_other_one_as_a_supply(tmp_path):
    result = generate_system(load_system(copy_sim(tmp_path) / "wsts-system.yaml"), tmp_path / "out")
    assert result.elements["cdh"].report["power"] == [
        {"name": "payload", "switch": "payloadOff", "on_when": "low", "settle_ms": 0, "element": "payload"}]
    elements = {element["name"]: element for element in result.description["elements"]}
    assert elements["payload"]["power"] == {"element": "cdh", "supply": "payload"} and "power" not in elements["cdh"]


# ---- What readers of a report say ----


def test_drift_names_the_supply_that_changed():
    old = {"power": [{"name": "rail", "switch": "enable", "on_when": "high", "settle_ms": 50, "unpowered": "absent",
                      "devices": [{"name": "imu"}]}]}
    new = copy.deepcopy(old)
    new["power"][0].update(settle_ms=0, unpowered="jams_bus")
    new["power"].append({"name": "camera", "switch": "x", "on_when": "low", "settle_ms": 0, "element": "camera"})
    changes = {change["subject"]: change for change in diff_reports(old, new)}
    assert {change["area"] for change in changes.values()} == {"power"}
    assert changes["rail"]["detail"] == ("imu, on while enable is high, settles in 50 ms -> imu, on while enable is high, "
                                         "jams its bus")
    assert changes["camera"]["detail"] == "computer camera, on while x is low"


def test_the_status_gathers_the_supplies():
    assert power_status({"tick": 1, "power.a": "on", "power.b": "off"}) == {"tick": 1, "power": {"a": "on", "b": "off"}}
    assert power_status({"tick": 1}) == {"tick": 1}


# ---- A computer that is switched, while it runs ----


def test_the_next_boot_after_a_cut_is_a_power_cycle(tmp_path):
    path = tmp_path / "boot.state"
    values = [boots._MAGIC, 7] + [0] * 12 + [boots.KINDS.index("reset")]
    path.write_bytes(boots._PAGE.pack(*values, b"", b""))
    devices = tmp_path / "boot.state.devices"
    devices.write_text("{}")
    boots.power_lost(path)
    assert boots.kind_of_end(path, boots.EXIT_CODE) == "power cycle" and boots.read_state(path)["tick"] == 7
    assert not devices.exists()
    boots.power_lost(tmp_path / "none")


@pytest.fixture
def switched(tmp_path):
    """cdh, which switches payload: their directories, and in lockstep a client and the simulations"""
    simulations, clients = {}, []
    description = {"system": "Demo", "ground": "cdh", "elements": [
        {"name": "cdh"}, {"name": "payload", "power": {"element": "cdh", "supply": "payload"}}],
        "links": [{"name": "hub", "a": {"element": "cdh"}, "b": {"element": "payload"}}]}

    def start(**env):
        for name in ("cdh", "payload"):
            directory = tmp_path / name
            directory.mkdir()
            simulations[name] = Simulation(make_stand_in(directory), auto_ports=True, stepped=True,
                                           reboot={"boot_ms": 200}, env={"WSTS_LOCKSTEP": "1", **env}).start()
        for element in description["elements"]:
            element["bridge"] = simulations[element["name"]].bridge
        clients.append(WstsSystem(description))
        return clients[0], simulations

    yield start
    for client in clients:
        client.close()
    for simulation in simulations.values():
        simulation.stop()


def down(client):
    return sorted(client.conductor().down)


def test_the_conductor_switches_a_computer_between_instants(switched):
    client, simulations = switched()
    client.step(seconds=1)
    client["cdh"].power_set("payload", "off")
    client.step(seconds=1)
    assert down(client) == ["payload"] and client["cdh"].power() == {"payload": "off"}
    assert client.time() == pytest.approx(2.0), "time goes on without it"
    client["cdh"].power_set("payload", "on")
    client.step(seconds=0.1)
    assert down(client) == ["payload"], "it has its boot time to go"
    client.step(seconds=0.4)
    assert down(client) == [] and simulations["payload"].boots[1]["kind"] == "power cycle"
    assert simulations["payload"].boots[1]["cause"] == "power switched off by cdh"


def test_off_and_on_between_two_looks_is_a_power_cycle(switched):
    client, simulations = switched()
    client.step(seconds=0.5)
    client["cdh"].power_set("payload", "off on")
    client.step(seconds=0.5)
    assert simulations["payload"].boot == 2 and down(client) == []


@pytest.mark.parametrize("while_down, boot", [("1", 1), ("0", 2)])
def test_a_computer_that_switches_another_reboots(switched, while_down, boot):
    """Its pins are low meanwhile, which gives the other one power or takes it"""
    client, simulations = switched(POWER_DOWN=while_down)
    client.step(seconds=0.5)
    client.reboot("cdh")
    client.step(seconds=0.1)
    assert down(client) == (["cdh"] if boot == 1 else ["cdh", "payload"])
    client.step(seconds=1)
    assert down(client) == [] and simulations["payload"].boot == boot


def test_power_that_goes_while_the_computer_resets_takes_its_devices(switched):
    client, simulations = switched()
    client.step(seconds=0.5)
    client.reboot("payload", reset=True)
    client.step(seconds=0.1)
    client["cdh"].power_set("payload", "off")
    client.step(seconds=1)
    assert down(client) == ["payload"]
    client["cdh"].power_set("payload", "on")
    client.step(seconds=0.5)
    assert [boot.get("kind") for boot in simulations["payload"].boots] == [None, "power cycle"]


def test_in_real_time_who_runs_the_system_switches_the_computer(tmp_path, monkeypatch):
    for name in ("cdh", "payload"):
        (tmp_path / name).mkdir()
        make_stand_in(tmp_path / name, reboot={"boot_ms": 100})
    (tmp_path / "wsts-system.json").write_text(json.dumps({"system": "S", "ground": "cdh", "links": [], "elements": [
        {"name": "cdh", "directory": "cdh", "bridge": "tcp:50100"},
        {"name": "payload", "directory": "payload", "bridge": "tcp:50101", "power": {"element": "cdh", "supply": "payload"}}]}))
    with SystemSimulation(tmp_path, auto_ports=True) as system:
        payload = system.elements["payload"]
        with WstsBridge(system.elements["cdh"].bridge) as cdh:
            cdh.power_set("payload", "off")
            eventually(lambda: payload.down)
            time.sleep(0.3)
            assert payload.down and system.exited() == [], "it waits for its power, and that is not the end of the run"
            cdh.power_set("payload", "on")
            eventually(lambda: not payload.down)
            assert payload.boots[1]["kind"] == "power cycle" and payload.boots[1]["cause"] == "power switched off by cdh"
            # Off and on again before anybody has looked
            cdh.power_set("payload", "off on")
            eventually(lambda: payload.boot == 3 and not payload.down)
            # A connection that is lost and made again says nothing about the power
            lost, request = [], WstsBridge.request

            def lose_one(self, op, **fields):
                if threading.current_thread().name == "wsts-power" and op == "status" and not lost:
                    lost.append(op)
                    raise BridgeError("lost")
                return request(self, op, **fields)

            monkeypatch.setattr(WstsBridge, "request", lose_one)
            eventually(lambda: lost)
            time.sleep(0.3)
            assert payload.boot == 3 and not payload.down


# ---- A plant that switches a supply ----


def test_a_plant_feeds_a_supply():
    def specs(output):
        return parse_specs([{"name": "battery", "python": "battery.py", "outputs": {"volts": output}}], "sim.yaml", ["payload"])

    spec, = specs({"supply": "rail", "above": 6, "hysteresis": 1})
    output = Output("volts", spec["outputs"]["volts"][0], "battery")
    assert [output.action(volts)["on"] for volts in (7.0, 5.5, 4.9)] == [True, True, False]
    assert output.action(7.0) == {"op": "power_feed", "supply": "rail", "on": True}
    check_targets([spec], "sim.yaml", {"payload": {"power": [{"name": "rail"}]}})
    with pytest.raises(DynamicsError, match=r"no supply 'rail' on element payload \(power: other\)"):
        check_targets([spec], "sim.yaml", {"payload": {"power": [{"name": "other"}]}})
    with pytest.raises(DynamicsError, match="it takes no 'format'"):
        specs({"supply": "rail", "format": "{}"})
