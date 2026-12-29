"""A bus link (kind: bus): what the host sends reaches every board, what a board sends reaches
the host, an absent or cut-off board is silent, and the host's flight code times out on it"""

import time

from conftest import BOARDS, T, counter_moved, frame


def traffic(system, element):
    """(bytes delivered to flight software, bytes flight software sent) on a board's UART"""
    stats = system[element].bus_stats()["busUart"]
    return stats["bytes_to_flight"], stats["bytes_to_device"]


def ping(gds, address):
    gds.send_and_assert_command("Host.busMaster.PING", [address], timeout=T)


def test_the_bus_is_up(wsts_system):
    assert wsts_system.links_up()
    status = wsts_system.status()
    assert status["host"]["links"] == 3 and status["host"]["links_up"] == 3, "a branch per board"
    for board in BOARDS:
        assert status[board]["links"] == 1 and status[board]["links_up"] == 1
    assert sorted(wsts_system.links) == ["pwrbus.nodeA", "pwrbus.nodeB", "pwrbus.nodeC"]


def test_only_the_addressed_board_answers(gds, wsts_system):
    before = {board: traffic(wsts_system, board) for board in BOARDS}
    ping(gds, 2)
    gds.assert_event("Host.busMaster.ReplyReceived", args=[2, None], timeout=T)
    assert counter_moved(gds, "Replies") >= 1
    after = {board: traffic(wsts_system, board) for board in BOARDS}
    for board in BOARDS:
        assert after[board][0] - before[board][0] == 4, f"{board} heard the request"
    assert after["nodeB"][1] - before["nodeB"][1] == 4, "board 2 answered"
    assert after["nodeA"][1] == before["nodeA"][1] and after["nodeC"][1] == before["nodeC"][1], \
        "the others dropped it"
    # The host's own link counts: one message out on each branch, one back on board B's
    host = wsts_system["host"].status()["link_traffic"]
    assert host["pwrbus.nodeB"]["received"] >= 1


def test_every_board_answers_its_own_address(gds):
    for board, address in BOARDS.items():
        gds.clear_histories()
        ping(gds, address)
        gds.assert_event("Host.busMaster.ReplyReceived", args=[address, None], timeout=T)


def test_an_address_nobody_has_times_out(gds, wsts_system):
    before = {board: traffic(wsts_system, board)[1] for board in BOARDS}
    ping(gds, 9)
    gds.assert_event("Host.busMaster.ReplyTimeout", args=[9, None], timeout=T)
    assert counter_moved(gds, "Timeouts") >= 1
    assert {board: traffic(wsts_system, board)[1] for board in BOARDS} == before, "no board answered"


def test_a_frame_the_host_does_not_wait_for_is_dropped(gds, wsts_system):
    # A reply from board 7, which nobody asked: as if a board had sent it on the line
    wsts_system["host"].inject_bytes("busUart", frame(7, 1, reply=True))
    gds.assert_event("Host.busMaster.FrameDropped", args=[7, True, 1], timeout=T)
    assert counter_moved(gds, "Dropped") >= 1


def test_noise_before_a_request_does_not_cost_the_reply(gds, wsts_system):
    # As garbled frames leave it now and then: a byte that starts a frame, and nothing after it
    wsts_system["host"].inject_bytes("busUart", bytes([0xA5]))
    ping(gds, 1)
    gds.assert_event("Host.busMaster.ReplyReceived", args=[1, None], timeout=T)


def test_a_board_cut_off_by_a_fault_is_silent_and_the_others_answer(gds, wsts_system):
    wsts_system.fault_set("pwrbus.nodeB", "drop")
    ping(gds, 2)
    gds.assert_event("Host.busMaster.ReplyTimeout", args=[2, None], timeout=T)
    for address in (1, 3):
        gds.clear_histories()
        ping(gds, address)
        gds.assert_event("Host.busMaster.ReplyReceived", args=[address, None], timeout=T)
    wsts_system.fault_clear("pwrbus.nodeB")
    gds.clear_histories()
    ping(gds, 2)
    gds.assert_event("Host.busMaster.ReplyReceived", args=[2, None], timeout=T)


def test_a_reply_that_takes_too_long_on_the_line_is_too_late(gds, wsts_system):
    # At 10 baud a frame of 40 bits is four seconds on the line: longer than the host waits
    wsts_system.set_link_timing("pwrbus.nodeB", baud=10)
    try:
        ping(gds, 2)
        gds.assert_event("Host.busMaster.ReplyTimeout", args=[2, None], timeout=T)
        assert wsts_system["nodeB"].model_get("link.pwrbus.nodeB", "baud") == "10"
        assert wsts_system["nodeB"].status()["link_traffic"]["pwrbus.nodeB"]["queue_us"] > 0
        gds.assert_event("Host.busMaster.FrameDropped", args=[2, True, None], timeout=T)
    finally:
        wsts_system.set_link_timing("pwrbus.nodeB", baud=115200)
    gds.clear_histories()
    ping(gds, 2)
    gds.assert_event("Host.busMaster.ReplyReceived", args=[2, None], timeout=T)


def test_boards_that_answer_at_once_garble_each_other(gds, wsts_system):
    def garbled():
        traffic = wsts_system["host"].status()["link_traffic"]
        return sum(traffic[f"pwrbus.{board}"]["collisions"] for board in ("nodeA", "nodeB"))

    before = garbled()
    # Two boards that take a second over a frame talk over each other, however far apart they start
    wsts_system.set_link_timing("pwrbus", baud=40)
    try:
        for board in ("nodeA", "nodeB"):
            wsts_system[board].inject_bytes("busUart", frame(BOARDS[board], 1, reply=False))
        deadline = time.monotonic() + T
        while garbled() < before + 2:
            assert time.monotonic() < deadline, "the host heard two garbled replies"
            time.sleep(0.1)
    finally:
        wsts_system.set_link_timing("pwrbus", baud=115200)


def test_a_fault_on_the_bus_reaches_every_board(gds, wsts_system):
    wsts_system.fault_set("pwrbus", "drop", direction="host_to_boards")
    before = {board: traffic(wsts_system, board)[0] for board in BOARDS}
    ping(gds, 1)
    gds.assert_event("Host.busMaster.ReplyTimeout", args=[1, None], timeout=T)
    assert {board: traffic(wsts_system, board)[0] for board in BOARDS} == before, "no board heard it"


def test_a_board_that_stops_is_silent_and_the_others_answer(gds, wsts_system_simulation, conducted):
    """Last: the board's process is stopped and stays stopped for the rest of the session"""
    from fprime_wsts.bridge import WstsBridge

    if conducted:
        conducted.stop()
    wsts_system_simulation.elements["nodeC"].stop()
    if conducted:
        conducted.leave_out("nodeC")
        conducted.start()
    with WstsBridge(wsts_system_simulation.elements["host"].bridge) as host:
        deadline = time.monotonic() + T
        while host.status()["links_up"] != 2:
            assert time.monotonic() < deadline, "the host's branch to nodeC went down"
            time.sleep(0.1)
    ping(gds, 3)
    gds.assert_event("Host.busMaster.ReplyTimeout", args=[3, None], timeout=T)
    for address in (1, 2):
        gds.clear_histories()
        ping(gds, address)
        gds.assert_event("Host.busMaster.ReplyReceived", args=[address, None], timeout=T)
