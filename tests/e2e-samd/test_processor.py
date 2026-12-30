"""The speed of the chip in a run (docs/user-guide/processor.md): the simulation of the reference project says how long
the main loop takes on a SAMD21, and the program built for that chip, run in an emulator, how many cycles it takes
(tests/chip/cycles.py). The manifest's `cpu.tick_us` is that of an ordinary tick there, 496 us at 48 MHz."""
import json
import shutil
import statistics
import time
from pathlib import Path

import pytest
from fprime_gds.common.testing_fw import predicates
from test_memory import deployment, dictionary, frame, step  # noqa: F401  (fixtures)

from fprime_wsts import snapshots
from fprime_wsts.runner import Simulation

CYCLES = json.loads((Path(__file__).resolve().parents[1] / "chip" / "cycles.json").read_text())
MHZ = 48
PERIOD_US = 125_000
TOP, T = "CuriosityReference", 15


def held(directory, log_dir, **options):
    simulation = Simulation(directory, stepped=True, auto_ports=True, log_dir=log_dir, **options)
    simulation.hold = True
    return simulation


def passes(bridge, ticks):
    """What the main loop took in each of the next ticks, in microseconds"""
    found = []
    for _ in range(ticks):
        step(bridge, 1)
        found.append(bridge.status()["cpu"]["last_us"])
    return found


def ready(bridge):
    while not bridge.status().get("tick_period_ns"):
        time.sleep(0.005)


def with_cpu(deployment, directory, cpu):  # noqa: F811
    """The same simulation with another `cpu` section: read at the start of a run, nothing is built for it"""
    directory.mkdir()
    for entry in deployment.iterdir():
        if entry.name not in ("wsts-logs", "wsts-report.json"):
            (directory / entry.name).symlink_to(entry)
    report = json.loads((deployment / "wsts-report.json").read_text())
    if report.get("memory"):
        shutil.copy((deployment / report["memory"]["elf"]).resolve(), directory.parent / "chip.elf")
        report["memory"]["elf"] = "../chip.elf"
    (directory / "wsts-report.json").write_text(json.dumps({**report, "cpu": cpu}))
    return directory


def test_the_main_loop_takes_as_long_as_on_the_chip(deployment, dictionary, tmp_path):  # noqa: F811
    with held(deployment, tmp_path / "logs") as simulation, simulation.connect() as bridge:
        ready(bridge)
        ratios = {}
        for name, cycles in CYCLES.items():
            if name != "idle":
                bridge.inject_bytes("comDriver", frame(dictionary, name))
            chip = [c / MHZ for c in cycles]
            ratios[name] = [ours / theirs for ours, theirs in zip(passes(bridge, len(chip)), chip)]
        status = bridge.status()["cpu"]
    # The one number is of idle ticks: they follow from it, those with more work in them too
    assert all(0.85 < ratio < 1.35 for ratio in ratios.pop("idle")[8:80])
    # Of a command, the simulation may do in one tick what the chip does in the next
    first = {name: ratio[0] for name, ratio in ratios.items()}
    assert sum(0.8 < ratio < 1.45 for ratio in first.values()) >= len(first) - 1, first
    assert 0.9 < statistics.mean(r for ratio in ratios.values() for r in ratio) < 1.15
    assert status["late_passes"] == status["ticks_lost"] == 0 and 0.2 < status["load"] < 1


def test_a_slow_chip_loses_ticks_the_same_in_every_run(deployment, tmp_path):  # noqa: F811
    # Ordinary ticks take 105 ms of the 125, and every eighth one more than there are
    directory = with_cpu(deployment, tmp_path / "slow", {"tick_us": 105_000})
    runs = []
    for number in range(2):
        record = tmp_path / f"{number}.jsonl"
        with held(directory, tmp_path / f"logs{number}", record=str(record)) as simulation, simulation.connect() as bridge:
            ready(bridge)
            step(bridge, 80)
            runs.append((bridge.status()["cpu"], record.read_bytes()))
    assert runs[0] == runs[1]
    cpu = runs[0][0]
    assert cpu["late_passes"] >= 9 and cpu["longest_us"] > PERIOD_US and 85 < cpu["load"] <= 100
    assert "PassiveRateGroup" in cpu["longest"]


def test_flight_software_reads_the_time_a_pass_takes(gds, wsts):
    """In real time, over the ground link: its rate groups time themselves, and its timer driver counts the ticks that
    the loop did not get to"""
    wsts.fault_set("task:main_loop", "slow", arg=400_000, count=1)
    time.sleep(1)
    for packet in range(4):
        gds.send_command(f"{TOP}.tlm.SEND_PKT", [packet])
    gds.assert_telemetry(f"{TOP}.rateDriver.CycleOverrun", predicates.greater_than(1), timeout=T)
    # Longest in the first tick, which takes about 1.1 ms on the chip, whatever the workstation takes
    gds.assert_telemetry(f"{TOP}.rg8Hz.MaxCycleTime", predicates.within_range(100, 1100), timeout=T)


def test_a_fault_slows_the_main_loop(deployment, tmp_path):  # noqa: F811
    with held(deployment, tmp_path / "logs") as simulation, simulation.connect() as bridge:
        ready(bridge)
        step(bridge, 10)
        assert bridge.status()["cpu"]["ticks_lost"] == 0
        bridge.fault_set("task:main_loop", "slow", arg=400_000, count=1)
        step(bridge, 10)
        cpu = bridge.status()["cpu"]
    assert cpu["ticks_lost"] == 2 and cpu["late_passes"] == 1
    assert 400_000 < cpu["longest_us"] < 402_000 and cpu["longest_tick"] == 11


def test_a_guess_from_the_clock(deployment, tmp_path):  # noqa: F811
    directory = with_cpu(deployment, tmp_path / "guess", {"mhz": 48, "scale": 1})
    with held(directory, tmp_path / "logs") as simulation, simulation.connect() as bridge:
        ready(bridge)
        assert simulation.cpu["from"] == "guessed"
        ordinary = statistics.median(passes(bridge, 24)[4:])
    assert 0.8 < ordinary / (statistics.median(CYCLES["idle"]) / MHZ) < 1.25


def test_a_snapshot_goes_on_as_late_as_it_was(deployment, tmp_path):  # noqa: F811
    directory = with_cpu(deployment, tmp_path / "slow", {"tick_us": 105_000})
    with held(directory, tmp_path / "logs", journal=True) as simulation, simulation.connect() as bridge:
        ready(bridge)
        step(bridge, 30)
        snapshot = snapshots.take(tmp_path / "logs", tmp_path / "snapshot")
        before = passes(bridge, 10)
    # Another number in the manifest does not change what the restored run is
    report = json.loads((directory / "wsts-report.json").read_text())
    (directory / "wsts-report.json").write_text(json.dumps({**report, "cpu": {"tick_us": 50_000}}))
    restored = Simulation(directory, stepped=True, auto_ports=True, log_dir=tmp_path / "again", restore=snapshot)
    with restored, restored.connect() as bridge:
        assert passes(bridge, 10) == before
