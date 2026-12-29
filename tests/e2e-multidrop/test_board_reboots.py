"""Reboots on a bus (docs/user-guide/reboots.md): a board, or the host, leaves the shared line and
comes back, and the others go on.
Whole runs in lockstep are started here; the session's system is rebooted from the GDS, before
test_bus.py, whose last test stops nodeC."""

import time
from pathlib import Path

import pytest

from conftest import BOARDS, T, frame

from fprime_wsts.runner import SystemSimulation


def rebooted_run(request, directory, element):
    names = ("host", *BOARDS)
    system = SystemSimulation(Path(request.config.getoption("--wsts-system")), auto_ports=True, stepped=True,
                              log_dir=directory / "logs", records={n: str(directory / f"{n}.jsonl") for n in names})
    system.start()
    try:
        with system.connect() as client:
            def ask():
                """Every board is asked at once: their answers collide on the line"""
                for board, address in BOARDS.items():
                    if board not in client.down():
                        client[board].inject_bytes("busUart", frame(address, 7, reply=False))
                client.step(seconds=0.4)

            client.step(seconds=1)
            ask()
            for _ in range(2):
                client.reboot(element)
                client.step(seconds=0.5)
                assert client.down() == [element]
                ask()
                client.step(seconds=1.1)
                ask()
            status = client.status()
            assert status[element]["boot"] == 3 and client.links_up()
            assert not any(entry.get("stuck") for entry in status.values())
    finally:
        codes = system.stop()
    assert set(codes.values()) == {0}
    return {path.name: path.read_bytes() for path in directory.glob("*.jsonl")}


@pytest.mark.parametrize("element", ["host", "nodeB"])
def test_a_run_with_reboots_on_the_bus_repeats_to_the_byte(request, tmp_path, element):
    first = rebooted_run(request, tmp_path / "first", element)
    assert len(first) == 1 + len(BOARDS) + 2, "one more recording per reboot"
    assert rebooted_run(request, tmp_path / "second", element) == first


def test_a_board_is_rebooted_from_the_gds_and_answers_again(gds, wsts_system):
    before = wsts_system["nodeB"].status()["boot"]
    gds.send_and_assert_command("Host.wstsNodeB.SIM_REBOOT", ["POWER_CYCLE"], timeout=T)
    deadline = time.monotonic() + 3 * T
    while "nodeB" in wsts_system.down() or wsts_system.status()["nodeB"].get("boot", before) == before:
        assert time.monotonic() < deadline, "nodeB did not boot again"
        time.sleep(0.1)
    gds.clear_histories()
    gds.send_and_assert_command("Host.busMaster.PING", [2], timeout=T)
    gds.assert_event("Host.busMaster.ReplyReceived", args=[2, None], timeout=T)
