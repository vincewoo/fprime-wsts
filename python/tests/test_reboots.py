"""Reboots (docs/user-guide/reboots.md): who starts a simulated computer again, against a stand-in
for the deployment, a small program that speaks the bridge's protocol and keeps the state file
(Boot.hpp). The real ones are in tests/e2e/test_reboots.py."""

import json
import re
import socket
import struct
import sys
import time

import pytest

from fprime_wsts import boots, lockstep, runner
from fprime_wsts.bridge import BridgeError, ConnectionLost, WstsSystem, connect_tcp
from fprime_wsts.fpp import WstsError
from fprime_wsts.manifest import TOOLKIT_ROOT, load_manifest
from fprime_wsts.plant_socket import free_port
from fprime_wsts.runner import Simulation

STAND_IN = """#!{python}
import json, os, socket, struct, sys, threading, time
PERIOD = {period}
number = int(os.environ.get("WSTS_BOOT", "1"))
page = struct.Struct("<9Qq5Q1024s128s")
state = dict(tick=int(os.environ.get("WSTS_START_TICK", "0")), lockstep=int(os.environ.get("WSTS_LOCKSTEP", "0")),
             paused=0, cause="", kind=0, sent=0, peers=[],
             power="on", cuts=0)
print("[WSTS] boot", number, os.environ.get("WSTS_BOOT_CAUSE", ""), os.environ.get("WSTS_RECORD", ""),
      "scenario" if "WSTS_SCENARIO" in os.environ else "", flush=True)
def save():
    with open(os.environ["WSTS_BOOT_FILE"], "wb") as file:
        file.write(page.pack(0x31544F4F42535457, state["tick"], PERIOD, 0, state["paused"], state["lockstep"],
                             state["lockstep"], 1000000, 0, 0, 0, 0, 0, 0, state["kind"], b"", state["cause"].encode()))
save()
server = socket.socket()
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind(("127.0.0.1", int(os.environ["WSTS_BRIDGE"].rsplit(":", 1)[1])))
server.listen(8)
def status():
    return {{"tick": state["tick"], "tick_period_ns": PERIOD, "settled": True, "stepped": bool(state["lockstep"]),
            "lockstep": bool(state["lockstep"]), "paused": bool(state["paused"]), "boot": number,
            "power.payload": state["power"], "power_cuts.payload": state["cuts"],
            "power_down.payload": os.environ.get("POWER_DOWN", "1") == "1",
            "link.hub.sent": state["sent"], "peers": " ".join(state["peers"]),
            **({{"reboot": state["cause"]}} if state["cause"] else {{}})}}
def serve(connection):
    for line in connection.makefile("r"):
        message = json.loads(line)
        op, answer = message["op"], {{"id": message["id"], "ok": True, "supervised": True}}
        if op == "crash" or op == "power_off" or (op == "advance" and state["tick"] + 1 == int(os.environ.get("CRASH_AT", 0))):
            if op == "power_off":
                os._exit(86)
            print('Assert: "Components/Monitor.cpp:42"', flush=True)
            os._exit(3)
        if op == "advance":
            state["tick"] += 1
            state["sent"] += 2
            answer["done"] = True
        elif op == "link_peer":
            state["peers"].append(message["state"])
        elif op == "reboot":
            state.update(cause=message.get("cause", "requested"), kind=2 if message.get("reset") else 1)
        elif op == "power_set":
            for wanted in message["state"].split():  # "off on": gone before anybody has looked
                state["cuts"] += wanted == "off" and state["power"] == "on"
                state["power"] = wanted
        elif op in ("fault_set", "gpio_force"):
            print("applied", op, flush=True)
        save()
        answer.update(status())
        connection.sendall((json.dumps(answer) + "\\n").encode())
        if op == "reboot" and not state["lockstep"]:
            os._exit(86)
while True:
    threading.Thread(target=serve, args=(server.accept()[0],), daemon=True).start()
"""


def make_stand_in(directory, period_ns=50_000_000, **report):
    (directory / "build-artifacts" / "Linux" / "sim" / "bin").mkdir(parents=True)
    (directory / "wsts-report.json").write_text(json.dumps({"bridge": "tcp:50100", **report}))
    binary = directory / "build-artifacts" / "Linux" / "sim" / "bin" / "Mission"
    binary.write_text(STAND_IN.format(python=sys.executable, period=period_ns))
    binary.chmod(0o755)
    return directory


def eventually(condition, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "it did not happen in time"
        time.sleep(0.01)


# ---- The state file, and files per boot ----


def test_the_state_file_is_read_as_the_runtime_writes_it():
    """boots.py and Wsts/Core/Boot.hpp describe the same file"""
    header = (TOOLKIT_ROOT / "Wsts" / "Core" / "Boot.hpp").read_text()
    page = header[header.index("struct BootPage {"):header.index("class Boot {")]
    fields = re.findall(r"std::atomic<std::(u?)int64_t> (\w+);", page)
    snake = [re.sub(r"([A-Z])", lambda m: "_" + m.group(1).lower(), name) for _, name in fields]
    assert snake == list(boots._FIELDS)
    texts = [int(size) for size in re.findall(r"constexpr std::size_t \w+ = (\d+);", page)]
    letters = "".join("Q" if unsigned else "q" for unsigned, _ in fields)
    assert struct.Struct("<" + letters + "".join(f"{size}s" for size in texts)).size == boots._PAGE.size
    assert re.sub(r"(\d+)([Qq])", lambda m: m.group(2) * int(m.group(1)), boots._PAGE.format) == \
        "<" + letters + "".join(f"{size}s" for size in texts)
    assert int(re.search(r"MAGIC = (0x[0-9a-f]+)", header).group(1), 16) == boots._MAGIC
    assert int(re.search(r"EXIT_CODE = (\d+)", header).group(1)) == boots.EXIT_CODE
    kinds = re.findall(r"^    ([A-Z_]+) = (\d),", header[header.index("enum class BootKind"):header.index("struct BootPage {")],
                       re.M)
    assert [name.lower().replace("_", " ") for name, _ in kinds] == list(boots.KINDS)
    assert [int(number) for _, number in kinds] == list(range(len(boots.KINDS)))


def test_a_state_file_that_is_not_there_or_not_whole_is_zeros(tmp_path):
    (tmp_path / "short").write_bytes(b"WTSBOOT1")
    for name in ("none", "short"):
        state = boots.read_state(tmp_path / name)
        assert state["tick"] == 0 and state["cause"] == "" and not state["lockstep"]


def test_each_boot_has_files_of_its_own(tmp_path):
    path = tmp_path / "run.cdh.jsonl"
    assert boots.numbered(path, 1) == path and boots.numbered(path, 2).name == "run.cdh.boot2.jsonl"
    for boot in (1, 2, 3, 10):
        boots.numbered(path, boot).write_text("")
    (tmp_path / "run.cdh.boots.jsonl").write_text("")  # somebody else's
    assert [file.name for file in boots.files(path)] == [
        "run.cdh.jsonl", "run.cdh.boot2.jsonl", "run.cdh.boot3.jsonl", "run.cdh.boot10.jsonl"]
    boots.forget(path)
    assert boots.files(path) == [path] and (tmp_path / "run.cdh.boots.jsonl").exists()


def test_a_merged_recording_has_every_boot_in_order(tmp_path):
    for name, tick in (("payload.jsonl", 1), ("payload.boot2.jsonl", 80), ("cdh.jsonl", 2)):
        (tmp_path / name).write_text(json.dumps({"tick": tick}) + "\n")
    assert runner.merge_recordings({"cdh": tmp_path / "cdh.jsonl", "payload": tmp_path / "payload.jsonl"},
                                   tmp_path / "merged") == 3
    merged = [json.loads(line) for line in (tmp_path / "merged").read_text().splitlines()]
    assert [(line["element"], line["tick"]) for line in merged] == [("cdh", 2), ("payload", 1), ("payload", 80)]


def test_down_time_is_whole_ticks():
    assert boots.boot_ticks(1000, 50_000_000) == 20
    assert boots.boot_ticks(1001, 50_000_000) == 21
    assert boots.boot_ticks(0, 50_000_000) == 0 and boots.boot_ticks(1000, 0) == 0


# ---- The manifest ----


def manifest(tmp_path, text):
    path = tmp_path / "wsts.yaml"
    path.write_text("deployment: Flight/Cdh\n" + text)
    return load_manifest(path)


def test_the_reboot_section_of_a_manifest(tmp_path):
    assert manifest(tmp_path, "").reboot == {}
    given = manifest(tmp_path, "reboot:\n  on_exit: reboot\n  boot_ms: 2500\n  clock: epoch\n  max_boots: 3\n").reboot
    assert given == {"on_exit": "reboot", "boot_ms": 2500, "clock": "epoch", "max_boots": 3}
    assert boots.settings({"reboot": {"boot_ms": 5}}, {"on_exit": "reboot"}) == {
        "on_exit": "reboot", "boot_ms": 5, "clock": "keeps", "max_boots": 10}


@pytest.mark.parametrize("text, message", [
    ("on_exit: restart", "reboot.on_exit must be 'stop'"),
    ("clock: utc", "reboot.clock must be 'keeps'"),
    ("boot_ms: -1", "reboot.boot_ms must be milliseconds"),
    ("boot_ms: soon", "reboot.boot_ms must be milliseconds"),
    ("max_boots: 0", "reboot.max_boots must be a whole number"),
    ("on_ext: stop", "did you mean 'on_exit'"),
])
def test_a_reboot_section_that_is_wrong(tmp_path, text, message):
    with pytest.raises(WstsError, match=message):
        manifest(tmp_path, f"reboot:\n  {text}\n")


# ---- One deployment ----


def test_a_reboot_in_real_time_joins_where_the_time_has_got_to(tmp_path):
    make_stand_in(tmp_path, reboot={"boot_ms": 200})
    scenario = tmp_path / "scenario.jsonl"
    scenario.write_text("")
    with Simulation(tmp_path, auto_ports=True, record=str(tmp_path / "r.jsonl"), scenario=str(scenario)) as simulation:
        with simulation.connect() as bridge:
            began = time.monotonic()
            bridge.reboot("test")
            took = time.monotonic() - began
            assert took >= 0.2 and simulation.boot == 2 and bridge.status()["boot"] == 2
            eventually(lambda: not simulation.down)
            assert 4 <= simulation.boots[1]["tick"] <= took / 0.05 + 1 and simulation.boots[1]["cause"] == "test"
            assert runner.read_run_file(tmp_path)["boot"] == 2
            assert not simulation.gone() and simulation.crashes == 0
        logs = tmp_path / "wsts-logs"
        assert "scenario" in (logs / "sim.log").read_text()
        second = (logs / "sim.boot2.log").read_text()
        assert "boot 2 test" in second and "r.boot2.jsonl" in second and "scenario" not in second
    assert runner.read_run_file(tmp_path) is None


def test_a_crash_ends_the_run_by_default(tmp_path):
    make_stand_in(tmp_path)
    with Simulation(tmp_path, auto_ports=True) as simulation:
        with simulation.connect() as bridge:
            with pytest.raises(ConnectionLost):
                bridge.request("crash")
        eventually(simulation.gone)
        assert simulation.boot == 1 and simulation.boot_summary() == {}


def test_a_crash_that_is_a_reboot_and_a_boot_loop(tmp_path):
    make_stand_in(tmp_path)
    with Simulation(tmp_path, auto_ports=True, reboot={"on_exit": "reboot", "boot_ms": 0, "max_boots": 2}) as simulation:
        for crash in (1, 2, 3):
            with simulation.connect() as bridge:
                with pytest.raises(ConnectionLost):
                    bridge.request("crash")
            if crash < 3:
                eventually(lambda: simulation.boot == crash + 1 and not simulation.down)
                assert "Monitor.cpp" in simulation.boots[-1]["cause"]
        eventually(simulation.gone)
        summary = simulation.boot_summary()
        assert len(summary["boots"]) == 3 and "boot loop" in summary["boot_loop"]


def test_a_boot_that_does_not_come_up_ends_the_run(tmp_path, capsys):
    make_stand_in(tmp_path, reboot={"boot_ms": 0})
    with Simulation(tmp_path, auto_ports=True) as simulation:
        simulation.binary.write_text("#!/bin/sh\nexit 7\n")
        with simulation.connect() as bridge:
            bridge.reboot(wait=False)
        eventually(simulation.gone)
        assert "exited with code 7" in simulation.boot_error
        assert "did not come up" in capsys.readouterr().err


def test_a_run_stopped_while_the_computer_is_down(tmp_path):
    make_stand_in(tmp_path, reboot={"boot_ms": 60_000})
    simulation = Simulation(tmp_path, auto_ports=True).start()
    with simulation.connect() as bridge:
        bridge.reboot(wait=False)
    eventually(lambda: simulation.down)
    eventually(lambda: runner.read_run_file(tmp_path).get("down") is True)  # written just after
    assert not simulation.gone()
    began = time.monotonic()
    assert simulation.stop() is None, "it has no exit code: it was down"
    assert time.monotonic() - began < 5


def test_a_system_is_asked_at_any_moment_of_a_reboot(tmp_path):
    """The computer goes down between any two requests, or under one: it is down then, not an error"""
    directory = tmp_path / "payload"
    directory.mkdir()
    simulation = Simulation(make_stand_in(directory), auto_ports=True, reboot={"boot_ms": 100}, log_dir=tmp_path / "logs")

    def write_run_file():  # as SystemSimulation does, some time after the connection was lost
        time.sleep(0.05)
        runner.write_run_file(tmp_path / "logs", {"elements": {"payload": simulation.bridge},
                                             "boots": {"payload": simulation.boot},
                                             "down": ["payload"] if simulation.down else []})

    simulation.on_change = write_run_file
    with simulation:
        with WstsSystem({"system": "Demo", "ground": "payload", "links": [], "log_dir": str(tmp_path / "logs"),
                         "elements": [{"name": "payload", "bridge": simulation.bridge}]}) as client:
            for boot in (2, 3, 4):
                client["payload"].request("reboot")  # returns before the process ends
                seen = []
                while not seen or seen[-1].get("boot") != boot:
                    seen.append(client.status()["payload"])
                    client.pause()
                assert {"down": True} in seen
            with pytest.raises(ConnectionLost):  # a computer that ends for good is an error still
                client["payload"].request("crash")
            eventually(simulation.gone)
            with pytest.raises(BridgeError):
                client.status()


def test_a_bridge_that_cannot_open_says_why_at_once(tmp_path):
    make_stand_in(tmp_path)
    program = tmp_path / "build-artifacts" / "Linux" / "sim" / "bin" / "Mission"
    program.write_text(f"#!{sys.executable}\nimport time\n"
                       "print('[WSTS] bridge: cannot bind tcp:50100: Address already in use', flush=True)\ntime.sleep(60)\n")
    started = time.monotonic()
    with pytest.raises(WstsError, match="did not open its bridge.*cannot bind.*already in use: --auto-ports"):
        Simulation(tmp_path, bridge=f"tcp:{free_port()}").start()
    assert time.monotonic() - started < 10


def test_waiting_for_a_port_never_takes_it():
    """A client that tries a port nobody listens on, as while a computer is down, could get a connection
    to itself, and its closed sockets could hold the port for a minute"""
    port = free_port()
    for _ in range(40000):  # more than the ports the system picks a local one from
        with pytest.raises(OSError):
            connect_tcp("127.0.0.1", port, timeout=1)
    with socket.socket() as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", port))
        server.listen()
        connect_tcp("127.0.0.1", port, timeout=1).close()


# ---- A system in lockstep ----


@pytest.fixture
def system(tmp_path):
    """Two stand-ins on one link, 10 Hz and 20 Hz, in lockstep: a WstsSystem and its simulations"""
    simulations, clients = {}, []

    def start(payload=None, **env):
        for name, period in (("cdh", 100_000_000), ("payload", 50_000_000)):
            directory = tmp_path / name
            directory.mkdir()
            simulations[name] = Simulation(
                make_stand_in(directory, period), auto_ports=True, stepped=True, reboot=payload if name == "payload" else None,
                env={"WSTS_LOCKSTEP": "1", **(env if name == "payload" else {})}).start()
        client = WstsSystem({
            "system": "Demo", "ground": "cdh", "elements": [{"name": n, "bridge": s.bridge} for n, s in simulations.items()],
            "links": [{"name": "hub", "a": {"element": "cdh"}, "b": {"element": "payload"}}]})
        clients.append(client)
        return client, simulations

    yield start
    for client in clients:
        client.close()
    for simulation in simulations.values():
        simulation.stop()


def test_the_conductor_reboots_a_computer_between_instants(system):
    client, simulations = system({"boot_ms": 320})
    client.step(seconds=1.0)
    client["payload"].reboot("test")
    assert client.step(seconds=0.2) == pytest.approx(1.2)
    conductor = client.conductor()
    assert list(conductor.down) == ["payload"] and simulations["payload"].down
    assert conductor.state["cdh"]["tick"] == 12 and conductor.expectations("cdh") == {"expect.hub": 0}
    assert conductor.next_instant() == (1_250_000_000, []), "time keeps the rhythm of the computer that is down"
    client.step(seconds=0.3)
    assert not conductor.down and not simulations["payload"].down
    # Up at 1.32 s, between its ticks 26 and 27; its count of what it sent starts again
    assert simulations["payload"].boots[1] == {"boot": 2, "tick": 26, "kind": "power cycle", "cause": "test"}
    assert conductor.state["payload"]["tick"] == 30 and conductor.state["payload"]["link_traffic"]["hub"]["sent"] == 8
    assert conductor.state["cdh"]["peers"] == "down up"


def test_both_computers_down_and_time_goes_on(system):
    client, simulations = system({"boot_ms": 300})
    client.step(seconds=1.0)
    client.conductor().apply([{"element": "cdh", "op": "reboot"}, {"element": "payload", "op": "reboot"}])
    client.step(seconds=0.2)
    assert sorted(client.conductor().down) == ["cdh", "payload"] and client.time() == pytest.approx(1.2)
    client.step(seconds=1.0)
    assert not client.conductor().down and client.time() == pytest.approx(2.2)
    assert simulations["cdh"].boots[1]["tick"] == 20 and simulations["payload"].boots[1]["tick"] == 26


def test_what_a_scenario_does_to_a_computer_that_is_down(system, tmp_path):
    client, simulations = system({"boot_ms": 300})
    path = tmp_path / "scenario.jsonl"
    path.write_text("\n".join(json.dumps({"element": "payload", **line}) for line in (
        {"time": 0.5, "op": "reboot"}, {"time": 0.6, "op": "gpio_force", "endpoint": "pin", "level": True},
        {"time": 0.6, "op": "inject_bytes", "endpoint": "uart", "text": "x"}, {"time": 0.6, "op": "reboot"},
        {"time": 1.5, "op": "log", "text": "end"})) + "\n")
    client.run_scenario(path)
    assert simulations["payload"].boot == 2
    assert "applied gpio_force" in (tmp_path / "payload" / "wsts-logs" / "sim.boot2.log").read_text()


def test_a_crash_in_a_tick_stops_lockstep_or_is_a_reboot(system):
    client, simulations = system(CRASH_AT="10")
    with pytest.raises(lockstep.LockstepError, match="payload at 0.5 s of simulated time: the simulation closed the "
                                                     "connection"):
        client.step(seconds=1.0)
    assert simulations["payload"].gone()


def test_a_crash_in_a_tick_is_a_reboot_where_the_manifest_says_so(system):
    client, simulations = system({"on_exit": "reboot", "boot_ms": 200}, CRASH_AT="10")
    client.step(seconds=1.0)
    assert simulations["payload"].boots[1]["tick"] == 14, "0.2 s after the instant it crashed at"
    assert client.conductor().state["payload"]["tick"] == 20


def test_a_client_that_leaves_takes_no_computer_with_it(system):
    client, simulations = system({"boot_ms": 5000})
    client.step(seconds=1.0)
    client["payload"].reboot()
    client.step(seconds=0.5)
    assert simulations["payload"].down
    client.close()
    assert not simulations["payload"].down and simulations["payload"].boot == 2


def test_a_run_of_another_process_is_not_rebooted_from_here(system, monkeypatch):
    client, simulations = system()
    client.step(seconds=0.5)
    client["payload"].reboot()
    monkeypatch.setattr(runner, "_supervised", {})
    with pytest.raises(BridgeError, match="this process cannot start it again"):
        client.step(seconds=0.5)


def test_python_models_go_on_over_a_reset_and_start_again_after_a_power_cycle(tmp_path):
    """The devices of a computer that is reset stay powered: the process that models them serves the next boot"""
    model = tmp_path / "device.py"
    model.write_text("import os\n\n\ndef serve(sim):\n    print('device', os.getpid(), flush=True)\n"
                     "    sim.serve_i2c('bus', 0x48, lambda write, length: (0, bytes(length)))\n")
    directory = make_stand_in(tmp_path / "sim", run={"models": [str(model)]}, reboot={"boot_ms": 10})
    with Simulation(directory, bridge=f"tcp:{free_port()}", log_dir=tmp_path / "logs") as simulation:
        first = simulation._model_process
        with simulation.connect() as sim:
            sim.reboot(reset=True, timeout=20)
            _until(lambda: not simulation.down)
            assert simulation.boots[1]["kind"] == "reset"
            assert simulation._model_process is first and first.poll() is None
            sim.reboot(timeout=20)
            _until(lambda: not simulation.down)
        assert simulation.boots[2]["kind"] == "power cycle"
        assert simulation._model_process is not first and first.poll() is not None
    log = (tmp_path / "logs" / "models.log").read_text()
    assert log.count("device ") == 1 and "[models] ready (boot 2)" in log
    assert "[models] ready (boot 3)" in (tmp_path / "logs" / "models.boot3.log").read_text()


def _until(condition, seconds=20):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.02)


def test_a_model_that_does_not_save_what_it_holds_is_known(tmp_path):
    header = tmp_path / "Model.hpp"
    header.write_text("class A : public Wsts::Model { bool set(...); };")
    assert boots.saves("Sim::A", header) is False
    header.write_text("class A : public Wsts::Model { bool save(Wsts::JsonObj& state) override; };")
    assert boots.saves("Sim::A", header) is True
    header.write_text("class A : public Wsts::RegisterFile {};")
    assert boots.saves("Sim::A", header) is True
    assert boots.saves("Wsts::LoopbackSpi", None) is True and boots.saves("Sim::A", None) is None
