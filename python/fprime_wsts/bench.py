"""How fast a simulation runs: `fprime-wsts bench`.

Runs a built deployment or system in stepped time, flat out, a few times, and reports how
much faster than real time it went and how long the ticks of each element took in host time.
Each run is a `fprime-wsts run --stepped` of its own, on free ports, with its logs in a
temporary directory: what a run left in `wsts-logs/` stays.

The numbers are the host's: compare them only with others from the same machine, doing
nothing else (`--baseline`, a file with the output of an earlier `--json`).
"""

from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Optional

from .build import elements_of
from .fpp import WstsError


def measure(directory: Path, duration: float, log_dir: Path) -> dict:
    """One run: its speed, and the tick times of each element"""
    command = [sys.executable, "-m", "fprime_wsts", "run", str(directory), "--stepped", "--auto-ports",
               "--duration", f"{duration:g}", "--log-dir", str(log_dir), "--json"]
    done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        summary = json.loads(done.stdout[done.stdout.index("{"):])
    except ValueError:
        summary = {}
    if done.returncode != 0 or not summary.get("speed"):
        said = (done.stderr.strip() or done.stdout.strip()).splitlines()[-10:]
        raise WstsError(f"the run to measure failed (exit status {done.returncode}):\n  " + "\n  ".join(said))
    return {"speed": summary["speed"], "tick_ms": tick_ms(summary)}


def tick_ms(summary: dict) -> Dict[str, dict]:
    """Host milliseconds per tick (`mean`, `max`) by element, from the summary of a run"""
    times = {name: element.get("final_status", element).get("tick_times")
             for name, element in summary["elements"].items()} if "elements" in summary else \
        {summary.get("deployment", "deployment"): summary.get("tick_times")}
    return {name: {"mean": found["mean_ms"], "max": found["max_ms"]} for name, found in times.items() if found}


def bench(directory: Path, duration: float = 60.0, runs: int = 3) -> dict:
    if not duration > 0 or runs < 1:
        raise WstsError("--duration and --runs must be above zero")
    directory = Path(directory).resolve()
    elements_of(directory)  # says so when it is not a generated directory
    found: List[dict] = []
    with tempfile.TemporaryDirectory(prefix="wsts-bench-") as scratch:
        for number in range(runs):
            found.append(measure(directory, duration, Path(scratch) / str(number)))
    names = found[0]["tick_ms"]
    return {
        "directory": str(directory),
        "sim_seconds": duration,
        "processors": os.cpu_count(),
        "speeds": [run["speed"] for run in found],
        "speed": round(statistics.median(run["speed"] for run in found), 1),
        "tick_ms": {name: {"mean": round(statistics.median(run["tick_ms"][name]["mean"] for run in found), 3),
                           "max": max(run["tick_ms"][name]["max"] for run in found)} for name in names},
    }


def compare(result: dict, baseline: dict, tolerance: float) -> dict:
    """The speed against an earlier result's; `slower` when it is below by more than `tolerance` percent"""
    before = baseline.get("speed")
    if not before:
        raise WstsError("the baseline is not the output of `fprime-wsts bench --json` (no speed)")
    if baseline.get("sim_seconds") != result["sim_seconds"]:
        raise WstsError(f"the baseline ran for {baseline.get('sim_seconds')} simulated seconds and this for "
                        f"{result['sim_seconds']:g}: give the same --duration")
    ratio = result["speed"] / before
    return {"speed": before, "ratio": round(ratio, 2), "slower": ratio < 1 - tolerance / 100}


def bench_cli(args) -> int:
    baseline: Optional[dict] = None
    if args.baseline:
        try:
            baseline = json.loads(Path(args.baseline).read_text())
        except (OSError, ValueError) as error:
            raise WstsError(f"--baseline {args.baseline}: {error}") from None
    result = bench(Path(args.directory), args.duration, args.runs)
    if baseline is not None:
        result["baseline"] = compare(result, baseline, args.tolerance)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"{result['speed']:g} times real time (median of {len(result['speeds'])} runs of "
              f"{result['sim_seconds']:g} simulated seconds: {', '.join(f'{s:g}' for s in result['speeds'])})")
        for name, times in result["tick_ms"].items():
            print(f"  {name}: a tick takes {times['mean']:g} ms on average, {times['max']:g} ms at most")
        if baseline is not None:
            print(f"{result['baseline']['ratio']:g} times the speed of the baseline ({result['baseline']['speed']:g})")
    return 1 if baseline is not None and result["baseline"]["slower"] else 0
