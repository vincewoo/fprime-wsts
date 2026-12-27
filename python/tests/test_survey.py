"""`fprime-wsts survey` and `fprime-wsts init` on the example's flight project"""

import json
from pathlib import Path

from fprime_wsts.cli import main
from fprime_wsts.manifest import load_manifest
from fprime_wsts.system import load_system

from mission import MISSION, needs_fpp


@needs_fpp
def test_init_writes_a_system_that_loads(tmp_path, capsys):
    sim = tmp_path / "mission-sim"
    assert main(["init", str(MISSION), "--output", str(sim), "--no-trial", "--no-submodule"]) == 0
    printed = capsys.readouterr().out
    decisions = sum(path.read_text().count("TODO:") for path in sim.glob("*.yaml"))
    assert decisions and f"settle the {decisions} TODO(s)" in printed
    assert "Next:" in printed and f"fprime-wsts build {sim / 'wsts-system.yaml'}" in printed
    assert sorted(p.name for p in sim.iterdir()) == [".gitignore", "cdh.yaml", "payload.yaml", "wsts-system.yaml"]
    system = load_system(sim / "wsts-system.yaml")
    assert system.name == "Mission" and system.ground == "cdh" and {e.name for e in system.elements} == {"cdh", "payload"}
    assert (system.links[0].a, system.links[0].b) == (("cdh", "hubDriver"), ("payload", "hubDriver"))
    payload = load_manifest(sim / "payload.yaml")
    assert payload.project_root() == MISSION.resolve() and payload.deployment == "Payload"
    assert [(s.instance, s.surrogate) for s in payload.substitutions] == [
        ("Payload.fpgaRegs", "Wsts.SimRegister"), ("Payload.spw", "Wsts.SimSpaceWire")]
    # A second run changes nothing: what the user has edited since is theirs
    (sim / "payload.yaml").write_text("deployment: Payload\n")
    assert main(["init", str(MISSION), "--output", str(sim), "--no-trial"]) == 0
    assert "Nothing written" in capsys.readouterr().out and (sim / "payload.yaml").read_text() == "deployment: Payload\n"


@needs_fpp
def test_init_fills_in_what_flight_code_answers(tmp_path, capsys):
    """The example's flight project, whose first run needs an answer for each of these. What is left to
    the user is the value of one argument and a header of the target's sysroot"""
    sim = tmp_path / "mission-sim"
    assert main(["init", str(MISSION), "--output", str(sim), "--no-submodule"]) == 0
    assert "settle the 2 TODO(s)" in capsys.readouterr().out
    cdh, payload = load_manifest(sim / "cdh.yaml"), load_manifest(sim / "payload.yaml")
    assert (cdh.main.start, cdh.main.stop) == ("cdhStart(hostname, port, 0)", "cdhStop()")
    assert cdh.shims == ["vxworks"] and "need a decision" not in (sim / "cdh.yaml").read_text()
    assert payload.stub_variants == ["Components/Imager"], "and not Units, which builds as in flight"
    assert "#   header board/revision.h (Components/Imager/Imager.cpp:4)" in (sim / "payload.yaml").read_text()
    # The command splitter's opcode base, a constant in CdhTopology.cpp
    assert {e.name: e.ids for e in load_system(sim / "wsts-system.yaml").elements} == {
        "cdh": (0, 0x1FFFFFFF), "payload": (0x20000000, 0xFFFFFFFF)}
    # Flight's command table is sized for flight: Cdh would assert when the simulation's commands register
    assert "CMD_DISPATCHER_DISPATCH_TABLE_SIZE = 150," in (sim / "config" / "CommandDispatcherImplCfg.hpp").read_text()
    assert main(["generate", str(sim / "wsts-system.yaml"), "--json"]) == 0
    printed = capsys.readouterr().out
    reports = json.loads(printed[printed.index("{"):printed.rindex("}") + 1])["reports"]
    assert {name: report["warnings"] for name, report in reports.items()} == {"cdh": [], "payload": []}


def test_a_command_table_is_copied_only_when_every_element_has_the_same(tmp_path):
    from fprime_wsts.survey import command_table_override

    def element(name, size=None):
        source = tmp_path / name / "CommandDispatcherImplCfg.hpp"
        source.parent.mkdir(exist_ok=True)
        source.write_text(f"enum {{ CMD_DISPATCHER_DISPATCH_TABLE_SIZE = {size}, }};\n")
        full = {"command_table": {"used": 100, "size": size, "source": str(source)}} if size else {}
        return tmp_path / name, {"trial": full}

    def written(*analysed, own=False):
        target = tmp_path / f"sim{len(list(tmp_path.glob('sim*')))}"
        target.mkdir()
        if own:
            (target / "library.cmake").write_text("mine")
        return [Path(p).name for p in command_table_override(list(analysed), target, False)]

    assert written(element("a", 36), element("b", 36)) == ["CommandDispatcherImplCfg.hpp", "CMakeLists.txt", "library.cmake"]
    assert "TABLE_SIZE = 200," in (tmp_path / "sim0" / "config" / "CommandDispatcherImplCfg.hpp").read_text()
    assert written(element("a", 36), element("b", 40)) == [], "one file would replace two that differ"
    assert written(element("a", 36), element("b")) == [], "b has a configuration of its own that nothing is wrong with"
    assert written(element("a")) == []
    assert written(element("a", 36), own=True) == [], "a library.cmake that was there is the user's"


@needs_fpp
def test_init_of_one_deployment_and_survey(tmp_path, capsys):
    sim = tmp_path / "sim"
    assert main(["init", str(MISSION), "--output", str(sim), "--deployment", "Payload", "--no-trial", "--no-submodule",
                 "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [Path(p).name for p in report["starters_written"]] == ["wsts.yaml", ".gitignore"]
    manifest = load_manifest(sim / "wsts.yaml")
    assert manifest.bridge == "tcp:50100" and manifest.deployment == "Payload"
    # The survey alone writes nothing, and reads a project inside the toolkit's checkout when asked to
    assert main(["survey", str(MISSION), "--deployment", "Cdh", "--no-trial", "--json"]) == 0
    (project,) = json.loads(capsys.readouterr().out)["projects"]
    (cdh,) = project["deployments"]
    assert cdh["name"] == "Cdh" and not cdh["has_main"]


def test_init_refuses_what_is_not_a_project_and_the_flight_project_itself(tmp_path, capsys):
    assert main(["init", str(tmp_path)]) == 2
    assert "is not an F Prime project root" in capsys.readouterr().err
    assert main(["init", str(MISSION), "--output", str(MISSION / "sim")]) == 2
    assert "only reads" in capsys.readouterr().err
    assert main(["survey", str(tmp_path)]) == 1


@needs_fpp
def test_the_survey_says_whether_stepped_time_will_work(capsys):
    """From the trial generation, before a manifest is written or anything built"""
    assert main(["survey", str(MISSION), "--deployment", "Payload", "--json"]) == 0
    (project,) = json.loads(capsys.readouterr().out)["projects"]
    (payload,) = project["deployments"]
    waiting = payload["trial"]["waits_on_host"]
    # The hub driver is kept by a manifest of one deployment: a socket driver, known to wait on it
    assert [(i["instances"], i["components"], i["effect"]) for i in waiting] == [
        (["Payload.hubDriver"], ["Drv.TcpClient"], "not_repeatable")]
    assert main(["survey", str(MISSION), "--deployment", "Payload"]) == 0
    printed = capsys.readouterr().out
    assert "- stepped time: One module of this deployment does something that waits on the host" in printed
    assert "  - `Payload.hubDriver` (Drv.TcpClient): a socket driver" in printed


def test_a_ground_link_that_is_not_a_socket_gets_a_ground_relay(tmp_path):
    """A radio behind a UART: the driver is replaced, and the starter manifest carries its
    endpoint to the GDS with ground_relay instead of keeping it"""
    import yaml

    from fprime_wsts.manifest import parse_manifest
    from fprime_wsts.survey import ground_links, minimal_manifest, starter_manifest

    uart = {"instance": "Ref.radioUart", "component": "Drv.LinuxUartDriver", "action": "catalog",
            "surrogate": "Wsts.SimByteStream", "endpoint": "radioUart", "model_kind": "bytestream",
            "bytestream_role": "ground", "ground_relay": "radioUart"}
    own = {"instance": "Ref.radio", "component": "Radio.RadioDriver", "bytestream_role": "ground",
           "ground_relay": "radio", "action": "substitute with Wsts.SimByteStream; ground link carried to the GDS "
                                               "by ground_relay"}
    socket = {"instance": "Ref.comDriver", "component": "Drv.TcpClient", "bytestream_role": "ground",
              "action": "keep (ground link)"}
    assert ground_links([uart]) == ([], uart)
    assert ground_links([socket, uart]) == (["Ref.comDriver"], uart)

    project = tmp_path / "flight"
    assert minimal_manifest(project, "Ref", {"hardware": [uart]}, tmp_path) == {
        "project": "flight", "deployment": "Ref", "ground_relay": {"endpoint": "radioUart"}}
    assert minimal_manifest(project, "Ref", {"hardware": [own]}, tmp_path)["substitute"] == [
        {"instance": "Ref.radio", "with": "Wsts.SimByteStream"}]
    assert "ground_relay" not in minimal_manifest(project, "Ref", {"hardware": [socket, uart]}, tmp_path), \
        "a socket ground link is kept, and the GDS talks to one"

    for hardware, substitute in (([uart], None), ([own], "Ref.radio")):
        text = starter_manifest(project, {"name": "Ref", "deployment": "Ref", "hardware": hardware}, tmp_path,
                                system=False)
        data = yaml.safe_load(text)
        assert data["ground_relay"] == {"endpoint": hardware[0]["ground_relay"]}
        assert "keep" not in data
        assert "no ground link of its own" not in text
        assert "endpoint: radioUart, kind: bytestream" not in text, "the relay is the device on that endpoint"
        assert [entry["instance"] for entry in data.get("substitute", [])] == ([substitute] if substitute else [])
        assert parse_manifest(data).ground_relay == hardware[0]["ground_relay"]
