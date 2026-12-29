"""pytest fixtures for tests that drive a running simulation.

Enable with `-p fprime_wsts.pytest_plugin`. With `--wsts-deployment <dir>` the plugin starts
the simulation (and a headless GDS when `--wsts-gds` is given) for the test session;
without it, tests attach to a simulation that is already running.

For a system of several elements give `--wsts-system <dir>` instead and use the
`wsts_system` fixture: the GDS then runs on the ground element with the merged dictionary.

`@pytest.mark.wsts_requires("sensorUartDriver", ...)` skips a test when `generate` left out
what depends on one of the names (the flight branch lacks it), or something by that name
(a simulator, a model, a link): see `skipped` in the report.
"""

import json

from pathlib import Path

import pytest

from .bridge import WstsBridge, WstsSystem
from .runner import Simulation, SystemSimulation, parse_env


def pytest_addoption(parser):
    group = parser.getgroup("fprime-wsts")
    group.addoption("--wsts-deployment", help="generated simulation deployment directory to start for the session")
    group.addoption("--wsts-gds", action="store_true", help="also start a headless fprime-gds")
    group.addoption("--wsts-bridge", help="bridge address (default: taken from the deployment, else tcp:50100)")
    group.addoption("--wsts-system", help="generated system directory to start for the session (several elements)")
    group.addoption("--wsts-auto-ports", action="store_true",
                    help="start the simulation and its GDS on free ports, so that several test sessions fit on one machine")
    group.addoption("--wsts-stepped", action="store_true",
                    help="run the deployment in stepped time: a tick is taken when flight software has finished "
                         "the last one. A system (--wsts-system) runs in lockstep, held at its start until a test "
                         "steps it (wsts_system.step)")
    group.addoption("--wsts-env", action="append", metavar="NAME=VALUE",
                    help="environment variable for the simulated deployment (repeatable), as for `fprime-wsts run --env`")


def pytest_configure(config):
    """With --wsts-auto-ports the GDS started here and fprime-gds's test API (its
    `fprime_test_api` fixture, which reads these options) meet on sockets of this session"""
    config.addinivalue_line(
        "markers", "wsts_requires(*names): skip the test when the simulation left out what depends on one of these "
                   "flight names, or something by that name (fprime-wsts generate: 'skipped' in the report)")
    _check_toolkit(config)
    config._wsts_zmq = None
    if config.getoption("--wsts-auto-ports") and config.getoption("--wsts-gds"):
        import tempfile

        directory = tempfile.mkdtemp(prefix="wsts-gds-")
        config._wsts_zmq = [f"ipc://{directory}/in", f"ipc://{directory}/out"]
        for namespace in (config.option, getattr(config, "known_args_namespace", None)):
            if namespace is not None and getattr(namespace, "zmq_transport", None) in (None, _default_zmq()):
                namespace.zmq_transport = list(config._wsts_zmq)


def _default_zmq():
    """The sockets fprime-gds's test API has when none are given. fprime-gds 4.3 gives pytest this
    default for its option, so that it reads as if it was given; 4.4 leaves the option empty"""
    from fprime_gds.executables.cli import StandardPipelineParser

    for flags, specifiers in StandardPipelineParser().get_arguments().items():
        if "--zmq-transport" in flags:
            return specifiers.get("default")
    return None


def _check_toolkit(config):
    """The plugin runs in this session's Python: unlike the command line, it cannot hand a
    simulation project that pins another toolkit (lib/fprime-wsts) to that one"""
    from .fpp import WstsError
    from .toolkit import foreign

    for option in ("--wsts-deployment", "--wsts-system"):
        directory = config.getoption(option)
        if not directory:
            continue
        try:
            toolkit = foreign(Path(directory))
        except WstsError as error:
            raise pytest.UsageError(str(error))
        if toolkit is not None:
            config.issue_config_time_warning(pytest.PytestConfigWarning(
                f"{directory} is built with the toolkit its project pins, {toolkit}, and these tests run the "
                f"fprime_wsts package of another checkout: install the pinned one in this environment "
                f"(pip install -e {toolkit / 'python'})"), stacklevel=2)


def pytest_unconfigure(config):
    import shutil

    for url in getattr(config, "_wsts_zmq", None) or []:
        shutil.rmtree(Path(url[len("ipc://"):]).parent, ignore_errors=True)


def skipped_entries(directory: Path) -> list:
    """What `generate` left out of a generated deployment or system: the `skipped` entries of each
    report (with `element` for a system) and the links a system left out (`key: links`)"""
    directory = Path(directory)
    report = directory / "wsts-report.json"
    if report.is_file():
        return list(json.loads(report.read_text()).get("skipped", []))
    description = directory / "wsts-system.json"
    if not description.is_file():
        return []
    system = json.loads(description.read_text())
    found = [{"key": "links", "name": link["name"], "missing": link["missing"], "element": None}
             for link in system.get("skipped_links", [])]
    for element in system.get("elements", []):
        report = directory / element["directory"] / "wsts-report.json"
        if report.is_file():
            found += [{**entry, "element": element["name"]}
                      for entry in json.loads(report.read_text()).get("skipped", [])]
    return found


def skipped_for(names, entries: list) -> list:
    """The entries that a test needing `names` cannot do without: one whose missing flight name
    is among them, or one named by them"""
    def short(name: str) -> str:
        return str(name).rsplit(".", 1)[-1]

    wanted = {str(name) for name in names} | {short(name) for name in names}
    return [entry for entry in entries
            if {str(entry.get("missing")), short(entry.get("missing", "")), str(entry.get("name"))} & wanted]


def _session_directory(config) -> Path:
    directory = config.getoption("--wsts-deployment") or config.getoption("--wsts-system")
    return Path(directory) if directory else None


def pytest_runtest_setup(item):
    marker = item.get_closest_marker("wsts_requires")
    if marker is None:
        return
    directory = _session_directory(item.config)
    if directory is None:
        return  # attached to a simulation started elsewhere: nothing to read
    hits = skipped_for(marker.args, skipped_entries(directory))
    if hits:
        hit = hits[0]
        pytest.skip(f"the simulation left out {hit['key']} '{hit['name']}': {hit['missing']} is not in the flight "
                    "topology")


@pytest.fixture(scope="session")
def wsts_skipped(request) -> list:
    """What `generate` left out of the simulation under test because the flight topology lacks a
    name it depends on (empty when nothing was, or when no directory is given)"""
    directory = _session_directory(request.config)
    return skipped_entries(directory) if directory else []


@pytest.fixture(scope="session")
def wsts_simulation(request):
    """The running simulation, or None when attaching to one started elsewhere"""
    directory = request.config.getoption("--wsts-deployment")
    if not directory:
        yield None
        return
    simulation = Simulation(Path(directory), gds=request.config.getoption("--wsts-gds"),
                            bridge=request.config.getoption("--wsts-bridge"),
                            env=parse_env(request.config.getoption("--wsts-env")).get(None, {}),
                            auto_ports=request.config.getoption("--wsts-auto-ports"),
                            zmq_transport=request.config._wsts_zmq,
                            stepped=True if request.config.getoption("--wsts-stepped") else None)
    simulation.start()
    yield simulation
    simulation.stop()


@pytest.fixture
def wsts(request, wsts_simulation):
    """Bridge client. Faults are cleared and the simulation resumed after each test."""
    address = request.config.getoption("--wsts-bridge") or (wsts_simulation.bridge if wsts_simulation else "tcp:50100")
    bridge = WstsBridge(address)
    bridge.subscribe()
    yield bridge
    try:
        if bridge.lost:
            bridge.reconnect()  # the deployment rebooted at the end of the test
        bridge.fault_clear("*")
        bridge.resume()
    finally:
        bridge.close()


@pytest.fixture(scope="session")
def wsts_system_simulation(request):
    """The running system named by --wsts-system"""
    directory = request.config.getoption("--wsts-system")
    if not directory:
        raise pytest.UsageError("this test needs --wsts-system <generated system directory>")
    system = SystemSimulation(Path(directory), gds=request.config.getoption("--wsts-gds"),
                              env=request.config.getoption("--wsts-env"),
                              auto_ports=request.config.getoption("--wsts-auto-ports"),
                              zmq_transport=request.config._wsts_zmq,
                              stepped=True if request.config.getoption("--wsts-stepped") else None)
    system.start()
    yield system
    system.stop()


@pytest.fixture
def wsts_system(wsts_system_simulation):
    """Client for every element of the system. Faults are cleared and all elements resumed
    after each test."""
    system = WstsSystem(wsts_system_simulation.description)
    system.subscribe()
    yield system
    try:
        system.fault_clear("*")
        system.resume()
    finally:
        system.close()


@pytest.fixture
def wsts_restore(tmp_path_factory):
    """Start runs from snapshots (docs/snapshots.md):

        with wsts_restore("after-boot") as sim:   # a snapshot's path, or a snapshots.Snapshot
            sim.fault_set("i2cBus", "error", arg=3)
            sim.step(200)

    Each run is restored before the block starts (its journal replayed and checked: a run that
    differs raises snapshots.RestoreMismatch), held paused at the snapshot's tick, on free ports
    and with logs of its own, and stopped when the block ends. `sim` is a WstsBridge, or a
    WstsSystem for a snapshot of a system, with `log_dir`, the run's log directory, from which
    it can be snapshotted again. Several can run at once: branches of one snapshot.

    Plants (docs/dynamics.md) are re-driven along their traces during the restore, and the
    client's conductor goes on coupling them from there. A deployment with plants is a
    WstsSystem of one element, named "deployment", stepped with step(seconds=...)."""
    from contextlib import contextmanager

    from . import snapshots

    @contextmanager
    def restore(snapshot, env=None):
        snap = snapshot if isinstance(snapshot, snapshots.Snapshot) else snapshots.load(snapshot)
        log_dir = tmp_path_factory.mktemp("restored")
        if snap.is_system:
            from .lockstep import Conductor

            system = SystemSimulation(snap.directory, log_dir=log_dir, env=env, auto_ports=True, restore=snap)
            system.start()
            try:
                # Restored by the client's own conductor, which goes on with the re-driven plants
                client = WstsSystem(system.description)
                client.log_dir = system.log_dir  # where to snapshot it from again
                try:
                    conductor = client.conductor()
                    conductor.wait_ready(20.0, alive=lambda: not system.exited())
                    system.complete_restore(conductor, keep_going=lambda: not system.exited())
                    yield client
                finally:
                    client.close()
            finally:
                system.stop()
            return
        simulation = Simulation(snap.directory, log_dir=log_dir, env={**snap.meta.get("env", {}), **(env or {})},
                                auto_ports=True, restore=snap)
        plants = simulation.report.get("dynamics") or []
        if snap.meta.get("conducted") and plants:
            from .runner import deployment_description, restore_deployment

            simulation.extra_env["WSTS_LOCKSTEP"] = "1"
            simulation.conducted = True
            simulation.start()
            try:
                client = WstsSystem(deployment_description(simulation, plants))
                client.log_dir = simulation.log_dir
                try:
                    conductor = client.conductor()
                    conductor.wait_ready(20.0, alive=lambda: simulation.sim.poll() is None)
                    restore_deployment(simulation, conductor, keep_going=lambda: simulation.sim.poll() is None)
                    yield client
                finally:
                    client.close()
            finally:
                simulation.stop()
            return
        simulation.start()
        try:
            with WstsBridge(simulation.bridge) as client:
                client.log_dir = simulation.log_dir  # where to snapshot it from again
                yield client
        finally:
            simulation.stop()

    return restore
