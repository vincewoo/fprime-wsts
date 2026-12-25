"""Commands for the boards' simulation from the GDS: the boards are left out of the GDS's
dictionary and have no ground link, so the host is given a component per board
(`Host.wstsNodeA` ...) whose commands are sent to that board's bridge (forward.py). Before
test_bus.py, whose last test stops nodeC."""

import time

from fprime_gds.common.testing_fw import predicates

from conftest import BOARDS, T, frame


def ping(gds, address):
    gds.send_and_assert_command("Host.busMaster.PING", [address], timeout=T)


def test_each_board_has_commands_on_the_host(dictionary):
    commands = {c["name"] for c in dictionary["commands"]}
    for board in BOARDS:
        instance = f"Host.wsts{board[0].upper()}{board[1:]}"
        assert {f"{instance}.FAULT_SET", f"{instance}.FAULT_CLEAR", f"{instance}.FAULT_CLEAR_ALL",
                f"{instance}.INJECT_BYTES", f"{instance}.SIM_PAUSE", f"{instance}.SIM_RESUME"} <= commands
        assert f"{instance}.MODEL_SET" not in commands, "the boards have no models"
        assert f"{instance}.GPIO_FORCE" not in commands, "nor GPIO endpoints"
    # The endpoint is one of the board's, from a list: the boards' deployment's endpoints
    inject = next(c for c in dictionary["commands"] if c["name"] == "Host.wstsNodeA.INJECT_BYTES")
    endpoint_type = inject["formalParams"][0]["type"]["name"]
    assert endpoint_type == "WstsAdapted.BoardByteStreams"
    enum = next(t for t in dictionary["typeDefinitions"] if t["qualifiedName"] == endpoint_type)
    assert [c["name"] for c in enum["enumeratedConstants"]] == ["busUart"]


def test_a_fault_set_from_the_gds_is_applied_on_the_board(gds, wsts_system):
    gds.send_and_assert_command("Host.wstsNodeB.FAULT_SET", ["busUart", "DROP", "BOTH", 0, 0, 0], timeout=T)
    gds.assert_event("Host.wstsNodeB.Applied", args=["FAULT_SET"], timeout=T)
    assert wsts_system["nodeB"].status()["active_faults"] == 1
    assert wsts_system["nodeA"].status()["active_faults"] == 0, "only the board it names"
    ping(gds, 2)
    gds.assert_event("Host.busMaster.ReplyTimeout", args=[2, None], timeout=T)

    gds.clear_histories()
    gds.send_and_assert_command("Host.wstsNodeB.FAULT_CLEAR", ["busUart"], timeout=T)
    assert wsts_system["nodeB"].status()["active_faults"] == 0
    ping(gds, 2)
    gds.assert_event("Host.busMaster.ReplyReceived", args=[2, None], timeout=T)


def test_bytes_injected_from_the_gds_reach_the_boards_flight_software(gds, wsts_system):
    before = wsts_system["nodeA"].bus_stats()["busUart"]
    # A request for board 1, as if the host had sent it: the board answers on the line
    data = frame(1, 0x33, reply=False).hex()
    gds.send_and_assert_command("Host.wstsNodeA.INJECT_BYTES", ["busUart", data], timeout=T)
    deadline = time.monotonic() + T
    while True:
        after = wsts_system["nodeA"].bus_stats()["busUart"]
        if after["bytes_to_flight"] - before["bytes_to_flight"] >= 4 and \
                after["bytes_to_device"] - before["bytes_to_device"] >= 4:
            break
        assert time.monotonic() < deadline, f"nodeA did not take and answer the frame: {before} -> {after}"
        time.sleep(0.1)
    # The answer goes up the line to the host, which did not ask for it
    gds.assert_event("Host.busMaster.FrameDropped", args=[1, True, 0x33], timeout=T)


def test_a_board_is_paused_and_resumed_from_the_gds(gds, wsts_system):
    try:
        gds.send_and_assert_command("Host.wstsNodeC.SIM_PAUSE", timeout=T)
        assert wsts_system["nodeC"].status()["paused"]
        assert not wsts_system["nodeA"].status()["paused"]
    finally:
        gds.send_and_assert_command("Host.wstsNodeC.SIM_RESUME", timeout=T)
    assert not wsts_system["nodeC"].status()["paused"]


def test_what_a_board_refuses_fails_the_command_with_its_reason(gds):
    gds.send_command("Host.wstsNodeA.INJECT_BYTES", ["busUart", "not hex"])
    event = gds.assert_event("Host.wstsNodeA.Failed", timeout=T)
    assert "'data' is not valid hex" in event.get_display_text()


def test_each_boards_simulation_is_telemetry_on_the_host(gds, wsts_system, stepped):
    if stepped:
        # It would depend on the host's timing, and two runs would differ: left out
        # (docs/systems.md). The host's own telemetry comes; none of a board's does
        gds.assert_telemetry("Host.wstsControl.SimTicks", timeout=T)
        gds.clear_histories()
        gds.await_telemetry_count(2, "Host.wstsControl.SimTicks", timeout=T)
        assert not [c for c in gds.get_telemetry_test_history().retrieve() if ".wstsNode" in c.get_str()]
        return
    # Read from the board's bridge and published with the host's wstsControl, once a second
    assert gds.assert_telemetry("Host.wstsNodeA.Reachable", value=True, timeout=T)
    assert gds.assert_telemetry("Host.wstsNodeA.LinksUp", value=1, timeout=T)
    tick = gds.assert_telemetry("Host.wstsNodeA.Tick", timeout=T).get_val()
    assert gds.assert_telemetry("Host.wstsNodeA.Tick", value=predicates.greater_than(tick), timeout=T)
    # The board's traffic on its UART, as its own bus counters have it
    before = gds.assert_telemetry("Host.wstsNodeB.busUart_BytesOut", timeout=T).get_val()
    gds.send_and_assert_command("Host.busMaster.PING", [2], timeout=T)
    gds.assert_event("Host.busMaster.ReplyReceived", args=[2, None], timeout=T)
    assert gds.assert_telemetry("Host.wstsNodeB.busUart_BytesOut", value=predicates.greater_than_or_equal_to(before + 4), timeout=T)
    # A fault armed on the board shows on the host
    gds.send_and_assert_command("Host.wstsNodeC.FAULT_SET", ["busUart", "DELAY", "BOTH", 1, 0, 0], timeout=T)
    try:
        assert gds.assert_telemetry("Host.wstsNodeC.ActiveFaults", value=1, timeout=T)
    finally:
        gds.send_and_assert_command("Host.wstsNodeC.FAULT_CLEAR_ALL", timeout=T)
    assert gds.assert_telemetry("Host.wstsNodeC.ActiveFaults", value=0, timeout=T)
