# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

The project's agent guide is `AGENTS.md`: the map of the repository, the commands, the rules
of thumb and how to use a simulation in a development loop. It is imported here and is the
place to keep that guidance up to date:

@AGENTS.md

## Additions for Claude Code

Running part of the Python suite (the whole of `pytest python/tests -n auto --dist worksteal` takes four to five minutes on four cores the first time and one and a half after that; `tests/affected.py` says whether a change needs it):

```bash
pytest python/tests/test_manifest.py
```

```bash
pytest python/tests/test_generate.py -k <name>
```

The end-to-end tests as CI runs them, after `fprime-wsts build examples/mission-sim/wsts/Mission`:

```bash
D=examples/mission-sim/wsts/Mission
pytest tests/e2e -p fprime_wsts.pytest_plugin --wsts-system "$D" --wsts-gds --dictionary "$D/wsts-logs/MissionDictionary.json"
```

The ground relay's end-to-end tests, after `fprime-wsts build examples/mission-sim/wsts/CdhRadio`:

```bash
D=examples/mission-sim/wsts/CdhRadio
pytest tests/e2e-radio -p fprime_wsts.pytest_plugin --wsts-deployment "$D" --wsts-gds --dictionary "$D/build-artifacts/Linux/Cdh/dict/CdhTopologyDictionary.json"
```

The bus link's end-to-end tests, after `fprime-wsts build examples/multidrop-sim/wsts/MultiDrop`:

```bash
D=examples/multidrop-sim/wsts/MultiDrop
pytest tests/e2e-multidrop -p fprime_wsts.pytest_plugin --wsts-system "$D" --wsts-gds --dictionary "$D/wsts-logs/MultiDropDictionary.json"
```

Add `--wsts-auto-ports` when another run may be up, and `--wsts-stepped` for stepped time
(lockstep for a system). One file: replace `tests/e2e` with e.g. `tests/e2e/test_payload.py`.

CI (`.github/workflows/ci.yml`) also runs these, which a change should keep passing:

```bash
fprime-wsts generate examples/mission-sim/wsts-system.yaml --check
```

```bash
fprime-wsts generate examples/mission-sim/cdh-radio.yaml --check
```

```bash
fprime-wsts generate examples/multidrop-sim/wsts-system.yaml --check
```

```bash
fprime-wsts check-host examples/mission-sim/wsts-system.yaml
```

The fprime submodule needs googletest for the C++ unit tests:

```bash
git -C lib/fprime submodule update --init --depth 1 googletest
```
