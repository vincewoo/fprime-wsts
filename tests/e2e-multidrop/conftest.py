"""End-to-end tests of a bus link: the multi-drop example, a host and three boards on one
shared serial line (examples/multidrop-sim).

    fprime-wsts generate examples/multidrop-sim/wsts-system.yaml
    fprime-wsts build examples/multidrop-sim/wsts/MultiDrop
    D=examples/multidrop-sim/wsts/MultiDrop
    pytest tests/e2e-multidrop -p fprime_wsts.pytest_plugin --wsts-system $D --wsts-gds \\
        --dictionary $D/wsts-logs/MultiDropDictionary.json

The boards are nodeA, nodeB and nodeC, at addresses 1, 2 and 3. The GDS is on the host; the
boards have no ground link and their dictionaries are left out of the GDS's (gds: false).
"""

import json

import pytest

T = 10  # seconds allowed for an event or channel to arrive
BOARDS = {"nodeA": 1, "nodeB": 2, "nodeC": 3}


@pytest.fixture
def gds(wsts_system_simulation, fprime_test_api):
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
