"""Builder for generated simulation deployments: `fprime-wsts build`.

An overlay is an ordinary F Prime project, built with `fprime-util generate` (CMake's
configure step) and `fprime-util build`. This command runs the two for a deployment or for
every element of a system, and decides what the first one has to do:

- no build directory yet: configure;
- a build directory this command configured with the same settings: build only
  (`fprime-util generate` refuses an existing directory, and CMake picks up changed
  CMake files by itself);
- the settings a build directory caches have changed (`cmake.cache` of the manifest, values
  carried over from the flight project, the `-D` options): configure again from nothing,
  because a `set(... CACHE ...)` does not change what a build directory has cached;
- the flight software was moved to another version (a submodule of the simulation project):
  configure every element again, because dictionaries carry the versions of when they were
  configured;
- a build directory left by a configure step that failed: configure again.

The whole output of each element goes to a log, and the lines that matter of a failed
build are in the summary.
"""

from __future__ import annotations

import configparser
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

from .fpp import WstsError

STAMP = "wsts-build.json"  # in the build directory: the settings it was configured with

MOVED = "the flight software is at another version than when"

ERROR_PATTERNS = [
    re.compile(r": (fatal )?error:|^error:|: Error:"),                                            # compiler, FPP tools
    re.compile(r"undefined reference|multiple definition|cannot find -l|ld returned|collect2:"),  # linker
    re.compile(r"CMake Error|Configuring incomplete|not available to deployment|\[ERROR\]"),      # CMake, fprime-util
    re.compile(r"No such file or directory"),
]
NOISE = re.compile(r"CMakeExecutionException|ninja: build stopped")
ERROR_LINES = 20
CMAKE_MESSAGE_LINES = 25


def elements_of(directory: Path) -> List[Tuple[str, Path]]:
    """(name, overlay directory) of what a generated directory holds: the elements of a
    system, or the one deployment"""
    from .system import SYSTEM_FILE

    directory = Path(directory).resolve()
    if (directory / SYSTEM_FILE).is_file():
        description = json.loads((directory / SYSTEM_FILE).read_text())
        return [(element["name"], directory / element["directory"]) for element in description["elements"]]
    if (directory / "wsts-report.json").is_file():
        return [(directory.name, directory)]
    raise WstsError(f"{directory} is not a generated simulation deployment or system (no wsts-report.json or "
                    f"{SYSTEM_FILE}): give the directory `fprime-wsts generate` wrote, or the manifest")


def build_directories(directory: Path) -> List[Path]:
    return sorted(p for p in Path(directory).glob("build-fprime-automatic-*") if p.is_dir())


def configured(build_directory: Path) -> bool:
    """Whether CMake finished configuring a build directory"""
    return (build_directory / "CMakeCache.txt").is_file() and any(
        (build_directory / name).is_file() for name in ("build.ninja", "Makefile"))


def flight_versions(directory: Path) -> Dict[str, str]:
    """The commit of each flight project of an overlay's simulation project that is a submodule of it.
    F Prime writes versions into the dictionary when a build is configured, so a build directory is of
    one version. A sandbox is left out: it changes all the time, and is another path in the overlay."""
    from .flight import flight_projects, submodule_of
    from .toolkit import _git

    try:
        simulation = json.loads((directory / "wsts-report.json").read_text()).get("simulation_project")
    except (OSError, ValueError):
        return {}
    ini = configparser.ConfigParser()
    try:
        ini.read(directory / "settings.ini")
        locations = ini.get("fprime", "library_locations", fallback="")
    except configparser.Error:
        return {}
    if not simulation:
        return {}
    sim = (directory / simulation).resolve()
    used = {(directory / location.strip()).resolve() for location in locations.split(":") if location.strip()}
    versions = {}
    for name, project in flight_projects(sim).items():
        checkout = submodule_of(sim, project) if project in used else None
        if checkout is not None:
            versions[name] = _git(["rev-parse", "HEAD"], checkout, check=False)
    return versions


def flight_moved(directory: Path) -> bool:
    """Whether a build directory was configured with another version of the flight software"""
    now = flight_versions(directory)
    for build_directory in build_directories(directory):
        try:
            had = json.loads((build_directory / STAMP).read_text()).get("flight")
        except (OSError, ValueError):
            continue
        if had is not None and now and had != now:
            return True
    return False


def settings(directory: Path, options: List[str]) -> dict:
    """What a build directory caches when it is configured, and does not read again: the
    cache entries the overlay's root CMakeLists.txt sets, the CMake options of its
    settings.ini, the options given when configuring, and the version of the flight software"""
    root = directory / "CMakeLists.txt"
    cached = re.findall(r"(?m)^\s*set\(.*\bCACHE\b.*$", root.read_text(errors="replace")) if root.is_file() else []
    ini = directory / "settings.ini"
    text = "\n".join([*cached, ini.read_text(errors="replace") if ini.is_file() else "", *options])
    found = {"options": list(options), "digest": hashlib.sha256(text.encode()).hexdigest()}
    flight = flight_versions(directory)
    return {**found, "flight": flight} if flight else found


def plan(directory: Path, options: List[str], fresh: Union[bool, str] = False) -> Tuple[str, str]:
    """What the configure step has to do for an overlay: ("configure" | "reconfigure" |
    "keep", the reason). `fresh` may be the reason to configure again"""
    existing = build_directories(directory)
    if not existing:
        return "configure", "no build directory yet"
    if fresh:
        return "reconfigure", fresh if isinstance(fresh, str) else "--fresh"
    for build_directory in existing:
        if not configured(build_directory):
            return "reconfigure", f"{build_directory.name} was left by a configure step that did not finish"
    wanted = settings(directory, options)
    for build_directory in existing:
        stamp = build_directory / STAMP
        if not stamp.is_file():
            return "keep", (f"{build_directory.name} was configured outside `fprime-wsts build` and is used as it is "
                            "(--fresh configures it again)")
        try:
            had = json.loads(stamp.read_text())
        except ValueError:
            had = {}
        if had != wanted:
            if had.get("flight") != wanted.get("flight") and had.get("digest") == wanted["digest"]:
                return "reconfigure", f"{MOVED} {build_directory.name} was configured"
            what = "the -D options" if had.get("options") != wanted["options"] else \
                "the cached settings of the overlay (cmake.cache, values carried over from flight, settings.ini)"
            return "reconfigure", f"{what} changed since {build_directory.name} was configured"
    return "keep", "configured with the same settings"


def error_lines(log: Path) -> List[str]:
    """The lines of a build log that say what went wrong, in order, without repeats"""
    found: List[str] = []
    try:
        lines = log.read_text(errors="replace").splitlines()
    except OSError:
        return found
    for number, line in enumerate(lines):
        line = line.rstrip()
        if NOISE.search(line) or not any(pattern.search(line) for pattern in ERROR_PATTERNS):
            continue
        # CMake says where on the line that matches, and what on the lines below it
        for shown in [line, *(_cmake_message(lines[number + 1:]) if "CMake Error" in line else [])]:
            if shown not in found:
                found.append(shown)
    return found[:ERROR_LINES]


def _cmake_message(lines: List[str]) -> List[str]:
    """The text of a CMake error, from the lines after its first: up to the call stack, the next
    message or a line that is not indented"""
    message: List[str] = []
    for line in lines[:CMAKE_MESSAGE_LINES]:
        text = line.strip()
        if re.match(r"Call Stack|CMake (Error|Warning)|-- ", text) or (text and not line.startswith(" ")):
            break
        if text and not re.fullmatch(r"\(message\):", text):
            message.append(line.rstrip())
    return message


#: Header of the C and C++ names that code most often uses without including it. g++ names the header
#: itself in most cases; this is for other compilers
MISSING_NAMES = {**dict.fromkeys(("memcpy", "memset", "memcmp", "memmove", "strlen", "strcmp", "strncmp", "strcpy", "strncpy"),
                                 "cstring"),
                 **dict.fromkeys(("printf", "snprintf", "fprintf", "sscanf"), "cstdio"),
                 **dict.fromkeys(("malloc", "free", "abort", "atoi", "strtol", "strtoul"), "cstdlib"),
                 **dict.fromkeys(("uint8_t", "uint16_t", "uint32_t", "uint64_t", "int8_t", "int16_t", "int32_t", "int64_t"),
                                 "cstdint")}
QUOTED = r"[\u2018'`]([^\u2019'`]+)[\u2019'`]"
UNDECLARED = re.compile(rf"^(\S[^:]*):\d+:\d+: error: (?:{QUOTED} was not declared|{QUOTED} does not name a type|"
                        rf"use of undeclared identifier {QUOTED}|unknown type name {QUOTED})")
DEFINED_IN = re.compile(rf"^(\S[^:]*):\d+:\d+: note: .*{QUOTED} is defined in header [\u2018'`]<([\w./]+)>")
OTHER_TOOLS = re.compile(r"fpp-tools version incompatible\. Found v?([\w.]+?), expected v?([\w.]+?)\.*(?:\s|$)")
NO_HEADER = re.compile(r"^(\S[^:]*):\d+:\d+: fatal error: '?([\w./+-]+)'?(?: file not found|: No such file or directory)")


def remedies(log: Path, directory: Path) -> List[str]:
    """The manifest entries that settle the errors of a build log that have one. Only for flight code:
    an error in the generated code or in the simulation project is not a matter of the manifest."""
    from . import hostcheck

    try:
        lines = log.read_text(errors="replace").splitlines()
        requirements = json.loads((directory / "wsts-report.json").read_text()).get("host_requirements", {})
        settings_ini = (directory / "settings.ini").read_text(errors="replace")
    except (OSError, ValueError):
        return []
    for line in lines:
        other = OTHER_TOOLS.search(line)
        if other:
            framework = re.search(r"(?m)^framework_path:\s*(\S+)", settings_ini)
            pins = (directory / framework.group(1)).resolve() / "requirements.txt" if framework else "its F Prime's requirements.txt"
            return [f"the F Prime release of this flight project builds with FPP tools {other.group(2)}, and those on PATH are "
                    f"{other.group(1)}. Install its own in a virtual environment (pip install -r {pins}) and build with that one "
                    "active; for one element of a system, name it:\n  fprime-wsts build <system> --tools <element>=<virtual environment>"]
    if "flight_project" not in requirements:
        return []
    flight = (directory / requirements["flight_project"]).resolve()
    shims = hostcheck.shim_headers()

    def module_of(file: str) -> Optional[str]:
        path = Path(file).resolve()
        if flight not in path.parents:
            return None
        for parent in path.parents:
            if (parent / "CMakeLists.txt").is_file():
                return parent.relative_to(flight).as_posix() if parent != flight else None
            if parent == flight:
                return None
        return None

    includes: Dict[str, List[str]] = {}
    found: List[str] = []
    for line in lines:
        defined, undeclared, absent = DEFINED_IN.match(line), UNDECLARED.match(line), NO_HEADER.match(line)
        if defined or undeclared:
            header = defined.group(3) if defined else MISSING_NAMES.get(next(g for g in undeclared.groups()[1:] if g))
            module = module_of((defined or undeclared).group(1))
            if header and module and header not in includes.setdefault(module, []):
                includes[module].append(header)
        elif absent:
            file, header = absent.groups()
            module = module_of(file)
            if module is None:
                continue
            if header in shims:
                fix = f"{module} includes <{header}>, which the toolkit's shim provides. In the manifest:\n  shims: [{shims[header]}]"
            else:
                fix = (f"{module} includes {header}, which this machine does not have. Install its package; or, for a header of "
                       f"the target's sysroot, write host/include/{header} in the simulation project with what the code uses "
                       "from it, a host.cmake beside the manifest with\n"
                       "  include_directories(\"${CMAKE_CURRENT_LIST_DIR}/host/include\")\n"
                       "and in the manifest:\n  cmake:\n    include_early: [host.cmake]")
            if fix not in found:
                found.append(fix)
    for module, headers in includes.items():
        if headers:
            flags = ", ".join(f'"-include {header}"' for header in headers)
            found.append(f"{module} relies on another header to include {', '.join(f'<{h}>' for h in headers)}, as the flight "
                         f"compiler's do. In the manifest:\n  cmake:\n    cxx_flags:\n      {module}: [{flags}]")
    return found


def tools_environment(directory: str) -> Tuple[str, Dict[str, str]]:
    """The `fprime-util` of a virtual environment, and the environment variables to run it with: it
    finds the FPP tools, CMake and Python on PATH. Each F Prime release has tools of its own, and a build
    refuses those of another."""
    root = Path(directory).expanduser().resolve()
    executable = root / "bin" / "fprime-util"
    if not executable.is_file():
        raise WstsError(f"{root} has no bin/fprime-util: give a virtual environment with the F Prime tools an element's "
                        "flight project pins (pip install -r <its F Prime checkout>/requirements.txt)")
    env = {**os.environ, "PATH": os.pathsep.join([str(root / "bin"), os.environ.get("PATH", "")]), "VIRTUAL_ENV": str(root)}
    env.pop("PYTHONHOME", None)
    return str(executable), env


def _run(command: List[str], cwd: Path, log, quiet: bool, env: Optional[Dict[str, str]] = None) -> int:
    log.write(f"$ (cd {cwd} && {' '.join(command)})\n")
    log.flush()
    process = subprocess.Popen(command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                               errors="replace", env=env)
    try:
        for line in process.stdout:
            log.write(line)
            if not quiet:
                sys.stdout.write(line)
                sys.stdout.flush()
    except KeyboardInterrupt:
        process.terminate()
        process.wait()
        raise
    return process.wait()


def binary_of(directory: Path) -> Optional[Path]:
    found = sorted(p for p in directory.glob("build-artifacts/*/*/bin/*") if p.is_file() and os.access(p, os.X_OK))
    return found[0] if found else None


def configure_element(name: str, directory: Path, log: Path, fresh: Union[bool, str] = False,
                      defines: Optional[List[str]] = None, quiet: bool = False,
                      executable: str = "fprime-util", echo: bool = True, env: Optional[Dict[str, str]] = None) -> dict:
    """Configure one overlay when needed. Returns the start of its part of the summary. `echo`:
    print the output too, unless `quiet`"""
    report = json.loads((directory / "wsts-report.json").read_text())
    # Options the generator says must be given when configuring (what project() caches), then the caller's
    options = [*report.get("configure_options", []), *(f"-D{define}" for define in defines or [])]
    action, reason = plan(directory, options, fresh)
    result = {"directory": str(directory), "configure": action, "reason": reason, "log": str(log), "exit_code": 0}
    started = time.monotonic()
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("w") as out:
        if action != "keep":
            if not quiet:
                print(f"{name}: configuring ({reason})", flush=True)
            command = [executable, "generate", *(["-f"] if action == "reconfigure" else []), *options]
            result["exit_code"] = _run(command, directory, out, quiet or not echo, env)
            result["stage"] = "configure"
            if result["exit_code"] == 0:
                wanted = settings(directory, options)
                for build_directory in build_directories(directory):
                    (build_directory / STAMP).write_text(json.dumps(wanted, indent=2) + "\n")
        elif not quiet:
            print(f"{name}: not configuring again ({reason})", flush=True)
    result["seconds"] = round(time.monotonic() - started, 1)
    return result


def build_element(name: str, directory: Path, log: Path, result: dict, jobs: Optional[int] = None,
                  quiet: bool = False, executable: str = "fprime-util", env: Optional[Dict[str, str]] = None) -> dict:
    """Build one overlay that configure_element() has configured, whose `result` this completes"""
    started = time.monotonic()
    if result["exit_code"] == 0:
        if not quiet:
            print(f"{name}: building", flush=True)
        with log.open("a") as out:
            command = [executable, "build", *(["-j", str(jobs)] if jobs else [])]
            result["exit_code"] = _run(command, directory, out, quiet, env)
            result["stage"] = "build"
    result["seconds"] = round(result["seconds"] + time.monotonic() - started, 1)
    if result["exit_code"] == 0:
        binary = binary_of(directory)
        result["binary"] = str(binary) if binary else None
    else:
        result["errors"] = error_lines(log)
        result["remedies"] = remedies(log, directory)
    return result


def build(directory: Path, jobs: Optional[int] = None, fresh: bool = False, only: Optional[List[str]] = None,
          defines: Optional[List[str]] = None, quiet: bool = False, keep_going: bool = False,
          tools: Optional[List[str]] = None) -> dict:
    """Build a generated deployment, or the elements of a generated system one after
    another. Stops at the first element that fails unless `keep_going`. The configure steps of
    several elements run side by side, before the first build: each keeps about two processors
    busy, where a build uses all it is given. `tools`: ELEMENT=VENV, the virtual environment an
    element is built with in place of the tools on PATH."""
    directory = Path(directory).resolve()
    elements = elements_of(directory)
    system = len(elements) > 1 or elements[0][1] != directory
    names = [name for name, _ in elements]
    for name in only or []:
        if name not in names:
            raise WstsError(f"--element {name}: not an element of {directory}"
                            + (f" (elements: {', '.join(names)})" if system else ", which is a single deployment"))
    own_tools = {}
    for given in tools or []:
        name, separator, environment = given.partition("=")
        if not separator or not environment or name not in names:
            raise WstsError(f"--tools {given}: expected ELEMENT=VENV, with one of the elements {', '.join(names)}")
        own_tools[name] = tools_environment(environment)
    executable = shutil.which("fprime-util")
    if executable is None and any(name not in own_tools for name in only or names):
        raise WstsError("fprime-util was not found on PATH: activate the virtual environment the F Prime tools are "
                        "installed in (pip install -r <the F Prime checkout of your flight project>/requirements.txt)")
    for define in defines or []:
        if "=" not in define or not define.split("=", 1)[0]:
            raise WstsError(f"-D {define}: expected NAME=VALUE")
    if not fresh and any(flight_moved(element_directory) for name, element_directory in elements
                         if not only or name in only):
        # All of them: a configure step also writes the version of the simulation project, and the
        # GDS merges the dictionaries of one state of it only
        fresh = f"{MOVED} the system was configured" if system else f"{MOVED} it was configured"
    chosen = [(name, element_directory,
               directory / "wsts-logs" / name / "build.log" if system else directory / "wsts-logs" / "build.log")
              for name, element_directory in elements if not only or name in only]
    workers = max(1, min(len(chosen), (jobs or os.cpu_count() or 1) // 2))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        # Side by side, their output would be mixed up: it is in the logs then
        steps = {name: pool.submit(configure_element, name, element_directory, log, fresh, defines, quiet,
                                   own_tools.get(name, (executable, None))[0], echo=workers == 1,
                                   env=own_tools.get(name, (executable, None))[1])
                 for name, element_directory, log in chosen}
        configured_elements = {name: step.result() for name, step in steps.items()}
    summary: Dict[str, dict] = {}
    for name, element_directory, log in chosen:
        summary[name] = build_element(name, element_directory, log, configured_elements[name], jobs, quiet,
                                      *own_tools.get(name, (executable, None)))
        if summary[name]["exit_code"] != 0 and not keep_going:
            break
    result = {"output": str(directory), "ok": all(r["exit_code"] == 0 for r in summary.values()) and bool(summary),
              "elements": summary}
    if system and result["ok"]:
        # Elements built at different times carry different versions, which only shows when
        # the GDS is started on their merged dictionary: say so now, with the way out
        from .runner import built_dictionaries, dictionary_mismatch, in_gds_dictionary, wire_mismatch
        from .system import SYSTEM_FILE

        description = json.loads((directory / SYSTEM_FILE).read_text())
        merged = {element["name"] for element in description["elements"] if in_gds_dictionary(element)}
        dictionaries = built_dictionaries(directory, description)
        mismatch = dictionary_mismatch({name: path for name, path in dictionaries.items() if name in merged}, directory)
        warnings = wire_mismatch(dictionaries, description.get("links", []))
        if mismatch and "--permissive" not in description.get("merge", []):
            warnings.insert(0, mismatch)
        if warnings:
            result["warnings"] = warnings
    return result


def build_cli(args) -> int:
    target = Path(args.target).resolve()
    if target.is_file():
        directory = _generate(target, args)
    elif target.is_dir():
        directory = target
    else:
        raise WstsError(f"{target} not found: give a generated directory, or a manifest to generate from first")
    jobs = args.jobs if args.jobs else os.cpu_count()
    result = build(directory, jobs=jobs, fresh=args.fresh, only=args.element, defines=args.define, quiet=args.json,
                   keep_going=args.keep_going, tools=args.tools)
    if args.json:
        print(json.dumps(result, indent=2))
    stream = sys.stdout if not args.json else sys.stderr
    for name, element in result["elements"].items():
        if element["exit_code"] == 0:
            if not args.json:
                print(f"{name}: built in {element['seconds']} s: {element['binary']}")
            continue
        print(f"{name}: {element['stage']} failed (exit code {element['exit_code']}); the whole output is in "
              f"{element['log']}", file=stream)
        for line in element["errors"]:
            print(f"  {line}", file=stream)
        for remedy in element["remedies"]:
            print("fix: " + remedy.replace("\n", "\n  "), file=stream)
    skipped = [name for name, _ in elements_of(directory) if name not in result["elements"]
               and (not args.element or name in args.element)]
    if skipped:
        print(f"not built after that failure: {', '.join(skipped)} (--keep-going builds the others anyway)", file=stream)
    for warning in result.get("warnings", []):
        print(f"warning: {warning}", file=stream)
    if result["ok"] and not args.json:
        print(f"Run it with: fprime-wsts run {directory} --gds")
    return 0 if result["ok"] else 1


def _generate(manifest: Path, args) -> Path:
    """`fprime-wsts generate` on a manifest, as the first step of a build. Its report goes
    to standard error when the build's own output is JSON."""
    import argparse
    import contextlib

    from .cli import cmd_generate

    options = argparse.Namespace(manifest=str(manifest), project=args.project, output=None, check=False, json=False)
    with contextlib.redirect_stdout(sys.stderr if args.json else sys.stdout):
        cmd_generate(options, hint=False)
    return options.result_output
