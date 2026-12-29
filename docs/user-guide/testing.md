# Testing with pytest

A simulated deployment is most useful as the target of automated tests: the real flight
code, commanded through the real ground interface, against hardware a test controls.
`fprime-wsts` ships a pytest plugin that starts the simulation for the test session and
hands each test a bridge client. fprime-gds's own `fprime_test_api` fixture sends
commands and asserts on events and telemetry.

## Run tests against a deployment

```bash
pytest tests -p fprime_wsts.pytest_plugin --wsts-deployment my-mission-sim/wsts/MyDeployment --wsts-gds --dictionary <path to the deployment's dictionary JSON>
```

| Option | Meaning |
|---|---|
| `--wsts-deployment DIR` | Start this generated deployment for the session. Without it, tests attach to a simulation already running |
| `--wsts-gds` | Also start a headless GDS, for `fprime_test_api` |
| `--wsts-bridge ADDR` | The bridge address (default: the deployment's, else `tcp:50100`) |
| `--wsts-system DIR` | Start a whole [system](systems.md) instead |
| `--wsts-auto-ports` | Start the simulation and its GDS on free ports, with GDS sockets of their own, so several test sessions fit on one machine. `fprime_test_api` is pointed at that GDS |
| `--wsts-stepped` | Run the deployment in [stepped time](control.md#stepped-time-experimental). A system (`--wsts-system`) then [stands still until a test steps it](systems.md#control-a-system) |
| `--wsts-env NAME=VALUE` | An environment variable for the deployment (repeatable) |
| `--dictionary FILE` | fprime-gds's option: the dictionary its test API uses |

The dictionary is the one the overlay build writes, under `build-artifacts/` of the
generated deployment (for a system, the merged one is written to
`wsts-logs/<System>Dictionary.json` when the system starts).

## Fixtures

| Fixture | Scope | What it is |
|---|---|---|
| `wsts` | test | A `WstsBridge`, subscribed. After each test, faults are cleared and the simulation resumed |
| `wsts_simulation` | session | The running simulation, or `None` when attaching to one started elsewhere |
| `wsts_system` | test | A `WstsSystem` for a system; `wsts_system["payload"]` is one element's bridge |
| `wsts_restore` | test | `with wsts_restore(snapshot) as sim:` starts a run restored from a [snapshot](snapshots.md), on free ports with logs of its own, held at the snapshot's tick, and stops it after the block: a `WstsBridge`, or a `WstsSystem` for a system's snapshot. Several at once branch one snapshot |
| `fprime_test_api` | session | fprime-gds's test API: `send_and_assert_command`, `assert_event`, `assert_telemetry`, … |
| `wsts_skipped` | session | What `generate` left out of the simulation under test because the flight topology lacks a name it depends on (`skipped` of each report, and the links a system left out) |

`@pytest.mark.wsts_requires("sensorUartDriver", ...)` skips a test when the simulation under
test (`--wsts-deployment` or `--wsts-system`) left out what depends on one of the names, or
something by that name (a simulator, a model, a link): for tests of a feature that some flight
branches do not have ([several flight branches](manifest.md#one-manifest-for-several-flight-branches)).

Both `wsts.reboot()` and `wsts_system.reboot("payload")` power-cycle a computer in a test,
and with `reset=True` reset it, its devices powered ([Reboots](reboots.md)).
`wsts.power_set("imuRail", "off")` takes the power of single devices ([Switched power](power.md)),
and `wsts.fault_set("file:/ram0/*", "full")` fills flight software's storage ([Storage faults](storage.md)).

## A closed-loop test

The pattern: make the hardware misbehave through `wsts`, and assert on what flight
software reports through `fprime_test_api`.

```python title="tests/test_imu.py"
T = 10  # seconds allowed for an event or channel to arrive


def test_imu_recovers_from_a_bus_error(fprime_test_api, wsts):
    fprime_test_api.clear_histories()
    # I2C read error for the next five transactions, whichever device they are for
    wsts.fault_set("i2cBus", "error", arg=3, count=5)
    fprime_test_api.assert_event("MyDeployment.imu.ImuReadError", timeout=T)
    fprime_test_api.assert_event("MyDeployment.wstsControl.FaultExpired", timeout=T)
    fprime_test_api.assert_event("MyDeployment.imu.ImuRecovered", timeout=T)
    assert wsts.status()["active_faults"] == 0


def test_heater_cuts_out_on_overtemperature(fprime_test_api, wsts):
    fprime_test_api.send_and_assert_command("MyDeployment.heater.HEATER_SET", ["ON"], timeout=T)
    wsts.gpio_force("switchPin", True)                 # the switch trips
    fprime_test_api.assert_event("MyDeployment.heater.OverTemperature", timeout=T)
    assert wsts.gpio_get("heaterPin") is False


def test_sensor_query_goes_out_on_the_uart(fprime_test_api, wsts):
    fprime_test_api.send_and_assert_command("MyDeployment.sensor.SEND_QUERY", ["STATUS?"], timeout=T)
    wsts.wait_for(lambda m: m.get("rec") == "bs_tx" and m.get("endpoint") == "sensorUart")
    assert b"STATUS?\n" in wsts.bytes_sent("sensorUart")
```

Patterns that keep tests reliable:

- **Assert on outcomes, with timeouts.** Ticks pace the run, not the test; wait for the
  event or the channel value, not for a number of seconds.
- **Use `wsts.advance(n)`** to wait for `n` simulation ticks when a test needs time to pass.
- **Use `wsts.pause()` and `wsts.step(n)`** when the test must decide how far time goes: set up
  inputs while nothing runs, then run exactly `n` ticks. The fixture resumes after the test.
- **Silence free-running models** before injecting a value they would overwrite
  (`model_set(..., "period", 0)`), and restore them after.
- **Clear histories** at the start of a test: an event from the previous test can arrive
  late, especially through a hub.

The repository's [end-to-end tests](https://github.com/vincewoo/fprime-wsts/tree/main/tests/e2e)
cover every feature against the example and are the best source of patterns, including
recording and replaying a run inside a test.

## In CI

The whole loop needs only Linux, CMake, a compiler and Python. A GitHub Actions job:

```yaml title="my-mission-sim/.github/workflows/sim.yml"
jobs:
  simulation:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v4      # the simulation project, with the flight project and the toolkit
        with: {path: my-mission-sim, submodules: recursive}
      - uses: actions/setup-python@v5
        with: {python-version: "3.12"}
      - run: pip install -r my-mission-sim/flight/my-mission/lib/fprime/requirements.txt -e ./my-mission-sim/lib/fprime-wsts/python pytest
      - run: fprime-wsts generate my-mission-sim/wsts.yaml
      - run: fprime-wsts check-host my-mission-sim/wsts/MyDeployment
      - run: fprime-wsts build my-mission-sim/wsts/MyDeployment
      - run: |
          D=my-mission-sim/wsts/MyDeployment
          pytest my-mission-sim/tests -p fprime_wsts.pytest_plugin --wsts-deployment $D --wsts-gds \
            --dictionary $D/build-artifacts/Linux/MyDeployment/dict/MyDeploymentTopologyDictionary.json
      - if: failure()
        uses: actions/upload-artifact@v4
        with: {name: wsts-logs, path: my-mission-sim/wsts/MyDeployment/wsts-logs}
```

Adjust the paths to your layout and the dictionary path to what your build writes. The
toolkit is the one the simulation project pins, installed from its submodule, with the F´
tools at the versions of the flight project's framework (`framework_path` in its
`settings.ini`). Keep `wsts-logs/` on failure: `sim.log` and `gds.log` usually explain it.

For a quick check without pytest, `fprime-wsts run <dir> --duration 30 --json` exits
non-zero if the deployment stops on its own, and its summary names the cause of an F´
assert.
