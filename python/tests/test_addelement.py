"""`fprime-wsts add-element`: one more computer in a simulation project that is there"""

import json
from pathlib import Path

import pytest
import yaml

from fprime_wsts import addelement, toolkit
from fprime_wsts.addelement import Addition, edit_system, insert_in_block
from fprime_wsts.cli import main
from fprime_wsts.fpp import WstsError
from fprime_wsts.manifest import load_manifest
from fprime_wsts.system import load_system

from mission import MISSION, REPO, copy_flight, copy_sim, needs_fpp
from test_flight import commit, git

SYSTEM = """\
# My system
system: S
ground: a

elements:
    a: a.yaml   # the first
    b:
        manifest: b.yaml
        # what b is for

# About the links
links:
  - {name: hub, a: a.x, b: b.x}

# About what follows
output: out
"""


def added(name="c", **entry):
    return Addition(name, {"manifest": f"{name}.yaml", **entry})


def test_the_system_manifest_keeps_its_text(tmp_path):
    addition = added(ids=[0x100, 0x1FF])
    addition.remarks = ["# a remark"]
    addition.link = {"name": "cHub", "a": "a.y", "b": "c.y"}
    text, by_hand = edit_system(SYSTEM, addition, tmp_path / "s.yaml")
    assert not by_hand
    assert text == SYSTEM.replace("        # what b is for\n", """\
        # what b is for
    c:
      manifest: c.yaml
      ids: [0x00000100, 0x000001FF]
      # a remark
""").replace("b: b.x}\n", "b: b.x}\n  - name: cHub\n    a: a.y\n    b: c.y\n")


@pytest.mark.parametrize("boards, expected", [
    ("[b.x, d.x]", "    b: [b.x, d.x, c.x]"),
    ("[b.x, 'd.x' ]", "    b: [b.x, 'd.x', c.x ]"),
    ("\n      - b.x\n      - d.x   # last", "      - d.x   # last\n      - c.x"),
])
def test_a_board_joins_its_bus(tmp_path, boards, expected):
    text = ("system: S\nelements: \n  a: a.yaml\n  b: b.yaml\n  d: b.yaml\nlinks:\n"
            f"  # d.x is on it\n  - name: bus\n    kind: bus\n    a: a.x\n    b: {boards}\n")
    addition = added()
    addition.bus = ("bus", "c.x")
    text, by_hand = edit_system(text, addition, tmp_path / "s.yaml")
    assert not by_hand and expected in text
    assert yaml.safe_load(text)["links"][0]["b"] == ["b.x", "d.x", "c.x"]


def test_what_cannot_be_placed_is_left_to_the_user(tmp_path):
    flow = "system: S\nelements: {a: a.yaml, b: b.yaml}\nlinks: []\n"
    addition = added()
    addition.link = {"name": "hub", "a": "a.x", "b": "c.x"}
    text, by_hand = edit_system(flow, addition, tmp_path / "s.yaml")
    assert text == flow and len(by_hand) == 2 and "manifest: c.yaml" in by_hand[0] and "b: c.x" in by_hand[1]
    # An empty list, a missing key
    assert insert_in_block("links: []   # none\n", "links", ["  - x"]) == "links:\n  - x\n"
    assert insert_in_block("system: S\n", "links", ["  - x"]) == "system: S\n\nlinks:\n  - x\n"
    assert insert_in_block("links:\n- a\n# next\noutput: o\n", "links", ["  - x"]) == "links:\n- a\n- x\n# next\noutput: o\n"


def test_a_pinned_toolkit_without_the_command_says_so(tmp_path):
    cli = tmp_path / "python" / "fprime_wsts" / "cli.py"
    cli.parent.mkdir(parents=True)
    cli.write_text('commands.add_parser("generate")')
    toolkit.require_command(tmp_path, "generate")
    with pytest.raises(WstsError, match="no `add-element` yet"):
        toolkit.require_command(tmp_path, "add-element")
    toolkit.require_command(REPO, "add-element")


def test_what_is_not_a_simulation_project_is_refused(tmp_path, capsys):
    for prepare, said in ((lambda: None, "not a simulation project"),
                          (lambda: [(tmp_path / f"{n}.yaml").write_text("project: p\ndeployment: D\n") for n in "ab"],
                           "several deployment manifests"),
                          (lambda: [(tmp_path / f"s{n}.yaml").write_text("system: S\nelements: {a: a.yaml}\n") for n in "12"],
                           "several system manifests")):
        prepare()
        assert main(["add-element", str(tmp_path)]) == 2
        assert said in capsys.readouterr().err
    assert main(["add-element", str(tmp_path / "s1.yaml"), str(tmp_path / "none")]) == 2
    assert "neither the URL of a git repository nor a directory" in capsys.readouterr().err


@pytest.fixture(scope="module")
def origin(tmp_path_factory):
    """The example's flight project as a repository with two versions"""
    path = copy_flight(tmp_path_factory.mktemp("origin"), "my-mission")
    git(path, "init", "--quiet", "-b", "main")
    commit(path, "one", "v1.0.0")
    (path / "NOTES").write_text("2")
    commit(path, "two", "v2.0.0")
    return path


@pytest.fixture
def one(tmp_path, origin):
    """A simulation project of one computer, Cdh at v1.0.0"""
    sim = tmp_path / "sim"
    assert main(["init", origin.as_uri(), "--ref", "v1.0.0", "--deployment", "Cdh", "--output", str(sim), "--no-trial",
                 "--no-submodule"]) == 0
    commit(sim, "one computer")
    return sim


@needs_fpp
def test_a_second_computer_makes_a_system(one, capsys):
    before = (one / "wsts.yaml").read_text()
    # The one deployment that is not simulated yet, at the version that is there
    assert main(["add-element", str(one), "--no-trial"]) == 0
    assert "Link hub: cdh.hubDriver to payload.hubDriver" in capsys.readouterr().out
    system = load_system(one / "wsts-system.yaml")
    assert system.ground == "cdh" and [e.manifest.name for e in system.elements] == ["wsts.yaml", "payload.yaml"]
    assert [e.ids for e in system.elements] == [(0, 0x1FFFFFFF), (0x20000000, 0xFFFFFFFF)]
    assert (system.links[0].a, system.links[0].b) == (("cdh", "hubDriver"), ("payload", "hubDriver"))
    assert "project: flight/my-mission\n" in (one / "payload.yaml").read_text()
    assert (one / "wsts.yaml").read_text() == before and [p.name for p in (one / "flight").iterdir()] == ["my-mission"]
    assert main(["generate", str(one / "wsts-system.yaml")]) == 0
    # Everything is simulated: another has to be asked for by name
    assert main(["add-element", str(one)]) == 2
    assert "every deployment of" in capsys.readouterr().err


@needs_fpp
def test_a_computer_at_another_version_gets_its_own_checkout(one, origin, capsys):
    # The repository is known by its URL, however it is written
    assert main(["add-element", str(one), origin.as_uri() + "/", "--ref", "v2.0.0", "--name", "board", "--no-trial", "--json"]) == 0
    printed = capsys.readouterr().out
    done = json.loads(printed[printed.index("{"):])
    assert done["element"] == "board" and done["flight"]["path"] == "flight/my-mission-board" and done["flight"]["version"] == "v2.0.0"
    assert load_system(one / "wsts-system.yaml").name == "MyMission"
    assert load_manifest(one / "board.yaml").project_root() == one / "flight" / "my-mission-board"
    assert git(one, "ls-files", "--stage", "flight/my-mission-board").startswith("160000")
    assert git(one / "flight" / "my-mission", "describe", "--tags") == "v1.0.0"
    assert sorted(p.name for p in (one / "flight").iterdir()) == ["my-mission", "my-mission-board"]


@needs_fpp
def test_nothing_is_left_of_an_addition_that_fails(one, origin, tmp_path, capsys):
    other = tmp_path / "other"
    git(tmp_path, "clone", "--quiet", origin.as_uri(), str(other))
    git(other, "remote", "set-url", "origin", other.as_uri())
    for arguments, said in ((["--ref", "v9"], "'v9' is no tag"),
                            (["--ref", "v2.0.0", "--deployment", "Radio"], "not a deployment of the flight project (Cdh, Payload)"),
                            ([other.as_uri()], "name the new computer's with --deployment"),
                            (["--name", "cdh"], "already an element"),
                            (["--name", "a-b"], "is an identifier")):
        assert main(["add-element", str(one), *arguments]) == 2
        assert said in capsys.readouterr().err
        assert git(one, "status", "--porcelain") == ""
        assert [p.name for p in (one / "flight").iterdir()] == ["my-mission"]


@needs_fpp
def test_a_third_computer_leaves_the_pairing_to_the_user(tmp_path, capsys):
    sim = copy_sim(tmp_path)
    before = (sim / "wsts-system.yaml").read_text()
    multidrop = REPO / "examples" / "multidrop"
    assert main(["add-element", str(sim), str(multidrop), "--deployment", "Board", "--name", "radio", "--no-trial"]) == 0
    printed = capsys.readouterr().out
    assert "the configuration in" in printed and "CommandDispatcherImplCfg.hpp" in printed
    text = (sim / "wsts-system.yaml").read_text()
    new = [line for line in text.splitlines() if line not in before.splitlines()]
    assert [line for line in text.splitlines() if line not in new] == before.splitlines()
    assert "  radio:" in new and any("TODO: link radio" in line for line in new)
    assert any("cdh.SensorLink.uart (" in line for line in new) and not any("hubDriver" in line for line in new)
    assert [link.name for link in load_system(sim / "wsts-system.yaml").links] == ["hub"]
    # Cdh again: its IDs are taken, so the GDS cannot have both
    assert main(["add-element", str(sim), str(MISSION), "--deployment", "Cdh"]) == 0
    assert "does not decode cdh2 (gds: false): its flight IDs are also cdh's" in capsys.readouterr().out
    again = next(e for e in load_system(sim / "wsts-system.yaml").elements if e.name == "cdh2")
    assert again.manifest == sim / "cdh.yaml" and not again.gds and again.bridge not in (None, load_manifest(again.manifest).bridge)


@needs_fpp
def test_another_board_on_a_bus(tmp_path, capsys):
    source, sim = REPO / "examples" / "multidrop-sim", tmp_path / "sim"
    sim.mkdir()
    for name in ("host.yaml", "board.yaml", "wsts-system.yaml"):
        (sim / name).write_text((source / name).read_text().replace("../multidrop", str(REPO / "examples" / "multidrop")))
    assert main(["add-element", str(sim), "--deployment", "Board", "--name", "nodeD"]) == 0
    assert "On the bus pwrbus, with nodeA" in capsys.readouterr().out
    system = load_system(sim / "wsts-system.yaml")
    assert system.links[0].boards[-1] == ("nodeD", "busUart") and not system.element("nodeD").gds
    assert system.element("nodeD").manifest == sim / "board.yaml" and "env: {MULTIDROP: ...}" in (sim / "wsts-system.yaml").read_text()


@needs_fpp
def test_models_of_the_new_computer_are_its_own(tmp_path):
    sim = copy_sim(tmp_path)
    (sim / "Models" / "BusUartModel.hpp").write_text("// another computer's\n")
    done = addelement.add_element(sim, str(REPO / "examples" / "multidrop"), deployment="Board", trial=False, models=True)
    assert done["element"] == "board" and "Models/BoardBusUartModel.hpp" in (sim / "board.yaml").read_text()
    assert (sim / "Models" / "BusUartModel.hpp").read_text() == "// another computer's\n"
    assert "Take the device model" in Path(done["system"]).read_text()
