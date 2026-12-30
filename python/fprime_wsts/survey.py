"""Survey of F´ projects, for configuring a simulation: `fprime-wsts survey` and `fprime-wsts init`.

For every F´ project found (a directory with a settings.ini that has an [fprime] section)
it lists the deployments, and for each deployment:

  - the instances of its topology that touch hardware, and what fprime-wsts will do with
    each: replaced from the catalog, kept, or in need of a decision;
  - byte stream drivers by role: the ground link (normally kept), a hub link to another
    computer (a system link), or a device;
  - register interface components (candidates for Wsts.SimRegister), project components
    whose sources look like they open devices, and tick or time sources that will not run
    on a workstation;
  - whether the deployment has a main(), and entry points if it does not;
  - its ID range, command splitters and hubs (for a system's `ids` windows and links);
  - the result of a trial generation with a minimal manifest: substitutions, warnings,
    the first error the generator stops on, and the code that waits on the host (what may
    keep stepped time from working).

It also lists existing WSTS manifests found under the same directories, so an earlier
configuration can be continued instead of started again.

`survey` writes nothing. `init` writes a simulation project from the same findings:
a starter manifest per deployment (and a system manifest when there are several) and a
.gitignore, never over an existing file.
"""

from __future__ import annotations

import argparse
import configparser
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from . import flight_cmake, fpp, hostcheck, hostwait, infer, registers
from .cli import format_warning
from .fpp import WstsError
from .generate import generate, read_registration
from .manifest import CORTEX_M, DEFAULT_CATALOG, SHIM_DOCS, TOOLKIT_ROOT, load_catalog, parse_manifest

WSTS_ROOT = TOOLKIT_ROOT
#: Where editors find the schemas of the manifests (completion and checking while typing)
SCHEMAS = "https://raw.githubusercontent.com/vincewoo/fprime-wsts/main/schemas/"

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "wsts-logs", "logs", "build-artifacts"}
MAX_DEPTH = 4

# Interface kind of a model behind each stock surrogate
SURROGATE_KIND = {
    "Wsts.SimByteStream": "bytestream",
    "Wsts.SimI2c": "i2c",
    "Wsts.SimSpi": "spi",
    "Wsts.SimGpio": "gpio",
    "Wsts.SimRegister": "register",
    "Wsts.SimSpaceWire": "packet",
    "Wsts.SimTick": None,
    "Wsts.SimSamdUsart": "bytestream",
    "Wsts.SimSamdI2c": "i2c",
    "Wsts.SimSamdSpi": "spi",
    "Wsts.SimSamdAdc": "register",
}
SOCKET_DRIVERS = {"Drv.TcpClient", "Drv.TcpServer", "Drv.Udp"}
HOST_TICK_SOURCES = {"Svc.LinuxTimer"}
GROUND_NEIGHBOURS = {"Svc.ComStub", "Svc.FrameAccumulator", "Svc.Ccsds.TcDeframer", "Svc.FprimeDeframer",
                     "Svc.Deframer", "Svc.Framer", "Svc.FprimeFramer", "Svc.Ccsds.TmFramer", "Svc.ComQueue"}

# Text in a component's own sources that suggests it reaches hardware itself
HARDWARE_MARKERS = [
    (re.compile(r'"/dev/[^"]*"'), "opens a /dev path"),
    (re.compile(r"\bioctl\s*\("), "ioctl()"),
    (re.compile(r"\bmmap\s*\("), "mmap()"),
    (re.compile(r"#\s*include\s*<(termios|linux/[\w/]+|sys/ioctl|gpiod|libusb[\w./-]*|i2c/smbus)\.h>"), "Linux device header"),
    (re.compile(r"#\s*include\s*[<\"](vxWorks|sysLib|intLib|iosLib|ioLib|taskLib|semLib|drv/[\w/]+)\.h[>\"]"), "VxWorks header"),
    (re.compile(r"#\s*include\s*[<\"]zephyr/(?:drivers|fs|storage|net|usb|bluetooth)/[\w/]+\.h[>\"]"), "Zephyr driver header"),
    (re.compile(r"\bintConnect\s*\(|\bsysClkConnect\s*\("), "connects an interrupt"),
    (re.compile(r"\bvolatile\s+(U32|U16|U8|uint32_t|uint16_t|uint8_t)\s*\*"), "volatile register pointer"),
    *hostcheck.MICROCONTROLLER,
]


# ----------------------------------------------------------------------
# Discovery
# ----------------------------------------------------------------------


def is_fprime_settings(path: Path) -> bool:
    parser = configparser.ConfigParser(strict=False)
    try:
        parser.read(path)
    except configparser.Error:
        return False
    return parser.has_section("fprime")


def walk(root: Path, depth: int = 0):
    """Directories below root, not following links, skipping build and VCS directories"""
    yield root
    if depth >= MAX_DEPTH:
        return
    try:
        children = sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink())
    except OSError:
        return
    for child in children:
        if child.name in SKIP_DIRS or child.name.startswith("build-") or (child / fpp.GENERATED_MARKER).exists() \
                or fpp.is_toolkit_checkout(child):  # a simulation project's submodule of the toolkit
            continue
        yield from walk(child, depth + 1)


@dataclass
class Found:
    projects: List[Path] = field(default_factory=list)
    manifests: List[dict] = field(default_factory=list)


def discover(dirs: List[Path]) -> Found:
    found = Found()
    framework_dirs: Set[Path] = set()
    seen: Set[Path] = set()
    for top in dirs:
        for directory in walk(top):
            if directory in seen or any(f in directory.parents or f == directory for f in framework_dirs):
                continue
            seen.add(directory)
            # The toolkit's own example is not somebody's project, unless it was asked for
            if (directory == WSTS_ROOT or WSTS_ROOT in directory.parents) and not (top == WSTS_ROOT or WSTS_ROOT in top.parents):
                continue
            settings = directory / "settings.ini"
            if settings.is_file() and is_fprime_settings(settings):
                found.projects.append(directory)
                try:
                    framework_dirs.add(fpp.read_settings(directory).framework_path.resolve())
                except Exception:
                    pass
            for yaml_file in sorted(directory.glob("*.yaml")) + sorted(directory.glob("*.yml")):
                kind = manifest_kind(yaml_file)
                if kind:
                    found.manifests.append({"path": str(yaml_file), "kind": kind})
    return found


def manifest_kind(path: Path) -> Optional[str]:
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return None
    if re.search(r"^system:\s*\S", text, re.M) and re.search(r"^elements:", text, re.M):
        return "system"
    if re.search(r"^deployment:\s*\S", text, re.M):
        return "deployment"
    return None


def framework_pins(framework: Path) -> Dict[str, str]:
    """Versions of fprime-fpp and fprime-tools a framework checkout pins: how its version is told apart"""
    pins = {}
    requirements = framework / "requirements.txt"
    if requirements.is_file():
        for line in requirements.read_text(errors="replace").splitlines():
            match = re.match(r"\s*(fprime-fpp|fprime-tools)==([\w.]+)", line)
            if match:
                pins[match.group(1)] = match.group(2)
    return pins


def find_deployments(project: Path, settings: fpp.ProjectSettings) -> List[Path]:
    """Deployment directories of a project: a Top/ with topology FPP, or a directory its
    CMakeLists.txt adds that defines a topology, outside the framework and the libraries"""
    excluded = {settings.framework_path.resolve(), *(p.resolve() for p in settings.library_locations)}
    deployments = []
    for directory in walk(project):
        if directory.resolve() in excluded or any(e in directory.resolve().parents for e in excluded):
            continue
        top = fpp.topology_directory(directory)
        if top is None or (directory.parent in deployments and fpp.topology_directory(directory.parent) == directory):
            continue  # nothing, or the topology of the deployment above
        cmake = directory / "CMakeLists.txt"
        registers_deployment = fpp.deployment_function(cmake) is not None
        has_topology = any(fpp.TOPOLOGY_DEFINITION.search(f.read_text(errors="replace")) for f in top.glob("*.fpp"))
        if registers_deployment or has_topology:
            deployments.append(directory)
    return deployments


# ----------------------------------------------------------------------
# Analysis of one deployment
# ----------------------------------------------------------------------


def load_model(project: Path, settings: fpp.ProjectSettings, deployment: Path, work: Path):
    """The FPP model of a deployment, read as fprime-wsts reads it (without the simulation)"""
    top_dir = fpp.topology_directory(deployment) or deployment / "Top"
    roots = [settings.framework_path, *settings.library_locations, project]
    config_overrides, _ = fpp.find_config_overrides(roots)
    found_files = fpp.find_fpp_files(roots)
    config_overrides = [o for o in config_overrides if o.winner in found_files and any(r in found_files for r in o.replaced)]
    registration = read_registration(top_dir / "CMakeLists.txt", "register_fprime_module")
    top_fpp = [Path(f).resolve() for f in registration.get("AUTOCODER_INPUTS", []) if f.endswith(".fpp")]
    top_fpp = top_fpp or sorted(top_dir.glob("*.fpp"))
    candidates = [c for c in fpp.select_candidates(found_files, settings.framework_path, config_overrides)
                  if c not in set(top_fpp)]
    fpp.locate_defs(work, candidates)
    model = fpp.analyze(work, fpp.depend(work, top_fpp) + top_fpp)
    local = [t for t in model.topologies.values() if t.file in top_fpp or t.file.parent == top_dir]
    return model, fpp.deployment_topologies(local)


def restriction(component: fpp.Component, stop_at: List[Path]) -> Optional[str]:
    found = flight_cmake.restricted_from_host(component.file.parent, stop_at)
    return f"restrict_platforms({found[0]})" if found else None


def hardware_markers(component: fpp.Component) -> List[str]:
    directory = component.file.parent
    hits: List[str] = []
    cmake = directory / "CMakeLists.txt"
    commands = flight_cmake.read_commands(cmake.read_text(errors="replace")) if cmake.is_file() else []
    named = [(flight_cmake.off_host(c), f) for c in commands for f in flight_cmake.named_sources(c, directory)]
    # Sources that the module compiles for its target alone
    elsewhere = {f for off, f in named if off} - {f for off, f in named if not off}
    for source in sorted(list(directory.glob("*.cpp")) + list(directory.glob("*.hpp")) + list(directory.glob("*.c"))):
        if source.resolve() in elsewhere:
            continue
        try:
            text = source.read_text(errors="replace")
        except OSError:
            continue
        for pattern, what in HARDWARE_MARKERS:
            match = pattern.search(text)
            if match:
                line = text[:match.start()].count("\n") + 1
                hits.append(f"{what} ({source.name}:{line})")
    return hits


DATA_PORTS = {"send", "$send", "recv", "$recv"}
# What may stand between a hub and its driver: an adapter, or framing by the communications components
HUB_LINK_PARTS = GROUND_NEIGHBOURS | {"Drv.ByteStreamBufferAdapter", "Svc.PassThroughRouter"}
HUB_DRIVER_PORTS = {"toBufferDriver", "toBufferDriverReturn", "fromBufferDriver", "fromBufferDriverReturn"}


def data_peers(topology: fpp.Topology, name: str, ports: Optional[Set[str]] = None) -> Set[str]:
    """Instances connected to `name` on the given ports of `name` (all ports when None)"""
    out = set()
    for c in topology.connections:
        if c.from_instance == name and (ports is None or c.from_port in ports):
            out.add(c.to_instance)
        if c.to_instance == name and (ports is None or c.to_port in ports):
            out.add(c.from_instance)
    return out


def bytestream_role(model: fpp.Model, topology: fpp.Topology, name: str) -> str:
    """ground, hub or device, from where the driver's data goes: what its send and recv ports are
    connected to. A hub is looked for through what may stand between it and its driver, and counts
    only by its driver ports: a hub may also hand files to the ground link's queue."""
    def component(i: str) -> str:
        return model.instances[i].component if i in model.instances else ""

    peers = data_peers(topology, name, DATA_PORTS)
    if any(component(p) == "Svc.GenericHub" for p in peers):
        return "hub"
    parts, waiting = set(), {p for p in peers if component(p) in HUB_LINK_PARTS}
    while waiting:
        part = waiting.pop()
        parts.add(part)
        waiting |= {p for p in data_peers(topology, part) if component(p) in HUB_LINK_PARTS} - parts
    if any(component(hub) == "Svc.GenericHub" and data_peers(topology, hub, HUB_DRIVER_PORTS) & parts
           for hub in topology.instances):
        return "hub"
    components = {component(p) for p in peers}
    if components & GROUND_NEIGHBOURS or any(p.split(".")[0].startswith("Com") for p in peers):
        return "ground"
    return "device"


def ground_driver_behind(model: fpp.Model, topology: fpp.Topology, name: str, replaces: Dict[str, str],
                         stops: List[Path]) -> Optional[str]:
    """The driver that a component between it and the ground link hands its bytes to: the one instance on ports of it
    that carry buffers, other than those of the ground link, that a workstation cannot run"""
    def carries_buffers(port: str) -> bool:
        definition = model.port_defs.get(_port_type(model, name, port) or "")
        return definition is not None and any(type_ == "Fw.Buffer" for _, type_, _ in definition.params)

    component = model.components[model.instances[name].component]
    found = set()
    for peer in data_peers(topology, name, {p for p in component.ports if p not in DATA_PORTS and carries_buffers(p)}):
        other = model.components.get(model.instances[peer].component) if peer in model.instances else None
        if other is not None and (other.name in replaces or restriction(other, stops) or hardware_markers(other)):
            found.add(peer)
    return found.pop() if len(found) == 1 else None


def is_bytestream(component: fpp.Component) -> bool:
    names = set(component.ports)
    return {"send", "recv"} <= names or {"send", "$recv"} <= names


def is_buffer_driver(component: fpp.Component) -> bool:
    """A driver on F Prime's buffer driver interface, named by its FPP, passing packets both ways"""
    if not {"bufferIn", "bufferOut"} <= set(component.ports):
        return False
    return re.search(r"^\s*import\s+Drv\s*\.\s*\w*BufferDriver\b", component.file.read_text(errors="replace"), re.M) is not None


def is_gpio_driver(component: fpp.Component) -> bool:
    """A driver on F Prime's GPIO interface, named by its FPP"""
    return re.search(r"^\s*import\s+Drv\s*\.\s*Gpio\b", component.file.read_text(errors="replace"), re.M) is not None


def code_lines(deployment: Path, instance_base: str) -> List[str]:
    """Lines of the deployment's hand-written code that set up an instance"""
    lines = []
    pattern = re.compile(rf"\b{re.escape(instance_base)}\s*\.\s*(configure|open|start|setup|init)\w*\s*\(")
    for source in sorted(deployment.rglob("*.cpp")) + sorted(deployment.rglob("*.hpp")):
        if any(part.startswith("build-") for part in source.parts):
            continue
        for number, line in enumerate(source.read_text(errors="replace").splitlines(), 1):
            if pattern.search(line):
                lines.append(f"{source.relative_to(deployment)}:{number}: {line.strip()}")
    return lines[:6]


def entry_points(deployment: Path) -> Tuple[bool, List[str]]:
    has_main = False
    entries = []
    for source in sorted(deployment.rglob("*.cpp")):
        if any(part.startswith("build-") for part in source.parts) or "/test/" in source.as_posix():
            continue
        text = source.read_text(errors="replace")
        if re.search(r"\bint\s+main\s*\(", text):
            has_main = True
        for match in re.finditer(r'^\s*(extern\s+"C"\s+)?[\w:<>\*\s]+?\b(\w+)\s*\(([^)]*)\)\s*\{', text, re.M):
            if match.group(1):
                line = text[:match.start()].count("\n") + 1
                entries.append(f"{source.relative_to(deployment)}:{line}: {' '.join(match.group(0).rstrip('{').split())}")
    return has_main, entries[:8]


def splitter_sources(project: Path, deployment: Path) -> List[Path]:
    """Where a deployment configures its command splitters: its own code and the project's configuration"""
    return [source for directory in (deployment, project / "config") if directory.is_dir()
            for source in sorted(directory.rglob("*"))
            if source.is_file() and source.suffix in (".cpp", ".hpp", ".fpp", ".h")
            and not any(p.startswith("build-") for p in source.parts)]


def splitter_bases(project: Path, deployment: Path) -> List[str]:
    """How command splitters are configured: the remote opcode base"""
    hits = []
    for source in splitter_sources(project, deployment):
        for number, line in enumerate(source.read_text(errors="replace").splitlines(), 1):
            if re.search(r"cmdSplitter\w*\.configure\s*\(|OPCODE_BASE|BASE_OPCODE", line):
                hits.append(f"{source.relative_to(project)}:{number}: {line.strip()}")
    return hits[:6]


def analyse(project: Path, settings: fpp.ProjectSettings, deployment: Path, catalog_replaces: Dict[str, str],
            trial: bool) -> dict:
    rel = deployment.relative_to(project).as_posix()
    result: dict = {"deployment": rel, "name": deployment.name, "directory": str(deployment)}
    top_dir = fpp.topology_directory(deployment)
    top_name = top_dir.relative_to(deployment).as_posix() if top_dir else "Top"
    if top_name != "Top":
        result["topology_dir"] = top_name
    stops = [settings.framework_path, *settings.library_locations, project]
    with tempfile.TemporaryDirectory(prefix="wsts-survey-") as scratch:
        try:
            model, local = load_model(project, settings, deployment, Path(scratch))
        except WstsError as error:
            result["model_error"] = str(error)
            return result
    if len(local) != 1:
        result["topologies"] = [t.name for t in local]
        where = f"{top_name}/"
        result["model_error"] = (f"{len(local)} topologies in {where}: the manifest must name one with 'topology:'"
                                 if local else f"no topology found in {where}")
        if not local:
            return result
    topology = local[0]
    result["topology"] = topology.name
    framework = settings.framework_path.resolve()
    used = {model.instances[name].component for name in topology.instances}
    configured = any("framing-selection" in f.read_text(errors="replace") for f in deployment.glob("fprime-gds.y*ml"))
    if "Svc.FprimeDeframer" in used and "Svc.Ccsds.TcDeframer" not in used and not configured:
        result["gds_framing"] = "fprime"

    instances = []
    ids = []
    blocks = []
    endpoints: Dict[str, List[str]] = {}
    for name in topology.instances:
        instance = model.instances[name]
        ids += [instance.base_id, max(instance.base_id, instance.max_id)]
        component = model.components.get(instance.component)
        if component is None:
            continue
        if component.commands or component.events or component.channels or component.params:
            blocks.append((instance.base_id, max(instance.base_id, instance.max_id)))
        in_framework = framework in component.file.resolve().parents
        entry = {"instance": name, "component": component.name}
        notes = []
        surrogate = catalog_replaces.get(component.name)
        restricted = restriction(component, stops)
        if surrogate:
            entry["action"] = "catalog"
            entry["surrogate"] = surrogate
            entry["endpoint"] = instance.base_name
            entry["model_kind"] = SURROGATE_KIND.get(surrogate)
        if is_bytestream(component):
            entry["bytestream_role"] = bytestream_role(model, topology, name)
            # A component of the project that reaches no hardware stands between the ground link and its driver
            portable = not surrogate and not in_framework and not restricted and not hardware_markers(component)
            behind = ground_driver_behind(model, topology, name, catalog_replaces, stops) \
                if entry["bytestream_role"] == "ground" and portable else None
            if behind is not None:
                entry["ground_driver"] = behind
                entry["action"] = f"keep (between the ground link and its driver, {behind})"
            elif entry["bytestream_role"] == "ground" and component.name not in SOCKET_DRIVERS:
                # A ground link that is not a socket (a radio behind a UART): the driver is replaced, and a
                # ground relay carries its endpoint to the GDS
                entry["ground_relay"] = instance.base_name
                entry["action"] = ("catalog; ground link carried to the GDS by ground_relay" if surrogate else
                                   "substitute with Wsts.SimByteStream; ground link carried to the GDS by ground_relay")
            elif component.name in SOCKET_DRIVERS or not surrogate:
                if entry["bytestream_role"] == "ground":
                    entry["action"] = "keep (ground link)"
                elif entry["bytestream_role"] == "hub":
                    entry["action"] = "link end (system); alone: substitute with Wsts.SimByteStream"
                elif not surrogate:
                    entry["action"] = "decide: device on a socket/driver the catalog does not know"
        roles = registers.register_roles(component, model.port_defs)
        if not in_framework and any(r != "interrupt" for r in roles.values()):
            entry["action"] = entry.get("action") or "decide: register interface (Wsts.SimRegister)"
            entry["register_ports"] = roles
            if entry["action"].startswith("decide: register"):
                entry["stand_in"] = "Wsts.SimRegister"
        if not in_framework and not surrogate and "action" not in entry and is_buffer_driver(component):
            entry["action"] = "decide: buffer driver, as SpaceWire drivers are (Wsts.SimSpaceWire)"
            entry["stand_in"] = "Wsts.SimSpaceWire"
        if not in_framework and not surrogate and "action" not in entry and is_gpio_driver(component):
            entry["action"] = "decide: GPIO driver (Wsts.SimGpio)"
            entry["stand_in"] = "Wsts.SimGpio"
        if restricted and not surrogate:
            entry["action"] = entry.get("action") or "decide: cannot build on Linux, needs a surrogate"
            notes.append(restricted)
        if not in_framework and not surrogate and "action" not in entry:
            markers = hardware_markers(component)
            if markers:
                entry["action"] = "decide: project component that may reach hardware"
                notes += markers
        if "action" in entry:
            setup = code_lines(deployment, instance.base_name)
            if setup:
                entry["setup_code"] = setup
            if notes:
                entry["notes"] = notes
            instances.append(entry)
        if surrogate or entry.get("bytestream_role") in ("hub",):
            endpoints.setdefault(instance.base_name, []).append(name)

    # The driver behind an adapter is the end of the ground link: its endpoint goes to the GDS
    for entry in [e for e in instances if "ground_driver" in e]:
        driver = next((e for e in instances if e["instance"] == entry["ground_driver"]), None)
        if driver is not None:
            driver["bytestream_role"] = "ground"
            driver["ground_relay"] = model.instances[driver["instance"]].base_name
            driver["action"] += "; ground link carried to the GDS by ground_relay"
        del entry["bytestream_role"]
    for entry in instances:
        # Nothing of the toolkit has its ports: `scaffold` starts a surrogate that has
        if entry["action"].startswith("decide") and "stand_in" not in entry and (
                "needs a surrogate" in entry["action"] or any("microcontroller" in n for n in entry.get("notes", []))):
            entry["scaffold"] = f"fprime-wsts scaffold {entry['component']}"

    # Tick and time sources that a workstation will not drive
    cycle_targets = {c.to_instance for c in topology.connections
                     if _port_type(model, c.to_instance, c.to_port) == "Svc.Cycle"}
    tick_sources = sorted({c.from_instance for c in topology.connections
                           if _port_type(model, c.to_instance, c.to_port) == "Svc.Cycle"} - cycle_targets)
    timing = []
    for source in tick_sources:
        component = model.instances[source].component
        timing.append({"role": "rate group tick", "instance": source, "component": component,
                       "handled": component in HOST_TICK_SOURCES or component in catalog_replaces})
    if topology.time_source and topology.time_source in model.instances:
        component = model.instances[topology.time_source].component
        comp = model.components.get(component)
        timing.append({"role": "time source", "instance": topology.time_source, "component": component,
                       "handled": bool(comp and framework in comp.file.resolve().parents) or component in catalog_replaces})

    has_main, entries = entry_points(deployment)
    components_used = {model.instances[n].component for n in topology.instances}
    result.update({
        "toolchain": settings.default_toolchain,
        "instance_count": len(topology.instances),
        "id_range": [hex(min(ids)), hex(max(ids))] if ids else None,
        # The IDs of its dictionary, by instance: for add-element (survey() leaves them out of the report)
        "id_blocks": blocks,
        "hardware": instances,
        "timing": timing,
        "has_main": has_main,
        "entry_points": [] if has_main else entries,
        "hubs": sorted(n for n in topology.instances if model.instances[n].component == "Svc.GenericHub"),
        "splitters": sorted(n for n in topology.instances if model.instances[n].component == "Svc.CmdSplitter"),
        "splitter_config": splitter_bases(project, deployment) if "Svc.CmdSplitter" in components_used else [],
        "endpoint_collisions": {k: v for k, v in endpoints.items() if len(v) > 1},
    })
    if result["splitters"]:
        result["splitter_base"] = infer.splitter_base(splitter_sources(project, deployment), result["splitters"])
    if trial:
        result["trial"] = trial_generate(project, deployment, result)
        if "vxworks" in result["trial"].get("filled_in", {}).get("shims", []):
            for h in instances:
                # What marked it is the API that the shim provides: nothing is left to decide
                if h.get("notes") and all(note.startswith("VxWorks header") for note in h["notes"]) \
                        and h["action"].startswith("decide: project component"):
                    h["action"] = "keep (its VxWorks calls run on the shim: `shims: [vxworks]`)"
    return result


def _port_type(model: fpp.Model, instance: str, port: str) -> Optional[str]:
    if instance not in model.instances:
        return None
    component = model.components.get(model.instances[instance].component)
    found = component.ports.get(port) if component else None
    return found.type if found else None


def ground_links(hardware: List[dict]) -> Tuple[List[str], Optional[dict]]:
    """The ground links of a deployment: the socket drivers to keep, and the first one that is not a
    socket (an entry with `ground_relay`), whose driver is replaced and carried to the GDS by a ground relay"""
    keep = [h["instance"] for h in hardware if h.get("bytestream_role") == "ground" and "ground_relay" not in h]
    relay = next((h for h in hardware if "ground_relay" in h), None)
    return keep, relay


def minimal_manifest(project: Path, deployment_rel: str, analysis: dict, base: Path) -> dict:
    keep, relay = ground_links(analysis.get("hardware", []))
    data: dict = {"project": os.path.relpath(project, base), "deployment": deployment_rel}
    if keep:
        data["keep"] = keep
    if relay is not None and not keep:
        data["ground_relay"] = {"endpoint": relay["ground_relay"]}
        if "scaffold" in relay:
            del data["ground_relay"]  # its surrogate is not written yet
        elif "surrogate" not in relay:
            data["substitute"] = [{"instance": relay["instance"], "with": "Wsts.SimByteStream"}]
    if len(analysis.get("topologies", [])) > 1:
        data["topology"] = analysis["topologies"][0]
    if analysis.get("topology_dir"):
        data["topology_dir"] = analysis["topology_dir"]
    if not analysis.get("has_main", True):
        calls = infer.entry_calls(analysis.get("entry_points", []))
        if calls and calls.complete:
            data["main"] = {"generate": True, "declarations": "\n".join(entry_declarations(analysis)),
                            "start": calls.start, "stop": calls.stop}
    return data


def entry_declarations(d: dict) -> List[str]:
    return [re.sub(r"\s*\{?\s*$", ";", e.split(": ", 1)[-1]) for e in d.get("entry_points", [])]


def stand_ins(d: dict) -> List[dict]:
    """The instances that a surrogate of the toolkit stands in for, by the interface they have"""
    return [h for h in d.get("hardware", []) if "stand_in" in h]


def trial_generate(project: Path, deployment: Path, analysis: dict) -> dict:
    """Generate with a minimal manifest, writing nothing, and keep what it says. Then again with
    the entries that answer what it reported: those that hold are `filled_in`, and go in the
    starter manifest."""
    with tempfile.TemporaryDirectory(prefix="wsts-trial-") as scratch:
        base = Path(scratch)
        data = minimal_manifest(project, deployment.relative_to(project).as_posix(), analysis, base)
        # Drivers whose surrogates are still to be written: kept for the trial, which then sees the rest
        unwritten = [h for h in analysis.get("hardware", []) if "scaffold" in h]
        if unwritten:
            data["keep"] = [*data.get("keep", []), *(h["instance"] for h in unwritten)]
        trial = _attempt(project, data, base)
        requirements = trial.pop("host_requirements", None)
        if requirements is None:
            return trial
        missing = hostcheck.probe(requirements, base / "out")["missing"]
        shims = sorted({*hostcheck.shims_needed(requirements["system_headers"]), *requirements.get("shims", [])})
        shimmed = hostcheck.shim_headers() if shims else {}
        stubs = infer.stub_candidates(requirements, [m for m in missing if m["name"] not in shimmed])
        entries = [("shims", shim) for shim in shims] + [("stub_variants", module) for module in stubs] \
            + [("substitute", h["instance"]) for h in stand_ins(analysis)]
        surrogates = {h["instance"]: h["stand_in"] for h in stand_ins(analysis)}

        def attempt(chosen: List[Tuple[str, str]]) -> Optional[Tuple[dict, List[dict]]]:
            found = _attempt(project, _with(data, chosen, surrogates), base)
            needs = found.pop("host_requirements", None)
            return None if needs is None else (found, hostcheck.probe(needs, base / "out")["missing"])

        accepted: List[Tuple[str, str]] = []
        found = attempt(entries) if entries else None
        if found is not None:
            accepted = entries
        elif len(entries) > 1:  # one of them does not hold: which
            for entry in entries:
                single = attempt([*accepted, entry])
                if single is not None:
                    accepted, found = [*accepted, entry], single
        if found is not None:
            before, after = infer.blocked_modules(missing), infer.blocked_modules(found[1])
            useless = [e for e in accepted if e[0] == "stub_variants" and not before[e[1]] - after.get(e[1], set())]
            if useless:
                accepted = [e for e in accepted if e not in useless]
                found = attempt(accepted) if accepted else None
        if found is not None:
            trial, missing = found
        trial["filled_in"] = {}
        for kind, value in accepted:
            trial["filled_in"].setdefault(kind, []).append(value)
        trial["host_missing"] = [
            {"kind": m["kind"], "name": m["name"],
             "needed_by": [{"module": n["module"], "line": n.get("line", 0),
                            "file": os.path.relpath((base / "out" / n["file"]).resolve(), project.resolve())}
                           for n in m["needed_by"]]} for m in missing]
        return trial


def _with(data: dict, entries: List[Tuple[str, str]], surrogates: Dict[str, str]) -> dict:
    """A minimal manifest with the entries of `trial_generate` added"""
    data = {**data}
    for kind, value in entries:
        if kind == "shims":
            data["shims"] = [*data.get("shims", []), value]
        elif kind == "substitute":
            data["substitute"] = [*data.get("substitute", []), {"instance": value, "with": surrogates[value]}]
        else:
            data["cmake"] = {"stub_variants": [*data.get("cmake", {}).get("stub_variants", []), value]}
    return data


def _attempt(project: Path, data: dict, base: Path) -> dict:
    """One trial generation: what it says, with `host_requirements` when it succeeded"""
    trial: dict = {"manifest": data}
    try:
        manifest = parse_manifest(data, base / "wsts.yaml")
        result = generate(project, manifest, base / "out", check=True)
        report = result.report
    except WstsError as error:
        trial["error"] = str(error)
        return trial
    except Exception as error:  # an unexpected failure is still worth reporting
        trial["error"] = f"{type(error).__name__}: {error}"
        return trial
    trial["substitutions"] = [
        {k: s[k] for k in ("instance", "flight_component", "surrogate", "chosen_by", "endpoint")}
        for s in report.get("substitutions", [])
    ]
    trial["warnings"] = report.get("warnings", [])
    trial["kept_hardware_instances"] = report.get("kept_hardware_instances", [])
    trial["configure_options"] = report.get("configure_options", [])
    # What may keep stepped time from working (docs/stepped-time.md), before anything is built
    trial["waits_on_host"] = report.get("time", {}).get("waits_on_host", [])
    trial["host_requirements"] = report["host_requirements"]
    if result.full_table:
        trial["command_table"] = result.full_table
    trial["stubs"] = {v["module"]: v.get("variant_with_build_testing_lacks", {}).get("functions", [])
                      for v in report.get("testing_variants", [])}
    return trial


# ----------------------------------------------------------------------
# Output
# ----------------------------------------------------------------------


def name_elements(projects: List[dict]) -> None:
    """The element name of each analysed deployment (`element`): the deployment's, or its project's
    where two projects have a deployment of the same name"""
    analysed = [(p, d) for p in projects for d in p.get("deployments", []) if "topology" in d]
    names = [element_name(d["name"]) for _, d in analysed]
    taken: Set[str] = set()
    for (project, d), name in zip(analysed, names):
        if names.count(name) > 1 and len({p["root"] for p, _ in analysed}) > 1:
            name = element_name(Path(project["root"]).name)
        base, number = name, 2
        while name in taken:
            name, number = f"{base}{number}", number + 1
        taken.add(name)
        d["element"] = name


def system_hints(projects: List[dict]) -> dict:
    name_elements(projects)
    deployments = [(p, d) for p in projects for d in p.get("deployments", []) if "topology" in d]
    hub_ends = []
    ground = []
    ground_elements = []
    for project, d in deployments:
        for h in d.get("hardware", []):
            if h.get("bytestream_role") == "hub":
                hub_ends.append({"deployment": d["name"], "element": d["element"], "project": project["root"], "instance": h["instance"],
                                 "component": h["component"], "setup_code": h.get("setup_code", [])})
            if h.get("bytestream_role") == "ground":
                ground.append(d["name"])
                ground_elements.append(d["element"])
    windows = infer.id_windows({d["element"]: d for _, d in deployments})
    return {"hub_link_ends": hub_ends, "ids": {name: list(window) for name, window in windows.items()},
            "splitters": sorted(d["element"] for _, d in deployments if d.get("splitters")),
            "ground_candidates": sorted(set(ground)),
            "ground_elements": sorted(set(ground_elements))}


def element_name(deployment: str) -> str:
    return re.sub(r"[^a-z0-9_]", "", deployment.lower()) or "element"


def model_endpoints(d: dict) -> List[Tuple[str, str, dict]]:
    """The bus endpoints of a deployment that a device model answers on: (endpoint, kind, entry)"""
    found = []
    for h in d.get("hardware", []):
        if h.get("bytestream_role") in ("hub", "ground"):
            continue
        if h.get("model_kind"):
            found.append((h["endpoint"], h["model_kind"], h))
        elif "stand_in" in h:
            found.append((h["instance"].rsplit(".", 1)[-1], SURROGATE_KIND[h["stand_in"]], h))
    return found


def starter_models(report: dict, target: Path, only: Set[str], reuse: bool = True) -> Dict[str, List[dict]]:
    """A model skeleton (newmodel.py) for each bus endpoint of the analysed deployments whose
    element is in `only`, in target/Models; the manifest entries by element name. A model that exists is
    reused, or with `reuse` off is another computer's: the new one is then named after its element."""
    from .newmodel import model_name, new_model

    analysed = [d for p in report["projects"] for d in p.get("deployments", []) if "topology" in d]
    taken: Dict[str, int] = {}
    for d in analysed:
        for endpoint, _, _ in model_endpoints(d):
            taken[endpoint] = taken.get(endpoint, 0) + 1
    entries: Dict[str, List[dict]] = {}
    for d in analysed:
        if d["element"] not in only:
            continue
        for endpoint, kind, h in model_endpoints(d):
            base = endpoint[:1].upper() + endpoint[1:]
            # The same endpoint name in two deployments: a model each
            prefix = re.sub(r"\W", "", d["element"].title()) if taken[endpoint] > 1 else ""
            if not reuse and (target / "Models" / f"{base}Model.hpp").exists():
                prefix = re.sub(r"\W", "", d["element"].title())
            name = re.sub(r"\W", "_", f"{prefix}{base}Model")
            entry = {"name": model_name(name), "class": f"Sim::{name}", "header": f"Models/{name}.hpp",
                     "endpoint": endpoint, "kind": kind}
            if kind in ("i2c", "packet"):
                entry["address"] = "any"
            if not (target / "Models" / f"{name}.hpp").exists():
                new_model(target, name, kind, endpoint, edit=False)
            entries.setdefault(d["element"], []).append({**entry, "_for": f"{h['instance']} ({h['component']})"})
    return entries


def starter_manifest(project_root: Path, d: dict, sim_dir: Path, system: bool,
                     models: Optional[List[dict]] = None, by: str = "init") -> str:
    rel_project = os.path.relpath(project_root, sim_dir)
    lines = [
        f"# yaml-language-server: $schema={SCHEMAS}wsts.schema.json",
        f"# WSTS manifest for {d['name']} (starter written by fprime-wsts {by}).",
        "# Every TODO is a decision that needs someone who knows the project: see the user guide,",
        "# \"Survey the deployment\" (docs/user-guide/survey.md) and \"Write the manifest\".",
        f"project: {rel_project}",
        f"deployment: {d['deployment']}",
    ]
    if len(d.get("topologies", [])) > 1:
        lines.append(f"topology: {d['topologies'][0]}   # TODO: which topology is the deployment's")
    if d.get("topology_dir"):
        lines.append(f"topology_dir: {d['topology_dir']}   # the directory with the topology: not Top/")
    keep, relay = ground_links(d.get("hardware", []))
    ground = keep + ([relay["instance"]] if relay else [])
    if keep:
        lines += ["", "# The ground link stays real so the GDS connects as in flight", "keep:"]
        lines += [f"  - {name}" for name in keep]
    elif relay is not None:
        lines += ["", f"# The ground link, {relay['instance']} ({relay['component']}), is not a socket: its driver is",
                  "# replaced, and a ground relay carries its endpoint to the GDS over TCP, byte for byte. The",
                  "# flight software above the driver (framing, the radio's manager) runs as in flight.",
                  "ground_relay:", f"  endpoint: {relay['ground_relay']}"]
    if not d.get("has_main", True):
        calls = infer.entry_calls(d.get("entry_points", []))
        lines += ["", "# The deployment has no main(): the target OS calls its entry points. The generated main()",
                  "# calls them instead (hostname and port come from -a and -p). Entry points found:"]
        lines += [f"#   {e}" for e in d.get("entry_points", [])] or ["#   (none)"]
        if calls is None:
            lines.append("# TODO: say which function starts the deployment, and with which arguments")
        elif not calls.complete:
            lines.append(f"# TODO: give the arguments marked TODO: {'; '.join(calls.assumed)}")
        elif calls.assumed:
            lines.append(f"# TODO: check the arguments given as 0 or \"\": {'; '.join(calls.assumed)}. The target's start-up")
            lines.append("# script has the flight values. (The port of a link the simulation replaces does not matter.)")
        lines += ["main:", "  generate: true", "  declarations: |"]
        lines += [f"    {decl}" for decl in entry_declarations(d)] or ["    // declarations of the entry points"]
        lines.append(f"  start: {calls.start if calls else 'TODO(hostname, port)'}")
        if calls is None or calls.stop:
            lines.append(f"  stop: {calls.stop if calls else 'TODO()'}")
    trial = d.get("trial", {})
    filled = trial.get("filled_in", {})
    if filled.get("shims") == [CORTEX_M]:
        lines += ["", "# Project code sleeps with the processor's own instruction (wfi): the toolkit's shim has it wait",
                  f"# for the next tick of the simulation ({SHIM_DOCS[CORTEX_M]})", f"shims: [{CORTEX_M}]"]
    elif filled.get("shims"):
        lines += ["", "# Project code calls this operating system's API without a guard: the toolkit's shim of it",
                  f"# compiles that code unchanged and runs it in simulated time ({', '.join(SHIM_DOCS[s] for s in filled['shims'])})",
                  f"shims: [{', '.join(filled['shims'])}]"]
    # A surrogate of the toolkit settles these, unless the trial could not generate with it
    settled = [h for h in stand_ins(d) if "filled_in" not in trial or h["instance"] in filled.get("substitute", [])]
    decide = [h for h in d.get("hardware", []) if h.get("action", "").startswith("decide") and h not in settled]
    if decide:
        written = [h for h in decide if "scaffold" in h]
        rest = [h for h in decide if h not in written]
        if written:
            lines += ["", "# TODO: drivers that need a surrogate of this project. Each command writes one that builds, with the",
                      "# ports and the public methods of the driver, and names it in this manifest. Run them in this",
                      "# directory, then check what they wrote (docs/user-guide/surrogates.md, \"Drivers with ports of their own\"):"]
            for component in dict.fromkeys(h["component"] for h in written):
                names = ", ".join(h["instance"] for h in written if h["component"] == component)
                command = f"fprime-wsts scaffold {component}"
                lines.append(f"#   {command}{'' if not system else ' --manifest <this file>'}   # {names}")
        if rest:
            lines += ["", "# TODO: instances that need a decision (substitute, keep, or a project surrogate):"]
        for h in rest:
            lines.append(f"#   {h['instance']} ({h['component']}): {h['action'].split(': ', 1)[-1]}")
    why = {"Wsts.SimRegister": ["# A register interface component: the generator writes Wsts.SimRegister",
                                "# again with its port types; the flight drivers run unchanged"],
           "Wsts.SimSpaceWire": ["# A driver on F Prime's buffer driver interface, as SpaceWire drivers are: each buffer is a",
                                 "# packet on its endpoint. If it is no packet link, take this entry out."],
           "Wsts.SimGpio": ["# A driver of the project's own on F Prime's GPIO interface: its pin is a bus endpoint. A pin",
                            "# that switches the power of devices, or of another computer, can do so in the simulation too:",
                            "# docs/user-guide/power.md"]}
    substitutes = [(h, h["stand_in"], why[h["stand_in"]]) for h in settled]
    if relay is not None and not keep and "surrogate" not in relay and "scaffold" not in relay:
        substitutes.append((relay, "Wsts.SimByteStream", [
            "# The ground link's driver, which the catalog does not know: the ground relay is the device on",
            "# the endpoint of this surrogate"]))
    if not system:
        substitutes += [(h, "Wsts.SimByteStream", [
            "# Simulated alone, a hub driver becomes a bus endpoint with nothing behind it, as if the",
            "# other computer were silent. Kept as a real socket it reports the link down, and flight",
            "# software's handling of that (events about the link, sent through the hub) runs too:",
            "# keep it only if that is what the user wants to test."])
            for h in d.get("hardware", []) if h.get("bytestream_role") == "hub"]
    if substitutes:
        lines += ["", "substitute:"]
        for h, surrogate, why in substitutes:
            lines += [f"  {line}" for line in why]
            lines += [f"  - instance: {h['instance']}", f"    with: {surrogate}"]
    endpoints = [e for e in model_endpoints(d) if "stand_in" not in e[2] or e[2] in settled]
    cmake: List[str] = []
    if models:
        cmake.append("  depends: [Models]   # the module of the models, for the generated set-up")
        lines += ["", f"# Device models started by `fprime-wsts {by} --models` (in Models/): each answers on its",
                  "# endpoint from the first run, and takes a value or a signal (model_set <name> value",
                  "# \"sine(offset=25, amplitude=5, period=60)\"). TODO: give each its device's registers and",
                  "# behaviour (Models/<class>.cpp), or replace it with a stock model. An I2C or packet model answers",
                  "# every address (address: any) until it is given the device's.",
                  "models:"]
        for entry in models:
            fields = ", ".join(f"{k}: {v}" for k, v in entry.items() if not k.startswith("_"))
            lines.append(f"  - {{{fields}}}   # {entry['_for']}")
    elif endpoints:
        lines += ["", "# Bus endpoints that will exist. Without a model: an I2C transaction fails (address error),",
                  "# an SPI read is zeros, a byte stream accepts what is sent and nothing answers, a GPIO holds",
                  "# its level. Nothing here is needed for a first run: add a model (stock or written) when what",
                  "# you test needs the device to answer (docs/user-guide/device-models.md).",
                  "# models:"]
        for endpoint, kind, h in endpoints:
            lines.append(f"#   - {{name: ..., class: ..., endpoint: {endpoint}, kind: {kind}}}"
                         f"   # {h['instance']} ({h['component']})")
    for module in filled.get("stub_variants", []):
        lacks = trial.get("stubs", {}).get(module, [])
        cmake += [f"  # {module} needs what only the target has. Its CMakeLists.txt has a variant without it, under",
                  "  # if (BUILD_TESTING): that module alone is read so." + (
                      f" The variant does not define {', '.join(lacks[:4])}." if lacks else "")]
    if filled.get("stub_variants"):
        cmake.append(f"  stub_variants: [{', '.join(filled['stub_variants'])}]")
    if cmake:
        lines += ["", "cmake:", *cmake]
    if trial.get("host_missing"):
        lines += ["", "# TODO: the build needs these, and this machine does not have them:"]
        for m in trial["host_missing"]:
            users = [f"{n['file']}:{n['line']}" if n.get("line") else n["module"] for n in m["needed_by"]]
            lines.append(f"#   {m['kind']} {m['name']}" + (f" ({', '.join(users[:2])})" if users else ""))
        lines += ["# Install the package that has it. For a header of the target's sysroot, write a stand-in with what",
                  "# the code uses from it, host/include/<its path>, and put its directory on the include path: in a",
                  "# file host.cmake here, include_directories(\"${CMAKE_CURRENT_LIST_DIR}/host/include\"), named in",
                  "# this manifest under cmake: {include_early: [host.cmake]}."]
    for t in d.get("timing", []):
        if not t["handled"] and not any("scaffold" in h and h["instance"] == t["instance"] for h in decide):
            lines += ["", f"# TODO: {t['role']} {t['instance']} ({t['component']}) is a project component that will "
                      "probably not run on a workstation: it needs a project surrogate (docs/surrogate-guide.md)."]
    if ground and d.get("gds_framing"):
        lines += ["", "# The ground link is framed with the F Prime protocol (Svc.FprimeDeframer), not with the CCSDS'",
                  "# that the GDS expects by default",
                  "run:", f"  gds_args: [--framing-selection, {d['gds_framing']}]"]
    if not system:
        if not ground:
            lines += ["", "# NOTE: no ground link of its own: the GDS cannot connect to this deployment alone.",
                      "# Drive it through the bridge (WstsBridge, scenarios), or simulate it in a system."]
        lines += ["", "bridge: tcp:50100"]
    return "\n".join(lines) + "\n"


def starter_system(elements: List[Tuple[str, str]], hints: dict, name: str) -> str:
    lines = [f"# yaml-language-server: $schema={SCHEMAS}wsts-system.schema.json",
             "# WSTS system manifest (starter written by fprime-wsts init).",
             f"system: {name}", ""]
    if hints["ground_elements"]:
        lines.append(f"ground: {hints['ground_elements'][0]}   # element the GDS connects to")
    ids = hints.get("ids", {})
    lines.append("")
    if hints.get("splitters") and not ids:
        lines += [f"# TODO: the command splitter of {', '.join(hints['splitters'])} routes by opcode. Give each element the IDs",
                  "# that reach it, `ids: [first, last]`: from the opcode the splitter is configured with up, a",
                  "# command goes to the other computer."]
    elif ids:
        lines += [f"# ids: the opcodes the command splitter of {', '.join(hints['splitters'])} routes to each element, from what",
                  "# flight software configures it with"]
    lines.append("elements:")
    for name, manifest in elements:
        lines += [f"  {name}:", f"    manifest: {manifest}"]
        if name in ids:
            lines.append(f"    ids: [0x{ids[name][0]:08X}, 0x{ids[name][1]:08X}]")
    ends = hints["hub_link_ends"]
    lines += ["", "links:"]
    if len(ends) == 2:
        a, b = ends
        lines += ["  - name: hub", f"    a: {a['element']}.{a['instance'].rsplit('.', 1)[-1]}",
                  f"    b: {b['element']}.{b['instance'].rsplit('.', 1)[-1]}"]
    else:
        lines.append("  # TODO: pair the byte stream drivers that join the elements:")
        lines += [f"  #   {e['element']}: {e['instance']} ({e['component']})" for e in ends] or ["  #   (none found)"]
    return "\n".join(lines) + "\n"


def render(report: dict) -> str:
    out = ["# F´ projects found", ""]
    if not report["projects"]:
        out.append(f"No F´ project (settings.ini with an [fprime] section) under: {', '.join(report['searched'])}")
    for project in report["projects"]:
        out.append(f"## {project['root']}")
        if "error" in project:
            out += [f"- **cannot read settings.ini**: {project['error']}", ""]
            continue
        out.append(f"- framework: `{project['framework']}`" + ("" if project["framework_exists"] else "  **(missing: submodule not checked out?)**"))
        if project["libraries"]:
            out.append(f"- libraries: {', '.join(f'`{l}`' for l in project['libraries'])}")
        out.append(f"- default toolchain: `{project['toolchain']}`")
        if not project["toolkit_pins"]:  # an installed package, or a submodule without its own submodules
            if project["framework_warning"]:
                out.append(f"- **framework version**: {project['framework_warning']}")
        elif project["framework_pins"] != project["toolkit_pins"]:
            out.append(f"- **framework version differs from the toolkit's**: project pins {project['framework_pins'] or 'unknown'}, "
                       f"fprime-wsts pins {project['toolkit_pins']} (lib/fprime). "
                       + (project["framework_warning"] or ("This release is supported, with the tools the project pins"
                                                         if "fprime-tools" in project["framework_pins"]
                                                         else "Which release this is cannot be told")))
        for missing in project["missing_libraries"]:
            out.append(f"- **library location missing**: `{missing}` (submodule not checked out?)")
        if not project["deployments"]:
            out.append("- no deployments found")
        for d in project["deployments"]:
            out += ["", f"### Deployment `{d['deployment']}`"]
            if "model_error" in d:
                out.append(f"- **model**: {d['model_error']}")
                if "topology" not in d:
                    continue
            out.append(f"- topology `{d['topology']}`, {d['instance_count']} instances, IDs {d['id_range'][0]}..{d['id_range'][1]}")
            out.append(f"- main(): {'yes' if d['has_main'] else '**no** (needs `main:` in the manifest)'}")
            for e in d.get("entry_points", []):
                out.append(f"  - entry point: `{e}`")
            if d["hubs"] or d["splitters"]:
                out.append(f"- hubs: {', '.join(d['hubs']) or 'none'}; command splitters: {', '.join(d['splitters']) or 'none'}")
                for line in d["splitter_config"]:
                    out.append(f"  - `{line}`")
            if d["hardware"]:
                out += ["", "| Instance | Component | What happens |", "|---|---|---|"]
                for h in d["hardware"]:
                    what = h.get("action", "")
                    if h.get("surrogate"):
                        what += f" → `{h['surrogate']}`, endpoint `{h['endpoint']}`"
                    if h.get("bytestream_role"):
                        what += f" (byte stream: {h['bytestream_role']})"
                    if h.get("notes"):
                        what += "; " + "; ".join(h["notes"][:3])
                    if h.get("scaffold"):
                        what += f"; `{h['scaffold']}` writes one"
                    out.append(f"| `{h['instance']}` | `{h['component']}` | {what} |")
                for h in d["hardware"]:
                    for line in h.get("setup_code", [])[:3]:
                        out.append(f"  - `{h['instance']}` set up at `{line}`")
            for t in d["timing"]:
                if not t["handled"]:
                    out.append(f"- **{t['role']}** `{t['instance']}` (`{t['component']}`) is a project component: it "
                               "probably will not run on a workstation and needs a project surrogate")
            if d["endpoint_collisions"]:
                out.append(f"- **endpoint name collisions** (need `endpoint:` on one): {d['endpoint_collisions']}")
            trial = d.get("trial")
            if trial:
                out.append("")
                if "error" in trial:
                    out.append("- trial generation **stopped**:")
                    out += ["  > " + line for line in trial["error"].splitlines()]
                else:
                    out.append(f"- trial generation succeeded: {len(trial['substitutions'])} substitution(s), "
                               f"{len(trial['warnings'])} warning(s)")
                    for w in trial["warnings"]:
                        out.append(format_warning(w, indent="  "))
                    if trial["configure_options"]:
                        out.append(f"  - configure options: {' '.join(trial['configure_options'])}")
                    waiting = trial.get("waits_on_host", [])
                    out.append(f"- stepped time: {hostwait.verdict(waiting)}")
                    for item in waiting:
                        what = item.get("known") or ", ".join(f"`{c['call']}` at `{c['file']}:{c['line']}`"
                                                              for c in item["calls"][:2])
                        out.append(f"  - `{', '.join(item['instances']) or ', '.join(item['components'])}` "
                                   f"({', '.join(item['components'])}): {what} "
                                   f"({hostwait.EFFECT_NAMES[item['effect']]})")
        out.append("")
    hints = report["system_hints"]
    if hints["hub_link_ends"] or len(report.get("deployment_names", [])) > 1:
        out += ["# System hints", ""]
        out.append(f"- ground candidates (have a ground link): {', '.join(hints['ground_candidates']) or 'none'}")
        for e in hints["hub_link_ends"]:
            out.append(f"- hub link end in {e['deployment']}: {e['instance']} ({e['component']})")
            for line in e["setup_code"][:2]:
                out.append(f"  - `{line}`")
        out.append("")
    if report["manifests"]:
        out += ["# Existing WSTS manifests", ""]
        out += [f"- {m['kind']}: `{m['path']}`" for m in report["manifests"]]
        out.append("")
    if report.get("starters_written"):
        out += ["# Starter manifests written", ""] + [f"- `{p}`" for p in report["starters_written"]] + [""]
    return "\n".join(out)


GITIGNORE = """# Generated simulated deployments (fprime-wsts generate) and their builds
/wsts/
# Run and build output
wsts-logs/
*.wsts-rec.jsonl
# Where this machine has the flight software (fprime-wsts flight --sandbox)
/.wsts-local.json
"""


def survey(dirs: List[Path], deployments: Optional[List[str]] = None, trial: bool = True) -> dict:
    """The survey of every F´ project under `dirs`, as the JSON report"""
    found = discover(dirs)
    catalog = load_catalog(DEFAULT_CATALOG)
    catalog_replaces = {component: s.name for s in catalog for component in s.replaces}

    report: dict = {"searched": [str(d) for d in dirs], "wsts_root": str(WSTS_ROOT), "projects": [],
                    "manifests": found.manifests}
    for project in found.projects:
        entry: dict = {"root": str(project)}
        try:
            settings = fpp.read_settings(project)
        except Exception as error:
            entry["error"] = str(error)
            report["projects"].append(entry)
            continue
        entry.update({
            "framework": str(settings.framework_path),
            "framework_exists": (settings.framework_path / "cmake").is_dir(),
            "libraries": [str(p) for p in settings.library_locations],
            "missing_libraries": [str(p) for p in settings.library_locations if not p.is_dir()],
            "toolchain": settings.default_toolchain,
            "framework_pins": framework_pins(settings.framework_path),
            "framework_warning": fpp.check_framework_release(settings.framework_path),
            "toolkit_pins": framework_pins(WSTS_ROOT / "lib" / "fprime"),
            "deployments": [],
        })
        for deployment in find_deployments(settings.project_root, settings):
            if deployments and deployment.name not in deployments:
                continue
            if not entry["framework_exists"]:
                entry["deployments"].append({"deployment": deployment.relative_to(project).as_posix(),
                                             "name": deployment.name,
                                             "model_error": "framework not checked out: run git submodule update --init"})
                continue
            print(f"survey: reading {deployment}", file=sys.stderr)
            analysis = analyse(settings.project_root, settings, deployment, catalog_replaces, trial)
            analysis.pop("id_blocks", None)
            entry["deployments"].append(analysis)
        report["projects"].append(entry)
    report["deployment_names"] = [d["name"] for p in report["projects"] for d in p.get("deployments", [])]
    report["system_hints"] = system_hints(report["projects"])
    return report


def command_table_override(analysed: List[Tuple[Path, dict]], target: Path, own_library: bool) -> List[str]:
    """Room for the simulation's commands where flight software has sized the command dispatcher's
    table for its own: a copy of its configuration header with a larger table, for the simulated
    build only (config/), and the library.cmake that builds it. One file serves every element, so
    it is written only when they have the same one. `own_library`: library.cmake is new, too."""
    full = [d["trial"]["command_table"] for _, d in analysed if d.get("trial", {}).get("command_table")]
    library, config = target / "library.cmake", target / "config"
    if not full or config.exists() or (library.exists() and not own_library):
        return []
    texts = {Path(f["source"]).read_text() for f in full}
    if len(texts) != 1 or (len(full) != len(analysed) and len({root for root, _ in analysed}) != 1):
        return []
    size, constant = max(150, 2 * max(f["used"] for f in full)), "CMD_DISPATCHER_DISPATCH_TABLE_SIZE"
    text, count = re.subn(rf"\b({constant}\s*=\s*)(0[xX][0-9a-fA-F]+|\d+)", rf"\g<1>{size}", texts.pop())
    if count != 1:
        return []
    config.mkdir()
    header = config / Path(full[0]["source"]).name
    header.write_text(f"// The flight project's file, with one change for the simulated build: {constant} is {size}, not\n"
                      f"// {full[0]['size']}, so that the simulation's own commands fit in the dispatcher's table (it asserts at\n"
                      "// start-up when they do not). Written by fprime-wsts init: take over later flight changes to this file.\n"
                      + text)
    (config / "CMakeLists.txt").write_text(
        "# Configuration of the simulated build that differs from flight's: a file here replaces the one of\n"
        "# the same name\nregister_fprime_config(\n    CONFIGURATION_OVERRIDES\n"
        f'        "${{CMAKE_CURRENT_LIST_DIR}}/{header.name}"\n    INTERFACE\n)\n')
    paths = [header, config / "CMakeLists.txt"]
    if not library.exists():
        library.write_text("# library.cmake: the modules of this simulation project (written by fprime-wsts init).\n")
        paths.append(library)
    with library.open("a") as out:
        out.write('add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/config")\n')
    return [str(path) for path in paths]


def system_name(roots: Set[Path], target: Path) -> str:
    """The name of a system: its flight project's; of several, the one the simulation project has"""
    called = next(iter(roots)).name if len(roots) == 1 else re.sub(r"[-_]?sim$", "", target.name, flags=re.I)
    return re.sub(r"[^A-Za-z0-9]", "", called.title()).lstrip("0123456789") or "System"


def write_starters(report: dict, target: Path, gitignore: bool = False, models: bool = False) -> List[str]:
    """Starter manifests for the deployments of a survey: wsts.yaml for one, a manifest per
    element and wsts-system.yaml for several. Never over an existing file. With `models`, a
    model skeleton for each bus endpoint (Models/), named in the manifests."""
    target = Path(target).resolve()
    target.mkdir(parents=True, exist_ok=True)
    written = []
    analysed = [(Path(p["root"]), d) for p in report["projects"] for d in p.get("deployments", []) if "topology" in d]
    system = len(analysed) > 1
    entries: Dict[str, List[dict]] = {}
    if models:
        # For the manifests about to be written only: one that exists is the user's
        fresh = {d["element"] for _, d in analysed
                 if not (target / (f"{d['element']}.yaml" if system else "wsts.yaml")).exists()}
        candidates = lambda: {*(target / "Models").glob("*"), target / "library.cmake"}  # noqa: E731
        before = {p for p in candidates() if p.exists()}
        entries = starter_models(report, target, fresh)
        written += sorted(str(p) for p in candidates() if p.exists() and p not in before)
    elements = []
    for root, d in analysed:
        name = d["element"]
        path = target / (f"{name}.yaml" if system else "wsts.yaml")
        elements.append((name, path.name))
        if not path.exists():
            path.write_text(starter_manifest(root, d, target, system, entries.get(name)))
            written.append(str(path))
    written += command_table_override(analysed, target, bool(entries))
    if system and not (target / "wsts-system.yaml").exists():
        name = system_name({root for root, _ in analysed}, target)
        (target / "wsts-system.yaml").write_text(starter_system(elements, report["system_hints"], name))
        written.append(str(target / "wsts-system.yaml"))
    if gitignore and analysed and not (target / ".gitignore").exists():
        (target / ".gitignore").write_text(GITIGNORE)
        written.append(str(target / ".gitignore"))
    return written


def main(argv=None, default_dirs: Optional[List[Path]] = None) -> int:
    """The survey as a script of its own (the wsts-configure skill's scripts/survey.py)"""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("dirs", nargs="*", help="directories to search (default: the siblings of the fprime-wsts checkout)")
    parser.add_argument("--deployment", action="append", default=[], help="only deployments with this directory name (repeatable)")
    parser.add_argument("--no-trial", action="store_true", help="skip the trial generation")
    parser.add_argument("--starter-dir", help="write starter manifests here (never overwrites); a new simulation "
                                              "project also gets this checkout as a git submodule at lib/fprime-wsts")
    parser.add_argument("--no-submodule", action="store_true",
                        help="with --starter-dir: do not add the toolkit to the simulation project as a submodule")
    parser.add_argument("--starter-models", action="store_true",
                        help="with --starter-dir: also a device model skeleton for each bus endpoint (Models/), "
                             "named in the manifests")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    dirs = [Path(d).resolve() for d in args.dirs] or default_dirs or [WSTS_ROOT.parent]
    report = survey(dirs, args.deployment, not args.no_trial)
    if args.starter_dir:
        target = Path(args.starter_dir).resolve()
        fresh = not (target.is_dir() and any(target.glob("*.yaml")))
        report["starters_written"] = write_starters(report, target, models=args.starter_models)
        if fresh and report["starters_written"] and not args.no_submodule:
            from .toolkit import pin
            report["toolkit"] = pin(target)
    print(json.dumps(report, indent=2) if args.json else render(report))
    if not args.json:
        print_pinned(report.get("toolkit", {}))
    return 0


def print_pinned(toolkit: dict) -> None:
    """What `pin` did, for a reader"""
    if toolkit.get("added"):
        print(f"fprime-wsts added as a git submodule of {toolkit['repository']} at {toolkit['submodule']} "
              f"(commit {toolkit['commit'][:12]}, {toolkit['url']}): the simulation project is generated, built "
              "and run with it")
        if toolkit.get("skills"):
            print(f"Agent skills set up in the project, from that submodule: {', '.join(toolkit['skills'])}. Start "
                  "Claude Code in the project to use them")
    elif toolkit.get("skipped"):
        print(f"fprime-wsts not added as a submodule ({toolkit['skipped']}): the simulation project is generated "
              "with whichever fprime-wsts runs")
    for warning in toolkit.get("warnings", []):
        print(f"warning: {warning}")


def survey_cli(args) -> int:
    """`fprime-wsts survey [DIR ...]`"""
    dirs = [Path(d).resolve() for d in args.dirs] or [Path.cwd()]
    for directory in dirs:
        if not directory.is_dir():
            raise WstsError(f"{directory} is not a directory: give the flight project, or a directory that holds it")
    report = survey(dirs, args.deployment, not args.no_trial)
    print(json.dumps(report, indent=2) if args.json else render(report))
    if not report["projects"]:
        print(f"fprime-wsts: no F Prime project (a settings.ini with an [fprime] section) under "
              f"{', '.join(str(d) for d in dirs)}", file=sys.stderr)
        return 1
    return 0


def init_cli(args) -> int:
    """`fprime-wsts init <repository or flight project>... [--ref REF]... [--output DIR]`: clone the
    flight projects into the simulation project, or use checkouts in place; survey them; write the
    manifests"""
    from .flight import Clone, is_repository_url, repository_name

    sources = args.project
    refs = args.ref or [None] * len(sources)
    if len(refs) != len(sources):
        raise WstsError(f"{len(sources)} flight project(s) and {len(refs)} --ref: give one --ref for each, in the same "
                        "order, or none for the latest tag of each")
    if len(set(sources)) != len(sources):
        raise WstsError("the same flight project is given twice. Give it once; then put a computer at a version of its "
                        "own with `fprime-wsts flight <simulation project> --element NAME --ref TAG`")
    if len(sources) > 1 and not args.output:
        raise WstsError("name the simulation project of several flight projects with --output")
    clones: List[Clone] = []
    projects: List[Path] = []
    taken: Set[str] = set()
    for source, ref in zip(sources, refs):
        if ref or is_repository_url(source):
            clone = Clone(source, ref, args.output)
            if clone.name in taken:
                raise WstsError(f"two of the repositories are called {repository_name(clone.url)}, which is the name of "
                                "their directory in the simulation project: start with one, and add the other with "
                                "`git submodule add <url> flight/<another name>`")
            taken.add(clone.name)
            clones.append(clone)
    try:
        waiting = iter(clones)
        for source, ref in zip(sources, refs):
            cloned = ref or is_repository_url(source)
            projects.append(next(waiting).fetch() if cloned else Path(source).resolve())
        return _init(args, projects, clones)
    except BaseException:
        for clone in clones:
            clone.discard()
        raise


def _init(args, projects: List[Path], clones: list) -> int:
    for project in projects:
        if not (project / "settings.ini").is_file() or not is_fprime_settings(project / "settings.ini"):
            raise WstsError(f"{project} is not an F Prime project root (no settings.ini with an [fprime] section)")
    if clones:
        target = clones[0].target
    else:
        target = Path(args.output).resolve() if args.output else projects[0].parent / f"{projects[0].name}-sim"
    for project in projects:
        if target == project or project in target.parents:
            raise WstsError(f"{target} is inside the flight project, which fprime-wsts only reads: choose a directory "
                            "beside it (the default), or elsewhere")
    report = survey(projects, args.deployment, not args.no_trial)
    # Only these projects: a library inside one may be an F´ project of its own
    report["projects"] = [p for p in report["projects"] if Path(p["root"]) in projects]
    report["system_hints"] = system_hints(report["projects"])
    analysed = [d for p in report["projects"] for d in p.get("deployments", []) if "topology" in d]
    for project in projects:
        surveyed = [p for p in report["projects"] if Path(p["root"]) == project]
        if any("topology" in d for p in surveyed for d in p.get("deployments", [])):
            continue
        if args.json:
            print(json.dumps(report, indent=2))
        problems = [f"{d['name']}: {d['model_error']}" for p in surveyed for d in p.get("deployments", [])
                    if "model_error" in d] + [p["error"] for p in surveyed if "error" in p]
        raise WstsError(f"no deployment of {project} could be read"
                        + (" (" + "; ".join(problems) + ")" if problems else
                           (f": none is called {', '.join(args.deployment)}" if args.deployment else
                            ": a deployment is a directory with a Top/ (or another directory its CMakeLists.txt adds) that defines a topology")))
    fresh = not (target.is_dir() and any(target.glob("*.yaml")))
    report["starters_written"] = written = write_starters(report, target, gitignore=True,
                                                          models=getattr(args, "models", False))
    if clones:
        report["flight"] = [clone.register() for clone in clones]
    if fresh and written and not getattr(args, "no_submodule", False):
        # The new project builds against this toolkit, pinned: generated paths point into it
        from .toolkit import pin
        report["toolkit"] = pin(target)
    if args.json:
        print(json.dumps(report, indent=2))
        return 0
    print(render(report))
    flights = report.get("flight", [])
    for flight, project in zip(flights, [p for p in projects if target in p.parents]):
        print(f"Flight software: {flight['url']} at {flight['version']} ({flight['how']}), a git submodule at "
              f"{flight['submodule']}")
        release = fpp.check_framework_release(fpp.read_settings(project).framework_path)
        for warning in [*flight["warnings"], *([release] if release else [])]:
            print(f"warning: {warning}")
    toolkit = report.get("toolkit", {})
    print_pinned(toolkit)
    system = len(analysed) > 1
    manifest = target / ("wsts-system.yaml" if system else "wsts.yaml")
    if not written:
        print(f"Nothing written: {target} already has these manifests\n")
    # "TODO:" starts a decision; the other TODOs are its blanks
    todos = sum(path.read_text().count("TODO:") for path in target.glob("*.yaml"))
    print("Next:")
    steps = [f"settle the {todos} TODO(s) in the manifest{'s' if system else ''}: each says what to decide"] if todos else []
    if getattr(args, "models", False) and (target / "Models").is_dir():
        steps.append(f"give the device models in {target / 'Models'} their devices' registers and behaviour "
                     "(the TODOs in each; `fprime-wsts new-model` starts another)")
    steps += [f"fprime-wsts build {manifest}     # generate, then configure and build",
              "fprime-wsts run <the directory it wrote> --gds"]
    if flights or toolkit.get("added"):
        steps.append(f"commit the simulation project with its submodule{'s' if flights else ''} (git -C {target} add . && git -C {target} "
                     "commit -m 'Simulation project'); "
                     + ("`git clone --recurse-submodules` then gets all of it" if flights else
                        f"a clone of it checks the toolkit out with `git submodule update --init {toolkit['path']}`"))
    if flights:
        which = "--element <name> " if system else ""
        steps.append(f"fprime-wsts flight {target} {which}--ref <tag>     # later: simulate another version, or --sandbox "
                     "<your checkout> while you develop")
    for number, step in enumerate(steps, 1):
        print(f"  {number}. {step}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
