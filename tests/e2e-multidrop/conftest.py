"""End-to-end tests of a bus link: the multi-drop example, a host and three boards on one
shared serial line (examples/multidrop-sim).

    fprime-wsts generate examples/multidrop-sim/wsts-system.yaml
    fprime-wsts build examples/multidrop-sim/wsts/MultiDrop
    D=examples/multidrop-sim/wsts/MultiDrop
    pytest tests/e2e-multidrop -p fprime_wsts.pytest_plugin --wsts-system $D --wsts-gds \\
        --dictionary $D/wsts-logs/MultiDropDictionary.json

The boards are nodeA, nodeB and nodeC, at addresses 1, 2 and 3. The GDS is on the host; the
boards have no ground link and their dictionaries are left out of the GDS's (gds: false).

With --wsts-stepped the same tests run in lockstep. A system in lockstep stands still until it
is stepped, and these tests wait for flight software without stepping it, so `conducted` steps
it in the background for as long as a test with the GDS runs.
"""

import json
import threading
import time

import pytest

from fprime_wsts.bridge import WstsSystem

T = 10  # seconds allowed for an event or channel to arrive
BOARDS = {"nodeA": 1, "nodeB": 2, "nodeC": 3}


class Conducted:
    """Steps the system in lockstep from a thread of its own, at the pace of real time: the GDS
    could not follow a run as fast as the host computes. Goes on while an element is paused, as
    `WstsSystem.step` does."""

    def __init__(self, description: dict):
        self.description = description
        self.error = None
        self._quit = threading.Event()
        self._thread = None

    def start(self):
        self._quit.clear()
        self._thread = threading.Thread(target=self._run, name="conductor", daemon=True)
        self._thread.start()

    def _run(self):
        try:
            with WstsSystem(self.description) as system:
                simulated, wall = system.time(), time.monotonic()
                while not self._quit.is_set():
                    ahead = (system.step(instants=1) - simulated) - (time.monotonic() - wall)
                    self._quit.wait(max(0.0, ahead))
        except Exception as error:  # raised in the test's thread, by stop()
            self.error = error

    def stop(self):
        if self._thread is not None:
            self._quit.set()
            self._thread.join()
            self._thread = None
        if self.error is not None:
            error, self.error = self.error, None
            raise error

    def leave_out(self, element: str):
        """Step the others only, from here: a conductor cannot step an element that is gone.
        Call it with the system stopped."""
        self.description = {
            **self.description,
            "elements": [e for e in self.description["elements"] if e["name"] != element],
            "links": [link for link in self.description["links"]
                      if element not in (link["a"]["element"], link["b"]["element"])],
        }


@pytest.fixture(scope="session")
def stepped(request) -> bool:
    return request.config.getoption("--wsts-stepped")


@pytest.fixture
def conducted(stepped, wsts_system_simulation):
    """The system's time runs during a test that uses the GDS: by itself in real time (None), and stepped in
    the background in lockstep"""
    if not stepped:
        yield None
        return
    conducted = Conducted(wsts_system_simulation.description)
    conducted.start()
    yield conducted
    conducted.stop()


@pytest.fixture
def gds(wsts_system_simulation, conducted, fprime_test_api):
    fprime_test_api.clear_histories()
    return fprime_test_api


@pytest.fixture(scope="session")
def dictionary(request, wsts_system_simulation):
    """The dictionary the GDS uses, as JSON. Starting the system writes it."""
    with open(request.config.getoption("--dictionary")) as file:
        return json.load(file)


def frame(address: int, sequence: int, reply: bool) -> bytes:
    """A frame on the line (examples/multidrop/Components/Frame/Frame.hpp)"""
    header = (address & 0x1F) | (0x80 if reply else 0)
    return bytes([0xA5, header, sequence, header ^ sequence ^ 0x5A])


def counter_moved(gds, name: str) -> int:
    """A busMaster counter was written since the last clear_histories() (F Prime downlinks a
    channel when it changes): its value"""
    return gds.assert_telemetry(f"Host.busMaster.{name}", timeout=T).get_val()
