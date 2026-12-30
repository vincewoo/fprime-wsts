"""Which checks a change runs (`tests/affected.py`): a file is left out of a check only where it is
no input of it, and CI has a job for each check."""

import importlib.util
import re

import pytest

from mission import REPO

spec = importlib.util.spec_from_file_location("affected", REPO / "tests" / "affected.py")
affected = importlib.util.module_from_spec(spec)
spec.loader.exec_module(affected)

EVERYTHING = affected.CHECKS


@pytest.mark.parametrize("file", [
    "Wsts/Core/Bus.cpp", "Wsts/Svc/SimControl/SimControl.fpp", "catalog/wsts-catalog.yaml", "library.cmake",
    "lib/fprime", ".github/workflows/ci.yml", ".github/actions/setup/action.yml", "settings.ini",
    "schemas/wsts.schema.json", "LICENSE", "something/new.txt",
])
def test_what_no_rule_narrows_runs_everything(file):
    assert affected.affected([file]) == EVERYTHING


def test_documentation_runs_nothing():
    assert affected.affected(["docs/design.md", "docs-site/hooks.py", "README.md", "AGENTS.md", "mkdocs.yml"]) == []


def test_tests_run_themselves():
    assert affected.affected(["python/tests/test_manifest.py"]) == ["python"]
    assert affected.affected(["tests/e2e-radio/test_radio.py"]) == ["radio", "release-radio"]
    assert affected.affected(["tests/e2e-ref/test_ref.py"]) == ["release-ref"]
    assert affected.affected(["tests/e2e-zephyr/test_zephyr.py"]) == ["release-zephyr"]
    assert affected.affected(["tests/e2e-samd/test_samd.py"]) == ["release-samd"]
    assert affected.affected(["tests/release/samd-own-drivers.sh", "tests/e2e-samd-own/conftest.py"]) == ["release-samd"]
    assert affected.affected(["tests/release/own-shapes/OwnShapes.fpp"]) == ["python", "release-samd"]
    assert affected.affected(["Wsts/Core/test/ut/BusTest.cpp"]) == ["core", "release-core"]


def test_an_example_runs_what_reads_it():
    checks = affected.affected(["examples/mission/Payload/Top/topology.fpp"])
    assert {"python", "core", "mission", "radio", "release-mission", "release-radio", "release-devel"} == set(checks)
    # The generated reports are compared with what is generated, though they are Markdown
    assert "core" in affected.affected(["examples/mission-sim/wsts/Mission/cdh/wsts-report.md"])


def test_the_toolkit_runs_all_that_generates():
    assert affected.affected(["python/fprime_wsts/generate.py"]) == [c for c in EVERYTHING if c != "release-core"]


def test_checks_of_several_files_add_up():
    assert affected.affected(["docs/design.md", "tests/e2e/test_cdh.py", "python/tests/mission.py"]) == [
        "python", "mission", "release-devel", "release-mission"]


def test_every_check_is_a_job_of_ci():
    """A check that no job asks for would be left out of CI in silence"""
    text = (REPO / ".github" / "workflows" / "ci.yml").read_text()
    asked = set(re.findall(r"contains\(fromJSON\(needs\.changes\.outputs\.checks\), '([\w-]+)'\)", text))
    assert asked == {"python", "core", "package", "release-core", "release-ref", "release-devel", "release-zephyr", "release-samd"}
    everything = affected.matrix(EVERYTHING), affected.matrix(EVERYTHING, "release-")
    for jobs, prefix in zip(everything, ("", "release-")):
        assert {prefix + job["system"] for job in jobs} | asked >= {c for c in EVERYTHING if c.startswith(prefix or "m")}
    assert "fromJSON(needs.changes.outputs.e2e)" in text and "fromJSON(needs.changes.outputs.release)" in text
    assert affected.matrix(["python", "release-mission"]) == []
    assert [job["id"] for job in affected.matrix(["release-mission"], "release-")] == ["mission-1", "mission-2"]


def test_what_the_checks_name_is_there():
    for e2e in affected.E2E.values():
        assert (REPO / e2e["manifest"]).is_file() and (REPO / e2e["directory"]).is_dir() and (REPO / e2e["tests"]).is_dir()
