"""The flight software a simulation project is of: which version of it, and from where.

A simulation project keeps its flight project as a git submodule at `flight/<name>`, at the tag
or commit it simulates (`fprime-wsts init <repository> --ref v1.2.0`). One commit of the
simulation project then names the flight software, the toolkit and the manifests that go
together, and one clone has all of it.

Active development uses another checkout instead: `fprime-wsts flight --sandbox DIR` has every
command read the flight project there, on this machine only. That is recorded in
`.wsts-local.json`, which is not checked in, and the manifests stay as they are.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .fpp import WstsError, check_framework_release, read_settings
from .manifest import LOCAL_FILE, TOOLKIT_ROOT, sandboxes
from .toolkit import _git, add_submodule, public_url

#: Where a simulation project keeps its flight projects, relative to its root
DIRECTORY = "flight"


# ----------------------------------------------------------------------
# A new simulation project of a repository (fprime-wsts init)
# ----------------------------------------------------------------------


def is_repository_url(text: str) -> bool:
    """Whether `init` was given a repository to clone, not a directory: a URL, or git's
    `host:path` when nothing on this machine has that name"""
    if re.match(r"^[a-zA-Z][\w+.-]*://", text):
        return True
    return re.match(r"^[^/\\:]+:[^\\]", text) is not None and not Path(text).exists()


def repository_name(url: str) -> str:
    name = re.split(r"[/:]", url.rstrip("/"))[-1]
    name = name[:-len(".git")] if name.endswith(".git") else name
    if not re.fullmatch(r"\w[\w.-]*", name):
        raise WstsError(f"no project name in '{public_url(url)}': give the URL of a git repository")
    return name


def default_target(name: str) -> Path:
    """`<name>-sim` in the current directory; beside the toolkit when that is where one is"""
    here = Path.cwd().resolve()
    if here == TOOLKIT_ROOT or TOOLKIT_ROOT in here.parents:
        here = TOOLKIT_ROOT.parent
    return here / f"{name}-sim"


def resolve_ref(checkout: Path, ref: str) -> str:
    """The commit of a tag, a branch of the remote or a commit. A tag comes first."""
    for candidate in (f"refs/tags/{ref}", f"refs/remotes/origin/{ref}", ref):
        commit = _git(["rev-parse", "--verify", "--quiet", "--end-of-options", f"{candidate}^{{commit}}"], checkout,
                      check=False)
        if commit:
            return commit
    tags = _git(["tag", "--sort=-creatordate"], checkout, check=False).splitlines()
    raise WstsError(f"'{ref}' is no tag, branch or commit of the flight project"
                    + (f". Its newest tags: {', '.join(tags[:8])}" if tags else ", which has no tags"))


def describe(checkout: Path) -> str:
    """The tag a checkout is at, or how far past one, or its commit"""
    return _git(["describe", "--tags", "--always"], checkout, check=False) or "unknown"


def check_out(checkout: Path, ref: str) -> None:
    """Put a flight checkout, and its own submodules (the framework, libraries), at a version"""
    _git(["checkout", "--quiet", "--detach", resolve_ref(checkout, ref)], checkout)
    _git(["submodule", "--quiet", "sync", "--recursive"], checkout)
    _git(["submodule", "--quiet", "update", "--init", "--recursive"], checkout)


class Clone:
    """The flight project of a new simulation project: cloned to `<target>/flight/<name>`, then
    registered as a submodule once the project turned out to be one that can be simulated"""

    def __init__(self, source: str, ref: Optional[str], target: Optional[Path]):
        if shutil.which("git") is None:
            raise WstsError("git is not installed: it is needed to clone the flight project")
        if is_repository_url(source):
            self.url = source
        else:
            directory = Path(source).resolve()
            top = _git(["rev-parse", "--show-toplevel"], directory, check=False) if directory.is_dir() else ""
            if not top:
                raise WstsError(f"--ref picks a version of a git repository, and {directory} is not in one")
            if Path(top).resolve() != directory:
                raise WstsError(f"--ref clones a whole repository: give its top, {top}, or its URL")
            source = top
            self.url = _git(["config", "--get", "remote.origin.url"], directory, check=False)
            if not self.url:
                raise WstsError(f"{directory} has no `origin` remote to name as the submodule's URL: add one, or give "
                                "the repository's URL")
        self.source = source
        self.name = repository_name(self.url)
        self.target = Path(target).resolve() if target else default_target(self.name)
        self.path = self.target / DIRECTORY / self.name
        if self.target == TOOLKIT_ROOT or TOOLKIT_ROOT in self.target.parents:
            raise WstsError(f"{self.target} is inside the fprime-wsts checkout: choose another directory with --output")
        if self.path.exists():
            raise WstsError(f"{self.path} exists already. To change the version it is at: "
                            f"fprime-wsts flight {self.target} --ref <tag>")
        if self.target.is_dir() and any([*self.target.glob("*.yaml"), *self.target.glob("*.yml")]):
            raise WstsError(f"{self.target} has manifests already: choose another directory with --output")
        self.made_target = not self.target.exists()
        self.ref = ref
        self.how = "as asked"

    def fetch(self) -> Path:
        """Clone and check out. The F´ project root: the repository, or the one project in it."""
        from .survey import discover

        print(f"init: cloning {public_url(self.url)} with its submodules", file=sys.stderr)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _git(["clone", "--quiet", "--no-checkout", "--", self.source, str(self.path)], self.target)
        if self.source != self.url:
            _git(["remote", "set-url", "origin", self.url], self.path)
        if self.ref is None:
            self.ref = _git(["describe", "--tags", "--abbrev=0"], self.path, check=False)
            self.how = "the latest tag; --ref picks another"
            if not self.ref:
                self.ref = "HEAD"
                self.how = "the default branch: the repository has no tags; --ref picks another version"
        check_out(self.path, self.ref)
        if self.url != public_url(self.url):
            _git(["remote", "set-url", "origin", public_url(self.url)], self.path)
        roots = discover([self.path]).projects
        if self.path in roots:
            return self.path
        if len(roots) == 1:
            return roots[0]
        if not roots:
            raise WstsError(f"{public_url(self.url)} at {describe(self.path)} is not an F Prime project (no settings.ini "
                            "with an [fprime] section)")
        raise WstsError(f"{public_url(self.url)} holds several F Prime projects ("
                        + ", ".join(str(r.relative_to(self.path)) for r in roots)
                        + "): clone it, and run `fprime-wsts init` on the directory of one")

    def register(self) -> dict:
        """Make the clone a submodule of the simulation project"""
        url = public_url(self.url)
        add_submodule(self.target, self.path, url)
        found = {"submodule": str(self.path), "path": self.path.relative_to(self.target).as_posix(), "url": url,
                 "version": describe(self.path), "commit": _git(["rev-parse", "HEAD"], self.path), "how": self.how,
                 "warnings": []}
        if self.source != self.url and not _git(["ls-remote", "origin"], self.path, check=False):
            found["warnings"].append(f"{url} did not answer: a clone of the simulation project gets the flight project "
                                     "from there")
        return found

    def discard(self) -> None:
        """Take back what `fetch` wrote"""
        shutil.rmtree(self.target if self.made_target else self.path, ignore_errors=True)
        if not self.made_target and self.path.parent.is_dir() and not any(self.path.parent.iterdir()):
            self.path.parent.rmdir()


# ----------------------------------------------------------------------
# The version of an existing one (fprime-wsts flight)
# ----------------------------------------------------------------------


def simulation_root(path: Path) -> Path:
    """The simulation project a directory (or a manifest, or a generated directory) is in"""
    path = Path(path).resolve()
    for directory in [path, *path.parents]:
        if directory.is_dir() and flight_projects(directory):
            return directory
    raise WstsError(f"{path} is not in a simulation project: no manifest there or above it names a flight project "
                    "(`project:`)")


def flight_projects(sim: Path) -> Dict[str, Path]:
    """The flight projects the manifests of a simulation project name: `project:` as written, and
    where that is"""
    found: Dict[str, Path] = {}
    for file in sorted([*sim.glob("*.yaml"), *sim.glob("*.yml")]):
        text = file.read_text(errors="replace")
        project = re.search(r"^project[ \t]*:[ \t]*(?:\"([^\"]+)\"|'([^']+)'|([^\s#][^#\n]*))", text, re.M)
        if project and re.search(r"^deployment[ \t]*:", text, re.M):
            name = next(group for group in project.groups() if group).strip()
            path = (sim / name).resolve()
            if path not in found.values():
                found[name] = path
    return found


def submodule_of(sim: Path, project: Path) -> Optional[Path]:
    """The checkout a flight project is in when it is a submodule kept in the simulation project"""
    if sim not in project.parents or not project.is_dir():
        return None
    top = _git(["rev-parse", "--show-toplevel"], project, check=False)
    checkout = Path(top).resolve() if top else None
    return checkout if checkout is not None and sim in checkout.parents else None


def notice(target: Path) -> Optional[str]:
    """What to say before a command on a simulation project that reads its flight software from a
    sandbox: the result is not of the version the project names"""
    target = Path(target).resolve()
    for directory in [target, *target.parents]:
        if (directory / LOCAL_FILE).is_file():
            used = sandboxes(directory)
            if used:
                places = ", ".join(f"{sandbox} (for {os.path.relpath(pinned, directory)})"
                                   for pinned, sandbox in used.items())
                return f"flight software from the sandbox {places}; `fprime-wsts flight {directory} --pinned` goes back"
    return None


def _write_sandboxes(sim: Path, used: Dict[Path, Path]) -> None:
    file = sim / LOCAL_FILE
    if not used:
        file.unlink(missing_ok=True)
        return
    content = {"sandbox": {os.path.relpath(pinned, sim): str(sandbox) for pinned, sandbox in used.items()}}
    file.write_text(json.dumps(content, indent=2) + "\n")
    # It names a directory of this machine
    ignore = sim / ".gitignore"
    text = ignore.read_text() if ignore.is_file() else ""
    if f"/{LOCAL_FILE}" not in text.splitlines():
        ignore.write_text(text + ("\n" if text and not text.endswith("\n") else "")
                          + f"# Where this machine has the flight software (fprime-wsts flight --sandbox)\n/{LOCAL_FILE}\n")


def _choose(sim: Path, projects: Dict[str, Path], wanted: Optional[str]) -> Tuple[str, Path]:
    if wanted is None and len(projects) == 1:
        return next(iter(projects.items()))
    matches = [(name, path) for name, path in projects.items() if wanted in (name, path.name)]
    if len(matches) == 1:
        return matches[0]
    raise WstsError(f"{sim} simulates {len(projects)} flight project(s): name one with --project: {', '.join(projects)}")


def set_version(sim: Path, name: str, project: Path, ref: str) -> str:
    checkout = submodule_of(sim, project)
    if checkout is None:
        raise WstsError(f"{name} is not a submodule checked out in {sim}, so its version is not this project's to change. "
                        "If it is one, check it out with `git submodule update --init --recursive`; if it is a checkout "
                        "elsewhere, change its version there")
    if _git(["status", "--porcelain", "--untracked-files=no"], checkout):
        raise WstsError(f"{checkout} has changes that are not committed: commit or discard them first. To simulate "
                        "software you are changing, use --sandbox with a checkout of your own")
    fetched = _git(["remote"], checkout, check=False)
    if fetched:
        try:
            _git(["fetch", "--quiet", "--tags", "origin"], checkout)
        except WstsError as error:
            print(f"fprime-wsts: warning: {error}; using what was fetched before", file=sys.stderr)
    check_out(checkout, ref)
    return describe(checkout)


def flight_cli(args) -> int:
    """`fprime-wsts flight [SIM] [--ref REF | --sandbox DIR | --pinned] [--project NAME]`"""
    from .survey import is_fprime_settings

    sim = simulation_root(Path(args.directory))
    projects = flight_projects(sim)
    used = sandboxes(sim)
    change = args.ref or args.sandbox or args.pinned
    if change:
        if args.pinned and args.project is None:
            used = {}
        else:
            name, project = _choose(sim, projects, args.project)
            used.pop(project, None)
            if args.ref:
                set_version(sim, name, project, args.ref)
            elif args.sandbox:
                sandbox = Path(args.sandbox).resolve()
                if not (sandbox / "settings.ini").is_file() or not is_fprime_settings(sandbox / "settings.ini"):
                    raise WstsError(f"{sandbox} is not an F Prime project root (no settings.ini with an [fprime] section)")
                if sandbox != project:
                    used[project] = sandbox
        _write_sandboxes(sim, used)
    states = []
    for name, project in projects.items():
        checkout = submodule_of(sim, project)
        sandbox = used.get(project)
        states.append({"project": name, "path": str(project), "submodule": checkout is not None,
                       "version": describe(checkout or project) if project.is_dir() else None,
                       "sandbox": str(sandbox) if sandbox else None,
                       "sandbox_version": describe(sandbox) if sandbox else None})
    if args.json:
        print(json.dumps({"simulation_project": str(sim), "flight": states}, indent=2))
        return 0
    for state in states:
        where = "submodule" if state["submodule"] else "a checkout outside this project"
        pinned = f"{state['version']} ({where})" if state["version"] else "not checked out: git submodule update --init --recursive"
        print(f"{state['project']}: {pinned}")
        if state["sandbox"]:
            print(f"  in use instead, on this machine: {state['sandbox']} ({state['sandbox_version']})")
    for name, project in projects.items():
        in_use = used.get(project, project)
        try:
            release = check_framework_release(read_settings(in_use).framework_path)
        except (WstsError, OSError):  # not checked out, which is said above
            continue
        if release:
            print(f"warning: {release}")
    if change:
        print("Next: fprime-wsts build <manifest>     # generate and build with it")
        if args.ref:
            print(f"      git -C {sim} add -u && git -C {sim} commit     # once it runs: the project now names this version")
    return 0
