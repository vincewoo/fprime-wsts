"""Loading an F Prime project's FPP model.

The model is obtained from the FPP tools themselves (fpp-locate-defs, fpp-depend,
fpp-to-json, or FPP's Python package from FPP 4 on: fpp_native.py) rather than from a
build of the project. That makes the analysis independent of the platform the project
targets: a VxWorks deployment can be analysed on a Linux host that could never configure
its build.
"""

from __future__ import annotations

import configparser
import fnmatch
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple


class WstsError(Exception):
    """A problem the user can act on; reported without a traceback."""


class MissingFlightName(WstsError):
    """A manifest entry depends on a flight name the topology lacks: an instance, or an endpoint
    that only exists through one. `generate` drops the entry (and what depends on it) and warns,
    unless it is strict: then this is the error it always was, with the same message."""

    def __init__(self, message: str, key: str, entry: object, name: str, missing: str):
        super().__init__(message)
        self.key = key  # the manifest key of the entry: models, devices, simulators.connections, links
        self.entry = entry  # the parsed entry itself, dropped by identity
        self.name = name  # what the entry is called, for the report
        self.missing = missing  # the flight name that is not there


# Directories that hold FPP which is not part of a flight build
EXCLUDED_DIR_NAMES = {
    ".git",
    "test",
    "tests",
    "docs",
    "FppTestProject",
    "TestDeploymentsProject",
    "googletest",
    "__pycache__",
    "node_modules",
}
EXCLUDED_DIR_PREFIXES = ("build-", "fprime-venv", ".venv", "venv")
GENERATED_MARKER = ".wsts-generated"


# ----------------------------------------------------------------------
# Model
# ----------------------------------------------------------------------


@dataclass
class Port:
    name: str
    kind: str  # Output, SyncInput, GuardedInput, AsyncInput, or Special
    type: Optional[str]  # qualified port type; None for special and serial ports
    size: int = 1
    size_constant: Optional[str] = None  # the constant that sets the size, when it is written as one
    special: Optional[str] = None  # for a special port: CommandRecv, ParamGet, Telemetry, TimeGet, ...

    @property
    def is_input(self) -> bool:
        return self.kind.endswith("Input")


@dataclass
class PortDef:
    """A port type's signature. Types are the FPP names of built-in types (`U32`, `bool`),
    or the name as written for anything else."""
    name: str
    params: List[Tuple[str, str, bool]] = field(default_factory=list)  # name, type, passed by reference
    returns: Optional[str] = None


@dataclass
class Component:
    name: str
    kind: str  # passive, queued, active
    file: Path
    line: int = 1  # 1-based position of the definition
    col: int = 1
    ports: Dict[str, Port] = field(default_factory=dict)
    commands: List[str] = field(default_factory=list)
    events: List[str] = field(default_factory=list)
    channels: List[str] = field(default_factory=list)
    params: List[str] = field(default_factory=list)


@dataclass
class Instance:
    name: str
    component: str
    base_id: int
    max_id: int
    file: Path
    line: int  # 1-based position of the definition
    col: int
    type_line: int  # 1-based position of the component name in the definition
    type_col: int
    type_text: str  # component name as written in the source
    has_queue: bool = False
    has_phases: bool = False

    @property
    def base_name(self) -> str:
        return self.name.rsplit(".", 1)[-1]

    @property
    def module(self) -> str:
        return self.name.rsplit(".", 1)[0] if "." in self.name else ""


@dataclass
class Connection:
    graph: str
    from_instance: str
    from_port: str
    to_instance: str
    to_port: str
    # Where each end is written (file, line, column), and whether it is written as a port
    # that a subtopology exports rather than as the instance's own port
    from_loc: Optional[Tuple[Path, int, int]] = None
    to_loc: Optional[Tuple[Path, int, int]] = None
    from_exported: bool = False
    to_exported: bool = False
    from_index: Optional[int] = None  # port numbers as written; None when left to FPP
    to_index: Optional[int] = None


@dataclass
class Pattern:
    """A pattern connection specifier (`health connections instance $health`)"""
    kind: str  # Command, Event, Health, Param, Telemetry, TextEvent, Time
    source: Optional[str]  # the instance named
    file: Path
    line: int  # position of the specifier
    col: int
    source_line: int  # position of the source instance name in it
    source_col: int
    explicit_targets: bool


@dataclass(frozen=True)
class Numbered:
    """A connection with the port numbers FPP resolved for it. This includes the
    connections that pattern specifiers (command, health, ...) generate."""
    from_instance: str
    from_port: str
    from_index: int
    to_instance: str
    to_port: str
    to_index: int


@dataclass
class Topology:
    name: str
    file: Path
    line: int
    col: int
    instances: List[str] = field(default_factory=list)
    connections: List[Connection] = field(default_factory=list)
    packet_sets: List[Tuple[Path, int, int]] = field(default_factory=list)  # file, line, col
    explicit_pattern_targets: List[str] = field(default_factory=list)
    time_source: Optional[str] = None  # the instance named by `time connections instance`
    numbered: List[Numbered] = field(default_factory=list)
    # Ports the topology exports (`port x = instance.port`): name -> (instance, port)
    exported: Dict[str, Tuple[str, str]] = field(default_factory=dict)
    exported_loc: Dict[str, Tuple[Path, int, int]] = field(default_factory=dict)  # where each is written
    patterns: List[Pattern] = field(default_factory=list)
    deployment: bool = False  # written `deployment topology`, as opposed to a subtopology

    @property
    def base_name(self) -> str:
        return self.name.rsplit(".", 1)[-1]

    @property
    def module(self) -> str:
        return self.name.rsplit(".", 1)[0] if "." in self.name else ""


@dataclass
class Model:
    components: Dict[str, Component]
    instances: Dict[str, Instance]
    topologies: Dict[str, Topology]
    files: List[Path]  # every FPP file the analysis read
    port_defs: Dict[str, PortDef] = field(default_factory=dict)  # by qualified port type name


# ----------------------------------------------------------------------
# Project settings and file discovery
# ----------------------------------------------------------------------


@dataclass
class ProjectSettings:
    project_root: Path
    framework_path: Path
    library_locations: List[Path]
    default_toolchain: str


def read_settings(project_root: Path) -> ProjectSettings:
    """Read an F Prime project's settings.ini"""
    ini = project_root / "settings.ini"
    if not ini.is_file():
        raise WstsError(f"{project_root} is not an F Prime project root: no settings.ini")
    parser = configparser.ConfigParser()
    parser.read(ini)
    section = parser["fprime"] if parser.has_section("fprime") else {}

    def resolve(value: str) -> Path:
        return (project_root / value.strip()).resolve()

    root = resolve(section.get("project_root", "."))
    framework = section.get("framework_path")
    if framework is None:
        # Default F Prime layouts keep the framework inside the project
        for guess in ("lib/fprime", "fprime"):
            if (root / guess / "cmake" / "FPrime.cmake").is_file():
                framework = guess
                break
    if framework is None:
        raise WstsError(f"{ini}: framework_path is not set and no framework was found under the project")
    libraries = [
        resolve(entry)
        for entry in section.get("library_locations", "").replace("\n", ":").split(":")
        if entry.strip()
    ]
    return ProjectSettings(root, resolve(framework), libraries, section.get("default_toolchain", "native").strip())


def is_toolkit_checkout(path: Path) -> bool:
    """A checkout of fprime-wsts, such as the submodule a simulation project pins it with
    (`lib/fprime-wsts`). Whatever directory holds one, it is not part of that directory's
    build: the toolkit is a library of the simulated build of its own, and its examples and
    tests are nobody's flight project. So is what an installed package carries of it, which a
    walk meets when a virtual environment is inside the project."""
    return (path / "Wsts" / "Core").is_dir() and ((path / "python" / "fprime_wsts").is_dir() or path.name == "_toolkit")


def _is_excluded_dir(path: Path) -> bool:
    name = path.name
    if name in EXCLUDED_DIR_NAMES or name.startswith(EXCLUDED_DIR_PREFIXES):
        return True
    if "{{" in name:
        return True  # a cookiecutter template: its FPP has {% %} in it and no build reads it
    return (path / GENERATED_MARKER).exists() or is_toolkit_checkout(path)


#: Whether a directory found below a build root is part of something else (`other_projects`)
Skip = Callable[[Path], bool]


def is_simulation_project(path: Path) -> bool:
    """The directory of a simulation project: one that pins the toolkit (checked out or not), or
    has the manifest of a deployment of a flight project elsewhere, or of a system"""
    if (path / "lib" / "fprime-wsts").is_dir():
        return True
    for file in sorted([*path.glob("*.yaml"), *path.glob("*.yml")]):
        try:
            keys = set(re.findall(r"^(\w+)[ \t]*:", file.read_text(errors="replace"), re.M))
        except OSError:
            continue
        if {"project", "deployment"} <= keys or {"system", "elements"} <= keys:
            return True
    return False


def other_projects(roots: Iterable[Path], sim_roots: Iterable[Path]) -> Skip:
    """Which directories inside a simulation project are projects of their own, and not part of
    the simulated build of this one: another flight project or a framework (`settings.ini`), or
    another simulation project. A system keeps its other elements' projects there, as submodules.

    `roots` are all the build's roots: one that lies inside the simulation project (its flight
    project, a vendored library) is part of the build. Only the simulation project's own
    directories are judged: inside a flight project, a deployment may have a settings.ini."""
    known = set(roots)
    simulation = set(sim_roots)

    def skip(path: Path) -> bool:
        if path in known:
            return False
        containing = [root for root in known if root in path.parents]
        if not containing or max(containing, key=lambda root: len(root.parts)) not in simulation:
            return False
        return (path / "settings.ini").is_file() or is_simulation_project(path)

    return skip


def find_fpp_files(roots: Iterable[Path], exclude_globs: Iterable[str] = (), skip: Optional[Skip] = None) -> List[Path]:
    """All FPP source files under the given roots that belong to a flight build. Directories
    for which `skip` holds are not read."""
    found: Dict[Path, None] = {}
    globs = list(exclude_globs)
    for root in roots:
        if not root.is_dir():
            continue
        for directory, subdirs, files in os.walk(root):
            here = Path(directory)
            subdirs[:] = sorted(d for d in subdirs if not _is_excluded_dir(here / d) and not (skip and skip(here / d)))
            for name in sorted(files):
                if not name.endswith(".fpp"):
                    continue
                path = (here / name).resolve()
                if any(fnmatch.fnmatch(str(path), glob) for glob in globs):
                    continue
                found[path] = None
    return list(found)


@dataclass
class ConfigOverride:
    """One configuration file replaced through CONFIGURATION_OVERRIDES"""
    name: str  # file name: an override is matched to what it replaces by name only
    winner: Path
    replaced: List[Path]
    # Where the file comes from and who replaces it, each as (the CMake file with the
    # register_fprime_config() call, the configuration file)
    suppliers: List[Tuple[Path, Path]] = field(default_factory=list)
    overriders: List[Tuple[Path, Path]] = field(default_factory=list)


CMAKE_CALL_DIRECTIVES = {
    "SOURCES", "AUTOCODER_INPUTS", "DEPENDS", "HEADERS", "CHOOSES_IMPLEMENTATIONS", "REQUIRES_IMPLEMENTATIONS",
    "IMPLEMENTS", "EXCLUDE_FROM_ALL", "INTERFACE", "STATIC", "SHARED", "UT_AUTO_HELPERS", "CONFIGURATION_OVERRIDES",
    "GLOBAL_IMPLICIT_DEPENDENCY", "BASE_CONFIG", "LINK_DEPENDS", "INCLUDE_GTEST",
}


def file_variables(cmake_file: Path, text: str) -> Dict[str, List[str]]:
    """What a CMake file's own `set(NAME values...)` commands give a variable, in the variant
    a simulated build takes: BUILD_TESTING off, so a value set under `if(BUILD_TESTING)` is not
    seen, and the last one set wins. Values with a variable of their own are left out."""
    from .flight_cmake import in_variant, read_commands  # flight_cmake imports this module

    found: Dict[str, List[str]] = {}
    if not re.search(r"\bset\s*\(", text, re.I):
        return found
    for command in read_commands(text):
        if command.name != "set" or len(command.args) < 1 or not in_variant(command, False):
            continue
        values = [a.replace("${CMAKE_CURRENT_LIST_DIR}", str(cmake_file.parent))
                   .replace("${CMAKE_CURRENT_SOURCE_DIR}", str(cmake_file.parent))
                  for a in command.args[1:] if a not in ("CACHE", "PARENT_SCOPE", "FORCE")]
        if "CACHE" in command.args:
            values = values[:1]
        if all("${" not in v for v in values):
            found[command.args[0]] = values
    return found


def read_calls(cmake_file: Path, function: str) -> List[Dict[str, List[str]]]:
    """Arguments of every `function(...)` call in a CMake file, grouped by directive.

    This reads the text, it does not evaluate CMake: `${CMAKE_CURRENT_LIST_DIR}` and
    `${CMAKE_CURRENT_SOURCE_DIR}` are replaced, an argument that is a variable the same file
    sets with literal values (`file_variables`) is replaced by them, any other variable is left
    as written, and a call inside `if()` counts whether or not its condition holds.
    """
    if not cmake_file.is_file():
        return []
    text = re.sub(r"#[^\n]*", "", cmake_file.read_text(errors="replace"))
    variables: Optional[Dict[str, List[str]]] = None
    calls = []
    for match in re.finditer(r"\b" + re.escape(function) + r"\s*\(([^)]*)\)", text, re.S):
        groups: Dict[str, List[str]] = {}
        current = "_"
        for token in re.findall(r'"[^"]*"|\S+', match.group(1)):
            token = token.strip('"')
            if token in CMAKE_CALL_DIRECTIVES:
                current = token
                groups.setdefault(current, [])
            else:
                token = token.replace("${CMAKE_CURRENT_LIST_DIR}", str(cmake_file.parent))
                token = token.replace("${CMAKE_CURRENT_SOURCE_DIR}", str(cmake_file.parent))
                alone = re.fullmatch(r"\$\{(\w+)\}", token)
                if alone:
                    if variables is None:
                        variables = file_variables(cmake_file, text)
                    if alone.group(1) in variables:
                        groups.setdefault(current, []).extend(variables[alone.group(1)])
                        continue
                groups.setdefault(current, []).append(token)
        calls.append(groups)
    return calls


TOPOLOGY_DEFINITION = re.compile(r"^\s*(?:deployment\s+)?topology\s+\w+", re.M)


def topology_directory(deployment: Path, named: Optional[str] = None) -> Optional[Path]:
    """The directory of a deployment that holds its topology: `named`, else `Top/`, else the one
    directory the deployment's CMakeLists.txt adds that defines a topology (`Payload/Payload/` for
    deployment `Payload`), else the deployment's own directory when its FPP files define one. None
    when there is not exactly one."""
    if named:
        directory = (deployment / named).resolve()
        return directory if directory.is_dir() else None
    top = deployment / "Top"
    if top.is_dir():
        return top
    cmake = deployment / "CMakeLists.txt"
    if not cmake.is_file() or deployment_function(cmake) is None:
        return None
    found: List[Path] = []
    for call in read_calls(cmake, "add_fprime_subdirectory"):
        for item in call.get("_", []):
            directory = Path(item)
            directory = (directory if directory.is_absolute() else deployment / directory).resolve()
            if directory.is_dir() and directory not in found and any(
                    TOPOLOGY_DEFINITION.search(f.read_text(errors="replace")) for f in directory.glob("*.fpp")):
                found.append(directory)
    if not found and any(TOPOLOGY_DEFINITION.search(f.read_text(errors="replace")) for f in deployment.glob("*.fpp")):
        return deployment  # the model is registered with the deployment itself: there is no module of its own
    return found[0] if len(found) == 1 else None


#: A platform's own function in its place: F Prime's for Zephyr is register_fprime_zephyr_deployment()
_DEPLOYMENT_FUNCTION = re.compile(r"\bregister_fprime_(?:[a-z0-9]+_)?deployment\b")


def deployment_function(cmake: Path) -> Optional[str]:
    """The function by which a CMakeLists.txt registers its deployment, which takes the arguments of
    register_fprime_deployment(); None when it registers none"""
    found = set(_DEPLOYMENT_FUNCTION.findall(cmake.read_text(errors="replace"))) if cmake.is_file() else set()
    # Both, for two platforms: the framework's own is the one for a workstation
    return "register_fprime_deployment" if "register_fprime_deployment" in found else min(found, default=None)


def find_config_overrides(roots: Iterable[Path], suffixes: Tuple[str, ...] = (".fpp",),
                          skip: Optional[Skip] = None) -> Tuple[List[ConfigOverride], List[str]]:
    """Configuration FPP replaced through `register_fprime_config(CONFIGURATION_OVERRIDES)`.

    Mirrors F Prime 4.4: an override replaces the configuration file of the same file name
    supplied by an earlier configuration module, and the last registration wins. `roots`
    are given in F Prime's order (framework, then libraries, then the project); a
    directory inside two roots belongs to the deeper one.

    What this does not do: it reads the CMake text (see `read_calls`), so an override
    listed through a variable is not seen, and one inside `if()` is taken to apply. It
    cannot know which of a project's configuration modules a build adds: when two in the
    same root override the same file, the later path wins and a warning is returned. Use
    `fpp_exclude` in the manifest to settle such a case.

    Returns the overrides of FPP files and warnings. With other `suffixes` (".hpp") the same
    is done for configuration headers, which are supplied under HEADERS, and with `("",)`
    for every configuration file whatever its kind (SOURCES included). Directories for which
    `skip` holds are not read.
    """
    roots = [r.resolve() for r in roots if r.is_dir()]
    supplied: Dict[str, List[Path]] = {}
    overrides: Dict[str, List[Tuple[int, Path]]] = {}
    registered_in: Dict[Tuple[str, Path], Path] = {}  # (directive kind, file) -> CMake file
    seen: Set[Path] = set()
    for order, root in enumerate(roots):
        for directory, subdirs, files in os.walk(root):
            here = Path(directory)
            subdirs[:] = sorted(
                d for d in subdirs
                if not _is_excluded_dir(here / d) and not any((here / d).resolve() == other for other in roots)
                and not (skip and skip(here / d))
            )
            for name in sorted(files):
                if name != "CMakeLists.txt" and not name.endswith(".cmake"):
                    continue
                cmake = (here / name).resolve()
                if cmake in seen:
                    continue
                seen.add(cmake)
                try:
                    if "register_fprime_config" not in cmake.read_text(errors="replace"):
                        continue
                except OSError:
                    continue
                for call in read_calls(cmake, "register_fprime_config"):
                    for directive, table in (("AUTOCODER_INPUTS", None), ("HEADERS", None), ("SOURCES", None),
                                             ("CONFIGURATION_OVERRIDES", overrides)):
                        for token in call.get(directive, []):
                            if not token.endswith(suffixes) or "${" in token:
                                continue
                            path = (cmake.parent / token).resolve()
                            if table is None:
                                supplied.setdefault(path.name, []).append(path)
                                registered_in.setdefault(("supplied", path), cmake)
                            else:
                                table.setdefault(path.name, []).append((order, path))
                                registered_in.setdefault(("override", path), cmake)
    found: List[ConfigOverride] = []
    warnings: List[str] = []
    for name in sorted(overrides):
        ranked = sorted(overrides[name], key=lambda entry: (entry[0], str(entry[1])))
        order, winner = ranked[-1]
        same_root = [str(path) for other, path in ranked[:-1] if other == order]
        if same_root:
            warnings.append(
                f"configuration file {name} is overridden more than once in the same project or library "
                f"({', '.join(same_root)} and {winner}); the analysis uses {winner}. List the others under "
                "'fpp_exclude' if that is wrong."
            )
        replaced = [p for p in supplied.get(name, []) if p != winner] + [p for _, p in ranked[:-1] if p != winner]
        if not supplied.get(name):
            warnings.append(f"{winner} is a CONFIGURATION_OVERRIDES entry, but no configuration module supplies a file "
                            f"named {name}: F Prime will reject it")
        found.append(ConfigOverride(
            name, winner, sorted(dict.fromkeys(replaced)),
            suppliers=[(registered_in[("supplied", p)], p) for p in dict.fromkeys(supplied.get(name, []))],
            overriders=[(registered_in[("override", p)], p) for p in dict.fromkeys(p for _, p in ranked)],
        ))
    return found, warnings


def find_override_modules(roots: Iterable[Path], others: Iterable[Path] = (),
                          skip: Optional[Skip] = None) -> Tuple[List[Path], List[Path]]:
    """Where the configuration overrides under `roots` are registered: the module
    directories (a CMakeLists.txt with `register_fprime_config(CONFIGURATION_OVERRIDES)`),
    and any other CMake file that registers overrides directly (a library.cmake). A root in
    `others` that lies inside one of `roots` (the flight project, kept in the simulation
    project) is not part of it, and directories for which `skip` holds are not read."""
    modules: List[Path] = []
    loose: List[Path] = []
    apart = {other.resolve() for other in others}
    for root in [r.resolve() for r in roots if r.is_dir()]:
        for directory, subdirs, files in os.walk(root):
            here = Path(directory)
            subdirs[:] = sorted(d for d in subdirs if not _is_excluded_dir(here / d) and here / d not in apart
                                and not (skip and skip(here / d)))
            for name in sorted(files):
                if name != "CMakeLists.txt" and not name.endswith(".cmake"):
                    continue
                cmake = (here / name).resolve()
                if not any(call.get("CONFIGURATION_OVERRIDES") for call in read_calls(cmake, "register_fprime_config")):
                    continue
                target = modules if name == "CMakeLists.txt" else loose
                entry = cmake.parent if name == "CMakeLists.txt" else cmake
                if entry not in target:
                    target.append(entry)
    return modules, loose


def config_constant(roots: List[Path], framework: Path, header: str, constant: str,
                    overrides: Optional[List[ConfigOverride]] = None) -> Optional[Tuple[int, Path]]:
    """Value of an integer constant in a configuration header (`NAME = 150`), read from the
    file the build would use: a CONFIGURATION_OVERRIDES replacement, else the framework's
    default. None when the header or the constant is not found."""
    if overrides is None:
        overrides, _ = find_config_overrides(roots, (".hpp", ".h"))
    file = next((o.winner for o in overrides if o.name == header), framework / "default" / "config" / header)
    if not file.is_file():
        return None
    match = re.search(r"\b" + re.escape(constant) + r"\s*=\s*(0[xX][0-9a-fA-F]+|\d+)", file.read_text(errors="replace"))
    return (int(match.group(1), 0), file) if match else None


def select_candidates(files: List[Path], framework: Path, overrides: Iterable[ConfigOverride] = ()) -> List[Path]:
    """Leave out configuration FPP that the build replaces.

    F Prime resolves configuration by file name. `overrides` are the replacements declared
    with CONFIGURATION_OVERRIDES (see `find_config_overrides`): of the files with such a
    name only the winner stays. As a fallback for projects that override by convention
    alone, a file in a directory called `config` outside the framework still replaces
    `default/config/<same name>`. Either way the analysis sees each configuration symbol
    once.
    """
    overrides = list(overrides)
    replaced = {p for override in overrides for p in override.replaced}
    declared = {override.name for override in overrides}
    files = [f for f in files if f not in replaced]
    default_dir = (framework / "default" / "config").resolve()
    overriding = {
        f.name for f in files
        if f.name not in declared and default_dir not in f.parents and "config" in {p.name.lower() for p in f.parents}
    }
    kept = [f for f in files if not (default_dir in f.parents and f.name in overriding)]
    # Platform type definitions exist once per platform; the simulation runs on the
    # framework's unix platform, so every other platform's types are left out.
    unix_platform = (framework / "cmake" / "platform" / "unix").resolve()
    return [f for f in kept if "cmake/platform/" not in f.as_posix() or unix_platform in f.parents]


# ----------------------------------------------------------------------
# Running the FPP tools
# ----------------------------------------------------------------------


# Set by check_tool_version(): appended to the message when an FPP tool fails
_version_hint = ""


def pinned_fpp_version(framework: Path) -> Optional[str]:
    """The `fprime-fpp==` version the framework's requirements.txt asks for"""
    requirements = framework / "requirements.txt"
    if not requirements.is_file():
        return None
    match = re.search(r"^\s*fprime-fpp\s*==\s*([^\s;#]+)", requirements.read_text(errors="replace"), re.M)
    return match.group(1) if match else None


#: The F Prime releases the toolkit's C++ compiles with and CI builds a deployment on, oldest
#: first (the examples on v4.3 and v4.4, the framework's Ref before). The last is the one of lib/fprime
FRAMEWORK_RELEASES = ((4, 1), (4, 2), (4, 3), (4, 4))


def check_framework_release(framework: Path) -> Optional[str]:
    """A warning when a flight project's framework is of a release the toolkit does not support,
    told by the fprime-tools it pins (released with it, under the same number)"""
    requirements = framework / "requirements.txt"
    match = re.search(r"^\s*fprime-tools\s*==\s*(\d+)\.(\d+)", requirements.read_text(errors="replace"), re.M) \
        if requirements.is_file() else None
    if match is None:
        return None
    release = (int(match.group(1)), int(match.group(2)))
    if release in FRAMEWORK_RELEASES:
        return None
    first, last = (f"v{major}.{minor}" for major, minor in (FRAMEWORK_RELEASES[0], FRAMEWORK_RELEASES[-1]))
    supported = f"{first} to {last}"
    used = f"The flight project uses F Prime v{release[0]}.{release[1]}, and fprime-wsts supports {supported}"
    if release < FRAMEWORK_RELEASES[0]:
        return (f"{used}: the simulated build may not compile. Simulate a version of the flight project that uses "
                f"F Prime v{FRAMEWORK_RELEASES[0][0]}.{FRAMEWORK_RELEASES[0][1]} or later.")
    return f"{used}: it has not been tested with this release."


def installed_fpp_version() -> Optional[str]:
    """The version of the FPP tools on PATH, from the first line of `fpp-check --help`"""
    executable = shutil.which("fpp-check")
    if executable is None:
        return None
    env = dict(os.environ)
    for _ in range(2):
        try:
            result = subprocess.run([executable, "--help"], env=env, capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.SubprocessError):
            return None
        match = re.search(r"\bfpp-check\s+v?(\d[\w.+-]*)", result.stdout + result.stderr)
        if match:
            return match.group(1)
        if "JAVA_HOME" not in env:
            break
        env.pop("JAVA_HOME")
    return None


def check_tool_version(framework: Path) -> Optional[str]:
    """Compare the FPP tools on PATH with the version the framework pins.

    Returns a warning when they differ, and remembers it so that a later tool failure can
    point at the likely cause. Returns None when they match or either is unknown.
    """
    global _version_hint
    _version_hint = ""
    pinned = pinned_fpp_version(framework)
    installed = installed_fpp_version()
    if not pinned or not installed or pinned == installed:
        return None
    _version_hint = (
        f"The FPP tools on PATH are version {installed}, but {framework / 'requirements.txt'} pins "
        f"fprime-fpp=={pinned}. A model written for one version may not parse with the other: install the pinned "
        f"tools (pip install -r {framework / 'requirements.txt'})."
    )
    return _version_hint


def _run(tool: str, args: List[str], cwd: Path) -> str:
    executable = shutil.which(tool)
    if executable is None:
        raise WstsError(f"'{tool}' was not found on PATH. Activate the F Prime virtual environment (pip install fprime-fpp).")
    env = dict(os.environ)
    for attempt in range(2):
        result = subprocess.run([executable, *args], cwd=cwd, env=env, capture_output=True, text=True)
        if result.returncode == 0:
            return result.stdout
        # The FPP launcher prefers JAVA_HOME even when it points at a JVM that is too old
        if attempt == 0 and "requires Java" in result.stderr and "JAVA_HOME" in env:
            env.pop("JAVA_HOME")
            continue
        break
    detail = "\n".join(line for line in result.stderr.splitlines() if not line.startswith("Picked up "))
    message = f"{tool} failed:\n{detail.strip() or result.stdout.strip()}"
    java = re.search(r"requires Java\s+(\d+)", result.stderr)
    if java:
        message += (
            f"\n\nThis version of the FPP tools needs Java {java.group(1)} or later, and the Java it found is "
            f"older. Install a Java {java.group(1)} runtime and point JAVA_HOME at it"
            + (" (the JAVA_HOME now set names an older one)." if "JAVA_HOME" in os.environ
               else ", or put its bin directory first on PATH.")
        )
    if _version_hint:
        message += "\n\n" + _version_hint
    raise WstsError(message)


def _write_args(path: Path, args: Iterable[Path]) -> None:
    path.write_text("\n".join(str(a) for a in args) + "\n")


def locate_defs(work: Path, candidates: List[Path]) -> Dict[Tuple[str, str], Path]:
    """Write the location file for `candidates` and return {(kind, name): file}"""
    work.mkdir(parents=True, exist_ok=True)
    text = _run("fpp-locate-defs", [str(c) for c in candidates], work)
    (work / "locs.fpp").write_text(text)
    located: Dict[Tuple[str, str], Path] = {}
    for line in text.splitlines():
        parts = line.split()
        # locate <kind...> <name> at "<path>"
        if len(parts) >= 5 and parts[0] == "locate" and parts[-2] == "at":
            # FPP 4 writes absolute names, with a dot in front
            located[(" ".join(parts[1:-3]), parts[-3].lstrip("."))] = (work / parts[-1].strip('"')).resolve()
    return located


def depend(work: Path, sources: List[Path]) -> List[Path]:
    """FPP files that `sources` depend on, using the location file written by locate_defs"""
    out = _run("fpp-depend", [str(work / "locs.fpp"), *[str(s) for s in sources]], work)
    deps: Dict[Path, None] = {}
    for line in out.splitlines():
        line = line.strip()
        if line:
            deps[(work / line).resolve()] = None
    source_set = {s.resolve() for s in sources}
    return [d for d in deps if d not in source_set]


def check(work: Path, files: List[Path]) -> None:
    """Run fpp-check, raising WstsError with the tool's message on failure"""
    _run("fpp-check", [str(f) for f in files], work)


def analyze(work: Path, files: List[Path]) -> Model:
    """Have the FPP tools on PATH analyse `files` and build the model: with fpp-to-json, or from FPP 4 on,
    whose fpp-to-json only says that it is no longer supported, through FPP's Python package"""
    out = work / "json"
    out.mkdir(parents=True, exist_ok=True)
    if shutil.which("fpp-to-json") is None and shutil.which("fpp-check") is not None:
        return _analyze_natively(work, files)
    try:
        _run("fpp-to-json", ["-d", str(out), *[str(f) for f in files]], work)
    except WstsError as error:
        if "fpp-to-json is no longer supported" not in str(error):
            raise
        return _analyze_natively(work, files)
    ast = json.loads((out / "fpp-ast.json").read_text())["ast"]
    locations = json.loads((out / "fpp-loc-map.json").read_text())["locationMap"]
    analysis = json.loads((out / "fpp-analysis.json").read_text())["analysis"]
    return _build_model(ast, locations, analysis, files)


def _analyze_natively(work: Path, files: List[Path]) -> Model:
    from . import fpp_native  # here: it imports this module

    try:
        return fpp_native.analyze(files, work)
    except WstsError as error:
        raise WstsError(f"{error}\n\n{_version_hint}" if _version_hint else str(error)) from None


# ----------------------------------------------------------------------
# Building the model from the tool output
# ----------------------------------------------------------------------


def _node(wrapper: dict) -> Tuple[dict, int]:
    inner = wrapper["node"]["AstNode"] if "node" in wrapper else wrapper["AstNode"]
    return inner["data"], inner["id"]


def _qual_ident(data) -> str:
    """Dotted text of a qualified identifier AST node"""
    if "Unqualified" in data:
        return data["Unqualified"]["name"]
    qualified = data["Qualified"]
    return _qual_ident(qualified["qualifier"]["AstNode"]["data"]) + "." + qualified["name"]["AstNode"]["data"]


def _position(locations: dict, node_id: int) -> Tuple[Path, int, int]:
    loc = locations[str(node_id)]
    line, col = loc["pos"].split(".")
    return Path(loc["file"]), int(line), int(col)


def _some(value):
    return value.get("Some") if isinstance(value, dict) else None


def _port_name(port_instance: dict) -> str:
    (variant,) = port_instance.values()
    if "specifier" in variant:
        return variant["specifier"]["name"]
    if "underlyingPort" in variant:
        return _port_name(variant["underlyingPort"])
    return variant.get("name", "?")


def _type_text(wrapper) -> Optional[str]:
    """A type name AST node as text: `U32`, `F64`, `bool`, `string`, or a qualified name as written"""
    if not isinstance(wrapper, dict) or "AstNode" not in wrapper:
        return None
    (variant, detail), = wrapper["AstNode"]["data"].items()
    if variant in ("TypeNameInt", "TypeNameFloat"):
        return next(iter(detail["name"]))
    if variant == "TypeNameBool":
        return "bool"
    if variant == "TypeNameString":
        return "string"
    if variant == "TypeNameQualIdent":
        return _qual_ident(detail["name"]["AstNode"]["data"])
    return variant


def _port_def(name: str, data: dict) -> PortDef:
    params = []
    for member in data.get("params", []):
        param = member[1]["AstNode"]["data"]
        params.append((param["name"], _type_text(param.get("typeName")) or "?", "Ref" in param.get("kind", {})))
    return PortDef(name, params, _type_text(_some(data.get("returnType"))))


def deployment_topologies(local: List[Topology]) -> List[Topology]:
    """The topologies of a deployment's directory that the deployment can mean: when the directory also
    defines subtopologies, the one written `deployment topology`"""
    deployments = [t for t in local if t.deployment]
    return deployments if len(local) > 1 and len(deployments) == 1 else local


def _instance_node(interface_instance: dict) -> Optional[int]:
    """The AST node of the component instance an interface instance names. FPP 3 writes it as
    `{"astNodeId": n}`, FPP 4 as the bare number. Before FPP 3.2 there are no interface instances: it
    is the component instance itself"""
    if "aNode" in interface_instance:
        return interface_instance["aNode"].get("astNodeId")
    ref = interface_instance.get("InterfaceComponentInstance")
    return ref.get("astNodeId") if isinstance(ref, dict) else ref


def _end_instance(port: dict) -> Optional[int]:
    """The AST node of the component instance at an end of a connection (`componentInstance` before FPP 3.2)"""
    return _instance_node(port["interfaceInstance"] if "interfaceInstance" in port else port["componentInstance"])


def _build_model(ast: list, locations: dict, analysis: dict, files: List[Path]) -> Model:
    names: Dict[int, str] = {}  # definition node id -> qualified name
    port_defs: Dict[str, PortDef] = {}
    component_kinds: Dict[int, str] = {}
    instance_defs: Dict[int, dict] = {}
    topology_defs: Dict[int, dict] = {}

    def walk(members: list, scope: List[str]) -> None:
        for member in members:
            # A member is [pre-annotation, node, post-annotation]
            body = member[1]
            (kind, wrapper), = body.items()
            if kind not in ("DefModule", "DefComponent", "DefComponentInstance", "DefTopology", "DefPort", "DefInterface"):
                continue
            data, node_id = _node(wrapper)
            qualified = ".".join(scope + [data["name"]])
            names[node_id] = qualified
            if kind == "DefModule":
                walk(data["members"], scope + [data["name"]])
            elif kind == "DefComponent":
                (component_kind,) = data["kind"].keys()
                component_kinds[node_id] = component_kind.lower()
            elif kind == "DefPort":
                port_defs[qualified] = _port_def(qualified, data)
            elif kind == "DefComponentInstance":
                instance_defs[node_id] = data
            elif kind == "DefTopology":
                topology_defs[node_id] = data

    for unit in ast:
        walk(unit["members"], [])
    node_names: Dict[int, str] = {}
    _collect_node_names(ast, node_names)
    node_data: Dict[int, dict] = {}
    _collect_node_data(ast, node_data)

    def size_constant(detail: dict) -> Optional[str]:
        size = _some(detail.get("specifier", {}).get("size"))
        data = node_data.get(size.get("astNodeId")) if isinstance(size, dict) else None
        text = _expr_text(data) if data else None
        return text

    components: Dict[str, Component] = {}
    for key, entry in analysis["componentMap"].items():
        node_id = int(key)
        name = names.get(node_id)
        if name is None:
            continue
        file, line, col = _position(locations, node_id)
        component = Component(name, component_kinds.get(node_id, "passive"), file, line, col)
        # FPP 3.2 put the ports of a component in an interface of its own
        for port_name, port in entry.get("portInterface", entry)["portMap"].items():
            (variant, detail), = port.items()
            if variant == "General":
                port_type = None
                symbol = detail.get("ty", {}).get("DefPort", {}).get("symbol", {}).get("Port")
                if symbol is not None:
                    port_type = names.get(symbol["nodeId"], symbol["unqualifiedName"])
                component.ports[port_name] = Port(port_name, detail["kind"], port_type, detail.get("size", 1),
                                                  size_constant(detail))
            else:
                special = next(iter(detail.get("specifier", {}).get("kind", {})), None)
                component.ports[port_name] = Port(port_name, "Special", None, special=special)
        component.commands = _entry_names(entry["commandMap"], node_names)
        component.events = _entry_names(entry["eventMap"], node_names)
        component.channels = _entry_names(entry["tlmChannelMap"], node_names)
        component.params = _entry_names(entry["paramMap"], node_names)
        components[name] = component

    instances: Dict[str, Instance] = {}
    instance_by_node: Dict[int, str] = {}
    for key, entry in analysis["componentInstanceMap"].items():
        node_id = int(key)
        name = names.get(node_id)
        data = instance_defs.get(node_id)
        if name is None or data is None:
            continue
        file, line, col = _position(locations, node_id)
        type_node = data["component"]["AstNode"]
        _, type_line, type_col = _position(locations, type_node["id"])
        instances[name] = Instance(
            name=name,
            component=names.get(entry["component"]["astNodeId"], "?"),
            base_id=entry["baseId"],
            max_id=entry["maxId"],
            file=file,
            line=line,
            col=col,
            type_line=type_line,
            type_col=type_col,
            type_text=_qual_ident(type_node["data"]),
            has_queue=_some(entry.get("queueSize")) is not None,
            has_phases=bool(data.get("initSpecs")),
        )
        instance_by_node[node_id] = name

    topologies: Dict[str, Topology] = {}
    for key, entry in analysis["topologyMap"].items():
        node_id = int(key)
        name = names.get(node_id)
        if name is None:
            continue
        file, line, col = _position(locations, node_id)
        topology = Topology(name, file, line, col, deployment=bool(topology_defs.get(node_id, {}).get("isDeployment")))
        for instance_ref, _ in entry["instanceMap"]:
            ref = _instance_node(instance_ref)
            if ref in instance_by_node:
                topology.instances.append(instance_by_node[ref])
        def written(end: dict) -> Tuple[Optional[Tuple[Path, int, int]], bool, Optional[int]]:
            loc = end.get("loc") or {}
            where = None
            if loc.get("file") and loc.get("pos"):
                line, col = loc["pos"].split(".")
                where = (Path(loc["file"]), int(line), int(col))
            number = _some(end.get("portNumber"))
            return where, _some(end.get("topologyPort")) is not None, number if isinstance(number, int) else None

        for graph, connections in entry["connectionMap"].items():
            for connection in connections:
                ends = []
                for side in ("from", "to"):
                    port = connection[side]["port"]
                    ends.append((instance_by_node.get(_end_instance(port)), _port_name(port["portInstance"])))
                if ends[0][0] and ends[1][0]:
                    from_loc, from_exported, from_index = written(connection["from"])
                    to_loc, to_exported, to_index = written(connection["to"])
                    topology.connections.append(Connection(
                        graph, ends[0][0], ends[0][1], ends[1][0], ends[1][1],
                        from_loc, to_loc, from_exported, to_exported, from_index, to_index))
        numbers: Dict[str, List[int]] = {}
        for index, table in enumerate(("fromPortNumberMap", "toPortNumberMap")):
            for connection, number in entry.get(table, []):
                numbers.setdefault(json.dumps(connection, sort_keys=True), [-1, -1])[index] = number
        for key, (from_index, to_index) in numbers.items():
            connection = json.loads(key)
            ends = []
            for side in ("from", "to"):
                port = connection[side]["port"]
                ends.append((instance_by_node.get(_end_instance(port)), _port_name(port["portInstance"])))
            if ends[0][0] and ends[1][0]:
                topology.numbered.append(Numbered(ends[0][0], ends[0][1], from_index, ends[1][0], ends[1][1], to_index))
        for port_name, exported in entry.get("portMap", {}).items():
            pii = exported.get("pii", {})
            ref = _instance_node(pii.get("interfaceInstance", {}))
            if ref in instance_by_node and "portInstance" in pii:
                topology.exported[port_name] = (instance_by_node[ref], _port_name(pii["portInstance"]))
                try:
                    topology.exported_loc[port_name] = _position(locations, exported["aNode"]["astNodeId"])
                except (KeyError, TypeError):
                    pass
        for pattern in entry.get("patternMap", {}).values():
            (pattern_kind,) = pattern["ast"]["kind"].keys()
            if pattern.get("ast", {}).get("targets"):
                topology.explicit_pattern_targets.append(pattern_kind)
            source = pattern.get("source")
            source_node = source[0].get("aNode", {}).get("astNodeId") if isinstance(source, list) and source else None
            if pattern_kind == "Time":
                topology.time_source = instance_by_node.get(source_node)
            try:
                pattern_file, pattern_line, pattern_col = _position(locations, pattern["aNode"]["astNodeId"])
                _, source_line, source_col = _position(locations, pattern["ast"]["source"]["astNodeId"])
            except (KeyError, TypeError):
                continue
            topology.patterns.append(Pattern(
                pattern_kind, instance_by_node.get(source_node), pattern_file, pattern_line, pattern_col,
                source_line, source_col, bool(pattern.get("ast", {}).get("targets"))))
        for member in topology_defs.get(node_id, {}).get("members", []):
            (kind, wrapper), = member[1].items()
            if kind == "SpecTlmPacketSet":
                _, set_id = _node(wrapper)
                topology.packet_sets.append(_position(locations, set_id))
        topologies[name] = topology

    return Model(components, instances, topologies, files, port_defs)


def _collect_node_data(tree, out: Dict[int, dict]) -> None:
    """Map every AST node id to its data"""
    if isinstance(tree, dict):
        node = tree.get("AstNode")
        if isinstance(node, dict) and "id" in node and isinstance(node.get("data"), dict):
            out[node["id"]] = node["data"]
        for value in tree.values():
            _collect_node_data(value, out)
    elif isinstance(tree, list):
        for value in tree:
            _collect_node_data(value, out)


def _expr_text(data: dict) -> Optional[str]:
    """Dotted name of an expression that is a plain (possibly qualified) identifier"""
    if "ExprIdent" in data:
        return data["ExprIdent"].get("value")
    if "ExprDot" in data:
        dot = data["ExprDot"]
        try:
            left = _expr_text(dot["e"]["AstNode"]["data"])
            return f"{left}.{dot['id']['AstNode']['data']}" if left else None
        except (KeyError, TypeError):
            return None
    return None


def _collect_node_names(tree, out: Dict[int, str]) -> None:
    """Map every named AST node to its name"""
    if isinstance(tree, dict):
        node = tree.get("AstNode")
        if isinstance(node, dict) and isinstance(node.get("data"), dict) and isinstance(node["data"].get("name"), str):
            out[node["id"]] = node["data"]["name"]
        for value in tree.values():
            _collect_node_names(value, out)
    elif isinstance(tree, list):
        for value in tree:
            _collect_node_names(value, out)


def _entry_names(mapping: dict, node_names: Dict[int, str]) -> List[str]:
    """Names of the commands, events, channels or parameters in an analysis map"""
    found = []
    for entry in mapping.values():
        # Commands are wrapped in a variant ({"NonParam": {...}}); the others are not
        candidates = [entry] if "aNode" in entry else [v for v in entry.values() if isinstance(v, dict)]
        for candidate in candidates:
            node_id = candidate.get("aNode", {}).get("astNodeId")
            if node_id in node_names:
                found.append(node_names[node_id])
    return sorted(found)
