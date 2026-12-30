"""Deployment transform: turn a flight deployment into a simulated one.

The output is an overlay F Prime project. It reuses the original project's components
and hand-written topology code by path, and carries only what differs: patched topology
FPP (hardware instances retyped to surrogates, WSTS instances added), generated set-up
code, and build files.
"""

from __future__ import annotations

import dataclasses
import filecmp
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

from . import flight_cmake
from . import fpp
from . import hostcheck
from . import hostwait
from . import boots
from . import forward as forwarding
from . import endpoint_cmd, model_cmd
from . import model_tlm
from . import power
from . import memory
from . import processor
from . import sim_tlm
from . import registers
from . import samd
from . import simulators as sims
from .fpp import MissingFlightName, WstsError
from .manifest import ALL_MODULES, CORTEX_M, DEFAULT_CATALOG, I2C_ANY_ADDRESS, SHIM_DOCS, SHIMS, TOOLKIT_ROOT, LinkEnd, Manifest, ModelSpec, Requirement, Surrogate, describe_timing, join_code, load_catalog

SETUP_COMPONENT = "Wsts.SimSetup"
CONTROL_COMPONENT = "Wsts.SimControl"
SETUP_INSTANCE = "wstsSetup"
CONTROL_INSTANCE = "wstsControl"
LINK_SURROGATE = "Wsts.SimByteStream"
#! A datagram link ends at the same surrogate as a bytestream one: the flight driver ports
#! are the same, and only the transport between the two elements differs.
LINK_DATAGRAM_SURROGATE = "Wsts.SimByteStream"
LINK_MODEL = {"bytestream": "Wsts::LinkByteStream", "gpio": "Wsts::LinkGpio",
              "datagram": "Wsts::LinkDatagram", "bus": "Wsts::LinkByteStream"}
LINK_HEADER = {"bytestream": "Wsts/Core/Link.hpp", "gpio": "Wsts/Core/LinkGpio.hpp",
               "datagram": "Wsts/Core/LinkDatagram.hpp", "bus": "Wsts/Core/Link.hpp"}
#! The master's end of a bus sends on a stream link to each board; a board's end is a stream link
BUS_MASTER_MODEL = "Wsts::LinkBus"
BUS_MASTER_HEADER = "Wsts/Core/LinkBus.hpp"
LINK_SURROGATE_GPIO = "Wsts.SimGpio"
ID_BLOCK = 0x1000
ATTRIBUTE_CLAUSE = re.compile(r"\b(queue\s+size|stack\s+size|priority|cpu)\s+[^\\\n{]+")
ATTRIBUTE_ORDER = ["queue size", "stack size", "priority", "cpu"]  # the order FPP wants them in
DEFAULT_QUEUE_SIZE = 10


# ----------------------------------------------------------------------
# Plan
# ----------------------------------------------------------------------


@dataclass
class PlannedSubstitution:
    instance: fpp.Instance
    original: fpp.Component
    surrogate: fpp.Component
    catalog: Surrogate
    endpoint: str
    options: str
    reason: str  # manifest, catalog, structural, link
    # Flight port name -> the surrogate's name for it, or None when the surrogate has none
    port_map: Dict[str, Optional[str]] = field(default_factory=dict)
    # Instance attributes to write (queue size, ...): the surrogate is queued or active
    # and the flight definition does not have them
    attributes: Dict[str, str] = field(default_factory=dict)
    # False for a surrogate that does not use the bus (`endpoint: none`): no endpoint, no wstsBind()
    bind: bool = True
    # For a surrogate of a register interface component: its ports that are register
    # accesses or interrupts, port name -> role (read32, write32, read64, write64, interrupt)
    register_roles: Dict[str, str] = field(default_factory=dict)
    # The surrogate serves registers through ports of another shape (`register_endpoint` in the manifest or
    # the catalog): the endpoint takes a register block, and there are no roles to report
    register_endpoint: bool = False
    # The surrogate serves a byte stream endpoint through ports of another shape (`bytestream_endpoint`)
    bytestream_endpoint: bool = False
    # The surrogate serves a GPIO endpoint through ports of another shape (`gpio_endpoint`)
    gpio_endpoint: bool = False
    # The surrogate serves an I2C or SPI bus through ports of another shape (`i2c_endpoint`, `spi_endpoint`)
    i2c_endpoint: bool = False
    spi_endpoint: bool = False

    @property
    def is_register_endpoint(self) -> bool:
        return self.bind and (self.register_endpoint or bool(self.register_roles))


@dataclass
class PlannedLink:
    end: LinkEnd
    instance: Optional[str]  # qualified instance name; None for a link that ends at a declared `gpio_endpoints` entry
    endpoint: str
    kind: str  # bytestream, gpio, datagram or bus: what the link carries

    @property
    def master(self) -> bool:
        """The master's end of a bus"""
        return self.kind == "bus" and self.end.role == "master"

    @property
    def model(self) -> str:
        return BUS_MASTER_MODEL if self.master else LINK_MODEL[self.kind]

    @property
    def header(self) -> str:
        return BUS_MASTER_HEADER if self.master else LINK_HEADER[self.kind]

    @property
    def model_name(self) -> str:
        """What model_set calls this end, if it has timing: `link.<name>`"""
        return f"link.{self.end.link}"

    @property
    def registered(self) -> List[str]:
        """The names this end's links register under: a bus master's are its branches"""
        return [f"{self.end.link}.{board}" for board in self.end.branches] if self.master else [self.end.link]


@dataclass
class Plan:
    topology: fpp.Topology
    substitutions: List[PlannedSubstitution] = field(default_factory=list)
    kept_hardware: List[str] = field(default_factory=list)
    ground_servers: List[str] = field(default_factory=list)  # kept ground link drivers that listen (Drv.TcpServer)
    ground_clients: List[str] = field(default_factory=list)  # kept ground link drivers that connect (Drv.TcpClient)
    # `ground_relay` in the manifest: the endpoint a Wsts::GroundRelay carries to the ground system, and what is
    # bound to its flight side
    ground_relay: Optional["GroundRelayPlan"] = None
    warnings: List[str] = field(default_factory=list)
    fidelity_notes: List[str] = field(default_factory=list)
    setup_base_id: int = 0
    control_base_id: int = 0
    links: List[PlannedLink] = field(default_factory=list)
    # Manifest entries left out because a flight name they depend on is not in the topology
    skipped: List[dict] = field(default_factory=list)
    sim: sims.SimulatorPlan = field(default_factory=sims.SimulatorPlan)
    # Wsts.SimRegister written for flight components, by the name of the component it is for
    adapted: Dict[str, registers.AdaptedSurrogate] = field(default_factory=dict)
    # A channel per register of the stock register models (model_tlm.py), and the base ID of
    # the instance that has them
    model_channels: List[model_tlm.Channel] = field(default_factory=list)
    model_tlm_base_id: int = 0
    # The simulation's own telemetry (sim_tlm.py): bus endpoints, timing, links. Empty when
    # 'control' is off or the manifest turns every group off.
    sim_channels: sim_tlm.Plan = field(default_factory=lambda: sim_tlm.Plan([], [], False))
    sim_tlm_base_id: int = 0
    # MODEL_SET with the deployment's models as an enumeration (model_cmd.py). Empty when
    # 'control' is off or there is no model.
    model_control: model_cmd.Plan = field(default_factory=lambda: model_cmd.Plan(""))
    model_control_base_id: int = 0
    # The commands that name an endpoint, with the deployment's endpoints as enumerations
    # (endpoint_cmd.py). Empty when control is off or there is no endpoint.
    endpoint_control: endpoint_cmd.Plan = field(default_factory=lambda: endpoint_cmd.Plan(""))
    endpoint_control_base_id: int = 0
    # Supplies that flight software switches (power.py)
    supplies: List[power.PlannedSupply] = field(default_factory=list)
    # The ground element of a system: a component per element the GDS does not reach (forward.py)
    forwards: List[forwarding.Planned] = field(default_factory=list)


def _host_restriction(text: str) -> Optional[re.Match]:
    """The first restrict_platforms() call in CMake text that leaves a Linux host out. A call in a
    comment is not one: the same length of text is kept, so the match positions stay right."""
    text = re.sub(r"(?m)#.*$", lambda comment: " " * len(comment.group(0)), text)
    for match in re.finditer(r"restrict_platforms\(([^)]*)\)", text):
        platforms = {p.strip().strip('"').lower() for p in match.group(1).split() if p.strip()}
        if platforms and not (platforms & flight_cmake.HOST_PLATFORMS):
            return match
    return None


def _restricted_from_host(component: fpp.Component, stop_at: List[Path],
                          unrestricted: Iterable[Path] = ()) -> Optional[str]:
    """If the component's module is platform-restricted away from Linux, say how. The walk
    up stops at a directory in `unrestricted`: a module the manifest lists under
    `cmake.build_on_host`, which is built anyway, and the deployment's own directories, whose
    CMake files the generator writes itself instead of reading flight's."""
    found = flight_cmake.restricted_from_host(component.file.parent, stop_at, unrestricted)
    return f"restrict_platforms({found[0]}) in {found[1]}" if found else None


def _covers(surrogate: fpp.Component, original: fpp.Component, used_ports: Set[str],
            port_map: Optional[Dict[str, Optional[str]]] = None) -> List[str]:
    """Ports of `original` in use that `surrogate` cannot serve. Empty means it fits.
    `port_map` gives the surrogate's name for a flight port, or None to leave it unserved."""
    missing = []
    port_map = port_map or {}
    for name in sorted(used_ports):
        wanted = original.ports.get(name)
        if name in port_map and port_map[name] is None:
            continue  # the mapping says the surrogate has no such port: the connection is dropped
        offered = surrogate.ports.get(port_map.get(name, name))
        if wanted is None or wanted.kind == "Special":
            continue  # pattern-connected ports simply have nothing to connect to
        if offered is None:
            missing.append(f"{name} (not present)" if name not in port_map
                           else f"{name} (mapped to {port_map[name]}, which {surrogate.name} does not have)")
        elif offered.type != wanted.type:
            missing.append(f"{name} (type {offered.type}, flight uses {wanted.type})")
        elif offered.is_input != wanted.is_input:
            missing.append(f"{name} (direction differs)")
    return missing


CYCLE_PORT = "Svc.Cycle"
# Components that produce ticks by themselves on a Linux host
HOST_TICK_SOURCES = {"Svc.LinuxTimer", "Wsts.SimTick", "Wsts.SimSamdRtc"}
#: Surrogates that are the simulation's tick source
TICK_SURROGATES = ("Wsts.SimTick", "Wsts.SimSamdRtc")


def resolve_instance(spec: str, names: List[str]) -> Optional[str]:
    """The instance of a topology that a manifest names.

    The qualified name always works (`SensorLink.uart`). A shorter name works when it ends
    exactly one instance's qualified name (`uart`); naming several that way is an error.
    Returns None when nothing matches.
    """
    if spec in names:
        return spec
    found = [name for name in names if name.endswith("." + spec)]
    if len(found) > 1:
        raise WstsError(
            f"instance name '{spec}' is ambiguous: it matches {', '.join(sorted(found))}. Use the qualified name."
        )
    return found[0] if found else None


def _check_tick_sources(plan: Plan, model: fpp.Model, framework: Optional[Path],
                        manifest: Optional[Manifest] = None) -> None:
    """Warn when what cycles the flight rate groups, or supplies time, is a kept component
    that will probably do nothing on a workstation"""
    topology = plan.topology
    substituted = {sub.instance.name for sub in plan.substitutions}

    def port_type(instance: str, port: str) -> Optional[str]:
        component = model.components.get(model.instances[instance].component)
        found = component.ports.get(port) if component else None
        return found.type if found else None

    cycles = [c for c in topology.connections if port_type(c.to_instance, c.to_port) == CYCLE_PORT]
    cycled = {c.to_instance for c in cycles}
    # A rate group driver passes cycles on: what matters is where they start
    for source in sorted({c.from_instance for c in cycles} - cycled):
        component = model.instances[source].component
        if source in substituted or component in HOST_TICK_SOURCES:
            continue
        targets = ", ".join(sorted({c.to_instance for c in cycles if c.from_instance == source}))
        # Its interrupt may arrive from a register interface component that is simulated
        interrupts = [
            (sub, c) for sub in plan.substitutions if sub.bind for c in topology.connections
            if c.from_instance == sub.instance.name and c.to_instance == source
            and sub.register_roles.get(sub.port_map.get(c.from_port) or c.from_port) == "interrupt"
        ]
        if interrupts:
            sub, connection = interrupts[0]
            modelled = [m.name for m in (manifest.models if manifest else []) if m.kind == "register" and m.endpoint == sub.endpoint]
            where = (f"the model '{modelled[0]}' on that endpoint" if modelled
                     else "a register model on that endpoint (none is attached in the manifest: one can attach through the bridge)")
            text = (
                f"{source} ({component}) cycles the flight rate groups (it drives {targets}) and is kept as it is. Its "
                f"interrupt arrives on {connection.to_port} from {sub.instance.name}, which is simulated (register "
                f"endpoint '{sub.endpoint}'): the rate groups run when {where} raises that interrupt. For pause, "
                "resume and the time scale to act on the flight rate groups, the model that raises it has to be the "
                "simulation's tick source (docs/surrogate-guide.md, 'A register block')."
            )
            if not modelled:
                plan.warnings.append(text)
            plan.fidelity_notes.append(text)
            continue
        plan.warnings.append(
            f"{source} ({component}) cycles the flight rate groups (it drives {targets}) and is kept as it is. "
            "Unless that component produces ticks on a Linux host, the rate groups will never run: nothing "
            "scheduled executes and no telemetry is downlinked. Write a project surrogate for it that cycles "
            "from the WSTS tick (docs/surrogate-guide.md, 'A project timer'), and name it under 'substitute'. "
            f"Where a main loop runs without an operating system, `fprime-wsts scaffold {component}` writes it."
        )
        plan.fidelity_notes.append(
            f"The flight rate groups are cycled by {source} ({component}), which is not simulated. If it depends on "
            "a hardware interrupt, the rate groups may never run in this simulation."
        )
    source = topology.time_source
    if source and source not in substituted and source in model.instances:
        component = model.components.get(model.instances[source].component)
        if component and framework is not None and framework not in component.file.parents:
            plan.warnings.append(
                f"time comes from {source} ({component.name}), a project component that is kept as it is. If it "
                "reads a hardware clock, time stamps will not advance: substitute it with a project surrogate."
            )
            plan.fidelity_notes.append(
                f"Time stamps come from {source} ({component.name}), which is not simulated and may depend on hardware."
            )


def waits_on_host(plan: Plan, model: fpp.Model, topology: fpp.Topology, owner, framework: Path,
                  sim_roots: List[Path], stub_dirs: List[Path], shims: Iterable[str] = ()) -> List[hostwait.Entry]:
    """The modules of the simulated build that run flight-style handlers, and what in their
    sources waits on the host: the kept components of the topology, the simulation
    project's surrogates and its simulators. Framework components by what is known of them;
    the toolkit's are not read."""
    toolkit = TOOLKIT_ROOT / "Wsts"
    substituted = {sub.instance.name for sub in plan.substitutions}
    users: Dict[Tuple[str, Path], Tuple[List[str], List[str]]] = {}  # (role, module) -> (components, instances)
    known: Dict[str, List[str]] = {}  # framework component -> instances

    def add(role: str, component_name: str, instance: str) -> None:
        component = model.components.get(component_name)
        if component is None:
            return
        root = owner(component.file)
        if root is None or root == toolkit:
            return
        if root == framework:
            if role == "flight" and component_name in hostwait.FRAMEWORK:
                known.setdefault(component_name, []).append(instance)
            return
        directory = module_dir(component.file, root) or component.file.parent
        if role == "flight" and root in sim_roots:
            role = "surrogate"
        components, instances = users.setdefault((role, directory), ([], []))
        if component_name not in components:
            components.append(component_name)
        if instance not in instances:
            instances.append(instance)

    for name in topology.instances:
        if name not in substituted:
            add("flight", model.instances[name].component, name)
    for sub in plan.substitutions:
        if sub.surrogate.name not in plan.adapted and owner(sub.surrogate.file) in sim_roots:
            add("surrogate", sub.surrogate.name, sub.instance.name)
    for item in plan.sim.added:
        add("simulator", item.component, item.name)
    entries = [hostwait.Entry(role, sorted(components), sorted(instances), directory,
                              hostwait.scan_module(directory, directory in stub_dirs, shims))
               for (role, directory), (components, instances) in users.items()]
    entries += [hostwait.Entry("framework", [component], sorted(instances), known=hostwait.FRAMEWORK[component])
                for component, instances in known.items()]
    return entries


# ---- Flight names a manifest depends on and the topology lacks ----
#
# A manifest may be written for a flight branch that has instances this one lacks. Every entry
# that depends on a missing flight name (an instance, or an endpoint that only exists through
# one) is dropped, with what depends on it, and the drop is warned about and reported. Names the
# simulation project owns (simulators, surrogates, models' classes) are never dropped: a missing
# one is an error. `requires` and --strict make a miss an error again, with the message it had.


def _close(name: str, names: Iterable[str]) -> str:
    import difflib

    candidates = sorted(set(names) | {n.rsplit(".", 1)[-1] for n in names})
    close = difflib.get_close_matches(name, candidates, n=1, cutoff=0.75)
    return f" (did you mean '{close[0]}'?)" if close and close[0] != name else ""


def requirement_met(requirement: Requirement, model: fpp.Model, instances: List[str],
                    topologies: Iterable[str] = ()) -> bool:
    """Whether an instance of `instances` (or a subtopology of `topologies`) is the one named,
    or, for a component, whether one of `instances` is of it"""
    if requirement.kind == "component":
        return any(model.instances[name].component == requirement.name for name in instances)
    if resolve_instance(requirement.name, instances) is not None:
        return True
    return any(t == requirement.name or t.endswith("." + requirement.name) for t in topologies)


def check_requires(manifest: Manifest, model: fpp.Model, topology: fpp.Topology) -> None:
    """`requires`: flight names the manifest is not to be used without"""
    for requirement in manifest.requires:
        if not requirement_met(requirement, model, topology.instances):
            if requirement.kind == "component":
                raise WstsError(f"manifest requires an instance of component '{requirement.name}', and topology "
                                f"{topology.name} has none")
            raise WstsError(f"manifest requires instance '{requirement.name}', which is not in topology {topology.name}"
                            f"{_close(requirement.name, topology.instances)}")


def _record(drops: List[dict], key: str, name: str, missing: str, reason: str, because: Optional[str] = None) -> None:
    drops.append({"key": key, "name": name, "missing": missing, "reason": reason,
                  **({"because": because} if because else {})})


def prune_flight_names(manifest: Manifest, topology: fpp.Topology, drops: Optional[List[dict]]) -> Manifest:
    """Drop `keep` and `substitute` entries whose instance is not in the topology. With `drops`
    None (strict) the first is an error, as it always was."""
    def present(spec: str, key: str) -> bool:
        if resolve_instance(spec, topology.instances) is not None:
            return True
        message = f"manifest names instance '{spec}', which is not in topology {topology.name}"
        if drops is None:
            raise WstsError(message)
        _record(drops, key, spec, spec, message + _close(spec, topology.instances))
        return False

    keep = [spec for spec in manifest.keep if present(spec, "keep")]
    substitutions = [entry for entry in manifest.substitutions if not entry.instance or present(entry.instance, "substitute")]
    if len(keep) == len(manifest.keep) and len(substitutions) == len(manifest.substitutions):
        return manifest
    return dataclasses.replace(manifest, keep=keep, substitutions=substitutions)


def _named_by(text: str, names: List[str], topologies: List[str]) -> bool:
    """Whether the owner of `<owner>.<port>` (or an instance name) is one of `names` or `topologies`"""
    try:
        if resolve_instance(text, names) is not None:
            return True
    except WstsError:
        return False
    return any(t == text or t.endswith("." + text) for t in topologies)


def drop_entry(manifest: Manifest, miss: MissingFlightName, model: fpp.Model, topology: fpp.Topology,
               drops: List[dict]) -> Tuple[Manifest, bool]:
    """The manifest without the entry `miss` names, and without what depends on it: a device's
    simulator (the instance, or the subtopology that has it) with the connections, devices and
    clocks of that simulator. Returns whether a simulator was dropped (its FPP is then read no
    more, so the analysis is done again)."""
    def without(items: list, entry) -> list:
        return [item for item in items if item is not entry]

    names = topology.instances
    endpoint = miss.key in ("models", "devices", "power")
    reason = str(miss)
    prefix = f"{miss.key}: {miss.name}: " if miss.key == "devices" else f"{miss.key} '{miss.name}': "
    reason = reason[len(prefix):] if reason.startswith(prefix) else reason
    reason += "" if endpoint else _close(miss.missing, names)
    # A device a supply lacks is all that is left out, unless it was the only one
    of_supply = miss.key == "power" and miss.missing != miss.entry.switch and len(miss.entry.devices) > 1
    _record(drops, miss.key, f"{miss.name}: {miss.missing}" if of_supply else miss.name, miss.missing, reason)
    if miss.key == "power":
        if miss.missing == miss.entry.switch:
            return dataclasses.replace(manifest, power=without(manifest.power, miss.entry)), False
        return dataclasses.replace(manifest, power=unpower(
            manifest.power, lambda name: name == miss.missing, drops, miss.missing, None, miss.entry)), False
    if miss.key == "models":
        return dataclasses.replace(
            manifest, models=without(manifest.models, miss.entry),
            power=unpower(manifest.power, lambda name: name == miss.name, drops, miss.missing,
                          f"model '{miss.name}' was dropped")), False
    if miss.key == "links":
        return dataclasses.replace(manifest, links=without(manifest.links, miss.entry)), False
    simulators = manifest.simulators
    if miss.key == "simulators.connections":
        return dataclasses.replace(manifest, simulators=dataclasses.replace(
            simulators, connections=without(simulators.connections, miss.entry))), False
    if miss.key != "devices":
        raise miss
    devices = without(manifest.devices, miss.entry)
    manifest = dataclasses.replace(manifest, power=unpower(
        manifest.power, lambda name: _named_by(name, [miss.entry.instance], []), drops, miss.missing,
        f"devices '{miss.name}' was dropped"))
    # The simulator the device puts on the bus goes with it: it would simulate nothing
    added = sims.collect_added(model, manifest, topology)
    instance = resolve_instance(miss.entry.instance, [a.name for a in added.added])
    source = next((a.source for a in added.added if a.name == instance), None)
    if source is None:
        return dataclasses.replace(manifest, devices=devices), False
    because = f"devices '{miss.name}' was dropped"
    if source == "manifest":
        gone_topologies: List[str] = []
        gone = [instance]
        instances = [name for name in simulators.instances if name != instance]
        topologies = list(simulators.topologies)
        _record(drops, "simulators.instances", instance, miss.missing, f"the simulator of {miss.name}", because)
    else:
        gone_topologies = [source]
        gone = [a.name for a in added.added if a.source == source]
        instances = list(simulators.instances)
        topologies = [name for name in simulators.topologies if name != source]
        _record(drops, "simulators.topologies", source, miss.missing, f"the simulator of {miss.name}", because)
    simulator = gone_topologies[0] if gone_topologies else instance
    because = f"simulator {simulator} was dropped"
    connections = []
    for spec in simulators.connections:
        owners = [spec.source.rpartition(".")[0], spec.target.rpartition(".")[0]]
        if any(_named_by(owner, gone, gone_topologies) for owner in owners):
            _record(drops, "simulators.connections", spec.text, miss.missing, f"it connects {simulator}", because)
        else:
            connections.append(spec)
    kept_devices = []
    for spec in devices:
        if _named_by(spec.instance, gone, gone_topologies):
            _record(drops, "devices", spec.instance, miss.missing, "its instance is part of the dropped simulator", because)
        else:
            kept_devices.append(spec)
    clocks = []
    for spec in manifest.clocks:
        if _named_by(spec.instance, gone, gone_topologies):
            _record(drops, "clocks", spec.instance, miss.missing, "its instance is part of the dropped simulator", because)
        else:
            clocks.append(spec)
    headers = list(simulators.headers)
    if not instances and not topologies:
        # They are for the phase code of the simulator instances, and none is left
        for header in headers:
            _record(drops, "simulators.headers", header, miss.missing, "no simulator is left for it", because)
        headers = []
    return dataclasses.replace(
        manifest, devices=kept_devices, clocks=clocks,
        simulators=dataclasses.replace(simulators, instances=instances, topologies=topologies,
                                       connections=connections, headers=headers)), True


def unpower(supplies: list, gone, drops: List[dict], missing: str, because: Optional[str], entry=None) -> list:
    """The supplies (or only `entry` of them) without the devices for which `gone(name)`; one left with
    none is left out"""
    kept = []
    for supply in supplies:
        devices = [name for name in supply.devices if not gone(name)]
        if len(devices) == len(supply.devices) or (entry is not None and supply is not entry):
            kept.append(supply)
        elif devices:
            kept.append(dataclasses.replace(supply, devices=devices))
        elif because:
            _record(drops, "power", supply.name, missing, "it has no device left", because)
    return kept


def prune_setup(manifest: Manifest, model: fpp.Model, topology: fpp.Topology, sim: sims.SimulatorPlan,
                drops: Optional[List[dict]]) -> Manifest:
    """Keep the pieces of `setup.code` whose `requires` are met by the topology or the simulators
    added. With `drops` None (strict) a piece that is not is an error."""
    snippets = manifest.setup.snippets
    if not any(snippet.requires for snippet in snippets):
        return manifest
    instances = topology.instances + sim.names
    kept = []
    for snippet in snippets:
        unmet = [r for r in snippet.requires if not requirement_met(r, model, instances, sim.topologies)]
        if not unmet:
            kept.append(snippet)
            continue
        first = snippet.code.strip().split("\n")[0].strip()
        message = (f"setup.code: a piece requires {', '.join(str(r) for r in unmet)}, which "
                   f"{'is' if len(unmet) == 1 else 'are'} not in topology {topology.name} or added by 'simulators'")
        if drops is None:
            raise WstsError(f"{message} (it starts: {first})")
        _record(drops, "setup.code", first, unmet[0].name, message)
    if len(kept) == len(snippets):
        return manifest
    return dataclasses.replace(manifest, setup=dataclasses.replace(
        manifest.setup, code=join_code(snippet.code for snippet in kept), snippets=kept))


def drop_warnings(drops: List[dict]) -> List[str]:
    """One warning per entry dropped for a flight name, with what went with it"""
    warnings = []
    for index, drop in enumerate(drops):
        if drop.get("because"):
            continue
        # What a drop takes with it is recorded right after it
        followers = []
        for other in drops[index + 1:]:
            if not other.get("because"):
                break
            followers.append(other)
        text = f"{drop['key']} '{drop['name']}' is left out: {drop['reason']}"
        if followers:
            text += ". Left out with it: " + ", ".join(f"{d['key']} '{d['name']}'" for d in followers)
        warnings.append(text + ". (--strict makes this an error; `requires` in the manifest makes a name necessary)")
    return warnings


def adapt_register_surrogates(model: fpp.Model, manifest: Manifest, topology: fpp.Topology,
                              overlay: Path) -> Tuple[Manifest, Dict[str, registers.AdaptedSurrogate]]:
    """Where the manifest names Wsts.SimRegister for a component whose port types are its
    own, describe that surrogate with the component's ports, add it to the model, and name
    it in the manifest's place. Returns the manifest to plan with and what was adapted."""
    adapted: Dict[str, registers.AdaptedSurrogate] = {}
    stock = model.components.get(registers.SURROGATE)
    used: Dict[str, Set[str]] = {}
    for connection in topology.connections:
        used.setdefault(connection.from_instance, set()).add(connection.from_port)
        used.setdefault(connection.to_instance, set()).add(connection.to_port)
    entries = []
    for entry in manifest.substitutions:
        entries.append(entry)
        if entry.surrogate != registers.SURROGATE:
            continue
        if entry.instance:
            found = resolve_instance(entry.instance, topology.instances)
            instances = [found] if found else []
        else:
            instances = [n for n in topology.instances if model.instances[n].component == entry.component]
        original = model.components.get(model.instances[instances[0]].component) if instances else None
        if original is None:
            continue  # the plan reports a name that is not there
        ports_in_use = set().union(*[used.get(name, set()) for name in instances])
        if stock is not None and registers.matches_stock(original, stock, ports_in_use) and not entry.ports:
            continue
        renamed = sorted(k for k, v in (entry.ports or {}).items() if v is not None)
        if renamed:
            raise WstsError(
                f"substitute {entry.instance or entry.component} with {registers.SURROGATE}: 'ports' renames "
                f"{', '.join(renamed)}, but the surrogate is written with the flight component's own port names, so "
                "there is nothing to rename. An empty value (a flight connection to drop) is the only mapping that "
                "applies here."
            )
        dropped = set(entry.ports or {})
        if original.name not in adapted:
            adapted[original.name] = registers.adapt(original, model.port_defs, overlay, dropped)
            model.components[adapted[original.name].name] = adapted[original.name].component
        entries[-1] = dataclasses.replace(entry, surrogate=adapted[original.name].name)
    if not adapted:
        return manifest, adapted
    return dataclasses.replace(manifest, substitutions=entries), adapted


#: The model name a ground relay is registered under (the bridge's model_get reaches it)
GROUND_RELAY_MODEL = "ground_relay"
#: The parameter a model named by `ground_relay.model` is given: the endpoint to open a Wsts::GroundPort on
GROUND_ENDPOINT_PARAM = "ground_endpoint"


@dataclass
class GroundRelayPlan:
    endpoint: str
    instance: Optional[str] = None  # the instance whose surrogate is bound to the endpoint
    model: Optional[str] = None  # or the model that is its flight side

    @property
    def flight_side(self) -> str:
        return self.instance if self.instance else f"the model '{self.model}'"


def _plan_ground_relay(plan: Plan, manifest: Manifest, endpoints: Dict[str, str], no_endpoint_hint) -> GroundRelayPlan:
    """Check `ground_relay` against the plan: its endpoint is a byte stream endpoint a surrogate is bound to (or, with
    `model`, one nothing else uses, whose flight side that model is), nothing else is the device there, and no socket
    ground link is kept beside it."""
    endpoint = manifest.ground_relay
    for spec in manifest.models:
        if spec.name == GROUND_RELAY_MODEL:
            raise WstsError(f"a model may not be called '{GROUND_RELAY_MODEL}' when the manifest has ground_relay: the "
                            "relay is registered under that name")
    kept = plan.ground_servers + plan.ground_clients
    if kept:
        raise WstsError(
            f"ground_relay: the deployment also keeps the socket ground link {', '.join(kept)}, and the GDS of a run "
            "talks to one. Leave out ground_relay to use the socket, or substitute that driver too")
    for link in plan.links:
        if link.endpoint == endpoint:
            raise WstsError(f"ground_relay: endpoint '{endpoint}' is the end of the link '{link.end.link}': a byte "
                            "stream endpoint has one device")
    if manifest.ground_relay_model is not None:
        return _plan_ground_relay_model(plan, manifest, endpoints)
    if endpoint not in endpoints:
        raise WstsError(
            f"ground_relay: no surrogate is bound to endpoint '{endpoint}'.{no_endpoint_hint(endpoint)} Name the "
            "endpoint of the surrogate that replaces the ground link's driver (its instance's base name unless the "
            f"'substitute' entry gives it another). Endpoints: {', '.join(sorted(endpoints)) or 'none'}")
    sub = next(sub for sub in plan.substitutions if sub.bind and sub.endpoint == endpoint)
    if sims.endpoint_kind(sub.surrogate.ports) != "bytestream" and not sub.bytestream_endpoint:
        raise WstsError(
            f"ground_relay: endpoint '{endpoint}' is bound to {sub.instance.name} as {sub.surrogate.name}, which is not "
            "a byte stream surrogate (it has no send and recv ports). A project surrogate that serves a byte stream "
            "through ports of its own shape says so with 'bytestream_endpoint: true' in its 'substitute' entry")
    for spec in manifest.models:
        if spec.endpoint == endpoint and spec.kind == "bytestream":
            raise WstsError(f"ground_relay: endpoint '{endpoint}' also has the model '{spec.name}': a byte stream "
                            "endpoint has one device, and here it is the relay")
    plan.fidelity_notes.append(
        f"The ground link is {sub.instance.name}, replaced by {sub.surrogate.name}: a ground relay carries its endpoint "
        f"'{endpoint}' to the GDS over TCP, byte for byte. The flight software above the driver (framing, deframing, "
        "the radio's manager) runs as in flight. The radio itself (its own command protocol, its timing) is not "
        "simulated unless a model stands in for it; the link's data rates and station passes are those of "
        "ground_relay (none by default), and its errors those of faults on the endpoint.")
    return GroundRelayPlan(endpoint, instance=sub.instance.name)


def _plan_ground_relay_model(plan: Plan, manifest: Manifest, endpoints: Dict[str, str]) -> GroundRelayPlan:
    """`ground_relay: {endpoint, model}`: the model is the flight side of an endpoint of the relay's own"""
    endpoint, name = manifest.ground_relay, manifest.ground_relay_model
    spec = next((spec for spec in manifest.models if spec.name == name), None)
    if spec is None:
        raise WstsError(f"ground_relay.model: no model is called '{name}'. Models: "
                        f"{', '.join(spec.name for spec in manifest.models) or 'none'}")
    if endpoint in endpoints:
        sub = next(sub for sub in plan.substitutions if sub.bind and sub.endpoint == endpoint)
        raise WstsError(
            f"ground_relay: endpoint '{endpoint}' is bound to {sub.instance.name}, and with 'model' the model is its "
            f"flight side. Name an endpoint of the relay's own (the model's ground side, say '{name}Ground'), or leave "
            "out 'model' to relay what the surrogate sends")
    users = [other.name for other in manifest.models if other.endpoint == endpoint]
    if users:
        raise WstsError(f"ground_relay: endpoint '{endpoint}' is the endpoint of the model(s) {', '.join(users)}: the "
                        f"relay's endpoint is between '{name}' and the relay alone")
    if endpoint in manifest.gpio_endpoints:
        raise WstsError(f"ground_relay: endpoint '{endpoint}' is a gpio endpoint")
    plan.fidelity_notes.append(
        f"The ground link ends at the model '{name}' ({spec.cls}): a ground relay carries what it sends on endpoint "
        f"'{endpoint}' to the GDS over TCP, and what the GDS sends back to it. Flight software up to the model's "
        f"endpoint '{spec.endpoint}' runs as in flight; what the model does (a DMA engine, the radio) is only as "
        "faithful as the model. The link's data rates and station passes are those of ground_relay (none by default), "
        "and its errors those of faults on the endpoint.")
    return GroundRelayPlan(endpoint, model=name)


def make_plan(model: fpp.Model, manifest: Manifest, catalog: List[Surrogate], topology: fpp.Topology, roots: List[Path],
              framework: Optional[Path] = None,
              adapted: Optional[Dict[str, registers.AdaptedSurrogate]] = None,
              unrestricted: Iterable[Path] = ()) -> Plan:
    plan = Plan(topology)
    plan.adapted = adapted or {}
    plan.sim = sims.collect_added(model, manifest, topology)
    by_surrogate = {s.name: s for s in catalog}
    replaces: Dict[str, Surrogate] = {}
    for surrogate in catalog:
        for component in surrogate.replaces:
            replaces.setdefault(component, surrogate)

    used_ports: Dict[str, Set[str]] = {}
    for connection in topology.connections:
        used_ports.setdefault(connection.from_instance, set()).add(connection.from_port)
        used_ports.setdefault(connection.to_instance, set()).add(connection.to_port)

    # Every name in the manifest is resolved once, to a qualified instance name. Instances
    # of imported subtopologies are in the topology under their own qualified names.
    def named(spec: str) -> str:
        found = resolve_instance(spec, topology.instances)
        if found is None:
            raise WstsError(f"manifest names instance '{spec}', which is not in topology {topology.name}")
        return found

    keep = {named(spec) for spec in manifest.keep}
    entry_instance = {id(entry): named(entry.instance) for entry in manifest.substitutions if entry.instance}

    # Links of a multi-element system end at driver instances of this topology, or (a gpio link) at an
    # endpoint the manifest declares in `gpio_endpoints`, which a model or setup code drives through the bus
    link_ends: Dict[str, LinkEnd] = {}
    endpoint_ends: Dict[str, LinkEnd] = {}
    for end in manifest.links:
        if end.kind == "gpio" and end.instance in manifest.gpio_endpoints:
            if end.instance in endpoint_ends:
                raise WstsError(f"gpio endpoint '{end.instance}' is an end of both link "
                                f"'{endpoint_ends[end.instance].link}' and link '{end.link}'")
            if resolve_instance(end.instance, topology.instances) is not None:
                raise WstsError(f"link '{end.link}': '{end.instance}' is both a gpio endpoint of the manifest and an "
                                "instance of the topology. Name the instance with its qualified name, or give the "
                                "endpoint another name")
            endpoint_ends[end.instance] = end
            continue
        try:
            found = resolve_instance(end.instance, topology.instances)
        except WstsError as error:
            raise WstsError(f"link '{end.link}': {error}") from None
        if found is None:
            hint = (f" (a gpio link may also end at a gpio endpoint the manifest declares under 'gpio_endpoints': "
                    f"{', '.join(manifest.gpio_endpoints)})" if end.kind == "gpio" and manifest.gpio_endpoints else "")
            raise MissingFlightName(f"link '{end.link}' ends at instance '{end.instance}', which is not in topology "
                                    f"{topology.name}{hint}", "links", end, end.link, end.instance)
        if found in link_ends:
            raise WstsError(f"instance {found} is an end of both link '{link_ends[found].link}' and link '{end.link}'")
        link_ends[found] = end

    for name in topology.instances:
        instance = model.instances[name]
        original = model.components.get(instance.component)
        if original is None:
            if name in link_ends:
                raise WstsError(f"link '{link_ends[name].link}' ends at {name}, whose component was not found in the FPP model")
            continue
        chosen: Optional[Surrogate] = None
        endpoint = instance.base_name
        options: Optional[str] = None
        reason = ""
        entry_ports: Optional[Dict[str, Optional[str]]] = None
        entry_attributes: Dict[str, str] = {}
        entry_no_endpoint = False
        entry_endpoint = False
        entry_register = False
        entry_bytestream = False
        entry_gpio = False
        entry_i2c = entry_spi = False
        kept = name in keep

        for entry in manifest.substitutions:
            if entry_instance.get(id(entry)) == name or (entry.component == original.name and not kept):
                if entry.surrogate not in model.components:
                    raise WstsError(f"manifest substitutes {name} with unknown component '{entry.surrogate}'")
                chosen = by_surrogate.get(entry.surrogate) or Surrogate(name=entry.surrogate, source="manifest")
                endpoint = entry.endpoint or endpoint
                options = entry.options
                entry_ports = entry.ports
                entry_attributes = entry.attributes
                entry_no_endpoint = entry.no_endpoint
                entry_endpoint = bool(entry.endpoint)
                entry_register = entry.register_endpoint
                entry_bytestream = entry.bytestream_endpoint
                entry_gpio = entry.gpio_endpoint
                entry_i2c, entry_spi = entry.i2c_endpoint, entry.spi_endpoint
                reason = "manifest"
                break
        if chosen is None and not kept and original.name in replaces:
            chosen = replaces[original.name]
            reason = "catalog"
        if name in link_ends:
            # The link takes the place of whatever the driver talked to, so the driver has
            # to be simulated: a link is itself a reason to substitute
            if kept:
                raise WstsError(f"link '{link_ends[name].link}' ends at {name}, which the manifest lists under 'keep'")
            if chosen is None:
                surrogate = (LINK_SURROGATE_GPIO if link_ends[name].kind == "gpio" else
                             LINK_DATAGRAM_SURROGATE if link_ends[name].kind == "datagram" else LINK_SURROGATE)
                chosen = by_surrogate.get(surrogate) or Surrogate(name=surrogate, source="link")
                reason = "link"
        restriction = None if chosen else _restricted_from_host(original, roots, unrestricted)
        if chosen is None and restriction and not kept:
            # Nothing was named for a component that cannot build on the host: accept a
            # surrogate only if exactly one fits the ports the topology actually uses.
            fits = [s for s in catalog if s.name in model.components
                    and not _covers(model.components[s.name], original, used_ports.get(name, set()))
                    and used_ports.get(name)]
            if len(fits) == 1:
                chosen = fits[0]
                reason = "structural"
            else:
                candidates = ", ".join(s.name for s in fits) or "none"
                raise WstsError(
                    f"instance {name} ({original.name}) cannot build on Linux [{restriction}] and no surrogate "
                    f"is mapped to it. Add a 'substitute' entry to the manifest. Surrogates whose ports fit: {candidates}. "
                    f"`fprime-wsts scaffold {original.name}` writes one with its ports "
                    "(docs/user-guide/surrogates.md, 'Drivers with ports of their own')."
                )
        if chosen is None:
            if original.name in ("Drv.TcpServer", "Drv.TcpClient"):
                # Imported here: the survey imports this module
                from .survey import bytestream_role
                if bytestream_role(model, topology, name) == "ground":
                    (plan.ground_servers if original.name == "Drv.TcpServer" else plan.ground_clients).append(name)
            if restriction:
                plan.kept_hardware.append(name)
                plan.warnings.append(f"{name} ({original.name}) is kept by the manifest although it is restricted: {restriction}")
            continue

        if chosen.name not in model.components:
            raise WstsError(f"surrogate component {chosen.name} (for {name}) was not found in the FPP model")
        surrogate = model.components[chosen.name]
        port_map = entry_ports if entry_ports is not None else chosen.ports_when_replacing(original.name)
        for flight_port, surrogate_port in port_map.items():
            if flight_port not in original.ports:
                raise WstsError(f"port mapping for {name}: {original.name} has no port '{flight_port}'")
            if surrogate_port is not None and surrogate_port not in surrogate.ports:
                raise WstsError(f"port mapping for {name}: {chosen.name} has no port '{surrogate_port}'")
        missing = _covers(surrogate, original, used_ports.get(name, set()), port_map)
        if missing and original.name in plan.adapted and plan.adapted[original.name].name == chosen.name:
            raise WstsError(
                f"{registers.SURROGATE} cannot stand in for {name} ({original.name}): the topology connects ports "
                "of it that are neither a register access nor an interrupt: "
                + "; ".join(registers.describe(original.ports[m.split(" ")[0]], model.port_defs) for m in missing)
                + ". " + registers.shapes_text() + " Drop a connection the simulation can do without with "
                "'ports: {<port>: }' in the 'substitute' entry, or write a mirror surrogate that serves it "
                f"(fprime-wsts scaffold {original.name}; docs/surrogate-guide.md, 'A register block')."
            )
        if missing:
            raise WstsError(
                f"{chosen.name} cannot replace {name} ({original.name}): connected ports it does not serve: "
                + "; ".join(missing)
                + ". If the surrogate's ports are named differently, map them with 'ports: {flightName: "
                "surrogateName}' in the manifest's 'substitute' entry or in the catalog (an empty value drops the "
                "flight connection)."
            )
        if options is None:
            options = chosen.options_when_replacing(original.name)
        # A queued or active surrogate needs a queue; the flight definition of a passive
        # driver has none
        attributes: Dict[str, str] = {}
        if surrogate.kind != "passive":
            allowed = ("queue size",) if surrogate.kind == "queued" else tuple(ATTRIBUTE_ORDER)
            attributes = {k: v for k, v in {**chosen.attributes, **entry_attributes}.items() if k in allowed}
            if not instance.has_queue and "queue size" not in attributes:
                attributes["queue size"] = str(DEFAULT_QUEUE_SIZE)
                plan.warnings.append(
                    f"{name}: {chosen.name} is a {surrogate.kind} component and the flight instance has no queue; "
                    f"queue size {DEFAULT_QUEUE_SIZE} is used. Set 'queue_size' in the 'substitute' entry or the catalog."
                )
        # A surrogate that talks to flight components over F Prime ports only has no endpoint.
        # An endpoint named for the instance in the manifest overrides a catalog's `endpoint: none`.
        bind = not (entry_no_endpoint or (not chosen.bind and not entry_endpoint))
        if not bind and name in link_ends:
            raise WstsError(
                f"link '{link_ends[name].link}' ends at {name}, which is substituted with 'endpoint: none': "
                f"{chosen.name} does not use the bus, so there is no endpoint for a link to end at"
            )
        roles = registers.register_roles(surrogate, model.port_defs)
        if not any(role != "interrupt" for role in roles.values()):
            roles = {}  # an output port alone does not make a register interface
        register_endpoint = entry_register or chosen.register_endpoint
        if register_endpoint and not bind:
            raise WstsError(
                f"{name} is substituted with 'register_endpoint: true' and 'endpoint: none': a register block is "
                "attached to an endpoint, so the surrogate needs one"
            )
        plan.substitutions.append(PlannedSubstitution(
            instance, original, surrogate, chosen, endpoint if bind else "", options, reason, port_map, attributes, bind,
            roles, register_endpoint, entry_bytestream or chosen.bytestream_endpoint,
            entry_gpio or chosen.gpio_endpoint, entry_i2c or chosen.i2c_endpoint, entry_spi or chosen.spi_endpoint))

    # Base IDs for the WSTS instances: above everything the flight topology uses
    highest = 0
    # FPP checks the IDs of every instance it reads, used or not: stay clear of all that
    # the simulators' files define
    simulator_files = {item.instance.file for item in plan.sim.added}
    beside = [name for name, instance in model.instances.items()
              if instance.file in simulator_files and name not in plan.sim.names]
    for name in topology.instances + plan.sim.names + beside:
        instance = model.instances[name]
        highest = max(highest, instance.base_id, instance.max_id)
    base = manifest.control_base_id
    if base is None:
        base = ((highest // ID_BLOCK) + 1) * ID_BLOCK
        if manifest.id_window and manifest.control_enabled and not _in_window(base, manifest.id_window):
            # Flight IDs fill, or lie outside, the window: fall back to the top of the window
            base = ((manifest.id_window[1] + 1) // ID_BLOCK - 2) * ID_BLOCK
    elif base <= highest:
        for name in topology.instances:
            instance = model.instances[name]
            top = max(instance.base_id, instance.max_id)
            if not (base + 2 * ID_BLOCK <= instance.base_id or base > top):
                raise WstsError(f"control.base_id {base:#x} overlaps the ID range of {name}")
    plan.setup_base_id = base
    plan.control_base_id = base + ID_BLOCK
    channels = model_tlm.channels(manifest.models) if manifest.telemetry["models"] else []
    if channels and not manifest.control_enabled:
        plan.warnings.append(
            f"the models' registers have no telemetry ({len(channels)} channel(s)): it is published by "
            f"{CONTROL_INSTANCE}, which 'control' leaves out")
    elif channels:
        problem = model_tlm.check(channels)
        if problem:
            raise WstsError(problem)
        plan.model_channels = channels
        plan.model_tlm_base_id = base + model_tlm.BASE_OFFSET
    if manifest.id_window:
        low, high = manifest.id_window
        if manifest.control_enabled:
            if not _in_window(base, manifest.id_window):
                raise WstsError(
                    f"the WSTS instances need IDs {base:#x}..{base + 2 * ID_BLOCK - 1:#x}, outside the element's "
                    f"'ids' window {low:#x}..{high:#x}. Set control.base_id in the element's manifest to a free "
                    "range inside the window."
                )
            for name in topology.instances:
                instance = model.instances[name]
                if base <= max(instance.base_id, instance.max_id) and instance.base_id < base + 2 * ID_BLOCK:
                    raise WstsError(
                        f"no room for the WSTS instances at the top of the 'ids' window {low:#x}..{high:#x}: "
                        f"{name} is there. Set control.base_id in the element's manifest."
                    )
        outside = [name for name in topology.instances if not low <= model.instances[name].base_id <= high]
        if outside:
            plan.warnings.append(
                f"instances with base IDs outside the element's 'ids' window {low:#x}..{high:#x}: " + ", ".join(outside)
            )

    if manifest.control_enabled and topology.explicit_pattern_targets:
        plan.warnings.append(
            "topology lists explicit targets for pattern connections ("
            + ", ".join(sorted(set(topology.explicit_pattern_targets)))
            + f"): add {CONTROL_INSTANCE}"
            + (f" and {model_tlm.INSTANCE}" if plan.model_channels else "")
            + f" and {sim_tlm.INSTANCE}"
            + " to them or its commands/events/telemetry will not be connected"
        )
    endpoints: Dict[str, str] = {}
    # What an endpoint would have been called, for surrogates that have none
    unbound = {sub.instance.base_name: sub for sub in plan.substitutions if not sub.bind}

    def no_endpoint_hint(endpoint: str) -> str:
        sub = unbound.get(endpoint)
        if sub is None:
            return ""
        return (f" {sub.instance.name} is substituted with 'endpoint: none': {sub.surrogate.name} does not use the "
                "bus, so nothing can be attached there.")

    for sub in plan.substitutions:
        if not sub.bind:
            continue
        if sub.endpoint in endpoints:
            raise WstsError(
                f"endpoint '{sub.endpoint}' is used by both {endpoints[sub.endpoint]} and {sub.instance.name}. "
                "Endpoints are named after the instance's base name unless the manifest says otherwise: give one of "
                f"them its own name with\n  substitute:\n    - instance: {sub.instance.name}\n"
                f"      with: {sub.surrogate.name}\n      endpoint: <name>"
            )
        endpoints[sub.endpoint] = sub.instance.name
    # A driver that selects one of several chips itself: each may have a device, at "<endpoint>_<chip>"
    # (Bus::spiTransfer). An endpoint of its own once the manifest puts a model there
    chips: Dict[str, str] = {}
    for sub in plan.substitutions:
        if sub.bind and sub.spi_endpoint:
            for spec in manifest.models:
                if spec.kind == "spi" and spec.endpoint not in endpoints and re.fullmatch(
                        re.escape(sub.endpoint) + r"_\d+", spec.endpoint):
                    chips[spec.endpoint] = sub.instance.name
    endpoints.update(chips)
    for spec in manifest.models:
        if spec.kind != "none" and spec.endpoint not in endpoints:
            message = (f"model '{spec.name}' attaches to endpoint '{spec.endpoint}', which no surrogate is bound to."
                       f"{no_endpoint_hint(spec.endpoint)} Endpoints: {', '.join(sorted(endpoints)) or 'none'}")
            if spec.endpoint in unbound:
                raise WstsError(message)  # the simulation's own choice ('endpoint: none'), not a flight name
            raise MissingFlightName(message, "models", spec, spec.name, spec.endpoint)
    for sub in plan.substitutions:
        end = link_ends.get(sub.instance.name)
        if end is None:
            continue
        if end.dropped:
            # The far end is not in its element: the driver stays substituted, and nothing answers on its endpoint
            plan.fidelity_notes.append(
                f"{sub.instance.name} is the end of the system link '{end.link}', which was dropped: its other end "
                f"{end.peer} is not in that element's topology. The surrogate {sub.surrogate.name} stands in for the "
                f"driver, and nothing answers on endpoint '{sub.endpoint}', as if the other computer were off.")
            continue
        wanted, what = ({"gpioWrite", "gpioRead"}, "a GPIO driver (no gpioWrite and gpioRead ports)") \
            if end.kind == "gpio" else ({"send", "recv"}, "a byte stream driver (no send and recv ports)")
        flagged = sub.gpio_endpoint if end.kind == "gpio" else sub.bytestream_endpoint
        if not wanted <= set(sub.surrogate.ports) and not flagged:
            flag = "gpio_endpoint" if end.kind == "gpio" else "bytestream_endpoint"
            raise WstsError(
                f"link '{end.link}' ends at {sub.instance.name}, but its surrogate {sub.surrogate.name} is not {what}. "
                f"A project surrogate that serves a {'GPIO pin' if end.kind == 'gpio' else 'byte stream'} endpoint "
                f"through ports of its own shape says so with '{flag}: true' in its 'substitute' entry or catalog entry"
            )
        for spec in manifest.models:
            if spec.endpoint == sub.endpoint and spec.kind in {"bytestream", "gpio"}:
                endpoint_kind = "GPIO" if end.kind == "gpio" else "byte stream"
                raise WstsError(
                    f"endpoint '{sub.endpoint}' has both the model '{spec.name}' and the link '{end.link}': "
                    f"a {endpoint_kind} endpoint takes one or the other"
                )
        plan.links.append(PlannedLink(end, sub.instance.name, sub.endpoint, end.kind))
    # A gpio link that ends at an endpoint of the manifest's own: nothing is substituted, the endpoint is
    # driven through the bus by a model or by setup code
    bound_endpoints = {sub.endpoint for sub in plan.substitutions if sub.bind}
    for endpoint, end in endpoint_ends.items():
        if end.dropped:
            continue
        if endpoint in bound_endpoints:
            raise WstsError(f"link '{end.link}': '{endpoint}' is listed under 'gpio_endpoints', but a surrogate is "
                            "bound to an endpoint of that name. Name the instance in the link instead")
        for spec in manifest.models:
            if spec.endpoint == endpoint and spec.kind in {"bytestream", "gpio"}:
                raise WstsError(f"endpoint '{endpoint}' has both the model '{spec.name}' and the link '{end.link}': "
                                "a GPIO endpoint takes one or the other")
        plan.links.append(PlannedLink(end, None, endpoint, "gpio"))
    # ---- Register blocks ----
    bound = {sub.endpoint: sub for sub in plan.substitutions if sub.bind}
    # ---- Packet nodes ----
    packet_nodes: Dict[Tuple[str, int], str] = {}
    for spec in manifest.models:
        if spec.kind != "packet":
            continue
        sub = bound[spec.endpoint]
        if sims.endpoint_kind(sub.surrogate.ports) != "packet":
            packet_endpoints = sorted(e for e, s in bound.items() if sims.endpoint_kind(s.surrogate.ports) == "packet")
            raise WstsError(
                f"model '{spec.name}' is a packet node (kind: packet) on endpoint '{spec.endpoint}', which "
                f"{sub.instance.name} is bound to as {sub.surrogate.name}: that is not a surrogate for a packet "
                "driver (it has no bufferIn and bufferOut ports). Substitute the SpaceWire driver with "
                "Wsts.SimSpaceWire and attach the model to that instance's endpoint. Packet endpoints: "
                + (", ".join(packet_endpoints) or "none") + "."
            )
        key = (spec.endpoint, spec.address)
        if key in packet_nodes:
            where = "'any'" if spec.address == I2C_ANY_ADDRESS else f"{spec.address:#04x}"
            raise WstsError(f"models '{packet_nodes[key]}' and '{spec.name}' are both the node at logical address "
                            f"{where} of endpoint '{spec.endpoint}': give one of them another address")
        packet_nodes[key] = spec.name
    register_models: Dict[str, str] = {}
    for spec in manifest.models:
        if spec.kind != "register":
            continue
        sub = bound[spec.endpoint]
        if not sub.register_endpoint and (
                not sub.register_roles or all(role == "interrupt" for role in sub.register_roles.values())):
            raise WstsError(
                f"model '{spec.name}' is a register block (kind: register) on endpoint '{spec.endpoint}', which "
                f"{sub.instance.name} is bound to as {sub.surrogate.name}: that is not a surrogate for a register "
                "interface component (it has no port that reads or writes a register). Substitute the register "
                f"interface component with {registers.SURROGATE}, or with a mirror of it, and attach the model to "
                "that instance's endpoint. A project surrogate that serves registers through ports of its own "
                "shape (a driver that returns a conversion, not a register value) says so with "
                "'register_endpoint: true' in its 'substitute' entry or catalog entry. Register endpoints: "
                + (", ".join(sorted(e for e, s in bound.items() if s.is_register_endpoint)) or "none") + "."
            )
        if spec.endpoint in register_models:
            raise WstsError(
                f"models '{register_models[spec.endpoint]}' and '{spec.name}' are both register blocks on endpoint "
                f"'{spec.endpoint}'. A register endpoint has one block (there is no address to tell two apart): "
                "combine them in one model, or give each its own register interface instance."
            )
        register_models[spec.endpoint] = spec.name
    for sub in plan.substitutions:
        if sub.register_endpoint and sub.bind and not sub.register_roles:
            plan.fidelity_notes.append(
                f"{sub.instance.name} is replaced by {sub.surrogate.name}, which reads its values from the register "
                f"endpoint '{sub.endpoint}' through ports of its own shape: "
                + (f"the model '{register_models[sub.endpoint]}'" if sub.endpoint in register_models
                   else "whatever attaches to the endpoint through the bridge (no model is attached in the manifest: "
                        "until one is, reads fail and the surrogate gives the flight software what it gives for a "
                        "failed read)")
                + " answers them. What a register means is the surrogate's and the model's: the toolkit only "
                "carries the access."
            )
        if sub.register_roles and sub.bind:
            plan.fidelity_notes.append(
                f"{sub.instance.name} is a register interface component, replaced by {sub.surrogate.name}: the flight "
                f"drivers that read and write registers through it run as in flight, against "
                + (f"the model '{register_models[sub.endpoint]}'" if sub.endpoint in register_models
                   else "whatever attaches to the endpoint through the bridge (no model is attached in the manifest: "
                        "until one is, reads return all ones)")
                + f" on endpoint '{sub.endpoint}'. Register semantics are exactly what the model implements. Bus "
                "timing, caches, the order of accesses from several cores and accesses of other widths than 4 and 8 "
                "bytes are not reproduced. Interrupts are delivered on the thread that raises them (a model's is the "
                "simulation's tick thread), one at a time: the target's interrupt priorities, masking and nesting "
                "are not reproduced."
            )
    if any(sub.register_roles for sub in plan.substitutions):
        plan.fidelity_notes.append(
            "DMA: a flight driver that allocates memory for hardware and writes its physical address into a register "
            "needs that address to mean something on the host. The toolkit cannot supply this: off the target, the "
            "flight libraries' virtual-to-physical translation has to go through the allocator's region (host base, "
            "physical base, size), and the model has to be given the same translation (Wsts::Dma, registered from "
            "'setup' in the manifest). See docs/vxworks-conversion.md, 'Memory shared with hardware'."
        )
    if manifest.ground_relay is not None:
        plan.ground_relay = _plan_ground_relay(plan, manifest, endpoints, no_endpoint_hint)
    _check_tick_sources(plan, model, framework, manifest)

    if manifest.memory:
        replaced = {sub.instance.name for sub in plan.substitutions}
        tasks = sorted(name for name in topology.instances if name not in replaced and name in model.instances
                       and model.components[model.instances[name].component].kind == "active")
        if tasks:
            plan.warnings.append(
                f"memory: {', '.join(tasks[:4])}{f' and {len(tasks) - 4} more' if len(tasks) > 4 else ''} "
                f"{'has a task of its' if len(tasks) == 1 else 'have tasks of their'} own. Only the stack of the main "
                "loop is counted, and nothing of those of tasks (docs/user-guide/memory.md)")

    if manifest.cpu and CORTEX_M not in manifest.shims:
        plan.warnings.append(
            "cpu: only the main loop of a deployment without an operating system takes time, one that sleeps with `wfi` "
            "(shims: [cortex-m]) or whose timer is polled. The fault `slow` slows a task (docs/user-guide/control.md)")

    # ---- Simulator components and bus devices ----
    wsts_ids = [(prefix_of(topology) + SETUP_INSTANCE, plan.setup_base_id, plan.setup_base_id + ID_BLOCK - 1)]
    if manifest.control_enabled:
        wsts_ids.append((prefix_of(topology) + CONTROL_INSTANCE, plan.control_base_id, plan.control_base_id + ID_BLOCK - 1))
    sims.check_ids(plan.sim, model, topology, wsts_ids)
    flight_top = max((sims.id_range(model.instances[name]) or (0, 0))[1] for name in topology.instances)
    sims.check_window(plan.sim, manifest.id_window, flight_top)
    component_of = {sub.instance.name: sub.surrogate.name for sub in plan.substitutions}
    renamed = {
        (sub.instance.name, surrogate_port): flight_port
        for sub in plan.substitutions for flight_port, surrogate_port in sub.port_map.items() if surrogate_port
    }
    sims.plan_connections(plan.sim, model, manifest, topology, component_of, renamed)
    sims.check_parameters(plan.sim, model, topology)
    sims.plan_health(plan.sim, model, topology)
    for device in manifest.devices:
        if device.endpoint not in endpoints and device.endpoint in unbound:
            raise WstsError(f"devices: {device.instance}: there is no endpoint '{device.endpoint}'."
                            f"{no_endpoint_hint(device.endpoint)}")
    sims.plan_devices(
        plan.sim, model, manifest, topology,
        {sub.endpoint: (sub.instance.name, own_endpoint_kind(sub))
         for sub in plan.substitutions if sub.bind},
        {link.endpoint: link.end.link for link in plan.links},
    )
    sims.plan_clocks(plan.sim, model, manifest, topology)
    for sub in plan.substitutions:
        if not sub.bind:
            plan.fidelity_notes.append(
                f"{sub.instance.name} is replaced by {sub.surrogate.name}, which has no bus endpoint: it talks to "
                "the flight components over their ports directly. Fault injection, recording, replay and the bridge "
                "do not reach that link."
            )
    for device in plan.sim.devices:
        for link in plan.links:
            if link.instance is not None and link.instance == device.instance:
                raise WstsError(f"devices: {device.instance} is also an end of the system link '{link.end.link}'")
    # What each endpoint carries: those of surrogates (a tick source has none) and the simulation's own pins
    kinds = {sub.endpoint: substitution_endpoint_kind(sub) for sub in plan.substitutions
             if sub.bind and sub.surrogate.name != "Wsts.SimTick"}
    kinds.update({link.endpoint: "gpio" for link in plan.links if link.instance is None})
    kinds.update({name: "gpio" for name in manifest.gpio_endpoints if name not in kinds})
    kinds.update({name: "spi" for name in chips})
    if manifest.power:
        plan.supplies = power.plan_supplies(manifest, plan.sim, kinds)
        plan.fidelity_notes += power.notes(plan.supplies, [
            m.name for m in manifest.models if power.keeps_state(m.cls, _model_header(manifest, m.header))])
    if manifest.control_enabled:
        # Every endpoint that carries traffic: the bound surrogates' (a tick source has none) and
        # the GPIO ends of links declared without an instance
        bus = sorted({sub.endpoint for sub in plan.substitutions if sub.bind and sub.surrogate.name != "Wsts.SimTick"}
                     | {link.endpoint for link in plan.links if link.instance is None} | set(chips))
        plan.sim_channels = sim_tlm.Plan(
            bus if manifest.telemetry["bus"] else [],
            sorted({name for link in plan.links for name in link.registered}) if manifest.telemetry["links"] else [],
            manifest.telemetry["timing"],
            supplies=[supply.name for supply in plan.supplies] if manifest.telemetry["bus"] else [],
            memory=bool(manifest.memory) and manifest.telemetry["memory"],
            cpu=bool(manifest.cpu) and manifest.telemetry["cpu"])
        if manifest.telemetry["links"]:
            # A wire (gpio) has a latency, and no line to load
            timed = [link for link in plan.links if link.end.timing and link.kind != "gpio"]
            plan.sim_channels.timed = sorted(name for link in timed for name in link.registered)
            plan.sim_channels.colliding = sorted(name for link in timed if link.end.line for name in link.registered)
        problem = sim_tlm.check(plan.sim_channels)
        if problem:
            raise WstsError(problem)
        plan.sim_tlm_base_id = plan.control_base_id + sim_tlm.BASE_OFFSET
        # The models a command can name: the manifest's, and the ground relay's link
        names = [spec.name for spec in manifest.models] + ([GROUND_RELAY_MODEL] if plan.ground_relay else [])
        if names:
            try:
                plan.model_control = model_cmd.plan(topology.module or topology.name, names)
            except ValueError as error:
                raise WstsError(str(error)) from None
            plan.model_control_base_id = plan.setup_base_id + model_cmd.BASE_OFFSET
        # The endpoints a command can name, by kind, and the supplies
        try:
            plan.endpoint_control = endpoint_cmd.plan(topology.module or topology.name, kinds,
                                                      [supply.name for supply in plan.supplies])
        except ValueError as error:
            raise WstsError(str(error)) from None
        plan.endpoint_control_base_id = plan.setup_base_id + endpoint_cmd.BASE_OFFSET
        if manifest.forwards:
            try:
                plan.forwards = forwarding.plan(manifest.forwards, plan.control_base_id)
            except ValueError as error:
                raise WstsError(str(error)) from None
            problem = forwarding.check_enums(plan.forwards, own_enums(plan))
            if problem:
                raise WstsError(problem)
    elif manifest.forwards:
        plan.warnings.append(
            "no commands for the elements the GDS does not reach (" + ", ".join(f.element for f in manifest.forwards)
            + f"): they are given to {CONTROL_INSTANCE}'s block, which 'control' leaves out")
    return plan


def own_endpoint_kind(sub) -> str:
    """What the manifest or the catalog says that a surrogate with ports of its own serves, or its ports do"""
    return ("bytestream" if sub.bytestream_endpoint else "gpio" if sub.gpio_endpoint else "i2c" if sub.i2c_endpoint
            else "spi" if sub.spi_endpoint else sims.endpoint_kind(sub.surrogate.ports))


def substitution_endpoint_kind(sub) -> str:
    """What a bound surrogate's endpoint carries: bytestream, packet, i2c, spi, gpio, register, other"""
    return "register" if sub.is_register_endpoint else own_endpoint_kind(sub)


def own_enums(plan) -> Dict[str, List[str]]:
    """The enumerations the deployment's own command components define: name, what they list"""
    found = {plan.model_control.enum: plan.model_control.models} if plan.model_control else {}
    found.update(plan.endpoint_control.definitions())
    return found


def prefix_of(topology: fpp.Topology) -> str:
    return topology.module + "." if topology.module else ""


def _in_window(base: int, window: Tuple[int, int]) -> bool:
    """Whether the two ID blocks of the WSTS instances starting at `base` fit the window"""
    return window[0] <= base and base + 2 * ID_BLOCK - 1 <= window[1]


# ----------------------------------------------------------------------
# FPP patching
# ----------------------------------------------------------------------


def _mask(text: str) -> str:
    """Copy of `text` with comments and string contents blanked, same length"""
    out = list(text)
    i = 0
    while i < len(text):
        if text.startswith('"""', i):
            end = text.find('"""', i + 3)
            end = len(text) if end < 0 else end + 3
        elif text[i] == '"':
            end = i + 1
            while end < len(text) and text[end] != '"' and text[end] != "\n":
                end += 2 if text[end] == "\\" else 1
            end = min(len(text), end + 1)
        elif text[i] in "#@":
            end = text.find("\n", i)
            end = len(text) if end < 0 else end
        else:
            i += 1
            continue
        for j in range(i, end):
            if out[j] != "\n":
                out[j] = " "
        i = end
    return "".join(out)


def _offset(text: str, line: int, col: int) -> int:
    lines = text.split("\n")
    return sum(len(l) + 1 for l in lines[: line - 1]) + col - 1


def _matching_brace(masked: str, open_at: int) -> int:
    depth = 0
    for i in range(open_at, len(masked)):
        if masked[i] == "{":
            depth += 1
        elif masked[i] == "}":
            depth -= 1
            if depth == 0:
                return i
    raise WstsError("unbalanced braces while patching topology FPP")


def patch_instance(text: str, sub: PlannedSubstitution) -> str:
    """Retype one instance definition to its surrogate"""
    instance = sub.instance
    at = _offset(text, instance.type_line, instance.type_col)
    if not text.startswith(instance.type_text, at):
        raise WstsError(f"{instance.file}:{instance.type_line}: expected '{instance.type_text}' in the definition of {instance.name}")
    text = text[:at] + sub.surrogate.name + text[at + len(instance.type_text):]
    if instance.has_queue and sub.surrogate.kind == "passive":
        # A passive surrogate takes no queue or task attributes. The definition runs from
        # its first line through every line continued with a backslash.
        start = _offset(text, instance.line, 1)
        end = start
        while True:
            newline = text.find("\n", end)
            if newline < 0:
                end = len(text)
                break
            if not text[end:newline].rstrip().endswith("\\"):
                end = newline
                break
            end = newline + 1
        text = text[:start] + ATTRIBUTE_CLAUSE.sub("", text[start:end]) + text[end:]
    elif sub.surrogate.kind != "passive" and (sub.attributes or (sub.surrogate.kind == "queued" and instance.has_queue)):
        start, end = _definition_span(text, instance)
        text = text[:start] + _set_attributes(text[start:end], sub) + text[end:]
    return text


def _definition_span(text: str, instance: fpp.Instance) -> Tuple[int, int]:
    """An instance definition up to its init specifiers: from its first line through every
    line continued with a backslash, stopping at an opening brace"""
    start = _offset(text, instance.line, 1)
    end = start
    while True:
        newline = text.find("\n", end)
        if newline < 0:
            end = len(text)
            break
        if not text[end:newline].rstrip().endswith("\\"):
            end = newline
            break
        end = newline + 1
    brace = _mask(text[start:end]).find("{")
    return start, (start + brace if brace >= 0 else end)


def _set_attributes(header: str, sub: PlannedSubstitution) -> str:
    """Give an instance definition the queue and task attributes its surrogate's kind takes"""
    allowed = ["queue size"] if sub.surrogate.kind == "queued" else ATTRIBUTE_ORDER
    masked = _mask(header)
    existing: Dict[str, str] = {}
    spans = []
    for match in ATTRIBUTE_CLAUSE.finditer(masked):
        clause = " ".join(match.group(1).split())
        existing[clause] = header[match.start():match.end()][len(match.group(1)):].strip()
        spans.append(match.span())
    final = {k: v for k, v in {**existing, **sub.attributes}.items() if k in allowed}
    for begin, finish in reversed(spans):
        header = header[:begin] + header[finish:]
    masked = _mask(header)
    base = re.search(r"\bbase\s+id\b", masked)
    if base is None:
        raise WstsError(f"{sub.instance.file}:{sub.instance.line}: cannot find 'base id' in the definition of {sub.instance.name}")
    stop = re.search(r"\\|\n|\{", masked[base.end():])
    at = base.end() + stop.start() if stop else len(header)
    at = len(masked[:at].rstrip())  # before a trailing comment, which the mask blanks
    clauses = "".join(f" {name} {final[name]}" for name in ATTRIBUTE_ORDER if name in final)
    return header[:at] + clauses + header[at:]


def patch_topology(text: str, topology: fpp.Topology, instance_names: List[str], tail: str = "") -> str:
    """Add instance specifiers at the top of the topology body, and `tail` at its end"""
    masked = _mask(text)
    opening = masked.find("{", _offset(text, topology.line, topology.col))
    if opening < 0:
        raise WstsError(f"{topology.file}: cannot find the body of topology {topology.name}")
    if tail:
        closing = _matching_brace(masked, opening)
        text = text[:closing].rstrip(" \t") + tail + text[closing:]
    addition = "\n\n    # WSTS instances (generated)\n" + "".join(f"    instance {name}\n" for name in instance_names)
    return text[: opening + 1] + addition + text[opening + 1:]


QUALIFIED = re.compile(r"[\w$]+(?:\s*\.\s*[\w$]+)*")
PORT_END = re.compile(r"[\w$]+(?:\s*\.\s*[\w$]+)*(?:\s*\[[^\]\n]*\])?")


def rename_port(text: str, line: int, col: int, new_name: str) -> str:
    """Replace the port name of the connection end (`instance.port`) written at line, col"""
    at = _offset(text, line, col)
    match = QUALIFIED.match(text, at)
    if not match or "." not in match.group(0):
        raise WstsError(f"cannot find a port reference at line {line}, column {col} while renaming a port to {new_name}")
    dot = match.group(0).rindex(".")
    return text[: at + dot + 1] + sims.fpp_name(new_name) + text[match.end():]


def remove_span(text: str, line: int, col: int, end_line: int, end_col: int, why: str) -> str:
    """Turn the text from line, col through the port reference at end_line, end_col into a
    comment, keeping the line count"""
    start = _offset(text, line, col)
    last = PORT_END.match(text, _offset(text, end_line, end_col))
    if not last:
        raise WstsError(f"cannot find the end of the connection at line {end_line}, column {end_col}")
    removed = text[start:last.end()]
    return text[:start] + f"# {why}: " + " ".join(removed.split()) + "\n" * removed.count("\n") + text[last.end():]


def remove_line(text: str, line: int, why: str) -> str:
    start = _offset(text, line, 1)
    indent = len(text[start:]) - len(text[start:].lstrip(" \t"))
    return text[: start + indent] + f"# {why}: " + text[start + indent:]


def pin_pattern_targets(text: str, pattern: fpp.Pattern, targets: List[str], topology: Optional[fpp.Topology] = None) -> str:
    """Give a pattern specifier an explicit list of target instances"""
    at = _offset(text, pattern.source_line, pattern.source_col)
    match = QUALIFIED.match(text, at)
    if not match:
        raise WstsError(f"{pattern.file}:{pattern.line}: cannot read the {pattern.kind.lower()} connections specifier")
    listing = "".join(f"      {sims.fpp_name(name, topology)}\n" for name in targets)
    return (text[:match.end()] + " {\n      # Flight targets, listed so that added simulator instances do not "
            "change ping port numbers (generated)\n" + listing + "    }" + text[match.end():])


def _drop_channels(text: str, line: int, col: int, dropped: List[str]) -> str:
    """Remove from a telemetry packet set (its packets and its omit list) the channels of replaced
    drivers that the surrogate does not have. Each is written relative to some enclosing module of
    its instance, so every trailing part of the qualified name is accepted."""
    masked = _mask(text)
    opening = masked.find("{", _offset(text, line, col))
    end = _matching_brace(masked, opening) + 1
    tail = re.match(r"\s*omit\s*\{", masked[end:])
    if tail:
        end = _matching_brace(masked, end + tail.end() - 1) + 1
    region = masked[opening:end]
    spans = []
    for name in dropped:
        parts = name.split(".")
        spellings = "|".join(re.escape(".".join(parts[i:])) for i in range(len(parts) - 1))
        for match in re.finditer(rf"(?<![\w$.])(?:{spellings})(?![\w$])\s*,?", region):
            spans.append((opening + match.start(), opening + match.end()))
    for start, stop in sorted(spans, reverse=True):
        text = text[:start] + text[stop:]
    return text


def patch_packets(text: str, line: int, col: int, channels: List[str], dropped: Optional[List[str]] = None) -> str:
    """Omit the WSTS channels from a telemetry packet set, and drop the `dropped` channels of it"""
    if dropped:
        text = _drop_channels(text, line, col, dropped)
    masked = _mask(text)
    opening = masked.find("{", _offset(text, line, col))
    closing = _matching_brace(masked, opening)
    listing = "".join(f"    {channel}\n" for channel in channels)
    tail = re.match(r"\s*omit\s*\{", masked[closing + 1:])
    if tail:
        insert_at = closing + 1 + tail.end()
        return text[:insert_at] + "\n    # WSTS channels (generated)\n" + listing + text[insert_at:]
    return text[: closing + 1] + " omit {\n    # WSTS channels (generated)\n" + listing + "  }" + text[closing + 1:]


def port_edits(plan: Plan, model: fpp.Model, topology: fpp.Topology) -> List[Tuple[Path, int, int, object, str]]:
    """Edits that apply the substitutions' port mappings to the flight connections: a port
    the surrogate names differently is renamed where the connection is written (or where a
    subtopology exports it), and a connection on a port the surrogate does not have is
    commented out. Adds notes and warnings to the plan."""
    mapped = {sub.instance.name: sub for sub in plan.substitutions if sub.port_map}
    if not mapped:
        return []
    found: List[Tuple[Path, int, int, object, str]] = []
    pattern_locs = {(p.file, p.line, p.col) for p in topology.patterns}
    explicit = [c for c in topology.connections if c.from_loc not in pattern_locs and c.from_loc and c.to_loc]
    removed: Set[int] = set()
    exported_done: Set[Tuple[str, str]] = set()

    def exported_port(instance: str, port: str, at: Tuple[Path, int, int], new_name: Optional[str], why: str) -> None:
        """The end is written as a subtopology's exported port: change its definition"""
        for other in model.topologies.values():
            for name, (target_instance, target_port) in other.exported.items():
                if (target_instance, target_port) != (instance, port) or (other.name, name) in exported_done:
                    continue
                if name not in other.exported_loc:
                    raise WstsError(f"cannot find where {other.name} exports port {name}")
                exported_done.add((other.name, name))
                file, line, col = other.exported_loc[name]
                what = f"port {name} of {other.name}"
                if new_name is None:
                    found.append((file, line, col, lambda text, line=line: remove_line(text, line, why), what))
                else:
                    def change(text: str, line=line, col=col, new_name=new_name) -> str:
                        equals = text.index("=", _offset(text, line, col))
                        target = QUALIFIED.search(text, equals)
                        target_line = text.count("\n", 0, target.start()) + 1
                        target_col = target.start() - (text.rfind("\n", 0, target.start()) + 1) + 1
                        return rename_port(text, target_line, target_col, new_name)
                    found.append((file, line, col, change, what))

    for index, connection in enumerate(explicit):
        ends = (
            (connection.from_instance, connection.from_port, connection.from_loc, connection.from_exported),
            (connection.to_instance, connection.to_port, connection.to_loc, connection.to_exported),
        )
        touched = [(i, p, loc, exp) for i, p, loc, exp in ends if i in mapped and p in mapped[i].port_map]
        if not touched:
            continue
        text = f"{connection.from_instance}.{connection.from_port} -> {connection.to_instance}.{connection.to_port}"
        dropped = [(i, p) for i, p, _, _ in touched if mapped[i].port_map[p] is None]
        if dropped:
            instance, port = dropped[0]
            why = f"removed by fprime-wsts ({mapped[instance].surrogate.name} has no counterpart of {port})"
            if connection.from_loc[0] != connection.to_loc[0]:
                raise WstsError(f"connection {text} is written across two files; fprime-wsts cannot remove it")
            file, line, col = connection.from_loc
            end_line, end_col = connection.to_loc[1:]
            found.append((file, line, col,
                          lambda text, line=line, col=col, end_line=end_line, end_col=end_col, why=why:
                          remove_span(text, line, col, end_line, end_col, why), f"connection {text}"))
            removed.add(index)
            for instance, port, loc, exported in touched:
                if exported and mapped[instance].port_map[port] is None:
                    exported_port(instance, port, loc, None, why)
            plan.fidelity_notes.append(
                f"The flight connection {text} is not made: {mapped[instance].surrogate.name}, which replaces "
                f"{instance}, has no counterpart of port {port}."
            )
            continue
        for instance, port, loc, exported in touched:
            new_name = mapped[instance].port_map[port]
            if new_name == port:
                continue
            if exported:
                exported_port(instance, port, loc, new_name, "")
            else:
                file, line, col = loc
                found.append((file, line, col,
                              lambda text, line=line, col=col, new_name=new_name: rename_port(text, line, col, new_name),
                              f"connection {text}"))

    # A flight instance all of whose connections were removed does nothing any more
    for name in topology.instances:
        if name in mapped:
            continue
        own = [i for i, c in enumerate(explicit) if name in (c.from_instance, c.to_instance)]
        if own and all(i in removed for i in own):
            plan.warnings.append(
                f"{name} ({model.instances[name].component}) has no connections left: all of them went to ports "
                "that the surrogates do not have. It is still built and initialised. If it only served the replaced "
                "driver, substitute it as well, or accept it as dead weight in the simulation."
            )
    return found


# ----------------------------------------------------------------------
# CMake reading
# ----------------------------------------------------------------------

def read_registration(cmake_file: Path, function: str) -> Dict[str, List[str]]:
    """Arguments of the first register_fprime_<function>(...) call, grouped by directive"""
    calls = fpp.read_calls(cmake_file, function)
    if not calls:
        return {}
    registration = calls[0]
    if not any(registration.values()):
        registration = _old_style_registration(cmake_file)
    return registration


BUILDABLE_SUFFIXES = (".c", ".cc", ".cpp", ".cxx", ".S", ".s", ".asm")


def _old_style_registration(cmake_file: Path) -> Dict[str, List[str]]:
    """What `set(SOURCE_FILES ...)` and `set(MOD_DEPS ...)` say for a bare `register_fprime_module()`:
    the old way of listing a module, which F Prime still reads. Sources and FPP files are told
    apart as F Prime does, by the suffix; a module name written `Fw/Types` is `Fw_Types`."""
    registration: Dict[str, List[str]] = {}
    for call in fpp.read_calls(cmake_file, "set"):
        values = call.get("_", [])
        if not values:
            continue
        name, items = values[0], values[1:]
        if name == "SOURCE_FILES":
            for item in items:
                if item.endswith(BUILDABLE_SUFFIXES):
                    registration.setdefault("SOURCES", []).append(item)
                elif item.endswith((".h", ".hpp")):
                    registration.setdefault("HEADERS", []).append(item)
                else:
                    registration.setdefault("AUTOCODER_INPUTS", []).append(item)
        elif name == "MOD_DEPS":
            registration.setdefault("DEPENDS", []).extend(i.replace("/", "_") for i in items)
    return registration


def module_dir(fpp_file: Path, root: Path) -> Optional[Path]:
    """Nearest directory at or above `fpp_file` that registers an F Prime module"""
    directory = fpp_file.parent
    while root == directory or root in directory.parents:
        cmake = directory / "CMakeLists.txt"
        if cmake.is_file() and "register_fprime_" in cmake.read_text(errors="replace"):
            return directory
        if directory == root:
            break
        directory = directory.parent
    return None


def module_name(directory: Path, roots: List[Path]) -> str:
    """F Prime's build target name for a module directory"""
    best = None
    for root in roots:
        if root == directory or root in directory.parents:
            relative = directory.relative_to(root).as_posix()
            if best is None or len(relative) < len(best):
                best = relative
    return (best or directory.name).replace("/", "_")


# ----------------------------------------------------------------------
# Modules replaced by a patched copy
# ----------------------------------------------------------------------
#
# An instance defined outside the deployment's Top directory (in a subtopology of a
# library, of the framework or of the project) is retyped in a copy of its FPP file. The
# copy lives in the overlay, in a module directory that takes the original's place in the
# build: the overlay's CMakeLists.txt redirects add_fprime_subdirectory() for that one
# directory. See "Instances inside subtopologies" in docs/design.md.


@dataclass
class ReplacedModule:
    original: Path  # module directory in the framework, a library or the flight project
    root: Path  # the build root (framework, library or project) it belongs to
    relative: str  # path of the module directory below its root, and below the overlay
    files: List[Path] = field(default_factory=list)  # original FPP files that are patched


CMAKE_PATH_CALL = re.compile(r"\b(register_fprime_\w+|add_fprime_subdirectory|add_subdirectory|include)(\s*)\(([^)]*)\)", re.S)


def render_replaced_cmake(module: ReplacedModule, original_reference: str, dropped_depends: Set[str]) -> str:
    """CMakeLists.txt of the overlay's copy of a module: the original's, with paths
    pointing back at the original directory except for the patched FPP files"""
    text = (module.original / "CMakeLists.txt").read_text()
    text = re.sub(r"(?m)^[ \t]*#.*\n", "", text)  # comments would describe the original
    text = re.sub(r"[ \t]+#[^\n\"]*$", "", text, flags=re.M)
    # The copy exists to be built on the host
    text = re.sub(r"(?m)^[ \t]*restrict_platforms\([^)]*\)[ \t]*\n", "", text)
    for variable in ("${CMAKE_CURRENT_LIST_DIR}", "${CMAKE_CURRENT_SOURCE_DIR}"):
        text = text.replace(variable, "${WSTS_ORIGINAL_DIR}")
    patched = {f.name for f in module.files}
    seen: Set[str] = set()

    def fix_token(match: re.Match) -> str:
        token = match.group(0)
        bare = token.strip('"')
        quote = '"' if token.startswith('"') else ""
        if bare in dropped_depends:
            return "\0"
        prefix = "${WSTS_ORIGINAL_DIR}/"
        relative = bare[len(prefix):] if bare.startswith(prefix) else bare
        if "${" in relative or os.path.isabs(relative) or relative in fpp.CMAKE_CALL_DIRECTIVES:
            return token
        if relative in patched:
            seen.add(relative)
            return f'"${{CMAKE_CURRENT_LIST_DIR}}/{relative}"'
        if not bare.startswith(prefix) and (module.original / relative).exists():
            # A path written relative to the module directory
            return f'{quote or chr(34)}{prefix}{relative}{quote or chr(34)}'
        return token

    def fix_call(match: re.Match) -> str:
        body = re.sub(r'"[^"]*"|[^\s()]+', fix_token, match.group(3))
        # A dependency that was dropped takes its line with it
        body = re.sub(r"\n[ \t]*\0[ \t]*(?=\n)", "", body).replace("\0", "")
        return f"{match.group(1)}{match.group(2)}({body})"

    text = CMAKE_PATH_CALL.sub(fix_call, text)
    missing = patched - seen
    if missing:
        raise WstsError(
            f"{module.original / 'CMakeLists.txt'} does not list {', '.join(sorted(missing))} in a "
            "register_fprime_*() call that fprime-wsts can read, so the patched copy cannot take its place"
        )
    text = re.sub(r"\n[ \t]*\n([ \t]*\n)+", "\n\n", text)
    return "\n".join([
        "# Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.",
        "#",
        f"# Takes the place of {module.relative} in the simulated build: the FPP listed with",
        "# CMAKE_CURRENT_LIST_DIR is a patched copy, everything else is the original's.",
        f'set(WSTS_ORIGINAL_DIR "${{CMAKE_CURRENT_LIST_DIR}}/{original_reference}")',
        "",
        text.strip("\n"),
        "",
    ])


DEFERRED_SETS = """
# Modules of the simulation that override configuration. Their library adds them while it is
# read, which is before the flight project's modules: they are held back and added below.
set(WSTS_DEFERRED_MODULES
{modules}
)"""

DEFERRED_CHECK = """
    if (NOT WSTS_ADDING_DEFERRED)
        foreach (WSTS_MODULE IN LISTS WSTS_DEFERRED_MODULES)
            get_filename_component(WSTS_MODULE "${WSTS_MODULE}" REALPATH)
            if (WSTS_MODULE STREQUAL WSTS_REQUESTED)
                return()
            endif()
        endforeach()
    endif()"""

EXCLUDED_SETS = """
# From `cmake.exclude_subdirectories` in the manifest: modules that a library, the framework or
# another module adds, and that are left out of the simulated build.
set(WSTS_EXCLUDED_MODULES
{modules}
)"""

EXCLUDED_CHECK = """
    foreach (WSTS_MODULE IN LISTS WSTS_EXCLUDED_MODULES)
        get_filename_component(WSTS_MODULE "${WSTS_MODULE}" REALPATH)
        if (WSTS_MODULE STREQUAL WSTS_REQUESTED)
            message(STATUS "[WSTS] ${WSTS_REQUESTED} is left out (cmake.exclude_subdirectories)")
            return()
        endif()
    endforeach()"""

HOST_MODULES = """
# {origin}: modules that restrict_platforms() keeps off a Linux
# host, and that this build adds anyway. F Prime's macro returns from the module's CMakeLists.txt;
# here it does so for every module but these.
set(WSTS_HOST_MODULES
{modules}
)
if (COMMAND _restrict_platforms)
    message(FATAL_ERROR "restrict_platforms() is already overridden: fprime-wsts cannot build restricted modules")
endif()
macro(restrict_platforms)
    get_filename_component(WSTS_RESTRICTED_DIR "${{CMAKE_CURRENT_LIST_DIR}}" REALPATH)
    set(WSTS_RESTRICTED_ALLOWED FALSE)
    foreach (WSTS_MODULE IN LISTS WSTS_HOST_MODULES)
        get_filename_component(WSTS_MODULE "${{WSTS_MODULE}}" REALPATH)
        if (WSTS_MODULE STREQUAL WSTS_RESTRICTED_DIR)
            set(WSTS_RESTRICTED_ALLOWED TRUE)
        endif()
    endforeach()
    if (WSTS_RESTRICTED_ALLOWED)
        message(STATUS "[WSTS] ${{WSTS_RESTRICTED_DIR}} is built on the host ({why})")
    else()
        _restrict_platforms(${{ARGN}})
    endif()
endmacro()"""

STUB_SETS = """
# From `cmake.stub_variants` in the manifest: modules that are read with BUILD_TESTING set, so that
# they take the variant they have for unit tests (a stub in place of code that needs the target's
# SDK). Nothing else of a unit-test build comes with it: no unit-test targets, no sanitizers, no
# coverage flags, and BUILD_UT is not defined.
set(WSTS_STUB_VARIANT_MODULES
{modules}
)"""

STUB_CHECK = """
    # BUILD_TESTING is a variable of this call: the listed module's CMakeLists.txt sees it, a module
    # which that one adds gets the build's own value back, and it is gone when the call returns
    if (DEFINED WSTS_BUILD_TESTING_OUTSIDE)
        set(BUILD_TESTING "${WSTS_BUILD_TESTING_OUTSIDE}")
        set(__FPRIME_NO_UT_GEN__ "${WSTS_NO_UT_GEN_OUTSIDE}")
        set(FPRIME_TESTING_REQUIRED_COMPILE_FLAGS "${WSTS_TESTING_COMPILE_FLAGS_OUTSIDE}")
        set(FPRIME_TESTING_REQUIRED_LINK_FLAGS "${WSTS_TESTING_LINK_FLAGS_OUTSIDE}")
        unset(WSTS_BUILD_TESTING_OUTSIDE)
    endif()
    foreach (WSTS_MODULE IN LISTS WSTS_STUB_VARIANT_MODULES)
        get_filename_component(WSTS_MODULE "${WSTS_MODULE}" REALPATH)
        if (WSTS_MODULE STREQUAL WSTS_REQUESTED)
            set_property(GLOBAL APPEND PROPERTY WSTS_STUB_VARIANTS_READ "${WSTS_REQUESTED}")
            if (NOT BUILD_TESTING)
                message(STATUS "[WSTS] ${WSTS_REQUESTED} is read with BUILD_TESTING set (cmake.stub_variants)")
                set(WSTS_BUILD_TESTING_OUTSIDE "${BUILD_TESTING}")
                set(WSTS_NO_UT_GEN_OUTSIDE "${__FPRIME_NO_UT_GEN__}")
                set(WSTS_TESTING_COMPILE_FLAGS_OUTSIDE "${FPRIME_TESTING_REQUIRED_COMPILE_FLAGS}")
                set(WSTS_TESTING_LINK_FLAGS_OUTSIDE "${FPRIME_TESTING_REQUIRED_LINK_FLAGS}")
                set(BUILD_TESTING ON)
                # register_fprime_ut() returns at once with this set: no unit-test target
                set(__FPRIME_NO_UT_GEN__ ON)
                # What F Prime adds to a module's own target when BUILD_TESTING is set (coverage)
                set(FPRIME_TESTING_REQUIRED_COMPILE_FLAGS "")
                set(FPRIME_TESTING_REQUIRED_LINK_FLAGS "")
            endif()
        endif()
    endforeach()"""

STUB_VERIFY = """
# Every module listed under `cmake.stub_variants` has to have been added by now
get_property(WSTS_STUB_VARIANTS_READ GLOBAL PROPERTY WSTS_STUB_VARIANTS_READ)
foreach (WSTS_MODULE IN LISTS WSTS_STUB_VARIANT_MODULES)
    get_filename_component(WSTS_MODULE "${WSTS_MODULE}" REALPATH)
    if (NOT WSTS_MODULE IN_LIST WSTS_STUB_VARIANTS_READ)
        message(FATAL_ERROR "[WSTS] cmake.stub_variants in the manifest lists ${WSTS_MODULE}, and nothing in this "
                            "build adds that directory with add_fprime_subdirectory(): its stub variant is not "
                            "selected. Remove the entry, or list the directory that is added.")
    endif()
endforeach()"""

# A backstop for what the generator could not read from the flight project's CMake files: it
# leaves a module that another module adds out of its own list, where it can see that.
DUPLICATE_CHECK = """
    # A directory is added once: a module that another module adds itself is not added again
    get_property(WSTS_ADDED GLOBAL PROPERTY WSTS_ADDED_DIRECTORIES)
    if (WSTS_REQUESTED IN_LIST WSTS_ADDED)
        message(STATUS "[WSTS] ${WSTS_REQUESTED} is already part of the build: not added again")
        return()
    endif()
    set_property(GLOBAL APPEND PROPERTY WSTS_ADDED_DIRECTORIES "${WSTS_REQUESTED}")"""

OUTSIDE_SUBDIRECTORY = """
# A library adds a directory of its own with add_subdirectory(). CMake wants to be told where to build one that
# is outside this project, as a library is here
macro(add_subdirectory WSTS_ADDED)
    string(FIND "${WSTS_ADDED}/" "${CMAKE_CURRENT_SOURCE_DIR}/" WSTS_ADDED_AT)
    if (${ARGC} EQUAL 1 AND IS_ABSOLUTE "${WSTS_ADDED}" AND NOT WSTS_ADDED_AT EQUAL 0)
        string(MD5 WSTS_ADDED_NAME "${WSTS_ADDED}")
        _add_subdirectory("${WSTS_ADDED}" "${CMAKE_BINARY_DIR}/wsts-outside/${WSTS_ADDED_NAME}")
    else()
        _add_subdirectory(${ARGV})
    endif()
endmacro()
"""

REDIRECT_TEMPLATE = """
# Modules whose FPP is patched: the copy in this project is built in place of the original.
# The framework and the libraries add their own modules, so the redirection has to be in
# place before they are read.
set(WSTS_REPLACED_MODULES
{originals}
)
set(WSTS_REPLACEMENTS
{copies}
){deferred_sets}{excluded_sets}{stub_sets}
if (COMMAND _add_fprime_subdirectory)
    message(FATAL_ERROR "add_fprime_subdirectory() is already overridden: fprime-wsts cannot redirect modules")
endif()
function(add_fprime_subdirectory FP_SOURCE_DIR)
    # F Prime clears the variables that module lists are set in (old style) from the scope of the module
    # that adds a directory, with PARENT_SCOPE. This function is one scope more, so it clears them there too
    foreach (WSTS_VARIABLE IN ITEMS SOURCE_FILES MOD_DEPS UT_SOURCE_FILES UT_MOD_DEPS EXECUTABLE_NAME)
        set(${{WSTS_VARIABLE}} PARENT_SCOPE)
    endforeach()
    get_filename_component(WSTS_REQUESTED "${{FP_SOURCE_DIR}}" REALPATH){deferred_check}{excluded_check}{duplicate_check}{stub_check}
    get_filename_component(WSTS_HERE "${{CMAKE_CURRENT_SOURCE_DIR}}" REALPATH)
    set(WSTS_SOURCE "")
    set(WSTS_INDEX 0)
    foreach (WSTS_MODULE IN LISTS WSTS_REPLACED_MODULES)
        list(GET WSTS_REPLACEMENTS ${{WSTS_INDEX}} WSTS_REPLACEMENT)
        get_filename_component(WSTS_MODULE "${{WSTS_MODULE}}" REALPATH)
        get_filename_component(WSTS_REPLACEMENT "${{WSTS_REPLACEMENT}}" REALPATH)
        if (WSTS_MODULE STREQUAL WSTS_REQUESTED)
            set(WSTS_SOURCE "${{WSTS_REPLACEMENT}}")
        elseif (WSTS_REPLACEMENT STREQUAL WSTS_HERE)
            # A module the original adds from below itself, now added from the copy
            set(WSTS_SOURCE "${{WSTS_REQUESTED}}")
        endif()
        math(EXPR WSTS_INDEX "${{WSTS_INDEX}} + 1")
    endforeach()
    if (WSTS_SOURCE STREQUAL "")
        _add_fprime_subdirectory(${{ARGV}})
        return()
    endif()
    # Same module name and same place in the build cache as in the flight build
    get_module_name("${{WSTS_REQUESTED}}")
    set(FPRIME_CURRENT_MODULE "${{MODULE_NAME}}")
    get_nearest_build_root("${{WSTS_REQUESTED}}")
    file(RELATIVE_PATH WSTS_BINARY_DIR "${{FPRIME_CLOSEST_BUILD_ROOT}}" "${{WSTS_REQUESTED}}")
    get_filename_component(WSTS_FRAMEWORK "${{FPRIME_FRAMEWORK_PATH}}" REALPATH)
    if (FPRIME_CLOSEST_BUILD_ROOT STREQUAL WSTS_FRAMEWORK)
        set(WSTS_BINARY_DIR "F-Prime/${{WSTS_BINARY_DIR}}")
    endif()
    if (NOT WSTS_SOURCE STREQUAL WSTS_REQUESTED)
        message(STATUS "[WSTS] ${{MODULE_NAME}} is built from ${{WSTS_SOURCE}}")
    endif()
    fprime_util_metadata_add_subdirectory("${{WSTS_SOURCE}}" "${{CMAKE_BINARY_DIR}}/${{WSTS_BINARY_DIR}}")
    add_subdirectory("${{WSTS_SOURCE}}" "${{CMAKE_BINARY_DIR}}/${{WSTS_BINARY_DIR}}")
endfunction()
fprime_setup_included_code()
"""


# ----------------------------------------------------------------------
# Emission
# ----------------------------------------------------------------------


def _cpp_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def _cpp_instance(name: str) -> str:
    return "::" + name.replace(".", "::")


def _rel(path: Path, start: Path) -> str:
    return Path(os.path.relpath(path, start)).as_posix()


FPP_INCLUDE = re.compile(r'^(\s*include\s+)"([^"]+)"', re.M)


def reroute_includes(text: str, original_dir: Path, new_dir: Path) -> str:
    """The text of an FPP file copied from `original_dir` to `new_dir`: an include of a file that is
    not copied with it (the topology's neighbours are) reaches the original from the new place"""
    def reroute(match: re.Match) -> str:
        target = (original_dir / match.group(2)).resolve()
        if not target.is_file() or original_dir in target.parents:
            return match.group(0)
        return f'{match.group(1)}"{_rel(target, new_dir)}"'
    return FPP_INCLUDE.sub(reroute, text)


def render_instances(plan: Plan, manifest: Manifest) -> str:
    module = plan.topology.module
    indent = "  " if module else ""
    lines = ["# Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.", ""]
    if module:
        lines.append(f"module {module} {{")
        lines.append("")
    lines += [
        f"{indent}@ Anchor for generated simulation set-up code",
        f"{indent}instance {SETUP_INSTANCE}: {SETUP_COMPONENT} base id {plan.setup_base_id:#010x} {{",
        f'{indent}  phase Fpp.ToCpp.Phases.configComponents """',
        f"{indent}  WstsGenerated::setup();",
        f'{indent}  """',
        # The ground relay stops before the tasks do: ground input applied while they wind down would
        # wait for work no task is left to finish
        *([f'{indent}  phase Fpp.ToCpp.Phases.stopTasks """',
           f"{indent}  WstsGenerated::stopTasks();",
           f'{indent}  """'] if plan.ground_relay else []),
        f'{indent}  phase Fpp.ToCpp.Phases.tearDownComponents """',
        f"{indent}  WstsGenerated::teardown();",
        f'{indent}  """',
        f"{indent}}}",
        "",
    ]
    if manifest.control_enabled:
        lines += [
            f"{indent}@ WSTS commands, events and telemetry",
            f"{indent}instance {CONTROL_INSTANCE}: {CONTROL_COMPONENT} base id {plan.control_base_id:#010x} \\",
            f"{indent}  queue size 30 \\",
            f"{indent}  stack size 64 * 1024 \\",
            f"{indent}  priority 20",
            "",
        ]
    if plan.sim_channels:
        lines += [
            f"{indent}@ The simulation's own telemetry: bus traffic, timing, links",
            f"{indent}instance {sim_tlm.INSTANCE}: {sim_tlm.COMPONENT} base id {plan.sim_tlm_base_id:#010x}",
            "",
        ]
    if plan.model_control:
        lines += [
            f"{indent}@ Commands of the device models, which name them by an enumeration",
            f"{indent}instance {model_cmd.INSTANCE}: {model_cmd.COMPONENT} base id {plan.model_control_base_id:#010x}",
            "",
        ]
    if plan.endpoint_control:
        lines += [
            f"{indent}@ The simulation's commands that name a bus endpoint, by an enumeration",
            f"{indent}instance {endpoint_cmd.INSTANCE}: {endpoint_cmd.COMPONENT} base id {plan.endpoint_control_base_id:#010x}",
            "",
        ]
    for item in plan.forwards:
        lines += [
            f"{indent}@ Commands for the simulation of element {item.forward.element}, through its bridge",
            f"{indent}instance {item.instance}: {item.component} base id {item.base_id:#010x}",
            "",
        ]
    if plan.model_channels:
        lines += [
            f"{indent}@ The registers of the device models, as telemetry",
            f"{indent}instance {model_tlm.INSTANCE}: {model_tlm.COMPONENT} base id {plan.model_tlm_base_id:#010x}",
            "",
        ]
    if module:
        lines.append("}")
    return "\n".join(lines) + "\n"


def alias_declaration(sub: PlannedSubstitution) -> str:
    """The C++ that gives the surrogate the flight component's class name. The one place
    this text comes from: WstsCompat.hpp and the stand-in headers both use it."""
    namespace, _, cls = sub.original.name.rpartition(".")
    alias = f"using {cls} = {sub.catalog.cpp_name};"
    return f"namespace {namespace.replace('.', '::')} {{ {alias} }}" if namespace else alias


#: Where the overlay keeps headers that stand in for those of replaced flight drivers. It is
#: the first include directory of the simulated build.
STANDIN_DIR = "wsts-include"
#: Include directory of each operating system shim (`shims` in the manifest)
SHIM_INCLUDE = {name: TOOLKIT_ROOT / directory / "include" for name, directory in SHIMS.items()}
#: What each API is called in the generated files (and its module: Wsts_<name>), and some of its headers
SHIM_NAMES = {name: directory.rsplit("/", 1)[-1] for name, directory in SHIMS.items()}
SHIM_EXAMPLES = {"cortex-m": "wfi, cpsid, dsb", "vxworks": "vxWorks.h, taskLib.h", "zephyr": "zephyr/kernel.h, zephyr/device.h"}
#: Defined for a flight driver's own module where that module is still part of the build
FLIGHT_DRIVER_MACRO = "WSTS_FLIGHT_DRIVER_BUILD"


def driver_header_names(component: fpp.Component) -> List[str]:
    """File names of the hand-written headers that declare a component's class: `<Name>.hpp`
    by convention, and any other header next to the FPP file that includes
    `<Name>ComponentAc.hpp` (`<Name>ComponentImpl.hpp` in older code)"""
    cls = component.name.rpartition(".")[2]
    directory = component.file.parent
    autocoded = re.compile(r'#\s*include\s*[<"][^">\n]*\b' + re.escape(cls) + r'ComponentAc\.hpp[">]')
    names = [f"{cls}.hpp"] if (directory / f"{cls}.hpp").is_file() else []
    for header in sorted(directory.iterdir()) if directory.is_dir() else []:
        if header.suffix in (".hpp", ".h", ".hh") and header.name not in names and header.is_file() \
                and autocoded.search(header.read_text(errors="replace")):
            names.append(header.name)
    return names or [f"{cls}.hpp"]


def _guard(text: str) -> str:
    return re.sub(r"\W", "_", text).upper()


def render_driver_header(include_path: str, sub: PlannedSubstitution, surrogate_header: str) -> str:
    """A header at a replaced flight driver's include path: flight code that includes the
    driver's header gets the surrogate under the driver's name"""
    lines = [
        "// Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.",
        "//",
        f"// Stands in for the header of {sub.original.name}, which {sub.surrogate.name} replaces in the",
        "// simulated build. Flight code that includes the driver's header compiles against the",
        "// surrogate under the driver's name.",
        f"#ifndef WSTS_STANDIN_{_guard(include_path)}",
        f"#define WSTS_STANDIN_{_guard(include_path)}",
        f"#ifdef {FLIGHT_DRIVER_MACRO}",
        "// The flight driver's own module, where it is still built: the real header",
        f"#include_next <{include_path}>",
        "#else",
        "",
        f"#include <{surrogate_header}>",
        "",
        alias_declaration(sub),
    ]
    if sub.catalog.compat:
        # WstsCompat.hpp declares the same for the topology module, where it is included first
        macro = f"WSTS_COMPAT_{_guard(sub.catalog.name)}"
        lines += [
            "",
            f"#if !defined(WSTS_GENERATED_COMPAT_HPP) && !defined({macro})",
            f"#define {macro}",
            sub.catalog.compat.rstrip(),
            "#endif",
        ]
    lines += ["", f"#endif  // {FLIGHT_DRIVER_MACRO}", "#endif"]
    return "\n".join(lines) + "\n"


def render_driver_autocoded_header(include_path: str, sub: PlannedSubstitution, standin: str) -> str:
    """The same for `<Name>ComponentAc.hpp`, which the build no longer generates"""
    return "\n".join([
        "// Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.",
        "//",
        f"// {sub.original.name} is replaced by {sub.surrogate.name}: its autocoded header is not generated in",
        f"// the simulated build. The class name {sub.original.name.rpartition('.')[2]} resolves to the surrogate; the autocoded base class",
        "// has no counterpart under the flight name.",
        f"#ifndef WSTS_STANDIN_{_guard(include_path)}",
        f"#define WSTS_STANDIN_{_guard(include_path)}",
        f"#ifdef {FLIGHT_DRIVER_MACRO}",
        f"#include_next <{include_path}>",
        "#else",
        f"#include <{standin}>",
        "#endif",
        "#endif",
    ]) + "\n"


def render_compat(plan: Plan, model: fpp.Model, manifest: Manifest, header_of) -> str:
    # An instance that is not substituted keeps its real class, so no alias may shadow it
    kept_components = {
        model.instances[name].component
        for name in plan.topology.instances
        if name not in {s.instance.name for s in plan.substitutions}
    }
    lines = [
        "// Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.",
        "//",
        "// Force-included into the topology module. It lets topology code written against the",
        "// flight drivers compile against their surrogates, and declares the generated set-up",
        "// entry points used by the topology phase code.",
        "#ifndef WSTS_GENERATED_COMPAT_HPP",
        "#define WSTS_GENERATED_COMPAT_HPP",
        "#ifdef __cplusplus",
        "",
    ]
    headers = sorted({header_of(sub.surrogate) for sub in plan.substitutions})
    lines += [f"#include <{header}>" for header in headers]
    if manifest.simulators.headers:
        lines += ["", "// For the phase code of the simulator instances (`simulators.headers` in the manifest)"]
        lines += [f"#include <{header}>" for header in manifest.simulators.headers]
    lines.append("")
    aliased: Set[str] = set()
    for sub in plan.substitutions:
        original = sub.original.name
        if original in aliased:
            continue
        aliased.add(original)
        if original in kept_components:
            lines.append(f"// {original}: no alias, another instance still uses the flight component")
            continue
        lines.append(alias_declaration(sub))
    lines.append("")
    seen_compat: Set[str] = set()
    for sub in plan.substitutions:
        if sub.catalog.compat and sub.catalog.name not in seen_compat:
            seen_compat.add(sub.catalog.name)
            lines.append(sub.catalog.compat.rstrip())
            lines.append("")
    lines += [
        "namespace WstsGenerated {",
        "//! Bind surrogates to bus endpoints, attach models and start the WSTS runtime",
        "void setup();",
        *(["//! Before the flight tasks are stopped", "void stopTasks();"] if plan.ground_relay else []),
        "void teardown();",
        "}  // namespace WstsGenerated",
        "",
        "#endif  // __cplusplus",
        "#endif",
    ]
    return "\n".join(lines) + "\n"


ATTACH = {
    "bytestream": "Wsts::Bus::get().attachByteStream({endpoint}, &{var});",
    "i2c": "Wsts::Bus::get().attachI2c({endpoint}, {address}, &{var});",
    "spi": "Wsts::Bus::get().attachSpi({endpoint}, &{var});",
    "gpio": "Wsts::Bus::get().attachGpio({endpoint}, &{var});",
    "register": "Wsts::Bus::get().attachRegister({endpoint}, &{var});",
    "packet": "Wsts::Bus::get().attachPacket({endpoint}, {address}, &{var});",
}


def lowest_priority_first(plan: Plan, manifest: Manifest) -> bool:
    """Whether 0 is the most urgent task priority on the target: what the manifest says, or that the deployment uses
    fprime-vxworks or fprime-zephyr components, or either kernel itself (`shims`). Not the project's toolchain: a project may build its
    computers with several"""
    if manifest.highest_priority:
        return manifest.highest_priority == "low"
    components = [sub.instance.component for sub in plan.substitutions]
    return bool(manifest.shims) or any(name.startswith(("VxWorks", "Zephyr.")) for name in components)


def render_setup(plan: Plan, manifest: Manifest, topology_header: str) -> str:
    lines = [
        "// Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.",
        "#include <cstdio>",
        "",
        "#include <Wsts/Core/Bus.hpp>",
        "#include <Wsts/Core/Control.hpp>",
        "#include <Wsts/Core/Runtime.hpp>",
    ]
    for header in sorted({link.header for link in plan.links}):
        lines.append(f"#include <{header}>")
    if plan.ground_relay:
        lines.append("#include <Wsts/Core/GroundRelay.hpp>")
    if plan.supplies:
        lines.append("#include <Wsts/Core/Power.hpp>")
    for header in sorted({m.header for m in manifest.models}):
        lines.append(f"#include <{header}>")
    if manifest.setup:
        lines.append("// From `setup.headers` in the manifest")
        lines += [f"#include <{header}>" for header in manifest.setup.headers]
    lines += [f"#include <{topology_header}>", "", "namespace {", ""]
    for spec in manifest.models:
        lines.append(f"{spec.cls} model_{_identifier(spec.name)};")
    for link in plan.links:
        lines.append(f"{link.model} link_{_identifier(link.end.link)};")
    if plan.ground_relay:
        lines.append("Wsts::GroundRelay wsts_groundRelay;")
    lines += [
        "",
        "void configure(const char* model, bool accepted, const char* key) {",
        "    if (!accepted) {",
        '        std::fprintf(stderr, "[WSTS] model %s rejected parameter %s\\n", model, key);',
        "    }",
        "}",
        "",
        "}  // namespace",
        "",
        "namespace WstsGenerated {",
        "",
        "void setup() {",
        "    // Surrogates: one bus endpoint each",
    ]
    for sub in plan.substitutions:
        if not sub.bind:
            lines.append(f"    // {_cpp_instance(sub.instance.name)}: {sub.surrogate.name} does not use the bus")
            continue
        lines.append(
            f"    {_cpp_instance(sub.instance.name)}.wstsBind({_cpp_string(sub.endpoint)}, {_cpp_string(sub.options)});"
        )
    if plan.sim.devices:
        lines += ["", "    // Simulator components: each adapter is the device on its endpoint"]
    for device in plan.sim.devices:
        lines.append(
            f"    {_cpp_instance(device.instance)}.wstsServe({_cpp_string(device.endpoint)}, {_cpp_string(device.spec.options)});"
        )
    if plan.sim.clocks:
        lines += ["", "    // Cycle sources of the simulation: they follow the simulation's ticks from the first one on"]
    for clock in plan.sim.clocks:
        lines.append(f"    {_cpp_instance(clock.instance)}.wstsClock({clock.hz!r}, {_cpp_string(clock.spec.options)});")
    if manifest.models:
        lines += ["", "    // Device models"]
    for spec in manifest.models:
        var = f"model_{_identifier(spec.name)}"
        name = _cpp_string(spec.name)
        # Every model is told where it lives; models that do not care ignore it
        lines.append(f"    (void)Wsts::configureModel(&{var}, \"endpoint\", {_cpp_string(spec.endpoint)});")
        for key, value in spec.params.items():
            lines.append(
                f"    configure({name}, Wsts::configureModel(&{var}, {_cpp_string(key)}, {_cpp_string(value)}), {_cpp_string(key)});"
            )
        if spec.kind in ATTACH:
            any_address = "Wsts::PACKET_ANY_ADDRESS" if spec.kind == "packet" else "Wsts::I2C_ANY_ADDRESS"
            address = any_address if spec.address == I2C_ANY_ADDRESS else f"{spec.address:#x}"
            lines.append("    " + ATTACH[spec.kind].format(endpoint=_cpp_string(spec.endpoint), address=address, var=var))
        lines.append(f"    Wsts::registerModel({name}, &{var});")
    if plan.links:
        lines += ["", "    // Links to the other elements of the system"]
    for link in plan.links:
        var = f"link_{_identifier(link.end.link)}"
        name = _cpp_string(f"link {link.end.link}")
        branches = (("branches", ",".join(link.end.branches)),) if link.master else ()
        timing = tuple((key, str(value)) for key, value in link.end.timing.items() if key != "collisions")
        line = (("line", link.end.line),) if link.end.line else ()
        merging = ()
        if link.end.merge_messages is not None:
            # A read of the flight driver's is at most what its surrogate hands on at once
            chunk = next((found.group(1) for sub in plan.substitutions if sub.endpoint == link.endpoint
                          and (found := re.search(r"chunk=(\w+)", sub.options or ""))), None)
            merging = (*((("read_size", chunk),) if chunk else ()),
                       ("merge_messages", str(link.end.merge_messages).lower()))
        for key, value in (("endpoint", link.endpoint), ("link", link.end.link), ("role", link.end.role), *branches,
                           *timing, *line, *merging):
            lines.append(
                f"    configure({name}, Wsts::configureModel(&{var}, {_cpp_string(key)}, {_cpp_string(value)}), {_cpp_string(key)});"
            )
        attach = "attachGpio" if link.kind == "gpio" else "attachByteStream"
        lines.append(f"    Wsts::Bus::get().{attach}({_cpp_string(link.endpoint)}, &{var});")
        if link.end.timing or merging:
            # model_set changes its timing, and whether it merges messages, during a run
            lines.append(f"    Wsts::registerModel({_cpp_string(link.model_name)}, &{var});")
    if plan.ground_relay:
        endpoint = _cpp_string(plan.ground_relay.endpoint)
        lines += [
            "",
            f"    // The ground link ({plan.ground_relay.flight_side}), carried to the ground system over TCP "
            "(WSTS_GROUND_ADDRESS)",
            *([f"    configure({_cpp_string(plan.ground_relay.model)}, Wsts::configureModel("
               f"&model_{_identifier(plan.ground_relay.model)}, \"{GROUND_ENDPOINT_PARAM}\", {endpoint}), "
               f"\"{GROUND_ENDPOINT_PARAM}\");"] if plan.ground_relay.model else []),
            f"    configure(\"ground relay\", Wsts::configureModel(&wsts_groundRelay, \"endpoint\", {endpoint}), \"endpoint\");",
            *([f"    configure(\"ground relay\", Wsts::configureModel(&wsts_groundRelay, \"backlog\", "
               f"\"{manifest.ground_relay_backlog}\"), \"backlog\");"] if manifest.ground_relay_backlog is not None else []),
            # The link: rates and passes in simulated time
            *[f"    configure(\"ground relay\", Wsts::configureModel(&wsts_groundRelay, {_cpp_string(key)}, "
              f"{_cpp_string(value)}), {_cpp_string(key)});" for key, value in manifest.ground_relay_link.items()],
            f"    Wsts::Bus::get().attachByteStream({endpoint}, &wsts_groundRelay);",
            f"    Wsts::registerModel({_cpp_string(GROUND_RELAY_MODEL)}, &wsts_groundRelay);",
        ]
    lines.append("")
    if manifest.setup:
        lines += [
            "    // From `setup` in the manifest: the surrogates are bound and the models attached; the runtime",
            "    // (bridge, recorder, scenario, tick) has not started",
            "    {",
            *[("        " + line).rstrip() for line in manifest.setup.code.strip("\n").split("\n")],
            "    }",
            "",
        ]
    if manifest.control_enabled:
        control = _cpp_instance((plan.topology.module + "." if plan.topology.module else "") + CONTROL_INSTANCE)
        lines.append(f'    {control}.wstsBind("", "");')
    if plan.sim_channels:
        lines += sim_tlm.setup_lines(
            _cpp_instance((plan.topology.module + "." if plan.topology.module else "") + sim_tlm.INSTANCE))
    lines += forwarding.setup_lines(
        plan.forwards, lambda instance: _cpp_instance((plan.topology.module + "." if plan.topology.module else "") + instance))
    lines += model_tlm.setup_lines(
        plan.model_channels, _cpp_instance((plan.topology.module + "." if plan.topology.module else "") + model_tlm.INSTANCE),
        lambda name: f"model_{_identifier(name)}")
    lines += power.setup_lines(plan.supplies, _cpp_string, _cpp_instance)
    simulation_tasks = [added.name for added in plan.sim.added if added.instance.has_queue]
    if manifest.control_enabled:
        simulation_tasks.append((plan.topology.module + "." if plan.topology.module else "") + CONTROL_INSTANCE)
    if simulation_tasks or lowest_priority_first(plan, manifest):
        lines += ["", "    // Tasks of the simulation: a slowed task of flight software does not hold them up"]
    lines += [f"    Wsts::Control::get().addSimulationTask({_cpp_string(name)});" for name in simulation_tasks]
    if lowest_priority_first(plan, manifest):
        lines.append("    Wsts::Control::get().setLowestPriorityFirst(true);  // of flight software's tasks, as on VxWorks")
    lines += [
        "    Wsts::RuntimeConfig config;",
        f"    config.bridge = {_cpp_string(manifest.bridge)};",
        f"    config.internalTickHz = {manifest.tick_hz};",
        *([f"    config.epoch = {manifest.time_epoch}ull;  // time.epoch in the manifest"]
          if manifest.time_epoch else []),
        *(["    config.stepped = true;  // time.mode in the manifest; WSTS_STEPPED=0 runs it in real time"]
          if manifest.time_mode == "stepped" else []),
        *([f"    config.hungTask = {_cpp_string(manifest.hung_task)};  // time.hung_task in the manifest"]
          if manifest.hung_task else []),
        "    Wsts::Runtime::start(config);",
        *[f"    link_{_identifier(link.end.link)}.start();" for link in plan.links],
        # Once the runtime is up: what the ground uplinks is an action, recorded and journaled
        *(["    wsts_groundRelay.start();"] if plan.ground_relay else []),
        "}",
        "",
        # What the ground sends from here on is applied without waiting for tasks that are going: an uplink under
        # way when they are told to exit would otherwise wait for them up to the step limit
        *(["void stopTasks() {", "    Wsts::Control::get().beginStop();", "    wsts_groundRelay.stop();", "}", ""]
          if plan.ground_relay else []),
        "void teardown() {",
        *(["    wsts_groundRelay.stop();"] if plan.ground_relay else []),
        *[f"    link_{_identifier(link.end.link)}.stop();" for link in plan.links],
        "    Wsts::Runtime::stop();",
        "}",
        "",
        "}  // namespace WstsGenerated",
    ]
    return "\n".join(lines) + "\n"


def _identifier(name: str) -> str:
    return re.sub(r"\W", "_", name)


MAIN_TEMPLATE = """// Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.
//
// Linux entry point for a deployment whose flight entry point is called by an RTOS
// start-up script rather than by main().
#include <getopt.h>
#include <signal.h>
#include <unistd.h>
#include <cstdio>
#include <cstdlib>

#include <Os/Os.hpp>

{declarations}

namespace {{
volatile sig_atomic_t s_stop = 0;
void onSignal(int) {{
    s_stop = 1;
}}
}}  // namespace

int main(int argc, char* argv[]) {{
    const char* hostname = nullptr;
    int port = 0;
    int option = 0;
    while ((option = getopt(argc, argv, "ha:p:")) != -1) {{
        switch (option) {{
            case 'a':
                hostname = optarg;
                break;
            case 'p':
                port = std::atoi(optarg);
                break;
            default:
                std::printf("Usage: %s [-a hostname] [-p port]\\n", argv[0]);
                return (option == 'h') ? 0 : 1;
        }}
    }}
    (void)hostname;
    (void)port;
    Os::init();
    signal(SIGINT, onSignal);
    signal(SIGTERM, onSignal);

    {start};
    while (!s_stop) {{
        (void)usleep(100000);
    }}
{stop}
    return 0;
}}
"""


# ----------------------------------------------------------------------
# Report
# ----------------------------------------------------------------------


def build_report(plan: Plan, model: fpp.Model, manifest: Manifest, libraries: Dict[str, List[str]],
                 modules: List[str], settings: fpp.ProjectSettings, reused: Dict[str, List[str]]) -> dict:
    substitutions = []
    removed = {"commands": [], "events": [], "channels": [], "params": []}
    for sub in plan.substitutions:
        lost = {
            kind: sorted(set(getattr(sub.original, kind)) - set(getattr(sub.surrogate, kind)))
            for kind in ("commands", "events", "channels", "params")
        }
        for kind, names in lost.items():
            removed[kind] += [f"{sub.instance.name}.{n}" for n in names]
        substitutions.append({
            "instance": sub.instance.name,
            "flight_component": sub.original.name,
            "surrogate": sub.surrogate.name,
            "seam": "S1 topology",
            "chosen_by": sub.reason,
            "endpoint": sub.endpoint if sub.bind else None,
            # What the endpoint carries (bytestream, i2c, spi, gpio, register; other for a
            # tick source), so that a reader of the report knows what an endpoint left without
            # a model gives flight software
            "endpoint_kind": substitution_endpoint_kind(sub) if sub.bind else None,
            "options": sub.options,
            "base_id": sub.instance.base_id,
            "dictionary_items_removed": lost,
            # Only when used, so that reports of deployments without them are unchanged
            **({"ports": sub.port_map} if sub.port_map else {}),
            **({"attributes": sub.attributes} if sub.attributes else {}),
        })
    register_blocks = []
    for sub in plan.substitutions:
        if not sub.is_register_endpoint:
            continue
        flight_name = {surrogate_port: flight_port for flight_port, surrogate_port in sub.port_map.items() if surrogate_port}
        interrupt_ports = {flight_name.get(port, port) for port, role in sub.register_roles.items() if role == "interrupt"}
        access_ports = {flight_name.get(port, port) for port, role in sub.register_roles.items() if role != "interrupt"}
        if not sub.register_roles:
            # Ports of the surrogate's own shape: every input port is an access
            access_ports = {flight_name.get(port.name, port.name) for port in sub.surrogate.ports.values() if port.is_input}
        item = plan.adapted.get(sub.original.name)
        register_blocks.append({
            "instance": sub.instance.name,
            "endpoint": sub.endpoint,
            "flight_component": sub.original.name,
            "surrogate": sub.surrogate.name,
            "written_for_the_component": bool(item and item.name == sub.surrogate.name),
            "ports": dict(sorted(sub.register_roles.items())),
            "ports_without_a_role": sorted(item.unmatched) if item and item.name == sub.surrogate.name else [],
            "drivers": sorted({
                c.from_instance for c in plan.topology.connections
                if c.to_instance == sub.instance.name and c.to_port in access_ports}),
            "interrupt_to": sorted({
                f"{c.to_instance}.{c.to_port}" for c in plan.topology.connections
                if c.from_instance == sub.instance.name and c.from_port in interrupt_ports}),
            "model": next((m.name for m in manifest.models if m.kind == "register" and m.endpoint == sub.endpoint), None),
        })
    added = {"commands": [], "events": [], "channels": []}
    if manifest.control_enabled and CONTROL_COMPONENT in model.components:
        control = model.components[CONTROL_COMPONENT]
        prefix = (plan.topology.module + "." if plan.topology.module else "") + CONTROL_INSTANCE
        for kind in added:
            added[kind] = [f"{prefix}.{n}" for n in getattr(control, kind)]
    if plan.model_channels:
        prefix = (plan.topology.module + "." if plan.topology.module else "") + model_tlm.INSTANCE
        added["channels"] += [f"{prefix}.{c.name}" for c in plan.model_channels]
    if plan.sim_channels:
        prefix = (plan.topology.module + "." if plan.topology.module else "") + sim_tlm.INSTANCE
        added["channels"] += [f"{prefix}.{name}" for name in plan.sim_channels.channel_names()]
    if plan.model_control:
        added["commands"].append((plan.topology.module + "." if plan.topology.module else "") + model_cmd.INSTANCE
                                 + ".MODEL_SET")
    if plan.endpoint_control:
        prefix = (plan.topology.module + "." if plan.topology.module else "") + endpoint_cmd.INSTANCE
        added["commands"] += [f"{prefix}.{command[0]}" for command in plan.endpoint_control.commands()]
    for item in plan.forwards:
        prefix = (plan.topology.module + "." if plan.topology.module else "") + item.instance
        added["commands"] += [f"{prefix}.{command[0]}" for command in item.commands()]
        added["events"] += [f"{prefix}.Applied", f"{prefix}.Failed"]
        added["channels"] += [f"{prefix}.{name}" for name in item.channel_names()]
    identical = not any(removed.values()) and not any(added.values()) and not plan.sim.added
    time_source = None
    if plan.topology.time_source:
        name = plan.topology.time_source
        sub = next((sub for sub in plan.substitutions if sub.instance.name == name), None)
        time_source = {"instance": name, "flight_component": sub.original.name if sub else
                       model.instances[name].component if name in model.instances else None,
                       "given_by": sub.surrogate.name if sub else None}
    simulator_report = {}
    if plan.sim:
        sim = plan.sim
        from_simulators = {"commands": [], "events": [], "channels": [], "params": []}
        instances = []
        for item in sim.added:
            component = model.components.get(item.component)
            own = {kind: [f"{item.name}.{n}" for n in getattr(component, kind)] if component else [] for kind in from_simulators}
            for kind, names in own.items():
                from_simulators[kind] += names
            span = sims.id_range(item.instance)
            instances.append({
                "instance": item.name, "component": item.component, "kind": component.kind if component else None,
                "base_id": item.instance.base_id, "last_id": span[1] if span else None,
                "from": item.source, "defined_in": item.instance.file.name,
                "pinged": False if item.name in sim.unpinged else None,
                "dictionary_items": own,
            })
        scheduling = [
            {"instance": c.to_instance, "port": c.to_port,
             "driven_by": f"{c.from_instance}.{c.from_port}" + (f"[{c.from_index}]" if c.from_index is not None else "")}
            for c in sim.connections if c.port_type in sims.SCHEDULING_PORTS and c.to_instance in sim.names
        ]
        simulator_report = {"simulators": {
            "instances": instances,
            "devices": [{"instance": d.instance, "component": d.component, "endpoint": d.endpoint, "kind": d.kind}
                        for d in sim.devices],
            "connections": [{"connection": c.fpp(), "port_type": c.port_type, "port_number_chosen": c.assigned}
                            for c in sim.connections],
            "scheduling": scheduling,
            **({"clocks": [{"instance": c.instance, "hz": c.hz, "drives": c.drives} for c in sim.clocks]}
               if sim.clocks else {}),
            "health": {
                "flight_targets_listed": sim.health_targets if sim.health_pattern else None,
                "not_pinged": sim.unpinged,
            },
            "dictionary_items_added": from_simulators,
        }}
    system = {}
    if manifest.system:
        # Only for an element of a system, so that single-deployment reports are unchanged
        system = {
            "system": {
                "name": manifest.system,
                "element": manifest.element,
                "ids": list(manifest.id_window) if manifest.id_window else None,
            },
            "links": [
                {"link": link.end.link, "instance": link.instance, "endpoint": link.endpoint,
                 "role": link.end.role, "peer": link.end.peer,
                 # Only for a bus, so that reports of other links are unchanged
                 **({"kind": "bus"} if link.kind == "bus" else {}),
                 **({"branches": link.registered} if link.master else {}),
                 **({"timing": link.end.timing} if link.end.timing else {}),
                 **({"merge_messages": link.end.merge_messages} if link.end.merge_messages is not None else {})}
                for link in plan.links
            ],
        }
    return {
        **system,
        **simulator_report,
        # Only when there is one, so that reports of deployments without them are unchanged
        **({"register_blocks": register_blocks} if register_blocks else {}),
        **({"setup": {"headers": manifest.setup.headers, "lines": len(manifest.setup.code.strip().split("\n"))}}
           if manifest.setup else {}),
        "generator": "fprime-wsts",
        "topology": plan.topology.name,
        "flight_toolchain": settings.default_toolchain,
        "sim_toolchain": "native (Linux)",
        "time": {"mode": manifest.time_mode, **({"epoch": manifest.time_epoch} if manifest.time_epoch else {}),
                 **({"journal": True} if manifest.time_journal else {}),
                 **({"highest_priority": "low"} if lowest_priority_first(plan, manifest) else {}),
                 **({"hung_task": manifest.hung_task} if manifest.hung_task else {}),
                 "tick_source": next(
            (s.instance.name for s in plan.substitutions if s.surrogate.name in TICK_SURROGATES), "internal ticker"),
                 **({"time_source": time_source} if time_source else {})},
        # Only what the manifest gives, so that reports of other deployments are unchanged
        **({"reboot": manifest.reboot} if manifest.reboot else {}),
        **({"power": power.report(plan.supplies)} if plan.supplies else {}),
        **({"memory": {**manifest.memory, "driver_calls": memory.driver_calls(
            [(sub.instance.name, sub.original.name) for sub in plan.substitutions], plan.topology.connections,
            lambda name: model.instances[name].component if name in model.instances else None)}} if manifest.memory else {}),
        **({"cpu": manifest.cpu} if manifest.cpu else {}),
        "substitutions": substitutions,
        "kept_hardware_instances": plan.kept_hardware,
        # Only when there is one, so that reports of other deployments are unchanged: the flight
        # side listens, so the GDS has to connect to it (`fprime-wsts run`)
        **({"ground_link": {"instance": plan.ground_servers[0], "component": "Drv.TcpServer"}}
           if plan.ground_servers else {}),
        # Only when there is one: the GDS listens, and the relay connects to it (`fprime-wsts run` tells it where)
        **({"ground_relay": {"endpoint": plan.ground_relay.endpoint,
                             **({"model": plan.ground_relay.model} if plan.ground_relay.model else
                                {"instance": plan.ground_relay.instance})}}
           if plan.ground_relay else {}),
        "models": [
            {"name": m.name, "class": m.cls, "endpoint": m.endpoint, "kind": m.kind,
             "address": "any" if m.address == I2C_ANY_ADDRESS else m.address,
             # Only when there are some, so that reports of other deployments are unchanged
             **({"channels": [{"channel": c.name, "type": c.type, "register": c.register}
                              for c in plan.model_channels if c.model == m.name]}
                if any(c.model == m.name for c in plan.model_channels) else {}),
             **({"reset": "starts afresh"} if boots.saves(m.cls, _model_header(manifest, m.header)) is False else {})}
            for m in manifest.models
        ],
        "control": {
            "enabled": manifest.control_enabled,
            "setup_base_id": plan.setup_base_id,
            "control_base_id": plan.control_base_id if manifest.control_enabled else None,
            # MODEL_SET naming the models by an enumeration (model_cmd.py), when there is one
            **({"model_commands": model_cmd.report(plan.model_control, plan.model_control_base_id)}
               if plan.model_control else {}),
            # The commands that name an endpoint by an enumeration (endpoint_cmd.py)
            **({"endpoint_commands": endpoint_cmd.report(plan.endpoint_control, plan.endpoint_control_base_id)}
               if plan.endpoint_control else {}),
            # The ground element of a system: commands for the elements the GDS does not reach (forward.py)
            **({"forwards": forwarding.report(plan.forwards)} if plan.forwards else {}),
        },
        # The simulation's own telemetry (sim_tlm.py), by group
        "sim_telemetry": ({"instance": sim_tlm.INSTANCE, "base_id": plan.sim_tlm_base_id,
                           "endpoints": plan.sim_channels.endpoints, "links": plan.sim_channels.links,
                           **({"supplies": plan.sim_channels.supplies} if plan.sim_channels.supplies else {}),
                           **({"memory": True} if plan.sim_channels.memory else {}),
                           **({"cpu": True} if plan.sim_channels.cpu else {}),
                           "timing": plan.sim_channels.timing, "channels": len(plan.sim_channels.channel_names())}
                          if plan.sim_channels else None),
        "bridge": manifest.bridge,
        "dictionary": {
            "identical_to_flight": identical,
            "flight_ids_unchanged": True,
            "removed": removed,
            "added": added,
        },
        "libraries": libraries,
        "project_modules": modules,
        "reused_sources": reused,
        "fidelity_notes": plan.fidelity_notes + plan.sim.notes + ([
            "Simulator components (see 'Simulator components') are part of the simulated deployment only: their "
            "commands, events, telemetry and parameters are in its dictionary and not in the flight one, and they "
            "use command dispatcher, telemetry and rate group capacity that flight does not."
        ] if plan.sim.added else []) + [
            "Operating system: flight OSAL implementations are replaced by the Linux/POSIX ones. Task priorities "
            "are advisory and scheduling is not real-time, so timing and preemption order differ from the target.",
            "Word size and byte order are those of the host; code that depends on the target's differs here.",
            "Surrogates replace drivers at their port interface: driver internals (register access, interrupt "
            "handling, device files) are not exercised.",
            "Time follows the host wall clock, scaled by the simulation rate, and runs are repeatable to tick "
            "granularity, not cycle-exact; in stepped time (time.mode, --stepped) a tick is taken when flight "
            "software has finished the last one and time is simulated. See 'Time' for what may keep stepped "
            "time from working here.",
        ],
        "warnings": plan.warnings,
        # Written only when something was left out, so reports of manifests that lose nothing stay as they were
        **({"skipped": plan.skipped} if plan.skipped else {}),
    }


def module_users(model: fpp.Model, plan: Plan, topology: fpp.Topology, owner) -> Dict[Path, List[str]]:
    """Which instances of the simulated topology are of a component in each module directory"""
    substituted = {sub.instance.name for sub in plan.substitutions}
    users: Dict[Path, List[str]] = {}
    for name in topology.instances:
        component = model.components.get(model.instances[name].component)
        if name in substituted or component is None:
            continue
        root = owner(component.file)
        directory = module_dir(component.file, root) if root is not None else None
        if directory is not None:
            users.setdefault(directory, []).append(f"{name} ({component.name})")
    return users


def stub_note(branches: flight_cmake.TestingBranches, project_root: Path) -> str:
    """What the variant a module has under BUILD_TESTING builds, and what it leaves out, as far as that can be read"""
    stub_sources = [s for s in branches.sources(True) if s not in branches.sources(False)]
    real_sources = [s for s in branches.sources(False) if s not in branches.sources(True)]
    parts = []
    if stub_sources:
        parts.append("it builds " + ", ".join(s.name for s in stub_sources)
                     + (" in place of " + ", ".join(s.name for s in real_sources) if real_sources else ""))
    lacks = branches.describe().get("variant_with_build_testing_lacks", {})
    if lacks.get("functions"):
        names = lacks["functions"]
        parts.append("its sources do not define " + ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")
                     + ", which the other sources do (read from the text: code that calls them will not link)")
    if lacks.get("include_directories"):
        parts.append("it does not have " + "; ".join(lacks["include_directories"])
                     + " (code that includes headers from there will not compile)")
    return "; ".join(parts)


def sdk_warnings(modules: Dict[Path, List[str]], owner, project_root: Path, cache: Dict[str, List[str]],
                 stub_dirs: List[Path], found: Optional[List[flight_cmake.SdkDependency]] = None) -> List[str]:
    """Warnings for modules of the simulated build that link a file of the target's SDK.
    F Prime takes a DEPENDS entry it cannot find as a file for a target name, and stops
    while configuring: said here first, with the instances that need the module.
    `modules` maps a module directory to the instances that use it. A module is read in
    the variant the build takes: the one under BUILD_TESTING for a directory in
    `stub_dirs`. Every dependency found is added to `found`."""
    warnings = []
    for directory, users in modules.items():
        selected = directory in stub_dirs
        branches = flight_cmake.testing_branches(directory)
        in_stub = {d.entry for d in flight_cmake.sdk_dependencies(directory, cache, testing=True)} if branches else set()
        for dependency in flight_cmake.sdk_dependencies(directory, cache, testing=selected):
            if found is not None:
                found.append(dependency)
            root = owner(directory / "CMakeLists.txt")
            shown = _rel(directory, project_root)
            needed = ("The topology needs the module for " + ", ".join(users) if users
                      else "No instance of the topology is of a component in it")
            options = []
            if selected:
                needed += ". This is its stub variant (cmake.stub_variants), which links the file as well"
            elif branches and dependency.entry not in in_stub:
                note = stub_note(branches, project_root)
                options.append(
                    "take the module's stub variant, the one its CMakeLists.txt has under if (BUILD_TESTING), which "
                    f"does not link that file (cmake: {{stub_variants: [{shown}]}}; only this module is read with "
                    "BUILD_TESTING set)" + (f". Of that variant: {note}" if note else ""))
            if users:
                options.append(
                    "substitute " + ("those instances" if len(users) != 1 else "that instance")
                    + " (a 'substitute' entry in the manifest: the deployment then no longer depends on the module)")
            if root != project_root:
                options.append(f"drop the library if nothing else in it is needed (libraries: {{drop: [{_rel(root, project_root)}]}})")
            options.append(
                f"leave the module out (cmake: {{exclude_subdirectories: [{shown}]}}) and give its target name to a "
                "stand-in of the simulation (add_library(<target> ALIAS <stand-in>) in a file named under cmake.include)")
            if dependency.variables:
                options.append(f"point {dependency.variables[0]} at a host build of the SDK "
                               f"(cmake: {{cache: {{{dependency.variables[0]}: <path>}}}})")
            warnings.append(
                f"module {shown} links '{dependency.entry}': {dependency.problem}. F Prime takes an entry it cannot "
                f"find as a file for a target name and stops while configuring ('target ... not available to "
                f"deployment'). {needed}. Either " + "; or ".join(options) + "."
            )
    return warnings


#: Variables that project() has put in the cache before the overlay's `cmake.cache` lines are read:
#: a plain set(... CACHE ...) does not change them
SET_BY_PROJECT = re.compile(
    r"CMAKE_(C|CXX|ASM)_(FLAGS\w*|COMPILER)|CMAKE_(EXE|SHARED|MODULE|STATIC)_LINKER_FLAGS\w*|CMAKE_BUILD_TYPE|"
    r"CMAKE_INSTALL_PREFIX|CMAKE_TOOLCHAIN_FILE")
COMPILER_FLAGS = re.compile(r"CMAKE_(C|CXX)_FLAGS\w*")


def _is_on(values: Optional[List[str]]) -> bool:
    return bool(values) and str(values[0]).strip().upper() in ("ON", "1", "TRUE", "YES", "Y")


def testing_warning(source: str, carried: bool, count: int) -> str:
    """BUILD_TESTING for the whole build is much more than a choice of stubs"""
    effect = (
        "In F Prime that is the switch for a unit-test build. For the whole build it turns on: every module's "
        "unit-test executable; the address, leak and undefined-behaviour sanitizers (every link then needs the "
        "sanitizer runtime that matches the host compiler); the BUILD_UT definition; and the unit-test variant of "
        f"every module that has one, stubs included ({count} module(s) of this build do: see 'Modules that change "
        "under BUILD_TESTING' in the report). A library that picks stubs under BUILD_TESTING then leaves the "
        "deployment without the symbols and include directories of its real targets."
    )
    remedy = ("To take the stub variant of chosen modules only, leave BUILD_TESTING off and list them in the manifest:\n"
              "  cmake:\n    stub_variants: [<module directory, relative to the flight project>]")
    if carried:
        return f"BUILD_TESTING is ON for the whole simulated build: {source}. {effect} {remedy}"
    return (f"{source}; it is not carried over to the simulated build. {effect} {remedy}")


def render_time(time: dict) -> List[str]:
    """The report's 'Time' section: the mode, the tick and the time, and what may keep
    stepped time from working"""
    lines = ["## Time", "",
             f"- Mode: {time['mode']} (`time.mode`; `--stepped` chooses it for one run, and `set_stepped` switches "
             "a running simulation)",
             f"- Tick source: `{time['tick_source']}`",
             *(["- Task priorities: 0 is the most urgent, for tasks a `slow` fault slows (`time.highest_priority`)"]
               if time.get("highest_priority") == "low" else []),
             *([f"- A task that hangs in stepped time: `{time['hung_task']}` (`time.hung_task`)"]
               if time.get("hung_task") else []),
             "- Epoch of simulated time: " + (f"`{time['epoch']}`" if time.get("epoch") else "2000-01-01T00:00:00Z")]
    source = time.get("time_source")
    if source:
        given = source["given_by"]
        if given == "Wsts.SimTime":
            how = "replaced by `Wsts.SimTime`: the host's clock in real time, simulated time in stepped time"
        elif given:
            how = (f"replaced by `{given}`: simulated time in stepped time only if it asks "
                   "`Wsts::Control::flightTime()` (code that waits on the host, below, lists it if it reads the "
                   "host's clock)")
        else:
            how = "kept as it is: time stamps are whatever it reads, in either mode"
        lines.append(f"- Time source: `{source['instance']}` (`{source['flight_component']}`), {how}")
    else:
        lines.append("- Time source: none in the topology")
    lines.append("- Wall clock: flight software's own. What flight software sets (`clock_settime`, `settimeofday`, "
                 "`adjtime`, a time component's `SetCurrentTime`) moves its clock, never the host's")
    lines += [""] + hostwait.render(time.get("waits_on_host", []))
    setters = hostwait.render_setters(time.get("sets_clock", []))
    if setters:
        lines += [""] + setters
    return lines


def _model_header(manifest: Manifest, header: Optional[str]) -> Optional[Path]:
    """The file of a model's header, in the simulation project or the flight project"""
    for root in (manifest.sim_root, manifest.project_root()):
        if header and root is not None and (root / header).is_file():
            return root / header
    return None


def render_reboot(given: dict) -> List[str]:
    """The report's 'Reboots' section, when the manifest has one"""
    how = boots.settings({"reboot": given})
    ends = ("the run stops and reports it" if how["on_exit"] == "stop" else
            f"the computer starts again, up to {how['max_boots']} times")
    clock = "has kept going" if how["clock"] == "keeps" else "starts again at the epoch"
    return ["## Reboots", "",
            f"- The deployment ends by itself (an assert, a crash): {ends} (`reboot.on_exit`)",
            f"- From going down to start-up: {how['boot_ms']:g} ms of simulated time (`reboot.boot_ms`)",
            f"- Flight software's clock after a reboot {clock} (`reboot.clock`)", ""]


def render_report(report: dict) -> str:
    lines = [
        f"# WSTS report: {report['topology']}",
        "",
        "Generated by `fprime-wsts generate`. This records what the simulated deployment changes "
        "relative to flight, and what that costs in fidelity.",
        "",
        f"- Flight toolchain: `{report['flight_toolchain']}`; simulation toolchain: `{report['sim_toolchain']}`",
        f"- Time: {report['time']['mode']}, tick source `{report['time']['tick_source']}`",
        f"- Bridge: `{report['bridge']}`",
        *([f"- Simulation project: `{report['simulation_project']}`"] if report.get("simulation_project") else []),
        *([f"- Flight build options not carried over: `{' '.join(report['dropped_cmake_options'])}`"]
          if report.get("dropped_cmake_options") else []),
        *([f"- Libraries not built for simulation: {', '.join('`' + l + '`' for l in report['libraries']['dropped'])}"]
          if report["libraries"]["dropped"] else []),
        *[f"- Library built only for its configuration: `{entry['library']}` (supplies `{entry['supplies']}`, "
          f"overridden by `{entry['overridden_by']}`)" for entry in report["libraries"].get("kept_for_configuration", [])],
        f"- Dictionary identical to flight: **{'yes' if report['dictionary']['identical_to_flight'] else 'no'}**; "
        "flight IDs unchanged: **yes**",
        "",
        "## Substituted instances",
        "",
        "| Instance | Flight component | Surrogate | Chosen by | Endpoint |",
        "|---|---|---|---|---|",
    ]
    for sub in report["substitutions"]:
        endpoint = f"`{sub['endpoint']}`" if sub["endpoint"] is not None else "no bus endpoint"
        lines.append(
            f"| `{sub['instance']}` | `{sub['flight_component']}` | `{sub['surrogate']}` | {sub['chosen_by']} | {endpoint} |"
        )
    if not report["substitutions"]:
        lines.append("| (none) | | | | |")
    if report.get("system"):
        lines += ["", f"## Links (element `{report['system']['element']}` of system `{report['system']['name']}`)", ""]
        for link in report["links"]:
            where = (f"`{link['instance']}` (endpoint `{link['endpoint']}`" if link["instance"]
                     else f"endpoint `{link['endpoint']}` (declared in `gpio_endpoints`")
            timing = f". Timing: {describe_timing(link['timing'])}" if link.get("timing") else ""
            merging = ". Merges messages, as a TCP connection does" if link.get("merge_messages") else ""
            lines.append(f"- `{link['link']}`: {where}, {link['role']}s) to `{link['peer']}`{timing}{merging}")
        if not report["links"]:
            lines.append("- none")
    if report.get("simulators"):
        sim = report["simulators"]
        lines += ["", "## Simulator components", "",
                  "F´ components that the simulation adds to the topology. They are not in the flight deployment.", "",
                  "| Instance | Component | IDs | Added by |", "|---|---|---|---|"]
        for item in sim["instances"]:
            ids = f"`{item['base_id']:#x}`" + (f" to `{item['last_id']:#x}`" if item["last_id"] is not None else " (none used)")
            origin = "the manifest" if item["from"] == "manifest" else f"`{item['from']}`"
            lines.append(f"| `{item['instance']}` | `{item['component']}` ({item['kind']}) | {ids} | {origin} |")
        lines += ["", "**Bus devices** (an adapter instance is the device on an endpoint; the simulator is behind it):", ""]
        lines += [f"- `{d['instance']}` (`{d['component']}`) serves endpoint `{d['endpoint']}` ({d['kind']})" for d in sim["devices"]]
        if not sim["devices"]:
            lines.append("- none")
        lines += ["", "**Scheduling:**", ""]
        lines += [f"- `{s['instance']}.{s['port']}` is driven by `{s['driven_by']}`" for s in sim["scheduling"]]
        if not sim["scheduling"]:
            lines.append("- no simulator is connected to a flight rate group")
        if sim.get("clocks"):
            lines += ["", "**Clocks** (cycle sources with a rate of their own, in simulated time; they stop while the "
                      "simulation is paused):", ""]
            lines += [f"- `{c['instance']}` at {c['hz']:g} Hz drives " + ", ".join(f"`{d}`" for d in c["drives"])
                      for c in sim["clocks"]]
        lines += ["", "**Connections added** (flight connections keep their port numbers):", ""]
        lines += [f"- `{c['connection']}`" + (" (port number chosen by the generator)" if c["port_number_chosen"] else "")
                  for c in sim["connections"]]
        if not sim["connections"]:
            lines.append("- none")
        health = sim["health"]
        if health["not_pinged"]:
            lines += ["", "**Health:** " + ", ".join(f"`{n}`" for n in health["not_pinged"]) + " have ping ports and are "
                      "not pinged. Ping ports are numbered over every instance the health pattern reaches, and the "
                      "flight ping table is indexed by that number, so the pattern is limited to the flight instances"
                      + (" (listed explicitly in the patched topology)." if health["flight_targets_listed"] else ".")
                      + " To have a simulator pinged, the project's ping table needs an entry for it."]
        if report.get("capacity"):
            lines += ["", "**Capacity used by the simulated topology:**", ""]
            capacity = report["capacity"]
            if capacity.get("command_ports"):
                c = capacity["command_ports"]
                lines.append(f"- Command registration ports: {c['used']} of {c['size']}"
                             + (f" (`{c['constant']}`)" if c["constant"] else ""))
            for key, label, constant in (("command_table", "Opcodes", "CMD_DISPATCHER_DISPATCH_TABLE_SIZE"),
                                         ("parameter_table", "Parameters", "PRMDB_NUM_DB_ENTRIES")):
                c = capacity.get(key)
                if c:
                    size = f"of {c['size']} (`{constant}` in `{c['source']}`)" if c["size"] is not None else \
                        f"(`{constant}` could not be read: check it by hand)"
                    lines.append(f"- {label}: {c['used']} {size}")
    if report.get("register_blocks"):
        lines += [
            "", "## Register blocks", "",
            "Register interface components replaced at their ports: the flight drivers above them read and write "
            "registers as in flight, and the register block on the endpoint answers. A failed read (a fault, an "
            "offset the model does not have, no model) gives flight software all ones and counts in `BusErrors`. "
            "Interrupts have the fault target `<endpoint>:irq`.",
            "",
            "| Instance | Flight component | Surrogate | Endpoint | Model | Read and written by | Interrupt to |",
            "|---|---|---|---|---|---|---|",
        ]
        for block in report["register_blocks"]:
            model_name = f"`{block['model']}`" if block["model"] else "none in the manifest"
            lines.append(
                f"| `{block['instance']}` | `{block['flight_component']}` | `{block['surrogate']}` | `{block['endpoint']}` "
                f"| {model_name} | " + (", ".join(f"`{d}`" for d in block["drivers"]) or "nothing") + " | "
                + (", ".join(f"`{d}`" for d in block["interrupt_to"]) or "not connected") + " |")
        for block in report["register_blocks"]:
            if not block["written_for_the_component"]:
                continue
            ports = ", ".join(f"`{port}` ({role})" for port, role in block["ports"].items())
            lines += ["", f"`{block['surrogate']}` is `Wsts.SimRegister` written with the ports of "
                          f"`{block['flight_component']}`, recognised by their signatures: {ports}."
                          + (" Ports of the flight component it does not have: "
                             + ", ".join(f"`{p}`" for p in block["ports_without_a_role"]) + "."
                             if block["ports_without_a_role"] else "")]
    if report.get("setup"):
        lines += ["", "## Set-up code", "",
                  f"`setup` in the manifest adds {report['setup']['lines']} line(s) of C++ to the generated set-up "
                  "(`WstsSetup.cpp`), run once the surrogates are bound and the models attached, before the runtime "
                  "starts." + (" Headers: " + ", ".join(f"`{h}`" for h in report["setup"]["headers"]) + "."
                               if report["setup"]["headers"] else "")]
    telemetry = report.get("sim_telemetry")
    if telemetry:
        groups = ([f"bus traffic of {', '.join(f'`{e}`' for e in telemetry['endpoints'])}"] if telemetry["endpoints"] else [])
        groups += ([f"supplies {', '.join(f'`{s}`' for s in telemetry['supplies'])}"] if telemetry.get("supplies") else [])
        groups += ["timing"] if telemetry["timing"] else []
        groups += ["the chip's memory"] if telemetry.get("memory") else []
        groups += ["the chip's processor"] if telemetry.get("cpu") else []
        groups += ([f"links {', '.join(f'`{l}`' for l in telemetry['links'])}"] if telemetry["links"] else [])
        lines += ["", "## Simulation telemetry", "",
                  f"`{telemetry['instance']}` ({telemetry['channels']} channels, published with `wstsControl`'s): "
                  + "; ".join(groups) + "."]
    if report.get("memory"):
        lines += ["", "## Memory of the chip", "", *memory.report_lines(report["memory"])]
    if report.get("cpu"):
        lines += ["", "## Processor of the chip", "", *processor.report_lines(report["cpu"])]
    lines += ["", "## Device models", ""]
    for model in report["models"]:
        address = ((" any address" if model["address"] == "any" else f" address {model['address']:#x}")
                   if model["kind"] == "i2c" else "")
        lines.append(f"- `{model['name']}`: `{model['class']}` on `{model['endpoint']}` ({model['kind']}{address})")
        if model.get("channels"):
            lines.append(f"  - register telemetry ({model_tlm.INSTANCE}): "
                         + ", ".join(f"`{c['channel']}` ({c['type']})" for c in model["channels"]))
        if model.get("reset"):
            lines.append("  - starts afresh after a reset of the computer, where the device keeps what it holds: the "
                         "model has no `save()` (docs/user-guide/reboots.md)")
    if not report["models"]:
        lines.append("- none in-process (attach external models through the bridge)")
    lines += power.render_report(report.get("power", []))
    forwards = report["control"].get("forwards")
    if forwards:
        lines += ["", "## Other elements", "",
                  "Commands for the simulation of the elements the GDS does not reach, sent to their bridges:", ""]
        lines += [f"- `{item['instance']}`: element `{item['element']}`"
                  + (f", models by `{item['enum']}`" if item.get("enum") else "")
                  + (", endpoints by " + ", ".join(f"`{name}`" for name in item["endpoint_enums"])
                     if item.get("endpoint_enums") else "") for item in forwards]
    commands = report["control"].get("model_commands")
    if commands:
        lines += ["", f"`{commands['instance']}.MODEL_SET` names the model by `{commands['enum']}`: "
                  + ", ".join(f"`{m['constant']}`" + (f" ({m['model']})" if m["constant"] != m["model"] else "")
                              for m in commands["models"]) + "."]
    commands = report["control"].get("endpoint_commands")
    if commands:
        lines += ["", f"`{commands['instance']}` ({', '.join(commands['commands'])}) names the endpoint by:", ""]
        for name, constants in commands["enums"].items():
            lines.append(f"- `{name}`: " + ", ".join(
                f"`{c['constant']}`" + (f" ({c['endpoint']})" if c["constant"] != c["endpoint"] else "")
                for c in constants))
    lines += ["", "## Dictionary changes", ""]
    titles = [("Removed (flight items of replaced drivers)", "removed"), ("Added (WSTS)", "added")]
    if report["dictionary"].get("added_by_simulators"):
        titles.append(("Added (simulator components)", "added_by_simulators"))
    for title, key in titles:
        items = [i for names in report["dictionary"][key].values() for i in names]
        lines.append(f"**{title}:** {len(items)}")
        lines += [f"- `{item}`" for item in items]
        lines.append("")
    lines += render_time(report["time"]) + [""]
    if report.get("reboot"):
        lines += render_reboot(report["reboot"])
    if report.get("skipped"):
        lines += ["## Left out: flight names this topology lacks", "",
                  "These manifest entries depend on a flight name that is not in this topology, and are not part of "
                  "the simulation. `fprime-wsts generate --strict` makes this an error.", "",
                  "| Key | Entry | Missing | Why |", "|---|---|---|---|"]
        lines += [f"| `{d['key']}` | `{d['name']}` | `{d['missing']}` | "
                  + (d.get("because") or d["reason"]).replace("|", "\\|").replace("\n", " ") + " |"
                  for d in report["skipped"]]
        lines.append("")
    lines += ["## Fidelity notes", ""]
    lines += [f"- {note}" for note in report["fidelity_notes"]]
    if report.get("replaced_modules"):
        lines += ["", "## Modules built from a patched copy", "",
                  "These hold substituted instances outside the deployment's Top directory. The simulated build "
                  "takes the copy in this overlay in place of the original module.", ""]
        for module in report["replaced_modules"]:
            lines.append(f"- `{module['module']}` (`{module['original']}`): {', '.join('`' + f + '`' for f in module['files'])}")
    if report.get("driver_headers"):
        headers = report["driver_headers"]
        lines += ["", "## Headers of replaced drivers", "",
                  f"Flight code that includes the header of a replaced driver gets a stand-in from `{headers['directory']}/`, "
                  "the first include directory of the simulated build: it includes the surrogate's header and gives "
                  "the surrogate the driver's class name.", ""]
        for entry in headers["components"]:
            lines.append(f"- `{entry['component']}` (now `{entry['surrogate']}`): "
                         + ", ".join(f"`{h}`" for h in entry["headers"]))
    if report.get("nested_modules") or report.get("excluded_modules"):
        lines += ["", "## Project modules", ""]
        for entry in report.get("nested_modules", []):
            lines.append(f"- `{entry['module']}` is added by `{entry['added_by']}` (`{entry['in']}`), so the generated "
                         "project does not add it a second time")
        for module in report.get("excluded_modules", []):
            lines.append(f"- `{module}` is left out where a library, the framework or another module adds it "
                         "(`cmake.exclude_subdirectories`)")
    if report.get("built_on_host"):
        lines += ["", "## Modules built although restricted to another platform", "",
                  "`restrict_platforms()` keeps these off a Linux host in flight's build. The simulated build adds "
                  "them (`cmake.build_on_host`), so whatever they need from the target's toolchain has to exist here.", ""]
        lines += [f"- `{module}`" for module in report["built_on_host"]]
    if report.get("driver_types"):
        lines += ["", "## Modules built for their ports and types alone", "",
                  "Their driver is replaced, and other components use the ports or types that its FPP defines. The driver's "
                  "own sources need the target and are left out.", ""]
        lines += [f"- `{entry['module']}`" + (f": without {', '.join(f'`{f}`' for f in entry['without'])}" if entry["without"] else "")
                  for entry in report["driver_types"]]
    if report.get("flight_cmake"):
        flight = report["flight_cmake"]
        lines += ["", "## Flight root CMakeLists.txt", "",
                  f"What `{flight['file']}` does besides including F´, and what the simulated build takes over.", ""]
        for entry in flight["carried_over"]:
            lines.append(f"- Carried over, line {entry['line']}: `{entry['statement']}` ({entry['as']})")
        for entry in flight["not_carried_over"]:
            lines.append(f"- Not carried over, line {entry['line']}: `{entry['statement']}` ({entry['why']}; "
                         f"`{entry['key']}` in the manifest reproduces it)")
    if report.get("config_overrides"):
        lines += ["", "## Configuration overrides applied", "",
                  "FPP configuration replaced through `CONFIGURATION_OVERRIDES`, as the build does.", ""]
        for override in report["config_overrides"]:
            lines.append(f"- `{override['file']}`: `{override['uses']}` replaces "
                         + ", ".join(f"`{r}`" for r in override["replaces"]))
    if report.get("simulation_config_overrides"):
        lines += ["", "## Configuration overrides of the simulation", "",
                  "Configuration the simulated build replaces and flight does not. These modules are registered after "
                  "the flight project's, so they win where flight overrides the same file.", ""]
        for override in report["simulation_config_overrides"]:
            lines.append(f"- `{override['file']}`: `{override['uses']}` replaces "
                         + ", ".join(f"`{r}`" for r in override["replaces"]))
    if report.get("simulation_libraries") or report.get("cmake_includes") or report.get("run") or report.get("dynamics"):
        lines += ["", "## Simulation build and run inputs", ""]
        for library in report.get("simulation_libraries", []):
            lines.append(f"- Library of the simulation: `{library}`")
        for when, label in (("before_libraries", "before the libraries are read"), ("after_modules", "after all modules are added")):
            for file in report.get("cmake_includes", {}).get(when, []):
                lines.append(f"- CMake included {label}: `{file}`")
        for name, value in report.get("run", {}).get("env", {}).items():
            lines.append(f"- Environment: `{name}={value}`"
                         + (" (a path relative to this directory)" if name in report["run"]["env_paths"] else ""))
        for file in report.get("run", {}).get("models", []):
            lines.append(f"- Python device models started with the run: `{file}`")
        if report.get("dynamics"):
            from .dynamics import describe

            for spec in report["dynamics"]:
                lines.append(f"- Plant stepped between instants in stepped time: {describe(spec)}")
        if report.get("files"):
            sandbox = report["files"]["sandbox"]
            relative = "" if sandbox.startswith(("/", "~")) else " (a path relative to this directory)"
            lines.append(f"- Sandbox of the files of flight software: `{sandbox}`{relative}")
    if report.get("testing_variants"):
        lines += ["", "## Modules that change under BUILD_TESTING", "",
                  "Modules of this build whose `CMakeLists.txt` does something else when `BUILD_TESTING` is set. "
                  "The simulated build reads a module that way only when the manifest lists it under "
                  "`cmake.stub_variants`; nothing else of a unit-test build comes with that.", ""]
        for entry in report["testing_variants"]:
            users = ", ".join(f"`{u}`" for u in entry["instances"]) or "no instance of the topology"
            lines.append(f"- `{entry['module']}` (used by {users}): "
                         + ("**read with `BUILD_TESTING` set**" if entry["selected"] else "read with `BUILD_TESTING` off"))
            for label, key in (("With `BUILD_TESTING`", "with_build_testing"), ("Without", "without")):
                for statement in entry[key]:
                    lines.append(f"  - {label}: `{statement}`")
            if entry["registers_unit_tests"]:
                lines.append("  - Its unit tests (`register_fprime_ut`) are not built in either case")
            lacks = entry.get("variant_with_build_testing_lacks", {})
            if lacks.get("depends"):
                lines.append("  - The variant with `BUILD_TESTING` does not depend on: " + ", ".join(f"`{d}`" for d in lacks["depends"]))
            if lacks.get("include_directories"):
                lines.append("  - It does not have: " + "; ".join(f"`{d}`" for d in lacks["include_directories"]))
            if lacks.get("functions"):
                lines.append("  - Its sources do not define (read from the text): " + ", ".join(f"`{f}`" for f in lacks["functions"]))
    if report.get("cxx_flags"):
        lines += ["", "## Compiler flags of the simulation", "", "From `cmake.cxx_flags` in the manifest, for C++ sources.", ""]
        for where, flags in report["cxx_flags"].items():
            lines.append(f"- {where if where == 'all modules' else '`' + where + '`'}: " + ", ".join(f"`{f}`" for f in flags))
    if report.get("platform_config"):
        config = report["platform_config"]
        lines += ["", "## Handle sizes", "",
                  f"`{config['file']}` makes the storage of the framework's Os objects as small as the target's need. The "
                  f"host's do not fit, so the simulated build uses a copy with these raised (`{PLATFORM_CONFIG_DIR}/`): "
                  + ", ".join(f"`{name}` {was} to {now}" for name, (was, now) in config["raised"].items()) + "."]
    if report.get("heap_operators"):
        lines += ["", "## Heap operators", ""]
        lines += [f"- `{file}` defines {', '.join(f'`{d}`' for d in found)}: the definitions hold for that file only"
                  for file, found in report["heap_operators"].items()]
    if report.get("shims"):
        lines += ["", "## Operating system shims", "",
                  "From `shims` in the manifest. Project code includes the API's headers and calls it unchanged; "
                  "the toolkit implements it on the host, in simulated time "
                  f"({', '.join(f'`{SHIM_DOCS[shim]}`' for shim in report['shims'])} of fprime-wsts).", ""]
        for shim in report["shims"]:
            if shim == CORTEX_M:
                lines.append("- `cortex-m`: no operating system, but instructions of the processor in inline assembly "
                             f"(`{SHIMS[shim]}/include`): `wfi` waits for the next tick of the simulation")
                continue
            lines.append(f"- `{shim}`: headers from `{SHIMS[shim]}/include`, after every module's own; "
                         f"`Wsts_{SHIMS[shim].rsplit('/', 1)[-1]}` linked whole into the deployment")
    if report.get("host_requirements"):
        host = report["host_requirements"]
        lines += ["", "## What the build takes from the host", "",
                  "Read from the sources and CMake files of the modules of this build (the kept flight modules, the "
                  "libraries and the simulation's own). `fprime-wsts check-host` asks a machine whether it has them, "
                  "and records its compiler in `wsts-host.md`.", ""]
        compiler = host.get("flight_compiler")
        lines.append(
            f"- Flight toolchain `{host['flight_toolchain']}`"
            + ((f": compiler `{compiler['cxx']}`" if compiler.get("cxx") else ": its compiler is not named by a plain set()")
               + f" (`{compiler['toolchain_file']}`)" if compiler else
               ": its compiler could not be read from a toolchain file")
            + ". The host compiler is another one: standard library headers include one another differently "
            "between compilers and versions, so code that relies on an indirect include may not compile here.")
        always = [h for h, needs in host["system_headers"].items() if any("condition" not in n for n in needs)]
        conditional = [h for h in host["system_headers"] if h not in always]
        lines.append("- System headers: " + (", ".join(f"`{h}`" for h in always) or "none"))
        if conditional:
            lines.append("- System headers under a condition that is not decided here: " + ", ".join(f"`{h}`" for h in conditional))
        lines.append("- Libraries (`-l`): " + (", ".join(f"`{l}`" for l in host["libraries"]) or "none"))
        lines.append("- Packages (`find_package`): " + (", ".join(
            f"`{p}`" + ("" if spec["required"] else " (optional)") for p, spec in host["packages"].items()) or "none"))
        lines.append("- Files of an SDK: " + (", ".join(f"`{d['entry']}` (`{d['module']}`)" for d in host["sdk_paths"]) or "none"))
        if host["sanitizers"]:
            lines.append("- Sanitizer runtime for: " + ", ".join(host["sanitizers"]))
        if host.get("bits"):
            lines.append(f"- A {host['bits']}-bit executable (`cmake.bits: {host['bits']}`): the generated "
                         "`CMakeLists.txt` adds `-m32` to the C, C++ and link flags")
        for statement in host.get("not_read", []):
            lines.append(f"- Not read: `{statement}` adds directories through a variable, so every module directory "
                         "below that file is taken to be built")
    if report["warnings"]:
        lines += ["", "## Warnings", ""]
        lines += [f"- {warning}" for warning in report["warnings"]]
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------------
# Driver
# ----------------------------------------------------------------------


@dataclass
class Result:
    output: Path
    report: dict
    changed: List[str] = field(default_factory=list)  # --check: files that differ
    notices: List[str] = field(default_factory=list)  # about this run, not about the output: not in the report
    #: {used, size, source} when the command dispatcher's table has no room for all the simulation's commands
    full_table: Optional[dict] = None


def generate(project_root: Path, manifest: Manifest, output: Optional[Path] = None, check: bool = False,
             strict: bool = False) -> Result:
    """With `strict`, a flight name the manifest depends on and the topology lacks is an error; without it,
    what depends on it is left out, with a warning, and listed under `skipped` in the report."""
    project_root = project_root.resolve()
    if not project_root.is_dir() or not any(project_root.iterdir()):
        raise WstsError(f"the flight project {project_root} is not there. A submodule is checked out with `git submodule "
                        "update --init --recursive`; a sandbox is changed with `fprime-wsts flight --sandbox DIR`, or left "
                        "with `--pinned`")
    settings = fpp.read_settings(project_root)
    project_root = settings.project_root
    if output is None:
        if manifest.output:
            output = manifest.resolve_sim(manifest.output, project_root)
        else:
            output = (manifest.sim_root or project_root) / "wsts" / Path(manifest.deployment).name
    given = output
    output = output.resolve()
    if output.exists() and any(output.iterdir()) and not (output / fpp.GENERATED_MARKER).exists():
        raise WstsError(f"{output} exists and was not generated by fprime-wsts; refusing to overwrite it")

    notices = [symlink_notice(given, output)] if os.path.abspath(given) != str(output) else []
    if check:
        with tempfile.TemporaryDirectory(prefix="wsts-check-") as scratch:
            target = Path(scratch) / "out"
            result = _generate(project_root, settings, manifest, target, final_output=output, strict=strict)
            result.changed = _diff(target, output, sandbox_top(manifest.files_sandbox, output))
            result.output = output
            result.notices = notices + result.notices
            return result
    result = _generate(project_root, settings, manifest, output, final_output=output, strict=strict)
    result.notices = notices + result.notices
    return result


def symlink_notice(given: Path, output: Path) -> str:
    """For an output directory that was named through a symbolic link"""
    return (
        f"{os.path.abspath(given)} is reached through a symbolic link: the output directory is {output}. "
        "fprime-util resolves links, and it stops with 'differs from CMake cache' when a build cache was made "
        f"through one path and is used through the other. Run it from {output} (the commands printed here use "
        "that path), and regenerate a build cache made through the link with 'fprime-util generate -f'."
    )


#: Where the overlay keeps the flight project's PlatformCfg.fpp with handles large enough for the host
PLATFORM_CONFIG_DIR = "wsts-config"
PLATFORM_CONFIG_CMAKE = """# Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.
register_fprime_config(
        wsts-config
    CONFIGURATION_OVERRIDES
        "${CMAKE_CURRENT_LIST_DIR}/PlatformCfg.fpp"
    INTERFACE
)
"""


@dataclass
class PlatformConfig:
    file: Path  # the flight project's, or a library's
    text: str
    raised: Dict[str, Tuple[int, int]]  # constant -> (flight's value, the host's)


def host_platform_config(roots: List[Path], framework: Path, skip: Optional[fpp.Skip]) -> Optional[PlatformConfig]:
    """A project for a microcontroller makes the storage of the framework's Os objects as small as
    its own Os layer allows (FW_*_HANDLE_MAX_SIZE in PlatformCfg.fpp). The host's do not fit: the same file
    with every size at least the framework's default. None where flight's are large enough.

    `roots` in the order F Prime registers their configuration. The file is found by its name beside a
    register_fprime_config(): projects list it through a variable, to leave it out of unit tests."""
    default = framework / "default" / "config" / "PlatformCfg.fpp"
    if not default.is_file():
        return None
    size = re.compile(r"^(\s*(?:dictionary\s+)?constant\s+(FW_\w+_HANDLE_MAX_SIZE)\s*=\s*)(\d+)", re.M)
    needed = {m[2]: int(m[3]) for m in size.finditer(default.read_text(errors="replace"))}
    found: Optional[Path] = None
    for root in roots:
        inner = [r for r in roots if r != root and root in r.parents]
        for directory in sorted({f.parent for f in fpp.find_fpp_files([root], [], skip) if f.name == default.name}):
            if directory == default.parent or any(r == directory or r in directory.parents for r in inner):
                continue  # the framework's own, or a library's inside the project: that root's turn
            cmake = directory / "CMakeLists.txt"
            if cmake.is_file() and "register_fprime_config" in cmake.read_text(errors="replace"):
                found = directory / default.name
    if found is None:
        return None
    raised: Dict[str, Tuple[int, int]] = {}

    def larger(match: "re.Match[str]") -> str:
        name, value = match[2], int(match[3])
        if value >= needed.get(name, 0):
            return match[0]
        raised[name] = (value, needed[name])
        return f"{match[1]}{needed[name]}"

    text = size.sub(larger, found.read_text(errors="replace"))
    return PlatformConfig(found, text, raised) if raised else None


HEAP_HEADER = """// Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.
//
// {file} replaces the heap's global operators, as a target without a heap does. The process of a simulated
// deployment has one, which the simulation and the C++ library use: the definitions there get names of
// their own, and hold for that file.
#include <cstddef>
#include <new>

{declarations}
"""


#: A definition of a global operator new or delete, up to its body
_OPERATOR = re.compile(
    r"^[ \t]*((?:void\s*\*|void)\s*operator\s+(?:new|delete)\s*(?:\[\s*\])?\s*\([^)]*\)\s*(?:noexcept)?)\s*(?=\{)", re.M)
_PLAIN_PARAMETER = re.compile(
    r"\s*(?:void\s*\*|(?:std\s*::\s*)?size_t|unsigned(?:\s+(?:int|long))?|const\s+std\s*::\s*nothrow_t\s*&)\s*\w*\s*")


def heap_operators(source: Path) -> List[str]:
    """Declarations of the global `operator new` and `operator delete` a source defines. On a target
    without a heap they trap. In a process of the host they would be everybody's"""
    if not source.is_file():
        return []
    text = re.sub(r"//[^\n]*|/\*.*?\*/", " ", source.read_text(errors="replace"), flags=re.S)
    found = []
    for match in _OPERATOR.finditer(text):
        declaration = " ".join(match[1].split())
        parameters = declaration[declaration.index("(") + 1:declaration.rindex(")")]
        if all(_PLAIN_PARAMETER.fullmatch(p) for p in parameters.split(",")):
            found.append(declaration)
    return found


#: Names at the top of a generated directory that a regeneration writes, or that a run clears
#: (`wsts-logs`): a sandbox of the files of flight software must not be under one of them
_OWNED_TOP_NAMES = {"CMakeLists.txt", "settings.ini", "wsts-report.json", "wsts-report.md", "wsts-include", PLATFORM_CONFIG_DIR,
                    "WstsAdapted", "wsts-logs", fpp.GENERATED_MARKER}


def sandbox_top(sandbox: Optional[str], output: Path) -> Optional[str]:
    """The name at the top of `output` under which the sandbox of the files of flight software
    (`files.sandbox`) lies, or None when it lies outside `output`.

    A relative sandbox is relative to the generated directory (where the runner resolves it), so
    `./wsts-files` is `<output>/wsts-files`: a regeneration keeps that name, and `generate --check`
    does not compare what is under it.
    """
    if not sandbox:
        return None
    base = Path(os.path.normpath(os.path.abspath(output)))
    path = Path(os.path.normpath(base / os.path.expanduser(sandbox)))  # an absolute sandbox replaces base
    if path == base:
        raise WstsError(f"files.sandbox '{sandbox}' is the generated directory itself: name a directory inside it "
                        "(./wsts-files) or outside it")
    if base not in path.parents:
        return None
    return path.relative_to(base).parts[0]


def _diff(new: Path, old: Path, keep: Optional[str] = None) -> List[str]:
    if not old.is_dir():
        return ["(output directory missing)"]
    changed = []
    names = {p.relative_to(new).as_posix() for p in new.rglob("*") if p.is_file()}
    names |= {p.relative_to(old).as_posix() for p in old.rglob("*") if p.is_file()}
    for name in sorted(names):
        if name.startswith(("build-", "wsts-logs/", hostcheck.HOST_FILE + ".")) or "/build-" in name:
            continue
        if keep is not None and name.startswith(keep + "/"):
            continue  # the files of flight software, in a sandbox inside the generated directory
        a, b = new / name, old / name
        if not a.is_file() or not b.is_file() or not filecmp.cmp(a, b, shallow=False):
            changed.append(name)
    return changed


def _generate(project_root: Path, settings: fpp.ProjectSettings, manifest: Manifest, output: Path, final_output: Path,
              strict: bool = False) -> Result:
    deployment_dir = (project_root / manifest.deployment).resolve()
    top_dir = fpp.topology_directory(deployment_dir, manifest.topology_dir)
    if top_dir is None:
        raise WstsError(
            f"{deployment_dir} has no Top directory, and no single directory that its CMakeLists.txt adds defines a "
            f"topology: is '{manifest.deployment}' a deployment? Name the directory with 'topology_dir' in the manifest.")
    if top_dir != deployment_dir and deployment_dir not in top_dir.parents:
        raise WstsError(f"topology_dir {top_dir} is not inside the deployment directory {deployment_dir}")
    deployment = deployment_dir.name
    # The overlay keeps the directory's path below the project: flight code includes
    # `<Deployments/Name/NameTopologyAc.hpp>`, and a module is named after its path
    deployment_path = deployment_dir.relative_to(project_root).as_posix() if project_root in deployment_dir.parents else deployment
    # The topology is in the deployment's own directory, which one register_fprime_deployment() serves
    topology_in_deployment = top_dir == deployment_dir
    top_name = "" if topology_in_deployment else top_dir.relative_to(deployment_dir).as_posix()
    top_module = "" if topology_in_deployment else "_" + top_name.replace("/", "_")

    # A standalone simulation project is an F Prime library of its own: its modules are
    # built by its library.cmake and named relative to its root
    sim_root = manifest.sim_root
    if sim_root is not None and not sim_root.is_dir():
        raise WstsError(f"simulation project {sim_root} does not exist")
    sim_library = sim_root if sim_root is not None and (sim_root / "library.cmake").is_file() else None
    # Further libraries the simulation uses (`libraries.sim`): vendored in the simulation
    # project or outside it. Each is a root of its own, so its modules keep the names they
    # have wherever else the library is used.
    sim_libraries: List[Path] = []
    for entry in manifest.sim_libraries:
        library = manifest.resolve_sim(entry, project_root)
        if not library.is_dir() or not ((library / "library.cmake").is_file() or (library / f"{library.name}.cmake").is_file()):
            raise WstsError(
                f"libraries.sim names '{entry}' ({library}), which is not an F Prime library: there is no "
                "library.cmake in it. Paths are relative to the simulation project."
            )
        if library in settings.library_locations or library == project_root:
            raise WstsError(f"libraries.sim names '{entry}', which the flight project already uses as a library or is")
        if library not in sim_libraries:
            sim_libraries.append(library)
    sim_roots = [*sim_libraries, *([sim_root] if sim_root is not None else [])]
    includes = {
        key: [manifest.resolve_sim(entry, project_root) for entry in entries]
        for key, entries in (("early", manifest.cmake_include_early), ("late", manifest.cmake_include))
    }
    for key, files in includes.items():
        for file in files:
            if not file.is_file():
                raise WstsError(f"cmake.{'include_early' if key == 'early' else 'include'} names {file}, which does "
                                "not exist. Paths are relative to the simulation project.")

    # ---- Catalogs ----
    catalog: List[Surrogate] = []
    for entry in manifest.catalogs:
        catalog += load_catalog(manifest.resolve_sim(entry, project_root))
    catalog += load_catalog(DEFAULT_CATALOG)

    # ---- Analyse the flight topology ----
    early_warnings: List[str] = []
    release_warning = fpp.check_framework_release(settings.framework_path)
    if release_warning:
        early_warnings.append(release_warning)
    # About the tools of this machine, and so not in the report: that of a system that mixes F Prime
    # releases would change with the environment it is generated in
    version_notice = fpp.check_tool_version(settings.framework_path)
    with tempfile.TemporaryDirectory(prefix="wsts-work-") as scratch:
        work = Path(scratch)
        toolkit_fpp_root = TOOLKIT_ROOT / "Wsts"
        roots = [settings.framework_path, *settings.library_locations, project_root, toolkit_fpp_root, *sim_roots]
        # Build roots in the order F Prime registers configuration: the last override wins
        # The simulation's come last: the overlay registers them after the flight project's
        config_roots = [settings.framework_path, *settings.library_locations, toolkit_fpp_root, project_root, *sim_roots]
        # Projects of a system's other elements may be kept inside this simulation project: not read
        flight_roots = [settings.framework_path, *settings.library_locations, project_root]
        elsewhere = fpp.other_projects(roots, [root for root in sim_roots if root not in flight_roots])
        config_overrides, override_warnings = fpp.find_config_overrides(config_roots, skip=elsewhere)
        header_overrides, header_warnings = fpp.find_config_overrides(config_roots, (".hpp", ".h"), skip=elsewhere)

        def owner(path: Path) -> Optional[Path]:
            """A file belongs to the deepest root that contains it: the framework is often
            checked out inside the project, and a library may be too"""
            containing = [root for root in roots if root in path.parents]
            return max(containing, key=lambda root: len(root.parts)) if containing else None
        top_registration = read_registration(
            top_dir / "CMakeLists.txt",
            (fpp.deployment_function(top_dir / "CMakeLists.txt") or "register_fprime_deployment") if topology_in_deployment
            else "register_fprime_module")
        if manifest.topology_fpp:
            top_fpp = [manifest.resolve(f, project_root) for f in manifest.topology_fpp]
        else:
            top_fpp = [Path(f).resolve() for f in top_registration.get("AUTOCODER_INPUTS", []) if f.endswith(".fpp")]
            top_fpp = top_fpp or sorted(top_dir.glob("*.fpp"))
        if not top_fpp:
            raise WstsError(f"no topology FPP files found in {top_dir}")
        def in_simulation(path: Path) -> bool:
            # A file belongs to the deepest root that contains it
            return owner(path) in sim_roots

        for override in config_overrides + header_overrides:
            if in_simulation(override.winner) and not override.replaced:
                raise WstsError(
                    f"{override.winner} is listed under CONFIGURATION_OVERRIDES, but no configuration module of the "
                    f"framework, a library or the flight project supplies a file named {override.name}: F Prime "
                    "rejects an override of nothing. If the file is new configuration of the simulation, register it "
                    "under AUTOCODER_INPUTS or HEADERS instead; if the name is misspelt, it must match the file it "
                    "replaces exactly."
                )
        early_warnings += [w for w in override_warnings + header_warnings if w not in early_warnings]
        # The simulation's modules that override configuration are held back until the flight
        # project's modules have been added (F Prime: the last registration wins)
        deferred_modules, loose_overrides = fpp.find_override_modules(sim_roots, flight_roots, elsewhere)
        if loose_overrides:
            raise WstsError(
                f"{loose_overrides[0]} registers CONFIGURATION_OVERRIDES directly. Put the register_fprime_config() "
                "call in a CMakeLists.txt of its own directory and add that directory with add_fprime_subdirectory(): "
                "fprime-wsts has to register the simulation's overrides after the flight project's, and can only "
                "hold back a module directory."
            )

        found_files = fpp.find_fpp_files(roots, manifest.fpp_exclude, elsewhere)
        # Only overrides that the analysis can see count: fpp_exclude may have removed them
        config_overrides = [o for o in config_overrides if o.winner in found_files and any(r in found_files for r in o.replaced)]
        candidates = fpp.select_candidates(found_files, settings.framework_path, config_overrides)
        # Other deployments in the project may define the same names; only this one is read
        candidates = [c for c in candidates if c not in set(top_fpp)]
        located = fpp.locate_defs(work, candidates)
        # Surrogates for the drivers of a library, whose types their own FPP uses: only where it is there
        catalog = [s for s in catalog if all(("component", name) in located for name in s.needs)]
        # Entries that depend on flight names this topology lacks are dropped (--strict: an error).
        # A dropped simulator's FPP is read no more, so the analysis is done again without it.
        drops: Optional[List[dict]] = None if strict else []
        while True:
            surrogate_files = sorted({
                located[("component", name)]
                for name in {s.name for s in catalog} | {SETUP_COMPONENT, CONTROL_COMPONENT} | {s.surrogate for s in manifest.substitutions}
                if ("component", name) in located
            })
            # Instances and subtopologies the manifest adds are defined in the simulation
            # project (or wherever the FPP tools find them): read their definitions too
            simulator_files = sorted({
                located[("instance", name)]
                for name in manifest.simulators.instances + manifest.simulators.topologies
                if ("instance", name) in located
            })
            sources = top_fpp + [f for f in surrogate_files + simulator_files if f not in top_fpp]
            sources = list(dict.fromkeys(sources))
            try:
                model = fpp.analyze(work, fpp.depend(work, sources) + sources)
            except WstsError as error:
                if simulator_files and re.search(r"base ID \d+ for instance", str(error)):
                    # FPP checks IDs across every instance it reads
                    raise WstsError(
                        f"{error}\n\nA simulator instance and another instance use the same IDs. Flight IDs do not "
                        "move: give the simulator instance a base id that is free, in its definition in the "
                        "simulation project."
                    ) from None
                raise

            local = [t for t in model.topologies.values() if t.file in top_fpp or t.file.parent == top_dir]
            if manifest.topology:
                local = [t for t in local if t.name == manifest.topology or t.base_name == manifest.topology]
            else:
                local = fpp.deployment_topologies(local)
            if len(local) != 1:
                names = ", ".join(t.name for t in local) or "none"
                raise WstsError(f"expected exactly one topology in {top_dir}, found: {names}. Set 'topology' in the manifest.")
            topology = local[0]

            check_requires(manifest, model, topology)
            manifest = prune_flight_names(manifest, topology, drops)
            named_substitutions = manifest.substitutions
            # Wsts.SimRegister named for a component with port types of its own is written for it
            manifest, adapted = adapt_register_surrogates(model, manifest, topology, output)
            reanalyse = False
            while True:
                try:
                    plan = make_plan(model, manifest, catalog, topology, roots, settings.framework_path, adapted,
                                     [*(manifest.resolve(d, project_root) for d in manifest.build_on_host),
                                      deployment_dir, top_dir])
                    break
                except MissingFlightName as miss:
                    if drops is None:
                        raise WstsError(str(miss)) from None
                    manifest, reanalyse = drop_entry(manifest, miss, model, topology, drops)
                    if reanalyse:
                        break
            if not reanalyse:
                break
            # Analysed again, the model has no adapted surrogates: they are written again from the names given
            manifest = dataclasses.replace(manifest, substitutions=named_substitutions)
        manifest = prune_setup(manifest, model, topology, plan.sim, drops)
        plan.skipped = drops or []
        for drop in plan.skipped:
            if drop["key"] in ("models", "simulators.topologies", "simulators.instances"):
                plan.fidelity_notes.append(
                    f"{drop['key']} '{drop['name']}' is not simulated: it depends on '{drop['missing']}', which is not in "
                    f"topology {topology.name}. Flight software that would talk to it finds nothing there.")
        plan.warnings[:0] = early_warnings + drop_warnings(plan.skipped)
        capacity: Dict[str, dict] = {}
        full_table: Optional[dict] = None
        if plan.sim.added or manifest.control_enabled or plan.forwards:
            tables = {}
            for key, header, constant in (("command_table", "CommandDispatcherImplCfg.hpp", "CMD_DISPATCHER_DISPATCH_TABLE_SIZE"),
                                          ("parameter_table", "PrmDbImplCfg.hpp", "PRMDB_NUM_DB_ENTRIES")):
                # The file the build uses: the simulation's override if there is one
                value = fpp.config_constant(config_roots, settings.framework_path, header, constant, header_overrides)
                tables[key] = (value[0], str(value[1])) if value else None
            retyped = {sub.instance.name: sub.surrogate.name for sub in plan.substitutions}
            components = [retyped.get(name, model.instances[name].component) for name in topology.instances]
            components += [item.component for item in plan.sim.added]
            components += [CONTROL_COMPONENT] if manifest.control_enabled else []
            # The commands generated for the deployment are left out where the dispatcher has no room
            # for them: they are a convenience, which must not stop a deployment that generated
            # without them. The endpoints' go first, then the models', then those for other elements
            # (which nothing else in the dictionary does).
            held_before = {"endpoint_control": bool(plan.endpoint_control), "model_control": bool(plan.model_control),
                           "forwards": bool(plan.forwards)}

            def extra() -> List[int]:
                return (([endpoint_cmd.opcodes(plan.endpoint_control)] if plan.endpoint_control else [])
                        + ([model_cmd.OPCODES] if plan.model_control else [])
                        + [forwarding.opcodes(item) for item in plan.forwards])

            dropping = [
                ("endpoint_control", lambda: endpoint_cmd.Plan(""),
                 f"{endpoint_cmd.INSTANCE} (the commands that name an endpoint by an enumeration) is left out: "
                 "{why}. " + f"{CONTROL_INSTANCE}'s commands, which take the endpoint's name as text, do the same."),
                ("model_control", lambda: model_cmd.Plan(""),
                 f"{model_cmd.INSTANCE} (MODEL_SET naming the models by an enumeration) is left out: {{why}}. "
                 f"{CONTROL_INSTANCE}.MODEL_SET, which takes the model's name as text, does the same."),
                ("forwards", list,
                 "the commands for the elements the GDS does not reach ("
                 + ", ".join(item.forward.element for item in plan.forwards) + ") are left out: {why}. "
                 "Their bridges still take every action (fprime-wsts ctl --element, the pytest fixture, MCP)."),
            ]
            first_error: Optional[WstsError] = None
            while True:
                try:
                    capacity = sims.check_capacity(plan.sim, model, topology, components, tables, extra())
                    break
                except WstsError as error:
                    first_error = first_error or error
                    held = [entry for entry in dropping if getattr(plan, entry[0])]
                    if not held:
                        if plan.sim.added:
                            raise
                        plan.warnings.append(
                            f"{error}\nWithout {CONTROL_INSTANCE} (control: false in the manifest) the topology has the "
                            "commands of flight only.")
                        capacity = {}
                        break
                    attribute, empty, _ = held[0]
                    setattr(plan, attribute, empty())
            if isinstance(first_error, sims.CommandTableFull):
                full_table = first_error.figures
            if first_error is not None:
                why, _, how = str(first_error).partition("\n")
                why = why.rstrip(".")
                how = f" {how}" if how else ""
                for attribute, _, message in dropping:
                    if held_before[attribute] and not getattr(plan, attribute):
                        plan.warnings.append(message.format(why=why) + how)
            if not plan.sim.added:
                capacity = {}  # reported where simulators add instances, as before

        # ---- Edits to the flight model, by file and position ----
        edits: Dict[Path, List[Tuple[int, int, int, object, str]]] = {}

        def edit(file: Path, line: int, col: int, change, what: str) -> None:
            edits.setdefault(file, []).append((line, col, len(edits.get(file, [])), change, what))

        for sub in plan.substitutions:
            edit(sub.instance.file, sub.instance.type_line, sub.instance.type_col,
                 lambda text, sub=sub: patch_instance(text, sub), f"instance {sub.instance.name}")
        added_instances = ([SETUP_INSTANCE] + ([CONTROL_INSTANCE] if manifest.control_enabled else [])
                           + ([sim_tlm.INSTANCE] if plan.sim_channels else [])
                           + ([model_tlm.INSTANCE] if plan.model_channels else [])
                           + ([model_cmd.INSTANCE] if plan.model_control else [])
                           + ([endpoint_cmd.INSTANCE] if plan.endpoint_control else [])
                           + [item.instance for item in plan.forwards])
        if topology.packet_sets:
            # Named relative to the topology's module, as the topology's own packets are: a
            # topology that shares its module's name would capture a fully qualified name
            channels = ([f"{CONTROL_INSTANCE}.{c}" for c in model.components[CONTROL_COMPONENT].channels]
                        if manifest.control_enabled else [])
            channels += [f"{model_tlm.INSTANCE}.{c.name}" for c in plan.model_channels]
            channels += [f"{sim_tlm.INSTANCE}.{name}" for name in plan.sim_channels.channel_names()]
            channels += [f"{item.instance}.{name}" for item in plan.forwards for name in item.channel_names()]
            # Channels of replaced drivers that the surrogate lacks (a UART's byte counts, say)
            dropped = [f"{sub.instance.name}.{c}" for sub in plan.substitutions
                       for c in sorted(set(sub.original.channels) - set(sub.surrogate.channels))]
            if channels or dropped:
                for file, line, col in topology.packet_sets:
                    edit(file, line, col,
                         lambda text, line=line, col=col: patch_packets(text, line, col, channels, dropped),
                         "telemetry packets")
        for file, line, col, change, what in port_edits(plan, model, topology):
            edit(file, line, col, change, what)
        if plan.sim.health_pattern is not None:
            pattern = plan.sim.health_pattern
            edit(pattern.file, pattern.source_line, pattern.source_col,
                 lambda text: pin_pattern_targets(text, pattern, plan.sim.health_targets, topology), "health connections")

        # ---- Files outside Top: their modules are replaced by patched copies ----
        replaced: Dict[Path, ReplacedModule] = {}
        for file, changes in edits.items():
            if file in top_fpp or file.parent == top_dir:
                continue
            what = changes[0][4]
            root = owner(file)
            directory = module_dir(file, root) if root is not None else None
            if directory is None or directory == root:
                raise WstsError(
                    f"{what} is defined in {file}, which is not inside a module directory of "
                    "the framework, a library or the project: there is no module to replace with a patched copy"
                )
            if root in (toolkit_fpp_root, *sim_roots):
                raise WstsError(f"{what} is defined in {file}, inside the simulation sources: change it there")
            module = replaced.setdefault(directory, ReplacedModule(directory, root, directory.relative_to(root).as_posix()))
            if file not in module.files:
                module.files.append(file)
        for module in replaced.values():
            if (module.relative == deployment_path or deployment_path.startswith(module.relative + "/")
                    or module.relative.startswith(deployment_path + "/")
                    or sum(1 for other in replaced.values() if other.relative == module.relative) > 1):
                raise WstsError(
                    f"cannot place the patched copy of {module.original}: its path '{module.relative}' is already "
                    "taken in the overlay"
                )

        # ---- Write the overlay ----
        # A sandbox of the files of flight software inside the generated directory is kept, and
        # must not share a name with what the overlay writes
        sandbox_name = sandbox_top(manifest.files_sandbox, final_output)
        owned = _OWNED_TOP_NAMES | {deployment_path.split("/")[0]} | {m.relative.split("/")[0] for m in replaced.values()}
        if sandbox_name is not None and (sandbox_name in owned or sandbox_name.startswith(("build-", hostcheck.HOST_FILE + "."))):
            raise WstsError(f"files.sandbox '{manifest.files_sandbox}' is relative to the generated directory "
                            f"{final_output}, and '{sandbox_name}' there is written by generate or cleared by run: "
                            "choose another name (./wsts-files)")
        if output.exists():
            for child in output.iterdir():
                if child.name.startswith("build-") or child.name == "wsts-logs" or child.name.startswith(hostcheck.HOST_FILE + "."):
                    continue  # keep the build cache (regeneration is incremental) and run logs
                if child.name == sandbox_name:
                    continue  # and the files of flight software
                shutil.rmtree(child) if child.is_dir() else child.unlink()
        out_top = output / deployment_path / top_name
        out_top.mkdir(parents=True, exist_ok=True)
        (output / fpp.GENERATED_MARKER).write_text("Generated by fprime-wsts. Safe to delete and regenerate.\n")

        texts: Dict[Path, str] = {}

        patchable = {f for module in replaced.values() for f in module.files}

        def text_of(path: Path) -> str:
            if path not in texts:
                if path.parent != top_dir and path not in patchable:
                    raise WstsError(f"{path} needs patching but is outside {top_dir}")
                texts[path] = path.read_text()
            return texts[path]

        for f in top_fpp:
            text_of(f)
        # Bottom-up within each file, so that positions taken from the FPP model stay valid
        for file, changes in edits.items():
            for _, _, _, change, _ in sorted(changes, key=lambda c: c[:3], reverse=True):
                texts[file] = change(text_of(file))
        # Last, because it is found from the topology's own position: the WSTS instances at
        # the top of its body, the simulators at the end
        texts[topology.file] = patch_topology(
            text_of(topology.file), topology, added_instances, sims.render_block(plan.sim, topology) if plan.sim.added else "")

        patched_fpp: List[Path] = []
        for path in sorted(top_dir.iterdir()):
            if path.suffix not in (".fpp", ".fppi"):
                continue
            target = out_top / path.name
            target.write_text(reroute_includes(
                texts.get(path, path.read_text()), top_dir, final_output / deployment_path / top_name))
            if path in top_fpp:
                patched_fpp.append(target)
        instances_file = out_top / "wsts_instances.fpp"
        instances_file.write_text(render_instances(plan, manifest))
        patched_fpp.append(instances_file)

        # Patched copies of modules outside Top, at the same path below the overlay as the
        # original has below its root: generated code and module names come out the same
        copy_of: Dict[Path, Path] = {}  # patched copy -> original
        for module in replaced.values():
            target_dir = output / module.relative
            target_dir.mkdir(parents=True, exist_ok=True)
            for path in sorted(module.original.iterdir()):
                if path in module.files:
                    (target_dir / path.name).write_text(texts[path])
                    copy_of[target_dir / path.name] = path
                elif path.suffix == ".fppi":
                    shutil.copy(path, target_dir / path.name)  # included relative to the FPP file

        # Wsts.SimRegister with the ports of a flight component: a module of the overlay each
        adapted_fpp = [registers.write(item, output, model.port_defs) for item in plan.adapted.values()]
        # The channels of the models' registers: a component written for this deployment
        if plan.model_channels:
            adapted_fpp.append(model_tlm.write(plan.model_channels, output))
        if plan.sim_channels:
            adapted_fpp.append(sim_tlm.write(plan.sim_channels, output))
        if plan.model_control:
            adapted_fpp.append(model_cmd.write(plan.model_control, output))
        if plan.endpoint_control:
            adapted_fpp.append(endpoint_cmd.write(plan.endpoint_control, output))
        if plan.forwards:
            adapted_fpp.append(forwarding.write(plan.forwards, output, own_enums(plan)))

        # ---- Validate the patched model and find what it needs ----
        post_candidates = [c for c in candidates if c not in set(top_fpp) and c not in patchable] + list(copy_of) + adapted_fpp
        fpp.locate_defs(work, post_candidates)
        # From here on a patched copy stands for its original: it is built in its place
        closure = [copy_of.get(f, f) for f in fpp.depend(work, patched_fpp)]
        check_files = [next((copy for copy, original in copy_of.items() if original == f), f) for f in closure]
        try:
            fpp.check(work, check_files + patched_fpp)
        except WstsError as error:
            raise WstsError(f"the generated topology does not pass fpp-check:\n{error}") from None
        if plan.sim.added or any(sub.port_map for sub in plan.substitutions):
            # The flight topology's own connections must be exactly where they were
            patched_model = fpp.analyze(work, check_files + patched_fpp)
            sims.verify_flight_connections(
                topology, patched_model.topologies[topology.name],
                {sub.instance.name for sub in plan.substitutions if sub.port_map})

    # ---- Project modules the simulated deployment builds ----
    # A file belongs to the deepest root that contains it: the framework is often checked
    # out inside the project, and a project may itself live inside a library's repository.
    excluded = {manifest.resolve(d, project_root) for d in manifest.exclude_subdirectories}
    found_modules: Dict[Path, None] = {}
    for f in closure:
        if owner(f) != project_root or output in f.parents or final_output in f.parents:
            continue
        directory = module_dir(f, project_root)
        if directory is None:
            plan.warnings.append(f"{f} is not inside a module directory; it will not be built")
        elif directory != top_dir and directory not in excluded:
            found_modules[directory] = None
    extra_dirs = [manifest.resolve(extra, project_root) for extra in manifest.extra_subdirectories]
    # Every configuration file that is overridden, whatever its kind, and which directory
    # registers it
    all_overrides, _ = fpp.find_config_overrides(config_roots, ("",), skip=elsewhere)
    supplies: Dict[Path, Set[str]] = {}
    overrides_of: Dict[Path, Set[str]] = {}
    for override in all_overrides:
        for cmake, _ in override.suppliers:
            supplies.setdefault(cmake.parent, set()).add(override.name)
        for cmake, _ in override.overriders:
            overrides_of.setdefault(cmake.parent, set()).add(override.name)
    # A module with CONFIGURATION_OVERRIDES has to be registered after the configuration
    # it replaces, which may itself be a project module. A module that another one adds
    # itself is registered with that one, and is not added here.
    overriding_dirs = {o.winner.parent for o in config_overrides}
    order = flight_cmake.order_modules(
        [*found_modules, *[d for d in extra_dirs if d not in found_modules]], overriding_dirs,
        supplies, overrides_of, project_root, excluded, last=[d for d in extra_dirs if d not in found_modules])
    module_dirs: Dict[Path, None] = {d: None for d in order.roots}
    built_project_dirs = {member for members in order.members.values() for member in members} | {top_dir, deployment_dir}

    # ---- Libraries the simulated deployment builds ----
    # A library is kept when the patched model uses one of its files, or when it supplies a
    # configuration file that a module of this build overrides: F Prime rejects an override
    # of a file that no configuration module supplies.
    libraries = {"kept": [], "dropped": []}
    flight_libraries = list(dict.fromkeys(settings.library_locations))
    named_keep = {lib for lib in flight_libraries if any(manifest.resolve(k, project_root) == lib for k in manifest.keep_libraries)}
    named_drop = {lib for lib in flight_libraries if any(manifest.resolve(k, project_root) == lib for k in manifest.drop_libraries)}
    used_libraries = {lib for lib in flight_libraries if any(owner(f) == lib for f in closure)}
    kept_libraries = {lib for lib in flight_libraries if (lib in used_libraries or lib in named_keep) and lib not in named_drop}
    kept_for_config: Dict[Path, List[Tuple[fpp.ConfigOverride, Path, Path]]] = {}  # library -> (override, supplied file, overriding module)

    def registered(cmake: Path) -> bool:
        """Whether a CMake file that registers configuration is read by the simulated build"""
        root = owner(cmake)
        if root == project_root:
            return cmake.parent in built_project_dirs
        return root in kept_libraries or root not in flight_libraries

    while True:
        added = False
        for override in all_overrides:
            overriders = [cmake for cmake, _ in override.overriders if registered(cmake)]
            if not overriders or any(registered(cmake) for cmake, _ in override.suppliers):
                continue
            for cmake, supplied in override.suppliers:
                library = owner(cmake)
                if library not in flight_libraries:
                    continue
                if library in named_drop:
                    raise WstsError(
                        f"libraries.drop names {library}, but that library supplies the configuration file "
                        f"{override.name} ({supplied}), which {overriders[0].parent} overrides with "
                        "CONFIGURATION_OVERRIDES. F Prime stops when an override replaces a file that no "
                        "configuration module supplies, so the simulated build needs the library. Remove it from "
                        "libraries.drop: a platform library's library.cmake usually registers its configuration "
                        "and then stops on a host (restrict_platforms). To build without it, leave the overriding "
                        f"module out as well, with\n  cmake:\n    exclude_subdirectories: [{_rel(overriders[0].parent, project_root)}]"
                    )
                kept_for_config.setdefault(library, []).append((override, supplied, overriders[0].parent))
                if library not in kept_libraries:
                    kept_libraries.add(library)
                    added = True
        if not added:
            break
    library_paths: List[Path] = [TOOLKIT_ROOT]
    for library in flight_libraries:
        if library in kept_libraries:
            libraries["kept"].append(str(library))
            if library not in library_paths:
                library_paths.append(library)
        else:
            libraries["dropped"].append(str(library))
    library_paths.append(project_root)
    # Before the simulation project itself, which may build on them
    library_paths += [library for library in sim_libraries if library not in library_paths]
    if sim_root is not None:
        sim_files = sorted({f for f in closure if owner(f) == sim_root and output not in f.parents and final_output not in f.parents})
        if sim_files and sim_library is None:
            raise WstsError(
                f"the simulated deployment uses FPP files from the simulation project {sim_root} "
                f"(for example {sim_files[0]}), but it has no library.cmake to build them. "
                "Add one that calls add_fprime_subdirectory() for each of its modules."
            )
        if sim_library is not None:
            library_paths.append(sim_library)
    # A library that is kept for its configuration alone is read whole by F Prime
    for library in kept_for_config:
        if library in used_libraries:
            continue
        manifest_file = next((f for f in (library / "library.cmake", library / f"{library.name}.cmake") if f.is_file()), None)
        if manifest_file is None:
            continue
        text = manifest_file.read_text(errors="replace")
        # F Prime includes the file, and restrict_platforms() returns from it on another platform:
        # only what comes before such a call is added on the host
        text = re.sub(r"#[^\n]*", "", text)
        guard = _host_restriction(text)
        supplying = {cmake.parent for override, _, _ in kept_for_config[library] for cmake, _ in override.suppliers}
        unguarded: List[Path] = []
        for match in re.finditer(r"add_fprime_subdirectory\s*\(\s*\"?([^\s\")]+)", text if guard is None else text[:guard.start()]):
            target = match.group(1).replace("${CMAKE_CURRENT_LIST_DIR}", str(library))
            if "${" in target:
                continue
            directory = (library / target).resolve()
            if directory in supplying or any(directory in s.parents for s in supplying) or directory in excluded:
                continue
            module_cmake = directory / "CMakeLists.txt"
            if module_cmake.is_file() and _host_restriction(module_cmake.read_text(errors="replace")):
                continue
            unguarded.append(directory)
        if unguarded:
            listing = ", ".join(_rel(d, project_root) for d in unguarded)
            plan.warnings.append(
                f"{_rel(library, final_output)} is built only for the configuration it supplies, and its "
                f"{manifest_file.name} also adds modules that are not restricted to another platform: "
                f"{', '.join(_rel(d, library) for d in unguarded)}. They are configured on the host with the rest. "
                "If they do not configure or build there, leave them out with\n  cmake:\n    exclude_subdirectories: ["
                f"{listing}]\nin the manifest (paths relative to the flight project)."
            )

    # Directories the manifest excludes that the overlay does not add itself: a library, the
    # framework or another module adds them, so the overlay's add_fprime_subdirectory() skips them
    skipped_dirs = sorted(
        d for d in excluded
        if d.is_dir() and (owner(d / "CMakeLists.txt") != project_root
                           or any(d in flight_cmake.added_directories(root) for root in order.roots)))

    # ---- The flight project's own root CMakeLists.txt ----
    flight_root = flight_cmake.read_root(
        project_root, settings.framework_path, manifest.cmake_cache, manifest.defines,
        sim_root or project_root, _rel(project_root / "CMakeLists.txt", final_output))

    # ---- Modules read in their stub variant, or compiled with flags of their own ----
    def build_module(entry: str, key: str) -> Path:
        """A module directory the manifest names, relative to the flight project"""
        directory = manifest.resolve(entry, project_root)
        named = f"{key} in the manifest names '{entry}'"
        if not (directory / "CMakeLists.txt").is_file():
            raise WstsError(
                f"{named} ({directory}), which is not a module directory: there is no CMakeLists.txt in it. Paths "
                f"are relative to the flight project ({project_root}); a module of a library is named through the "
                "library's directory."
            )
        if directory in (deployment_dir, top_dir):
            raise WstsError(f"{named}: the generator writes the deployment's own CMakeLists.txt files and does not "
                            "read the flight ones, so there is nothing to select there")
        if directory in excluded:
            raise WstsError(f"{named}, which cmake.exclude_subdirectories leaves out of the build: remove one of the two entries")
        root = owner(directory / "CMakeLists.txt")
        if root is None:
            raise WstsError(f"{named} ({directory}), which is outside the flight project, its libraries, the framework "
                            "and the simulation project: nothing in the simulated build adds it")
        if root in flight_libraries and root not in kept_libraries:
            raise WstsError(f"{named}, a module of {_rel(root, project_root)}, which is not part of the simulated build: "
                            "the patched model uses nothing of that library. Remove the entry, or keep the library "
                            f"with libraries: {{keep: [{_rel(root, project_root)}]}}")
        return directory

    stub_dirs: List[Path] = list(dict.fromkeys(build_module(entry, "cmake.stub_variants") for entry in manifest.stub_variants))
    hosted_dirs: List[Path] = list(dict.fromkeys(build_module(entry, "cmake.build_on_host") for entry in manifest.build_on_host))
    # ---- Replaced drivers whose modules are still built, for the ports and types of their FPP ----
    # The driver's own sources stay out where they need the target: module directory -> those sources
    types_only: Dict[Path, List[Path]] = {}
    replaced_instances = {sub.instance.name for sub in plan.substitutions}
    as_in_flight = {model.instances[name].component for name in topology.instances if name not in replaced_instances}
    for directory in module_dirs:
        if directory in hosted_dirs or not any(sub.original.file.parent == directory for sub in plan.substitutions):
            continue
        commands = flight_cmake.read_commands((directory / "CMakeLists.txt").read_text(errors="replace"))
        sources = list(dict.fromkeys(f for c in commands if c.name not in hostcheck.UNIT_TEST_COMMANDS and not flight_cmake.off_host(c)
                                     for f in flight_cmake.named_sources(c, directory) if f.is_file()))
        if any(component.file.parent == directory and name in as_in_flight for name, component in model.components.items()):
            continue  # another component of the module runs as in flight
        if _restricted_from_host(next(sub.original for sub in plan.substitutions if sub.original.file.parent == directory), roots):
            types_only[directory] = sources
        else:
            needing = [f for f in sources if hostcheck.for_microcontroller(f)]
            if needing:
                types_only[directory] = needing
    unrestricted_dirs = [d for d in types_only if _restricted_from_host(
        next(sub.original for sub in plan.substitutions if sub.original.file.parent == d), roots)]
    name_roots = [settings.framework_path, *settings.library_locations, project_root, *sim_roots]
    module_flags: Dict[Path, Tuple[str, List[str]]] = {}  # module directory -> (its target, flags)
    for entry, flags in manifest.cxx_flags.items():
        if entry != ALL_MODULES:
            directory = build_module(entry, "cmake.cxx_flags")
            module_flags[directory] = (module_name(directory, name_roots), flags)
    global_flags = manifest.cxx_flags.get(ALL_MODULES, [])

    # What each build root reads on the host, as far as its CMake files say with literal paths
    set_variables = {**flight_root.cache, **manifest.cmake_cache}
    trees: Dict[Path, flight_cmake.BuildTree] = {project_root: flight_cmake.BuildTree()}
    for directory in order.roots:
        trees[project_root].directories.setdefault(directory, project_root / "CMakeLists.txt")
        flight_cmake.read_tree(directory / "CMakeLists.txt", stub_dirs, excluded, trees[project_root], set_variables,
                               hosted=[*hosted_dirs, *unrestricted_dirs])
    unread_roots: List[str] = []
    for library in library_paths:
        start = next((f for f in (library / "library.cmake", library / f"{library.name}.cmake") if f.is_file()), None)
        if library in (TOOLKIT_ROOT, project_root) or start is None:
            continue
        tree = flight_cmake.read_tree(start, stub_dirs, excluded, None, set_variables, hosted=hosted_dirs)
        if tree.unread:
            # A directory is added through a variable: take every module directory below the root
            cmake_file, command = tree.unread[0]
            unread_roots.append(f"{_rel(cmake_file, final_output)}:{command.line}: {command.text}")
            for current, directories, files in os.walk(library):
                here = Path(current)
                directories[:] = sorted(
                    d for d in directories if not d.startswith(("build-", ".")) and d not in ("wsts-logs", "__pycache__")
                    and not (here / d / fpp.GENERATED_MARKER).exists() and (here / d) not in excluded
                    and (here / d) not in roots and not fpp.is_toolkit_checkout(here / d)
                    and not elsewhere(here / d))
                if here != library and "CMakeLists.txt" in files:
                    tree.directories.setdefault(here, start)
                    flight_cmake.read_tree(here / "CMakeLists.txt", stub_dirs, excluded, tree, set_variables, hosted=hosted_dirs)
        trees[library] = tree
    for directory in dict.fromkeys([*stub_dirs, *module_flags]):
        root = owner(directory / "CMakeLists.txt")
        tree = trees.get(root)
        if tree is None or directory in tree.directories:
            continue  # the framework's modules are not followed
        key = "cmake.stub_variants" if directory in stub_dirs else "cmake.cxx_flags"
        if root == project_root:
            listing = ", ".join(_rel(d, project_root) for d in tree.directories) or "none"
            raise WstsError(
                f"{key} in the manifest names '{_rel(directory, project_root)}', which is not a module of the "
                f"simulated build: the patched model uses nothing of it, and no module that is built adds it. "
                f"Modules of the flight project that are built: {listing}. If it holds code without an FPP model "
                "that the deployment needs, add it with cmake.extra_subdirectories."
            )
        raise WstsError(
            f"{key} in the manifest names '{_rel(directory, project_root)}', which {_rel(root, project_root)} does not "
            "add on a Linux host: its library.cmake does not reach that directory (or stops before it with "
            "restrict_platforms()). Modules it adds: "
            + (", ".join(_rel(d, project_root) for d in tree.directories) or "none") + "."
        )
    variants: Dict[Path, flight_cmake.TestingBranches] = {}
    for root, tree in trees.items():
        for directory in tree.directories:
            branches = flight_cmake.testing_branches(directory)
            if branches:
                variants[directory] = branches
    for directory in stub_dirs:
        if directory not in variants and not flight_cmake.testing_branches(directory):
            plan.warnings.append(
                f"cmake.stub_variants lists {_rel(directory, project_root)}, and its CMakeLists.txt has nothing under "
                "if (BUILD_TESTING): the module is built as it would be anyway. If the stub is selected by another "
                "variable, set that one with cmake.cache; if it is selected in a file the module includes, list the "
                "directory whose CMakeLists.txt holds the if()."
            )

    # ---- Hand-written sources ----
    if manifest.topology_sources is not None:
        topology_sources = [manifest.resolve(s, project_root) for s in manifest.topology_sources]
    elif topology_in_deployment:
        topology_sources = []  # the registration's SOURCES are the deployment's: they are main_sources
    else:
        topology_sources = [Path(s).resolve() for s in top_registration.get("SOURCES", [])]
    # A flight driver's module leaves the build when no instance still uses the component
    still_used = {
        model.instances[name].component
        for name in topology.instances
        if name not in {s.instance.name for s in plan.substitutions}
    }
    substituted_modules = set()
    for sub in plan.substitutions:
        if sub.original.name not in still_used:
            substituted_modules.add(module_name(sub.original.file.parent, [settings.framework_path, *settings.library_locations, project_root]))
    def include_path(path: Path) -> str:
        """How C++ includes a file: relative to the deepest build root that holds it"""
        for root in sorted([TOOLKIT_ROOT, *settings.library_locations, project_root, settings.framework_path, *sim_roots], key=lambda r: -len(r.parts)):
            if root in path.parents:
                return path.relative_to(root).as_posix()
        return path.name

    adapted_headers = {item.name: item.header for item in plan.adapted.values()}
    if plan.model_channels:
        adapted_headers[model_tlm.COMPONENT] = model_tlm.HEADER
    if plan.sim_channels:
        adapted_headers[sim_tlm.COMPONENT] = sim_tlm.HEADER
    if plan.model_control:
        adapted_headers[model_cmd.COMPONENT] = model_cmd.HEADER
    if plan.endpoint_control:
        adapted_headers[endpoint_cmd.COMPONENT] = f"{endpoint_cmd.DIRECTORY}/{endpoint_cmd.COMPONENT_BASE}.hpp"
    for item in plan.forwards:
        adapted_headers[item.component] = f"{forwarding.DIRECTORY}/{item.component_base}.hpp"

    def header_of(component: fpp.Component) -> str:
        if component.name in adapted_headers:
            return adapted_headers[component.name]  # in the overlay, which is a build root
        return include_path(component.file.with_suffix(".hpp"))

    # Flight code includes the headers of the drivers it configures: a subtopology's
    # SubtopologyTopologyDefs.hpp for a type it needs, Main.cpp through the TopologyDefs. For
    # every replaced component no instance still uses, a header at the same include path
    # gives the surrogate instead. Not when the component is still used: that would shadow
    # the real header.
    driver_headers: List[dict] = []
    standin_files: Dict[str, str] = {}
    standin_modules: List[str] = []
    for sub in plan.substitutions:
        if sub.original.name in still_used or any(h["component"] == sub.original.name for h in driver_headers):
            continue
        component_dir = sub.original.file.parent
        include_dir = include_path(component_dir / "x").rpartition("/")[0]
        if not include_dir:
            continue  # the component is at a build root: no include path to stand at
        surrogate_include = header_of(sub.surrogate)
        names = driver_header_names(sub.original)
        for name in names:
            standin_files[f"{include_dir}/{name}"] = render_driver_header(f"{include_dir}/{name}", sub, surrogate_include)
        autocoded = f"{include_dir}/{sub.original.name.rpartition('.')[2]}ComponentAc.hpp"
        standin_files[autocoded] = render_driver_autocoded_header(autocoded, sub, f"{include_dir}/{names[0]}")
        standin_modules.append(module_name(component_dir, [settings.framework_path, *settings.library_locations, project_root]))
        driver_headers.append({"component": sub.original.name, "surrogate": sub.surrogate.name,
                               "headers": [f"{include_dir}/{name}" for name in names] + [autocoded]})
    on_samd21 = any((library / samd.HEADER).is_file() for library in kept_libraries)
    if on_samd21:
        standin_files.update(samd.headers(samd.scan(
            [top_dir, deployment_dir, *module_dirs, *(f.parent for f in top_fpp)], [*topology_sources])))
    # A project with drivers of its own hands them the device's peripherals by name
    standin_files.update(samd.device_headers(
        [top_dir, deployment_dir, *module_dirs, *(f.parent for f in top_fpp), *(sub.original.file.parent for sub in plan.substitutions)],
        [*topology_sources]))
    for relative, text in standin_files.items():
        target = output / STANDIN_DIR / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    top_depends = [d for d in top_registration.get("DEPENDS", []) if d not in substituted_modules and "${" not in d]
    top_depends += [d for d in manifest.extra_depends if d not in top_depends]
    if "Wsts_Core" not in top_depends:
        top_depends.append("Wsts_Core")

    deployment_registration = read_registration(
        deployment_dir / "CMakeLists.txt",
        fpp.deployment_function(deployment_dir / "CMakeLists.txt") or "register_fprime_deployment")
    main_spec = manifest.main
    if main_spec.sources is not None:
        main_sources = [manifest.resolve(s, project_root) for s in main_spec.sources]
    else:
        main_sources = [Path(s).resolve() for s in deployment_registration.get("SOURCES", [])]
    generated_main = main_spec.generate
    if not generated_main and not any(re.search(r"\bmain\s*\(", s.read_text(errors="replace")) for s in main_sources if s.is_file()):
        raise WstsError(
            f"deployment {deployment} has no main(): its entry point is started by the target OS. "
            "Add to the manifest:\n  main:\n    generate: true\n    declarations: <C++ declarations>\n"
            "    start: <C++ expression that starts the deployment>\n    stop: <C++ expression that stops it>"
        )
    for source in topology_sources + main_sources:
        if not source.is_file():
            raise WstsError(f"source file not found: {source}")

    # ---- Emit build files and generated code ----
    (out_top / "WstsCompat.hpp").write_text(render_compat(plan, model, manifest, header_of))
    (out_top / "WstsSetup.cpp").write_text(
        render_setup(plan, manifest, "/".join(p for p in (deployment_path, top_name, f"{topology.base_name}TopologyAc.hpp") if p))
    )
    out_deployment = output / deployment_path

    def cmake_path(path: Path) -> str:
        return '"${CMAKE_CURRENT_LIST_DIR}/' + _rel(path, cmake_path.base) + '"'

    # Relative to where the files will finally live, which differs from `output` under --check
    cmake_path.base = final_output / deployment_path / top_name
    # Inputs of autocoders the flight project registers (sequences, say): the module hands them on as they are
    other_inputs = [Path(f).resolve() for f in top_registration.get("AUTOCODER_INPUTS", [])
                    if not f.endswith(".fpp") and "${" not in f]
    top_cmake = [
        "# Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.",
        "register_fprime_module(",
        "    AUTOCODER_INPUTS",
        *[f'        "${{CMAKE_CURRENT_LIST_DIR}}/{f.name}"' for f in patched_fpp],
        *[f"        {cmake_path(f)}" for f in other_inputs],
        "    SOURCES",
        *[f"        {cmake_path(s)}" for s in topology_sources],
        '        "${CMAKE_CURRENT_LIST_DIR}/WstsSetup.cpp"',
        "    DEPENDS",
        *[f"        {d}" for d in top_depends],
        ")",
        "# Flight topology code is compiled against the surrogates through this header",
        'target_compile_options(${FPRIME_CURRENT_MODULE} PRIVATE -include "${CMAKE_CURRENT_LIST_DIR}/WstsCompat.hpp")',
        "",
    ]
    if not topology_in_deployment:
        (out_top / "CMakeLists.txt").write_text("\n".join(top_cmake))

    cmake_path.base = final_output / deployment_path
    if generated_main:
        stop = f"    {main_spec.stop};" if main_spec.stop else ""
        (out_deployment / "WstsMain.cpp").write_text(
            MAIN_TEMPLATE.format(declarations=main_spec.declarations.strip(), start=main_spec.start, stop=stop)
        )
    deployment_sources = [f"        {cmake_path(s)}" for s in main_sources]
    if generated_main:
        deployment_sources.append('        "${CMAKE_CURRENT_LIST_DIR}/WstsMain.cpp"')
    deployment_depends = [
        d for d in deployment_registration.get("DEPENDS", [])
        if not (top_module and d.endswith(top_module)) and d not in substituted_modules and "${" not in d
    ]
    if topology_in_deployment:
        # One module is both: the model, the set-up and the flight main() are registered together, as in flight
        deployment_sources = [*deployment_sources, *[f"        {cmake_path(s)}" for s in topology_sources],
                              '        "${CMAKE_CURRENT_LIST_DIR}/WstsSetup.cpp"']
        combined_depends = [d for d in [*top_depends, *deployment_depends] if d not in ("${FPRIME_CURRENT_MODULE}",)]
        combined_depends = list(dict.fromkeys(combined_depends))
        deployment_cmake = [
            "# Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.",
            "register_fprime_deployment(",
            "    AUTOCODER_INPUTS",
            *[f'        "${{CMAKE_CURRENT_LIST_DIR}}/{f.name}"' for f in patched_fpp],
            *[f"        {cmake_path(f)}" for f in other_inputs],
            "    SOURCES",
            *deployment_sources,
            "    DEPENDS",
            *[f"        {d}" for d in combined_depends],
        ]
    else:
        deployment_cmake = [
            "# Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.",
            f'add_fprime_subdirectory("${{CMAKE_CURRENT_LIST_DIR}}/{top_name}/")',
            "",
            "register_fprime_deployment(",
            "    SOURCES",
            *deployment_sources,
            "    DEPENDS",
            f"        ${{FPRIME_CURRENT_MODULE}}{top_module}",
            *[f"        {d}" for d in deployment_depends],
        ]
    framework_settings = [c.text for c in flight_cmake.deployment_settings(deployment_dir / "CMakeLists.txt")]
    if framework_settings:
        at = next(i for i, line in enumerate(deployment_cmake) if line.startswith("register_fprime_deployment("))
        deployment_cmake[at:at] = ["# Set for the framework in the flight deployment's CMakeLists.txt", *framework_settings, ""]
    heap_overrides = {file: found for file in main_sources for found in [heap_operators(file)] if found}
    heap_cmake: List[str] = []
    for number, (file, found) in enumerate(heap_overrides.items(), 1):
        header = f"WstsHeap{number if number > 1 else ''}.hpp"
        (out_deployment / header).write_text(HEAP_HEADER.format(
            file=file.name, declarations="\n".join(
                f'{declaration} __asm__("wstsFlightHeap{number}_{at}");' for at, declaration in enumerate(found, 1))))
        heap_cmake += [
            f"# {file.name} defines the global operators of the heap for a target without one: its own only, here",
            f'set_source_files_properties({cmake_path(file)} TARGET_DIRECTORY ${{FPRIME_CURRENT_MODULE}} PROPERTIES',
            f'    COMPILE_OPTIONS "-include;${{CMAKE_CURRENT_LIST_DIR}}/{header}")']
    # After v4.4 the framework's Os implementations are selected when it compiles, for the whole build:
    # a configuration module chooses them (Wsts/Os/Selection), and a deployment may not
    os_for_build = not (settings.framework_path / "Os" / "Delegate.hpp").is_file()
    deployment_cmake += [
        *([] if os_for_build else [
            "    # The queue of the framework, counting the messages that are outstanding: how the",
            "    # simulation knows that flight software has finished what a tick caused",
            "    CHOOSES_IMPLEMENTATIONS",
            "        Wsts_Os_Queue",
            "        Wsts_Os_RawTime",
            "        Wsts_Os_Task",
            "    # The file system of the framework, with every path of flight software mapped into the",
            "    # sandbox of the run: `files.sandbox` in the manifest, or the files directory of the run",
            "        Wsts_Os_File",
        ]),
        ")",
        *(["# Flight topology code is compiled against the surrogates through this header",
           'target_compile_options(${FPRIME_CURRENT_MODULE} PRIVATE -include "${CMAKE_CURRENT_LIST_DIR}/WstsCompat.hpp")']
          if topology_in_deployment else []),
        *(["# Autocoders of a library write code into the topology that the library calls back: linked whole, as in flight",
           "set_property(TARGET ${FPRIME_CURRENT_MODULE}",
           f'    PROPERTY "LINK_LIBRARY_OVERRIDE_${{FPRIME_CURRENT_MODULE}}{top_module}" WHOLE_ARCHIVE)']
          if flight_root.autocoders and not topology_in_deployment else []),
        *heap_cmake,
        "# Flight software's wall clock, never the host's: what clock_settime() and its kin set moves",
        "# the simulation's clock instead (Wsts/Os/HostClock.cpp, whose link options wrap them)",
        "if (TARGET Wsts_Os_HostClock)",
        '    target_link_libraries(${FPRIME_CURRENT_MODULE} PRIVATE "$<LINK_LIBRARY:WHOLE_ARCHIVE,Wsts_Os_HostClock>")',
        "endif()",
        *(["# The processor's reset, by the hardware layer of fprime-samd: the simulated computer's (Wsts/Samd21/Reset)",
           "if (TARGET Wsts_Samd21_Reset)",
           "    target_link_libraries(${FPRIME_CURRENT_MODULE} PRIVATE Wsts_Samd21_Reset)",
           "endif()"] if on_samd21 else []),
        *(["# What flight software takes from the heap, counted (`memory` in the manifest)",
           'target_link_libraries(${FPRIME_CURRENT_MODULE} PRIVATE "$<LINK_LIBRARY:WHOLE_ARCHIVE,Wsts_Heap>")']
          if manifest.memory else []),
        *[line for shim in manifest.shims for line in (
            f"# The {SHIM_NAMES[shim]} {'' if shim == CORTEX_M else 'API '}shim (`shims` in the manifest), whole: any module may call it, whatever the",
            "# order in which the static libraries are linked",
            f'target_link_libraries(${{FPRIME_CURRENT_MODULE}} PRIVATE "$<LINK_LIBRARY:WHOLE_ARCHIVE,Wsts_{SHIM_NAMES[shim]}>")')],
        "",
    ]
    (out_deployment / "CMakeLists.txt").write_text("\n".join(deployment_cmake))
    for config in ("fprime-gds.yml", "gds.ini"):
        if (deployment_dir / config).is_file():
            shutil.copy(deployment_dir / config, out_deployment / config)

    # Paths are written relative to where the overlay will live so it can be checked in
    def rel(path: Path) -> str:
        return _rel(path, final_output)

    for module in replaced.values():
        final_dir = final_output / module.relative
        (output / module.relative / "CMakeLists.txt").write_text(
            render_replaced_cmake(module, _rel(module.original, final_dir), substituted_modules))
    def cmake_file(path: Path) -> str:
        return '"${CMAKE_CURRENT_LIST_DIR}/' + rel(path) + '"'

    plan.warnings += flight_root.warnings

    redirect: List[str] = []
    if includes["early"]:
        redirect += ["", "# From `cmake.include_early` in the manifest: before any framework or library module exists",
                     *[f"include({cmake_file(file)})" for file in includes["early"]]]
    if flight_root.autocoders:
        redirect += ["", "# Carried over from the flight project's CMakeLists.txt: autocoders of its libraries",
                     *flight_root.autocoders]
    if hosted_dirs or unrestricted_dirs:
        redirect += HOST_MODULES.format(
            origin="From `cmake.build_on_host` in the manifest" if hosted_dirs else "Drivers that are replaced, and whose FPP others use",
            why="cmake.build_on_host" if not unrestricted_dirs else "for its ports and types" if not hosted_dirs
            else "cmake.build_on_host, or for its ports and types",
            modules="\n".join(f"    {cmake_file(d)}" for d in [*hosted_dirs, *unrestricted_dirs])).rstrip("\n").split("\n")
    if replaced or deferred_modules or skipped_dirs or stub_dirs:
        redirect += REDIRECT_TEMPLATE.format(
            originals="\n".join(f'    "${{CMAKE_CURRENT_LIST_DIR}}/{rel(m.original)}"' for m in replaced.values()),
            copies="\n".join(f'    "${{CMAKE_CURRENT_LIST_DIR}}/{m.relative}"' for m in replaced.values()),
            deferred_sets=DEFERRED_SETS.format(
                modules="\n".join(f"    {cmake_file(d)}" for d in deferred_modules)) if deferred_modules else "",
            deferred_check=DEFERRED_CHECK if deferred_modules else "",
            excluded_sets=EXCLUDED_SETS.format(
                modules="\n".join(f"    {cmake_file(d)}" for d in skipped_dirs)) if skipped_dirs else "",
            excluded_check=EXCLUDED_CHECK if skipped_dirs else "",
            stub_sets=STUB_SETS.format(modules="\n".join(f"    {cmake_file(d)}" for d in stub_dirs)) if stub_dirs else "",
            stub_check=STUB_CHECK if stub_dirs else "",
            duplicate_check=DUPLICATE_CHECK,
        ).rstrip("\n").split("\n")
    elif includes["early"] or hosted_dirs or unrestricted_dirs:
        redirect.append("fprime_setup_included_code()")
    elif flight_root.autocoders:
        redirect.append("fprime_setup_included_code()")
    own_setup = bool(replaced or deferred_modules or skipped_dirs or stub_dirs or includes["early"] or hosted_dirs or unrestricted_dirs
                     or flight_root.autocoders)
    if flight_root.defines_late:
        redirect += [
            "",
            "# Carried over from the flight project's CMakeLists.txt, which makes these definitions after F Prime is",
            "# read: they reach the modules added from here on, as in flight",
            f"add_compile_definitions({' '.join(flight_root.defines_late)})",
        ]
    after_modules: List[str] = []
    platform_config = host_platform_config(
        [r for r in config_roots if r in flight_roots], settings.framework_path, elsewhere)
    if platform_config is not None:
        directory = output / PLATFORM_CONFIG_DIR
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "PlatformCfg.fpp").write_text(platform_config.text)
        (directory / "CMakeLists.txt").write_text(PLATFORM_CONFIG_CMAKE)
        after_modules += [
            "",
            "# The flight project's handle sizes are those of its target: larger here, for the host's",
            f'add_fprime_subdirectory("${{CMAKE_CURRENT_LIST_DIR}}/{PLATFORM_CONFIG_DIR}")',
        ]
    if deferred_modules:
        after_modules += [
            "",
            "# Configuration overrides of the simulation: registered after the flight project's, so that",
            "# where both replace a file the simulation's is the one built",
            "set(WSTS_ADDING_DEFERRED ON)",
            *[f"add_fprime_subdirectory({cmake_file(d)})" for d in deferred_modules],
        ]
    if stub_dirs:
        after_modules += STUB_VERIFY.rstrip("\n").split("\n")
    if module_flags:
        after_modules += [
            "",
            "# From `cmake.cxx_flags` in the manifest: flags for the C++ sources of one module",
        ]
        for directory, (target, flags) in module_flags.items():
            options = " ".join(f'"$<$<COMPILE_LANGUAGE:CXX>:SHELL:{flag}>"' for flag in flags)
            after_modules += [
                f"if (TARGET {target})",
                f"    get_target_property(WSTS_MODULE_TYPE {target} TYPE)",
                '    if (WSTS_MODULE_TYPE STREQUAL "INTERFACE_LIBRARY")',
                f'        message(WARNING "[WSTS] cmake.cxx_flags: {target} compiles nothing itself; its flags are not used")',
                "    else()",
                f"        target_compile_options({target} PRIVATE {options})",
                "    endif()",
                "else()",
                f'    message(FATAL_ERROR "[WSTS] cmake.cxx_flags in the manifest names {_rel(directory, project_root)}, and the '
                f'build has no target {target} for it. If the module registers under another name, set its flags with '
                'target_compile_options() in a file named under cmake.include.")',
                "endif()",
            ]
    if types_only:
        after_modules += [
            "",
            "# Modules of replaced drivers, built for the ports and types that their FPP defines: without the",
            "# driver's own sources, which need the target",
        ]
        for directory, sources in types_only.items():
            target = module_name(directory, name_roots)
            after_modules += [
                f"if (TARGET {target})",
                f"    get_target_property(WSTS_SOURCES {target} SOURCES)",
                *[f'    list(FILTER WSTS_SOURCES EXCLUDE REGEX "(^|/){re.escape(f.relative_to(directory).as_posix() if directory in f.parents else f.name)}$")'.replace("\\", "\\\\")
                  for f in sources],
                f'    set_target_properties({target} PROPERTIES SOURCES "${{WSTS_SOURCES}}")',
                "endif()",
            ]
    if standin_modules:
        after_modules += [
            "",
            f"# Headers of replaced flight drivers resolve to stand-ins ({STANDIN_DIR}/). A driver module that is",
            "# still part of this build compiles against its own header.",
            f"foreach (WSTS_MODULE IN ITEMS {' '.join(sorted(set(standin_modules)))})",
            "    if (TARGET ${WSTS_MODULE})",
            "        get_target_property(WSTS_MODULE_TYPE ${WSTS_MODULE} TYPE)",
            '        if (NOT WSTS_MODULE_TYPE STREQUAL "INTERFACE_LIBRARY")',
            f"            target_compile_definitions(${{WSTS_MODULE}} PRIVATE {FLIGHT_DRIVER_MACRO})",
            "        endif()",
            "    endif()",
            "endforeach()",
        ]
    if includes["late"]:
        after_modules += [
            "",
            "# From `cmake.include` in the manifest: every flight, library and simulation module exists by now",
            *[f"include({cmake_file(file)})" for file in includes["late"]],
            "",
        ]

    defines = ["WSTS_SIM=1", *manifest.defines]
    root_cmake = [
        "# Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.",
        "#",
        f"# Simulated build of {topology.name}. Flight components are built from the original",
        "# project; hardware-facing instances are replaced by WSTS surrogates.",
        "cmake_minimum_required(VERSION 3.26)",
        f"project({deployment}Sim VERSION 1.0.0 LANGUAGES C CXX)",
        "",
        f"add_compile_definitions({' '.join(defines)})",
        *(["# Carried over from the flight project's CMakeLists.txt",
           f"add_compile_definitions({' '.join(flight_root.defines_early)})"] if flight_root.defines_early else []),
        *(["# The Cortex-M shim (`shims` in the manifest): instructions of the target in inline assembly mean what they",
           "# do for the simulation. In front of every C and C++ source, since assembly includes nothing itself",
           'add_compile_options("$<$<COMPILE_LANGUAGE:C,CXX>:SHELL:-include '
           f'\\"${{CMAKE_CURRENT_LIST_DIR}}/{rel(SHIM_INCLUDE[CORTEX_M] / "wsts-cortex-m.h")}\\">")']
          if CORTEX_M in manifest.shims else []),
        *(["# `memory` in the manifest: every function of flight software tells as it is entered and left, and",
           "# Wsts/Core/Memory.hpp adds up what each takes on the chip",
           "if(NOT CMAKE_CXX_COMPILER_ID STREQUAL \"GNU\")",
           "    message(FATAL_ERROR \"`memory` in the WSTS manifest needs GCC: other compilers cannot leave the "
           "simulation's own functions out (-finstrument-functions-exclude-file-list)\")",
           "endif()",
           f'add_compile_options("$<$<COMPILE_LANGUAGE:C,CXX>:{memory.COMPILE_OPTIONS}>")'] if manifest.memory else []),
        *(["# `cpu` in the manifest: every basic block of flight software tells that it is run, and Wsts/Core/Processor.hpp",
           "# makes simulated time of it",
           "if(NOT CMAKE_CXX_COMPILER_ID STREQUAL \"GNU\")",
           "    message(FATAL_ERROR \"`cpu` in the WSTS manifest needs GCC (-fsanitize-coverage=trace-pc)\")",
           "endif()",
           f'add_compile_options("$<$<COMPILE_LANGUAGE:C,CXX>:{processor.COMPILE_OPTIONS}>")'] if manifest.cpu else []),
        *[line for shim in manifest.shims if shim != CORTEX_M for line in (
            f"# The {SHIM_NAMES[shim]} API shim (`shims` in the manifest): {SHIM_EXAMPLES[shim]}, ... for every module,",
            "# found after the directories of the build's own",
            f'include_directories(AFTER "${{CMAKE_CURRENT_LIST_DIR}}/{rel(SHIM_INCLUDE[shim])}")')],
        *(["# Headers that stand in for those of replaced flight drivers: found before the originals",
           f'include_directories(BEFORE "${{CMAKE_CURRENT_LIST_DIR}}/{STANDIN_DIR}")'] if standin_files else []),
        *(["# From `cmake.cxx_flags` in the manifest: for every C++ source of this build",
           f'string(APPEND CMAKE_CXX_FLAGS " {" ".join(global_flags)}")'] if global_flags else []),
        *(['string(APPEND CMAKE_C_FLAGS " -m32")',
           'string(APPEND CMAKE_CXX_FLAGS " -m32")',
           'string(APPEND CMAKE_EXE_LINKER_FLAGS " -m32")'] if manifest.bits == 32 else []),
        *(["# From `cmake.cache` in the manifest. Set before F Prime reads the libraries; a value given on the",
           "# command line (-D) takes precedence.",
           *[f'set({name} "{";".join(values)}" CACHE STRING "Set by fprime-wsts from cmake.cache in the manifest")'
             for name, values in manifest.cmake_cache.items()]] if manifest.cmake_cache else []),
        *(["# Carried over from the flight project's CMakeLists.txt, which sets them before F Prime is read.",
           "# `cmake.cache` in the manifest takes precedence, and so does -D on the command line.",
           *[f'set({name} "{";".join(values)}" CACHE STRING "{flight_cmake.CACHE_HELP}")'
             for name, values in flight_root.cache.items()]] if flight_root.cache else []),
        *(["# The framework's and the libraries' modules are added below, once the redirection is set up",
           "set(FPRIME_INCLUDE_FRAMEWORK_CODE OFF)"] if own_setup else []),
        *(OUTSIDE_SUBDIRECTORY.strip("\n").split("\n") if any(
            flight_cmake.adds_outside(file) for library in library_paths if library not in (TOOLKIT_ROOT, project_root)
            for file in (library / "library.cmake", library / f"{library.name}.cmake")) else []),
        f'find_package(FPrime REQUIRED PATHS "${{CMAKE_CURRENT_LIST_DIR}}/{rel(settings.framework_path)}/cmake")',
        *redirect,
        "",
        *(["",
           f"# {registers.SURROGATE} with the port names and types of the flight components it stands in for",
           *[f'add_fprime_subdirectory("${{CMAKE_CURRENT_LIST_DIR}}/{item.directory}")' for item in plan.adapted.values()]]
          if plan.adapted else []),
        *(["",
           "# The simulation's own telemetry: bus traffic, timing, links",
           f'add_fprime_subdirectory("${{CMAKE_CURRENT_LIST_DIR}}/{sim_tlm.DIRECTORY}")']
          if plan.sim_channels else []),
        *(["",
           "# The registers of the device models, as telemetry",
           f'add_fprime_subdirectory("${{CMAKE_CURRENT_LIST_DIR}}/{model_tlm.DIRECTORY}")']
          if plan.model_channels else []),
        *(["",
           "# Commands of the device models, which name them by an enumeration",
           f'add_fprime_subdirectory("${{CMAKE_CURRENT_LIST_DIR}}/{model_cmd.DIRECTORY}")']
          if plan.model_control else []),
        *(["",
           "# The simulation's commands that name a bus endpoint, by an enumeration",
           f'add_fprime_subdirectory("${{CMAKE_CURRENT_LIST_DIR}}/{endpoint_cmd.DIRECTORY}")']
          if plan.endpoint_control else []),
        *(["",
           "# Commands for the simulation of the elements the GDS does not reach, through their bridges",
           f'add_fprime_subdirectory("${{CMAKE_CURRENT_LIST_DIR}}/{forwarding.DIRECTORY}")']
          if plan.forwards else []),
        f'set(WSTS_FLIGHT_PROJECT "${{CMAKE_CURRENT_LIST_DIR}}/{rel(project_root)}")',
        # Since v4.3 the framework puts every build location on the include path. Before, it is only the
        # project root, which is the overlay here
        *([] if (settings.framework_path / "cmake" / "global_interface.cmake").is_file()
          else ['include_directories("${WSTS_FLIGHT_PROJECT}")']),
        *[
            f'add_fprime_subdirectory("${{WSTS_FLIGHT_PROJECT}}/{_rel(d, project_root)}")'
            if d == project_root or project_root in d.parents
            else f'add_fprime_subdirectory("${{CMAKE_CURRENT_LIST_DIR}}/{rel(d)}")'
            for d in module_dirs
        ],
        *after_modules,
        *(["# The simulation's queue, tasks, raw time and file system in place of the framework's, for every",
           "# module of this build: after the flight project's configuration, since the last choice counts",
           f'add_fprime_subdirectory("${{CMAKE_CURRENT_LIST_DIR}}/{rel(TOOLKIT_ROOT / "Wsts" / "Os" / "Selection")}")']
          if os_for_build else []),
        f'add_fprime_subdirectory("${{CMAKE_CURRENT_LIST_DIR}}/{deployment_path}")',
        "",
    ]
    (output / "CMakeLists.txt").write_text("\n".join(root_cmake))

    original_ini = (project_root / "settings.ini").read_text()
    options = re.search(r"^default_cmake_options\s*[:=].*(?:\n[ \t]+\S.*)*", original_ini, re.M)
    settings_ini = [
        "; Generated by fprime-wsts. Do not edit: regenerate with `fprime-wsts generate`.",
        "[fprime]",
        f"framework_path: {rel(settings.framework_path)}",
        "project_root: .",
        "library_locations: " + ":".join(rel(p) for p in library_paths),
        "default_toolchain: native",
    ]
    dropped_options: List[str] = []
    settings_variables: Set[str] = set()
    if options:
        # Options that select the flight toolchain or platform do not apply to a host build
        kept_options = []
        for option in options.group(0).split(":", 1)[-1].replace("=", "=", 1).split():
            name = option.split("=", 1)[0]
            if name in manifest.cmake_cache:
                continue  # the manifest's cmake.cache sets it for the simulated build
            settings_variables.add(name)
            # A simulated build is of one deployment: modules it does not use may not compile for the host, and
            # flight may have marked some that do not compile at all, which is not carried over
            if (name.startswith("FPRIME_") and name not in ("FPRIME_PLATFORM", "FPRIME_EXCLUDE_LIBRARIES_FROM_ALL")) or name == "CMAKE_BUILD_TYPE":
                kept_options.append(option)
            else:
                dropped_options.append(option)
        if kept_options:
            settings_ini.append("default_cmake_options: " + "\n    ".join(kept_options))
    (output / "settings.ini").write_text("\n".join(settings_ini) + "\n")

    reused = {
        "topology": [str(s) for s in topology_sources],
        "main": [str(s) for s in main_sources] + (["WstsMain.cpp (generated)"] if generated_main else []),
    }
    report = build_report(plan, model, manifest, libraries, [_rel(d, project_root) for d in module_dirs], settings, reused)
    # The report is part of the checked-in output: keep machine-specific paths out of it
    report["libraries"] = {k: [rel(Path(p)) for p in v] for k, v in libraries.items()}
    # The keys below appear only when used, so that other reports are unchanged
    configuration_only = [
        {"library": rel(library), "supplies": override.name, "file": rel(supplied),
         "overridden_by": _rel(module, project_root) if owner(module / "CMakeLists.txt") == project_root else rel(module)}
        for library, entries in kept_for_config.items() if library not in used_libraries
        for override, supplied, module in entries
    ]
    if configuration_only:
        report["libraries"]["kept_for_configuration"] = configuration_only
    if order.nested:
        report["nested_modules"] = [
            {"module": _rel(child, project_root), "added_by": _rel(parent, project_root), "in": _rel(cmake, project_root)}
            for child, (parent, cmake) in order.nested.items()
        ]
    if driver_headers:
        report["driver_headers"] = {"directory": STANDIN_DIR, "components": driver_headers}
    if flight_root:
        report["flight_cmake"] = {
            "file": rel(flight_root.file), "carried_over": flight_root.carried, "not_carried_over": flight_root.not_carried}
    if skipped_dirs:
        report["excluded_modules"] = [rel(d) for d in skipped_dirs]
    if types_only:
        report["driver_types"] = [{"module": rel(d), "without": [f.name for f in sources]} for d, sources in types_only.items()]
    if hosted_dirs:
        report["built_on_host"] = [rel(d) for d in hosted_dirs]
    # ---- Code that waits on the host: what may keep stepped time from working ----
    host_entries = waits_on_host(plan, model, topology, owner, settings.framework_path, sim_roots, stub_dirs,
                                 manifest.shims)
    waiting = hostwait.describe(host_entries, rel)
    report["time"]["waits_on_host"] = waiting
    setters = hostwait.describe_setters(host_entries, rel)
    if setters:
        report["time"]["sets_clock"] = setters
    if manifest.time_mode == "stepped":
        plan.warnings += [hostwait.warning(item) for item in waiting if item["effect"] != "simulated"]
    # ---- What the build takes from outside the project ----
    users = module_users(model, plan, topology, owner)
    sdk_modules: Dict[Path, List[str]] = {}
    for f in [*closure, *[f for module in replaced.values() for f in module.files]]:
        root = owner(f)
        if root != project_root and root not in kept_libraries:
            continue
        directory = module_dir(f, root)
        if directory is not None and directory not in excluded:
            sdk_modules.setdefault(directory, users.get(directory, []))
    for root, tree in trees.items():
        if root == project_root or root in kept_libraries:
            for directory in tree.directories:
                sdk_modules.setdefault(directory, users.get(directory, []))
    known_variables = {**{name: [] for name in settings_variables}, **flight_root.cache, **manifest.cmake_cache}
    sdk_found: List[flight_cmake.SdkDependency] = []
    plan.warnings += sdk_warnings(sdk_modules, owner, project_root, known_variables, stub_dirs, sdk_found)

    # BUILD_TESTING for the whole build
    testing_on = False
    if _is_on(manifest.cmake_cache.get("BUILD_TESTING")):
        testing_on = True
        plan.warnings.append(testing_warning("cmake.cache in the manifest sets it", True, len(variants)))
    elif "BUILD_TESTING" not in manifest.cmake_cache and _is_on(flight_root.cache.get("BUILD_TESTING")):
        testing_on = True
        plan.warnings.append(testing_warning(
            f"{rel(project_root / 'CMakeLists.txt')} sets it before F Prime is read, and plain values of that file "
            "are carried over (cmake: {cache: {BUILD_TESTING: OFF}} in the manifest keeps it off)", True, len(variants)))
    elif any(option.split("=", 1)[0].split(":")[0] == "BUILD_TESTING" and _is_on(option.split("=", 1)[1:])
             for option in dropped_options):
        plan.warnings.append(testing_warning(
            "The flight project's default_cmake_options (settings.ini) set BUILD_TESTING to ON", False, len(variants)))
    # cmake.cache entries that the generated set(... CACHE ...) cannot change
    configure_options: List[str] = []
    for name, values in manifest.cmake_cache.items():
        if not SET_BY_PROJECT.fullmatch(name):
            continue
        value = ";".join(values)
        if COMPILER_FLAGS.fullmatch(name):
            plan.warnings.append(
                f"cmake.cache sets {name}, which has no effect: project() has put that variable in the cache before "
                "the manifest's entries are read, and an entry does not replace a value that is there. For flags of "
                f"the host's C++ compiler use\n  cmake:\n    cxx_flags: [{', '.join(repr(flag) for flag in re.split(r' +(?=-)', value.strip()))}]\n"
                "which the generated project applies itself (one list entry per flag, with its argument). "
                "fprime-util cannot pass a value with a space in it on the command line.")
        else:
            option = f"-D{name}={value}"
            passable = " " not in value
            plan.warnings.append(
                f"cmake.cache sets {name}, which has no effect: project() has put that variable in the cache before "
                "the manifest's entries are read. "
                + (f"Pass it when configuring: fprime-util generate {option} (directly, without '--': after '--' "
                   "fprime-util takes it for the name of a toolchain)." if passable else
                   "fprime-util cannot pass a value with a space in it; configure with cmake directly, or set it in "
                   "a file named under cmake.include_early with set(... CACHE ... FORCE)."))
            if passable:
                configure_options.append(option)
    if configure_options:
        report["configure_options"] = configure_options

    def shown_module(path: Path) -> str:
        return _rel(path, project_root)

    if variants:
        report["testing_variants"] = [
            {"module": shown_module(directory), "selected": directory in stub_dirs or testing_on,
             "instances": users.get(directory, []), **branches.describe()}
            for directory, branches in variants.items()
        ]
    if stub_dirs:
        report["stub_variants"] = [shown_module(d) for d in stub_dirs]
    if manifest.cxx_flags:
        report["cxx_flags"] = {
            **({"all modules": global_flags} if global_flags else {}),
            **{shown_module(d): flags for d, (_, flags) in module_flags.items()}}

    # Text only, so that the report is the same on every machine: `fprime-wsts check-host` asks the host
    sanitizers = [
        name for name, variable in (("address", "ENABLE_SANITIZER_ADDRESS"), ("leak", "ENABLE_SANITIZER_LEAK"),
                                    ("undefined", "ENABLE_SANITIZER_UNDEFINED_BEHAVIOR"), ("thread", "ENABLE_SANITIZER_THREAD"))
        if (_is_on(manifest.cmake_cache[variable]) if variable in manifest.cmake_cache
            else testing_on and name != "thread")
    ]
    scanned: Dict[str, dict] = {"libraries": {}, "packages": {}}
    search: Dict[str, List[str]] = {"include_directories": [], "link_directories": []}
    left_out = {f for sources in types_only.values() for f in sources}
    host_sources: List[Tuple[Path, str, str]] = [(s, "/".join(p for p in (deployment_path, top_name) if p), "") for s in topology_sources]
    host_sources += [(s, deployment_path, "") for s in main_sources]
    extra = flight_cmake.BuildTree()
    for file in [*includes["early"], *includes["late"]]:
        flight_cmake.read_tree(file, stub_dirs, excluded, extra, hosted=hosted_dirs)
    for tree, module_of in [*[(t, lambda f: shown_module(f.parent)) for t in trees.values()],
                            (extra, lambda f: f"{f.name} (the simulation's CMake)")]:
        host_sources += [entry for entry in hostcheck.module_sources(tree, module_of) if entry[0].resolve() not in left_out] \
            if tree is not extra else []
        found = hostcheck.scan_cmake(tree, module_of, rel)
        for name, needs in found["libraries"].items():
            scanned["libraries"].setdefault(name, []).extend(needs)
        for name, package in found["packages"].items():
            known = scanned["packages"].setdefault(name, {"required": False, "components": [], "needed_by": []})
            known["required"] = known["required"] or package["required"]
            known["components"] += [c for c in package["components"] if c not in known["components"]]
            known["needed_by"] += package["needed_by"]
        for key in search:
            search[key] += [d for d in found[key] if d not in search[key]]
    followed = {project_root, *kept_libraries, *sim_roots}
    index = hostcheck.HeaderIndex(
        [project_root, *[l for l in flight_libraries if l in kept_libraries], *sim_roots, settings.framework_path, TOOLKIT_ROOT],
        walked=[project_root, *[l for l in flight_libraries if l in kept_libraries], *sim_roots],
        fixed=[settings.framework_path, TOOLKIT_ROOT / "Wsts"],
        # A shim's headers are there for the deployments that use it, and for no other
        exclude=[path for name, path in SHIM_INCLUDE.items() if name not in manifest.shims],
        extra_roots=[SHIM_INCLUDE[name] for name in manifest.shims], skip=elsewhere)
    defined = {d.split("=", 1)[0] for d in [*manifest.defines, *flight_root.defines_early, *flight_root.defines_late]}
    compiler = hostcheck.flight_compiler(
        settings.default_toolchain, [project_root, *flight_libraries, settings.framework_path], rel)
    module_list = [
        {"module": shown_module(directory), "instances": users.get(directory, []),
         **({"has_stub_variant": True} if directory in variants and variants[directory].when_on else {}),
         **({"stub_variant": True} if directory in stub_dirs else {})}
        for tree in trees.values() for directory in tree.directories
    ]
    assembly: List[dict] = []
    report["host_requirements"] = {
        "flight_project": rel(project_root),
        "flight_toolchain": settings.default_toolchain,
        **({"flight_compiler": compiler} if compiler else {}),
        "modules": module_list,
        "system_headers": hostcheck.scan_headers(host_sources, index, lambda path: owner(path) in followed, defined, rel,
                                                 assembly,
                                                 {name for tree in trees.values() for name in hostcheck.generated_headers(tree)}
                                                 | set(standin_files)),
        "libraries": scanned["libraries"],
        "packages": scanned["packages"],
        "sdk_paths": [
            {"entry": d.entry, "module": shown_module(d.module), "file": rel(d.module / "CMakeLists.txt"),
             "problem": d.problem.replace(str(d.module) + "/", ""), "variables": d.variables,
             **({"path": rel(Path(d.path)) if owner(Path(d.path)) is not None else d.path} if d.path else {})}
            for d in sdk_found
        ],
        "search": {**search, "cxx_flags": global_flags},
        "cache": manifest.cmake_cache,
        "sanitizers": sanitizers,
        "ignore": manifest.host_ignore,
        **({"bits": manifest.bits} if manifest.bits != 64 else {}),
        **({"not_read": unread_roots} if unread_roots else {}),
    }
    # Headers of an operating system API the toolkit has a shim for, without the shim
    for shim, needed in sorted(hostcheck.shims_needed(report["host_requirements"]["system_headers"]).items()):
        first = next(n for n in next(iter(needed.values())) if "condition" not in n)
        plan.warnings.append(
            f"{', '.join(sorted(needed))} {'is' if len(needed) == 1 else 'are'} included without a guard "
            f"(first in {first['file']}:{first['line']}, module {first['module']}). The toolkit has a shim of the "
            f"{shim} API that provides {'it' if len(needed) == 1 else 'them'} on the host: add\n  shims: [{shim}]\n"
            f"to the manifest ({SHIM_DOCS[shim]}), or guard the include with #ifndef WSTS_SIM.")
    if assembly:
        # Only when there is any, so that other reports are unchanged
        report["host_requirements"]["shims"] = [CORTEX_M]
    if assembly and CORTEX_M not in manifest.shims:
        first = assembly[0]
        plan.warnings.append(
            f"the instruction {first['instruction']} is written in assembly in {first['file']}:{first['line']} (module "
            f"{first['module']}), and a host's assembler does not know it. The toolkit has a shim of what a Cortex-M's "
            f"program without an operating system uses: add\n  shims: [{CORTEX_M}]\nto the manifest ({SHIM_DOCS[CORTEX_M]}), "
            "or guard the statement with #ifndef WSTS_SIM.")
    if platform_config is not None:
        report["platform_config"] = {"file": rel(platform_config.file), "raised": {
            name: list(values) for name, values in sorted(platform_config.raised.items())}}
    if heap_overrides:
        report["heap_operators"] = {rel(file): found for file, found in heap_overrides.items()}
    if manifest.shims:
        report["shims"] = manifest.shims
    if manifest.files_sandbox:
        report["files"] = {"sandbox": manifest.files_sandbox}
    report["warnings"] = plan.warnings
    report["dropped_cmake_options"] = dropped_options
    if sim_root is not None:
        report["simulation_project"] = rel(sim_root)
    # Only when there are any, so that reports of deployments without them are unchanged
    if replaced:
        report["replaced_modules"] = [
            {"module": module_name(m.original, [settings.framework_path, *settings.library_locations, project_root]),
             "original": rel(m.original), "copy": m.relative, "files": sorted(f.name for f in m.files)}
            for m in replaced.values()
        ]
    if plan.sim.added:
        report["dictionary"]["added_by_simulators"] = report["simulators"]["dictionary_items_added"]
        report["capacity"] = {
            key: ({**value, "source": rel(Path(value["source"]))} if value.get("source") else value)
            for key, value in capacity.items()
        }
    flight_overrides = [o for o in config_overrides if not in_simulation(o.winner)]
    simulation_overrides = [o for o in config_overrides + header_overrides if in_simulation(o.winner)]
    if flight_overrides:
        report["config_overrides"] = [
            {"file": o.name, "uses": rel(o.winner), "replaces": [rel(r) for r in o.replaced]} for o in flight_overrides
        ]
    # The keys below appear only when used, so that other reports are unchanged
    if simulation_overrides:
        report["simulation_config_overrides"] = [
            {"file": o.name, "uses": rel(o.winner), "replaces": [rel(r) for r in o.replaced]} for o in simulation_overrides
        ]
    if sim_libraries:
        report["simulation_libraries"] = [rel(library) for library in sim_libraries]
    if includes["early"] or includes["late"]:
        report["cmake_includes"] = {
            "before_libraries": [rel(f) for f in includes["early"]], "after_modules": [rel(f) for f in includes["late"]]}
    if manifest.run_env:
        # A value that starts with ./ or ../ is a file of the simulation project: kept
        # relative to this directory, and made absolute when the deployment is started
        env, paths = {}, []
        for name, value in manifest.run_env.items():
            if value.startswith(("./", "../")):
                env[name] = rel(manifest.resolve_sim(value, project_root))
                paths.append(name)
            else:
                env[name] = value
        report["run"] = {"env": env, "env_paths": paths}
    if manifest.run_models:
        if manifest.bridge == "none":
            raise WstsError("run.models needs the bridge, which is how a Python model reaches the simulation: "
                            "set bridge: (for example tcp:50100)")
        files = []
        for entry in manifest.run_models:
            path = manifest.resolve_sim(entry, project_root)
            if not path.is_file():
                raise WstsError(f"run.models: {entry} not found ({path})")
            files.append(rel(path))
        report.setdefault("run", {"env": {}, "env_paths": []})["models"] = files
    if manifest.run_gds_args:
        report.setdefault("run", {"env": {}, "env_paths": []})["gds_args"] = list(manifest.run_gds_args)
    if manifest.memory:
        report["memory"]["elf"] = rel(manifest.resolve_sim(manifest.memory["elf"], project_root))
    if manifest.dynamics:
        from . import dynamics

        if manifest.bridge == "none":
            raise WstsError("dynamics needs the bridge, which is how a plant reads and writes the simulation: "
                            "set bridge: (for example tcp:50100)")
        dynamics.check_targets(manifest.dynamics, "dynamics", {None: report})
        report["dynamics"] = dynamics.relocate(manifest.dynamics, lambda path: manifest.resolve_sim(path, project_root),
                                               rel)
    report["reused_sources"] = {
        k: [rel(Path(p)) if os.path.isabs(p) else p for p in v] for k, v in reused.items()
    }
    (output / "wsts-report.json").write_text(json.dumps(report, indent=2) + "\n")
    (output / "wsts-report.md").write_text(render_report(report))
    return Result(output, report, notices=[version_notice] if version_notice else [], full_table=full_table)
