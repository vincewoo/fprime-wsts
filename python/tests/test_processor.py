"""The speed of the chip: `cpu` in a manifest (docs/user-guide/processor.md). What a run does with it is tested on the
reference project of fprime-samd (tests/e2e-samd/test_processor.py)."""
import json
import re
from pathlib import Path

import pytest
from test_samd import MANIFEST, board, needs_fpp  # noqa: F401  (the fixture)

from fprime_wsts import processor, sim_tlm
from fprime_wsts.bridge import cpu_status
from fprime_wsts.drift import diff_reports
from fprime_wsts.fpp import WstsError
from fprime_wsts.generate import generate
from fprime_wsts.manifest import parse_manifest


def test_the_section_of_a_manifest():
    def parse(section):
        return parse_manifest({"deployment": "D", "cpu": section}).cpu
    assert parse_manifest({"deployment": "D"}).cpu == {}
    assert parse({"tick_us": 496}) == {"tick_us": 496}
    assert parse({"mhz": 48}) == {"mhz": 48, "scale": 1} and parse({"mhz": 48, "scale": 1.4})["scale"] == 1.4
    for wrong, says in (({}, "either tick_us"), ({"tick_us": 1, "mhz": 48}, "either tick_us"), ({"scale": 2}, "either tick_us"),
                        ({"tick_us": 1, "scale": 2}, "change tick_us"), ({"mhz": 48, "hz": 1}, "unknown key"),
                        ({"tick_us": 0}, "above zero"), ({"tick_us": "fast"}, "above zero"), ({"mhz": True}, "above zero"),
                        ([1], "unknown key")):
        with pytest.raises(WstsError, match=says):
            parse(wrong)


@pytest.mark.parametrize("key, owner", [
    ("main", "main"), ("Board::Pump::run_handler", "Pump"), ("Board::PumpComponentBase::tlmWrite_Flow", "Pump"),
    ("Board::Pump::Valve::open", "Pump"), ("Fw::Time::Time", "~"), ("memcpy", "~"), ("Board::Pumpkin::grow", "~"),
    ("Wsts::SimSamdRtc::activeIn_handler", "-"), ("WstsAdapted::SimTelemetry::publish", "-"), ("wstsWfiEntry", "-"),
    ("non-virtual thunk to Wsts::SimGpio::x", "-"), ("std::function<void (Wsts::Bytes const&)>::operator()", "-"),
    ("Sim::PumpModel::read", "-"), ("Sim::PowerSimComponentBase::x", "-"), ("__wrap_malloc", "-")])
def test_what_a_function_belongs_to(key, owner):
    assert processor.owner_of(key, {"Board::Pump"}, {"Sim::PumpModel", "Sim::PowerSim"}) == owner


def test_what_only_the_simulation_has():
    report = {"simulators": {"instances": [{"component": "Sim.PowerSim"}]}, "models": [{"class": "Sim::Imu"}, {}],
              "substitutions": [{"surrogate": "Wsts.SimI2c"}]}
    assert processor.simulation_classes(report) == {"Sim::PowerSim", "Sim::Imu", "Wsts::SimI2c"}
    assert processor.simulation_classes({"simulators": None}) == set()


class Run:
    """As much of a runner.Simulation as is asked for"""
    def __init__(self, directory, section, restore=None):
        self.directory, self.binary, self.restore = directory, directory / "Board", restore
        self.report = {"cpu": section}


@pytest.fixture
def built(tmp_path, monkeypatch):
    (tmp_path / "Board").write_bytes(b"an executable")
    monkeypatch.setattr(processor, "functions", lambda binary, simulation: ["f 10 main"])
    return tmp_path


def test_a_measured_tick_is_shared_by_its_steps(built, monkeypatch):
    monkeypatch.setattr(processor, "ordinary_steps", lambda *_: 5000)
    result = processor.prepare(Run(built, {"tick_us": 500}), built / "cpu.table")
    assert result["step_ps"] == 100_000 and result["from"] == "measured"
    assert (built / "cpu.table").read_text() == "step_ps 100000\nf 10 main\n"


def test_a_guess_is_corrected_by_the_scale(built):
    def step(section):
        return processor.prepare(Run(built, section), built / "cpu.table")["step_ps"]
    assert step({"mhz": 48, "scale": 1}) == round(processor.CYCLES_PER_STEP / 48e6 * 1e12)
    assert step({"mhz": 48, "scale": 2}) == pytest.approx(2 * step({"mhz": 48, "scale": 1}), abs=1)


def test_a_restored_run_keeps_its_time(built):
    class Snapshot:
        meta = {"cpu_step_ps": 777}
    assert processor.prepare(Run(built, {"tick_us": 5}, Snapshot), built / "cpu.table")["step_ps"] == 777


def test_the_steps_of_a_tick_are_kept_for_one_build(built):
    started = []

    class Simulation:
        def __init__(self, *_, **options):
            started.append(options)
            raise WstsError("it does not start")

    def steps(report):
        return processor.ordinary_steps(Simulation, report, built, built / "Board", [])
    with pytest.raises(WstsError, match="ordinary tick failed: it does not start"):
        steps({})
    import hashlib
    digest = hashlib.sha256(b"an executable" + json.dumps({"cpu": 1}).encode()).hexdigest()
    (built / processor.KEPT).write_text(json.dumps({"build": digest, "ordinary_steps": 42}))
    assert steps({"cpu": 1}) == 42 and len(started) == 1
    for changed in ({"cpu": 2}, None):
        if changed is None:
            (built / processor.KEPT).write_text("[]")
        with pytest.raises(WstsError):
            steps(changed or {"cpu": 1})


def test_without_the_steps_the_run_says_why(built, monkeypatch):
    def fail(*_):
        raise WstsError("no flight code was counted")
    monkeypatch.setattr(processor, "ordinary_steps", fail)
    (built / "cpu.table").write_text("of an earlier run")
    assert "no flight code" in processor.prepare(Run(built, {"tick_us": 500}), built / "cpu.table")["error"]
    assert not (built / "cpu.table").exists()


@needs_fpp
def test_a_deployment_whose_main_loop_takes_time(board):  # noqa: F811
    out = generate(board, parse_manifest({**MANIFEST, "control": True, "cpu": {"tick_us": 496}})).output
    assert processor.COMPILE_OPTIONS in (out / "CMakeLists.txt").read_text()
    report = json.loads((out / "wsts-report.json").read_text())
    assert report["cpu"] == {"tick_us": 496} and report["sim_telemetry"]["cpu"] is True
    text = (out / "wsts-report.md").read_text()
    assert "## Processor of the chip" in text and "496 us" in text


@needs_fpp
def test_without_the_section_nothing_is_counted(board):  # noqa: F811
    out = generate(board, parse_manifest(MANIFEST)).output
    assert "sanitize-coverage" not in (out / "CMakeLists.txt").read_text()
    assert "cpu" not in json.loads((out / "wsts-report.json").read_text())


def test_its_channels():
    plan = sim_tlm.Plan([], [], False, cpu=True)
    assert plan and plan.channel_names() == ["CpuLoad", "CpuLongestPass", "CpuTicksLost"]
    assert "telemetry CpuLoad: F32" in sim_tlm.render_fpp(plan)
    assert "Wsts/Core/Processor.hpp" in sim_tlm.render_header(plan)


def test_a_status_is_told_in_words():
    status = cpu_status({"tick": 1, "cpu.load": 91.31, "cpu.longest_us": 223410.0, "cpu.longest_tick": 1,
                         "cpu.longest": "Pump 60%", "cpu.late_passes": 21, "cpu.ticks_lost": 14})
    assert status["cpu"]["ticks_lost"] == 14 and "cpu.load" not in status
    lines = processor.describe_status(status["cpu"])
    assert lines == ["main loop: 91.3% of the processor; longest pass 223.41 ms at tick 1; 21 longer than a tick, "
                     "14 ticks lost", "  in the longest: Pump 60%"]
    assert processor.describe_status(None) == [] and "cpu" not in cpu_status({"tick": 1})


def test_drift_names_what_changed():
    assert [(c["area"], c["subject"], c["detail"]) for c in diff_reports({"cpu": {"tick_us": 400}}, {"cpu": {"tick_us": 500}})] \
        == [("cpu", "tick_us", "400 -> 500")]


def test_the_compiler_does_not_count_the_counter():
    """Its hook would call itself"""
    root = Path(__file__).resolve().parents[2]
    assert re.search(r"target_compile_options\(Wsts_Core PRIVATE -fno-sanitize-coverage=trace-pc\)",
                     (root / "Wsts/Core/CMakeLists.txt").read_text())
