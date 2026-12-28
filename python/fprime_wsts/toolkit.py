"""The toolkit a simulation project builds against: a git submodule of the project.

A simulation project pins fprime-wsts as a submodule at `lib/fprime-wsts` (`fprime-wsts init`
adds it). Everything the generator writes into an overlay then points into the project
(`library_locations`, the shim's include directory, the toolkit's modules), so the generated
output is the same on every machine and builds against the toolkit commit the project names,
wherever fprime-wsts itself is checked out.

The Python half of the toolkit has to match the C++ half it generates for. When the
fprime-wsts that runs is not the one a project pins, the command is run again by the pinned
one (`delegate`), from the same Python environment.

An installed package (`pip install`, not editable) carries the C++ half with it and is no git
checkout. It knows the commit it was built from (`built_from`), and that is the one `pin` adds.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from .fpp import WstsError, is_toolkit_checkout
from .manifest import CARRIED, TOOLKIT_ROOT

#: Where a simulation project keeps its submodule of the toolkit, relative to its root
SUBMODULE = Path("lib") / "fprime-wsts"
#: Set for a command that a pinned toolkit runs on behalf of another (`delegate`)
DELEGATED = "WSTS_PINNED_TOOLKIT"


def pinned(path: Path) -> Optional[Path]:
    """The toolkit pinned by the project that holds `path`: `lib/fprime-wsts` in the nearest
    directory, from `path` up, that has one. None when no directory up from it has one."""
    path = Path(path).resolve()
    start = path if path.is_dir() else path.parent
    for directory in [start, *start.parents]:
        candidate = directory / SUBMODULE
        if candidate.is_dir():
            return candidate
    return None


def built_from() -> Optional[dict]:
    """What an installed package says of its source: `commit` (empty when its build could not tell),
    `url`, and whether the checkout had been `modified`. None when a checkout runs."""
    if TOOLKIT_ROOT != CARRIED:
        return None
    try:
        return json.loads((CARRIED / "source.json").read_text())
    except (OSError, ValueError):
        return {"commit": "", "url": "", "modified": False}


def head(checkout: Path) -> str:
    """The commit a checkout of the toolkit is at, or an installed package was built from. An empty
    string when neither says"""
    source = built_from() if checkout == TOOLKIT_ROOT else None
    if source is not None:
        return source["commit"]
    return _git(["rev-parse", "HEAD"], checkout, check=False) if (checkout / ".git").exists() else ""


def pinned_commit(toolkit: Path) -> str:
    """The commit of a project's submodule of the toolkit: the one checked out, else the one the
    project names. An empty string when neither says."""
    if (toolkit / ".git").exists():
        return head(toolkit)
    project = toolkit.parent.parent
    entry = _git(["ls-files", "--stage", "--", SUBMODULE.as_posix()], project, check=False).split()
    return entry[1] if len(entry) > 1 and entry[0] == "160000" else ""


def other_pins(manifests: Dict[str, Path]) -> List[str]:
    """What to say of elements (name -> manifest) whose own project pins another commit of the
    toolkit than the one that runs. The whole system is built with the one that runs: the other
    is what the element's project was written for and is tested with by itself."""
    running = head(TOOLKIT_ROOT)
    found = []
    for name, manifest in manifests.items():
        toolkit = pinned(manifest)
        if not running or toolkit is None or toolkit.resolve() == TOOLKIT_ROOT:
            continue
        commit = pinned_commit(toolkit)
        if commit and commit != running:
            found.append(f"element '{name}': its simulation project pins fprime-wsts {commit[:12]} ({toolkit}), and this "
                         f"system is generated and built with {running[:12]} ({TOOLKIT_ROOT}). Move both submodules to one "
                         "commit, so that the element is the same here as when it is run by itself.")
    return found


def foreign(path: Path) -> Optional[Path]:
    """The toolkit pinned by the project that holds `path` when it is not the one running"""
    toolkit = pinned(path)
    if toolkit is None or toolkit.resolve() == TOOLKIT_ROOT:
        return None
    if not is_toolkit_checkout(toolkit):
        project = toolkit.parent.parent
        raise WstsError(f"{toolkit} is not checked out: the project at {project} pins fprime-wsts there as a "
                        f"submodule. Check it out with `git -C {project} submodule update --init {SUBMODULE.as_posix()}`")
    return toolkit.resolve()


def require_command(toolkit: Path, command: str) -> None:
    """Say so when the toolkit a project pins is older than a command it is to run"""
    cli = toolkit / "python" / "fprime_wsts" / "cli.py"
    known = cli.read_text() if cli.is_file() else ""
    if "add_parser(" in known and f'"{command}"' not in known:
        raise WstsError(f"the toolkit this project pins, {toolkit} (commit {head(toolkit)[:12]}), has no `{command}` yet. Move "
                        f"it to a newer version (git -C {toolkit} fetch --tags, then git -C {toolkit} checkout <version>), "
                        "generate and build with it, and run this again")


def delegate(toolkit: Path, argv: Sequence[str], replace: bool) -> int:
    """Run `fprime-wsts argv` with the toolkit at `toolkit`, in this Python environment. With
    `replace`, this process becomes that command (signals reach it as they would this one)."""
    if os.environ.get(DELEGATED) == str(toolkit):
        raise WstsError(f"the toolkit at {toolkit} is pinned by this project, but running it ran the one at "
                        f"{TOOLKIT_ROOT} again: a package on this Python's path takes precedence over "
                        f"{toolkit / 'python'}. Install the pinned one: pip install -e {toolkit / 'python'}")
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(toolkit / "python"), *filter(None, [env.get("PYTHONPATH")])])
    env[DELEGATED] = str(toolkit)
    # Not `-m`: that puts the current directory first, where another checkout's package may be
    bootstrap = (f"import sys; sys.path.insert(0, {str(toolkit / 'python')!r}); "
                 "from fprime_wsts.cli import main; sys.exit(main())")
    command = [sys.executable, "-c", bootstrap, *argv]
    print(f"fprime-wsts: using the toolkit this project pins, {toolkit}", file=sys.stderr)
    sys.stderr.flush()
    if replace:
        sys.stdout.flush()
        os.execve(sys.executable, command, env)
    return subprocess.run(command, env=env).returncode


# ----------------------------------------------------------------------
# Pinning (fprime-wsts init)
# ----------------------------------------------------------------------


#: What git says of a repository it may not read. GitHub says "not found" of a private one
REFUSED = re.compile(r"could not read (Username|Password)|Authentication failed|Permission denied \(publickey|"
                     r"Repository not found|repository '.*' not found|Host key verification failed", re.I)
NO_ACCESS = ("\nIf the repository is private, git needs your access to it (and to its submodules): check that `git ls-remote "
             "<url>` works in this shell, with a credential helper (for GitHub, `gh auth setup-git`) or the SSH URL and a "
             "key, then run this again")


def _git(args: List[str], cwd: Path, check: bool = True) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and result.returncode != 0:
        said = (result.stderr or result.stdout).strip()
        raise WstsError(f"git {' '.join(args)} (in {cwd}) failed: {said}" + (NO_ACCESS if REFUSED.search(said) else ""))
    return result.stdout.strip() if result.returncode == 0 else ""


def public_url(url: str) -> str:
    """A remote URL without the credentials it may carry (https://user:token@host/...)"""
    return re.sub(r"^(\w+://)[^/@]+@", r"\1", url)


def add_submodule(project: Path, path: Path, url: str) -> Path:
    """Make the clone at `path`, inside `project`, a git submodule with `url`, and stage it. The
    project becomes a git repository when it is not inside one. Returns the repository's top."""
    inside = _git(["rev-parse", "--show-toplevel"], project, check=False)
    top = Path(inside).resolve() if inside else project
    if not inside:
        _git(["init", "--quiet"], project)
    within = path.relative_to(top).as_posix()
    # An existing repository at the path is added as it is: nothing is cloned again
    _git(["submodule", "add", "--quiet", url, within], top)
    _git(["submodule", "absorbgitdirs", within], top)
    return top


def link_skills(project: Path, warnings: List[str]) -> List[str]:
    """Make the agent skills of the project's toolkit submodule those of the project: a relative link
    in its `.claude/skills` to each, which git keeps. Claude Code started in the project then finds
    them, at the version the project pins. Returns the names linked; what is there already stays."""
    linked = []
    skills = project / ".claude" / "skills"
    try:
        for skill in sorted((project / SUBMODULE / ".claude" / "skills").glob("*/SKILL.md")):
            link = skills / skill.parent.name
            if link.exists() or link.is_symlink():
                continue
            skills.mkdir(parents=True, exist_ok=True)
            link.symlink_to(os.path.relpath(skill.parent, skills), target_is_directory=True)
            linked.append(link.name)
    except OSError as error:  # a file system without links: the project is of use without them
        warnings.append(f"the agent skills are not set up in the project ({error}): start the agent in "
                        f"{project / SUBMODULE} to use them")
    return linked


def pin(project: Path) -> dict:
    """Add the toolkit that runs to the simulation project at `project` as a git submodule at
    `lib/fprime-wsts`, at the commit checked out here. The project becomes a git repository
    when it is not inside one. The clone is taken from this checkout (nothing is downloaded);
    the submodule's URL is this checkout's `origin`. An installed package has no repository to
    clone: the commit it was built from is cloned from where that was. The toolkit's own
    submodules are not checked out: a simulated build uses the flight project's framework.

    Returns what was done: `submodule`, `commit`, `url`, `added`, the agent `skills` linked (`link_skills`), and
    `warnings` about a commit that others cannot fetch; or `skipped` with the reason."""
    project = Path(project).resolve()
    path = project / SUBMODULE
    relative = SUBMODULE.as_posix()
    if path.exists():
        return {"submodule": str(path), "added": False}
    if shutil.which("git") is None:
        return {"skipped": "git is not installed"}
    source = built_from()
    if source is not None:
        return _pin_installed(project, path, source)
    if not (TOOLKIT_ROOT / ".git").exists():
        return {"skipped": f"the toolkit at {TOOLKIT_ROOT} is not a git checkout"}
    url = public_url(_git(["config", "--get", "remote.origin.url"], TOOLKIT_ROOT, check=False))
    if not url:
        return {"skipped": f"the toolkit's checkout at {TOOLKIT_ROOT} has no `origin` remote to name as the "
                           "submodule's URL"}
    commit = _git(["rev-parse", "HEAD"], TOOLKIT_ROOT)
    warnings = []
    if _git(["status", "--porcelain", "--untracked-files=no"], TOOLKIT_ROOT):
        warnings.append(f"the toolkit's checkout has changes that are not committed: the submodule has commit "
                        f"{commit[:12]} without them")
    branches = _git(["branch", "-r"], TOOLKIT_ROOT, check=False)
    # A shallow clone of a release (`git clone --depth 1 --branch v0.1.0`) has its tag and no branches
    released = not branches and _git(["tag", "--points-at", commit], TOOLKIT_ROOT, check=False)
    if not released and not _git(["branch", "-r", "--contains", commit], TOOLKIT_ROOT, check=False):
        warnings.append(f"commit {commit[:12]} of the toolkit is on no branch of a remote: push it, or a clone of "
                        "the simulation project cannot check out its submodule")
    inside = _git(["rev-parse", "--show-toplevel"], project, check=False)
    top = Path(inside).resolve() if inside else None
    if top is not None and (top == TOOLKIT_ROOT or TOOLKIT_ROOT in top.parents or top in TOOLKIT_ROOT.parents):
        return {"skipped": f"the git repository the simulation project is in ({top}) holds the toolkit already"}
    path.parent.mkdir(parents=True, exist_ok=True)
    _git(["clone", "--quiet", "--no-checkout", str(TOOLKIT_ROOT), str(path)], project)
    _git(["checkout", "--quiet", "--detach", commit], path)
    _git(["remote", "set-url", "origin", url], path)
    top = add_submodule(project, path, url)
    return {"submodule": str(path), "path": relative, "commit": commit, "url": url, "added": True,
            "repository": str(top), "skills": link_skills(project, warnings), "warnings": warnings}


def _pin_installed(project: Path, path: Path, source: dict) -> dict:
    """`pin` for an installed package: the commit it was built from, from the repository it is of"""
    commit, url = source["commit"], source["url"]
    if not commit or not url:
        return {"skipped": "the installed fprime-wsts does not say which commit it was built from"}
    made = not path.parent.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        _git(["clone", "--quiet", "--no-checkout", url, str(path)], project)
        if not _git(["rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}"], path, check=False):
            _git(["fetch", "--quiet", "origin", commit], path)
        _git(["checkout", "--quiet", "--detach", commit], path)
    except WstsError as error:
        # The project is of use without it, and `init` has written the manifests by now
        shutil.rmtree(path, ignore_errors=True)
        if made:
            path.parent.rmdir()
        return {"skipped": f"commit {commit[:12]}, which the installed fprime-wsts was built from, could not be "
                           f"cloned from {url}: {error}"}
    warnings = []
    if source["modified"]:
        warnings.append(f"the installed fprime-wsts was built from a checkout with changes that were not committed: "
                        f"the submodule has commit {commit[:12]} without them")
    if not _git(["branch", "-r", "--contains", commit], path, check=False) \
            and not _git(["tag", "--contains", commit], path, check=False):
        warnings.append(f"commit {commit[:12]} of the toolkit is on no branch of {url}: a clone of the simulation "
                        "project may not be able to check out its submodule")
    top = add_submodule(project, path, url)
    return {"submodule": str(path), "path": SUBMODULE.as_posix(), "commit": commit, "url": url, "added": True,
            "repository": str(top), "skills": link_skills(project, warnings), "warnings": warnings}
