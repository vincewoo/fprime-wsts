"""Reboots of a simulated computer (docs/user-guide/reboots.md): what a run knows of its boots.

A reboot is a new process that joins the run at the current simulated time. The deployment ends,
by itself or with a crash, and `runner.Simulation` starts it again with the tick to go on from. In
stepped time the conductor of the system says when (`lockstep.Conductor`). What the next boot takes
over from the last is in two files the deployment writes as it changes, so that they are there
after a crash too: `boot.state` (`BootPage` of Wsts/Core/Boot.hpp, read here) and
`boot.state.kept` (armed faults, values set from outside).
"""

from __future__ import annotations

import re
import struct
from pathlib import Path
from typing import Optional

#: What a deployment that was asked to reboot exits with (Wsts::Boot::EXIT_CODE)
EXIT_CODE = 86
#: In the log directory of a run
STATE_FILE = "boot.state"
#: The `reboot` section of a manifest, and what it says when it says nothing
DEFAULTS = {"on_exit": "stop", "boot_ms": 1000, "clock": "keeps", "max_boots": 10}
#: Actions that set something outside the computer: one sent while it is down holds when it boots.
#: The rest (bytes, packets, interrupts) goes to nobody
STAYS_SET = ("gpio_force", "model_set", "i2c_reg_set", "reg_set", "fault_set", "fault_clear")

_MAGIC = 0x31544F4F42535457
_FIELDS = ("magic", "tick", "period_ns", "step_until", "paused", "stepped", "lockstep", "rate_micro",
           "stepped_rate_micro", "clock_offset_ns", "scenario_running", "scenario_start_tick", "scenario_next",
           "scenario_responses")
_PAGE = struct.Struct("<9Qq4Q1024s128s")


def settings(report: dict, given: Optional[dict] = None) -> dict:
    """How a deployment reboots: its manifest's `reboot` section (in its report) over the defaults"""
    return {**DEFAULTS, **report.get("reboot", {}), **(given or {})}


def read_state(path: Path) -> dict:
    """What the last boot left in its state file: the tick it was at, how the run was driven, the
    cause of a reboot that was asked for. Zeros where there is no file."""
    try:
        values = _PAGE.unpack(Path(path).read_bytes()[:_PAGE.size])
    except (OSError, struct.error):
        values = None
    if values is None or values[0] != _MAGIC:
        return {**{name: 0 for name in _FIELDS}, "scenario": "", "cause": ""}
    state = dict(zip(_FIELDS, values))
    for name, raw in (("scenario", values[-2]), ("cause", values[-1])):
        state[name] = raw.split(b"\0", 1)[0].decode(errors="replace")
    return state


def numbered(path, boot: int) -> Path:
    """The file of a boot: `sim.log` for the first, `sim.boot2.log` for the second"""
    path = Path(path)
    return path if boot <= 1 else path.with_name(f"{path.stem}.boot{boot}{path.suffix}")


def files(path) -> list:
    """The files of every boot of a run, in order: the first one's name is `path`"""
    path = Path(path)
    pattern = re.compile(re.escape(path.stem) + r"\.boot(\d+)" + re.escape(path.suffix))
    later = sorted((int(match.group(1)), file) for file in path.parent.glob(f"{path.stem}.boot*{path.suffix}")
                   if (match := pattern.fullmatch(file.name)))
    return ([path] if path.exists() else []) + [file for _, file in later]


def forget(path) -> None:
    """Remove the files an earlier run's later boots left beside `path`"""
    for file in files(path):
        if file != Path(path):
            file.unlink(missing_ok=True)


def boot_ticks(boot_ms: float, period_ns: int) -> int:
    """Whole ticks a computer is down for"""
    return -(-int(round(boot_ms * 1e6)) // period_ns) if period_ns else 0
