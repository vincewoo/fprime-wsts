"""The installed package (`pip install`, not editable): it carries the C++ library, the catalog and
the schemas, knows the commit it was built from, and `init` pins that commit"""

import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from fprime_wsts import drift, fpp, survey, toolkit
from fprime_wsts.manifest import TOOLKIT_ROOT

from mission import MISSION, needs_fpp

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

COMMIT = "0123456789abcdef0123456789abcdef01234567"
SOURCE = ("Wsts", "catalog", "schemas", "python", "library.cmake", "LICENSE", "NOTICE")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture(scope="module")
def site(tmp_path_factory) -> Path:
    """What pip puts in site-packages from one of GitHub's archives of the repository"""
    archive = tmp_path_factory.mktemp("archive")
    ignored = shutil.ignore_patterns("build-*", "__pycache__", "*.egg-info", "build", "dist", "tests")
    for name in SOURCE:
        path = TOOLKIT_ROOT / name
        shutil.copytree(path, archive / name, ignore=ignored) if path.is_dir() else shutil.copy2(path, archive / name)
    (archive / "python" / ".git_archival.txt").write_text(COMMIT + "\n")
    (archive / "Wsts" / "build-fprime-automatic-native").mkdir()
    (archive / "Wsts" / "build-fprime-automatic-native" / "left.fpp").write_text("")
    # With build isolation, as pip does it: F´ pins a `packaging` that setuptools cannot build with
    built = subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "--wheel-dir",
                            str(archive / "out"), str(archive / "python")], capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    (wheel,) = (archive / "out").glob("*.whl")
    directory = tmp_path_factory.mktemp("environment") / "site-packages"
    with zipfile.ZipFile(wheel) as content:
        content.extractall(directory)
    return directory


def installed(site: Path, *args: str, cwd: Path) -> subprocess.CompletedProcess:
    """Run the installed `fprime-wsts args`"""
    env = {k: v for k, v in os.environ.items() if k != toolkit.DELEGATED}
    env.update(PYTHONPATH=str(site), GIT_ALLOW_PROTOCOL="file:https:http:ssh")
    run = f"import sys; sys.path.insert(0, {str(site)!r}); from fprime_wsts.cli import main; sys.exit(main())"
    return subprocess.run([sys.executable, "-c", run, *args], cwd=cwd, env=env, capture_output=True, text=True)


@pytest.fixture
def as_installed(tmp_path, monkeypatch) -> Path:
    """The toolkit module as in an installed package, whose `_toolkit` is a directory of the test's"""
    carried = tmp_path / "site-packages" / "fprime_wsts" / "_toolkit"
    carried.mkdir(parents=True)
    monkeypatch.setattr(toolkit, "CARRIED", carried)
    monkeypatch.setattr(toolkit, "TOOLKIT_ROOT", carried)
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file:https:http:ssh")
    return carried


def built_from(carried: Path, commit: str, url: str, modified: bool = False) -> None:
    (carried / "source.json").write_text(json.dumps({"commit": commit, "url": url, "modified": modified}))


@pytest.fixture
def repository(tmp_path) -> Path:
    """A repository to pin from, whose commit is on its branch"""
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "--quiet")
    git(origin, "commit", "--quiet", "--allow-empty", "-m", "first")
    return origin


def test_the_package_carries_the_toolkit(site):
    carried = site / "fprime_wsts" / "_toolkit"
    for name in ("library.cmake", "LICENSE", "NOTICE", "catalog/wsts-catalog.yaml", "schemas/wsts.schema.json"):
        assert (carried / name).read_bytes() == (TOOLKIT_ROOT / name).read_bytes()
    if (TOOLKIT_ROOT / ".git").exists():
        for name in git(TOOLKIT_ROOT, "ls-files", "Wsts").splitlines():
            assert (carried / name).is_file() or not (TOOLKIT_ROOT / name).exists(), name
    assert not list(carried.rglob("build-*")), "a checkout's build directories stay out"
    assert json.loads((carried / "source.json").read_text()) == {
        "commit": COMMIT, "url": "https://github.com/vincewoo/fprime-wsts.git", "modified": False}


@needs_fpp
def test_an_installed_package_generates_without_a_checkout(site, tmp_path):
    """From a virtual environment inside the flight project too, where nothing of it is the project's"""
    flight = tmp_path / "mission"
    shutil.copytree(MISSION, flight, ignore=shutil.ignore_patterns("build-*"))
    settings = (flight / "settings.ini").read_text()
    lib = os.path.relpath(TOOLKIT_ROOT / "lib", flight)
    (flight / "settings.ini").write_text(settings.replace("../../lib", lib))
    inside = flight / "env" / "site-packages"
    shutil.copytree(site, inside)
    result = installed(inside, "init", str(flight), "--deployment", "Payload", "--no-submodule", cwd=tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "trial generation succeeded" in result.stdout
    sim = tmp_path / "mission-sim"
    result = installed(inside, "generate", str(sim / "wsts.yaml"), cwd=tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    (overlay,) = (sim / "wsts").iterdir()
    assert "env/site-packages/fprime_wsts/_toolkit" in (overlay / "settings.ini").read_text()


def test_a_walk_does_not_read_an_installed_package_inside_a_project(tmp_path):
    carried = tmp_path / "env" / "site-packages" / "fprime_wsts" / "_toolkit"
    (carried / "Wsts" / "Core").mkdir(parents=True)
    (carried / "Wsts" / "Core" / "B.fpp").write_text("module M { }\n")
    (tmp_path / "A.fpp").write_text("module M { }\n")
    assert fpp.find_fpp_files([tmp_path]) == [(tmp_path / "A.fpp").resolve()]
    assert fpp.find_fpp_files([carried / "Wsts"]) == [(carried / "Wsts" / "Core" / "B.fpp").resolve()]


def test_an_installed_package_pins_the_commit_it_was_built_from(tmp_path, as_installed, repository):
    commit = git(repository, "rev-parse", "HEAD")
    git(repository, "commit", "--quiet", "--allow-empty", "-m", "later")
    built_from(as_installed, commit, repository.as_uri())
    # The project's repository may hold the environment the package is in
    git(tmp_path, "init", "--quiet")
    sim = tmp_path / "sim"
    sim.mkdir()
    pinned = toolkit.pin(sim)
    assert pinned["added"] and pinned["commit"] == commit and pinned["warnings"] == []
    assert git(sim / "lib" / "fprime-wsts", "rev-parse", "HEAD") == commit
    assert git(tmp_path, "config", "-f", ".gitmodules", "submodule.sim/lib/fprime-wsts.url") == repository.as_uri()


def test_an_installed_package_says_when_its_commit_is_not_what_others_get(tmp_path, as_installed, repository):
    git(repository, "checkout", "--quiet", "-b", "gone")
    git(repository, "commit", "--quiet", "--allow-empty", "-m", "of a branch that was deleted")
    commit = git(repository, "rev-parse", "HEAD")
    git(repository, "checkout", "--quiet", "-")
    git(repository, "branch", "-D", "gone")
    git(repository, "config", "uploadpack.allowAnySHA1InWant", "true")
    built_from(as_installed, commit, repository.as_uri(), modified=True)
    (tmp_path / "sim").mkdir()
    modified, unreachable = toolkit.pin(tmp_path / "sim")["warnings"]
    assert "not committed" in modified and "is on no branch" in unreachable


@pytest.mark.parametrize("commit, said", [("", "does not say which commit"), (COMMIT, "could not be cloned")])
def test_a_project_is_made_without_the_submodule_when_the_commit_cannot_be_had(tmp_path, as_installed, repository, commit, said):
    built_from(as_installed, commit, repository.as_uri())
    (tmp_path / "sim").mkdir()
    assert said in toolkit.pin(tmp_path / "sim")["skipped"]
    assert not list((tmp_path / "sim").iterdir()), "nothing half made is left"


def test_drift_compares_an_installed_package_in_the_submodules_history(tmp_path, as_installed, repository, monkeypatch):
    from fprime_wsts import manifest

    monkeypatch.setattr(manifest, "TOOLKIT_ROOT", as_installed)
    pinned = git(repository, "rev-parse", "HEAD")
    git(repository, "commit", "--quiet", "--allow-empty", "-m", "later")
    sim = tmp_path / "sim"
    git(tmp_path, "clone", "--quiet", str(repository), str(sim / "lib" / "fprime-wsts"))
    built_from(as_installed, git(repository, "rev-parse", "HEAD"), "")
    git(sim / "lib" / "fprime-wsts", "checkout", "--quiet", pinned)
    state = drift.toolkit_state(sim)
    assert (state["running_is_ahead_by"], state["running_is_behind_by"]) == (1, 0)
    built_from(as_installed, pinned, "")
    assert "of the pinned commit" in drift.toolkit_state(sim)["note"]
    built_from(as_installed, COMMIT, "")
    assert "not in the submodule's history" in drift.toolkit_state(sim)["note"]


def test_the_fprime_extra_has_the_versions_the_framework_pins():
    requirements = (TOOLKIT_ROOT / "lib" / "fprime" / "requirements.txt")
    if not requirements.is_file():
        pytest.skip("needs the lib/fprime submodule")
    pins = dict(re.findall(r"^([\w-]+)==([\w.]+)", requirements.read_text(), re.M))
    project = tomllib.loads((TOOLKIT_ROOT / "python" / "pyproject.toml").read_text())["project"]
    extra = dict(re.match(r"([\w-]+)==([\w.]+)", entry).groups() for entry in project["optional-dependencies"]["fprime"])
    assert extra == {name: pins[name] for name in extra}
    assert survey.framework_pins(TOOLKIT_ROOT / "lib" / "fprime").items() <= extra.items()
