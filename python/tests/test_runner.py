"""The `fprime-wsts run` launcher: the command line it hands to fprime-gds, and where it
says the browser GUI can be reached. The GDS itself is never started here."""

import json
import os
from pathlib import Path

import socket
import subprocess
import sys

import pytest

from fprime_wsts.fpp import WstsError

from fprime_wsts.runner import Simulation, _wait_until_listening, gds_command

DICTIONARY = Path("/d/MissionDictionary.json")
LOGS = Path("/l/gds")


def test_command_is_headless_by_default():
    command = gds_command("fprime-gds", DICTIONARY, 50000, LOGS)
    assert command[:2] == ["fprime-gds", "-n"]  # -n: no deployment of its own
    assert command[-2:] == ["-g", "none"]
    assert "-g" in command and "html" not in command
    assert "--gui-port" not in command and "--skip-browser-open" not in command
    assert command[command.index("--dictionary") + 1] == str(DICTIONARY)
    assert command[command.index("--ip-port") + 1] == "50000"
    assert command[command.index("--logs") + 1] == str(LOGS)


def test_command_listens_unless_the_deployment_does():
    command = gds_command("fprime-gds", DICTIONARY, 50000, LOGS)
    assert "--ip-client" not in command and "--ip-address" not in command


def test_command_connects_to_a_deployment_that_listens():
    # a kept Drv.TcpServer ground link: the deployment listens on the port, the GDS is the client
    command = gds_command("fprime-gds", DICTIONARY, 50000, LOGS, client=True)
    assert "--ip-client" in command
    assert command[command.index("--ip-address") + 1] == "127.0.0.1"
    assert command[command.index("--ip-port") + 1] == "50000"


def test_command_serves_the_browser_gui_on_its_own_port():
    command = gds_command("fprime-gds", DICTIONARY, 50000, LOGS, gui_port=8080)
    assert "none" not in command
    assert command[command.index("-g") + 1] == "html"
    assert command[command.index("--gui-port") + 1] == "8080"
    # the flight link keeps its own port
    assert command[command.index("--ip-port") + 1] == "50000"
    # the browser is left to the caller: the run may be headless
    assert "--skip-browser-open" in command


def test_command_binds_the_gui_where_asked():
    command = gds_command("fprime-gds", DICTIONARY, 50000, LOGS, gui_port=5000, gui_addr="0.0.0.0")
    assert command[command.index("--gui-addr") + 1] == "0.0.0.0"


def make_deployment(directory: Path) -> Path:
    (directory / "wsts-report.json").write_text(json.dumps({"bridge": "tcp:50100"}))
    binary = directory / "build-artifacts" / "Linux" / "sim" / "bin" / "Mission"
    binary.parent.mkdir(parents=True)
    binary.write_text("")
    binary.chmod(0o755)
    return binary


def test_gui_url_needs_a_gui(tmp_path):
    make_deployment(tmp_path)
    assert Simulation(tmp_path, gds=True).gds_gui_url is None
    assert Simulation(tmp_path, gds=True, gds_gui=5000).gds_gui_url == "http://127.0.0.1:5000/"
    assert Simulation(tmp_path, gds=True, gds_gui=8080, gds_gui_addr="0.0.0.0").gds_gui_url == "http://0.0.0.0:8080/"


def test_gds_is_the_client_of_a_ground_link_that_listens(tmp_path):
    make_deployment(tmp_path)
    assert Simulation(tmp_path, gds=True).gds_is_client is False
    (tmp_path / "wsts-report.json").write_text(json.dumps(
        {"bridge": "tcp:50100", "ground_link": {"instance": "FcFlight.comDriver", "component": "Drv.TcpServer"}}))
    assert Simulation(tmp_path, gds=True).gds_is_client is True


def test_wait_until_listening_does_not_take_the_clients_place():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        assert _wait_until_listening(port, 0.5) is False  # bound, not listening yet
        listener.listen(1)
        assert _wait_until_listening(port, 2) is True
        listener.settimeout(0.3)
        try:
            listener.accept()
            accepted = True
        except socket.timeout:
            accepted = False
        assert accepted is False, "the wait must not have connected to the listener"


# ----------------------------------------------------------------------
# Free ports, and where a run says it can be reached
# ----------------------------------------------------------------------


def test_a_free_port_is_not_given_twice(monkeypatch):
    """The system may offer the same port again, as nothing listens on it yet"""
    from fprime_wsts import plant_socket

    offered = iter([40001, 40001, 40001, 40002])

    class Probe:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def bind(self, address):
            self.port = next(offered)

        def getsockname(self):
            return ("127.0.0.1", self.port)

    monkeypatch.setattr(plant_socket, "_GIVEN", set())
    monkeypatch.setattr(plant_socket.socket, "socket", Probe)
    assert [plant_socket.free_port(), plant_socket.free_port()] == [40001, 40002]


def test_free_ports_replace_the_fixed_ones(tmp_path):
    from fprime_wsts.runner import auto_bridge

    make_deployment(tmp_path)
    fixed = Simulation(tmp_path, gds=True, gds_gui=5000)
    assert (fixed.bridge, fixed.gds_port, fixed.gds_gui, fixed.zmq_transport) == ("tcp:50100", 50000, 5000, None)
    free = Simulation(tmp_path, gds=True, gds_gui=5000, auto_ports=True)
    try:
        ports = [int(free.bridge.rsplit(":", 1)[1]), free.gds_port, free.gds_gui]
        assert free.bridge.startswith("tcp:") and len(set(ports)) == 3 and not {50100, 50000, 5000} & set(ports)
        first, second = free.zmq_transport
        assert first.startswith("ipc://") and first.endswith("/in") and second.endswith("/out")
        assert free.addresses() == {"bridge": free.bridge, "directory": str(free.directory), "gds_port": free.gds_port,
                                    "gds_gui": f"http://127.0.0.1:{free.gds_gui}/", "zmq_transport": free.zmq_transport,
                                    "dictionary": str(free.dictionary) if free.dictionary else None}
    finally:
        free.stop()
    assert not Path(first[len("ipc://"):]).parent.exists(), "the directory of the GDS sockets goes with the run"
    # An address the caller chose stays; other kinds of bridge have no port to choose
    assert Simulation(tmp_path, bridge="tcp:6000", auto_ports=True).bridge == "tcp:6000"
    assert auto_bridge("unix:/tmp/b.sock") == "unix:/tmp/b.sock" and auto_bridge("none") == "none"
    assert auto_bridge("tcp:0.0.0.0:50100").startswith("tcp:0.0.0.0:")
    assert Simulation(tmp_path, auto_ports=True).addresses().keys() == {"bridge", "directory"}, "no GDS, no GDS ports"


def test_the_gds_gets_sockets_of_its_own_when_asked():
    command = gds_command("fprime-gds", DICTIONARY, 50000, LOGS, zmq_transport=["ipc:///t/in", "ipc:///t/out"])
    assert command[command.index("--zmq-transport") + 1:][:2] == ["ipc:///t/in", "ipc:///t/out"]
    assert "--zmq-transport" not in gds_command("fprime-gds", DICTIONARY, 50000, LOGS)


def test_a_run_says_where_it_is_while_it_is_up(tmp_path):
    from fprime_wsts.bridge import bridge_address
    from fprime_wsts.runner import read_run_file, write_run_file

    make_deployment(tmp_path)
    assert read_run_file(tmp_path) is None and bridge_address(tmp_path) == "tcp:50100"
    (tmp_path / "wsts-logs").mkdir()
    write_run_file(tmp_path / "wsts-logs", {"bridge": "tcp:41000"})
    assert read_run_file(tmp_path)["bridge"] == "tcp:41000" and bridge_address(tmp_path) == "tcp:41000"
    # A file left by a run that was killed names a process that is gone
    content = json.loads((tmp_path / "wsts-logs" / "wsts-run.json").read_text())
    (tmp_path / "wsts-logs" / "wsts-run.json").write_text(json.dumps({**content, "pid": 2 ** 22 + 12345}))
    assert read_run_file(tmp_path) is None and bridge_address(tmp_path) == "tcp:50100"


def test_scenarios_and_recordings_of_a_system_are_per_element():
    import pytest

    from fprime_wsts.fpp import WstsError
    from fprime_wsts.runner import one_value, per_element

    names = ["cdh", "payload"]
    assert per_element("scenario", ["payload=over.jsonl"], names) == {"payload": "over.jsonl"}
    assert per_element("record", ["runs/r1.jsonl"], names, spread=True) == {
        "cdh": "runs/r1.cdh.jsonl", "payload": "runs/r1.payload.jsonl"}
    for order in (["r.jsonl", "cdh=c.jsonl"], ["cdh=c.jsonl", "r.jsonl"]):
        assert per_element("record", order, names, spread=True) == {"cdh": "c.jsonl", "payload": "r.payload.jsonl"}, \
            "an element's own file wins over the plain one"
    with pytest.raises(WstsError, match="say which element it is for"):
        per_element("scenario", ["over.jsonl"], names)
    with pytest.raises(WstsError, match="given twice"):
        per_element("scenario", ["cdh=a", "cdh=b"], names)
    assert one_value("scenario", None) is None and one_value("record", ["a.jsonl"]) == "a.jsonl"
    with pytest.raises(WstsError, match="one file"):
        one_value("record", ["a", "b"])


def test_a_merged_recording_keeps_every_element_in_element_order(tmp_path):
    from fprime_wsts.runner import merge_recordings

    cdh = tmp_path / "cdh.jsonl"
    payload = tmp_path / "payload.jsonl"
    cdh.write_text('{"rec":"bs_tx","tick":3,"endpoint":"hub"}\n'
                   '{"op":"inject_bytes","tick":7,"endpoint":"uart","text":"hi"}\n')
    payload.write_text('{"rec":"bs_rx","tick":1,"endpoint":"sensor"}\n')
    target = tmp_path / "merged.jsonl"
    assert merge_recordings({"cdh": cdh, "payload": payload}, target) == 3
    lines = [json.loads(line) for line in target.read_text().splitlines()]
    assert [line["element"] for line in lines] == ["cdh", "cdh", "payload"], "element order, not tick order"
    assert [line.get("tick") for line in lines] == [3, 7, 1], "ticks are left as each element recorded them"
    assert lines[0] == {"element": "cdh", "rec": "bs_tx", "tick": 3, "endpoint": "hub"}
    # Blank lines contribute nothing
    payload.write_text('\n{"rec":"bs_rx","tick":1}\n\n')
    assert merge_recordings({"cdh": cdh, "payload": payload}, target) == 3


def test_a_merged_recording_reports_an_element_that_never_recorded(tmp_path):
    import pytest

    from fprime_wsts.fpp import WstsError
    from fprime_wsts.runner import merge_recordings

    cdh = tmp_path / "cdh.jsonl"
    cdh.write_text('{"rec":"bs_tx","tick":0}\n')
    target = tmp_path / "merged.jsonl"
    with pytest.raises(WstsError, match="payload") as raised:
        merge_recordings({"cdh": cdh, "payload": tmp_path / "payload.jsonl"}, target)
    assert "no recording to merge" in str(raised.value) and str(tmp_path / "payload.jsonl") in str(raised.value)
    assert not target.exists(), "nothing is written when a source is missing"


def test_a_merged_recording_round_trips(tmp_path):
    from fprime_wsts.runner import merge_recordings, split_recording

    # Two synthetic per-element recordings, with the fields a recording line has
    originals = {
        "cdh": '{"rec":"bs_tx","tick":3,"endpoint":"hub","src":"flight","data":"00ff"}\n'
               '{"op":"inject_bytes","tick":7,"endpoint":"uart","text":"$TEMP,48.0\\n"}\n',
        "payload": '{"rec":"reg_wr","tick":1,"endpoint":"fpgaRegs","src":"flight","offset":"0x10","width":4,'
                   '"write":"2a000000"}\n'
                   '{"rec":"gpio_out","tick":2,"endpoint":"leds","src":"flight","value":1}\n'
                   '{"rec":"bs_rx","tick":9,"endpoint":"sensor","src":"link","data":""}\n',
    }
    sources = {}
    for name, text in originals.items():
        sources[name] = tmp_path / f"{name}.jsonl"
        sources[name].write_text(text)
    merged = tmp_path / "merged.jsonl"
    assert merge_recordings(sources, merged) == sum(len(text.splitlines()) for text in originals.values())
    assert all("element" in json.loads(line) for line in merged.read_text().splitlines())

    split = split_recording(merged, ["cdh", "payload"], tmp_path / "split")
    assert set(split) == set(originals)
    for name, text in originals.items():
        assert Path(split[name]).read_text() == text, "byte for byte what the element recorded, minus the key"
    # Line sets per element equal, and the line count preserved
    assert sum(len(Path(path).read_text().splitlines()) for path in split.values()) == len(merged.read_text().splitlines())


def test_splitting_a_merged_recording_rejects_a_line_from_another_system(tmp_path):
    import pytest

    from fprime_wsts.fpp import WstsError
    from fprime_wsts.runner import split_recording

    merged = tmp_path / "merged.jsonl"
    merged.write_text('{"element":"cdh","rec":"bs_tx","tick":0}\n'
                      '{"element":"gateway","rec":"bs_tx","tick":1}\n')
    with pytest.raises(WstsError, match=":2: element 'gateway' is not one of this system's"):
        split_recording(merged, ["cdh", "payload"], tmp_path / "split")
    # An element with no lines gets no file
    merged.write_text('{"element":"cdh","rec":"bs_tx","tick":0}\n')
    assert set(split_recording(merged, ["cdh", "payload"], tmp_path / "split2")) == {"cdh"}


def test_the_merged_options_are_checked_against_the_per_element_ones(tmp_path, capsys):
    from fprime_wsts.cli import main

    system = tmp_path / "S"
    for name in ("a", "b"):
        (system / name).mkdir(parents=True)
        (system / name / "wsts-report.json").write_text(json.dumps({"time": {"mode": "realtime"}}))
    (system / "wsts-system.json").write_text(json.dumps({"system": "S", "ground": "a", "links": [], "elements": [
        {"name": "a", "directory": "a", "bridge": "none"}, {"name": "b", "directory": "b", "bridge": "none"}]}))
    assert main(["run", str(system), "--record-merged", "m.jsonl", "--record", "a=x.jsonl"]) == 2
    assert "--record cannot be given with it" in capsys.readouterr().err
    assert main(["run", str(system), "--scenario-merged", "m.jsonl", "--scenario", "a=x.jsonl"]) == 2
    assert "--scenario cannot be given with it" in capsys.readouterr().err
    # Both are for a system: a single deployment has one file per kind already
    (tmp_path / "one").mkdir()
    make_deployment(tmp_path / "one")
    assert main(["run", str(tmp_path / "one"), "--record-merged", "m.jsonl"]) == 2
    assert "is for a system" in capsys.readouterr().err
    assert main(["run", str(tmp_path / "one"), "--scenario-merged", "m.jsonl"]) == 2
    assert "is for a system" in capsys.readouterr().err


def test_a_failed_merged_recording_keeps_the_elements_recordings(tmp_path):
    system = tmp_path / "S"
    for name in ("a", "b"):
        (system / name).mkdir(parents=True)
        (system / name / "wsts-report.json").write_text(json.dumps({"time": {"mode": "realtime"}}))
    (system / "wsts-system.json").write_text(json.dumps({"system": "S", "ground": "a", "links": [], "elements": [
        {"name": "a", "directory": "a", "bridge": "none"}, {"name": "b", "directory": "b", "bridge": "none"}]}))

    from fprime_wsts.runner import SystemSimulation

    simulation = SystemSimulation(system, record_merged=str(tmp_path / "merged.jsonl"))
    simulation.log_dir.mkdir(parents=True, exist_ok=True)
    temporary = simulation.log_dir / "record-merged"
    temporary.mkdir()
    simulation._merged_dir = temporary
    (temporary / "a.jsonl").write_text('{"rec":"bs_tx","tick":0}\n')
    simulation.records = {"a": str(temporary / "a.jsonl"), "b": str(temporary / "b.jsonl")}
    simulation._merge()
    assert simulation.merge_error and "b" in simulation.merge_error, "the element that recorded nothing is named"
    assert (temporary / "a.jsonl").is_file(), "a failed merge leaves the files it could not merge"
    # And one that succeeds removes them
    (temporary / "b.jsonl").write_text('{"rec":"bs_tx","tick":1}\n')
    simulation._merge()
    assert simulation.merge_error is None and simulation.merged_lines == 2
    assert not temporary.exists()


def test_a_system_is_paused_throughout_before_any_element_is_stopped(tmp_path, monkeypatch):
    system = tmp_path / "S"
    for name in ("a", "b", "c"):
        (system / name).mkdir(parents=True)
        (system / name / "wsts-report.json").write_text(json.dumps({"time": {"mode": "realtime"}}))
    (system / "wsts-system.json").write_text(json.dumps({"system": "S", "ground": "a", "links": [], "elements": [
        {"name": "a", "directory": "a", "bridge": "tcp:1"}, {"name": "b", "directory": "b", "bridge": "tcp:2"},
        {"name": "c", "directory": "c", "bridge": "none"}]}))
    events = []

    class Alive:
        def poll(self):
            return None

    class Gone:
        def poll(self):
            return 0

    class FakeBridge:
        def __init__(self, address, **_):
            if address == "tcp:2":
                from fprime_wsts.bridge import BridgeError
                raise BridgeError("not answering")
            self.address = address

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def pause(self):
            events.append(("pause", self.address))

    monkeypatch.setattr("fprime_wsts.bridge.WstsBridge", FakeBridge)

    from fprime_wsts.runner import SystemSimulation

    simulation = SystemSimulation(system)

    class Element:
        def __init__(self, bridge, sim, name):
            self.bridge, self.sim, self.name = bridge, sim, name

        def end_reboots(self):
            pass

        def stop(self):
            events.append(("stop", self.name))
            return 0

    simulation.elements = {"b": Element("tcp:2", Alive(), "b"), "c": Element("none", Alive(), "c"),
                           "a": Element("tcp:1", Alive(), "a"), "d": Element("tcp:4", Gone(), "d")}
    simulation.stop()
    assert events == [("pause", "tcp:1"), ("stop", "d"), ("stop", "a"), ("stop", "c"), ("stop", "b")], \
        "only a running element with a bridge is paused, a silent one does not hold the others up, and all " \
        "of it happens before the first stop"


def test_elements_built_from_different_states_are_named_before_the_merge(tmp_path):
    from fprime_wsts.runner import dictionary_mismatch

    def dictionary(name, project, framework="f22ce8f"):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps({"metadata": {"projectVersion": project, "frameworkVersion": framework}}))
        return path

    same = {"cdh": dictionary("cdh", "d366f51"), "payload": dictionary("payload", "d366f51")}
    assert dictionary_mismatch(same) is None
    message = dictionary_mismatch({**same, "payload": dictionary("payload", "d366f51-dirty")}, tmp_path / "Mission")
    assert "project version d366f51 in cdh, d366f51-dirty in payload" in message
    assert f"fprime-wsts build {tmp_path / 'Mission'} --fresh" in message
    assert "framework version" in dictionary_mismatch({**same, "payload": dictionary("payload", "d366f51", "v4.4.2")})
    assert dictionary_mismatch({"cdh": tmp_path / "missing.json", "payload": same["payload"]}) is None


def test_an_element_left_out_of_the_gds_dictionary_is_neither_merged_nor_compared(tmp_path, monkeypatch):
    """`gds: false`: an element on another framework whose items reach the ground only as
    another element's does not stop `run --gds`"""
    from fprime_wsts import runner

    system = tmp_path / "S"
    for name, framework in (("cdh", "v4.4.2"), ("sensor", "v3.6.0")):
        binary = system / name / "build-artifacts" / "Linux" / name / "bin" / name
        binary.parent.mkdir(parents=True)
        binary.write_text("")
        binary.chmod(0o755)
        (system / name / "wsts-report.json").write_text(json.dumps({"time": {"mode": "realtime"}}))
        dictionary = binary.parent.parent / "dict" / f"{name}Dictionary.json"
        dictionary.parent.mkdir()
        dictionary.write_text(json.dumps({"metadata": {"projectVersion": "abc", "frameworkVersion": framework}}))
    elements = [{"name": "cdh", "directory": "cdh", "bridge": "none"},
                {"name": "sensor", "directory": "sensor", "bridge": "none"}]
    (system / "wsts-system.json").write_text(json.dumps({"system": "S", "ground": "cdh", "links": [],
                                                         "elements": elements}))
    merged = []
    monkeypatch.setattr(runner.shutil, "which", lambda name: "/bin/true")
    monkeypatch.setattr(runner.subprocess, "run", lambda command, **kwargs: merged.append(command)
                        or subprocess.CompletedProcess(command, 0))

    with pytest.raises(WstsError, match=r"different F Prime framework versions \(v4.4.2 in cdh, v3.6.0 in sensor\).*gds: false"):
        runner.SystemSimulation(system).merge_dictionaries()

    elements[1]["gds"] = False
    (system / "wsts-system.json").write_text(json.dumps({"system": "S", "ground": "cdh", "links": [],
                                                         "elements": elements}))
    dictionary = runner.SystemSimulation(system).merge_dictionaries()
    # The ground element's alone, as it is, at the path a merged one has
    assert dictionary.name == "SDictionary.json"
    assert dictionary.read_text() == next(system.rglob("cdhDictionary.json")).read_text()
    assert merged == [], "nothing to merge it with"


def test_nothing_of_a_process_group_outlives_a_run(tmp_path):
    """The GDS starts children of its own. When it goes without taking them along (killed,
    or gone before the run stops), they must not be left running."""
    import subprocess
    import sys
    import time

    from fprime_wsts.runner import end_group

    # A leader with a child that ignores the interrupt and the request to end, as a busy GDS child does
    child = "import signal, time; signal.signal(signal.SIGINT, signal.SIG_IGN); signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(120)"
    leader = subprocess.Popen(
        [sys.executable, "-c", f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(120)"],
        start_new_session=True)
    time.sleep(0.5)
    leader.kill()  # what stop() does to a leader that does not answer the interrupt
    leader.wait()
    from fprime_wsts.runner import group_members

    assert len(group_members(leader.pid)) == 1, "the child is still there: this is the leak"
    assert end_group(leader.pid, grace=0.3)
    assert group_members(leader.pid) == [], "only force ended it: it ignored the request"
    assert not end_group(leader.pid), "nothing left: nothing to do"


def test_stepped_time_is_chosen_per_run(tmp_path, capsys):
    from fprime_wsts.cli import main

    make_deployment(tmp_path)
    assert Simulation(tmp_path).stepped is None, "left to the manifest's time.mode"
    assert Simulation(tmp_path, stepped=True).stepped is True and not Simulation(tmp_path, stepped=True).hold
    with __import__("pytest").raises(SystemExit):
        main(["run", str(tmp_path), "--stepped", "--realtime"])


def test_a_system_is_stepped_in_lockstep_when_asked_or_when_an_element_asks(tmp_path, capsys):
    from fprime_wsts.cli import main
    from fprime_wsts.runner import SystemSimulation

    system = tmp_path / "S"
    for name in ("a", "b"):
        (system / name).mkdir(parents=True)
        (system / name / "wsts-report.json").write_text(json.dumps({"time": {"mode": "realtime"}}))
    (system / "wsts-system.json").write_text(json.dumps({"system": "S", "ground": "a", "links": [], "elements": [
        {"name": "a", "directory": "a", "bridge": "tcp:1"}, {"name": "b", "directory": "b", "bridge": "none"}]}))
    assert SystemSimulation(system).stepped is None, "real time, as the manifests say"
    assert SystemSimulation(system, stepped=True).stepped is True
    (system / "b" / "wsts-report.json").write_text(json.dumps({"time": {"mode": "stepped"}}))
    assert SystemSimulation(system).stepped is True, "one stepped element alone would run away from the others"
    assert SystemSimulation(system, stepped=False).stepped is False
    # Lockstep goes through every element's bridge
    assert main(["run", str(system), "--stepped"]) == 2
    assert "b has none (bridge: none)" in capsys.readouterr().err
    # A scenario for the whole system needs one time base
    assert main(["run", str(system), "--realtime", "--scenario", "all.jsonl"]) == 2
    assert "needs lockstep" in capsys.readouterr().err


def test_a_stepped_run_waits_for_the_tick_source_to_say_how_long_a_tick_is(tmp_path, monkeypatch, capsys):
    """On a loaded host the deployment's start-up code may start its timer, which declares
    the tick period, a while after the bridge answers: the run waits for it"""
    from fprime_wsts import runner
    from fprime_wsts.cli import main

    make_deployment(tmp_path)
    steps = []

    class Process:
        def poll(self):
            return None

    class Bridge:
        statuses = 0
        lost = False

        def status(self):
            Bridge.statuses += 1
            if not steps:  # the timer is started on the fifth look
                period = 50_000_000 if Bridge.statuses >= 5 else 0
                return {"tick": 0, "tick_period_ns": period, "paused": True}
            return {"tick": steps[0], "tick_period_ns": 50_000_000, "paused": True, "sim_seconds": steps[0] / 20}

        def request(self, op, **fields):
            assert op == "step"
            steps.append(fields["ticks"])

        def wait_quiescent(self, timeout):
            pass

        def close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

    def start(simulation):
        simulation.sim = Process()
        simulation.started = runner.time.monotonic()
        return simulation

    monkeypatch.setattr(Simulation, "start", start)
    monkeypatch.setattr(Simulation, "connect", lambda simulation: Bridge())
    monkeypatch.setattr(Simulation, "stop", lambda simulation: 0)
    assert main(["run", str(tmp_path), "--stepped", "--duration", "5", "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert steps == [100] and summary["sim_seconds"] == 5.0
    # A tick source that never says fails with a message, after the wait
    steps.clear()
    Bridge.statuses = -10**9
    monkeypatch.setattr(runner, "TICK_SOURCE_WAIT", 0.1)
    assert main(["run", str(tmp_path), "--stepped", "--duration", "5"]) == 2
    assert "did not say how long a tick is within 0.1 s" in capsys.readouterr().err and steps == []


def test_command_takes_the_arguments_the_manifest_adds():
    command = gds_command("fprime-gds", DICTIONARY, 50000, LOGS, extra=["--framing-selection", "fprime"])
    assert command[-2:] == ["--framing-selection", "fprime"]
    assert command[command.index("--ip-port") + 1] == "50000"
    # With a GUI the arguments still come last
    assert gds_command("fprime-gds", DICTIONARY, 50000, LOGS, gui_port=8080, extra=["--x"])[-1] == "--x"
    assert gds_command("fprime-gds", DICTIONARY, 50000, LOGS) == gds_command("fprime-gds", DICTIONARY, 50000, LOGS, extra=[])


def test_a_termination_signal_is_an_interrupt_for_the_length_of_a_run():
    import os
    import signal

    from fprime_wsts.runner import terminate_as_interrupt

    before = (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGHUP))
    with terminate_as_interrupt():
        for number in (signal.SIGTERM, signal.SIGHUP):
            with pytest.raises(KeyboardInterrupt):
                os.kill(os.getpid(), number)
    assert (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGHUP)) == before


def test_a_hangup_that_was_ignored_stays_ignored():
    """`nohup fprime-wsts run ...` has to survive its terminal, as it does without this"""
    import signal

    from fprime_wsts.runner import terminate_as_interrupt

    original = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        with terminate_as_interrupt():
            assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
            assert signal.getsignal(signal.SIGTERM) is not signal.SIG_DFL
        assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
    finally:
        signal.signal(signal.SIGHUP, original)


def test_it_does_nothing_outside_the_main_thread():
    import threading

    from fprime_wsts.runner import terminate_as_interrupt

    result = []

    def body():
        with terminate_as_interrupt():
            result.append("ran")

    thread = threading.Thread(target=body)
    thread.start()
    thread.join()
    assert result == ["ran"]


OLD_MERGE = """#!/bin/sh
echo "usage: fprime-merge-dictionary [-h] [--name NAME] [--output OUTPUT] [--permissive] dictionary1 dictionary2"
[ "$1" = --help ] || exit 1
"""


@pytest.mark.parametrize("installed", ["old", "current"])
def test_elements_with_a_name_in_common_merge_whatever_the_installed_tool(tmp_path, monkeypatch, installed):
    """The merge tool of fprime-gds 4.3 cannot, and is not run"""
    from fprime_wsts import gds_dictionary_merge, runner

    tool = tmp_path / "bin" / "fprime-merge-dictionary"
    tool.parent.mkdir()
    tool.write_text(OLD_MERGE if installed == "old"
                    else f'#!/bin/sh\nexec "{sys.executable}" -I "{gds_dictionary_merge.__file__}" "$@"\n')
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tool.parent}:{os.environ['PATH']}")

    system = tmp_path / "S"
    for name, base in (("cdh", 0x1000), ("payload", 0x20001000)):
        binary = system / name / "build-artifacts" / "Linux" / name / "bin" / name
        binary.parent.mkdir(parents=True)
        binary.write_text("")
        binary.chmod(0o755)
        (system / name / "wsts-report.json").write_text(json.dumps({"time": {"mode": "realtime"}}))
        channels = [{"name": "CdhCore.cmdDisp.Dispatched", "id": base}, {"name": f"{name}.only", "id": base + 1}]
        dictionary = {"metadata": {"deploymentName": f"{name}.{name.capitalize()}", "projectVersion": "abc",
                                   "frameworkVersion": "v4.3.0", "dictionarySpecVersion": "1.0.0"},
                      **{section: [] for section in gds_dictionary_merge.ARRAY_SECTIONS},
                      "commands": [{"name": "CdhCore.cmdDisp.CMD_NO_OP", "opcode": base}],
                      "telemetryChannels": channels}
        path = binary.parent.parent / "dict" / f"{name}Dictionary.json"
        path.parent.mkdir()
        path.write_text(json.dumps(dictionary))
    (system / "wsts-system.json").write_text(json.dumps(
        {"system": "S", "ground": "cdh", "links": [],
         "elements": [{"name": name, "directory": name, "bridge": "none"} for name in ("cdh", "payload")]}))

    merged = json.loads(runner.SystemSimulation(system).merge_dictionaries().read_text())
    assert merged["metadata"]["deploymentName"] == "S"
    assert {c["name"]: c["opcode"] for c in merged["commands"]} == {
        "Cdh.CdhCore.cmdDisp.CMD_NO_OP": 0x1000, "Payload.CdhCore.cmdDisp.CMD_NO_OP": 0x20001000}
    assert {c["name"] for c in merged["telemetryChannels"]} == {
        "Cdh.CdhCore.cmdDisp.Dispatched", "Payload.CdhCore.cmdDisp.Dispatched", "cdh.only", "payload.only"}


def test_merge_options_of_the_system_reach_the_merge_and_soften_the_version_check(tmp_path, monkeypatch):
    from fprime_wsts import runner

    system = tmp_path / "S"
    for name, version in (("cdh", "abc"), ("payload", "abc-dirty")):
        binary = system / name / "build-artifacts" / "Linux" / name / "bin" / name
        binary.parent.mkdir(parents=True)
        binary.write_text("")
        binary.chmod(0o755)
        (system / name / "wsts-report.json").write_text(json.dumps({"time": {"mode": "realtime"}}))
        dictionary = binary.parent.parent / "dict" / f"{name}Dictionary.json"
        dictionary.parent.mkdir()
        dictionary.write_text(json.dumps({"metadata": {"projectVersion": version, "frameworkVersion": "v4.4.2"}}))
    description = {"system": "S", "ground": "cdh", "links": [],
                   "elements": [{"name": "cdh", "directory": "cdh", "bridge": "none"},
                                {"name": "payload", "directory": "payload", "bridge": "none"}]}
    merged = []
    monkeypatch.setattr(runner.shutil, "which", lambda name: "/bin/fprime-merge-dictionary")

    def run(command, **kwargs):
        if command[1:] == ["--help"]:
            return subprocess.CompletedProcess(command, 0, stdout="--permissive --namespace-all")
        merged.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(runner.subprocess, "run", run)

    (system / "wsts-system.json").write_text(json.dumps(description))
    with pytest.raises(WstsError, match="different states of the checkout"):
        runner.SystemSimulation(system).merge_dictionaries()
    assert merged == []

    options = ["--permissive", "--prefer-primary", "--namespace-all"]
    (system / "wsts-system.json").write_text(json.dumps({**description, "merge": options}))
    runner.SystemSimulation(system).merge_dictionaries()
    (command,) = merged
    assert command[:3] == ["/bin/fprime-merge-dictionary", "--name", "S"]
    assert command[command.index("--output") + 2:command.index("--output") + 5] == options
    assert [Path(path).name for path in command[-2:]] == ["cdhDictionary.json", "payloadDictionary.json"]


# ----------------------------------------------------------------------
# A system that mixes F Prime releases
# ----------------------------------------------------------------------


def alias(name, integer, annotation="", target=None):
    return {"kind": "alias", "qualifiedName": name, "type": {"name": target or integer, "kind": "integer"},
            "underlyingType": {"name": integer, "kind": "integer", "size": int(integer[1:]), "signed": False},
            "annotation": annotation}


def enumeration(name, *constants, annotation=""):
    return {"kind": "enum", "qualifiedName": name, "representationType": {"name": "U8", "kind": "integer"},
            "enumeratedConstants": [{"name": n, "value": v, "annotation": annotation} for n, v in constants],
            "default": f"{name}.{constants[0][0]}"}


def test_definitions_of_two_releases_have_one_wording_when_values_decode_the_same():
    from fprime_wsts.runner import common_definition

    old = enumeration("Fw.CmdResponse", ("OK", 0), ("BUSY", 5))
    new = enumeration("Fw.CmdResponse", ("OK", 0), ("BUSY", 5), ("CLEARED", 6), annotation="reworded")
    assert common_definition(old, new) is new and common_definition(new, old) is new
    assert common_definition(old, enumeration("Fw.CmdResponse", ("OK", 0), ("BUSY", 4))) is None
    assert common_definition(old, enumeration("Fw.CmdResponse", ("OK", 0), ("OTHER", 5))) is None
    first = alias("FwSizeStoreType", "U64", "v4.4's", target="FwSizeType")
    assert common_definition(first, alias("FwSizeStoreType", "U64")) is first
    assert common_definition(first, alias("FwSizeStoreType", "U16")) is None
    constant = {"kind": "constant", "qualifiedName": "ComCfg.X", "type": {"name": "U64"}, "value": 1024}
    assert common_definition(constant, {**constant, "annotation": "why"}) is constant
    assert common_definition(constant, {**constant, "value": 1023}) is None


@pytest.mark.parametrize("same_sizes", [True, False])
def test_a_system_of_two_releases_merges_when_its_computers_agree(tmp_path, monkeypatch, same_sizes):
    from fprime_wsts import gds_dictionary_merge, runner

    monkeypatch.setattr(runner, "merge_command", lambda: [sys.executable, "-I", gds_dictionary_merge.__file__])
    system = tmp_path / "S"
    definitions = {
        "cdh": ("v4.4.2", [alias("FwSizeStoreType", "U64", "new"), enumeration("Fw.CmdResponse", ("OK", 0), ("CLEARED", 6))]),
        "payload": ("v4.3.0", [alias("FwSizeStoreType", "U64" if same_sizes else "U16", "old"),
                               enumeration("Fw.CmdResponse", ("OK", 0))])}
    for name, (release, types) in definitions.items():
        binary = system / name / "build-artifacts" / "Linux" / name / "bin" / name
        binary.parent.mkdir(parents=True)
        binary.write_text("")
        binary.chmod(0o755)
        (system / name / "wsts-report.json").write_text(json.dumps({"time": {"mode": "realtime"}}))
        path = binary.parent.parent / "dict" / f"{name}Dictionary.json"
        path.parent.mkdir()
        path.write_text(json.dumps({
            "metadata": {"deploymentName": f"{name}.{name.capitalize()}", "projectVersion": "abc",
                         "frameworkVersion": release, "dictionarySpecVersion": "1.0.0"},
            **{section: [] for section in gds_dictionary_merge.ARRAY_SECTIONS}, "typeDefinitions": types}))
    description = {"system": "S", "ground": "cdh",
                   "links": [{"name": "hub", "kind": "bytestream", "a": {"element": "cdh"}, "b": {"element": "payload"}}],
                   "elements": [{"name": name, "directory": name, "bridge": "none"} for name in definitions]}
    (system / "wsts-system.json").write_text(json.dumps(description))
    with pytest.raises(WstsError, match=r"merge: \[--permissive\]"):
        runner.SystemSimulation(system).merge_dictionaries()

    warnings = runner.wire_mismatch(runner.built_dictionaries(system, description), description["links"])
    (system / "wsts-system.json").write_text(json.dumps({**description, "merge": ["--permissive"]}))
    if same_sizes:
        assert warnings == []
        merged = json.loads(runner.SystemSimulation(system).merge_dictionaries().read_text())
        response = next(t for t in merged["typeDefinitions"] if t["qualifiedName"] == "Fw.CmdResponse")
        assert [c["name"] for c in response["enumeratedConstants"]] == ["OK", "CLEARED"]
        return
    (warning,) = warnings
    assert "FwSizeStoreType is U64 in cdh and U16 in payload" in warning
    gpio = [{**description["links"][0], "kind": "gpio"}]
    assert runner.wire_mismatch(runner.built_dictionaries(system, description), gpio) == []
    with pytest.raises(WstsError, match="FwSizeStoreType' has inconsistent definitions"):
        runner.SystemSimulation(system).merge_dictionaries()
