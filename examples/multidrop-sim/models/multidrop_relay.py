"""A multi-drop line as a Python run model: the interim way, before links of kind `bus`.

This is Option A of the multi-drop design, kept as a reference for simulation projects pinned
to a toolkit without `kind: bus` links. With a toolkit that has them, use the link
(wsts-system.yaml in this directory) and delete the model: a link is faulted by name, counted
by `links_up()`, waited for by `fprime-wsts run`, held to the tick in lockstep and costs no
extra hop.

Listed under `run.models` of the host's manifest (not this example's, which uses the link),
with the boards' bridges in the host's environment:

    run:
      models: [models/multidrop_relay.py]
      env:
        MULTIDROP_ENDPOINT: busUart
        MULTIDROP_BOARDS: "nodeA=tcp:50101/busUart,nodeB=tcp:50102/busUart"

and with no link at the host's or the boards' UART endpoints (each element generated on its
own, or in a system without the bus link).

- What the host sends on its endpoint is injected on every connected board's endpoint.
- What a board sends is injected on the host's endpoint. Boards do not hear one another.
- A board connects when its bridge answers: boards may start after the host. Until then, and
  if it never does, it is silent, and the host sees its timeouts.

Not modelled, as with the link: baud rate, drive enable, collisions. Bytes from several boards
reach the host in the order this process sees them, which can differ from run to run, so this
model is for real time only, not for lockstep or exact replay.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

RETRY_SECONDS = 0.5


def parse_boards(text: str) -> Dict[str, Tuple[str, str]]:
    """"nodeA=tcp:50101/busUart,..." as {board: (bridge address, endpoint)}"""
    boards: Dict[str, Tuple[str, str]] = {}
    for item in filter(None, (part.strip() for part in text.split(","))):
        name, _, rest = item.partition("=")
        address, _, endpoint = rest.rpartition("/")
        if not name or not address or not endpoint:
            raise ValueError(f"MULTIDROP_BOARDS: '{item}' is not <board>=<bridge address>/<endpoint>")
        boards[name] = (address, endpoint)
    return boards


class Relay:
    """Carries bytes between the host's endpoint and each board's.

    `host` is the host's bridge (the `sim` of serve); `boards` maps each board to a function that
    connects to its bridge (raising while it is not there) and the board's endpoint."""

    def __init__(self, host, host_endpoint: str, boards: Dict[str, Tuple[Callable[[], object], str]],
                 retry: float = RETRY_SECONDS):
        self.host = host
        self.host_endpoint = host_endpoint
        self._boards = boards
        self._retry = retry
        self._lock = threading.Lock()
        self.connected: Dict[str, Tuple[object, str]] = {}
        self._stop = threading.Event()
        self._threads: List[threading.Thread] = []

    def start(self) -> None:
        self.host.serve_bytestream(self.host_endpoint, self._from_host)
        for name in self._boards:
            thread = threading.Thread(target=self._connect, args=(name,), name=f"multidrop-{name}", daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        self._stop.set()

    def wait_connected(self, count: int, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if len(self.connected) >= count:
                    return True
            time.sleep(0.01)
        return False

    def _connect(self, name: str) -> None:
        connect, endpoint = self._boards[name]
        while not self._stop.is_set():
            try:
                bridge = connect()
            except Exception:  # not there yet: a silent board
                self._stop.wait(self._retry)
                continue
            bridge.serve_bytestream(endpoint, lambda data, name=name: self._from_board(name, data))
            with self._lock:
                self.connected[name] = (bridge, endpoint)
            return

    def _from_host(self, data: bytes) -> Optional[bytes]:
        # Every board on the line hears it; each filters by address itself
        with self._lock:
            boards = list(self.connected.items())
        for name, (bridge, endpoint) in boards:
            try:
                bridge.inject_bytes(endpoint, data)
            except Exception:
                with self._lock:  # the board went away: silent from now on
                    self.connected.pop(name, None)
        return None

    def _from_board(self, name: str, data: bytes) -> Optional[bytes]:
        self.host.inject_bytes(self.host_endpoint, data)
        return None


def serve(sim):
    from fprime_wsts.bridge import WstsBridge

    endpoint = os.environ.get("MULTIDROP_ENDPOINT", "busUart")
    boards = {name: ((lambda address=address: WstsBridge(address, connect_timeout=1.0)), board_endpoint)
              for name, (address, board_endpoint) in parse_boards(os.environ.get("MULTIDROP_BOARDS", "")).items()}
    Relay(sim, endpoint, boards).start()
