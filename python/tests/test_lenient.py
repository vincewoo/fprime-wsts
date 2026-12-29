"""Flight names a manifest depends on that the topology lacks.

A manifest written for one flight branch is used on another that lacks some instances: what
depends on a missing flight name is left out, with a warning and a `skipped` entry in the
report, unless `requires` names it or generation is strict. Cdh is the example: its manifest
attaches the SensorSim.Simulator subtopology to the UART of the flight SensorLink subtopology,
and `reduced` is a copy of the flight project without that subtopology.
"""

import json
import shutil

import pytest
import yaml

from fprime_wsts.drift import diff_reports
from fprime_wsts.fidelity import element_inventory
from fprime_wsts.fpp import WstsError
from fprime_wsts.generate import _diff, generate
from fprime_wsts.manifest import Requirement, join_code, parse_manifest
from fprime_wsts.pytest_plugin import skipped_entries, skipped_for
from fprime_wsts.system import generate_system, load_system
from mission import MISSION, SIM, copy_flight, copy_sim, element_data, needs_fpp

REPORTS = ("wsts-report.json", "wsts-report.md")


# ----------------------------------------------------------------------
# The manifest
# ----------------------------------------------------------------------


def test_requires_takes_instances_and_components():
    manifest = parse_manifest({"deployment": "D", "requires": ["sensorMgr", {"component": "Vendor.SensorMgr"}]})
    assert manifest.requires == [Requirement("sensorMgr"), Requirement("Vendor.SensorMgr", "component")]
    assert parse_manifest({"deployment": "D", "requires": "one"}).requires == [Requirement("one")]
    with pytest.raises(WstsError, match="each entry is an instance name, or {component"):
        parse_manifest({"deployment": "D", "requires": [{"instance": "x"}]})


def test_setup_code_as_pieces_joins_to_the_same_text():
    pieces = ["// first\n", {"code": "Sim::a();", "requires": ["uart"]}, "Sim::b();\n"]
    manifest = parse_manifest({"deployment": "D", "setup": {"code": pieces}})
    assert manifest.setup.code == "// first\nSim::a();\nSim::b();\n"
    assert [s.requires for s in manifest.setup.snippets] == [[], [Requirement("uart")], []]
    assert join_code(["a", "b\n", "c"]) == "a\nb\nc"
    # A plain string is as it always was
    plain = parse_manifest({"deployment": "D", "setup": "x();\n"}).setup
    assert plain.code == "x();\n" and plain.snippets == []


@pytest.mark.parametrize("code, message", [
    ([{"code": "x();", "require": ["uart"]}], r"setup.code: unknown key\(s\): require \(did you mean 'requires'\?\)"),
    ([{"requires": ["uart"]}], "an entry with 'requires' needs 'code'"),
    ([{"code": "x();", "requires": [3]}], "each entry is an instance name"),
])
def test_setup_pieces_are_checked(code, message):
    with pytest.raises(WstsError, match=message):
        parse_manifest({"deployment": "D", "setup": {"code": code}})


# ----------------------------------------------------------------------
# Readers of the report: the pytest marker, drift, fidelity
# ----------------------------------------------------------------------

DROPS = [
    {"key": "devices", "name": "SensorSim.sensorPort", "missing": "uart", "reason": "no surrogate is bound"},
    {"key": "simulators.topologies", "name": "SensorSim.Simulator", "missing": "uart", "reason": "its simulator",
     "because": "devices 'SensorSim.sensorPort' was dropped"},
]


def test_the_marker_skips_on_what_was_left_out(tmp_path):
    deployment = tmp_path / "dep"
    deployment.mkdir()
    (deployment / "wsts-report.json").write_text(json.dumps({"skipped": DROPS}))
    entries = skipped_entries(deployment)
    assert skipped_for(["SensorLink.uart"], entries)[0]["name"] == "SensorSim.sensorPort", "the base name is enough"
    assert skipped_for(["SensorSim.Simulator"], entries)[0]["key"] == "simulators.topologies"
    assert skipped_for(["imu", "i2cBus"], entries) == []
    # A system: each element's report, and the links it left out
    system = tmp_path / "sys"
    (system / "cdh").mkdir(parents=True)
    (system / "cdh" / "wsts-report.json").write_text(json.dumps({"skipped": DROPS}))
    (system / "wsts-system.json").write_text(json.dumps({
        "elements": [{"name": "cdh", "directory": "cdh"}, {"name": "payload", "directory": "payload"}],
        "skipped_links": [{"name": "sensor", "missing": "cdh.uart"}]}))
    entries = skipped_entries(system)
    assert {(e["key"], e["element"]) for e in entries} == {("links", None), ("devices", "cdh"),
                                                           ("simulators.topologies", "cdh")}
    assert skipped_for(["sensor"], entries)[0]["key"] == "links"
    assert skipped_entries(tmp_path / "nothing") == []


def test_drift_and_fidelity_read_what_was_left_out():
    changes = diff_reports({}, {"skipped": DROPS})
    assert sorted((c["area"], c["change"], c["subject"]) for c in changes) == [
        ("left out", "added", "SensorSim.Simulator"), ("left out", "added", "SensorSim.sensorPort")]
    assert all("requires" in c["decide"] for c in changes)
    gaps = element_inventory("cdh", {"skipped": DROPS, "_dir": "."})["gaps"]
    left = [g for g in gaps if g["area"] == "left out"]
    assert len(left) == 1 and "SensorSim.sensorPort" in left[0]["subject"], "one gap per drop, not per follower"


# ----------------------------------------------------------------------
# Generating against a flight branch without the sensor
# ----------------------------------------------------------------------


@pytest.fixture(scope="module")
def reduced(tmp_path_factory):
    """The flight project without the SensorLink subtopology (the serial sensor's manager and UART)"""
    project = copy_flight(tmp_path_factory.mktemp("reduced"))
    topology = project / "Cdh" / "Top" / "topology.fpp"
    lines = [line for line in topology.read_text().splitlines(True) if "SensorLink.Subtopology" not in line]
    topology.write_text("".join(lines))
    return project


def cdh(project=MISSION, **changes):
    """Cdh's checked-in manifest, run alone, against `project`, with top-level keys changed (None removes one)"""
    data = {**element_data("cdh"), "project": str(project), **changes}
    return parse_manifest({k: v for k, v in data.items() if v is not None}, SIM / "cdh.yaml")


def same_output(one, two):
    """Every generated file but the report is the same"""
    return [name for name in _diff(one, two) if name not in REPORTS]


@pytest.fixture(scope="module")
def lenient(reduced, tmp_path_factory):
    return generate(reduced, cdh(reduced), tmp_path_factory.mktemp("lenient") / "out")


@needs_fpp
def test_what_depends_on_a_missing_driver_is_left_out(lenient):
    skipped = lenient.report["skipped"]
    assert [(d["key"], d["name"], d["missing"]) for d in skipped] == [
        ("devices", "SensorSim.sensorPort", "uart"),
        ("simulators.topologies", "SensorSim.Simulator", "uart"),
        ("simulators.connections", "rateGroup1Hz.RateGroupMemberOut -> SensorSim.Simulator.schedIn", "uart"),
        ("simulators.connections", "rateGroup1Hz.RateGroupMemberOut -> SensorSim.txBuffers.schedIn", "uart"),
        ("clocks", "SensorSim.simClock", "uart"),
        ("simulators.headers", "SensorSim/Top/SubtopologyTopologyDefs.hpp", "uart"),
    ]
    assert all(d.get("because") for d in skipped[1:]), "what went with the device says why"
    warning = next(w for w in lenient.report["warnings"] if w.startswith("devices 'SensorSim.sensorPort' is left out"))
    assert "no surrogate is bound to endpoint 'uart'" in warning and "simulators.topologies 'SensorSim.Simulator'" in warning
    assert "--strict" in warning
    assert "SensorSim" not in (lenient.output / "Cdh" / "Top" / "topology.fpp").read_text()
    assert "simulators" not in lenient.report, "no simulator is left"
    assert "## Left out: flight names this topology lacks" in (lenient.output / "wsts-report.md").read_text()
    assert any("'SensorSim.Simulator' is not simulated" in note for note in lenient.report["fidelity_notes"])


@needs_fpp
def test_leaving_out_is_the_same_as_removing_the_entries_by_hand(reduced, lenient, tmp_path):
    by_hand = generate(reduced, cdh(reduced, simulators=None, devices=None, clocks=None), tmp_path / "out")
    assert "skipped" not in by_hand.report
    assert same_output(lenient.output, by_hand.output) == []


@needs_fpp
def test_strict_is_the_error_it_always_was(reduced, tmp_path):
    with pytest.raises(WstsError, match=r"^devices: SensorSim.sensorPort: no surrogate is bound to endpoint 'uart'"):
        generate(reduced, cdh(reduced), tmp_path / "out", strict=True)


@needs_fpp
@pytest.mark.parametrize("requires, message", [
    (["SensorLink.sensor"], "manifest requires instance 'SensorLink.sensor', which is not in topology Cdh.Cdh"),
    ([{"component": "SensorLib.SerialSensor"}],
     "manifest requires an instance of component 'SensorLib.SerialSensor', and topology Cdh.Cdh has none"),
])
def test_what_the_manifest_requires_must_be_there(reduced, tmp_path, requires, message):
    with pytest.raises(WstsError, match=message):
        generate(reduced, cdh(reduced, requires=requires), tmp_path / "out")


@needs_fpp
def test_a_typo_is_a_warning_that_says_what_was_meant(reduced, tmp_path):
    result = generate(reduced, cdh(reduced, keep=["comDrivr"]), tmp_path / "out")
    assert result.report["skipped"][0]["key"] == "keep"
    assert any("keep 'comDrivr' is left out" in w and "did you mean 'comDriver'?" in w for w in result.report["warnings"])
    with pytest.raises(WstsError, match="manifest names instance 'comDrivr', which is not in topology Cdh.Cdh"):
        generate(reduced, cdh(reduced, keep=["comDrivr"]), tmp_path / "strict", strict=True)


SNIPPETS = ["// Set up the sensor simulator\n",
            {"code": "// SensorSim\n(void) Cdh::sensorSim_SensorSim;\n", "requires": ["uart", "SensorSim.Simulator"]}]


@needs_fpp
def test_a_setup_piece_goes_with_what_it_requires(reduced, tmp_path):
    result = generate(reduced, cdh(reduced, setup={"code": SNIPPETS}), tmp_path / "out")
    setup = (result.output / "Cdh" / "Top" / "WstsSetup.cpp").read_text()
    assert "// Set up the sensor simulator" in setup and "// SensorSim" not in setup
    assert result.report["skipped"][-1]["key"] == "setup.code"
    # Strict, with the simulator taken out by hand (strict would stop at its device first)
    by_hand = cdh(reduced, setup={"code": SNIPPETS}, simulators=None, devices=None, clocks=None)
    with pytest.raises(WstsError, match=r"setup.code: a piece requires uart, SensorSim.Simulator, which are not"):
        generate(reduced, by_hand, tmp_path / "strict", strict=True)


@needs_fpp
def test_where_every_name_is_there_nothing_changes(tmp_path):
    """The whole flight project: `requires` met, every setup piece kept, the same files as the
    manifest without them"""
    plain = generate(MISSION, cdh(setup="// Set up the sensor simulator\n// SensorSim\n"
                                        "(void) Cdh::sensorSim_SensorSim;\n"), tmp_path / "plain")
    pieces = generate(MISSION, cdh(setup={"code": SNIPPETS},
                                   requires=["SensorLink.sensor", "uart", {"component": "SensorLib.SerialSensor"}]),
                      tmp_path / "pieces")
    assert "skipped" not in pieces.report
    assert _diff(plain.output, pieces.output) == []


# ----------------------------------------------------------------------
# Systems: a link with an end that is not there
# ----------------------------------------------------------------------


def sensor_system(tmp_path, flight):
    """The Mission system against `flight`, with a link from Cdh's UART to Payload's sensor UART
    (whose model and plant output are taken off, so that the link may end there)"""
    sim = copy_sim(tmp_path)
    for name in ("cdh.yaml", "payload.yaml"):
        data = yaml.safe_load((sim / name).read_text())
        data["project"] = str(flight)
        if name == "payload.yaml":
            data["models"] = [m for m in data["models"] if m["name"] != "tempSensor"]
        (sim / name).write_text(yaml.safe_dump(data, sort_keys=False))
    system = yaml.safe_load((sim / "wsts-system.yaml").read_text())
    system["links"].append({"name": "sensor", "a": "cdh.uart", "b": "payload.sensorUart"})
    outputs = system["dynamics"][0]["outputs"]["T"]
    system["dynamics"][0]["outputs"]["T"] = [o for o in outputs if o.get("model") != "tempSensor"]
    (sim / "wsts-system.yaml").write_text(yaml.safe_dump(system, sort_keys=False))
    return load_system(sim / "wsts-system.yaml")


@needs_fpp
def test_a_link_with_an_end_that_is_not_there_is_left_out(reduced, tmp_path):
    flight = tmp_path / "flight"
    shutil.copytree(reduced, flight)
    result = generate_system(sensor_system(tmp_path, flight), tmp_path / "out")
    description = result.description
    assert [link["name"] for link in description["links"]] == ["hub"], "the hub link is still there"
    assert description["skipped_links"] == [{"name": "sensor", "missing": "cdh.uart"}]
    assert ("links", "sensor", "uart") in [(d["key"], d["name"], d["missing"])
                                           for d in result.elements["cdh"].report["skipped"]]
    payload = result.elements["payload"].report
    # Payload keeps its driver's surrogate, with nothing on its endpoint
    assert [link["link"] for link in payload["links"]] == ["hub"]
    assert any(s["instance"] == "Payload.sensorUart" for s in payload["substitutions"])
    assert any("'sensor', which was dropped" in note for note in payload["fidelity_notes"])
    setup = (tmp_path / "out" / "payload" / "Payload" / "Top" / "WstsSetup.cpp").read_text()
    assert "link_sensor" not in setup and "link_hub" in setup
    with pytest.raises(WstsError, match="element 'cdh': link 'sensor' ends at instance 'uart', which is not in topology"):
        generate_system(sensor_system(tmp_path / "strict", flight), tmp_path / "strict-out", strict=True)


@needs_fpp
def test_an_adapted_register_surrogate_survives_the_analysis_done_again(tmp_path):
    """Payload without its I2C bus: the power simulator's adapter goes, the analysis is done
    again without it, and Wsts.SimRegister is written again for the FPGA's register interface"""
    flight = copy_flight(tmp_path)
    topology = flight / "Payload" / "Top" / "topology.fpp"
    topology.write_text("".join(line for line in topology.read_text().splitlines(True) if "i2cBus" not in line))
    data = {**element_data("payload"), "project": str(flight)}
    result = generate(flight, parse_manifest(data, SIM / "payload.yaml"), tmp_path / "out")
    assert [(d["key"], d["name"]) for d in result.report["skipped"]] == [
        ("models", "imu"),
        ("power", "imuRail"),
        ("devices", "PayloadSim.powerDevice"),
        ("simulators.instances", "PayloadSim.powerDevice"),
        ("simulators.connections", "PayloadSim.powerDevice.transact -> PayloadSim.powerSim.transaction"),
        ("simulators.connections", "PayloadSim.powerDevice.poke -> PayloadSim.powerSim.poke"),
    ]
    assert result.report["register_blocks"][0]["instance"] == "Payload.fpgaRegs"
    assert [i["instance"] for i in result.report["simulators"]["instances"]] == ["PayloadSim.powerSim"]
