"""The speed of the chip a deployment without an operating system is built for: `cpu` in the manifest
(docs/user-guide/processor.md).

Flight code is compiled so that every basic block of it calls the simulation (Wsts/Core/Processor.hpp): a step.
One number of the manifest says what a step takes on the chip:

* `tick_us`: what an ordinary tick takes there, measured. How many steps an ordinary tick has is found out by a
  short run of its own, in stepped time, before the first run after a build. The answer is kept beside the
  executable (`wsts-cpu.json`), and is good for that executable only.
* `mhz`: a guess from the clock, with the cycles that a step takes on average in the one project that was measured.

`prepare` writes the file that the simulation reads at start-up (WSTS_CPU): what a step takes, and which function
of the executable belongs to what. Functions of the simulation are named there too: they do not count.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Iterable, List, Optional, Set

from .fpp import WstsError
from .memory import Elf, class_of, keys_of

COMPILE_OPTIONS = "-fsanitize-coverage=trace-pc"
#: Cycles of a Cortex-M0+ per step, all drivers and interrupts in it: `fprime-samd`'s reference project, whose program
#: was run in an emulator (tests/chip/cycles.json)
CYCLES_PER_STEP = 7.0
KEPT = "wsts-cpu.json"
#: Ordinary ticks are looked for in this many seconds of simulated time, within these numbers of ticks
SECONDS, LEAST, MOST = 10, 40, 1000
#: Owners that are no component: the simulation, and code that components share
OURS, SHARED = "-", "~"


def owner_of(key: str, components: Set[str], simulation: Set[str]) -> str:
    """What a function belongs to: a component by its name, "-" for the simulation, and "~" for code that components
    share (the framework's classes, libraries), which counts for the one that ran last"""
    key = re.sub(r"^(non-virtual|virtual) thunk to ", "", key)
    if re.search(r"\bWsts(Adapted)?::", key) or key.lower().startswith(("wsts", "__wrap", "__cyg_profile", "__sanitizer")):
        return OURS
    if key == "main":
        return key
    of = class_of(key)
    whole = of[:-len("ComponentBase")] if of.endswith("ComponentBase") else of
    if any(whole == name or whole.startswith(name + "::") for name in simulation):
        return OURS
    # Classes within a component are its own
    parts = whole.split("::")
    for count in range(len(parts), 0, -1):
        if "::".join(parts[:count]) in components:
            return parts[count - 1]
    return SHARED


def functions(binary: Path, simulation: Iterable[str]) -> List[str]:
    """`f <offset> <owner>` for each function of the simulation's executable, by address"""
    host = Elf(binary)
    symbols = [s for s in host.symbols if s.kind == 2 and s.section]
    keys = keys_of([s.name for s in symbols])
    components = {key[:-len("ComponentBase")] for key in map(class_of, keys) if key.endswith("ComponentBase")
                  and not key.startswith("Fw::")}
    ours = set(simulation)
    found = {}
    for symbol, key in zip(symbols, keys):
        found.setdefault(symbol.value - host.base, owner_of(key, components, ours))
    return [f"f {offset:x} {owner}" for offset, owner in sorted(found.items())]


def simulation_classes(report: dict) -> Set[str]:
    """C++ classes that only the simulation has: simulator components, surrogates and device models"""
    names = {entry["component"] for entry in (report.get("simulators") or {}).get("instances", [])}
    names |= {entry["surrogate"] for entry in report.get("substitutions", [])}
    names |= {model["class"] for model in report.get("models", []) if model.get("class")}
    return {name.replace(".", "::") for name in names}


def ordinary_steps(simulation_class, report: dict, directory: Path, binary: Path, lines: List[str]) -> int:
    """The steps of an ordinary tick: that in the middle of the ticks of a run of its own. Kept beside the executable"""
    digest = hashlib.sha256(binary.read_bytes())
    digest.update(json.dumps(report, sort_keys=True).encode())
    kept, build = binary.parent / KEPT, digest.hexdigest()
    try:
        found = json.loads(kept.read_text())
        if found["build"] == build:
            return int(found["ordinary_steps"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    from .runner import free_port

    logs = Path(tempfile.mkdtemp(prefix="wsts-cpu-"))
    try:
        table = logs / "cpu.table"
        table.write_text("\n".join(["step_ps 0", *lines]) + "\n")
        # Journaled for its own copy of flight software's files: the run after it finds them as they were
        run = simulation_class(directory, stepped=True, bridge=f"tcp:{free_port()}", journal=True, log_dir=logs / "run")
        run.cpu_table = table
        run.hold = True
        with run, run.connect() as bridge:
            deadline = time.monotonic() + 60
            while not bridge.status().get("tick_period_ns"):
                _wait(run, deadline)
            ticks = min(MOST, max(LEAST, SECONDS * 10 ** 9 // bridge.status()["tick_period_ns"]))
            bridge.request("step", ticks=ticks)
            while True:
                status = bridge.status()
                if not status["stepping"]:
                    break
                _wait(run, deadline)
            steps = int(status.get("cpu", {}).get("ordinary_steps", 0))
    except (OSError, WstsError) as error:
        raise WstsError(f"the run that counts the steps of an ordinary tick failed: {error}") from None
    finally:
        shutil.rmtree(logs, ignore_errors=True)
    if steps <= 0:
        raise WstsError("no flight code was counted in the ticks of a run: is there a main loop that sleeps (`wfi`), "
                        "and was the simulation built after `cpu` was added to the manifest?")
    try:
        kept.write_text(json.dumps({"build": build, "ordinary_steps": steps}) + "\n")
    except OSError:
        pass  # found again for the next run
    return steps


def _wait(run, deadline: float) -> None:
    if run.sim.poll() is not None or time.monotonic() > deadline:
        raise WstsError("it ended" if run.sim.poll() is not None else "it took longer than a minute")
    time.sleep(0.005)


def prepare(simulation, target: Path) -> dict:
    """Write what the simulation needs for its run to `target`. Returns what the summary of the run says: `error`,
    or `step_ps` and where it comes from"""
    section = simulation.report["cpu"]
    target.unlink(missing_ok=True)
    try:
        lines = functions(simulation.binary, simulation_classes(simulation.report))
        restored = simulation.restore.meta.get("cpu_step_ps") if simulation.restore is not None else None
        if restored:
            # The run it goes on from took this long: with another number it would not be the same run
            result = {"step_ps": int(restored), "from": "the snapshot"}
        elif "tick_us" in section:
            steps = ordinary_steps(type(simulation), simulation.report, simulation.directory, simulation.binary, lines)
            result = {"step_ps": round(section["tick_us"] * 1e6 / steps), "from": "measured", "tick_us": section["tick_us"],
                      "ordinary_steps": steps}
        else:
            result = {"step_ps": round(CYCLES_PER_STEP * section["scale"] * 1e6 / section["mhz"]), "from": "guessed",
                      "mhz": section["mhz"], "scale": section["scale"]}
        result["step_ps"] = max(1, result["step_ps"])
    except (OSError, WstsError) as error:
        return {"error": str(error)}
    target.write_text("\n".join([f"step_ps {result['step_ps']}", *lines]) + "\n")
    return result


def report_lines(section: dict) -> List[str]:
    if "tick_us" in section:
        what = f"An ordinary tick takes {section['tick_us']:g} us on the chip (`cpu.tick_us`)"
    else:
        what = (f"Guessed from a clock of {section['mhz']:g} MHz (`cpu.mhz`"
                + (f", times {section['scale']:g}" if section["scale"] != 1 else "") + ")")
    return [f"{what}. Each pass of the main loop takes simulated time by the flight code that runs in it "
            "(docs/user-guide/processor.md)."]


def describe_status(cpu: Optional[dict], indent: str = "") -> List[str]:
    """What a run says of the main loop (`cpu` in the bridge's status), as lines"""
    if not cpu:
        return []
    line = f"{indent}main loop: {cpu['load']:.1f}% of the processor; longest pass {cpu['longest_us'] / 1000:.2f} ms"
    line += f" at tick {cpu['longest_tick']}"
    if cpu["late_passes"]:
        line += f"; {cpu['late_passes']:,} longer than a tick, {cpu['ticks_lost']:,} ticks lost"
    return [line] + ([f"{indent}  in the longest: {cpu['longest']}"] if cpu.get("longest") else [])
