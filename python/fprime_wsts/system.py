"""Systems of several compute elements.

A flight system with more than one computer is simulated as one process per element: each
element is an ordinary deployment with its own manifest, converted by the same transform.
A system manifest names the elements and the links between them:

    system: Mission
    ground: cdh
    elements:
      cdh:     {manifest: cdh.yaml,     ids: [0x00000000, 0x1FFFFFFF]}
      payload: {manifest: payload.yaml, ids: [0x20000000, 0x2FFFFFFF]}
    links:
      - {name: hub, a: cdh.hubDriver, b: payload.hubDriver}

A link joins a byte stream driver instance of one element to one of another. The instance
at each end is replaced by a surrogate (a link is itself a reason to substitute), and a
`Wsts::LinkByteStream` model carries the bytes between the two processes. A link of kind
`datagram` carries them the same way over connectionless sockets instead
(`Wsts::LinkDatagram`): same endpoints, same delivery to flight software, no connection.

`ids` is the range of IDs that reaches the element, as the flight software routes commands
(for example the opcode ranges either side of a `Svc.CmdSplitter`). Each element's WSTS
instances are placed inside its window, so that they stay reachable through the flight
routing and distinct in the merged dictionary.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import fpp
from .fpp import WstsError
from .generate import ID_BLOCK, Result, generate, symlink_notice
from .manifest import LinkEnd, Manifest, id_window, load_manifest, read_yaml, unknown_keys

SYSTEM_FILE = "wsts-system.json"
SYSTEM_KEYS = {"system", "ground", "elements", "links", "output", "dynamics", "merge"}
# The options of fprime-merge-dictionary that `merge` passes on (--prefix takes a value and is not offered)
MERGE_OPTIONS = ("--permissive", "--prefer-primary", "--namespace-all", "--no-namespace")
ELEMENT_KEYS = {"manifest", "bridge", "ids", "gds"}
LINK_KEYS = {"name", "kind", "a", "b"}
LINK_KINDS = {"bytestream", "gpio", "datagram"}
FIRST_BRIDGE_PORT = 50100
ELEMENT_NAME = re.compile(r"[A-Za-z_]\w*")
LINK_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*")


@dataclass
class ElementSpec:
    name: str
    manifest: Path
    bridge: Optional[str] = None
    ids: Optional[Tuple[int, int]] = None
    # Whether the element's dictionary is merged into the one the GDS uses. An element whose
    # items the ground never sees by their own IDs (another element translates what it sends
    # into items of its own dictionary) may leave it out, and with it the check that every
    # merged dictionary comes from the same project and framework versions.
    gds: bool = True


@dataclass
class LinkSpec:
    name: str
    kind: str
    a: Tuple[str, str]  # (element, instance): this end listens
    b: Tuple[str, str]  # this end connects


@dataclass
class SystemManifest:
    path: Optional[Path]
    name: str
    ground: str
    elements: List[ElementSpec] = field(default_factory=list)
    links: List[LinkSpec] = field(default_factory=list)
    output: Optional[str] = None
    # Plants stepped between instants (docs/dynamics.md), checked; paths relative to the manifest
    dynamics: List[dict] = field(default_factory=list)
    # Options for fprime-merge-dictionary, which `run --gds` merges the elements' dictionaries with
    merge: List[str] = field(default_factory=list)

    @property
    def root(self) -> Path:
        return (self.path.parent if self.path else Path.cwd()).resolve()

    def element(self, name: str) -> ElementSpec:
        return next(e for e in self.elements if e.name == name)


@dataclass
class SystemResult:
    output: Path
    description: dict
    elements: Dict[str, Result] = field(default_factory=dict)
    changed: List[str] = field(default_factory=list)  # --check: files that differ
    notices: List[str] = field(default_factory=list)  # about this run, not about the output


def find_project(start: Path) -> Path:
    """The F Prime project (the directory with settings.ini) at or above `start`"""
    for directory in [start, *start.parents]:
        if (directory / "settings.ini").is_file():
            return directory
    raise WstsError(f"no F Prime project (settings.ini) found at or above {start}")


def is_system_manifest(path: Path) -> bool:
    """Whether a manifest file describes a system rather than a single deployment"""
    if not path.is_file():
        raise WstsError(f"manifest not found: {path}")
    data = read_yaml(path)
    return ("system" in data or "elements" in data)


def load_system(path: Path) -> SystemManifest:
    if not path.is_file():
        raise WstsError(f"system manifest not found: {path}")
    return parse_system(read_yaml(path, "system manifest"), path)


def parse_system(data: dict, path: Optional[Path] = None) -> SystemManifest:
    where = str(path) if path else "system manifest"
    unknown = set(data) - SYSTEM_KEYS
    if unknown:
        raise WstsError(f"{where}: unknown key(s): {unknown_keys(unknown, SYSTEM_KEYS)}")
    if "system" not in data:
        raise WstsError(f"{where}: 'system' is required (a name for the system)")
    elements = data.get("elements") or {}
    if not isinstance(elements, dict) or not elements:
        raise WstsError(f"{where}: 'elements' must map element names to their deployment manifests")
    system = SystemManifest(path=path, name=str(data["system"]), ground=str(data.get("ground", next(iter(elements)))))
    if not ELEMENT_NAME.fullmatch(system.name):
        raise WstsError(f"{where}: system name '{system.name}' must be an identifier")
    system.output = data.get("output")
    merge = data.get("merge") or []
    if not isinstance(merge, list) or any(option not in MERGE_OPTIONS for option in merge):
        raise WstsError(f"{where}: 'merge' is a list of options of fprime-merge-dictionary, from "
                        f"{', '.join(MERGE_OPTIONS)}")
    if "--namespace-all" in merge and "--no-namespace" in merge:
        raise WstsError(f"{where}: 'merge' cannot have both --namespace-all and --no-namespace")
    system.merge = list(dict.fromkeys(merge))

    for name, entry in elements.items():
        name = str(name)
        if not ELEMENT_NAME.fullmatch(name):
            raise WstsError(f"{where}: element name '{name}' must be an identifier")
        if isinstance(entry, str):
            entry = {"manifest": entry}
        if not isinstance(entry, dict) or "manifest" not in entry:
            raise WstsError(f"{where}: element '{name}' needs 'manifest' (its deployment's wsts.yaml)")
        unknown = set(entry) - ELEMENT_KEYS
        if unknown:
            raise WstsError(f"{where}: element '{name}': unknown key(s): {unknown_keys(unknown, ELEMENT_KEYS)}")
        spec = ElementSpec(name=name, manifest=(system.root / str(entry["manifest"])).resolve())
        if entry.get("bridge") is not None:
            spec.bridge = str(entry["bridge"])
        if entry.get("ids") is not None:
            spec.ids = id_window(entry["ids"], f"{where}: element '{name}'")
        if entry.get("gds") is not None:
            if not isinstance(entry["gds"], bool):
                raise WstsError(f"{where}: element '{name}': 'gds' must be true or false")
            spec.gds = entry["gds"]
        system.elements.append(spec)
    names = [e.name for e in system.elements]
    if system.ground not in names:
        raise WstsError(f"{where}: 'ground' names '{system.ground}', which is not an element ({', '.join(names)})")
    if not system.element(system.ground).gds:
        raise WstsError(f"{where}: element '{system.ground}' is the ground element: the GDS uses its dictionary, "
                        "so it cannot have 'gds: false'")
    from .dynamics import parse_specs

    system.dynamics = parse_specs(data.get("dynamics"), where, elements=names)
    windows = sorted((e.ids, e.name) for e in system.elements if e.ids)
    for (first, first_name), (second, second_name) in zip(windows, windows[1:]):
        if second[0] <= first[1]:
            raise WstsError(f"{where}: the 'ids' windows of '{first_name}' and '{second_name}' overlap")

    def end(link: str, key: str, value) -> Tuple[str, str]:
        element, _, instance = str(value or "").partition(".")
        if element not in names or not instance:
            raise WstsError(f"{where}: link '{link}': '{key}' must be <element>.<instance>, with one of the elements "
                            f"{', '.join(names)}")
        return element, instance

    used: Dict[Tuple[str, str], str] = {}
    for entry in data.get("links") or []:
        if not isinstance(entry, dict) or not {"name", "a", "b"} <= set(entry):
            raise WstsError(f"{where}: each link needs 'name', 'a' and 'b'")
        unknown = set(entry) - LINK_KEYS
        if unknown:
            raise WstsError(f"{where}: link '{entry['name']}': unknown key(s): {unknown_keys(unknown, LINK_KEYS)}")
        link = LinkSpec(name=str(entry["name"]), kind=str(entry.get("kind", "bytestream")).lower(),
                        a=end(str(entry["name"]), "a", entry["a"]), b=end(str(entry["name"]), "b", entry["b"]))
        if not LINK_NAME.fullmatch(link.name):
            raise WstsError(f"{where}: link name '{link.name}' may only contain letters, digits, '_' and '-'")
        if link.name in names or any(link.name == other.name for other in system.links):
            raise WstsError(f"{where}: link name '{link.name}' is already used by an element or another link")
        if link.kind not in LINK_KINDS:
            raise WstsError(f"{where}: link '{link.name}': kind '{link.kind}' is not supported "
                            f"(supported: {', '.join(sorted(LINK_KINDS))})")
        if link.a[0] == link.b[0]:
            raise WstsError(f"{where}: link '{link.name}' joins two instances of the same element '{link.a[0]}'")
        for side in (link.a, link.b):
            if side in used:
                raise WstsError(f"{where}: {side[0]}.{side[1]} is an end of both link '{used[side]}' and link '{link.name}'")
            used[side] = link.name
        system.links.append(link)
    return system


def _element_manifests(system: SystemManifest) -> Dict[str, Manifest]:
    """Each element's deployment manifest, with what the system adds to it filled in"""
    manifests: Dict[str, Manifest] = {}
    bridges: Dict[str, str] = {}
    for index, element in enumerate(system.elements):
        manifest = load_manifest(element.manifest)
        manifest.system = system.name
        manifest.element = element.name
        # The system's window wins over the element manifest's own
        manifest.id_window = element.ids or manifest.id_window
        # Every element has its own process, and so its own bridge
        bridge = element.bridge or manifest.bridge
        if bridge == "none" and element.bridge is None:
            bridge = f"tcp:{FIRST_BRIDGE_PORT + index}"
        if bridge != "none":
            if bridge in bridges:
                raise WstsError(
                    f"elements '{bridges[bridge]}' and '{element.name}' both use bridge {bridge}: give one of them "
                    "a different 'bridge' in the system manifest"
                )
            bridges[bridge] = element.name
        manifest.bridge = bridge
        for link in system.links:
            for (name, instance), role, peer in ((link.a, "listen", link.b), (link.b, "connect", link.a)):
                if name == element.name:
                    manifest.links.append(LinkEnd(link=link.name, kind=link.kind, instance=instance, role=role,
                                                  peer=".".join(peer)))
        manifests[element.name] = manifest
    return manifests


def generate_system(system: SystemManifest, output: Optional[Path] = None, check: bool = False,
                    project: Optional[Path] = None, strict: bool = False) -> SystemResult:
    """Generate the simulated deployment of every element, and the description of the
    system that `fprime-wsts run` starts from.

    A link with an end that is not in its element's topology is left out (with `strict`, that
    is an error): the element that lacks it has no end, and the other keeps its driver's
    surrogate with nothing on its endpoint, as if the other computer were off."""
    if output is None:
        output = system.root / (system.output or f"wsts/{system.name}")
    given = output
    output = output.resolve()
    if output.exists() and any(output.iterdir()) and not (output / fpp.GENERATED_MARKER).exists():
        raise WstsError(f"{output} exists and was not generated by fprime-wsts; refusing to overwrite it")
    manifests = _element_manifests(system)

    result = SystemResult(output=output, description={})
    # The elements are generated below the resolved path: said once, for the system
    if os.path.abspath(given) != str(output):
        result.notices.append(symlink_notice(given, output))
    def generate_element(element: ElementSpec) -> None:
        manifest = manifests[element.name]
        root = project or manifest.project_root() or find_project(element.manifest.parent)
        try:
            result.elements[element.name] = generate(root, manifest, output / element.name, check=check, strict=strict)
        except WstsError as error:
            raise WstsError(f"element '{element.name}': {error}") from None

    for element in system.elements:
        generate_element(element)
    # Links an element left out, its end not in its topology: the other end is generated again without the link
    dropped: Dict[str, Tuple[str, str]] = {}  # link -> (element that lacks its end, the instance named)
    for name, generated in result.elements.items():
        for drop in generated.report.get("skipped", []):
            if drop["key"] == "links":
                dropped[drop["name"]] = (name, drop["missing"])
    for element in system.elements:
        ends = [end for end in manifests[element.name].links
                if end.link in dropped and dropped[end.link][0] != element.name]
        if ends:
            for end in ends:
                end.dropped = True
            generate_element(element)
    for name, generated in result.elements.items():
        result.changed += [f"{name}/{changed}" for changed in generated.changed]

    # The merged dictionary identifies items by ID: two wstsControl instances with the same
    # base ID would become one. An element left out of it (gds: false) cannot collide.
    blocks = [
        (generated.report["control"]["control_base_id"], name)
        for name, generated in result.elements.items()
        if generated.report["control"]["enabled"] and system.element(name).gds
    ]
    blocks.sort()
    for (first, first_name), (second, second_name) in zip(blocks, blocks[1:]):
        if second < first + ID_BLOCK:
            raise WstsError(
                f"the wstsControl instances of elements '{first_name}' and '{second_name}' share IDs "
                f"({first:#x} and {second:#x}): the merged dictionary could not tell them apart. Give each "
                "element an 'ids' window in the system manifest, or set control.base_id in its manifest."
            )

    endpoints = {
        name: {link["link"]: link for link in generated.report.get("links", [])}
        for name, generated in result.elements.items()
    }
    plants = []
    if system.dynamics:
        from . import dynamics

        where = str(system.path) if system.path else "system manifest"
        try:
            dynamics.check_targets(system.dynamics, where, {name: g.report for name, g in result.elements.items()})
        except WstsError as error:
            # A plant's target may be what was left out for a flight name an element lacks: say so
            left_out = [f"{name}: {drop['key']} '{drop['name']}': {drop['reason']}"
                        for name, generated in result.elements.items()
                        for drop in generated.report.get("skipped", []) if not drop.get("because")]
            if not left_out:
                raise
            raise WstsError(f"{error}\n\nLeft out for flight names the topology lacks (--strict makes these the "
                            "errors):\n  " + "\n  ".join(left_out)) from None
        plants = dynamics.relocate(system.dynamics, lambda path: (system.root / path).resolve(),
                                   lambda path: os.path.relpath(path, output))
    result.description = {
        "generator": "fprime-wsts",
        "system": system.name,
        "ground": system.ground,
        # Written only when given, so descriptions of systems without it stay as they were
        **({"merge": system.merge} if system.merge else {}),
        "elements": [
            {
                "name": element.name,
                "directory": element.name,
                "topology": result.elements[element.name].report["topology"],
                "bridge": manifests[element.name].bridge,
                "ids": list(element.ids) if element.ids else None,
                "control_base_id": result.elements[element.name].report["control"]["control_base_id"],
                # Written only when left out, so descriptions of systems without it stay as they were
                **({"gds": False} if not element.gds else {}),
            }
            for element in system.elements
        ],
        "links": [
            {
                "name": link.name,
                "kind": link.kind,
                **{
                    side: {"element": element,
                           # An end declared under `gpio_endpoints` has no instance: the name the system names
                           "instance": endpoints[element][link.name]["instance"] or endpoints[element][link.name]["endpoint"],
                           "endpoint": endpoints[element][link.name]["endpoint"]}
                    for side, (element, _) in (("a", link.a), ("b", link.b))
                },
            }
            for link in system.links if link.name not in dropped
        ],
        # Written only when a link was left out, so descriptions of systems without one stay as they were
        **({"skipped_links": [{"name": name, "missing": f"{element}.{instance}"}
                              for name, (element, instance) in dropped.items()]}
           if dropped else {}),
        # Written only when there are plants, so descriptions of systems without them stay as they were
        **({"dynamics": plants} if plants else {}),
    }
    text = json.dumps(result.description, indent=2) + "\n"
    target = output / SYSTEM_FILE
    if check:
        if not target.is_file() or target.read_text() != text:
            result.changed.append(SYSTEM_FILE)
    else:
        output.mkdir(parents=True, exist_ok=True)
        (output / fpp.GENERATED_MARKER).write_text("Generated by fprime-wsts. Safe to delete and regenerate.\n")
        target.write_text(text)
    return result


def load_description(directory: Path) -> dict:
    """The description of a generated system (wsts-system.json)"""
    path = Path(directory) / SYSTEM_FILE
    if not path.is_file():
        raise WstsError(f"{path} not found: is this a generated system? (fprime-wsts generate <system manifest>)")
    description = json.loads(path.read_text())
    # Where it was read from, for what it names relative to it (the plants of `dynamics`)
    description["directory"] = str(Path(directory).resolve())
    return description
