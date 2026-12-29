"""The answers of the FPP tools the other tests share (`fpp_cache.py`): the same question is
answered once, and anything that could change the answer makes it another question"""

import pytest

import fpp_cache
from fprime_wsts import fpp

from mission import needs_fpp


@pytest.fixture
def cache(tmp_path, monkeypatch):
    """A cache of its own around the real tools"""
    for name in ("locate_defs", "depend", "check", "analyze"):
        # Under the wrapper of conftest.py, where there is one
        wrapped = getattr(fpp, name)
        real = [cell.cell_contents for cell in wrapped.__closure__ or () if callable(cell.cell_contents)
                and getattr(cell.cell_contents, "__name__", "") == name]
        monkeypatch.setattr(fpp, name, real[0] if real else wrapped)
    monkeypatch.setenv("WSTS_TEST_FPP_CACHE", str(tmp_path / "cache"))
    return fpp_cache.install()


def project(directory, constant="1"):
    directory.mkdir(parents=True)
    (directory / "a.fpp").write_text("module M {\n  include \"b.fppi\"\n  passive component C { sync input port p: P }\n}\n")
    (directory / "b.fppi").write_text(f"constant k = {constant}\n")
    (directory / "p.fpp").write_text("module M { port P(x: Q) }\n")
    (directory / "q.fpp").write_text("module M { type Q }\n")
    return directory


def ask(directory, work):
    files = [directory / name for name in ("a.fpp", "p.fpp", "q.fpp")]
    located = fpp.locate_defs(work, files)
    needed = fpp.depend(work, [files[0]])
    fpp.check(work, [*needed, files[0]])
    return located, needed, fpp.analyze(work, [*needed, files[0]])


@needs_fpp
def test_the_same_model_elsewhere_is_answered_with_its_own_paths(cache, tmp_path):
    base = tmp_path / "pytest-of-me" / "pytest-1"
    first = ask(project(base / "one0" / "p"), base / "one0" / "work")
    assert (cache.misses, cache.hits) == (4, 0)
    # In another directory, and the location file at another depth
    other = project(base / "popen-gw1" / "two0" / "p")
    located, needed, model = ask(other, base / "popen-gw1" / "two0" / "work")
    assert (cache.misses, cache.hits) == (4, 4)
    assert located[("component", "M.C")] == other / "a.fpp"
    assert needed == [other / "p.fpp", other / "q.fpp"]
    assert model.components["M.C"].file == other / "a.fpp" and model.files == [*needed, other / "a.fpp"]
    # As the tools answer it
    assert first[2].components["M.C"].ports == model.components["M.C"].ports
    # Every answer is a new object: a test that changes its model changes nobody else's
    model.components.clear()
    assert "M.C" in ask(other, base / "popen-gw1" / "two0" / "work")[2].components


@needs_fpp
def test_what_changes_the_answer_is_another_question(cache, tmp_path):
    base = project(tmp_path / "p")
    ask(base, tmp_path / "work")
    before = cache.misses
    (base / "b.fppi").write_text("constant k = 2\n")  # included, not named
    ask(base, tmp_path / "work")
    assert cache.misses == before + 4
    # A file that `depend` finds through the location file, and is not given
    (base / "p.fpp").write_text("module M { port P(x: U32) }\n")
    assert ask(base, tmp_path / "work")[1] == [base / "p.fpp"]
    assert cache.misses == before + 8


@needs_fpp
def test_a_failure_is_not_kept(cache, tmp_path):
    bad = tmp_path / "bad.fpp"
    bad.write_text("module M {")
    for _ in range(2):
        with pytest.raises(fpp.WstsError, match="fpp-check failed"):
            fpp.check(tmp_path, [bad])
    assert (cache.misses, cache.hits) == (2, 0)


@needs_fpp
def test_tools_a_test_puts_on_path_are_run(cache, tmp_path, monkeypatch):
    good = tmp_path / "good.fpp"
    good.write_text("constant a = 1\n")
    fpp.check(tmp_path, [good])
    tool = tmp_path / "fpp-check"
    tool.write_text("#!/bin/sh\necho broken >&2\nexit 1\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    with pytest.raises(fpp.WstsError, match="broken"):
        fpp.check(tmp_path, [good])
