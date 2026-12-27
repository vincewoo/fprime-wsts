"""Whole runs of the bus in lockstep (docs/stepped-time.md, phase 4), each started here as a
process of its own: what the bus carries is placed in simulated time, the same in every run."""

import json
import signal
import subprocess
import sys
import time

import pytest

from conftest import BOARDS, frame

from fprime_wsts import snapshots
from fprime_wsts.runner import read_run_file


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


def asked(apart: float):
    """A scenario: every board is asked, 16 times over, `apart` seconds after the one before it"""
    return [{"time": round(1.0 + 0.5 * n + apart * index, 3), "element": board, "op": "inject_bytes",
             "endpoint": "busUart", "data": frame(address, n, reply=False).hex()}
            for n in range(16) for index, (board, address) in enumerate(BOARDS.items())]


@pytest.mark.parametrize("apart", [0.0, 0.1], ids=["at once", "in turn"])
def test_boards_that_answer_at_once_garble_each_other_the_same_in_every_run(request, tmp_path, apart):
    # Asked at the same instant, their answers are on the line at the same time (115200 baud: 0.35 ms each);
    # asked a tick apart, they are not
    lines = asked(apart)
    scenario = tmp_path / "system.jsonl"
    scenario.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    runs = [run_system(request, tmp_path, scenario) for _ in range(3)]
    heard = [m for m in map(json.loads, runs[0]["host"].splitlines())
             if m.get("rec") == "bs_rx" and m.get("src") == "link"]
    assert len(heard) == 16 * len(BOARDS), "the host heard every answer"
    answers = {frame(address, n, reply=True).hex() for n in range(16) for address in BOARDS.values()}
    whole = [m for m in heard if m["data"] in answers]
    assert len(whole) == (len(heard) if apart else 0)
    assert runs[1] == runs[0] and runs[2] == runs[0]


def test_a_line_changed_during_a_run_is_the_same_after_a_restore(request, tmp_path, wsts_restore):
    # From the third second node A takes 0.4 s over a frame: its answers run into the others'
    slow = {"time": 3.0, "element": "nodeA", "op": "model_set", "model": "link.pwrbus.nodeA", "key": "baud",
            "value": "100"}
    scenario = tmp_path / "system.jsonl"
    scenario.write_text("\n".join(json.dumps(line) for line in [*asked(0.1), slow]) + "\n")
    logs = tmp_path / "original"
    process = subprocess.Popen(
        [sys.executable, "-m", "fprime_wsts", "run", request.config.getoption("--wsts-system"), "--stepped",
         "--journal", "--auto-ports", "--log-dir", str(logs), "--scenario", str(scenario)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 60
        while read_run_file(logs) is None:
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(0.1)
        time.sleep(3)
        snapshot = snapshots.take(logs, tmp_path / "snapshot")
    finally:
        process.send_signal(signal.SIGINT)
        process.communicate(timeout=60)
    assert snapshot.meta["elements"]["host"] > 100, "past the last answer, at 8.7 s"
    # Restoring replays the journal and compares every record: garbled bytes included
    with wsts_restore(snapshot) as system:
        traffic = system["host"].status()["link_traffic"]
        assert traffic["pwrbus.nodeB"]["collisions"] > 0 and traffic["pwrbus.nodeC"]["collisions"] > 0
        assert system["nodeA"].model_get("link.pwrbus.nodeA", "baud") == "100"
