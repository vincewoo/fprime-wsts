"""Snapshots of a running simulation, and runs restored from them (docs/snapshots.md).

A snapshot is not an image of the process. It is a run's inputs up to a tick: in stepped
time a run given the same inputs at the same ticks records the same bytes, so a new run of
the same build, started on the same files and given the same inputs, reaches the same state.

- A run that may be snapshotted keeps a **journal** (`fprime-wsts run --journal`, or
  `time.journal` in the manifest): its recording from the first tick (every bus transaction
  and every action, at the tick it took effect in), a copy of the files flight software
  started with, and `journal.json` (the build, whether the run started paused, its
  environment). Its flight software gets a sandbox of its own, `<log dir>/files`.
- **Taking** a snapshot pauses the run between two ticks, waits until flight software has
  finished what it was given, and copies the journal so far: it ends with that pause.
- **Restoring** starts the same build held, on a copy of the snapshot's files, loads the
  journal as a scenario once the run's Python models are on their endpoints, and lets it
  replay: it stops where the pause was, at the snapshot's tick. Every bus transaction of the
  replay is compared with the journal's; the first that differs ends the restore and names
  the tick and endpoint. A restored run keeps a journal of its own, so it can be
  snapshotted again.

A run may have rebooted (docs/user-guide/reboots.md). Every boot records in a file of its own, and
a snapshot holds them one after the other, each begun by a `boot` line: the replay ends each boot
where the run did, by the same inputs, and whoever started it starts the next. In lockstep it is
the conductor that ends and starts them, at an instant that depends on when it was asked: it notes
what it does (`reboots.jsonl` in the element's log directory), and does the same in a restore.

A system in lockstep is snapshotted as a whole: every element's journal up to the instant
the system was held at, restored together under the conductor.

Plants (docs/dynamics.md) are not in a process to copy either. Their outputs are bridge
actions, in the journal; a snapshot also keeps each plant's trace up to its instant, and a
restore re-drives the plants along it (shadow mode), comparing every exchange, so that the
restored run goes on coupled from where the snapshotted one was.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from . import boots
from .fpp import WstsError

FORMAT = 1
#: Of a snapshot of a run that has rebooted, which an older toolkit cannot replay
FORMAT_REBOOTED = 2
#: In the log directory of a run (of each element, in a system)
JOURNAL = "journal.jsonl"
JOURNAL_META = "journal.json"
JOURNAL_FILES = "journal-files"
#: What the conductor of a system did as this element went down and booted (lockstep.Conductor)
REBOOTS = "reboots.jsonl"
#: The sandbox of a journaled or restored run's flight software, in its log directory
SANDBOX = "files"
#: In a snapshot (of each element, in a system)
SNAPSHOT_META = "snapshot.json"
#: Wall-clock seconds a restore may go without its tick advancing before it is given up
STALL_LIMIT = 60.0
#: The trace of a plant (docs/dynamics.md), in a log directory and in a snapshot
TRACE = "dynamics-{}.jsonl"


class SnapshotError(WstsError):
    """A snapshot cannot be taken or loaded"""


class RestoreMismatch(WstsError):
    """A restored run did not do what the snapshotted run did. `index` is the bus record
    (counted from 0) where they first differ, `expected` and `found` the two records."""

    def __init__(self, element: str, index: int, expected: Optional[str], found: Optional[str]):
        self.element = element
        self.index = index
        self.expected = expected
        self.found = found
        where = ""
        for line in (expected, found):
            if line:
                try:
                    record = json.loads(line)
                    where = f" at tick {record.get('tick')} on {record.get('endpoint')}"
                except ValueError:
                    pass
                break
        super().__init__(
            f"{element}: the restored run differs from the snapshotted one{where}, bus record {index}:\n"
            f"  snapshot: {expected or '(none: the restored run did more)'}\n"
            f"  restored: {found or '(none: the restored run stopped short)'}\n"
            "Something reached flight software that the journal does not hold: a ground command, a "
            "bridge client that served a device, code that waits on the host (the report's Time section), "
            "or another build")


def binary_digest(path: Path) -> str:
    """The SHA-256 of a deployment's executable: the build a snapshot belongs to"""
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for chunk in iter(lambda: file.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def bus_records(path: Path) -> List[str]:
    """The bus transactions of a recording, as written: what flight software did and was given"""
    with open(path) as file:
        return [line.rstrip("\n") for line in file if '"rec"' in line]


def journal_boots(path: Path) -> List[List[str]]:
    """The lines of a snapshot's journal, by boot"""
    found: List[List[str]] = [[]]
    with open(path) as file:
        for line in file:
            if '"op":"boot"' in line:
                found.append([])
            else:
                found[-1].append(line.rstrip("\n"))
    return found


def compare(element: str, expected: List[str], found: List[str]) -> None:
    """Raise RestoreMismatch at the first record that differs"""
    for index in range(max(len(expected), len(found))):
        a = expected[index] if index < len(expected) else None
        b = found[index] if index < len(found) else None
        if a != b:
            raise RestoreMismatch(element, index, a, b)


# ----------------------------------------------------------------------
# The journal
# ----------------------------------------------------------------------


def prepare_journal(simulation, sandbox: Optional[Path]) -> Path:
    """Before a journaled run starts: its recording, its own sandbox, and a copy of the files
    flight software starts with. Returns the sandbox the run's flight software is to use.
    `sandbox` is the manifest's (files.sandbox), or None."""
    log_dir = simulation.log_dir
    own = log_dir / SANDBOX
    if simulation.restore is None:
        shutil.rmtree(own, ignore_errors=True)
        if sandbox is not None and sandbox.is_dir():
            shutil.copytree(sandbox, own)  # the manifest's files, which the run must not change
        else:
            own.mkdir(parents=True)
    copy = log_dir / JOURNAL_FILES
    shutil.rmtree(copy, ignore_errors=True)
    shutil.copytree(own, copy)
    if simulation.record is None:
        simulation.record = str(log_dir / JOURNAL)
    (log_dir / REBOOTS).unlink(missing_ok=True)
    return own


#: One order for what is noted of all the elements of a system: one process runs them
_order = itertools.count(1)


def note_reboot(log_dir: Path, event: dict) -> None:
    with open(log_dir / REBOOTS, "a") as file:
        file.write(json.dumps({"seq": next(_order), **event}, separators=(",", ":")) + "\n")


def reboots(elements: Dict[str, "Snapshot"]) -> List[dict]:
    """What the conductor did to the elements of a snapshotted run, in order, each with its `element`"""
    noted = [{**event, "element": name} for name, snapshot in elements.items()
             for event in snapshot.meta.get("reboots", [])]
    return sorted(noted, key=lambda event: event["seq"])


def write_journal_meta(simulation, start_paused: bool, env: Dict[str, str]) -> None:
    meta = {
        "format": FORMAT,
        "deployment": simulation.binary.name,
        "directory": str(simulation.directory),
        "binary_sha256": binary_digest(simulation.binary),
        "journal": str(Path(simulation.record).resolve()),
        "files": str((simulation.log_dir / JOURNAL_FILES).resolve()),
        "start_paused": start_paused,
        "env": env,
        "reboot": simulation.reboot_settings,
        # What a step of flight code takes on the chip (processor.py): a restore goes on with it
        **({"cpu_step_ps": simulation.cpu["step_ps"]} if simulation.cpu.get("step_ps") else {}),
        # Started with a GDS, or as if with one (restored without one)
        "gds": bool(simulation.gds or (simulation.restore is not None and simulation.restore.meta.get("gds"))),
        "restored_from": str(simulation.restore.path) if simulation.restore is not None else None,
    }
    (simulation.log_dir / JOURNAL_META).write_text(json.dumps(meta, indent=2) + "\n")


def read_journal_meta(log_dir: Path) -> dict:
    path = Path(log_dir) / JOURNAL_META
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        raise SnapshotError(f"the run in {log_dir} keeps no journal: start it with fprime-wsts run --stepped "
                            "--journal (or time.journal in the manifest) to be able to snapshot it") from None


# ----------------------------------------------------------------------
# Plants' traces
# ----------------------------------------------------------------------


def copy_traces(log_dir: Path, target: Path, seconds: float) -> List[str]:
    """Copy the trace of every plant of a run (dynamics-<name>.jsonl in its log directory) up
    to `seconds` of simulated time: the exchanges before the instants the snapshot holds.
    Returns the plants' names."""
    names = []
    for source in sorted(Path(log_dir).glob(TRACE.format("*"))):
        name = source.name[len("dynamics-"):-len(".jsonl")]
        kept = []
        for line in source.read_text().splitlines():
            try:
                if json.loads(line)["t"] <= seconds + 1e-9:
                    kept.append(line)
            except (ValueError, KeyError, TypeError):
                break  # a line being written as the run was paused: not one of the snapshot's
        (target / source.name).write_text("".join(line + "\n" for line in kept))
        names.append(name)
    return names


def load_traces(snapshot: "Snapshot") -> Dict[str, List[dict]]:
    """The plants' traces a snapshot holds, by plant"""
    found = {}
    for name in snapshot.meta.get("plants", []):
        path = snapshot.path / TRACE.format(name)
        try:
            found[name] = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        except (OSError, ValueError) as error:
            raise SnapshotError(f"{snapshot.path}: the trace of plant '{name}' cannot be read: {error}") from None
    return found


# ----------------------------------------------------------------------
# Snapshots
# ----------------------------------------------------------------------


@dataclass
class Snapshot:
    """A snapshot on disk: of one deployment, or of a system (`elements`, one each)"""
    path: Path
    meta: dict
    elements: Dict[str, "Snapshot"] = field(default_factory=dict)

    @property
    def is_system(self) -> bool:
        return self.meta.get("kind") == "system"

    @property
    def tick(self) -> int:
        return int(self.meta["tick"])

    @property
    def boots(self) -> int:
        """How often the computer had booted"""
        return int(self.meta.get("boots", 1))

    @property
    def down(self) -> bool:
        """The computer was down: rebooting, or without power"""
        return bool(self.meta.get("down"))

    @property
    def journal(self) -> Path:
        return self.path / JOURNAL

    @property
    def files(self) -> Path:
        return self.path / SANDBOX

    @property
    def directory(self) -> Path:
        """The generated directory of the deployment (or system) it was taken of"""
        return Path(self.meta["directory"])

    def describe(self) -> dict:
        found = {"path": str(self.path), **{k: v for k, v in self.meta.items() if k != "format"}}
        if self.is_system:
            found["elements"] = {name: element.describe() for name, element in self.elements.items()}
        return found


def load(path) -> Snapshot:
    path = Path(path).resolve()
    try:
        meta = json.loads((path / SNAPSHOT_META).read_text())
    except (OSError, ValueError):
        raise SnapshotError(f"{path} is not a snapshot (no {SNAPSHOT_META})") from None
    if meta.get("format") not in (FORMAT, FORMAT_REBOOTED):
        raise SnapshotError(f"{path}: a snapshot of format {meta.get('format')}; this toolkit reads formats {FORMAT} "
                            f"and {FORMAT_REBOOTED}")
    snapshot = Snapshot(path, meta)
    if snapshot.is_system:
        snapshot.elements = {name: load(path / name) for name in meta["elements"]}
    return snapshot


def find(directory) -> List[Snapshot]:
    """The snapshots under a directory, oldest first"""
    found = []
    for meta in sorted(Path(directory).rglob(SNAPSHOT_META)):
        try:
            snapshot = load(meta.parent)
        except SnapshotError:
            continue
        if snapshot.meta.get("kind") == "element":
            continue  # part of a system snapshot
        found.append(snapshot)
    return sorted(found, key=lambda s: s.meta.get("created", ""))


def _copy_element(log_dir: Path, target: Path, tick: int, status: dict, kind: str) -> dict:
    meta = read_journal_meta(log_dir)
    target.mkdir(parents=True)
    # Every boot has recorded in a file of its own
    recorded = boots.by_boot(meta["journal"])
    with open(target / JOURNAL, "w") as journal:
        for boot, path in recorded:
            if boot > 1:
                journal.write(json.dumps({"op": "boot", "boot": boot}, separators=(",", ":")) + "\n")
            journal.write(path.read_text())
    shutil.copytree(meta["files"], target / SANDBOX)
    booted = recorded[-1][0]
    if not status.get("down") and booted != int(status.get("boot", 1)):
        raise SnapshotError(f"{log_dir} has recordings of {booted} boot(s), and the computer is in its boot "
                            f"{status.get('boot')}")
    noted = [json.loads(line) for line in (log_dir / REBOOTS).read_text().splitlines()] \
        if (log_dir / REBOOTS).is_file() else []
    snapshot = {
        "format": FORMAT_REBOOTED if booted > 1 or status.get("down") else FORMAT,
        "kind": kind,
        "deployment": meta["deployment"],
        "directory": meta["directory"],
        "binary_sha256": meta["binary_sha256"],
        "tick": tick,
        "tick_period_ns": int(status.get("tick_period_ns", 0)),
        "sim_seconds": float(status.get("sim_seconds", 0.0)),
        "start_paused": meta["start_paused"],
        "env": meta.get("env", {}),
        "reboot": meta.get("reboot", {}),
        **({"cpu_step_ps": meta["cpu_step_ps"]} if "cpu_step_ps" in meta else {}),
        "gds": meta.get("gds", False),
        **({"boots": booted} if booted > 1 else {}),
        **({"down": True} if status.get("down") else {}),
        **({"reboots": noted} if noted else {}),
        "records": len(bus_records(target / JOURNAL)),
        "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "taken_from": str(log_dir),
    }
    (target / SNAPSHOT_META).write_text(json.dumps(snapshot, indent=2) + "\n")
    return snapshot


def _hold(sim, timeout: float) -> dict:
    """Pause a deployment that steps itself, and leave flight software to finish. One that goes down
    meanwhile, or is down, boots first, which takes no simulated time of its own: it then is paused as it was"""
    from .bridge import BridgeError, ConnectionLost

    deadline = time.monotonic() + timeout
    while True:
        try:
            if sim.lost:
                sim.reconnect(timeout=0.1)
            sim.pause()
            sim.wait_quiescent(timeout=timeout)
            status = sim.status()
            if not status.get("reboot"):
                return status
        except ConnectionLost:
            pass
        except BridgeError:
            if not sim.lost:
                raise
        if time.monotonic() >= deadline:
            raise SnapshotError(f"the deployment did not come to rest within {timeout:g} s of being paused")
        time.sleep(0.02)


def take(target, path, resume: Optional[bool] = None, timeout: float = 30.0) -> Snapshot:
    """Snapshot the run of a generated directory (or of a log directory): one deployment, or a
    whole system. The run is paused between two ticks for it; `resume` (default: whether it
    was running) lets it go on afterwards. `path` must not exist."""
    from .bridge import WstsBridge, WstsSystem
    from .runner import read_run_file

    path = Path(path).resolve()
    if path.exists():
        raise SnapshotError(f"{path} exists already: a snapshot is written to a new directory")
    target = Path(target).resolve()
    run = read_run_file(target)
    if run is None:
        raise SnapshotError(f"nothing is running from {target}")
    log_dir = target / "wsts-logs" if (target / "wsts-logs" / "wsts-run.json").is_file() else target
    if "elements" in run:
        return _take_system(target, log_dir, run, path, resume, timeout)
    conducted = bool(run.get("conducted"))  # a deployment with plants, in lockstep as a system of one
    with WstsBridge(run["bridge"], request_timeout=timeout) as sim:
        before = sim.status()
        if not before.get("stepped") or (before.get("lockstep") and not conducted):
            raise SnapshotError("a snapshot needs a run in stepped time (fprime-wsts run --stepped --journal); "
                                "an element of a system in lockstep is snapshotted with its system")
        read_journal_meta(log_dir)  # before the run is touched
        if conducted:
            # Its conductor takes the instant it is in, sees the pause and holds
            sim.pause()
            status = _wait_held({"deployment": sim}, timeout)["deployment"]
        else:
            status = _hold(sim, timeout)
        try:
            meta = _copy_element(log_dir, path, int(status["tick"]), status, "deployment")
            if conducted:
                meta.update(conducted=True, plants=copy_traces(log_dir, path, float(status.get("sim_seconds", 0.0))))
                (path / SNAPSHOT_META).write_text(json.dumps(meta, indent=2) + "\n")
        except BaseException:
            shutil.rmtree(path, ignore_errors=True)
            raise
        if resume if resume is not None else not before.get("paused"):
            sim.resume()
    return Snapshot(path, meta)


def _take_system(target: Path, log_dir: Path, run: dict, path: Path, resume: Optional[bool],
                 timeout: float) -> Snapshot:
    from .bridge import WstsSystem

    # The generated directory of the system: given, or named by the run (from its log directory)
    generated = Path(run.get("directory", target))
    try:
        description = json.loads((generated / "wsts-system.json").read_text())
    except (OSError, ValueError):
        raise SnapshotError(f"{generated} is not the generated directory of a system (no wsts-system.json)") from None
    for element in description["elements"]:
        element["bridge"] = run["elements"][element["name"]]
    description["log_dir"] = str(log_dir)  # where the run says which computers are down
    with WstsSystem(description) as system:
        before = system.status()
        if not all(status.get("lockstep") or status.get("down") for status in before.values()):
            raise SnapshotError("a snapshot of a system needs it in lockstep (fprime-wsts run <system> --stepped "
                                "--journal)")
        for name in before:
            read_journal_meta(log_dir / name)
        was_running = not any(status.get("paused") for status in before.values())
        system.pause()
        # The conductor takes the instant it is in, sees the pause and holds: wait until every
        # element stays where it is, with nothing outstanding
        settled = _wait_held(system, timeout)
        path.mkdir(parents=True)
        try:
            elements = {}
            for name, status in settled.items():
                if status.get("down"):
                    left = boots.read_state(log_dir / name / boots.STATE_FILE)
                    status = {"down": True, "tick": left["tick"], "tick_period_ns": left["period_ns"],
                              "sim_seconds": left["tick"] * left["period_ns"] / 1e9}
                elements[name] = _copy_element(log_dir / name, path / name, int(status["tick"]), status, "element")
            meta = {
                "format": max(element["format"] for element in elements.values()),
                "kind": "system",
                "system": description["system"],
                "directory": str(generated),
                "elements": {name: element["tick"] for name, element in elements.items()},
                "sim_seconds": max(element["sim_seconds"] for element in elements.values()),
                "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            plants = copy_traces(log_dir, path, meta["sim_seconds"])
            if plants:
                meta["plants"] = plants
            (path / SNAPSHOT_META).write_text(json.dumps(meta, indent=2) + "\n")
        except BaseException:
            shutil.rmtree(path, ignore_errors=True)
            raise
        if resume if resume is not None else was_running:
            system.resume()
    return load(path)


def _wait_held(system, timeout: float) -> Dict[str, dict]:
    """Wait until every element (a WstsSystem, or bridges by name) is paused, quiescent and stays
    at its tick: its conductor holds"""
    began = time.monotonic()
    deadline = began + timeout
    last: Optional[Dict[str, int]] = None
    since = time.monotonic()
    while time.monotonic() < deadline:
        statuses = {name: bridge.status() for name, bridge in system.items()} if isinstance(system, dict) \
            else system.status()
        ticks = {name: -1 if status.get("down") else int(status["tick"]) for name, status in statuses.items()}
        if all(status.get("down") for status in statuses.values()):
            # Nobody to pause, and nobody to tell the time. In a run that goes on, one boots
            if time.monotonic() >= min(deadline, began + 5):
                raise SnapshotError("every computer of the system is down: take the snapshot once one has booted")
            last = None
            time.sleep(0.02)
            continue
        for name, status in statuses.items():
            if not status.get("down") and not status.get("paused"):
                system[name].pause()  # it was booting as the others were paused
        quiet = all(status.get("down") or (status.get("paused") and not status.get("activity"))
                    for status in statuses.values())
        if quiet and ticks == last and time.monotonic() - since >= 0.3:
            return statuses
        if ticks != last or not quiet:
            last, since = ticks, time.monotonic()
        time.sleep(0.05)
    raise SnapshotError(f"the system did not come to rest within {timeout:g} s of being paused")


# ----------------------------------------------------------------------
# Restoring
# ----------------------------------------------------------------------


def check_build(simulation, snapshot: Snapshot) -> None:
    digest = binary_digest(simulation.binary)
    if digest != snapshot.meta["binary_sha256"]:
        raise SnapshotError(
            f"{snapshot.path} was taken of another build of {snapshot.meta['deployment']} (its executable's "
            f"SHA-256 is {snapshot.meta['binary_sha256'][:12]}…, this one's {digest[:12]}…). A snapshot replays "
            "the run's inputs, which only the same build answers the same way: rebuild from the state it was "
            "taken at, or take a new one")


def prepare_restore(simulation, snapshot: Snapshot) -> Path:
    """Before a restored run starts: the build, and its sandbox from the snapshot's files.
    Returns the sandbox."""
    check_build(simulation, snapshot)
    own = simulation.log_dir / SANDBOX
    shutil.rmtree(own, ignore_errors=True)
    shutil.copytree(snapshot.files, own)
    return own


def start_replay(simulation, snapshot: Snapshot) -> None:
    """Once a restored run is up (held, its models on their endpoints): load the journal and
    let it replay. A run that started running is let go, as that one was."""
    from .bridge import WstsBridge

    with WstsBridge(simulation.bridge, request_timeout=30) as sim:
        sim.request("scenario_load", path=str(snapshot.journal), mode="journal")
        sim.request("scenario_start")
        if not snapshot.meta.get("start_paused"):
            sim.resume()


def replay_done(status: dict, snapshot: Snapshot) -> bool:
    if snapshot.down:
        return bool(status.get("down"))
    return (int(status.get("boot", 1)) == snapshot.boots and status.get("paused") and status.get("scenario_state") == "completed"
            and int(status.get("tick", -1)) == snapshot.tick)


def check_replay(simulation, snapshot: Snapshot, element: str) -> None:
    """Compare every bus record of the replay with the journal's, boot by boot"""
    expected = [[line for line in lines if '"rec"' in line] for lines in journal_boots(snapshot.journal)]
    found = [bus_records(path) for path in boots.files(simulation.record)]
    before = 0
    for boot in range(max(len(expected), len(found))):
        a = expected[boot] if boot < len(expected) else []
        try:
            compare(element, a, found[boot] if boot < len(found) else [])
        except RestoreMismatch as mismatch:
            raise RestoreMismatch(element, before + mismatch.index, mismatch.expected, mismatch.found) from None
        before += len(a)


def complete_restore(simulation, snapshot: Snapshot) -> dict:
    """Wait until a restored deployment has replayed its journal to the snapshot's tick, then
    check it. Returns its status there."""
    from .bridge import BridgeError, WstsBridge

    def differs(tick: int) -> RestoreMismatch:
        return RestoreMismatch(snapshot.meta["deployment"], -1, f'{{"tick": {snapshot.tick}}}', f'{{"tick": {tick}}}')

    with WstsBridge(simulation.bridge, request_timeout=30) as sim:
        last_tick, since = -1, time.monotonic()
        while True:
            if simulation.gone():
                raise WstsError(simulation.boot_error or f"the restored run exited (code {simulation.sim.poll()}) at tick "
                                                         f"{last_tick}; see {simulation.sim_log}")
            try:
                if sim.lost:
                    sim.reconnect(timeout=0.1)  # it reboots, as the snapshotted run did
                status = sim.status()
            except BridgeError:
                if not sim.lost:
                    raise
                status = {"tick": last_tick}
            if status.get("stuck"):
                raise WstsError(f"the restored run did not finish tick {status.get('tick')}: {status['stuck']}")
            tick = int(status.get("tick", 0))
            if replay_done(status, snapshot):
                break
            if (status.get("paused") and status.get("scenario_state") == "completed") or tick > snapshot.tick:
                # Its journal ends with a pause at the snapshot's tick, in the same boot
                check_replay(simulation, snapshot, snapshot.meta["deployment"])
                raise differs(tick)
            if tick != last_tick:
                last_tick, since = tick, time.monotonic()
            elif time.monotonic() - since > STALL_LIMIT:
                raise WstsError(f"the restored run has not moved from tick {tick} for {STALL_LIMIT:g} s "
                                f"(the snapshot is at tick {snapshot.tick})")
            time.sleep(0.02)
        sim.wait_quiescent(timeout=30)
        check_replay(simulation, snapshot, snapshot.meta["deployment"])
        return sim.status()
