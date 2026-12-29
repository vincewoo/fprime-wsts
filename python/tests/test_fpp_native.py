"""The model from FPP's Python bindings (`fpp_native.py`), which F Prime's releases after v4.4 need,
is the one that fpp-to-json gives, and is used where the FPP tools have no fpp-to-json."""

import builtins
from pathlib import Path

import pytest

from fprime_wsts import fpp, fpp_native
from fprime_wsts.fpp import WstsError

from mission import REPO, needs_fpp

MODEL = """
module M {
  constant count = 2
  type Q
  port P(a: U32, ref b: Q, c: string size 8) -> bool
  passive component C {
    sync input port a: [count] P
    output port o: P
    output port raw: serial
    command recv port cmdIn
    command reg port cmdRegOut
    command resp port cmdResponseOut
    sync command GO(x: F32)
    text event port textOut
    event port eventOut
    time get port timeOut
    event Went severity activity high format "went"
    telemetry port tlmOut
    telemetry Count: U32
  }
  passive component D {
    sync input port a: P
    output port o: [2] P
  }
  module Sub {
    instance c: M.C base id 0x100
    instance d: D base id 0x200
    topology Subtopology {
      instance d
      instance c
      port into = c.a
      connections Inner { d.o -> c.a[1] }
    }
  }
  instance e: C base id 0x300 {
    phase 0 "int x = 1;"
  }
  deployment topology Top {
    instance Sub.Subtopology
    instance e
    connections Outer { e.o -> Sub.Subtopology.into }
  }
}
"""


def in_any_order(model: fpp.Model) -> dict:
    """A model's content without the order that its connections come in, which FPP leaves open"""
    topologies = {}
    for name, topology in model.topologies.items():
        content = dict(vars(topology))
        for key in ("connections", "numbered", "patterns"):
            content[key] = sorted(map(repr, content[key]))
        topologies[name] = content
    return {**vars(model), "topologies": topologies}


def with_dependencies(work: Path, roots: list, sources: list) -> list:
    """The FPP files under `roots` that `sources` need, and these, in the order the generator has them"""
    framework = REPO / "lib" / "fprime"
    roots = [framework, *roots]  # F Prime's order: the project's configuration comes last
    overrides, _ = fpp.find_config_overrides(roots)
    candidates = fpp.select_candidates(fpp.find_fpp_files(roots), framework, overrides)
    fpp.locate_defs(work, [c for c in candidates if c not in sources])
    return fpp.depend(work, sources) + sources


@needs_fpp
def test_the_bindings_give_the_model_of_fpp_to_json(tmp_path):
    pytest.importorskip("fpp")
    file = tmp_path / "model.fpp"
    file.write_text(MODEL)
    files = with_dependencies(tmp_path / "work", [], [file])
    native = fpp_native.analyze(files, tmp_path)
    assert in_any_order(native) == in_any_order(fpp.analyze(tmp_path, files))
    # And that is what is written above, not twice nothing
    top, sub = native.topologies["M.Top"], native.topologies["M.Sub.Subtopology"]
    assert top.deployment and not sub.deployment
    assert sub.instances == ["M.Sub.d", "M.Sub.c"] and set(top.instances) == {"M.e", *sub.instances}
    assert sub.exported == {"into": ("M.Sub.c", "a")}
    outer, = [c for c in top.connections if c.graph == "Outer"]
    assert (outer.from_instance, outer.to_instance, outer.to_port, outer.to_exported) == ("M.e", "M.Sub.c", "a", True)
    assert all(n.from_index >= 0 and n.to_index >= 0 for n in top.numbered) and len(top.numbered) == 2
    port = native.components["M.C"].ports["a"]
    assert (port.kind, port.type, port.size, port.size_constant) == ("SyncInput", "M.P", 2, "count")
    assert native.port_defs["M.P"].params == [("a", "U32", False), ("b", "Q", True), ("c", "string", False)]
    assert native.instances["M.e"].has_phases and native.components["M.C"].commands == ["GO"]


@needs_fpp
@pytest.mark.parametrize("deployment", ["Cdh", "Payload"])
def test_the_bindings_give_the_example_in_the_same_order(tmp_path, deployment):
    """The generated files follow the order of a topology's instances: it must not depend on the tools"""
    pytest.importorskip("fpp")
    mission = REPO / "examples" / "mission"
    files = with_dependencies(tmp_path, [REPO / "lib" / "fprime-vxworks", mission],
                              sorted((mission / deployment / "Top").glob("*.fpp")))
    native, model = fpp_native.analyze(files, tmp_path), fpp.analyze(tmp_path, files)
    assert in_any_order(native) == in_any_order(model)
    assert native.topologies[f"{deployment}.{deployment}"].numbered


def test_an_error_in_a_model_is_reported_with_its_place(tmp_path):
    pytest.importorskip("fpp")
    (tmp_path / "bad.fpp").write_text("instance c: Nowhere base id 1\n")
    with pytest.raises(WstsError, match=r"(?s)bad\.fpp:1.*Nowhere"):
        fpp_native.analyze([Path("bad.fpp")], tmp_path)


def test_a_definition_expanded_from_a_template_is_found(tmp_path):
    """Module templates come with FPP 4"""
    pytest.importorskip("fpp")
    file = tmp_path / "template.fpp"
    file.write_text("module template T(constant n: U32) {\n  port P(x: U32)\n  passive component C { output port o: [n] P }\n}\n"
                    "module A { expand T(constant 3) }\n")
    try:
        model = fpp_native.analyze([file], tmp_path)
    except WstsError as error:
        pytest.fail(str(error))
    assert "A.P" in model.port_defs and model.components["A.C"].ports["o"].size == 3


def tools(directory: Path, monkeypatch, **scripts):
    """FPP tools of the test's own, alone on PATH"""
    directory.mkdir()
    for name, script in scripts.items():
        tool = directory / name.replace("_", "-")
        tool.write_text(f"#!/bin/sh\n{script}\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{directory}:/usr/bin:/bin")


#: What the fpp-to-json of FPP 4 does
RETIRED = 'echo "[ERROR] fpp-to-json is no longer supported. Please migrate to fprime-fpp-python" >&2; exit 1'


@pytest.mark.parametrize("scripts", [{"fpp_to_json": RETIRED, "fpp_check": "exit 0"}, {"fpp_check": "exit 0"}],
                         ids=["retired", "absent"])
def test_tools_without_fpp_to_json_use_the_bindings(tmp_path, monkeypatch, scripts):
    tools(tmp_path / "bin", monkeypatch, **scripts)
    asked = []
    monkeypatch.setattr(fpp_native, "analyze", lambda files, base: asked.append((files, base)) or "model")
    # A model of this test's own: the shared answers (fpp_cache.py) are not for tools of a test
    assert fpp.analyze(tmp_path, [Path("a.fpp")]) == "model"
    assert asked == [([Path("a.fpp")], tmp_path)]


def test_another_failure_of_fpp_to_json_is_an_error(tmp_path, monkeypatch):
    tools(tmp_path / "bin", monkeypatch, fpp_to_json='echo "a.fpp:1.1: syntax error" >&2; exit 1')
    monkeypatch.setattr(fpp_native, "analyze", lambda files, base: pytest.fail("not for this"))
    with pytest.raises(WstsError, match="syntax error"):
        fpp.analyze(tmp_path, [Path("a.fpp")])


def test_missing_bindings_are_explained(tmp_path, monkeypatch):
    real = builtins.__import__

    def without(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "fpp" and level == 0:
            raise ImportError(name)
        return real(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", without)
    with pytest.raises(WstsError, match="pip install fprime-fpp-python"):
        fpp_native.analyze([Path("a.fpp")], tmp_path)


def test_absolute_names_of_located_definitions(tmp_path, monkeypatch):
    """fpp-locate-defs writes a dot in front of a name from FPP 4 on"""
    tools(tmp_path / "bin", monkeypatch, fpp_locate_defs=(
        'echo "locate component .M.C at \\"a.fpp\\""; echo "locate instance M.c at \\"b.fpp\\""'))
    located = fpp.locate_defs(tmp_path / "work", [Path("a.fpp")])
    assert set(located) == {("component", "M.C"), ("instance", "M.c")}
