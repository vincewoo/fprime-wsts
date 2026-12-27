"""Projects kept inside a simulation project, as git submodules of one repository: its own flight
project, and the projects of another element of its system. What belongs to another element is not
read as part of this one's build."""

import shutil
import subprocess
from pathlib import Path

import pytest

from fprime_wsts import fpp, toolkit
from fprime_wsts.fpp import WstsError
from fprime_wsts.generate import generate
from fprime_wsts.manifest import TOOLKIT_ROOT, load_manifest
from fprime_wsts.system import generate_system, load_system

from mission import SIM, copy_flight, needs_fpp


def write(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_projects_of_other_elements_are_not_read(tmp_path):
    sim = tmp_path / "sim"
    flight = sim / "flight"
    write(flight / "settings.ini", "[fprime]\n")
    # A deployment with settings of its own is still part of its flight project
    write(flight / "Old" / "settings.ini", "[fprime]\n")
    kept = [write(flight / "Old" / "Old.fpp"), write(sim / "Models" / "Model.fpp")]
    write(sim / "wsts.yaml", "project: flight\ndeployment: Old\n")
    write(sim / "Models" / "notes.yaml", "project: something\n")
    other = sim / "elements"
    write(other / "flight" / "settings.ini", "[fprime]\n")
    write(other / "flight" / "Other.fpp")
    write(other / "by-manifest" / "board.yaml", "# a board\nproject: ../flight\ndeployment: Board\n")
    write(other / "by-manifest" / "Board.fpp")
    write(other / "by-system" / "wsts-system.yaml", "system: Two\nelements:\n  a: a.yaml\n")
    write(other / "by-system" / "System.fpp")
    (other / "by-pin" / "lib" / "fprime-wsts").mkdir(parents=True)  # not checked out
    write(other / "by-pin" / "Pin.fpp")
    roots = [flight, sim]
    skip = fpp.other_projects(roots, [sim])
    assert sorted(fpp.find_fpp_files(roots, skip=skip)) == sorted(kept)
    # Only a simulation project is judged: nothing is left out of a flight project
    assert fpp.other_projects([flight], [])(flight / "Old") is False


def test_configuration_of_a_nested_flight_project_is_not_the_simulations(tmp_path):
    override = 'register_fprime_config(CONFIGURATION_OVERRIDES "${CMAKE_CURRENT_LIST_DIR}/AcConstants.fpp")\n'
    sim = tmp_path / "sim"
    write(sim / "config" / "CMakeLists.txt", override)
    write(sim / "flight" / "config" / "CMakeLists.txt", override)
    modules, loose = fpp.find_override_modules([sim], [sim / "flight"])
    assert modules == [sim / "config"] and loose == []


@pytest.fixture
def nested(tmp_path):
    """The example as one simulation project that holds everything: Cdh's flight project in
    `flight`, and Payload's two projects in `elements/payload`"""
    sim = tmp_path / "sim"
    for directory in (sim, sim / "elements" / "payload"):
        shutil.copytree(SIM, directory, ignore=shutil.ignore_patterns("wsts"), dirs_exist_ok=True)
        copy_flight(directory, "flight")
        for manifest in directory.glob("*.yaml"):
            manifest.write_text(manifest.read_text().replace("project: ../mission", "project: flight"))
    (sim / "payload.yaml").unlink()
    system = sim / "wsts-system.yaml"
    text = system.read_text().replace("manifest: payload.yaml", "manifest: elements/payload/payload.yaml")
    system.write_text(text[:text.index("dynamics:")])
    return sim


@needs_fpp
def test_an_element_in_a_nested_project_generates(nested):
    system = nested / "wsts-system.yaml"
    result = generate_system(load_system(system))
    cdh, payload = (nested / "wsts" / "Mission" / name for name in ("cdh", "payload"))
    for file in cdh.rglob("*"):
        assert not file.is_file() or "elements/payload" not in file.read_text(), file
    # The flight project's configuration comes with it, the simulation's after it
    text = (cdh / "CMakeLists.txt").read_text()
    deferred = text[text.index("set(WSTS_DEFERRED_MODULES"):].split("\n)", 1)[0]
    assert "../config" in deferred and "flight/config" not in deferred
    assert "elements/payload/flight" in (payload / "settings.ini").read_text()
    assert [link["name"] for link in result.description["links"]] == ["hub"]
    assert generate_system(load_system(system), check=True).changed == []
    # And as the deployment by itself is, without the other element's projects
    shutil.rmtree(nested / "elements")
    manifest = load_manifest(nested / "cdh.yaml")
    alone = generate(manifest.project_root(), manifest, nested / "wsts" / "Alone" / "cdh").report
    assert alone["config_overrides"] == result.elements["cdh"].report["config_overrides"]


@needs_fpp
def test_a_system_that_failed_to_generate_can_be_generated_again(nested):
    system, cdh = nested / "wsts-system.yaml", nested / "cdh.yaml"
    good = cdh.read_text()
    cdh.write_text(good.replace("project: flight", "project: elsewhere"))
    with pytest.raises(WstsError, match="element 'cdh'"):  # after payload was written
        generate_system(load_system(system))
    cdh.write_text(good)
    generate_system(load_system(system))


def git(directory: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=directory,
                          check=True, capture_output=True, text=True).stdout.strip()


def test_an_element_that_pins_another_toolkit_is_reported(tmp_path, monkeypatch):
    model = tmp_path / "model"
    manifest = write(model / "wsts.yaml", "project: ../flight\ndeployment: D\n")
    git(tmp_path, "init", "--quiet", str(model))
    running, other = "a" * 40, "b" * 40
    monkeypatch.setattr(toolkit, "head", lambda checkout: running if checkout == TOOLKIT_ROOT else other)
    assert toolkit.other_pins({"model": manifest}) == [], "no toolkit pinned"
    # A submodule that is not checked out: the commit the project names
    (model / "lib" / "fprime-wsts").mkdir(parents=True)
    assert toolkit.other_pins({"model": manifest}) == [], "nothing says which commit"
    git(model, "update-index", "--add", "--cacheinfo", f"160000,{running},lib/fprime-wsts")
    assert toolkit.other_pins({"model": manifest}) == []
    git(model, "update-index", "--cacheinfo", f"160000,{other},lib/fprime-wsts")
    (notice,) = toolkit.other_pins({"model": manifest})
    assert "element 'model'" in notice and other[:12] in notice and running[:12] in notice
    # Checked out: the commit that is
    git(model, "update-index", "--cacheinfo", f"160000,{running},lib/fprime-wsts")
    (model / "lib" / "fprime-wsts" / ".git").mkdir()
    assert len(toolkit.other_pins({"model": manifest})) == 1
