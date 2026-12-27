"""What `fprime-wsts init` works out from flight code (infer.py): only what is written there"""

import pytest

from fprime_wsts import infer
from fprime_wsts.fpp import WstsError
from fprime_wsts.manifest import parse_manifest


def calls(*signatures):
    return infer.entry_calls([f'Entry.cpp:{n}: extern "C" {s}' for n, s in enumerate(signatures, 1)])


def test_entry_points_become_calls():
    found = calls("int cdhStart(const char* hostname, int port, int hubPort)", "void cdhStop()")
    assert (found.start, found.stop) == ("cdhStart(hostname, port, 0)", "cdhStop()")
    assert found.assumed == ["int hubPort"] and found.complete
    found = calls("void app_init(void)", "int app_run(char *host, U16 port_number, const char* config)", "void app_teardown(int code)")
    assert (found.start, found.stop) == ('app_run(hostname, port, "")', "app_teardown(0)")
    assert found.assumed == ["const char* config", "int code"]
    # Without a start of a clearer name, the set-up; a deployment may have nothing that stops it
    assert (calls("void fswInit()").start, calls("void fswInit()").stop) == ("fswInit()", "")


def test_an_entry_point_that_is_not_plain_stays_a_question():
    assert calls("void startA()", "void startB()") is None
    assert calls("void frobnicate()") is None and calls() is None
    found = calls("int fswStart(const Config& config, int port)")
    assert not found.complete and found.start == "fswStart(TODO, port)"
    # ... which generate does not take for an answer
    manifest = {"deployment": "D", "main": {"generate": True, "start": found.start}}
    with pytest.raises(WstsError, match="main.start is still to be written"):
        parse_manifest(manifest)
    manifest["main"]["start"] = "fswStart(config, port /* TODO: check */)"
    assert parse_manifest(manifest).main.start


@pytest.mark.parametrize("code, base", [
    ("cmdSplitter.configure(0x20000000);", 0x20000000),
    ("enum { REMOTE = 0x20000000, };\nvoid f() { cmdSplitter.configure(Cdh::REMOTE); }", 0x20000000),
    ("#define REMOTE 0x10000000\ncmdSplitter.configure(REMOTE);", 0x10000000),
    ("constexpr U32 REMOTE{0x1000'0000U};\ncmdSplitter.configure(REMOTE);", 0x10000000),
    ("constexpr U32 REMOTE = 0x1000 << 16;\ncmdSplitter.configure(REMOTE);", None),
    ("#if A\n#define REMOTE 0x1000\n#else\n#define REMOTE 0x2000\n#endif\ncmdSplitter.configure(REMOTE);", None),
    ("// cmdSplitter.configure(0x5);\ncmdSplitter.configure(config.base);", None),
    ("cmdSplitter.configure(1); cmdSplitter.configure(2);", None),
])
def test_the_opcode_base_of_a_splitter(tmp_path, code, base):
    source = tmp_path / "Topology.cpp"
    source.write_text(code + "\n")
    assert infer.splitter_base([source], ["Cdh.cmdSplitter"]) == base
    assert infer.splitter_base([source], ["Cdh.cmdSplitter", "Cdh.other"]) is None


def test_id_windows_only_where_flights_ids_are_on_both_sides():
    cdh = {"splitters": ["Cdh.cmdSplitter"], "splitter_base": 0x20000000, "id_range": ["0x100", "0x1000"]}
    payload = {"splitters": [], "id_range": ["0x20001000", "0x20002000"]}
    assert infer.id_windows({"cdh": cdh, "payload": payload}) == {
        "cdh": (0, 0x1FFFFFFF), "payload": (0x20000000, 0xFFFFFFFF)}
    assert infer.id_windows({"cdh": cdh, "payload": {**payload, "id_range": ["0x2000", "0x20002000"]}}) == {}
    assert infer.id_windows({"cdh": {**cdh, "splitter_base": None}, "payload": payload}) == {}
    assert infer.id_windows({"cdh": cdh, "payload": payload, "radio": payload}) == {}, "which of the two is not said"
