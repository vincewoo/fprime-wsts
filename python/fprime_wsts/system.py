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

A link of kind `bus` is a multi-drop line (RS-485 and the like): one master end `a` and a list
of board ends `b`, each in an element of its own:

      - {name: pwrbus, kind: bus, a: host.busUart, b: [nodeA.uart, nodeB.uart]}

What the master sends reaches every board; what a board sends reaches the master only. It is
made of one stream link per board, named `<bus>.<board element>` (`pwrbus.nodeA`): a board's end
is an ordinary `Wsts::LinkByteStream`, the master's a `Wsts::LinkBus` that sends on every one.
Each of those links is described, counted, faulted and conducted like any other link; the bus
itself is described under `buses` in wsts-system.json. `wait` says when the bus is up for
`fprime-wsts run`: `all` boards connected (the default) or `any` one of them.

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

from . import fpp, toolkit
from .fpp import WstsError
from .forward import Forward
from .generate import GROUND_RELAY_MODEL, ID_BLOCK, Result, generate, symlink_notice
from .manifest import LinkEnd, Manifest, SupplySpec, id_window, load_manifest, power_level, read_yaml, unknown_keys

SYSTEM_FILE = "wsts-system.json"
SYSTEM_KEYS = {"system", "ground", "elements", "links", "output", "dynamics", "merge"}
# The options of fprime-merge-dictionary that `merge` passes on (--prefix takes a value and is not offered)
MERGE_OPTIONS = ("--permissive", "--prefer-primary", "--namespace-all", "--no-namespace")
ELEMENT_KEYS = {"manifest", "bridge", "ids", "gds", "env", "power"}
ELEMENT_POWER_KEYS = {"switch", "on_when"}
# The timing of a link's line (Wsts/Core/LinkTiming.hpp), and of a bus's
TIMING_KEYS = ("baud", "bits_per_byte", "latency_ms", "tx_buffer")
BUS_TIMING_KEYS = ("duplex", "collisions")
LINK_KEYS = {"name", "kind", "a", "b", "wait", "merge_messages", *TIMING_KEYS, *BUS_TIMING_KEYS}
LINK_KINDS = {"bytestream", "gpio", "datagram", "bus"}
# When `fprime-wsts run` takes a bus to be up: every board connected to the master, or one
BUS_WAITS = ("all", "any")
BUS_DUPLEXES = ("half", "full")
MAX_BAUD = 10**12
MAX_LATENCY_MS = 24 * 3600 * 1000
FIRST_BRIDGE_PORT = 50100
ELEMENT_NAME = re.compile(r"[A-Za-z_]\w*")
LINK_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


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
    # Environment of this element's runs, over its manifest's `run.env`: what tells elements
    # generated from one deployment apart (a board's address on a bus)
    env: Dict[str, str] = field(default_factory=dict)
    # The pin of another element that switches this computer: (element, GPIO endpoint), and the level that
    # gives it power (docs/user-guide/power.md)
    power: Optional[Tuple[str, str]] = None
    power_on_when: str = "high"


@dataclass
class LinkSpec:
    name: str
    kind: str
    a: Tuple[str, str]  # (element, instance): this end listens (a bus: the master)
    b: Tuple[str, str]  # this end connects (a bus: its first board)
    # A bus: every board end, in the order given, and when the bus counts as up
    boards: List[Tuple[str, str]] = field(default_factory=list)
    wait: str = "all"
    # The timing of the line, as given: `baud`, `bits_per_byte`, `latency_ms`, `tx_buffer`, and for a bus
    # `duplex` and `collisions`. Empty: what is sent has arrived at once.
    timing: Dict[str, object] = field(default_factory=dict)
    # Whether what has arrived is delivered as one run of bytes, as from a TCP connection, rather than
    # message by message. None: not said (whole messages); False can be changed during a run.
    merge_messages: Optional[bool] = None

    @property
    def line(self) -> str:
        """The line the ends of a bus share and collide on, or an empty string"""
        shared = self.kind == "bus" and self.timing.get("baud") and self.timing.get("collisions", True)
        return self.name if shared else ""

    def branch(self, board: str) -> str:
        """The name of a bus's point-to-point link to the board in element `board`"""
        return f"{self.name}.{board}"

    @property
    def ends(self) -> List[Tuple[str, str]]:
        return [self.a, *self.boards] if self.kind == "bus" else [self.a, self.b]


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


def parse_timing(entry: dict, kind: str, where: str) -> Dict[str, object]:
    """The timing a link's entry gives its line, checked"""
    found = {key: entry[key] for key in (*TIMING_KEYS, *BUS_TIMING_KEYS) if key in entry}
    if kind == "gpio" and set(found) - {"latency_ms"}:
        raise WstsError(f"{where}: a gpio link takes 'latency_ms' only, not '{next(k for k in found if k != 'latency_ms')}'")
    for key in BUS_TIMING_KEYS:
        if key in found and kind != "bus":
            raise WstsError(f"{where}: '{key}' is for a link of kind bus")

    def whole(key: str, lowest: int, highest: int) -> None:
        value = found.get(key)
        if key in found and (isinstance(value, bool) or not isinstance(value, int) or not lowest <= value <= highest):
            raise WstsError(f"{where}: '{key}' is a whole number from {lowest} to {highest}, not {value!r}")

    whole("baud", 1, MAX_BAUD)
    whole("bits_per_byte", 1, 64)
    whole("tx_buffer", 0, 2**32)
    latency = found.get("latency_ms")
    if "latency_ms" in found and (isinstance(latency, bool) or not isinstance(latency, (int, float))
                                  or not 0 <= latency <= MAX_LATENCY_MS):
        raise WstsError(f"{where}: 'latency_ms' is a number of milliseconds from 0 to {MAX_LATENCY_MS}, not {latency!r}")
    if "duplex" in found and found["duplex"] not in BUS_DUPLEXES:
        raise WstsError(f"{where}: 'duplex' is one of {', '.join(BUS_DUPLEXES)}, not {found['duplex']!r}")
    if "collisions" in found and not isinstance(found["collisions"], bool):
        raise WstsError(f"{where}: 'collisions' must be true or false")
    for key in ("bits_per_byte", "tx_buffer", *BUS_TIMING_KEYS):
        if key in found and "baud" not in found:
            raise WstsError(f"{where}: '{key}' needs 'baud': without one, messages take no time on the line")
    return found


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
        env = entry.get("env") or {}
        if not isinstance(env, dict):
            raise WstsError(f"{where}: element '{name}': 'env' maps environment variable names to values")
        for key, value in env.items():
            if not ENV_NAME.fullmatch(str(key)):
                raise WstsError(f"{where}: element '{name}': env: '{key}' is not an environment variable name")
            spec.env[str(key)] = "" if value is None else str(value)
        if entry.get("power") is not None:
            _element_power(spec, entry["power"], [str(other) for other in elements], f"{where}: element '{name}': power")
        system.elements.append(spec)
    names = [e.name for e in system.elements]
    for spec in system.elements:
        chain = [spec.name]
        while (switched := system.element(chain[-1]).power) is not None:
            if switched[0] in chain:
                raise WstsError(f"{where}: elements {' and '.join(sorted(chain))} have their power from each other: "
                                "none of them could be switched on")
            chain.append(switched[0])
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
        name = str(entry["name"])
        kind = str(entry.get("kind", "bytestream")).lower()
        if kind == "bus":
            boards = entry["b"] if isinstance(entry["b"], list) else [entry["b"]]
            if not boards:
                raise WstsError(f"{where}: link '{name}': 'b' of a bus lists its boards, <element>.<instance> each")
            ends = [end(name, f"b[{index}]", value) for index, value in enumerate(boards)]
            link = LinkSpec(name=name, kind=kind, a=end(name, "a", entry["a"]), b=ends[0], boards=ends)
            link.wait = str(entry.get("wait", "all")).lower()
            if link.wait not in BUS_WAITS:
                raise WstsError(f"{where}: link '{name}': 'wait' is one of {', '.join(BUS_WAITS)}, not '{link.wait}'")
        else:
            if isinstance(entry["b"], list):
                raise WstsError(f"{where}: link '{name}': 'b' is one end, <element>.<instance>; a list of ends is "
                                "for a link of kind bus")
            if "wait" in entry:
                raise WstsError(f"{where}: link '{name}': 'wait' is for a link of kind bus")
            link = LinkSpec(name=name, kind=kind, a=end(name, "a", entry["a"]), b=end(name, "b", entry["b"]))
        link.timing = parse_timing(entry, kind, f"{where}: link '{name}'")
        if "merge_messages" in entry:
            if kind != "bytestream":
                raise WstsError(f"{where}: link '{name}': 'merge_messages' is for a link of kind bytestream")
            if not isinstance(entry["merge_messages"], bool):
                raise WstsError(f"{where}: link '{name}': 'merge_messages' must be true or false")
            link.merge_messages = entry["merge_messages"]
        if not LINK_NAME.fullmatch(link.name):
            raise WstsError(f"{where}: link name '{link.name}' may only contain letters, digits, '_' and '-'")
        if link.name in names or any(link.name == other.name for other in system.links):
            raise WstsError(f"{where}: link name '{link.name}' is already used by an element or another link")
        if link.kind not in LINK_KINDS:
            raise WstsError(f"{where}: link '{link.name}': kind '{link.kind}' is not supported "
                            f"(supported: {', '.join(sorted(LINK_KINDS))})")
        elements_at = [element for element, _ in link.ends]
        if link.kind == "bus" and len(set(elements_at)) != len(elements_at):
            twice = next(element for element in elements_at if elements_at.count(element) > 1)
            raise WstsError(f"{where}: bus '{link.name}' has two ends in element '{twice}': the master and each board "
                            "are elements of their own")
        if link.a[0] == link.b[0]:
            raise WstsError(f"{where}: link '{link.name}' joins two instances of the same element '{link.a[0]}'")
        for side in link.ends:
            if side in used:
                raise WstsError(f"{where}: {side[0]}.{side[1]} is an end of both link '{used[side]}' and link '{link.name}'")
            used[side] = link.name
        system.links.append(link)
    return system


def _element_power(spec: ElementSpec, given, names: List[str], where: str) -> None:
    """An element's `power`: the pin of another element that switches this computer"""
    unknown = set(given) - ELEMENT_POWER_KEYS if isinstance(given, dict) else {"(not a mapping)"}
    if unknown:
        raise WstsError(f"{where}: unknown key(s): {unknown_keys(unknown, ELEMENT_POWER_KEYS)}")
    element, _, pin = str(given.get("switch") or "").partition(".")
    if element not in names or not pin:
        raise WstsError(f"{where}: 'switch' must be <element>.<endpoint>, the GPIO pin of another element that switches "
                        f"this computer; the elements are {', '.join(names)}")
    if element == spec.name:
        raise WstsError(f"{where}: '{given['switch']}' is a pin of the computer it would switch. For its devices, use "
                        "'power' in the element's manifest")
    spec.power = (element, pin)
    spec.power_on_when = power_level(given.get("on_when", "high"), where)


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
        # The system's environment for the element wins over its manifest's (run.env)
        manifest.run_env = {**manifest.run_env, **element.env}
        for link in system.links:
            timing = dict(timing=link.timing, line=link.line)
            if link.kind == "bus":
                if link.a[0] == element.name:
                    manifest.links.append(LinkEnd(link=link.name, kind="bus", instance=link.a[1], role="master",
                                                  peer=", ".join(".".join(board) for board in link.boards),
                                                  branches=[board for board, _ in link.boards], **timing))
                for board, instance in link.boards:
                    if board == element.name:
                        manifest.links.append(LinkEnd(link=link.branch(board), kind="bus", instance=instance,
                                                      role="connect", peer=".".join(link.a), **timing))
                continue
            for (name, instance), role, peer in ((link.a, "listen", link.b), (link.b, "connect", link.a)):
                if name == element.name:
                    manifest.links.append(LinkEnd(link=link.name, kind=link.kind, instance=instance, role=role,
                                                  peer=".".join(peer), merge_messages=link.merge_messages, **timing))
        manifests[element.name] = manifest
    # A computer that another one switches is a supply of that one, without devices there: it says in its
    # status whether the supply is on, and whoever runs the system starts and stops the computer
    for element in system.elements:
        if element.power is None:
            continue
        name, pin = element.power
        if any(supply.name == element.name for supply in manifests[name].power):
            raise WstsError(f"element '{element.name}' is powered by '{name}', whose manifest has a supply called "
                            f"'{element.name}' already: give that supply another name")
        if manifests[name].bridge == "none":
            raise WstsError(f"element '{element.name}' is powered by '{name}', which has no bridge to say so: remove "
                            "'bridge: none'")
        manifests[name].power = [*manifests[name].power,
                                 SupplySpec(element.name, pin, element.power_on_when, element=element.name)]
    return manifests


def _models(report: dict) -> List[str]:
    """The models an element's model_set takes, as its report gives them (what model_cmd.py names)"""
    return [model["name"] for model in report["models"]] + ([GROUND_RELAY_MODEL] if "ground_relay" in report else [])


def _endpoints(report: dict) -> Dict[str, str]:
    """An element's bus endpoints that carry traffic, and their kinds: its bound surrogates' (a tick
    source has none), and the GPIO endpoints its links end at without an instance"""
    found = {sub["endpoint"]: sub.get("endpoint_kind") or "other" for sub in report["substitutions"]
             if sub.get("endpoint") and sub["surrogate"] != "Wsts.SimTick"}
    for link in report.get("links") or []:
        if not link.get("instance"):
            found.setdefault(link["endpoint"], "gpio")
    return dict(sorted(found.items()))


def _deployment(report: dict) -> str:
    """The module of an element's topology (what names its models' enumeration, model_cmd.py)"""
    topology = report["topology"]
    return topology.rsplit(".", 1)[0] if "." in topology else topology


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
    result.notices += toolkit.other_pins({element.name: element.manifest for element in system.elements})
    if not check:
        # Before the elements: when one of them fails, what is there is still ours to write again
        output.mkdir(parents=True, exist_ok=True)
        (output / fpp.GENERATED_MARKER).write_text("Generated by fprime-wsts. Safe to delete and regenerate.\n")

    def generate_element(element: ElementSpec) -> None:
        manifest = manifests[element.name]
        root = project or manifest.project_root() or find_project(element.manifest.parent)
        try:
            result.elements[element.name] = generate(root, manifest, output / element.name, check=check, strict=strict)
        except WstsError as error:
            raise WstsError(f"element '{element.name}': {error}") from None

    # The ground element last: it is given commands for the elements the GDS does not reach, with
    # their models as each element's report gives them (after what a missing flight name left out)
    for element in system.elements:
        if element.name != system.ground:
            generate_element(element)
    manifests[system.ground].forwards = [
        Forward(element.name, _deployment(result.elements[element.name].report),
                _models(result.elements[element.name].report), _endpoints(result.elements[element.name].report),
                [supply["name"] for supply in result.elements[element.name].report.get("power", [])])
        for element in system.elements
        if element.name != system.ground and not element.gds and manifests[element.name].bridge != "none"
    ]
    generate_element(system.element(system.ground))
    result.elements = {element.name: result.elements[element.name] for element in system.elements}
    result.notices += [f"element {name}: {notice}" for name, generated in result.elements.items()
                       for notice in generated.notices]
    # Links an element left out, its end not in its topology: the other end is generated again without the link
    dropped: Dict[str, Tuple[str, str]] = {}  # link -> (element that lacks its end, the instance named)
    for name, generated in result.elements.items():
        for drop in generated.report.get("skipped", []):
            if drop["key"] == "links":
                dropped[drop["name"]] = (name, drop["missing"])
    for link in system.links:
        if link.kind == "bus" and link.name in dropped:
            # No master: every board's branch goes with it
            for board, _ in link.boards:
                dropped.setdefault(link.branch(board), dropped[link.name])
        elif link.kind == "bus" and all(link.branch(board) in dropped for board, _ in link.boards):
            # No board: the master's end has nothing to send to, and the bus is left out
            dropped[link.name] = dropped[link.branch(link.boards[0][0])]
    for element in system.elements:
        ends = []
        for end in manifests[element.name].links:
            if end.kind == "bus" and end.role == "master":
                if end.link in dropped:
                    # No board has its end: the master's driver stays substituted, with nothing on its endpoint
                    if dropped[end.link][0] != element.name and not end.dropped:
                        end.dropped = True
                        ends.append(end)
                    continue
                kept = [board for board in end.branches if f"{end.link}.{board}" not in dropped]
                if kept != end.branches:
                    # A board that lacks its end is left off the master's bus
                    end.branches = kept
                    end.peer = ", ".join(peer for peer in end.peer.split(", ")
                                         if peer.partition(".")[0] in kept)
                    ends.append(end)
                continue
            elif end.link in dropped and dropped[end.link][0] != element.name:
                end.dropped = True
                ends.append(end)
        if ends:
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
    def end_description(element: str, name: str) -> dict:
        found = endpoints[element][name]
        # An end declared under `gpio_endpoints` has no instance: the name the system names
        return {"element": element, "instance": found["instance"] or found["endpoint"], "endpoint": found["endpoint"]}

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
                **({"power": {"element": element.power[0], "supply": element.name}}
                   if element.power and any(supply["name"] == element.name for supply in
                                            result.elements[element.power[0]].report.get("power", [])) else {}),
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
                # Written only when given, so descriptions of links without it stay as they were
                **({"timing": link.timing} if link.timing else {}),
                **({"merge_messages": link.merge_messages} if link.merge_messages is not None else {}),
            }
            for link in system.links if link.name not in dropped and link.kind != "bus"
        ] + [
            # A bus is described as its point-to-point links, one per board, so that whatever reads links (the
            # conductor, `links_up`, faults, scenarios) takes a bus as it is: a link per board
            {
                "name": link.branch(board),
                "kind": "bus",
                "bus": link.name,
                "a": end_description(link.a[0], link.name),
                "b": end_description(board, link.branch(board)),
                **({"timing": link.timing} if link.timing else {}),
            }
            for link in system.links if link.kind == "bus" and link.name not in dropped
            for board, _ in link.boards if link.branch(board) not in dropped
        ],
        # Written only when there are buses, so descriptions of systems without them stay as they were
        **({"buses": [
            {
                "name": link.name,
                "wait": link.wait,
                "master": end_description(link.a[0], link.name),
                "boards": [board for board, _ in link.boards if link.branch(board) not in dropped],
            }
            for link in system.links if link.kind == "bus" and link.name not in dropped
        ]} if any(link.kind == "bus" and link.name not in dropped for link in system.links) else {}),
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
