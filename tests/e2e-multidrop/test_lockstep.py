"""Whole runs of the bus in lockstep (docs/stepped-time.md, phase 4), each started here as a
process of its own: what the bus carries is placed in simulated time, the same in every run."""

import json
import subprocess
import sys

from conftest import BOARDS, frame


def run_system(request, tmp_path, scenario):
    """The recording of each element, from a run of the scenario"""
    system = request.config.getoption("--wsts-system")
    done = subprocess.run(
        [sys.executable, "-m", "fprime_wsts", "run", system, "--stepped", "--auto-ports", "--duration", "10",
         "--log-dir", str(tmp_path / "logs"), "--json", "--scenario", str(scenario),
         "--record", str(tmp_path / "run.jsonl")], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    summary = json.loads(done.stdout)
    assert summary["lockstep"] and summary["sim_seconds"] == 10.0 and not summary.get("stuck")
    return {element: (tmp_path / f"run.{element}.jsonl").read_bytes() for element in ("host", *BOARDS)}


def test_boards_that_answer_at_once_are_heard_in_the_same_order_in_every_run(request, tmp_path):
    # Every board is asked at the same instant, again and again: their answers meet on the line
    lines = [{"time": 1.0 + 0.5 * n, "element": board, "op": "inject_bytes", "endpoint": "busUart",
              "data": frame(address, n, reply=False).hex()}
             for n in range(16) for board, address in BOARDS.items()]
    scenario = tmp_path / "system.jsonl"
    scenario.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    runs = [run_system(request, tmp_path, scenario) for _ in range(3)]
    heard = [m for m in map(json.loads, runs[0]["host"].splitlines())
             if m.get("rec") == "bs_rx" and m.get("src") == "link"]
    assert len(heard) == 16 * len(BOARDS), "the host heard every answer"
    assert runs[1] == runs[0] and runs[2] == runs[0]
