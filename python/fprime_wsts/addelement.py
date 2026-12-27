"""One more computer in a simulation project that is there: `fprime-wsts add-element SIM [SOURCE]`.

`fprime-wsts init` sets up the computers a simulation starts with. This adds one later: its flight
software as a git submodule at the version it runs, a starter manifest from the same survey, and
its entry in the system manifest, with the link to the computer it talks to when flight software
leaves one pair of ends for it. A project of one computer (`wsts.yaml`) becomes a system of two.

The manifests that are there are the user's: they are edited as text, so that their comments and
layout stay, and only when the result reads as what was there plus the addition. What cannot be
placed so is printed, to add by hand. Nothing is written before the new computer has been read.
"""

from __future__ import annotations

import copy
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

from . import fpp, infer, survey
from .flight import (Clone, _fetch, clone_beside, describe, flight_projects, is_repository_url, project_of,
                     resolve_ref, set_version, submodule_of)
from .fpp import WstsError
from .manifest import DEFAULT_CATALOG, Manifest, load_catalog, load_manifest, read_yaml, sandboxes
from .system import ELEMENT_NAME, FIRST_BRIDGE_PORT, SystemManifest, load_system, parse_system
from .toolkit import _git, add_submodule, public_url


@dataclass
class Element:
    """A computer of the system as it is before the addition"""
    name: str
    file: Path
    manifest: Optional[Manifest] = None
    #: The survey's analysis of its deployment, and why there is none
    analysis: Optional[dict] = None
    unread: str = ""


@dataclass
class Project:
    """The simulation project: its system manifest, or the one deployment manifest it has"""
    root: Path
    system: Optional[Path]
    elements: List[Element]
    spec: Optional[SystemManifest] = None


@dataclass
class Software:
    """The flight software of the new computer"""
    #: Its flight project, as the manifest names it, and where that is read (a sandbox, or the same)
    project: Path
    read: Path
    how: str
    #: A repository this command cloned: to register as a submodule, or to take back
    clone: Optional[Clone] = None
    #: Another checkout of a repository that is there: the first one, and the new one's directory
    beside: Optional[Tuple[Path, Path]] = None


@dataclass
class Addition:
    name: str
    entry: dict
    #: Lines under the element's entry that are comments
    remarks: List[str] = field(default_factory=list)
    link: Optional[dict] = None
    #: The bus it joins, and its end there
    bus: Optional[Tuple[str, str]] = None
    link_remarks: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)


# ----------------------------------------------------------------------
# What is there
# ----------------------------------------------------------------------


def open_project(path: Path) -> Project:
    path = Path(path).resolve()
    if not path.exists():
        raise WstsError(f"{path} does not exist: give the simulation project. `fprime-wsts init` starts one")
    root = path if path.is_dir() else path.parent
    files = [path] if path.is_file() else sorted([*root.glob("*.yaml"), *root.glob("*.yml")])
    systems = [f for f in files if survey.manifest_kind(f) == "system"]
    deployments = [f for f in files if project_of(f)]
    if len(systems) > 1:
        raise WstsError(f"{root} has several system manifests: name the one to add to ({', '.join(str(f) for f in systems)})")
    if systems:
        spec = load_system(systems[0])
        return Project(root, systems[0], [Element(e.name, e.manifest) for e in spec.elements], spec)
    if len(deployments) > 1:
        raise WstsError(f"{root} has several deployment manifests and no system manifest: name the one that the new computer "
                        f"joins ({', '.join(str(f) for f in deployments)})")
    if not deployments:
        raise WstsError(f"{path} is not a simulation project: no manifest there names a flight project (`project:`). "
                        "`fprime-wsts init` starts one")
    if (root / "wsts-system.yaml").exists():
        raise WstsError(f"{root / 'wsts-system.yaml'} exists: give the simulation project, {root}, to add to that system")
    deployment = str(read_yaml(deployments[0]).get("deployment", ""))
    return Project(root, None, [Element(survey.element_name(Path(deployment).name), deployments[0])])


def analyse(project: Path, deployment: str, trial: bool = False) -> dict:
    """The survey's analysis of one deployment, by its directory in the flight project"""
    catalog = {component: s.name for s in load_catalog(DEFAULT_CATALOG) for component in s.replaces}
    settings = fpp.read_settings(project)
    return survey.analyse(settings.project_root, settings, (settings.project_root / deployment).resolve(), catalog, trial)


def read_elements(elements: List[Element]) -> None:
    """The manifest and the analysis of each computer that is there. One that cannot be read is no
    reason not to add another: `unread` says why"""
    seen: Dict[Tuple[Path, str], dict] = {}
    for element in elements:
        try:
            element.manifest = load_manifest(element.file)
            root = element.manifest.project_root()
            if root is None:
                raise WstsError("its manifest names no flight project")
            key = (root, element.manifest.deployment)
            if key not in seen:
                seen[key] = analyse(*key)
            if "topology" not in seen[key]:
                raise WstsError(seen[key].get("model_error", "no topology"))
            element.analysis = seen[key]
        except (WstsError, OSError) as error:
            element.unread = str(error).split("\n")[0]


# ----------------------------------------------------------------------
# The flight software of the new computer
# ----------------------------------------------------------------------


def _same_repository(a: str, b: str) -> bool:
    plain = lambda url: re.sub(r"(\.git)?/*$", "", public_url(url))  # noqa: E731
    return bool(a) and plain(a) == plain(b)


def find_software(project: Project, source: Optional[str], ref: Optional[str]) -> Software:
    """The checkout the new computer is simulated from: one that is there, or a clone"""
    sim = project.root
    known = flight_projects(sim)
    used = sandboxes(sim)
    if source is None:
        if len(known) != 1:
            raise WstsError(f"{sim} simulates {len(known)} flight projects: say which the new computer is from "
                            f"({', '.join(known)}), or give another repository" if known else
                            f"no manifest in {sim} itself names a flight project: give the new computer's repository")
        found = next(iter(known.values()))
    elif is_repository_url(source):
        found = next((path for path in known.values() if (top := submodule_of(sim, path))
                      and _same_repository(_git(["config", "--get", "remote.origin.url"], top, check=False), source)), None)
    else:
        # As one gives a path, or as the manifests write it
        given = [p for p in (Path(source).resolve(), (sim / source).resolve()) if p.is_dir()]
        if not given:
            raise WstsError(f"{source} is neither the URL of a git repository nor a directory")
        found = next((p for p in given if p in known.values()), given[0])
    if found is None or (ref and submodule_of(sim, found) is None):
        # Not there yet, or a checkout used in place, whose version is not this project's to choose
        clone = Clone(source if found is None else str(found), ref, sim, existing=True)
        try:
            root = clone.fetch()
        except BaseException:
            clone.discard()
            raise
        return Software(root, root, f"{public_url(clone.url)} at {describe(clone.path)} ({clone.how})", clone)
    if not found.is_dir() or not (found / "settings.ini").is_file():
        raise WstsError(f"{found} is not an F Prime project root (no settings.ini). If it is a submodule that is not checked "
                        f"out: git -C {sim} submodule update --init --recursive")
    checkout = submodule_of(sim, found)
    if ref and found not in known.values():
        set_version(sim, str(found), found, ref)  # a submodule added by hand, that nothing is simulated from yet
    elif ref and not _is_at(checkout, ref):
        path = checkout.with_name(f".{checkout.name}-new")  # named when the element is
        shutil.rmtree(path, ignore_errors=True)
        try:
            own = clone_beside(checkout, path, found, ref)
        except BaseException:
            shutil.rmtree(path, ignore_errors=True)
            raise
        return Software(own, own, f"{describe(path)}, in a checkout of its own", beside=(checkout, path))
    read = used.get(found, found)
    how = describe(read) + (" (a sandbox on this machine)" if read != found else "")
    if found in known.values():
        how += ", the checkout that is simulated already"
    return Software(found, read, how)


def _is_at(checkout: Path, ref: str) -> bool:
    head = _git(["rev-parse", "HEAD"], checkout)
    try:
        return resolve_ref(checkout, ref) == head
    except WstsError:
        _fetch(checkout)  # a version released since: known after this, or said to be unknown by the clone
        return False


def choose_deployment(project: Project, software: Software, wanted: Optional[str]) -> Path:
    """The deployment of the new computer: the one named, or the only one that is not simulated"""
    settings = fpp.read_settings(software.read)
    if not (settings.framework_path / "cmake").is_dir():
        raise WstsError(f"{settings.framework_path}: the framework of {software.read} is not checked out: git submodule update "
                        "--init --recursive")
    root = settings.project_root
    found = survey.find_deployments(root, settings)
    name = lambda d: d.relative_to(root).as_posix()  # noqa: E731
    if not found:
        raise WstsError(f"{software.read} has no deployment: a deployment is a directory with a Top/ (or another directory "
                        "its CMakeLists.txt adds) that defines a topology")
    if wanted:
        matches = [d for d in found if wanted.rstrip("/") in (d.name, name(d))]
        if len(matches) != 1:
            raise WstsError(f"--deployment {wanted}: " + ("several have that name, give the path" if matches else
                                                          "not a deployment of the flight project")
                            + f" ({', '.join(map(name, matches or found))})")
        return matches[0]
    taken = set()
    if software.clone is None:
        origin = software.project
        if software.beside:
            origin = software.beside[0] / software.project.relative_to(software.beside[1])
        for element in project.elements:
            of = project_of(element.file) if element.file.is_file() else None
            if of and of[1] == origin:
                taken.add((root / str(read_yaml(element.file).get("deployment", ""))).resolve())
    left = [d for d in found if d.resolve() not in taken]
    if len(left) == 1:
        return left[0]
    if left:
        raise WstsError(f"{software.read} has {len(left)} deployments that are not simulated: name the new computer's with "
                        f"--deployment ({', '.join(map(name, left))})")
    raise WstsError(f"every deployment of {software.read} is simulated already ({', '.join(map(name, found))}). To add another "
                    "computer that runs one of them, name it with --deployment")


def choose_name(project: Project, wanted: Optional[str], deployment: str, flight: str, reused: bool) -> str:
    taken = {e.name for e in project.elements} | {link.name for link in (project.spec.links if project.spec else [])}
    free = lambda n: n not in taken and (reused or not (project.root / f"{n}.yaml").exists())  # noqa: E731
    if wanted:
        if not ELEMENT_NAME.fullmatch(wanted):
            raise WstsError(f"--name {wanted}: an element's name is an identifier (letters, digits, '_')")
        if not free(wanted):
            raise WstsError(f"--name {wanted}: " + ("already an element or a link of the system" if wanted in taken else
                                                    f"{project.root / (wanted + '.yaml')} exists"))
        return wanted
    base = survey.element_name(deployment)
    other = survey.element_name(flight)
    for name in [base, *([other] if not reused else []), *(f"{base}{n}" for n in range(2, 1000))]:
        if ELEMENT_NAME.fullmatch(name) and free(name):
            return name
    raise WstsError(f"no name for the new computer from its deployment, '{deployment}': give one with --name")


# ----------------------------------------------------------------------
# Its place in the system
# ----------------------------------------------------------------------


def _is_end(instance: str, named: str) -> bool:
    return instance == named or instance.endswith("." + named)


def free_ends(analysis: dict, name: str, spec: Optional[SystemManifest], manifest: Optional[Manifest]) -> List[dict]:
    """The byte stream drivers of a computer that nothing answers yet: no ground link, no end of a
    link, not kept, without a device model"""
    used = [end for link in (spec.links if spec else []) for element, end in link.ends if element == name]
    if manifest is not None:
        used += [*manifest.keep, *(model.endpoint for model in manifest.models), *([manifest.ground_relay] if manifest.ground_relay else [])]
    return [h for h in analysis.get("hardware", []) if h.get("bytestream_role") in ("hub", "device")
            and not any(_is_end(h["instance"], name) for name in used)]


def _short(instance: str) -> str:
    return instance.rsplit(".", 1)[-1]


def place_link(project: Project, addition: Addition, analysis: dict, sibling: Optional[Element], models: bool) -> None:
    """The link of the new computer: the bus that others with its manifest are on, or the one pair of
    hub drivers that is left. Otherwise the drivers there are, for the user to pair"""
    name, spec = addition.name, project.spec
    if sibling is not None and spec is not None:
        for link in spec.links:
            end = next((instance for board, instance in link.boards if board == sibling.name), None)
            if link.kind == "bus" and end:
                addition.bus = (link.name, f"{name}.{end}")
                return
    mine = free_ends(analysis, name, None, sibling.manifest if sibling else None)
    theirs = [(e, h) for e in project.elements if e.analysis for h in free_ends(e.analysis, e.name, spec, e.manifest)]
    hubs, their_hubs = ([h for h in mine if h["bytestream_role"] == "hub"],
                        [(e, h) for e, h in theirs if h["bytestream_role"] == "hub"])
    if len(hubs) == 1 and len(their_hubs) == 1:
        element, end = their_hubs[0]
        taken = {name, *(e.name for e in project.elements), *(link.name for link in (spec.links if spec else []))}
        called = next(n for n in ["hub", f"{name}Hub", *(f"{name}Hub{i}" for i in range(2, 100))] if n not in taken)
        addition.link = {"name": called, "a": f"{element.name}.{_short(end['instance'])}", "b": f"{name}.{_short(hubs[0]['instance'])}"}
        return
    listed = [f"{e.name}.{h['instance']} ({h['component']})" for e, h in theirs]
    own = [f"{name}.{h['instance']} ({h['component']})" for h in mine]
    addition.link_remarks = [f"# TODO: link {name} to the computer it talks to:",
                             f"#   - {{name: {name}Link, a: <element>.<instance>, b: {name}.<instance>}}",
                             f"# Its byte stream drivers: {', '.join(own) or 'none found'}",
                             f"# Those of the others that have no link or model: {', '.join(listed) or 'none found'}"]
    if models and own:
        addition.link_remarks.append(f"# Take the device model of the one that is linked out of {name}.yaml")


def _framework(project: Path) -> str:
    return describe(fpp.read_settings(project).framework_path)


def _hex(window: Tuple[int, int]) -> str:
    return f"[0x{window[0]:08X}, 0x{window[1]:08X}]"


def outside_gds(project: Project, ground: str, analysis: dict, read: Path) -> str:
    """Why the GDS cannot have the new computer's dictionary merged with the others', if it cannot"""
    merged = {e.name for e in project.spec.elements if e.gds} if project.spec else {e.name for e in project.elements}
    for element in project.elements:
        if element.name not in merged or element.analysis is None:
            continue
        if any(a[0] <= b[1] and b[0] <= a[1] for a in analysis["id_blocks"] for b in element.analysis["id_blocks"]):
            return f"its flight IDs are also {element.name}'s"
        if element.name == ground:
            mine, theirs = _framework(read), _framework(element.manifest.project_root())
            if mine != theirs:
                return f"it is built with F Prime {mine}, and {ground} with {theirs}"
    return ""


def place_ids(project: Project, addition: Addition, analysis: dict) -> None:
    """Say when another computer's `ids` window covers the new one's flight IDs"""
    if not analysis.get("id_range") or project.spec is None:
        return
    first, last = (int(value, 16) for value in analysis["id_range"])
    for element in project.spec.elements:
        if element.ids and element.gds and element.ids[0] <= last and first <= element.ids[1]:
            addition.remarks.append(f"# TODO: the ids of {element.name}, {_hex(element.ids)}, cover this computer's flight IDs, "
                                    f"{_hex((first, last))}: give each the opcodes that flight software routes to it")


def place_bridge(project: Project, addition: Addition, manifest: Optional[Manifest]) -> None:
    """A bridge address of its own, where the default one or its manifest's is another computer's"""
    address = lambda index, given: given if given and given != "none" else f"tcp:{FIRST_BRIDGE_PORT + index}"  # noqa: E731
    used = set()
    for index, element in enumerate(project.elements):
        given = project.spec.elements[index].bridge if project.spec else None
        used.add(address(index, given or (element.manifest.bridge if element.manifest else None)))
    if address(len(project.elements), manifest.bridge if manifest else None) in used:
        addition.entry["bridge"] = next(a for a in (f"tcp:{FIRST_BRIDGE_PORT + i}" for i in range(1000)) if a not in used)


# ----------------------------------------------------------------------
# The system manifest, as text
# ----------------------------------------------------------------------


def _scalar(value) -> str:
    if isinstance(value, bool):
        return str(value).lower()
    return str(value)


def insert_in_block(text: str, key: str, added: List[str]) -> Optional[str]:
    """Add lines, indented by two spaces, at the end of the block under a top-level key. None when
    the block is written in another form ({...} or [...])"""
    lines = text.rstrip("\n").split("\n")
    top = next((i for i, line in enumerate(lines) if re.match(rf"{re.escape(key)}\s*:", line)), None)
    if top is None:
        return "\n".join([*lines, "", f"{key}:", *added]) + "\n"
    value = re.sub(r"(^|\s)#.*", "", lines[top].split(":", 1)[1]).strip()
    if value in ("[]", "{}", "null", "~"):
        lines[top] = f"{key}:"
    elif value:
        return None
    end, indent = top + 1, None
    for i in range(top + 1, len(lines)):
        line = lines[i]
        if not line.strip() or line[0] == "#":
            continue  # a comment at the margin after the block is about what comes next
        if line[0] not in " \t-" or line.startswith("---"):
            break
        end = i + 1
        if indent is None and not line.lstrip().startswith("#"):
            indent = line[:len(line) - len(line.lstrip())]
    indent = "  " if indent is None else indent
    return "\n".join([*lines[:end], *(indent + line[2:] for line in added), *lines[end:]]) + "\n"


def element_lines(addition: Addition) -> List[str]:
    lines = [f"  {addition.name}:"]
    for key, value in addition.entry.items():
        lines.append(f"    {key}: {_hex(tuple(value)) if key == 'ids' else _scalar(value)}")
    return lines + [f"    {line}" for line in addition.remarks]


def link_lines(link: dict) -> List[str]:
    return [f"  - name: {link['name']}", f"    a: {link['a']}", f"    b: {link['b']}"]


def edit_system(text: str, addition: Addition, path: Path) -> Tuple[str, List[str]]:
    """The system manifest with the new computer, and what could not be placed in it. Each edit is
    kept only when the file then says what it said, plus the addition"""
    by_hand: List[str] = []
    data = yaml.safe_load(text)

    def keep(new: Optional[str], expected: dict) -> bool:
        nonlocal text, data
        try:
            if new is None or yaml.safe_load(new) != expected:
                return False
            parse_system(copy.deepcopy(expected), path)
        except (yaml.YAMLError, WstsError):
            return False
        text, data = new, expected
        return True

    lines = element_lines(addition)
    if not keep(insert_in_block(text, "elements", lines),
                {**data, "elements": {**data["elements"], addition.name: addition.entry}}):
        by_hand.append(f"add to {path}, under elements:\n" + "\n".join(lines))
    placed = not by_hand
    if addition.link:
        lines = link_lines(addition.link)
        if not placed or not keep(insert_in_block(text, "links", lines),
                                  {**data, "links": [*(data.get("links") or []), addition.link]}):
            by_hand.append(f"add to {path}, under links:\n" + "\n".join(lines))
    elif addition.bus:
        bus, end = addition.bus
        expected = copy.deepcopy(data)
        entry = next(link for link in expected["links"] if link["name"] == bus)
        boards = entry["b"] if isinstance(entry["b"], list) else [entry["b"]]
        last = str(boards[-1])
        entry["b"] = [*boards, end]
        inline = re.compile(rf"(?<![\w.])(['\"]?){re.escape(last)}\1(?=\s*,?\s*\])")
        listed = re.compile(rf"^(\s*-\s+)(['\"]?){re.escape(last)}\2[ \t]*(#.*)?$", re.M)
        edits = [inline.sub(lambda m: f"{m.group(0)}, {end}", text), listed.sub(lambda m: f"{m.group(0)}\n{m.group(1)}{end}", text)]
        if not placed or not any(keep(new, expected) for new in edits if new != text):
            by_hand.append(f"add {end} to the boards (b) of the link {bus} in {path}")
    elif addition.link_remarks:
        new = insert_in_block(text, "links", [f"  {line}" for line in addition.link_remarks])
        if not keep(new, {**data, "links": data.get("links")}):
            by_hand.append(f"add a link to {path}, under links:\n" + "\n".join(f"  {line}" for line in addition.link_remarks))
    return text, by_hand


def new_system(project: Project, ground: str, name: str, windows: Dict[str, Tuple[int, int]], outside: str) -> str:
    """The system manifest of a project that had one computer, with that one"""
    (element,) = project.elements
    lines = [f"# yaml-language-server: $schema={survey.SCHEMAS}wsts-system.schema.json",
             "# WSTS system manifest (starter written by fprime-wsts add-element).",
             f"system: {name}", "", f"ground: {ground}   # element the GDS connects to", ""]
    if windows:
        lines += ["# ids: the opcodes that the command splitter routes to each element, from what flight software",
                  "# configures it with"]
    lines += ["elements:", f"  {element.name}:", f"    manifest: {element.file.name}"]
    if element.name in windows:
        lines.append(f"    ids: {_hex(windows[element.name])}")
    if outside:
        lines += [f"    # Not in the GDS's dictionary: {outside}", "    gds: false"]
    return "\n".join([*lines, "", "links:"]) + "\n"


# ----------------------------------------------------------------------
# The command
# ----------------------------------------------------------------------


def _notes(project: Project, analysis: dict, software: Software, written: List[str]) -> List[str]:
    """What the user should know that no manifest says"""
    notes = [f"{e.name} could not be read ({e.unread}), so its drivers and IDs were not compared"
             for e in project.elements if e.unread]
    config = project.root / "config"
    roots = {e.manifest.project_root() for e in project.elements if e.manifest}
    overrides = sorted(p.name for p in config.glob("*.hpp")) if config.is_dir() else []
    if overrides and software.read not in roots and software.beside is None:
        notes.append(f"the configuration in {config} ({', '.join(overrides)}) replaces the new computer's own files of these "
                     "names, too: check that it suits its flight software")
    full = analysis.get("trial", {}).get("command_table")
    if full and Path(full["source"]).name not in overrides and not any(Path(p).parent == config for p in written):
        notes.append("the command dispatcher's table of its flight software is too small for the simulation's commands: "
                     "`generate` warns, and shows the configuration file that makes it larger")
    if project.system is None and read_yaml(project.elements[0].file).get("dynamics"):
        notes.append(f"the plants (dynamics) of {project.elements[0].file.name} do not run in a system: move them to the system "
                     "manifest, and give each input and output its element")
    return notes


def add_element(directory: Path, source: Optional[str] = None, ref: Optional[str] = None, deployment: Optional[str] = None,
                name: Optional[str] = None, trial: bool = True, models: bool = False) -> dict:
    project = open_project(directory)
    software = find_software(project, source, ref)
    try:
        return _add(project, software, deployment, name, trial, models)
    except BaseException:
        if software.clone is not None:
            software.clone.discard()
        if software.beside is not None:
            shutil.rmtree(software.beside[1], ignore_errors=True)
        raise


def _add(project: Project, software: Software, wanted: Optional[str], called: Optional[str], trial: bool, models: bool) -> dict:
    sim = project.root
    directory = choose_deployment(project, software, wanted)
    relative = directory.relative_to(fpp.read_settings(software.read).project_root).as_posix()
    # Another computer that runs what one does is simulated with the same manifest
    sibling = None
    if software.clone is None and software.beside is None:
        for element in project.elements:
            of = project_of(element.file) if element.file.is_file() else None
            if of and of[1] == software.project and str(read_yaml(element.file).get("deployment")) == relative:
                sibling = element
                break
    if sibling is not None and models:
        raise WstsError(f"--models: the new computer has the manifest of {sibling.name}, {sibling.file.name}, and its models. "
                        "`fprime-wsts new-model` starts another")
    repository = software.beside[0].name if software.beside else software.project.name
    name = choose_name(project, called, directory.name, repository, sibling is not None)
    if software.beside is not None:
        checkout, path = software.beside
        final = checkout.with_name(f"{checkout.name}-{name}")
        if final.exists():
            raise WstsError(f"{final} exists already: it would be the checkout for {name}. Give the element another --name")
        path.rename(final)
        software.beside = (checkout, final)
        software.project = software.read = final / software.project.relative_to(path)

    read_elements(project.elements)
    analysis = sibling.analysis if sibling and sibling.analysis else analyse(software.read, relative, trial and sibling is None)
    if "topology" not in analysis:
        raise WstsError(f"{relative} of {software.read} could not be read: {analysis.get('model_error', 'no topology')}")
    analysis["element"] = name

    addition = Addition(name, {"manifest": sibling.file.name if sibling else f"{name}.yaml"})
    if sibling is not None and project.system is not None:
        # As the entry that is there writes it
        there = read_yaml(project.system)["elements"][sibling.name]
        addition.entry["manifest"] = there["manifest"] if isinstance(there, dict) else there
    ground, windows, outside_first = project.spec.ground if project.spec else project.elements[0].name, {}, ""
    if project.spec is None:
        first = project.elements[0]
        on_ground = lambda d: any(h.get("bytestream_role") == "ground" for h in (d or {}).get("hardware", []))  # noqa: E731
        if on_ground(analysis) and first.analysis and not on_ground(first.analysis):
            ground = name
    if sibling is not None and project.spec and not project.spec.element(sibling.name).gds:
        reason = f"{sibling.name} is left out of it"
    else:
        reason = outside_gds(project, ground, analysis, software.read)
    if reason and ground == name:
        outside_first = reason  # the ground element is always in the GDS's dictionary: the other one is left out
    elif reason:
        addition.entry["gds"] = False
        addition.remarks.append(f"# gds: false leaves it out of the GDS's dictionary: {reason}")
    elif project.spec is None and project.elements[0].analysis and project.elements[0].manifest.id_window is None:
        windows = infer.id_windows({project.elements[0].name: project.elements[0].analysis, name: analysis})
        if windows:
            addition.entry["ids"] = list(windows[name])
    if "gds" not in addition.entry:
        place_ids(project, addition, analysis)
    place_bridge(project, addition, sibling.manifest if sibling else None)
    if sibling is not None:
        env = next((e.env for e in project.spec.elements if e.name == sibling.name), {}) if project.spec else {}
        env = env or (sibling.manifest.run_env if sibling.manifest else {})
        addition.remarks.append(f"# TODO: it runs with the manifest of {sibling.name}. If something in its environment tells the "
                                "two apart, set it: env: {" + (", ".join(f"{k}: ..." for k in env) or "NAME: value") + "}")
    place_link(project, addition, analysis, sibling, models)

    # What the system manifest becomes, before anything is written
    system = project.system or sim / "wsts-system.yaml"
    if project.system:
        text = system.read_text()
    else:
        first = project_of(project.elements[0].file)[1]
        roots = {first} if software.beside else {first, software.project}
        text = new_system(project, ground, survey.system_name(roots, sim), windows, outside_first)
    text, by_hand = edit_system(text, addition, system)

    flight = None
    if software.clone is not None:
        flight = software.clone.register()
    elif software.beside is not None:
        checkout, path = software.beside
        url = public_url(_git(["config", "--get", "remote.origin.url"], checkout))
        add_submodule(sim, path, url)
        flight = {"submodule": str(path), "path": path.relative_to(sim).as_posix(), "url": url, "version": describe(path),
                  "commit": _git(["rev-parse", "HEAD"], path), "how": "as asked", "warnings": []}

    written: List[str] = []
    if sibling is None:
        entries: Optional[List[dict]] = None
        if models:
            before = {p for p in (sim / "Models").glob("*")} | {p for p in [sim / "library.cmake"] if p.exists()}
            entries = survey.starter_models({"projects": [{"root": str(software.project), "deployments": [analysis]}]}, sim, {name},
                                            reuse=False).get(name)
            written += sorted(str(p) for p in [*(sim / "Models").glob("*"), sim / "library.cmake"] if p.exists() and p not in before)
            library = sim / "library.cmake"
            if entries and "Models" not in library.read_text():
                by_hand.append(f"add to {library}, to build the models: add_fprime_subdirectory(\"${{CMAKE_CURRENT_LIST_DIR}}/Models\")")
        manifest = sim / f"{name}.yaml"
        manifest.write_text(survey.starter_manifest(software.project, analysis, sim, True, entries, by="add-element"))
        written.append(str(manifest))
        others = [(e.manifest.project_root(), e.analysis) for e in project.elements if e.analysis]
        if len(others) == len(project.elements):
            written += survey.command_table_override([*others, (software.read, analysis)], sim, False)
    system.write_text(text)
    release = fpp.check_framework_release(fpp.read_settings(software.read).framework_path)
    todos = sum(path.read_text().count("TODO:") for path in {system, *([sim / f"{name}.yaml"] if sibling is None else [])})
    return {"simulation_project": str(sim), "element": name, "deployment": relative, "project": str(software.project),
            "version": software.how, "flight": flight, "manifest": str(sibling.file if sibling else sim / f"{name}.yaml"),
            "shares_manifest_with": sibling.name if sibling else None, "system": str(system), "new_system": project.system is None,
            "link": addition.link, "bus": addition.bus[0] if addition.bus else None, "gds": "gds" not in addition.entry,
            "outside_gds": {"element": name if "gds" in addition.entry else project.elements[0].name, "reason": reason} if reason else None,
            "written": written, "todos": todos, "by_hand": by_hand,
            "notes": _notes(project, analysis, software, written) + ([release] if release else []) + (flight or {}).get("warnings", [])}


def add_element_cli(args) -> int:
    done = add_element(Path(args.directory), args.source, args.ref, args.deployment, args.name, not args.no_trial, args.models)
    if args.json:
        print(json.dumps(done, indent=2))
        return 0
    print(f"Added {done['element']}: {done['deployment']} of {done['project']}")
    print(f"  Flight software: {done['version']}")
    if done["shares_manifest_with"]:
        print(f"  Manifest: {done['manifest']}, which it shares with {done['shares_manifest_with']}")
    for path in done["written"]:
        print(f"  Wrote {path}")
    print(f"  {'Wrote' if done['new_system'] else 'Edited'} {done['system']}")
    if done["link"]:
        print(f"  Link {done['link']['name']}: {done['link']['a']} to {done['link']['b']}, the only hub drivers without one")
    if done["bus"]:
        print(f"  On the bus {done['bus']}, with {done['shares_manifest_with']}")
    if done["outside_gds"]:
        print(f"  The GDS does not decode {done['outside_gds']['element']} (gds: false): {done['outside_gds']['reason']}")
    for note in done["notes"]:
        print(f"warning: {note}")
    print("\nNext:")
    steps = list(done["by_hand"])
    if done["todos"]:
        steps.append(f"settle the {done['todos']} TODO(s) in the manifests: each says what to decide")
    steps.append(f"fprime-wsts build {done['system']}     # generate, then configure and build")
    steps.append("fprime-wsts run <the directory it wrote> --gds")
    sim = done["simulation_project"]
    steps.append(f"git -C {sim} add . && git -C {sim} commit     # once it runs")
    for number, step in enumerate(steps, 1):
        print(f"  {number}. " + step.replace("\n", "\n     "))
    return 0
