"""Flight software as a submodule of a simulation project, at a tag, or read from a sandbox:
`fprime-wsts init <repository> --ref`, `fprime-wsts flight`"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from fprime_wsts import flight, toolkit
from fprime_wsts.cli import main
from fprime_wsts.fpp import WstsError
from fprime_wsts.manifest import load_manifest

from mission import copy_flight, needs_fpp


def git(directory: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=directory,
                          check=True, capture_output=True, text=True).stdout.strip()


def commit(directory: Path, message: str, tag: str = "") -> str:
    git(directory, "add", "-A")
    git(directory, "commit", "--quiet", "--allow-empty", "-m", message)
    if tag:
        git(directory, "tag", tag)
    return git(directory, "rev-parse", "HEAD")


@pytest.fixture
def repository(tmp_path):
    """A flight project's repository, with two versions: enough of one for all but the survey"""
    origin = tmp_path / "origin" / "my-mission"
    origin.mkdir(parents=True)
    git(origin, "init", "--quiet", "-b", "main")
    (origin / "settings.ini").write_text("[fprime]\nframework_path: ./lib/fprime\n")
    (origin / "version.txt").write_text("1")
    commit(origin, "one", "v1.0.0")
    (origin / "version.txt").write_text("2")
    commit(origin, "two", "v2.0.0")
    (origin / "version.txt").write_text("3")
    commit(origin, "not released")
    return origin


@pytest.fixture
def project(tmp_path, repository):
    """A simulation project with the flight project as its submodule, at v1.0.0"""
    sim = tmp_path / "sim"
    clone = flight.Clone(repository.as_uri(), "v1.0.0", sim)
    clone.fetch()
    (sim / "wsts.yaml").write_text("project: flight/my-mission   # the flight project\ndeployment: D\n")
    clone.register()
    commit(sim, "simulation")
    return sim


def version(directory: Path) -> str:
    return (directory / "version.txt").read_text()


def test_a_repository_is_told_from_a_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "odd:name").mkdir()
    for text in ("https://example.com/a/my-mission.git", "ssh://git@example.com/a/my-mission", "file:///a/my-mission",
                 "git@example.com:a/my-mission.git"):
        assert flight.is_repository_url(text) and flight.repository_name(text) == "my-mission"
    for text in ("../my-mission", "my-mission", "/a/my-mission", "odd:name"):
        assert not flight.is_repository_url(text)


def test_the_latest_tag_is_the_default(tmp_path, repository):
    clone = flight.Clone(repository.as_uri(), None, tmp_path / "sim")
    assert version(clone.fetch()) == "2", "not the commits after the last release"
    found = clone.register()
    assert found["version"] == "v2.0.0" and "latest tag" in found["how"] and found["path"] == "flight/my-mission"
    assert git(tmp_path / "sim", "config", "-f", ".gitmodules", "submodule.flight/my-mission.url") == repository.as_uri()
    assert git(tmp_path / "sim", "ls-files", "--stage", "flight/my-mission").split()[:2] == ["160000", found["commit"]]


def test_a_repository_without_tags_is_taken_at_its_default_branch(tmp_path, repository):
    git(repository, "tag", "-d", "v1.0.0", "v2.0.0")
    clone = flight.Clone(repository.as_uri(), None, tmp_path / "sim")
    assert version(clone.fetch()) == "3" and "no tags" in clone.how


def test_a_checkout_with_ref_is_cloned_under_its_origins_url(tmp_path, repository):
    checkout = tmp_path / "work" / "checkout"
    checkout.parent.mkdir()
    git(tmp_path, "clone", "--quiet", repository.as_uri(), str(checkout))
    clone = flight.Clone(str(checkout), "main", tmp_path / "sim")
    assert clone.path.name == "my-mission" and version(clone.fetch()) == "3"
    assert clone.register()["url"] == repository.as_uri()
    git(checkout, "remote", "remove", "origin")
    with pytest.raises(WstsError, match="no `origin` remote"):
        flight.Clone(str(checkout), "main", tmp_path / "sim2")


def test_init_leaves_nothing_behind_when_it_fails(tmp_path, repository, capsys):
    target = tmp_path / "sim"
    assert main(["init", repository.as_uri(), "--ref", "v9", "--output", str(target)]) == 2
    error = capsys.readouterr().err
    assert "'v9' is no tag, branch or commit" in error and "v2.0.0" in error and not target.exists()
    # Not something that can be simulated: no framework, no deployment. A directory that was there stays
    target.mkdir()
    (target / "README.md").write_text("mine")
    assert main(["init", repository.as_uri(), "--output", str(target)]) == 2
    assert [p.name for p in target.iterdir()] == ["README.md"]


def test_the_version_is_changed_and_the_sandbox_is_not_checked_in(tmp_path, repository, project, capsys):
    manifest = lambda: load_manifest(project / "wsts.yaml").project_root()  # noqa: E731
    pinned = project / "flight" / "my-mission"
    assert manifest() == pinned and version(pinned) == "1"
    # A version released since the clone
    commit(repository, "three", "v3.0.0")
    assert main(["flight", str(project), "--ref", "v3.0.0"]) == 0
    assert "flight/my-mission: v3.0.0 (submodule)" in capsys.readouterr().out and version(pinned) == "3"
    assert git(project, "status", "--porcelain") == "M flight/my-mission"
    # A checkout being worked in, for every command, without a change to the project
    commit(project, "v3.0.0")
    sandbox = tmp_path / "my-mission"
    git(tmp_path, "clone", "--quiet", repository.as_uri(), str(sandbox))
    (sandbox / "version.txt").write_text("4, not committed")
    assert main(["flight", str(project), "--sandbox", str(sandbox)]) == 0
    assert str(sandbox) in capsys.readouterr().out and manifest() == sandbox
    assert git(project, "status", "--porcelain") == "?? .gitignore", "which it had none of"
    assert str(sandbox) in flight.notice(project / "wsts" / "D")
    assert main(["flight", str(project), "--json"]) == 0
    (state,) = json.loads(capsys.readouterr().out)["flight"]
    assert state["version"] == "v3.0.0" and state["sandbox"] == str(sandbox) and state["submodule"]
    assert main(["flight", str(project), "--pinned"]) == 0
    assert manifest() == pinned and flight.notice(project) is None
    assert version(sandbox) == "4, not committed"


def test_a_version_is_not_changed_over_someones_work(tmp_path, repository, project, capsys):
    pinned = project / "flight" / "my-mission"
    (pinned / "version.txt").write_text("edited")
    assert main(["flight", str(project), "--ref", "v2.0.0"]) == 2
    assert "not committed" in capsys.readouterr().err and version(pinned) == "edited"
    # Nor in a checkout that is not the project's
    (project / "wsts.yaml").write_text(f"project: {repository}\ndeployment: D\n")
    assert main(["flight", str(project), "--ref", "v2.0.0"]) == 2
    assert "is not a submodule" in capsys.readouterr().err and version(repository) == "3"
    assert main(["flight", str(project), "--sandbox", str(tmp_path)]) == 2
    assert "is not an F Prime project root" in capsys.readouterr().err


def test_one_of_several_flight_projects_is_named(tmp_path, project, repository, capsys):
    (project / "other.yaml").write_text("project: '../origin/my-mission'\ndeployment: E\n")
    assert main(["flight", str(project), "--sandbox", str(repository)]) == 2
    assert "name one with --project" in capsys.readouterr().err
    assert main(["flight", str(project), "--project", "flight/my-mission", "--sandbox", str(repository)]) == 0
    assert load_manifest(project / "wsts.yaml").project_root() == repository


def test_a_submodule_that_is_not_checked_out_is_said_so(project, capsys):
    shutil.rmtree(project / "flight" / "my-mission")
    (project / "flight" / "my-mission").mkdir()
    assert main(["generate", str(project / "wsts.yaml")]) == 2
    assert "git submodule update --init --recursive" in capsys.readouterr().err


def test_a_framework_the_toolkit_is_not_built_for_is_said_so(repository, project, capsys):
    (repository / "lib" / "fprime").mkdir(parents=True)
    pins = repository / "lib" / "fprime" / "requirements.txt"
    for tools, tag, said in (("4.0.1", "v2", "may not compile"), ("4.1.0", "v3", None),
                             ("4.4.1", "v4", None), ("4.5.0", "v5", "not been tested")):
        pins.write_text(f"fprime-fpp==3.0.0\nfprime-tools=={tools}\n")
        commit(repository, tools, tag)
        assert main(["flight", str(project), "--ref", tag]) == 0
        printed = capsys.readouterr().out
        assert (said in printed) if said else ("warning" not in printed)


@needs_fpp
def test_init_of_a_repository_writes_a_project_that_generates(tmp_path, capsys):
    origin = copy_flight(tmp_path, "my-mission")
    git(origin, "init", "--quiet")
    commit(origin, "release", "v1.0.0")
    sim = tmp_path / "sim"
    assert main(["init", origin.as_uri(), "--ref", "v1.0.0", "--output", str(sim), "--deployment", "Payload",
                 "--no-trial"]) == 0
    printed = capsys.readouterr().out
    assert "at v1.0.0" in printed and "--sandbox" in printed
    assert "project: flight/my-mission\n" in (sim / "wsts.yaml").read_text()
    commit(sim, "simulation")
    assert {"wsts.yaml", ".gitignore", "flight/my-mission", "lib/fprime-wsts"} <= set(git(sim, "ls-files").split())
    manifest = load_manifest(sim / "wsts.yaml")
    from fprime_wsts.generate import generate
    generate(manifest.project_root(), manifest)
    assert "flight/my-mission" in (sim / "wsts" / "Payload" / "settings.ini").read_text()
    assert git(sim / "flight" / "my-mission", "status", "--porcelain") == "", "the flight project is only read"


@pytest.fixture
def system(project):
    """A system whose two computers are simulated from one checkout"""
    (project / "wsts.yaml").unlink()
    for name in ("cdh", "payload"):
        (project / f"{name}.yaml").write_text(f"project: flight/my-mission   # {name}\ndeployment: {name.title()}\n")
    (project / "wsts-system.yaml").write_text("system: S\nelements:\n  cdh: cdh.yaml\n  board:\n    manifest: payload.yaml\n")
    commit(project, "system")
    return project


def test_a_computer_gets_a_version_of_its_own(system, repository, capsys):
    shared, own = system / "flight" / "my-mission", system / "flight" / "my-mission-board"
    commit(repository, "three", "v3.0.0")
    assert main(["flight", str(system), "--element", "board", "--ref", "v3.0.0"]) == 0
    printed = capsys.readouterr().out
    assert "flight/my-mission: v1.0.0 (submodule) for cdh" in printed
    assert "flight/my-mission-board: v3.0.0 (submodule) for board" in printed
    assert version(shared) == "1" and version(own) == "3"
    assert (system / "payload.yaml").read_text() == "project: flight/my-mission-board   # payload\ndeployment: Payload\n"
    assert load_manifest(system / "cdh.yaml").project_root() == shared
    assert git(system, "config", "-f", ".gitmodules", "submodule.flight/my-mission-board.url") == repository.as_uri()
    # Alone in its checkout, it is moved where it is; so is the one left in the first
    assert main(["flight", str(system), "--element", "board", "--ref", "v2.0.0"]) == 0
    assert main(["flight", str(system), "--element", "cdh", "--ref", "v3.0.0"]) == 0
    assert version(shared) == "3" and version(own) == "2"
    assert sorted(p.name for p in (system / "flight").iterdir()) == ["my-mission", "my-mission-board"]


def test_a_computer_that_cannot_have_its_own_version_is_left_as_it_was(system, repository, capsys):
    before = (system / "payload.yaml").read_text()
    for arguments, said in ((["--element", "board", "--ref", "v9"], "'v9' is no tag"),
                            (["--element", "radio", "--ref", "v2.0.0"], "elements: cdh, board"),
                            (["--element", "board", "--sandbox", str(repository)], "same checkout as cdh"),
                            (["--element", "board"], "--element goes with")):
        assert main(["flight", str(system), *arguments]) == 2
        assert said in capsys.readouterr().err
    (system / "wsts-system.yaml").write_text("system: S\nelements: {a: payload.yaml, b: payload.yaml}\n")
    assert main(["flight", str(system), "--element", "a", "--ref", "v2.0.0"]) == 2
    assert "same manifest as b" in capsys.readouterr().err
    assert (system / "payload.yaml").read_text() == before and not (system / "flight" / "my-mission-a").exists()
    assert not (system / "flight" / "my-mission-board").exists()


def test_init_of_several_wants_a_version_for_each(tmp_path, repository, capsys):
    url, sim = repository.as_uri(), str(tmp_path / "sim")
    for arguments, said in (([url, "file:///b", "--ref", "v1.0.0", "--output", sim], "one --ref for each"),
                            ([url, url, "--output", sim], "--element NAME"),
                            ([url, "file:///b"], "with --output"),
                            ([url, "file:///b/my-mission.git", "--output", sim], "two of the repositories are called my-mission")):
        assert main(["init", *arguments]) == 2
        assert said in capsys.readouterr().err
    # The second fails after the first was cloned: nothing stays
    assert main(["init", url, "file:///b", "--output", sim]) == 2
    assert not (tmp_path / "sim").exists()


@needs_fpp
def test_init_of_several_repositories_joins_them_in_a_system(tmp_path, capsys):
    sources = []
    for name, other, tag in (("cdh-fsw", "Payload", "v1.2.0"), ("payload-fsw", "Cdh", "v3.1.0")):
        origin = copy_flight(tmp_path, name)
        shutil.rmtree(origin / other)
        root = origin / "CMakeLists.txt"
        root.write_text("".join(line for line in root.read_text().splitlines(True) if f"/{other}\"" not in line))
        git(origin, "init", "--quiet")
        commit(origin, "release", tag)
        sources.append(origin.as_uri())
    sim = tmp_path / "sim"
    assert main(["init", *sources, "--ref", "v1.2.0", "--ref", "v3.1.0", "--output", str(sim), "--no-trial",
                 "--no-submodule"]) == 0
    printed = capsys.readouterr().out
    assert "cdh-fsw at v1.2.0" in printed and "payload-fsw at v3.1.0" in printed
    assert "project: flight/cdh-fsw\n" in (sim / "cdh.yaml").read_text()
    assert "project: flight/payload-fsw\n" in (sim / "payload.yaml").read_text()
    joined = (sim / "wsts-system.yaml").read_text()
    assert "ground: cdh " in joined and "a: cdh.hubDriver\n    b: payload.hubDriver" in joined
    assert main(["flight", str(sim)]) == 0
    assert "flight/payload-fsw: v3.1.0 (submodule) for payload" in capsys.readouterr().out


def test_elements_of_the_same_deployment_name_take_their_projects():
    from fprime_wsts.survey import system_hints
    deployment = lambda: {"name": "Main", "topology": "T", "hardware": [  # noqa: E731
        {"bytestream_role": "hub", "instance": "Main.hub", "component": "Drv.TcpClient"}]}
    projects = [{"root": "/a/cdh-fsw", "deployments": [deployment()]}, {"root": "/a/payload-fsw", "deployments": [deployment()]}]
    assert [end["element"] for end in system_hints(projects)["hub_link_ends"]] == ["cdhfsw", "payloadfsw"]
    assert projects[1]["deployments"][0]["element"] == "payloadfsw"


def test_a_repository_git_may_not_read_says_how_to_give_it_access(tmp_path, monkeypatch, capsys):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    class Refuses(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="private"')
            self.end_headers()

        def log_message(self, *args):
            pass

    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    server = HTTPServer(("127.0.0.1", 0), Refuses)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/org/private-fsw.git"
        assert main(["init", url, "--output", str(tmp_path / "sim")]) == 2
    finally:
        server.shutdown()
        server.server_close()
    assert "If the repository is private" in capsys.readouterr().err and not (tmp_path / "sim").exists()
