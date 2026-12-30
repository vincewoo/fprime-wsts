"""Deployment manifest (wsts.yaml) and surrogate catalogs."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

from .fpp import WstsError

#: The directory of an installed package that carries the rest of the toolkit (python/setup.py)
CARRIED = Path(__file__).resolve().parent / "_toolkit"
#: What holds `Wsts/`, `catalog/` and `schemas/`: the checkout this package is in, or what an
#: installed package carries
TOOLKIT_ROOT = CARRIED if CARRIED.is_dir() else Path(__file__).resolve().parents[2]
DEFAULT_CATALOG = TOOLKIT_ROOT / "catalog" / "wsts-catalog.yaml"
#: In a simulation project, not checked in: the checkouts this machine uses in place of the flight
#: projects its manifests name (`fprime-wsts flight --sandbox`, flight.py)
LOCAL_FILE = ".wsts-local.json"


def sandboxes(sim_root: Path) -> Dict[Path, Path]:
    """The flight projects of a simulation project that are read from elsewhere on this machine:
    where the manifests say, and where to read instead"""
    file = sim_root / LOCAL_FILE
    if not file.is_file():
        return {}
    try:
        entries = json.loads(file.read_text())["sandbox"]
        return {(sim_root / pinned).resolve(): (sim_root / used).resolve() for pinned, used in entries.items()}
    except (ValueError, KeyError, TypeError, AttributeError):
        raise WstsError(f"{file} cannot be read: write it again with `fprime-wsts flight --sandbox DIR`, or delete it "
                        "to use the flight project the manifests name") from None


def _int(value, what: str) -> int:
    if isinstance(value, int):
        return value
    try:
        return int(str(value), 0)
    except ValueError:
        raise WstsError(f"{what}: '{value}' is not a number") from None


def id_window(value: object, where: str) -> Tuple[int, int]:
    """`ids`: the first and last ID that reach a deployment, as flight software routes commands"""
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise WstsError(f"{where}: 'ids' must be [first, last]")
    low, high = (_int(item, f"{where} ids") for item in value)
    if low > high:
        raise WstsError(f"{where}: 'ids' must be [first, last] with first <= last")
    return low, high


def _bits(value: object, where: str) -> int:
    """`cmake.bits`: the width of the simulated deployment's executable"""
    number = _int(value, where)
    if number not in (32, 64):
        raise WstsError(f"{where}: '{value}' is not 32 or 64")
    return number


# ----------------------------------------------------------------------
# Catalog
# ----------------------------------------------------------------------


@dataclass
class Surrogate:
    name: str  # FPP name, e.g. Wsts.SimI2c
    replaces: List[str] = field(default_factory=list)
    options: str = ""
    options_for: Dict[str, str] = field(default_factory=dict)
    compat: str = ""
    source: str = ""
    # Flight port name -> surrogate port name, or None when the surrogate has no such port
    ports: Dict[str, Optional[str]] = field(default_factory=dict)
    ports_for: Dict[str, Dict[str, Optional[str]]] = field(default_factory=dict)
    # queue size, stack size, priority, cpu: for a queued or active surrogate that replaces
    # an instance which has none
    attributes: Dict[str, str] = field(default_factory=dict)
    # False for a surrogate that talks to flight components over F Prime ports only: it
    # has no bus endpoint and no wstsBind()
    bind: bool = True
    # True for a surrogate that serves register accesses through ports of its own shape (an
    # analog-to-digital driver that returns a conversion, not a register value): its endpoint takes a
    # register block (`kind: register`) all the same
    register_endpoint: bool = False
    # True for a surrogate that serves a byte stream endpoint through ports of its own shape (a polled UART
    # with a poll port and a send port): a link of a system may end at it all the same
    bytestream_endpoint: bool = False
    # True for a surrogate that serves a GPIO endpoint through ports of its own shape (a pulse-capture driver
    # with no gpioWrite and gpioRead): a gpio link of a system may end at it all the same
    gpio_endpoint: bool = False
    # True for a surrogate that serves an I2C or SPI bus through ports of its own shape
    i2c_endpoint: bool = False
    spi_endpoint: bool = False
    # Components whose definitions the surrogate's own FPP needs (port types and enumerations of a library):
    # it is offered, and read, only where they are all there
    needs: List[str] = field(default_factory=list)

    @property
    def cpp_name(self) -> str:
        return "::" + self.name.replace(".", "::")

    def options_when_replacing(self, component: str) -> str:
        return self.options_for.get(component, self.options)

    def ports_when_replacing(self, component: str) -> Dict[str, Optional[str]]:
        return {**self.ports, **self.ports_for.get(component, {})}


ATTRIBUTE_KEYS = {"queue_size": "queue size", "stack_size": "stack size", "priority": "priority", "cpu": "cpu"}


def _port_map(value, what: str) -> Dict[str, Optional[str]]:
    """`ports: {flightName: surrogateName}`; an empty value means the surrogate has no such port"""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise WstsError(f"{what}: 'ports' must map flight port names to surrogate port names")
    return {str(k): (str(v) if v not in (None, "", False) else None) for k, v in value.items()}


NO_ENDPOINT = "none"


def _no_endpoint(value, what: str, catalog: bool = False) -> bool:
    """`endpoint: none` says a surrogate does not use the bus"""
    if value is None:
        return False
    if value is False or str(value).strip().lower() == NO_ENDPOINT:
        return True
    if catalog and value not in ("", None):
        raise WstsError(f"{what}: in a catalog, 'endpoint' can only be 'none' (the surrogate does not use the bus); "
                        "endpoint names are given per instance in the manifest")
    return False


def _flag(value, what: str) -> bool:
    """A yes or no in a manifest or catalog: absent is no"""
    if value is None:
        return False
    if not isinstance(value, bool):
        raise WstsError(f"{what} must be true or false, not {value!r}")
    return value


def _attributes(entry: dict, what: str) -> Dict[str, str]:
    found = {}
    for key, clause in ATTRIBUTE_KEYS.items():
        if entry.get(key) is not None:
            found[clause] = str(entry[key])
    return found


def read_yaml(path: Path, what: str = "manifest") -> dict:
    """The mapping a YAML file holds. A file that is not YAML, or not a mapping, is an error
    the user can fix: it is reported with the file and the place, not as a traceback."""
    try:
        data = yaml.safe_load(path.read_text())
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        place = f":{mark.line + 1}:{mark.column + 1}" if mark is not None else ""
        problem = getattr(error, "problem", None) or str(error)
        context = getattr(error, "context", None)
        raise WstsError(f"{path}{place}: not valid YAML: {problem}" + (f" ({context})" if context else "")) from None
    except UnicodeDecodeError as error:
        raise WstsError(f"{path}: not a text file ({error.reason} at byte {error.start})") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise WstsError(f"{path}: a {what} is a YAML mapping (key: value lines), not a {type(data).__name__}")
    return data


def load_catalog(path: Path) -> List[Surrogate]:
    if not path.is_file():
        raise WstsError(
            f"surrogate catalog not found: {path}. This installation of fprime-wsts is not "
            "complete: install it again (docs/getting-started/installation.md)"
        )
    data = read_yaml(path, "surrogate catalog")
    surrogates = []
    for entry in data.get("surrogates", []):
        if "surrogate" not in entry:
            raise WstsError(f"{path}: catalog entry without 'surrogate'")
        surrogates.append(
            Surrogate(
                name=entry["surrogate"],
                replaces=list(entry.get("replaces", [])),
                options=str(entry.get("options", "")),
                options_for={k: str(v) for k, v in (entry.get("options_for") or {}).items()},
                compat=entry.get("compat", "") or "",
                source=str(path),
                ports=_port_map(entry.get("ports"), f"{path}: {entry['surrogate']}"),
                ports_for={str(k): _port_map(v, f"{path}: {entry['surrogate']}")
                           for k, v in (entry.get("ports_for") or {}).items()},
                attributes=_attributes(entry, str(path)),
                bind=not _no_endpoint(entry.get("endpoint", ""), f"{path}: {entry['surrogate']}", catalog=True),
                register_endpoint=_flag(entry.get("register_endpoint"), f"{path}: {entry['surrogate']}: register_endpoint"),
                bytestream_endpoint=_flag(entry.get("bytestream_endpoint"),
                                          f"{path}: {entry['surrogate']}: bytestream_endpoint"),
                gpio_endpoint=_flag(entry.get("gpio_endpoint"), f"{path}: {entry['surrogate']}: gpio_endpoint"),
                i2c_endpoint=_flag(entry.get("i2c_endpoint"), f"{path}: {entry['surrogate']}: i2c_endpoint"),
                spi_endpoint=_flag(entry.get("spi_endpoint"), f"{path}: {entry['surrogate']}: spi_endpoint"),
                needs=[str(name) for name in entry.get("needs") or []],
            )
        )
    return surrogates


# ----------------------------------------------------------------------
# Manifest
# ----------------------------------------------------------------------


@dataclass
class Substitution:
    surrogate: str
    instance: Optional[str] = None
    component: Optional[str] = None
    endpoint: Optional[str] = None
    options: Optional[str] = None
    ports: Optional[Dict[str, Optional[str]]] = None
    attributes: Dict[str, str] = field(default_factory=dict)
    no_endpoint: bool = False  # `endpoint: none`
    register_endpoint: bool = False  # the endpoint takes a register block although the ports are not register-shaped
    bytestream_endpoint: bool = False  # the endpoint is a byte stream although the ports are not send and recv
    gpio_endpoint: bool = False  # the endpoint is a GPIO pin although the ports are not gpioWrite and gpioRead
    i2c_endpoint: bool = False  # the endpoint is an I2C bus although the ports are not those of Drv.I2c
    spi_endpoint: bool = False  # the endpoint is an SPI bus although the ports are not those of Drv.Spi


@dataclass
class ClockSpec:
    """A Wsts.SimCycle instance and the rate it cycles at"""
    instance: str
    hz: float
    options: str = ""


@dataclass
class DeviceSpec:
    """An F Prime instance that is the device on a bus endpoint (a stock adapter such as
    Wsts.BusByteStreamDevice, with a simulator component behind it)"""
    instance: str
    endpoint: str
    options: str = ""


@dataclass
class ConnectionSpec:
    """One connection written in the manifest: `<instance>.<port>[n] -> <instance>.<port>[n]`"""
    text: str
    source: str  # instance or topology, then port, as written
    source_index: Optional[int]
    target: str
    target_index: Optional[int]


@dataclass
class SimulatorsSpec:
    """F Prime instances the simulation adds to the topology"""
    instances: List[str] = field(default_factory=list)
    topologies: List[str] = field(default_factory=list)
    connections: List[ConnectionSpec] = field(default_factory=list)
    headers: List[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.instances or self.topologies or self.connections or self.headers)


@dataclass
class ModelSpec:
    name: str
    cls: str  # C++ class, e.g. Wsts::RegisterMapI2c
    header: str
    endpoint: str
    kind: str  # bytestream, i2c, spi, gpio, register, none
    address: int = 0  # I2C_ANY_ADDRESS: every address no other device on the endpoint has
    params: Dict[str, str] = field(default_factory=dict)
    telemetry: bool = True  # a channel per register of a stock register model (model_tlm.py)


@dataclass
class SupplySpec:
    """Power that is switched during a run (`power`, docs/user-guide/power.md)"""
    name: str
    switch: Optional[str] = None  # the GPIO endpoint flight software switches it with; None: always on
    on_when: str = "high"
    settle_ms: int = 0  # simulated time from the power being back to the devices answering
    devices: List[str] = field(default_factory=list)  # models, bus devices or endpoints
    unpowered: str = "absent"  # or jams_bus: the I2C bus hangs
    # Another element of the system whose computer it powers (filled in by `generate_system`); no devices then
    element: Optional[str] = None


@dataclass
class LinkEnd:
    """This deployment's end of a link to another element of a system. Not written in a
    deployment manifest: the system manifest declares links and `generate_system` fills
    these in."""
    link: str  # link name, shared by both ends
    instance: str  # the driver instance the link ends at
    role: str  # listen or connect
    peer: str  # the far end, "<element>.<instance>", for the report
    kind: str = "bytestream"  # what the link carries: bytestream, gpio, datagram or bus
    # The far end is not in its element's topology, so the link was dropped: this end's driver is
    # still substituted, and nothing answers on its endpoint (as if the other computer were off)
    dropped: bool = False
    # The master's end of a bus: the board elements it has a branch to (`<link>.<board>` each)
    branches: List[str] = field(default_factory=list)
    # The timing of the line the link stands for (system.TIMING_KEYS), as the system manifest gives it
    timing: Dict[str, object] = field(default_factory=dict)
    # A bus: the line its ends share and collide on (Wsts::LinkLine); empty when collisions are not simulated
    line: str = ""
    # Whether messages are merged as a TCP connection does (LinkSpec.merge_messages); None: not said
    merge_messages: Optional[bool] = None


def describe_link(link: dict) -> str:
    """What a link of a report or a system description does to messages, for a person; "" by default"""
    found = [describe_timing(link["timing"])] if link.get("timing") else []
    return ", ".join([*found, *(["merges messages"] if link.get("merge_messages") else [])])


def describe_timing(timing: Dict[str, object]) -> str:
    """The timing of a link, for a person: "9600 baud, 2.5 ms latency"."""
    found = []
    if "baud" in timing:
        found.append(f"{timing['baud']} baud")
    if "bits_per_byte" in timing:
        found.append(f"{timing['bits_per_byte']} bits per byte")
    if "latency_ms" in timing:
        found.append(f"{timing['latency_ms']} ms latency")
    if "tx_buffer" in timing:
        found.append(f"transmit buffer of {timing['tx_buffer']} bytes")
    if "duplex" in timing:
        found.append(f"{timing['duplex']} duplex")
    if timing.get("collisions") is False:
        found.append("no collisions")
    return ", ".join(found)


@dataclass
class Requirement:
    """A flight name a manifest (`requires`) or a set-up snippet needs: an instance, or a
    component some instance of the topology has"""
    name: str
    kind: str = "instance"  # instance or component

    def __str__(self) -> str:
        return self.name if self.kind == "instance" else f"component {self.name}"


@dataclass
class Snippet:
    """One piece of `setup.code` given as a list: kept only when every requirement is met"""
    code: str
    requires: List[Requirement] = field(default_factory=list)


@dataclass
class SetupSpec:
    """C++ the generated set-up runs once the surrogates are bound and the models attached,
    before the runtime starts"""
    code: str = ""
    headers: List[str] = field(default_factory=list)
    # `setup.code` written as a list: its pieces, in order (`code` is all of them joined)
    snippets: List[Snippet] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.code.strip() or self.headers)


@dataclass
class MainSpec:
    generate: bool = False
    declarations: str = ""
    start: str = ""
    stop: str = ""
    sources: Optional[List[str]] = None


@dataclass
class Manifest:
    path: Optional[Path]
    deployment: str
    # Set for a standalone simulation project: the flight project root, relative to the
    # manifest. The directory holding the manifest is then the simulation project's root.
    project: Optional[str] = None
    topology: Optional[str] = None
    topology_dir: Optional[str] = None  # directory of the topology, relative to the deployment: default Top/
    output: Optional[str] = None
    substitutions: List[Substitution] = field(default_factory=list)
    keep: List[str] = field(default_factory=list)
    # GPIO endpoints that exist without a surrogate: a model or setup code drives them through the bus, and a
    # gpio link of a system may end at one
    gpio_endpoints: List[str] = field(default_factory=list)
    # The byte stream endpoint whose bytes are the deployment's ground link, carried to the GDS over TCP by a
    # Wsts::GroundRelay (`ground_relay.endpoint`): for a ground link that is not a socket (a radio behind a UART)
    ground_relay: Optional[str] = None
    # Bytes of downlink the relay holds while no ground system is connected (`ground_relay.backlog`); None: its default
    ground_relay_backlog: Optional[int] = None
    # The model that is the flight side of the relay's endpoint (`ground_relay.model`), when no surrogate is: one that
    # stands between flight software and the ground (a DMA engine, a radio). None: a surrogate is bound there
    ground_relay_model: Optional[str] = None
    # The relay's link (`ground_relay.uplink_bps`, `downlink_bps`, `downlink_buffer`, `passes`), as the relay's
    # parameters: name -> value
    ground_relay_link: Dict[str, str] = field(default_factory=dict)
    models: List[ModelSpec] = field(default_factory=list)
    control_enabled: bool = True
    control_base_id: Optional[int] = None
    bridge: str = "none"
    # How simulated time advances unless a run says otherwise: "real-time" (ticks follow the
    # wall clock) or "stepped" (a tick is taken when the last one is finished)
    time_mode: str = "real-time"
    #: time.journal: runs keep a journal, so that they can be snapshotted (docs/snapshots.md)
    time_journal: bool = False
    # Where simulated time starts in stepped time, seconds since 1970; None: the default
    time_epoch: Optional[int] = None
    # How the computer reboots: the keys of `reboot` that were given (boots.DEFAULTS has the rest)
    reboot: Dict[str, object] = field(default_factory=dict)
    # Supplies that flight software switches (`power`)
    power: List[SupplySpec] = field(default_factory=list)
    # Which number is the most urgent task priority on the target ("low", as on VxWorks, or "high"); None: from
    # what the deployment uses (generate.lowest_priority_first)
    highest_priority: Optional[str] = None
    # What becomes of a tick that a hung task keeps from finishing in stepped time (HUNG_TASK); None: "watchdog"
    hung_task: Optional[str] = None
    tick_hz: int = 10
    catalogs: List[str] = field(default_factory=list)
    topology_fpp: Optional[List[str]] = None
    topology_sources: Optional[List[str]] = None
    main: MainSpec = field(default_factory=MainSpec)
    setup: SetupSpec = field(default_factory=SetupSpec)
    extra_subdirectories: List[str] = field(default_factory=list)
    exclude_subdirectories: List[str] = field(default_factory=list)
    # Modules (directories relative to the flight project) that restrict_platforms() keeps off a
    # Linux host and that the simulated build adds anyway
    build_on_host: List[str] = field(default_factory=list)
    extra_depends: List[str] = field(default_factory=list)
    cmake_cache: Dict[str, List[str]] = field(default_factory=dict)  # name -> values (one, or a CMake list)
    # Module directories read with BUILD_TESTING set (their stub variant), relative to the flight project
    stub_variants: List[str] = field(default_factory=list)
    # Flags for the host's C++ compiler: for every module (key ALL_MODULES), or for one module directory
    cxx_flags: Dict[str, List[str]] = field(default_factory=dict)
    # Width of the simulated deployment's executable: 32 (-m32) or 64
    bits: int = 64
    # Names the host check does not report: headers, libraries (-l<name>), packages, SDK entries
    host_ignore: List[str] = field(default_factory=list)
    simulators: SimulatorsSpec = field(default_factory=SimulatorsSpec)
    devices: List[DeviceSpec] = field(default_factory=list)
    clocks: List[ClockSpec] = field(default_factory=list)
    # Further F Prime libraries the simulation uses, relative to the simulation project
    sim_libraries: List[str] = field(default_factory=list)
    # CMake files included in the overlay: after every module is added, or before the libraries are read
    cmake_include: List[str] = field(default_factory=list)
    cmake_include_early: List[str] = field(default_factory=list)
    run_env: Dict[str, str] = field(default_factory=dict)  # environment of the simulated deployment
    # Python files with device models that `fprime-wsts run` starts with the deployment and
    # attaches through the bridge, relative to the manifest
    run_models: List[str] = field(default_factory=list)
    # Arguments added to the command line of fprime-gds when `fprime-wsts run` starts one
    run_gds_args: List[str] = field(default_factory=list)
    # Plants a conductor steps between instants (docs/dynamics.md), checked; paths as written
    dynamics: List[dict] = field(default_factory=list)
    keep_libraries: List[str] = field(default_factory=list)
    drop_libraries: List[str] = field(default_factory=list)
    fpp_exclude: List[str] = field(default_factory=list)
    defines: List[str] = field(default_factory=list)
    # Operating system APIs implemented for project code (SHIMS): "vxworks", "zephyr"
    shims: List[str] = field(default_factory=list)
    # Where the files of flight software land on the host (`files.sandbox`). Carried into the
    # report as written: a relative path is relative to the generated directory (the runner
    # resolves it there), not to the manifest. None is the files directory of the run (WSTS_DIR)
    files_sandbox: Optional[str] = None
    # Set when the deployment is generated as one element of a system (see system.py)
    system: Optional[str] = None
    element: Optional[str] = None
    links: List[LinkEnd] = field(default_factory=list)
    # The ground element of a system: the elements the GDS does not reach (`gds: false`), whose
    # simulation it is given commands for (forward.Forward; forward.py)
    forwards: list = field(default_factory=list)
    id_window: Optional[Tuple[int, int]] = None  # inclusive range of IDs routed to this element
    # The telemetry the generator writes, by group (`telemetry` in the manifest): the models'
    # registers (models), each bus endpoint's traffic (bus), the run's timing (timing), each
    # system link (links). All on unless the manifest turns one off.
    telemetry: Dict[str, bool] = field(default_factory=lambda: {key: True for key in TELEMETRY_KEYS})
    # The memory of the chip (`memory`, docs/user-guide/memory.md): the program built for it, and what to do as it runs out
    memory: dict = field(default_factory=dict)
    # The speed of the chip (`cpu`, docs/user-guide/processor.md): what an ordinary tick takes, or its clock
    cpu: dict = field(default_factory=dict)
    # Flight names that must exist (`requires`): a miss is an error, where other missing flight
    # names only drop what depends on them
    requires: List[Requirement] = field(default_factory=list)

    @property
    def sim_root(self) -> Optional[Path]:
        """Root of a standalone simulation project (the manifest's directory), or None when
        the manifest lives in the flight project"""
        if self.project is None:
            return None
        return (self.path.parent if self.path else Path.cwd()).resolve()

    def project_root(self) -> Optional[Path]:
        """The flight project named by `project`, if any, or the sandbox used in its place"""
        if self.project is None:
            return None
        named = (self.sim_root / self.project).resolve()
        return sandboxes(self.sim_root).get(named, named)

    def resolve(self, value: str, project_root: Path) -> Path:
        """Paths to flight things (deployment, sources, libraries, subdirectories) are
        relative to the flight project root"""
        return (project_root / value).resolve()

    def resolve_sim(self, value: str, project_root: Path) -> Path:
        """Paths to simulation things (catalogs, output) are relative to the simulation
        project root when there is one, else to the flight project root"""
        return ((self.sim_root or project_root) / value).resolve()


KNOWN_KEYS = {
    "project", "deployment", "topology", "topology_dir", "output", "substitute", "keep", "models", "control", "bridge", "tick_hz",
    "catalogs", "sources", "main", "cmake", "libraries", "fpp_exclude", "defines", "simulators", "devices",
    "clocks", "run", "host", "setup", "time", "shims", "files", "ids", "gpio_endpoints", "telemetry", "dynamics",
    "ground_relay", "requires", "reboot", "power", "memory", "cpu",
}
#: Operating system APIs the toolkit implements for project code that calls them (`shims`)
SHIMS = {"cortex-m": "Wsts/CortexM", "vxworks": "Wsts/VxWorks", "zephyr": "Wsts/Zephyr"}
#: The one that is no operating system: instructions of a microcontroller in inline assembly
CORTEX_M = "cortex-m"
#: Where each is documented
SHIM_DOCS = {"cortex-m": "docs/samd.md", "vxworks": "docs/vxworks-shim.md", "zephyr": "docs/zephyr.md"}
TIME_KEYS = {"mode", "epoch", "journal", "highest_priority", "hung_task"}
#: time.hung_task: simulated time goes on without the task if there is a watchdog that is on, never, or always
HUNG_TASK = ("watchdog", "stop", "go_on")
#: Keys of `reboot` (docs/user-guide/reboots.md), and its choices, each with the default first
REBOOT_KEYS = {"on_exit", "boot_ms", "clock", "max_boots"}
REBOOT_ON_EXIT = ("stop", "reboot")
REBOOT_CLOCKS = ("keeps", "epoch")
MAX_BOOT_MS = 24 * 3600 * 1000
#: Keys of `memory` (docs/user-guide/memory.md), and what an overflow does, the default first
MEMORY_KEYS = {"elf", "ram", "warn_below", "on_overflow", "interrupt_levels"}
MEMORY_ON_OVERFLOW = ("stop", "report", "reset")
DEFAULT_WARN_BELOW = 1024
#: Keys of `cpu` (docs/user-guide/processor.md)
CPU_KEYS = {"tick_us", "mhz", "scale"}
#: Keys of an entry of `power` (docs/user-guide/power.md)
POWER_KEYS = {"name", "switch", "on_when", "settle_ms", "devices", "unpowered"}
POWER_LEVELS = ("high", "low")
POWER_UNPOWERED = ("absent", "jams_bus")
#: Keys of `ground_relay`: the byte stream endpoint a Wsts::GroundRelay carries to the ground system
GROUND_RELAY_KEYS = {"endpoint", "backlog", "model", "uplink_bps", "downlink_bps", "downlink_buffer", "passes"}
#: Keys of `ground_relay.passes` given as a mapping: a periodic schedule, in seconds of simulated time
GROUND_PASS_KEYS = {"period", "duration", "offset"}
#: Groups of telemetry the generator writes for a deployment (model_tlm.py, sim_tlm.py)
TELEMETRY_KEYS = {"models", "bus", "timing", "links", "memory", "cpu"}
#: How a manifest may write the two ways simulated time advances, and how the report does
TIME_MODES = {"realtime": "real-time", "real-time": "real-time", "stepped": "stepped"}
SETUP_KEYS = {"code", "headers"}
#: Keys of a piece of `setup.code` given as a list
SNIPPET_KEYS = {"code", "requires"}
HOST_KEYS = {"ignore"}
#: Key of `Manifest.cxx_flags` for flags that apply to every module
ALL_MODULES = ""
CLOCK_KEYS = {"instance", "hz", "options"}
LIBRARY_KEYS = {"keep", "drop", "sim"}
RUN_KEYS = {"env", "models", "gds_args"}
#: Keys of the sandbox of the files of flight software (`files`)
FILES_KEYS = {"sandbox"}
MAX_CLOCK_HZ = 100000.0  # Wsts::CycleClock::MAX_HZ
ENV_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
SUBSTITUTE_KEYS = {"instance", "component", "with", "endpoint", "options", "ports", "register_endpoint", "bytestream_endpoint",
                   "gpio_endpoint", "i2c_endpoint", "spi_endpoint", *ATTRIBUTE_KEYS}
SIMULATOR_KEYS = {"instances", "topologies", "connections", "headers"}
DEVICE_KEYS = {"instance", "endpoint", "options"}
MODEL_KEYS = {"name", "class", "header", "endpoint", "kind", "address", "params", "telemetry"}
CMAKE_KEYS = {"extra_subdirectories", "exclude_subdirectories", "build_on_host", "depends", "cache", "include", "include_early",
              "stub_variants", "cxx_flags", "bits"}
CONNECTION_END = r"([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+)\s*(?:\[\s*(\d+)\s*\])?"
CACHE_NAME = r"[A-Za-z_][A-Za-z0-9_]*"


#: Keys that belong in a section of the manifest, for a key written at the top instead
NESTED_KEYS = {key: section for section, keys in (
    ("cmake", CMAKE_KEYS), ("libraries", LIBRARY_KEYS), ("simulators", SIMULATOR_KEYS), ("run", RUN_KEYS),
    ("host", HOST_KEYS), ("files", FILES_KEYS)) for key in keys}


def unknown_keys(unknown, known, nested: Optional[Dict[str, str]] = None) -> str:
    """Keys a manifest should not have, each with the key that was probably meant"""
    import difflib

    named = []
    for key in sorted(str(k) for k in unknown):
        close = difflib.get_close_matches(key, [str(k) for k in known], n=1, cutoff=0.6)
        if close:
            named.append(f"{key} (did you mean '{close[0]}'?)")
        elif nested and key in nested:
            named.append(f"{key} (it goes under '{nested[key]}:')")
        else:
            named.append(key)
    return ", ".join(named)


def _epoch(value, where: str) -> int:
    """`time.epoch`: seconds since 1970, or a date and time (2030-01-01T00:00:00Z; UTC unless it says otherwise)"""
    import datetime

    if isinstance(value, bool):
        value = str(value)
    if isinstance(value, int):
        seconds = value
    elif isinstance(value, (datetime.datetime, datetime.date)):  # YAML reads an unquoted date as one
        moment = value if isinstance(value, datetime.datetime) else datetime.datetime(value.year, value.month, value.day)
        seconds = int((moment if moment.tzinfo else moment.replace(tzinfo=datetime.timezone.utc)).timestamp())
    else:
        try:
            moment = datetime.datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError:
            raise WstsError(f"{where}: time.epoch '{value}' is neither seconds since 1970 nor a date and time such "
                            "as 2030-01-01T00:00:00Z") from None
        seconds = int((moment if moment.tzinfo else moment.replace(tzinfo=datetime.timezone.utc)).timestamp())
    if not 0 < seconds < 2 ** 32:
        raise WstsError(f"{where}: time.epoch must be after 1970 and fit 32 bits of seconds (it is {value})")
    return seconds


def _reboot(data: dict, where: str) -> Dict[str, object]:
    """The `reboot` section: what was given, checked"""
    given = data.get("reboot")
    if given is None:
        return {}
    unknown = set(given) - REBOOT_KEYS if isinstance(given, dict) else {"(not a mapping)"}
    if unknown:
        raise WstsError(f"{where}: reboot: unknown key(s): {unknown_keys(unknown, REBOOT_KEYS)}")
    found: Dict[str, object] = {}
    for key, choices, meanings in (
            ("on_exit", REBOOT_ON_EXIT, "'stop' (a crash ends the run) or 'reboot' (the computer starts again)"),
            ("clock", REBOOT_CLOCKS, "'keeps' (flight software's clock has kept going) or 'epoch' (it starts again)")):
        if given.get(key) is not None:
            if given[key] not in choices:
                raise WstsError(f"{where}: reboot.{key} must be {meanings}, not '{given[key]}'")
            found[key] = given[key]
    if given.get("boot_ms") is not None:
        boot_ms = given["boot_ms"]
        if isinstance(boot_ms, bool) or not isinstance(boot_ms, (int, float)) or not 0 <= boot_ms <= MAX_BOOT_MS:
            raise WstsError(f"{where}: reboot.boot_ms must be milliseconds of simulated time, 0 to {MAX_BOOT_MS} (a day), "
                            f"not '{boot_ms}'")
        found["boot_ms"] = boot_ms
    if given.get("max_boots") is not None:
        most = given["max_boots"]
        if isinstance(most, bool) or not isinstance(most, int) or most < 1:
            raise WstsError(f"{where}: reboot.max_boots must be a whole number, at least 1, not '{most}'")
        found["max_boots"] = most
    return found


def power_level(value, where: str) -> str:
    """`on_when`: the level of the pin that gives power"""
    level = str(value).lower()
    if level not in POWER_LEVELS:
        raise WstsError(f"{where}: on_when must be 'high' or 'low' (the level of the pin that gives power), not '{value}'")
    return level


def _memory(data: dict, where: str) -> dict:
    """The `memory` section, checked, with the defaults written out. The path of the program file is as written"""
    section = data.get("memory")
    if section is None:
        return {}
    unknown = set(section) - MEMORY_KEYS if isinstance(section, dict) else {"(not a mapping)"}
    if unknown:
        raise WstsError(f"{where}: memory: unknown key(s): {unknown_keys(unknown, MEMORY_KEYS)}")
    elf = section.get("elf")
    if not isinstance(elf, str) or not elf.strip():
        raise WstsError(f"{where}: memory.elf must name the program built for the chip, as the linker writes it (.elf), "
                        "relative to the manifest")
    result = {"elf": elf}
    for key, least in (("ram", 256), ("warn_below", 0), ("interrupt_levels", 1)):
        if section.get(key) is not None:
            result[key] = _int(section[key], f"{where}: memory.{key}")
            if result[key] < least:
                raise WstsError(f"{where}: memory.{key} must be at least {least}, not {result[key]}")
    result.setdefault("warn_below", DEFAULT_WARN_BELOW)
    # YAML reads neither of these words as anything but text
    result["on_overflow"] = str(section.get("on_overflow", MEMORY_ON_OVERFLOW[0])).lower()
    if result["on_overflow"] not in MEMORY_ON_OVERFLOW:
        raise WstsError(f"{where}: memory.on_overflow must be 'stop' (the run ends and says where), 'report' or 'reset' "
                        f"(the simulated computer), not '{section['on_overflow']}'")
    return result


def _cpu(data: dict, where: str) -> dict:
    """The `cpu` section, checked, with the default written out"""
    section = data.get("cpu")
    if section is None:
        return {}
    unknown = set(section) - CPU_KEYS if isinstance(section, dict) else {"(not a mapping)"}
    if unknown:
        raise WstsError(f"{where}: cpu: unknown key(s): {unknown_keys(unknown, CPU_KEYS)}")
    if ("tick_us" in section) == ("mhz" in section):
        raise WstsError(f"{where}: cpu needs either tick_us, the microseconds that an ordinary tick takes on the chip, or "
                        "mhz, the chip's clock, for a guess (docs/user-guide/processor.md)")
    if "scale" in section and "mhz" not in section:
        raise WstsError(f"{where}: cpu.scale corrects the guess of cpu.mhz: with tick_us, change tick_us")
    result = {}
    for key, value in section.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value < 1e9:
            raise WstsError(f"{where}: cpu.{key} must be a number above zero, not '{value}'")
        result[key] = value
    if "mhz" in result:
        result.setdefault("scale", 1)
    return result


def _power(data: dict, where: str) -> List[SupplySpec]:
    """The `power` section: supplies that flight software switches"""
    entries = data.get("power") or []
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise WstsError(f"{where}: power must be a list of supplies, each with a name and its devices")
    found: List[SupplySpec] = []
    for entry in entries:
        name = entry.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][\w-]*", name):
            raise WstsError(f"{where}: each supply under 'power' needs a 'name' of letters, digits, _ and -"
                            + (f" ('{name}' is not one)" if name else ""))
        if any(other.name == name for other in found):
            raise WstsError(f"{where}: power: two supplies are called '{name}'")
        at = f"{where}: power: {name}"
        unknown = set(entry) - POWER_KEYS
        if unknown:
            raise WstsError(f"{at}: unknown key(s): {unknown_keys(unknown, POWER_KEYS)}")
        devices = entry.get("devices")
        devices = [devices] if isinstance(devices, str) else devices
        if not isinstance(devices, list) or not devices or not all(isinstance(d, str) and d for d in devices):
            raise WstsError(f"{at}: 'devices' must list what it powers: models, bus devices or endpoints")
        if len(set(devices)) != len(devices):
            raise WstsError(f"{at}: a device is named twice")
        switch = entry.get("switch")
        if switch is not None and (not isinstance(switch, str) or not switch):
            raise WstsError(f"{at}: 'switch' must be the GPIO endpoint that switches it")
        if switch is None and "on_when" in entry:
            raise WstsError(f"{at}: 'on_when' is the level of the 'switch' pin, and there is none")
        settle = _int(entry.get("settle_ms", 0), f"{at}: settle_ms")
        if not 0 <= settle <= MAX_BOOT_MS:
            raise WstsError(f"{at}: settle_ms must be whole milliseconds of simulated time, 0 to {MAX_BOOT_MS}, not {settle}")
        unpowered = str(entry.get("unpowered", "absent"))
        if unpowered not in POWER_UNPOWERED:
            raise WstsError(f"{at}: unpowered must be 'absent' (a device without power does not answer) or 'jams_bus' (it "
                            f"holds its I2C bus low), not '{unpowered}'")
        found.append(SupplySpec(name, switch, power_level(entry.get("on_when", "high"), at), settle, list(devices), unpowered))
    return found


def parse_connection(text: str, where: str) -> ConnectionSpec:
    match = re.fullmatch(rf"\s*{CONNECTION_END}\s*->\s*{CONNECTION_END}\s*", str(text))
    if not match:
        raise WstsError(
            f"{where}: connection '{text}' is not of the form '<instance>.<port> -> <instance>.<port>' "
            "(a port number in brackets is optional)"
        )
    source, source_index, target, target_index = match.groups()
    return ConnectionSpec(
        text=" ".join(str(text).split()),
        source=source.replace("$", ""), source_index=int(source_index) if source_index is not None else None,
        target=target.replace("$", ""), target_index=int(target_index) if target_index is not None else None,
    )
MODEL_KINDS = {"bytestream", "i2c", "spi", "gpio", "register", "packet", "none"}
#: `address: any` of an I2C model (Wsts::I2C_ANY_ADDRESS)
I2C_ANY_ADDRESS = 0xFFFFFFFF
#: `address: any` of a packet model (Wsts::PACKET_ANY_ADDRESS)
PACKET_ANY_ADDRESS = 0xFFFFFFFF
#: SpaceWire logical addresses: lower bytes are path addresses
PACKET_LOGICAL = range(32, 256)


def _model_address(entry: dict, where: str) -> int:
    value = entry.get("address", 0)
    kind = str(entry.get("kind", "")).lower()
    if isinstance(value, str) and value.strip().lower() == "any":
        if kind not in ("i2c", "packet"):
            raise WstsError(f"{where}: model '{entry['name']}': address 'any' is for I2C and packet models only")
        return I2C_ANY_ADDRESS
    address = _int(value, f"{where}: model '{entry['name']}' address")
    if kind == "packet" and address not in PACKET_LOGICAL:
        raise WstsError(f"{where}: model '{entry['name']}': a packet model's address is its SpaceWire logical address, "
                        f"32 to 255 (0x20 to 0xff), or 'any'; {value} is not one"
                        + (" (0 to 31 are path addresses)" if 0 <= address < 32 else ""))
    return address


def check_model_params(cls: str, name: str, params: Dict[str, str], where: str) -> None:
    """Check the signals among the parameters of a stock register model (Signal.hpp), which the
    model would otherwise reject only at start-up, with less to say"""
    from .signals import SignalError, is_plain_number, signal

    for key, value in params.items():
        if cls == "Wsts::RegisterMapI2c":
            if is_plain_number(value):
                continue
        elif cls == "Wsts::RegisterFile":
            if not key.startswith("reg.") or is_plain_number(value):
                continue
        elif cls == "Wsts::RmapTarget":
            # Bytes ("0x12 0x34"), or a signal stored there
            if not key.startswith("mem.") or all(is_plain_number(word) for word in value.split()):
                continue
        else:
            return
        try:
            parsed = signal(value)
        except SignalError as error:
            raise WstsError(f"{where}: model '{name}' parameter '{key}': {error}") from None
        if parsed.format is not None and cls in ("Wsts::RegisterMapI2c", "Wsts::RmapTarget") \
                and parsed.format.bytes > 1 and not parsed.format.explicit_order:
            raise WstsError(f"{where}: model '{name}' parameter '{key}': a format wider than a byte needs its byte "
                            "order: be or le after it (u16be, s24le, ...)")
        if parsed.format is not None and cls == "Wsts::RegisterFile" and parsed.format.explicit_order:
            raise WstsError(f"{where}: model '{name}' parameter '{key}': a register is a 32-bit word and has no "
                            "byte order: use u16, s8, ... without be or le")


def _cxx_flags(value, where: str) -> Dict[str, List[str]]:
    """`cmake.cxx_flags`: a list of flags for every module, or a mapping from a module
    directory (relative to the flight project) to its flags. One entry is one flag with
    its argument: `-include cstring`."""
    if value is None:
        return {}

    def flags(entries, what: str) -> List[str]:
        entries = [entries] if isinstance(entries, str) else entries
        if not isinstance(entries, list) or not all(isinstance(e, str) and e.strip() for e in entries):
            raise WstsError(f"{where}: {what} must be a list of compiler flags (one entry per flag, with its "
                            "argument: '-include cstring')")
        for entry in entries:
            if any(char in entry for char in '";$\n') or not entry.strip().startswith("-"):
                raise WstsError(f"{where}: {what}: '{entry}' is not a plain compiler flag (it must start with '-' "
                                "and have no quotes, ';' or '$' in it)")
        return [" ".join(entry.split()) for entry in entries]

    if isinstance(value, dict):
        # `"*"` is every module, as the list form is
        return {(ALL_MODULES if str(module).strip() == "*" else str(module).strip().rstrip("/")):
                flags(entries, f"cmake.cxx_flags.{module}") for module, entries in value.items()}
    return {ALL_MODULES: flags(value, "cmake.cxx_flags")}


def requirements(value, where: str) -> List[Requirement]:
    """`requires`: instance names, or `{component: <qualified component>}`"""
    if value is None:
        return []
    if not isinstance(value, list):
        value = [value]
    found: List[Requirement] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            found.append(Requirement(item.strip().replace("$", "")))
        elif isinstance(item, dict) and set(item) == {"component"} and isinstance(item["component"], str) \
                and item["component"].strip():
            found.append(Requirement(item["component"].strip().replace("$", ""), "component"))
        else:
            raise WstsError(f"{where}: each entry is an instance name, or {{component: <qualified component name>}} "
                            f"(met by any instance of it), not {item!r}")
    return found


def join_code(pieces) -> str:
    """Pieces of C++ one after the other, each starting on a line of its own"""
    text = ""
    for piece in pieces:
        if text and not text.endswith("\n"):
            text += "\n"
        text += piece
    return text


def _snippets(entries: list, where: str) -> List[Snippet]:
    """`setup.code` given as a list: C++ text, or `{code, requires}`"""
    snippets = []
    for entry in entries:
        if isinstance(entry, str):
            snippets.append(Snippet(entry))
            continue
        unknown = set(entry) - SNIPPET_KEYS if isinstance(entry, dict) else {"(neither C++ text nor a mapping)"}
        if unknown:
            raise WstsError(f"{where}: setup.code: unknown key(s): {unknown_keys(unknown, SNIPPET_KEYS)}. Each entry is "
                            "C++ text, or a mapping with code and requires")
        if not isinstance(entry.get("code"), str) or not entry["code"].strip():
            raise WstsError(f"{where}: setup.code: an entry with 'requires' needs 'code', the C++ text it keeps or drops")
        snippets.append(Snippet(entry["code"], requirements(entry.get("requires"), f"{where}: setup.code: requires")))
    return snippets


def load_manifest(path: Path) -> Manifest:
    if not path.is_file():
        raise WstsError(f"manifest not found: {path}")
    return parse_manifest(read_yaml(path), path)


def _seconds(value, what: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise WstsError(f"{what} must be a number of seconds, not negative")
    return repr(value) if isinstance(value, float) else str(value)


def _ground_link(relay: dict, where: str) -> Dict[str, str]:
    """`ground_relay`'s link keys as the relay's parameters"""
    link: Dict[str, str] = {}
    for key in ("uplink_bps", "downlink_bps", "downlink_buffer"):
        value = relay.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 2 ** 40:
            raise WstsError(f"{where}: ground_relay.{key} must be a whole number"
                            + (" of bytes" if key == "downlink_buffer" else " of bits a second (0: no limit)"))
        link[key] = str(value)
    passes = relay.get("passes")
    if passes is None:
        return link
    if isinstance(passes, dict):
        unknown = set(passes) - GROUND_PASS_KEYS
        if unknown:
            raise WstsError(f"{where}: ground_relay.passes: unknown key(s): {unknown_keys(unknown, GROUND_PASS_KEYS)}")
        if "period" not in passes or "duration" not in passes:
            raise WstsError(f"{where}: ground_relay.passes needs period and duration (and may have offset), in "
                            "seconds of simulated time")
        for key in ("period", "duration", "offset"):
            if key in passes:
                link[f"pass_{key}"] = _seconds(passes[key], f"{where}: ground_relay.passes.{key}")
        if float(passes["period"]) <= 0 or float(passes["duration"]) > float(passes["period"]):
            raise WstsError(f"{where}: ground_relay.passes: the period must be above 0 and the duration no longer")
        return link
    windows = []
    if not isinstance(passes, list) or not passes:
        raise WstsError(f"{where}: ground_relay.passes must be a list of [start, end] windows or a mapping of "
                        "period, duration and offset, in seconds of simulated time")
    for window in passes:
        if not isinstance(window, list) or len(window) != 2:
            raise WstsError(f"{where}: ground_relay.passes: each window is [start, end] in seconds, not {window!r}")
        start = _seconds(window[0], f"{where}: ground_relay.passes: a start")
        end = _seconds(window[1], f"{where}: ground_relay.passes: an end")
        if float(end) <= float(start):
            raise WstsError(f"{where}: ground_relay.passes: the window {window!r} ends before it starts")
        windows.append(f"{start}-{end}")
    link["passes"] = ",".join(windows)
    return link


def parse_manifest(data: dict, path: Optional[Path] = None) -> Manifest:
    where = str(path) if path else "manifest"
    unknown = set(data) - KNOWN_KEYS
    if unknown:
        raise WstsError(f"{where}: unknown key(s): {unknown_keys(unknown, KNOWN_KEYS, NESTED_KEYS)}")
    if "deployment" not in data:
        raise WstsError(f"{where}: 'deployment' is required (the deployment directory, relative to the project root)")
    manifest = Manifest(path=path, deployment=str(data["deployment"]).strip("/"))
    if data.get("project") is not None:
        manifest.project = str(data["project"])
    manifest.topology = data.get("topology")
    manifest.topology_dir = str(data["topology_dir"]).strip("/") if data.get("topology_dir") else None
    manifest.output = data.get("output")
    manifest.keep = [str(k) for k in data.get("keep", [])]
    manifest.requires = requirements(data.get("requires"), f"{where}: requires")
    gpio_endpoints = data.get("gpio_endpoints") or []
    if not isinstance(gpio_endpoints, list) or not all(isinstance(name, str) and name for name in gpio_endpoints):
        raise WstsError(f"{where}: gpio_endpoints must be a list of endpoint names")
    if len(set(gpio_endpoints)) != len(gpio_endpoints):
        raise WstsError(f"{where}: gpio_endpoints names an endpoint twice")
    manifest.gpio_endpoints = list(gpio_endpoints)
    relay = data.get("ground_relay")
    if relay is not None:
        unknown = set(relay) - GROUND_RELAY_KEYS if isinstance(relay, dict) else {"(not a mapping)"}
        if unknown:
            raise WstsError(f"{where}: ground_relay: unknown key(s): {unknown_keys(unknown, GROUND_RELAY_KEYS)}")
        endpoint = relay.get("endpoint")
        if not isinstance(endpoint, str) or not endpoint.strip():
            raise WstsError(f"{where}: ground_relay.endpoint must name the byte stream endpoint of the ground link "
                            "(the endpoint of the surrogate that replaces its driver)")
        manifest.ground_relay = endpoint.strip()
        if relay.get("model") is not None:
            model = relay["model"]
            if not isinstance(model, str) or not model.strip():
                raise WstsError(f"{where}: ground_relay.model must name a model of `models` that is the flight side of "
                                "the relay's endpoint")
            manifest.ground_relay_model = model.strip()
        manifest.ground_relay_link = _ground_link(relay, where)
        if relay.get("backlog") is not None:
            backlog = relay["backlog"]
            if isinstance(backlog, bool) or not isinstance(backlog, int) or not 0 <= backlog <= 2 ** 32:
                raise WstsError(f"{where}: ground_relay.backlog must be a number of bytes (0 drops downlink while no "
                                "ground system is connected)")
            manifest.ground_relay_backlog = backlog
    manifest.bridge = str(data.get("bridge", "none"))
    time = data.get("time") or {}
    unknown = set(time) - TIME_KEYS if isinstance(time, dict) else {"(not a mapping)"}
    if unknown:
        raise WstsError(f"{where}: time: unknown key(s): {unknown_keys(unknown, TIME_KEYS)}")
    mode = str(time.get("mode", "realtime")).lower()
    if mode not in TIME_MODES:
        raise WstsError(f"{where}: time.mode must be 'realtime' or 'stepped', not '{time.get('mode')}'")
    manifest.time_mode = TIME_MODES[mode]
    if time.get("epoch") is not None:
        manifest.time_epoch = _epoch(time["epoch"], where)
    if time.get("highest_priority") is not None:
        manifest.highest_priority = str(time["highest_priority"]).lower()
        if manifest.highest_priority not in ("low", "high"):
            raise WstsError(f"{where}: time.highest_priority must be 'low' (the lowest number is the most urgent, as on "
                            f"VxWorks) or 'high', not '{time['highest_priority']}'")
    if time.get("hung_task") is not None:
        manifest.hung_task = str(time["hung_task"]).lower()
        if manifest.hung_task not in HUNG_TASK:
            raise WstsError(f"{where}: time.hung_task must be 'watchdog' (simulated time goes on without a task that "
                            "hangs when a watchdog is there to catch it), 'stop' or 'go_on', not "
                            f"'{time['hung_task']}'")
    manifest.time_journal = _flag(time.get("journal", False), f"{where}: time.journal")
    if manifest.time_journal and manifest.time_mode != "stepped":
        raise WstsError(f"{where}: time.journal needs time.mode: stepped: a journal replays only in stepped time")
    manifest.reboot = _reboot(data, where)
    manifest.power = _power(data, where)
    manifest.memory = _memory(data, where)
    manifest.cpu = _cpu(data, where)
    manifest.tick_hz = _int(data.get("tick_hz", 10), f"{where}: tick_hz")
    manifest.catalogs = [str(c) for c in data.get("catalogs", [])]
    manifest.fpp_exclude = [str(g) for g in data.get("fpp_exclude", [])]
    manifest.defines = [str(d) for d in data.get("defines", [])]
    shims = data.get("shims") or []
    if not isinstance(shims, list) or not all(isinstance(name, str) for name in shims):
        raise WstsError(f"{where}: shims must be a list of operating system APIs: {', '.join(sorted(SHIMS))}")
    unknown = [name for name in shims if name.strip().lower() not in SHIMS]
    if unknown:
        raise WstsError(f"{where}: shims: no shim for {', '.join(unknown)}; there is one for: {', '.join(sorted(SHIMS))}")
    manifest.shims = list(dict.fromkeys(name.strip().lower() for name in shims))

    for entry in data.get("substitute", []):
        if "with" not in entry or ("instance" not in entry and "component" not in entry):
            raise WstsError(f"{where}: each 'substitute' entry needs 'with' and one of 'instance' or 'component'")
        unknown = set(entry) - SUBSTITUTE_KEYS
        if unknown:
            raise WstsError(f"{where}: 'substitute' entry for {entry.get('instance') or entry.get('component')}: "
                            f"unknown key(s): {unknown_keys(unknown, SUBSTITUTE_KEYS)}")
        manifest.substitutions.append(
            Substitution(
                surrogate=entry["with"],
                instance=entry.get("instance"),
                component=entry.get("component"),
                endpoint=None if _no_endpoint(entry.get("endpoint"), where) else entry.get("endpoint"),
                options=entry.get("options"),
                ports=_port_map(entry["ports"], f"{where}: substitute") if "ports" in entry else None,
                attributes=_attributes(entry, where),
                no_endpoint=_no_endpoint(entry.get("endpoint"), where),
                register_endpoint=_flag(entry.get("register_endpoint"), f"{where}: substitute: register_endpoint"),
                bytestream_endpoint=_flag(entry.get("bytestream_endpoint"), f"{where}: substitute: bytestream_endpoint"),
                gpio_endpoint=_flag(entry.get("gpio_endpoint"), f"{where}: substitute: gpio_endpoint"),
                i2c_endpoint=_flag(entry.get("i2c_endpoint"), f"{where}: substitute: i2c_endpoint"),
                spi_endpoint=_flag(entry.get("spi_endpoint"), f"{where}: substitute: spi_endpoint"),
            )
        )

    simulators = data.get("simulators") or {}
    if not isinstance(simulators, dict):
        raise WstsError(f"{where}: 'simulators' must be a mapping with any of: {', '.join(sorted(SIMULATOR_KEYS))}")
    unknown = set(simulators) - SIMULATOR_KEYS
    if unknown:
        raise WstsError(f"{where}: simulators: unknown key(s): {unknown_keys(unknown, SIMULATOR_KEYS)}")
    manifest.simulators = SimulatorsSpec(
        instances=[str(i).replace("$", "") for i in simulators.get("instances") or []],
        topologies=[str(i).replace("$", "") for i in simulators.get("topologies") or []],
        connections=[parse_connection(c, f"{where}: simulators") for c in simulators.get("connections") or []],
        headers=[str(h) for h in simulators.get("headers") or []],
    )
    if manifest.simulators.connections and not (manifest.simulators.instances or manifest.simulators.topologies):
        raise WstsError(f"{where}: simulators.connections needs simulators.instances or simulators.topologies: "
                        "connections are for instances the simulation adds")
    for entry in data.get("devices") or []:
        if not isinstance(entry, dict) or "instance" not in entry or "endpoint" not in entry:
            raise WstsError(f"{where}: each 'devices' entry needs 'instance' and 'endpoint'")
        unknown = set(entry) - DEVICE_KEYS
        if unknown:
            raise WstsError(f"{where}: device {entry['instance']}: unknown key(s): {unknown_keys(unknown, DEVICE_KEYS)}")
        manifest.devices.append(DeviceSpec(str(entry["instance"]).replace("$", ""), str(entry["endpoint"]),
                                           str(entry.get("options", ""))))

    for entry in data.get("models", []):
        for key in ("name", "class", "endpoint", "kind"):
            if key not in entry:
                raise WstsError(f"{where}: model entry is missing '{key}'")
        unknown = set(entry) - MODEL_KEYS
        if unknown:
            raise WstsError(f"{where}: model {entry['name']}: unknown key(s): {unknown_keys(unknown, MODEL_KEYS)}")
        kind = str(entry["kind"]).lower()
        if kind not in MODEL_KINDS:
            raise WstsError(f"{where}: model '{entry['name']}': kind must be one of {', '.join(sorted(MODEL_KINDS))}")
        manifest.models.append(
            ModelSpec(
                name=str(entry["name"]),
                cls=str(entry["class"]),
                header=str(entry.get("header", "Wsts/Core/Models.hpp")),
                endpoint=str(entry["endpoint"]),
                kind=kind,
                address=_model_address(entry, where),
                params={str(k): str(v) for k, v in (entry.get("params") or {}).items()},
                telemetry=_flag(entry.get("telemetry", True), f"{where}: model '{entry['name']}' telemetry"),
            )
        )
        check_model_params(manifest.models[-1].cls, manifest.models[-1].name, manifest.models[-1].params, where)

    control = data.get("control", {})
    if isinstance(control, str):
        control = {"enabled": control.lower() not in ("none", "off", "false")}
    elif isinstance(control, bool):
        control = {"enabled": control}
    manifest.control_enabled = bool(control.get("enabled", True))
    if "base_id" in control:
        manifest.control_base_id = _int(control["base_id"], f"{where}: control.base_id")
    if data.get("ids") is not None:
        manifest.id_window = id_window(data["ids"], where)

    sources = data.get("sources") or {}
    manifest.topology_fpp = sources.get("fpp")
    manifest.topology_sources = sources.get("topology")
    main = data.get("main") or {}
    manifest.main = MainSpec(
        generate=bool(main.get("generate", False)),
        declarations=str(main.get("declarations", "")),
        start=str(main.get("start", "")),
        stop=str(main.get("stop", "")),
        sources=main.get("sources", sources.get("main")),
    )
    if manifest.main.generate and not manifest.main.start:
        raise WstsError(f"{where}: main.generate needs main.start (the C++ expression that starts the deployment)")
    for key, code in (("start", manifest.main.start), ("stop", manifest.main.stop)):
        if manifest.main.generate and re.search(r"\bTODO\b(?![^/]*\*/)", code):
            raise WstsError(f"{where}: main.{key} is still to be written: '{code}'. Give the C++ expression that "
                            f"{key}s the deployment, as the target's start-up script does")

    setup = data.get("setup")
    if isinstance(setup, str):
        setup = {"code": setup}
    setup = setup or {}
    unknown = set(setup) - SETUP_KEYS if isinstance(setup, dict) else {"(neither C++ text nor a mapping)"}
    if unknown:
        raise WstsError(f"{where}: setup: unknown key(s): {unknown_keys(unknown, SETUP_KEYS)}. 'setup' is C++ text, or a "
                        f"mapping with {' and '.join(sorted(SETUP_KEYS))}")
    headers = setup.get("headers") or []
    if not isinstance(headers, list) or not all(isinstance(h, str) and h.strip() for h in headers):
        raise WstsError(f"{where}: setup.headers must be a list of header names, as they are written in #include <...>")
    code = setup.get("code") or ""
    if isinstance(code, list):
        snippets = _snippets(code, where)
        manifest.setup = SetupSpec(code=join_code(s.code for s in snippets), headers=[h.strip() for h in headers],
                                   snippets=snippets)
    else:
        manifest.setup = SetupSpec(code=str(code), headers=[h.strip() for h in headers])
    if manifest.setup.headers and not manifest.setup.code.strip():
        raise WstsError(f"{where}: setup.headers is given without setup.code: the headers are for that code")

    for entry in data.get("clocks") or []:
        if not isinstance(entry, dict) or "instance" not in entry or "hz" not in entry:
            raise WstsError(f"{where}: each 'clocks' entry needs 'instance' and 'hz'")
        unknown = set(entry) - CLOCK_KEYS
        if unknown:
            raise WstsError(f"{where}: clock {entry['instance']}: unknown key(s): {unknown_keys(unknown, CLOCK_KEYS)}")
        try:
            hz = float(entry["hz"])
        except (TypeError, ValueError):
            raise WstsError(f"{where}: clock {entry['instance']}: hz '{entry['hz']}' is not a number") from None
        if not 0.0 < hz <= MAX_CLOCK_HZ or round(hz * 1000) < 1:
            raise WstsError(
                f"{where}: clock {entry['instance']}: hz must be above 0 and at most {MAX_CLOCK_HZ:g} "
                f"(it is {entry['hz']}). The rate is in cycles per second of simulated time."
            )
        manifest.clocks.append(ClockSpec(str(entry["instance"]).replace("$", ""), hz, str(entry.get("options", ""))))

    run = data.get("run") or {}
    unknown = set(run) - RUN_KEYS if isinstance(run, dict) else {"(not a mapping)"}
    if unknown:
        raise WstsError(f"{where}: run: unknown key(s): {unknown_keys(unknown, RUN_KEYS)}")
    for name, value in (run.get("env") or {}).items():
        if not re.fullmatch(ENV_NAME, str(name)):
            raise WstsError(f"{where}: run.env: '{name}' is not an environment variable name")
        manifest.run_env[str(name)] = "" if value is None else str(value)
    models = run.get("models") or []
    if not isinstance(models, list) or not all(isinstance(entry, str) and entry.endswith(".py") for entry in models):
        raise WstsError(f"{where}: run.models must be a list of Python files (each defines serve(sim)), relative to "
                        "the manifest")
    manifest.run_models = [str(entry) for entry in models]
    from .dynamics import parse_specs

    manifest.dynamics = parse_specs(data.get("dynamics"), where, elements=None)
    gds_args = run.get("gds_args") or []
    if not isinstance(gds_args, list) or not all(isinstance(entry, (str, int)) for entry in gds_args):
        raise WstsError(f"{where}: run.gds_args must be a list of command line arguments for fprime-gds "
                        "(for example [--framing-selection, fprime])")
    manifest.run_gds_args = [str(entry) for entry in gds_args]

    telemetry = data.get("telemetry", {})
    if isinstance(telemetry, bool):
        telemetry = {key: telemetry for key in TELEMETRY_KEYS}
    unknown = set(telemetry) - TELEMETRY_KEYS if isinstance(telemetry, dict) else {"(not a mapping)"}
    if unknown:
        raise WstsError(f"{where}: telemetry: unknown key(s): {unknown_keys(unknown, TELEMETRY_KEYS)} (or true/false "
                        "for all of them)")
    for key in TELEMETRY_KEYS:
        manifest.telemetry[key] = _flag(telemetry.get(key, True), f"{where}: telemetry.{key}")

    files = data.get("files") or {}
    unknown = set(files) - FILES_KEYS if isinstance(files, dict) else {"(not a mapping)"}
    if unknown:
        raise WstsError(f"{where}: files: unknown key(s): {unknown_keys(unknown, FILES_KEYS)}")
    sandbox = files.get("sandbox")
    if sandbox is not None and (not isinstance(sandbox, str) or not sandbox.strip()):
        raise WstsError(f"{where}: files.sandbox must be a directory for the files of flight software, relative to "
                        "the generated directory (./wsts-files) or absolute")
    manifest.files_sandbox = None if sandbox is None else str(sandbox)

    cmake = data.get("cmake") or {}
    unknown = set(cmake) - CMAKE_KEYS
    if unknown:
        raise WstsError(f"{where}: cmake: unknown key(s): {unknown_keys(unknown, CMAKE_KEYS)}")
    for name, value in (cmake.get("cache") or {}).items():
        if not re.fullmatch(CACHE_NAME, str(name)):
            raise WstsError(f"{where}: cmake.cache: '{name}' is not a CMake variable name")
        values = value if isinstance(value, list) else [value]
        rendered = []
        for item in values:
            if isinstance(item, bool):
                item = "ON" if item else "OFF"
            item = str(item)
            if ";" in item or '"' in item or "\n" in item:
                raise WstsError(f"{where}: cmake.cache.{name}: write a list as a YAML list, without ';' or quotes")
            rendered.append(item)
        manifest.cmake_cache[str(name)] = rendered
    manifest.extra_subdirectories = [str(d) for d in cmake.get("extra_subdirectories", [])]
    manifest.exclude_subdirectories = [str(d) for d in cmake.get("exclude_subdirectories", [])]
    hosted = cmake.get("build_on_host") or []
    if not isinstance(hosted, list) or not all(isinstance(d, str) and d.strip() for d in hosted):
        raise WstsError(f"{where}: cmake.build_on_host must be a list of module directories, relative to the flight project")
    manifest.build_on_host = [d.strip() for d in hosted]
    manifest.extra_depends = [str(d) for d in cmake.get("depends", [])]
    manifest.cmake_include = [str(f) for f in cmake.get("include") or []]
    stubs = cmake.get("stub_variants") or []
    if not isinstance(stubs, list) or not all(isinstance(d, str) and d.strip() for d in stubs):
        raise WstsError(f"{where}: cmake.stub_variants must be a list of module directories, relative to the flight project")
    manifest.stub_variants = [d.strip() for d in stubs]
    manifest.cxx_flags = _cxx_flags(cmake.get("cxx_flags"), where)
    if cmake.get("bits") is not None:
        manifest.bits = _bits(cmake["bits"], f"{where}: cmake.bits")
    host = data.get("host") or {}
    unknown = set(host) - HOST_KEYS if isinstance(host, dict) else {"(not a mapping)"}
    if unknown:
        raise WstsError(f"{where}: host: unknown key(s): {unknown_keys(unknown, HOST_KEYS)}")
    ignore = host.get("ignore") or []
    if not isinstance(ignore, list):
        raise WstsError(f"{where}: host.ignore must be a list of header, library (-l<name>) and package names")
    manifest.host_ignore = [str(name).strip() for name in ignore]
    manifest.cmake_include_early = [str(f) for f in cmake.get("include_early") or []]
    libraries = data.get("libraries") or {}
    unknown = set(libraries) - LIBRARY_KEYS
    if unknown:
        raise WstsError(f"{where}: libraries: unknown key(s): {unknown_keys(unknown, LIBRARY_KEYS)}")
    manifest.sim_libraries = [str(d) for d in libraries.get("sim") or []]
    manifest.keep_libraries = [str(d) for d in libraries.get("keep", [])]
    manifest.drop_libraries = [str(d) for d in libraries.get("drop", [])]
    return manifest
