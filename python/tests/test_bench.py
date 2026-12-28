"""`fprime-wsts bench`: what it makes of the summaries of runs. The runs themselves are the end-to-end job's."""

import json
import subprocess

import pytest

from fprime_wsts import bench
from fprime_wsts.cli import main
from fprime_wsts.fpp import WstsError


def runs(monkeypatch, summaries, status=0):
    """Stand in for `fprime-wsts run`: one summary per run. Returns the commands it was given"""
    commands, left = [], list(summaries)

    def run(command, **_):
        commands.append(command)
        return subprocess.CompletedProcess(command, status, "a line before\n" + json.dumps(left.pop(0)), "it broke")
    monkeypatch.setattr(bench.subprocess, "run", run)
    return commands


def deployment(speed, mean, longest):
    return {"deployment": "Dep", "speed": speed, "tick_times": {"mean_ms": mean, "max_ms": longest}}


@pytest.fixture
def directory(tmp_path):
    (tmp_path / "Dep").mkdir()
    (tmp_path / "Dep" / "wsts-report.json").write_text("{}")
    return tmp_path / "Dep"


def test_the_median_of_the_runs(directory, monkeypatch, capsys):
    commands = runs(monkeypatch, [deployment(90.0, 1.0, 4.0), deployment(100.0, 0.5, 9.0), deployment(20.0, 5.0, 5.0)])
    assert main(["bench", str(directory), "--duration", "30", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["speed"] == 90.0 and result["speeds"] == [90.0, 100.0, 20.0]
    assert result["tick_ms"] == {"Dep": {"mean": 1.0, "max": 9.0}}
    assert len(commands) == 3 and all("--stepped" in c and "--auto-ports" in c for c in commands)
    logs = {c[c.index("--log-dir") + 1] for c in commands}
    assert len(logs) == 3 and not any(log.startswith(str(directory)) for log in logs), "wsts-logs is left alone"


def test_the_elements_of_a_system():
    summary = {"speed": 9.0, "elements": {"cdh": {"final_status": {"tick_times": {"mean_ms": 8.5, "max_ms": 47.0}}},
                                          "payload": {"final_status": {}}}}
    assert bench.tick_ms(summary) == {"cdh": {"mean": 8.5, "max": 47.0}}


def test_against_a_baseline(directory, monkeypatch, tmp_path, capsys):
    baseline = tmp_path / "before.json"
    baseline.write_text(json.dumps({"speed": 100.0, "sim_seconds": 60.0}))
    arguments = ["bench", str(directory), "--runs", "1", "--baseline", str(baseline)]
    runs(monkeypatch, [deployment(80.0, 1.0, 1.0)])
    assert main(arguments) == 0
    assert "0.8 times the speed of the baseline" in capsys.readouterr().out
    runs(monkeypatch, [deployment(70.0, 1.0, 1.0)])
    assert main(arguments) == 1
    runs(monkeypatch, [deployment(70.0, 1.0, 1.0)])
    assert main([*arguments, "--tolerance", "40"]) == 0
    with pytest.raises(WstsError, match="same --duration"):
        bench.compare({"speed": 1.0, "sim_seconds": 10.0}, {"speed": 1.0, "sim_seconds": 60.0}, 25)
    with pytest.raises(WstsError, match="no speed"):
        bench.compare({"speed": 1.0, "sim_seconds": 10.0}, {}, 25)


def test_a_run_that_fails_is_said(directory, monkeypatch):
    runs(monkeypatch, [{}], status=1)
    with pytest.raises(WstsError, match="it broke"):
        bench.bench(directory, runs=1)
