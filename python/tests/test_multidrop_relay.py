"""The multi-drop example's Python relay (examples/multidrop-sim/models/multidrop_relay.py), the
interim way to simulate a shared line before links of kind bus, against stand-in bridges"""

import importlib.util
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[2] / "examples" / "multidrop-sim" / "models" / "multidrop_relay.py"
spec = importlib.util.spec_from_file_location("multidrop_relay", PATH)
relay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(relay)


class Bridge:
    """What the relay uses of a WstsBridge: serve_bytestream and inject_bytes"""

    def __init__(self):
        self.handlers = {}
        self.injected = []

    def serve_bytestream(self, endpoint, handler):
        self.handlers[endpoint] = handler

    def inject_bytes(self, endpoint, data):
        self.injected.append((endpoint, bytes(data)))

    def send(self, endpoint, data):
        """Flight software sends on an endpoint"""
        return self.handlers[endpoint](data)


def test_the_host_reaches_every_board_and_each_board_the_host():
    host, boards = Bridge(), {name: Bridge() for name in ("A", "B", "C")}
    line = relay.Relay(host, "busUart", {name: ((lambda b=b: b), "uart") for name, b in boards.items()})
    line.start()
    assert line.wait_connected(3)
    assert host.send("busUart", b"\xa5\x02\x01\x59") is None
    assert all(b.injected == [("uart", b"\xa5\x02\x01\x59")] for b in boards.values())
    boards["B"].send("uart", b"reply")
    assert host.injected == [("busUart", b"reply")]
    assert boards["A"].injected == boards["C"].injected == [("uart", b"\xa5\x02\x01\x59")], "boards do not hear boards"


def test_a_board_that_is_not_there_is_silent_until_it_comes():
    host, present, late = Bridge(), Bridge(), Bridge()
    tries = {"count": 0}

    def connect_late():
        tries["count"] += 1
        if tries["count"] < 3:
            raise ConnectionRefusedError
        return late

    line = relay.Relay(host, "busUart", {"A": ((lambda: present), "uart"), "B": (connect_late, "uart")}, retry=0.01)
    line.start()
    assert line.wait_connected(1)
    host.send("busUart", b"first")
    assert line.wait_connected(2)
    host.send("busUart", b"second")
    assert present.injected == [("uart", b"first"), ("uart", b"second")]
    assert late.injected[-1] == ("uart", b"second")
    line.stop()


def test_board_list():
    assert relay.parse_boards("nodeA=tcp:50101/busUart, nodeB=unix:/tmp/b.sock/uart") == {
        "nodeA": ("tcp:50101", "busUart"), "nodeB": ("unix:/tmp/b.sock", "uart")}
    with pytest.raises(ValueError, match="<board>=<bridge address>/<endpoint>"):
        relay.parse_boards("nodeA=tcp:50101")
