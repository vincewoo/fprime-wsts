"""Lockstep: the elements of a system stepped together in simulated time.

Phase 4 of stepped time (docs/stepped-time.md). Every element runs in stepped time with
`lockstep` on: it takes a tick only when it is granted one. The conductor advances the
system's simulated time instant by instant. An instant is the next time at which any
element has a tick (Cdh at 10 Hz and Payload at 20 Hz give one every 50 ms, with Cdh in
every other one). The conductor grants one tick to each element due at that instant, all
at once, and waits until every one of them has finished it.

What a link brings is tagged with the simulated time it was sent at and held by the
receiving element until its first tick later than that. Before granting a tick, the
conductor tells the receiving end how many messages the other end had sent by the end of
the last instant: the tick waits for them, so a slow host cannot make one arrive a tick
late. What elements send to each other in the same instant goes to the next one.
What flight software sends while an action is applied between two instants is stamped with
the time of the next one, as the action is recorded in it: it goes to the instant after.

Plants (docs/dynamics.md) are stepped between instants. Their exchange rides in the grants:
the actions a plant writes are applied by an element just before its tick, and what the next
exchange reads is answered just after it, one round trip per element and instant
(`exchange_in_grant`).

Actions are applied between instants. A system scenario places them on the system's
time base, in simulated seconds:

    {"time": 2.0, "element": "payload", "op": "inject_bytes", "endpoint": "sensorUart", "text": "$TEMP,95.5\\n"}
    {"time": 3.0, "link": "hub", "op": "fault_set", "kind": "drop", "direction": "a_to_b"}

A computer that reboots (docs/user-guide/reboots.md) goes down between two instants. The others go
on without it, an instant still falls on each of its ticks (so plants keep their rhythm), and after
its boot time it is started again and joins at the tick the system's time has got to.

The conductor has bridge connections of its own: the requests that grant ticks block their
connection until the ticks are finished.
"""

from __future__ import annotations

import json
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from . import boots
from .boots import STAYS_SET
from .bridge import BridgeError, ConnectionLost, WstsBridge, link_traffic, power_status
from .fpp import WstsError

#: Wall-clock seconds an element may take over one instant before the conductor gives up.
#: An element reports a tick that does not finish itself, after WSTS_STEP_LIMIT_MS (10 s).
INSTANT_LIMIT = 60.0
#: ... and to apply what its journal holds between two instants, when a run is restored
REPLAY_LIMIT = 30.0


class LockstepError(BridgeError):
    """The system cannot be stepped, or an element stopped in the middle of an instant"""


class Stuck(LockstepError):
    """An element did not finish a tick. `stuck` maps each such element to where its work is."""

    def __init__(self, stuck: Dict[str, str], time_ns: int):
        self.stuck = stuck
        self.time_ns = time_ns
        super().__init__("; ".join(f"{name}: {why}" for name, why in stuck.items())
                         + f" (at {time_ns / 1e9:g} s of simulated time)")


@dataclass
class Down:
    """A computer that is down, on its way to its next boot"""
    cause: str
    boot_ns: Optional[int]  # the simulated time at which its start-up runs; None while its power is off
    period_ns: int  # of its ticks
    #: What was set on it meanwhile (boots.STAYS_SET), each with the time it was
    waiting: List[Tuple[int, dict]] = field(default_factory=list)
    unpowered: bool = False  # another computer has cut its power


def _seconds_to_ns(seconds: float) -> int:
    return int(round(float(seconds) * 1e9))


class SystemScenario:
    """Actions on the time base of a whole system: one JSON object per line, with `time` in
    simulated seconds from the start of the scenario, and `element` (or, for `fault_set` and
    `fault_clear`, `link`) saying where. The rest of the line is the action, as in an
    element's scenario. Blank lines and lines starting with # are skipped."""

    def __init__(self, steps: List[Tuple[int, dict]], path: str = "<scenario>"):
        self.path = path
        self.steps = sorted(steps, key=lambda step: step[0])  # stable: lines at one time keep their order
        self.next = 0
        self.start_ns: Optional[int] = None

    @classmethod
    def load(cls, path, elements: List[str], links: List[str]) -> "SystemScenario":
        steps: List[Tuple[int, dict]] = []
        for number, line in enumerate(Path(path).read_text().splitlines(), 1):
            text = line.strip()
            if not text or text.startswith("#"):
                continue
            where = f"{path}:{number}"
            try:
                step = json.loads(text)
            except ValueError as error:
                raise LockstepError(f"{where}: {error}") from None
            if not isinstance(step, dict) or "op" not in step:
                raise LockstepError(f"{where}: a line of a system scenario is an action with an 'op'")
            if "time" not in step:
                raise LockstepError(f"{where}: no 'time' (simulated seconds from the start of the scenario); "
                                    "a system has no one tick count")
            if "link" in step:
                if step["op"] not in ("fault_set", "fault_clear"):
                    raise LockstepError(f"{where}: a link takes fault_set and fault_clear only, not {step['op']}")
                if step["link"] not in links:
                    raise LockstepError(f"{where}: no link '{step['link']}' in this system "
                                        f"({', '.join(links) or 'none'})")
            elif step.get("element") not in elements:
                raise LockstepError(f"{where}: say which element the action is for: \"element\": one of "
                                    + ", ".join(elements))
            try:
                at = _seconds_to_ns(step.pop("time"))
            except (TypeError, ValueError):
                raise LockstepError(f"{where}: 'time' is a number of seconds") from None
            if at < 0:
                raise LockstepError(f"{where}: 'time' is not negative")
            steps.append((at, step))
        return cls(steps, str(path))

    @property
    def done(self) -> bool:
        return self.next >= len(self.steps)

    @property
    def end_ns(self) -> int:
        """Time of the last action, from the start of the scenario"""
        return self.steps[-1][0] if self.steps else 0

    def due(self, system_ns: int) -> List[dict]:
        """The actions whose time the system has reached"""
        if self.start_ns is None:
            self.start_ns = system_ns
        found = []
        while self.next < len(self.steps) and self.start_ns + self.steps[self.next][0] <= system_ns:
            found.append(self.steps[self.next][1])
            self.next += 1
        return found


class Conductor:
    """Steps the elements of a system together (lockstep). `system` is what `WstsSystem`
    takes: the generated system directory, its wsts-system.json, or that file's content."""

    def __init__(self, system, connect_timeout: float = 10.0, request_timeout: float = 5.0, dynamics=True,
                 exchange_in_grant: bool = True):
        """`dynamics`: the plants to step between instants (docs/dynamics.md). True takes those
        of the system's description, False none, and a list gives specs (dynamics.parse_specs)
        whose paths are relative to the generated directory. `exchange_in_grant`: carry the
        plants' writes and reads in the grants of the elements that take them (their status
        says `exchange_in_grant`); False sends them as requests of their own, as before."""
        from .bridge import WstsSystem

        # Connections of its own: a grant blocks its connection until the tick is finished
        self.system = WstsSystem(system, connect_timeout=connect_timeout, request_timeout=request_timeout)
        missing = [element["name"] for element in self.system.description["elements"]
                   if element["name"] not in self.system.elements]
        if missing:
            self.system.close()
            raise LockstepError(f"element(s) {', '.join(missing)} have no bridge: a system is stepped through the "
                                "bridges of all its elements")
        self.bridges: Dict[str, WstsBridge] = self.system.elements
        # (link, element at one end, element at the other)
        self.ends: List[Tuple[str, str, str]] = []
        for name, link in self.system.links.items():
            self.ends.append((name, link["a"]["element"], link["b"]["element"]))
            self.ends.append((name, link["b"]["element"], link["a"]["element"]))
        self.state: Dict[str, dict] = {}  # of the elements that are up
        self.down: Dict[str, Down] = {}
        # Computers that another one switches (docs/user-guide/power.md): element -> (that one, its supply)
        self.feeds: Dict[str, Tuple[str, str]] = {
            element["name"]: (element["power"]["element"], element["power"]["supply"])
            for element in self.system.description["elements"] if element.get("power")}
        self._cuts: Dict[str, int] = {}  # how often each has been switched off, as far as this conductor has acted on it
        self._replaying = False  # a journal is replayed: what it holds is not sent again
        self._unswitched: Dict[str, bool] = {}  # whether it has power while the computer that switches it is down
        self._time_ns = 0  # of the last instant this conductor took
        self.instants = 0  # instants taken by this conductor
        self.exchange_in_grant = exchange_in_grant
        # What the plants' queries last answered, by element and query (_query_key): given by
        # the element's last grant, and good until anything else reads or acts on it (refresh)
        self.answers: Dict[str, Dict[str, object]] = {}
        self.couplings = []
        specs = self.system.description.get("dynamics", []) if dynamics is True else (dynamics or [])
        if specs:
            from . import dynamics as plants

            description = self.system.description
            base = Path(description.get("directory") or ".")
            trace = description.get("log_dir") or (str(base / "wsts-logs") if description.get("directory") else None)
            names = list(self.bridges)
            try:
                self.couplings = plants.couplings(specs, self.bridges, base, Path(trace) if trace else None,
                                                  default_element=names[0] if len(names) == 1 else None)
            except plants.DynamicsError:
                self.system.close()
                raise

    def close(self, boot: bool = False) -> None:
        """`boot`: start the elements that are down before their time is up, since nobody else will"""
        try:
            if boot:
                for name in list(self.down):
                    try:
                        self._boot(name, self.time_ns)
                    except (WstsError, BridgeError):
                        pass  # the run is being stopped
            for coupling in self.couplings:
                coupling.stop()
        finally:
            self.system.close()

    def shadow_plants(self, traces: Dict[str, List[dict]]) -> None:
        """A restore (docs/dynamics.md, phase 3): re-drive each plant along its trace in the
        snapshot while `advance_to` replays the journal, comparing instead of writing. Every
        plant of this conductor must have one."""
        from .dynamics import DynamicsError

        for coupling in self.couplings:
            if coupling.name not in traces:
                raise DynamicsError(f"the snapshot holds no trace of plant '{coupling.name}': it was taken of a run "
                                    "without it. Restore it without plants (dynamics=False), or take the snapshot "
                                    "again with the plant")
            coupling.shadow(traces[coupling.name])

    def end_shadow(self) -> None:
        """The restore is at the snapshot: each plant must have taken every exchange of its
        trace again. From here the plants are coupled as usual, from where the restore left them."""
        for coupling in self.couplings:
            coupling.end_shadow()

    def dynamics(self, name: Optional[str] = None) -> dict:
        """What the plants were last given and gave (`time`, `inputs`, `outputs`), by name; or
        one plant's"""
        found = {coupling.name: coupling.state for coupling in self.couplings}
        if name is None:
            return found
        if name not in found:
            raise LockstepError(f"no plant '{name}' in this system ({', '.join(found) or 'none'})")
        return found[name]

    def __enter__(self) -> "Conductor":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ---- State ----

    def refresh(self, names: Optional[List[str]] = None) -> Dict[str, dict]:
        """Read the status of the elements (all of them by default). What their last grants
        answered for the plants is forgotten: the elements are read again because something
        else may have acted on them (a call from outside, a pause, a scenario's actions)."""
        lost = []
        for name in self.up() if names is None else names:
            self.answers.pop(name, None)
            try:
                self.state[name] = self.bridges[name].status()
            except ConnectionLost as error:
                lost.append((name, error))
        self._crashed(lost, self.time_ns)
        return self.state

    def up(self) -> List[str]:
        """The elements that are not down, in the order of the system"""
        return [name for name in self.bridges if name not in self.down]

    def check(self) -> None:
        """Raise LockstepError unless every element is in lockstep and knows its tick period"""
        problems = []
        for name, status in self.state.items():
            if not status.get("lockstep"):
                problems.append(f"{name} is not in lockstep" + ("" if "lockstep" in status else
                                " (its deployment was built by an older fprime-wsts: build it again)"))
            elif not status.get("tick_period_ns"):
                problems.append(f"{name}'s tick source has not said how long a tick is yet")
        if problems:
            raise LockstepError("; ".join(problems))

    def wait_ready(self, timeout: float = 20.0, alive: Callable[[], bool] = lambda: True,
                   names: Optional[List[str]] = None) -> None:
        """Wait until every element is in lockstep, has settled after start-up and knows its
        tick period: the state the first instant must meet in every run"""
        deadline = time.monotonic() + timeout
        while True:
            self.refresh(names)
            waiting = [name for name, status in self.state.items() if names is None or name in names
                       if not (status.get("tick_period_ns") and status.get("settled", True))]
            if not waiting:
                break
            if time.monotonic() >= deadline or not alive():
                raise LockstepError(f"element(s) {', '.join(waiting)} did not settle after start-up and say how long "
                                    f"a tick is within {timeout:g} s")
            time.sleep(0.02)
        self.check()

    def element_ns(self, name: str) -> int:
        status = self.state[name]
        return int(status["tick"]) * int(status["tick_period_ns"])

    @property
    def time_ns(self) -> int:
        """The system's simulated time: that of the last instant taken. Each element is at its
        own last tick, at or before it."""
        return max([self._time_ns, *(self.element_ns(name) for name in self.state)])

    def _next_tick_ns(self, name: str) -> int:
        """The time of an element's next tick. One that is down keeps its place in time."""
        if name in self.down:
            period = self.down[name].period_ns
            return (self.time_ns // period + 1) * period
        return (int(self.state[name]["tick"]) + 1) * int(self.state[name]["tick_period_ns"])

    def next_instant(self) -> Tuple[int, List[str]]:
        """The time of the next instant, and the elements that take a tick at it"""
        upcoming = {name: self._next_tick_ns(name) for name in self.bridges if name in self.state or name in self.down}
        at = min(upcoming.values())
        return at, [name for name in self.up() if upcoming[name] == at]

    def expectations(self, name: str) -> Dict[str, int]:
        """What each link of an element will have received before its next tick: what the
        other end had sent by the end of the last instant"""
        found = {}
        for link, here, there in self.ends:
            if here == name:
                sent = self.state.get(there, {}).get("link_traffic", {}).get(link, {}).get("sent", 0)
                found[f"expect.{link}"] = int(sent)
        return found

    def paused(self) -> List[str]:
        return [name for name, status in self.state.items() if status.get("paused")]

    # ---- Reboots (docs/user-guide/reboots.md) ----

    def _supervisor(self, name: str):
        """The runner.Simulation of an element: only who started a computer can start it again"""
        from .runner import supervisor

        found = supervisor(self.bridges[name].address)
        if found is None:
            raise LockstepError(f"element {name} was asked to reboot, and this process cannot start it again, since "
                                "another one started the run. A run of `fprime-wsts run --stepped` reboots its "
                                "computers itself while it runs freely: resume it, and do not step it from here")
        return found

    def _note(self, name: str, event: str, **fields) -> None:
        """Something this conductor did to a computer that goes down or boots, between two instants: a journaled
        run keeps it, since the elements' own journals cannot say it, and a restore does it again (_redo)"""
        from .runner import supervisor

        simulation = supervisor(self.bridges[name].address)
        if simulation is not None:
            simulation.note_reboot({"time_ns": self.time_ns, "event": event, **fields})

    def turn_over(self, until_ns: Optional[int] = None) -> None:
        """Between two instants: switch off the elements that were asked to reboot or whose power another one
        has cut, and start those whose boot time is up before the next instant (and not after `until_ns`)"""
        for name in self.up():
            if self.state[name].get("reboot"):
                self._power_off(name)
        self._switch_power()
        while self.down:
            waiting = [name for name in self.down if self.down[name].boot_ns is not None]
            if not waiting:
                break
            name = min(waiting, key=lambda element: self.down[element].boot_ns)
            boot_ns = self.down[name].boot_ns
            if boot_ns >= self.next_instant()[0] or (until_ns is not None and boot_ns > until_ns):
                break
            self._boot(name, boot_ns)
            self._switch_power()  # one that switches others has set its pins

    def _supply(self, name: str) -> Tuple[bool, int]:
        """Whether the computer that switches an element has its power on, and how often it has been off"""
        feeder, supply = self.feeds[name]
        if feeder in self.down:
            return self._unswitched.get(name, True), self._cuts.get(name, 0)
        state = self.state[feeder]
        return state.get("power", {}).get(supply) != "off", int(state.get(f"power_cuts.{supply}", 0))

    def _switch_power(self) -> None:
        """Take the power from the elements that another one has switched off, and start the boot time of those
        it has switched on again"""
        settled = False
        while not settled:  # one that goes down may have switched others
            settled = True
            for name in self.feeds:
                on, cuts = self._supply(name)
                if self._cuts.get(name) != cuts:
                    self._note(name, "cuts", cuts=cuts)
                cut = cuts > self._cuts.setdefault(name, cuts)
                self._cuts[name] = cuts
                if name not in self.down:
                    if on and not cut:
                        continue
                    self._power_off(name, boots.POWER_CUT.format(self.feeds[name][0]))
                    settled = False
                down = self.down[name]
                if cut or not on:
                    if down.boot_ns is not None and not down.unpowered:
                        # Down already, for a reboot that left its devices on
                        self._lose_power(name, boots.POWER_CUT.format(self.feeds[name][0]))
                    self._boot_at(name, None)
                if on and down.boot_ns is None:
                    boot_ms = self._supervisor(name).reboot_settings["boot_ms"]
                    self._boot_at(name, self.time_ns + _seconds_to_ns(boot_ms / 1000))

    def _lose_power(self, name: str, cause: str) -> None:
        """The power of a computer that is down already goes too"""
        self._note(name, "unpowered", cause=cause)
        self.down[name].unpowered = True
        self.down[name].cause = cause
        self._supervisor(name).lose_power(cause)

    def _boot_at(self, name: str, boot_ns: Optional[int]) -> None:
        """When a computer that is down boots: None while its power is off"""
        if self.down[name].boot_ns != boot_ns:
            self._note(name, "boot_at", boot_ns=boot_ns)
        self.down[name].boot_ns = boot_ns

    def _power_off(self, name: str, cut: Optional[str] = None) -> None:
        """`cut`: its power was cut, and why; otherwise it was asked to reboot, and says itself how"""
        simulation = self._supervisor(name)
        self._note(name, "off", cut=cut)
        if cut is not None:
            simulation.cut_power(cut)
            simulation.down = True
        else:
            simulation.down = True  # its process is about to end, and that is not the end of the run
            try:
                self.bridges[name].submit("power_off")
            except BridgeError:
                pass
            try:
                simulation.sim.wait(5)
            except subprocess.TimeoutExpired:
                simulation.sim.kill()
        self._went_down(name, simulation, simulation.go_down(asked=True), self.time_ns)
        self.down[name].unpowered = cut is not None
        self._link_peers(name, "down")

    def _crashed(self, lost: List[Tuple[str, BridgeError]], at: int) -> None:
        """Elements that ended by themselves at `at`: a reboot each, where their manifest says so"""
        from .runner import supervisor

        for name, error in lost:
            simulation = supervisor(self.bridges[name].address)
            if simulation is not None:
                try:
                    simulation.sim.wait(10)  # it may still be writing its core
                except subprocess.TimeoutExpired:
                    pass
            if simulation is None or simulation.sim.poll() is None or not simulation.restarts():
                raise LockstepError(f"element {name} at {at / 1e9:g} s of simulated time: {error}") from None
        for name, _ in lost:
            simulation = supervisor(self.bridges[name].address)
            self._note(name, "ended")
            self._went_down(name, simulation, simulation.go_down(asked=False), at)
        for name, _ in lost:
            self._link_peers(name, "down")

    def _went_down(self, name: str, simulation, cause: str, at: int) -> None:
        last = self.state.pop(name)
        for fed, (feeder, supply) in self.feeds.items():
            if feeder == name:
                self._unswitched[fed] = bool(last.get(f"power_down.{supply}", True))
                self._cuts[fed] = 0  # it counts from its boot
        self.answers.pop(name, None)
        self.down[name] = Down(cause, at + _seconds_to_ns(simulation.reboot_settings["boot_ms"] / 1000),
                               int(last["tick_period_ns"]))

    def _link_peers(self, name: str, state: str) -> None:
        """Tell the elements linked to one that it went down or is up again, and read them again"""
        touched = {name} if state == "up" else set()
        for link, here, there in self.ends:
            if there == name and here not in self.down:
                touched.add(here)
                self.bridges[here].link_peer(link, state)
            elif here == name and state == "up":
                self.bridges[name].link_peer(link, "down" if there in self.down else "up")
        if touched:
            self.refresh([element for element in self.bridges if element in touched])

    def _boot(self, name: str, at: int) -> None:
        down = self.down[name]
        simulation = self._supervisor(name)
        self._note(name, "boot", at=at)
        try:
            simulation.boot_again(at // down.period_ns, down.cause)
            self.bridges[name].reconnect()
            del self.down[name]
            alive = lambda: simulation.sim.poll() is None  # noqa: E731
            self.wait_ready(names=[name], alive=alive)
            self._link_peers(name, "up")
            self.wait_ready(names=[element for element in self.up()], alive=alive)
        except (WstsError, BridgeError) as error:
            simulation.boot_error = str(error)
            simulation.down = False
            self.down.pop(name, None)
            raise LockstepError(f"element {name} did not boot again at {at / 1e9:g} s of simulated time: {error}") from None
        simulation.is_up()
        if self._replaying:
            return  # its journal has what follows
        # The world around it as it is now
        actions = [action for coupling in self.couplings for action in coupling.restore_outputs(name)]
        if actions:
            self.bridges[name].request("batch", actions="\n".join(
                json.dumps(action, separators=(",", ":")) for action in actions))
        for since, action in down.waiting:
            action = dict(action)
            if action["op"] == "fault_set" and int(action.get("ticks", 0)) > 0:
                # It lasts from when it was set
                action["ticks"] = int(action["ticks"]) - (at // down.period_ns - since // down.period_ns)
                if action["ticks"] <= 0:
                    continue
            self.bridges[name].request(action.pop("op"), **action)
        if actions or down.waiting:
            self.refresh([name])

    # ---- Time ----

    def instant(self) -> int:
        """Take the next instant: grant a tick to each element due at it, at once, and wait
        until all have finished. Returns its time."""
        at, due = self.next_instant()
        return self._grant(at, due, self._couple(at, due))

    def _in_grant(self, name: str) -> bool:
        """Whether a plant's exchange with this element rides in its grant"""
        return self.exchange_in_grant and bool(self.state.get(name, {}).get("exchange_in_grant"))

    def _couple(self, at: int, due: List[str]) -> Dict[str, dict]:
        """Between two instants: step each plant due at `at` (docs/dynamics.md). Returns, for
        the elements due, what their grants carry: `actions` to apply before the tick and the
        `queries` the next exchange reads, answered after it.

        A plant reads what the last grant of each element answered. It reads with requests of
        its own instead when there is no such answer: its first exchange, after anything else
        read or acted on the element, or when a plant before it in this instant wrote to it.
        What it writes to an element not due at `at`, or to one that does not take actions in
        a grant, goes as a `batch` at once. Such an element is then read again: an edge on a
        pin runs flight software's handler, which may send on a link, and the next grant's
        `expect.<link>` must count it."""
        carried: Dict[str, dict] = {name: {"actions": [], "queries": []} for name in due}
        if not self.couplings:
            return carried
        from .dynamics import DynamicsError, PlantMismatch, write_batches

        written = set()  # elements a plant wrote to in this instant
        touched = set()  # elements written to by a batch of their own
        try:
            for coupling in self.couplings:
                if not coupling.due(self.time_ns, at):
                    continue
                if not coupling.started:
                    coupling.start(self.time_ns)
                inputs = self._answered(coupling, written)
                if inputs is None:
                    # Read after what the plants before it wrote, as their writes are applied
                    early = {name: actions for name, actions in
                             ((name, carried[name]["actions"]) for name in self._read_from(coupling) & written
                              if name in carried) if actions}
                    if early:
                        write_batches(self.bridges, early, coupling.name)
                        touched |= set(early)
                        for name in early:
                            carried[name]["actions"] = []
                    inputs = coupling.read_inputs(self.down)
                for name, actions in coupling.step(at, inputs).items():
                    if name in self.down:
                        continue  # written when it is up again (_boot)
                    written.add(name)
                    if name in carried and self._in_grant(name):
                        carried[name]["actions"] += actions
                    else:
                        write_batches(self.bridges, {name: actions}, coupling.name)
                        touched.add(name)
        except PlantMismatch:
            raise  # a restore that differs: said as it is
        except DynamicsError as error:
            raise LockstepError(f"at {at / 1e9:g} s of simulated time: {error}") from None
        if touched:
            self.refresh(sorted(touched))
        # What the next exchange of each plant reads, asked of the elements granted now
        upcoming = min([*((int(status["tick"]) + (2 if name in due else 1)) * int(status["tick_period_ns"])
                          for name, status in self.state.items()),
                        *((at // down.period_ns + 1) * down.period_ns for down in self.down.values())])
        for coupling in self.couplings:
            if not coupling.started or not coupling.due(at, upcoming):
                continue
            for name in coupling.inputs:
                element, query = coupling.query(name)
                if element in carried and self._in_grant(element) and query not in carried[element]["queries"]:
                    carried[element]["queries"].append(query)
        return carried

    @staticmethod
    def _read_from(coupling) -> set:
        return {coupling.query(name)[0] for name in coupling.inputs}

    def _answered(self, coupling, written: set) -> Optional[Dict[str, object]]:
        """A plant's inputs from what the last grants answered, or None if one is missing"""
        values = {}
        for name in coupling.inputs:
            element, query = coupling.query(name)
            if element in self.down:
                values[name] = coupling.without_power(name)
                continue
            answers = self.answers.get(element)
            key = _query_key(query)
            if element in written or answers is None or key not in answers:
                return None
            values[name] = coupling.input_from(name, answers[key])
        return values

    def advance_to(self, ticks: Dict[str, int], keep_going: Callable[[], bool] = lambda: True,
                   events: Iterable[dict] = ()) -> None:
        """Take instants until every element has reached its tick in `ticks`, granting each only
        the ticks it lacks: how a restored system comes back to the instant it was snapshotted
        at (snapshots.py). A grant is taken whether the element is paused or not, as in the
        run that was snapshotted, where a pause reached the elements one after another.
        `events`: what the conductor of that run noted of its reboots (_note), in order, each with
        its `element`. An element without a tick in `ticks` is down at the end."""
        self.refresh()
        self.check()
        self._replaying = True
        try:
            self._advance_to(ticks, list(events), keep_going)
        finally:
            self._replaying = False

    def _advance_to(self, ticks: Dict[str, int], events: List[dict], keep_going: Callable[[], bool]) -> None:
        while keep_going():
            while events and events[0]["time_ns"] <= self.time_ns:
                self._redo(events.pop(0))
            behind = [name for name in self.up() if name not in ticks or int(self.state[name]["tick"]) < ticks[name]]
            ahead = [name for name in self.up() if name in ticks and int(self.state[name]["tick"]) > ticks[name]]
            if ahead:
                raise LockstepError(", ".join(f"element {name} is at tick {self.state[name]['tick']}, past "
                                              f"{ticks[name]}" for name in ahead))
            if not events:
                # Each is up or down as it was
                strays = [f"{name} is down" for name in self.down if name in ticks]
                strays += [f"{name} is up" for name in self.up() if name not in ticks]
                if strays:
                    raise LockstepError(f"at {self.time_ns / 1e9:g} s of simulated time {', '.join(strays)}, unlike in "
                                        "the run that is replayed")
                if not behind:
                    return
            # One that is down keeps its place in time, as when the run was live (next_instant)
            upcoming = {name: self._next_tick_ns(name) for name in [*behind, *self.down]}
            if not upcoming:
                raise LockstepError(f"every element is where the run was snapshotted, and it rebooted {events[0]['element']} "
                                    f"later, at {events[0]['time_ns'] / 1e9:g} s of simulated time")
            at = min(upcoming.values())
            due = [name for name in behind if upcoming[name] == at]
            carried = None
            if any(coupling.shadowing for coupling in self.couplings):
                carried = self._couple(at, due)  # plants re-driven along the snapshot's traces (shadow_plants)
            self._grant(at, due, carried)

    def _redo(self, event: dict) -> None:
        """Do again what the conductor of the run that is replayed did between two instants (_note), once each
        element has applied what it was given before that"""
        name, what = event["element"], event["event"]
        deadline = time.monotonic() + REPLAY_LIMIT
        while True:
            self.refresh()
            if what == "ended" and name in self.down:
                return  # by itself, as it did then
            busy = [element for element in self.up() if self.state[element].get("scenario_due")]
            if not busy and what != "ended":
                break
            if time.monotonic() >= deadline:
                raise LockstepError(f"at {self.time_ns / 1e9:g} s of simulated time element {name} ended by itself in the "
                                    "run that is replayed, and not in this one" if not busy else
                                    f"element(s) {', '.join(busy)} did not apply their journal's actions in time")
            time.sleep(0.005)
        if what == "cuts":
            self._note(name, "cuts", cuts=event["cuts"])
            self._cuts[name] = event["cuts"]
            return
        if (what == "off") != (name in self.up()):
            raise LockstepError(f"at {self.time_ns / 1e9:g} s of simulated time element {name} is "
                                f"{'down' if what == 'off' else 'up'}, unlike in the run that is replayed")
        if what == "off":
            self._power_off(name, event["cut"])
        elif what == "unpowered":
            self._lose_power(name, event["cause"])
        elif what == "boot_at":
            self._boot_at(name, event["boot_ns"])
        elif what == "set":
            self._set_while_down(name, event["action"])
        elif what == "boot":
            self._boot(name, event["at"])

    def _set_while_down(self, name: str, action: dict) -> None:
        """Something set on a computer that is down: it holds when that boots"""
        self._note(name, "set", action=action)
        self.down[name].waiting.append((self.time_ns, action))

    def _grant(self, at: int, due: List[str], carried: Optional[Dict[str, dict]] = None) -> int:
        carried = carried or {}
        pending = {}
        for name in due:
            fields = dict(ticks=1, timeout_ms=int(INSTANT_LIMIT * 1000), **self.expectations(name))
            actions = carried.get(name, {}).get("actions")
            queries = carried.get(name, {}).get("queries")
            if actions:
                fields["actions"] = "\n".join(json.dumps(action, separators=(",", ":")) for action in actions)
            if queries:
                fields["queries"] = "\n".join(json.dumps(query, separators=(",", ":")) for query in queries)
            pending[name] = (self.bridges[name].submit("advance", **fields), queries or [])
        stuck: Dict[str, str] = {}
        lost = []
        for name, (request, queries) in pending.items():
            try:
                answer = power_status(link_traffic(request.result(INSTANT_LIMIT + 5)))
            except ConnectionLost as error:
                lost.append((name, error))
                continue
            except BridgeError as error:
                raise LockstepError(f"element {name} at {at / 1e9:g} s of simulated time: {error}") from None
            # Its status: the grant's answer, with the exchange taken out of it
            self.answers[name] = {_query_key(query): answer.pop(f"query.{i}") for i, query in enumerate(queries)
                                  if f"query.{i}" in answer}
            answer.pop("applied", None)
            answer.setdefault("exchange_in_grant", self.state.get(name, {}).get("exchange_in_grant", False))
            self.state[name] = answer
            if answer.get("stuck"):
                stuck[name] = answer["stuck"]
            elif not answer.get("done", False):
                stuck[name] = f"its tick did not finish within {INSTANT_LIMIT:g} s"
        self._time_ns = at
        self._crashed(lost, at)
        if stuck:
            raise Stuck(stuck, at)
        self.instants += 1
        return at

    def apply(self, steps: List[dict]) -> None:
        """Apply actions between two instants, each on its element (or the `a` end of its
        link), then read again what those elements sent"""
        touched = []
        for step in steps:
            step = dict(step)
            if "link" in step:
                element, endpoint, direction = self.system.resolve(step.pop("link"), step.pop("direction", "both"))
                step["endpoint"] = endpoint
                if step["op"] == "fault_set":
                    step["dir"] = direction
            else:
                element = step.pop("element")
            op = step.pop("op")
            if element in self.down:
                if op in STAYS_SET:
                    self._set_while_down(element, {"op": op, **step})
                continue  # nobody there to send bytes to, or to reboot
            try:
                self.bridges[element].request(op, **step)
            except ConnectionLost as error:
                self._crashed([(element, error)], self.time_ns)
                continue
            except BridgeError as error:
                raise LockstepError(f"{op} on element {element}: {error}") from None
            touched.append(element)
        touched = sorted(set(touched) - set(self.down))
        if touched:
            self.refresh(touched)

    def run(self, until_ns: Optional[int] = None, instants: Optional[int] = None,
            scenario: Optional[SystemScenario] = None, hold_while_paused: bool = False,
            keep_going: Callable[[], bool] = lambda: True) -> int:
        """Take instants until the system's time would pass `until_ns`, or `instants` have been
        taken, or `keep_going()` says no. With `hold_while_paused`, wait while any element is
        paused (someone paused the system: a pause from the GDS, or `WstsSystem.pause()`).
        Returns the system's time."""
        self.refresh()
        self.check()
        taken = 0
        while keep_going():
            if scenario is not None:
                self.apply(scenario.due(self.time_ns))
            if not (hold_while_paused and self.paused()):
                self.turn_over(until_ns)
            if instants is not None and taken >= instants:
                break
            if hold_while_paused and self.paused():
                time.sleep(0.02)
                self.refresh()
                continue
            at, _ = self.next_instant()
            if until_ns is not None and at > until_ns and (scenario is None or scenario.done):
                break
            self.instant()
            taken += 1
        return self.time_ns


def _query_key(query: dict) -> str:
    return json.dumps(query, sort_keys=True, separators=(",", ":"))
