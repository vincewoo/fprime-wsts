# fprime-wsts: guide for agents

Toolkit that converts F´ deployments into simulated deployments that run on Linux.
Start with [README.md](README.md); the design is in [docs/design.md](docs/design.md).

## Map

| Path | Contents |
|---|---|
| `Wsts/Core/` | Plain C++: bus (byte stream, I2C, SPI, GPIO, registers, packets), faults, control core, cycle clocks, scenario player, recorder, bridge, reference models, links between elements and their timing, `Boot` (what a computer's next boot takes over, kept in files outside the process), `LastCall` (what is still done when the process crashes), `Watchdog`, `Power` (supplies that a pin switches: devices, or another computer), `RegisterSurrogate` (the bus side of a register interface surrogate), `Storage` (faults of flight software's files: `file:<path>` targets, unsynced data across a reboot), `Dma` (address translation a project registers), `Signal` (values of simulated time for model parameters: `sine(...) as u16be`), `GroundRelay` (a ground link that is not a socket, carried to the GDS over TCP), `Memory` (what flight software takes of a microcontroller's stack and heap: `memory` in the manifest), `Processor` (how long a pass of the main loop takes on a microcontroller: `cpu`), `Completions` (what a driver's surrogate keeps until flight software asks for it: outcomes of transfers, received bytes), `ElementClient` (a connection to another element's bridge, for the ground element's commands for it). No F´ dependencies |
| `Wsts/Os/` | The `Os::Queue`, `Os::Task` and `Os::RawTime` of a simulated deployment (`Wsts_Os_Queue`, `Wsts_Os_Task`, `Wsts_Os_RawTime`, chosen by the overlay's `register_fprime_deployment()`, or after v4.4 for the whole build by `Selection/`): the framework's generic priority queue and POSIX task and raw time, with what stepped time needs around them (the count of outstanding messages, the turn, simulated time). `docs/stepped-time.md` |
| `Wsts/VxWorks/` | The VxWorks API shim (`shims: [vxworks]`, `docs/vxworks-shim.md`): `include/` has `vxWorks.h`, `taskLib.h`, `semLib.h`, `msgQLib.h`, `wdLib.h`, … for project code; `Kernel.cpp` tasks (as `Os::Task`s), waiting and the system clock (a `CycleClock` at `sysClkRate`); `Objects.cpp` the semaphores, queues, watchdogs and the small libraries |
| `Wsts/Zephyr/` | The Zephyr API shim (`shims: [zephyr]`, `docs/zephyr.md`): the few calls that topologies, `main()` and components make beside their drivers (`k_sleep`, the uptime, spin locks, `printk`, `sys_reboot`, devices by name), and the types they pass to drivers |
| `Wsts/CortexM/` | The `cortex-m` shim (`shims: [cortex-m]`, `docs/samd.md`): assembler macros that give `wfi` and the like in inline assembly a meaning on the host. `wfi` is `Wsts/Core/MainLoop`'s `wait()` |
| `Wsts/Heap/` | `Wsts_Heap`, linked whole with `memory` in the manifest: malloc, new and the like, wrapped (`--wrap`) to tell `Wsts::Memory` what flight software holds |
| `Wsts/Samd21/` | Surrogates for the drivers of `fprime-samd` (`SimSamdUsart`, `SimSamdI2c`, …) and `Reset/`, the processor's reset. They use that library's FPP types: `library.cmake` adds them only where it is one of the build, and their catalog entries have `needs` |
| `Wsts/Drv/`, `Wsts/Svc/` | F´ components: surrogates (`SimRegister` is the one for register interface components, `SimSpaceWire` the one for SpaceWire drivers on `Drv.PassiveBufferDriver`), the bus device adapters `BusByteStreamDevice`/`BusI2cDevice`/`BusSpiDevice`/`BusGpioDevice` (each puts an F´ simulator on the endpoint of its bus kind), `SimCycle` (cycle source with its own rate), `SimTime` (the time source: host clock, or simulated time in stepped time), `SimTouchReset` (does nothing: `Zephyr.ZephyrTouchReset`), `SimControl` (commands/events/telemetry), `SimSetup` (anchor) |
| `catalog/wsts-catalog.yaml` | Which flight components each surrogate replaces |
| `schemas/` | JSON Schemas of `wsts.yaml` and `wsts-system.yaml`, for editors. Written by hand: a new manifest key goes there too (`python/tests/test_schema.py` compares them with the parser's key sets) |
| `python/fprime_wsts/` | `generate.py` (transform), `fpp.py` (model loading), `fpp_native.py` (the same model from FPP's Python bindings: FPP 4 has no `fpp-to-json`), `flight_cmake.py` (flight CMake read as text: root `CMakeLists.txt`, nested modules, SDK links, `BUILD_TESTING` branches, the build tree), `hostcheck.py` (what the build takes from the host, and `check-host`), `hostwait.py` (code in the built components that waits on the host: the report's Time section, what may keep stepped time from working), `build.py` (`fprime-wsts build`: configures and builds overlays), `bench.py` (`fprime-wsts bench`: how much faster than real time a stepped run goes), `survey.py` (`fprime-wsts survey` and `init`: what a flight project needs, and starter manifests; the `wsts-configure` skill's `scripts/survey.py` calls it), `infer.py` (what `init` answers from flight code and the trial generation, and writes in the starter manifests in place of a `TODO`: entry point calls, a splitter's opcode base, stub variants), `flight.py` (the flight software a simulation project pins as a submodule, `flight/<name>`, at a tag: `init <repository> --ref`, `fprime-wsts flight`; one computer of a system at a version of its own, `flight --element`; or a sandbox in its place, `.wsts-local.json`, which `Manifest.project_root()` follows), `addelement.py` (`fprime-wsts add-element`: one more computer in a simulation project that is there; edits the system manifest as text and keeps an edit only when the file then reads as before plus the addition), `toolkit.py` (the toolkit a simulation project pins as its `lib/fprime-wsts` submodule: `init` adds it, the CLI hands commands on the project to it), `manifest.py`, `simulators.py` (added F´ instances, bus devices), `registers.py` (`Wsts.SimRegister` written for a flight register interface component), `system.py` (multi-element systems), `bridge.py`, `models.py` (serves the Python device models of `run.models` for a run), `runner.py`, `lockstep.py` (the conductor of a system in lockstep, system scenarios), `scaffold.py` (`fprime-wsts scaffold`: a surrogate with a driver's own ports, hooked into the simulation project) and `scaffold_cpp.py` (its C++: what each port is for, read from names and types), `newmodel.py` (`fprime-wsts new-model` and `init --models`: device model skeletons, named in a manifest edited as text), `signals.py` (`Signal.hpp` again, to check manifests and for Python models), `model_tlm.py` (a channel per register of the stock register models: `WstsAdapted.ModelTelemetry`), `model_cmd.py` (`MODEL_SET` with the deployment's models as an enumeration: `WstsAdapted.ModelControl`), `endpoint_cmd.py` (the commands that name an endpoint, with the deployment's endpoints of each kind as enumerations: `WstsAdapted.EndpointControl`, and the same for `forward.py`), `forward.py` (the ground element's commands for the elements the GDS does not reach, sent to their bridges), `sim_tlm.py` (the simulation's own channels: bus endpoints, timing, links: `WstsAdapted.SimTelemetry`), `mcp_server.py` (`fprime-wsts mcp`: the MCP server agents drive simulations with; `Session` holds the logic, without the `mcp` package), `boots.py` (reboots: the state file, settings and per-boot files; `runner.Simulation` starts the next boot, `lockstep.Conductor` says when), `power.py` (switched power: what a manifest's `power` names, and the set-up of `Wsts::Power`), `snapshots.py` (journals, `snapshot`, restoring with `run --from`, the record-by-record check), `dynamics.py` (plants: dynamics simulators the conductor steps between instants, the `dynamics` section of both manifests), `fmi.py` (FMI 2.0/3.0 co-simulation FMUs through ctypes, `build_fmu`), `memory.py` (the program built for the chip, read without other tools: ELF, Thumb stack frames, calls, interrupts; the table a run counts with; `fprime-wsts memory`), `processor.py` (the time a step of flight code takes on the chip: `cpu` in a manifest), `samd.py` (stand-in pin headers for `fprime-samd`), `plant_socket.py` (plants in a process of their own: the JSON protocol, `SocketPlant`, the reference server), `fortytwo.py` (NASA's 42 as a plant over its TXRX socket, `prepare_case`), `fidelity.py` (what answers on each endpoint, and the gaps: the `wsts-fidelity` skill's `scripts/inventory.py`), `drift.py` (what regenerating would change, by area of the report, and the flight commits and toolkit pin behind it: the `wsts-sync` skill's `scripts/drift.py`), `cli.py` |
| `examples/mission/` | The example's flight project: `Cdh` (VxWorks, no `main()`, UART inside the `SensorLink` subtopology of `lib/sensor-lib`, `CONFIGURATION_OVERRIDES`, `system.fpp`, and `Cdh/Heartbeat`, which calls the VxWorks kernel without guards) and `Payload` (Linux: I2C, SPI, UART, GPIO, an FPGA driver on the register interface component of `lib/sensor-lib`, and `Components/Imager`, which links a camera SDK and has a stub under `if (BUILD_TESTING)`), joined by a `GenericHub`. Only read by the toolkit |
| `examples/mission-sim/` | The example's simulation project: `wsts-system.yaml`, `cdh.yaml`, `payload.yaml`, `cdh-radio.yaml` (Cdh with a radio-like ground link through a ground relay, `wsts/CdhRadio`, generated and checked in too), simulators written as F´ components, a 125 Hz clock, a bus-less surrogate, mirror surrogates, a device model, a register block with an interrupt, a vendored library, configuration overrides, a thermal plant on Payload's heater loop (`plants/`, Python and an FMU built from C). Its `wsts/Mission/` is **generated** and checked in. `examples/README.md` maps each feature to where it is |
| `mkdocs.yml`, `docs/`, `docs-site/` | The documentation site (GitHub Pages, `.github/workflows/docs.yml`): the user guide in `docs/getting-started/` and `docs/user-guide/`, the reference documents at the top of `docs/`. `docs-site/hooks.py` points links to files outside `docs/` at GitHub. Build with `pip install -r docs-site/requirements.txt && mkdocs build --strict` |
| `examples/multidrop/`, `examples/multidrop-sim/` | The second example: a host and three boards on one shared serial line, joined by a `kind: bus` link; one board deployment serves three elements (`env` per element in the system manifest). Its `wsts/MultiDrop/` is **generated** and checked in |
| `tests/e2e-multidrop/` | End-to-end tests of a bus link against `wsts/MultiDrop`, which CI runs in real time and with `--wsts-stepped` (the `gds` fixture then steps the system in the background: `conducted` in `conftest.py`) |
| `tests/e2e-radio/` | End-to-end tests of the ground relay against `wsts/CdhRadio` (one deployment, `--wsts-deployment`) |
| `tests/affected.py` | Which checks a change can affect: for CI's jobs, and as commands for a checkout |
| `tests/release/prepare.sh` | Makes a copy of the checkout on another supported F´ release, to generate, build and test there: on v4.3 with the examples written for it, on v4.2 and v4.1 with the framework's `Ref` in their place; `devel` is F´'s development branch at commits named in it. CI does |
| `tests/e2e-ref/` | End-to-end tests of F´'s `Ref` in such a copy (v4.1, v4.2) |
| `tests/release/zephyr.sh`, `tests/e2e-zephyr/` | F´'s Zephyr reference project at commits named in the script, and the end-to-end tests of its simulation. CI does (`release-zephyr`) |
| `tests/release/samd.sh`, `tests/e2e-samd/` | The same for `fprime-samd`'s reference project, plus a component of ours (`samd-probe.patch`) that uses the drivers it does not. CI does (`release-samd`) |
| `tests/chip/` | That project's program for the chip, how deep its stack gets, how many cycles its ticks take, and the emulator that measured both (`README.md`): for `python/tests/test_memory.py` and `tests/e2e-samd/test_memory.py` |
| `tests/release/samd-own-drivers.sh`, `tests/e2e-samd-own/` | A copy of that project with drivers whose ports are their own (`samd-own-drivers.patch`), simulated with what `init` and `scaffold` write, unedited; then `scaffold` on each shape of `tests/release/own-shapes/`, which has to compile. CI does (`release-samd`) |
| `tests/e2e/` | End-to-end tests against the running Mission system and a GDS (`test_system.py`, `test_cdh.py`, `test_payload.py`, `test_spacewire.py`, `test_stepped.py`, `test_lockstep.py`, `test_snapshots.py`, `test_dynamics.py`, `test_reboots.py`, `test_power.py`, `test_storage.py`, `test_mcp.py`) |
| `lib/` | Pinned submodules: `fprime` (v4.4.2), `fprime-vxworks` |
| `.claude/skills/` | Agent skills: `wsts-configure` (configure, build and run a simulation of a flight project, from its repository at a tag or a checkout, one deployment or a system), `wsts-device-model` (a device model from a datasheet and the real device), `wsts-sync` (bring a simulation project back in step with its flight project and toolkit pin; CI for it), `wsts-fidelity` (a review of what a simulation can be trusted for, `FIDELITY.md`). Each has scripts, references and evals; `wsts-configure/evals/_fixture/` places the example's flight and simulation projects beside the checkout for evals |

## Commands

```bash
pip install -r lib/fprime/requirements.txt -e ./python     # once, in a virtual environment
```

```bash
tests/affected.py            # the checks that what changed since main can affect, as commands: run these, not everything
```

```bash
pytest python/tests -n auto --dist worksteal            # generator, manifest, systems, bridge (on four cores four to five minutes, and one and a half once the FPP tools' answers are there; needs pytest-xdist)
```

```bash
fprime-util generate --ut && (cd Wsts/Core && fprime-util check) && (cd Wsts/Os && fprime-util check) && (cd Wsts/VxWorks && fprime-util check) && (cd Wsts/Zephyr && fprime-util check) && (cd Wsts/CortexM && fprime-util check) && (cd Wsts/Heap && fprime-util check)   # C++ unit tests
```

```bash
fprime-wsts generate examples/mission-sim/wsts-system.yaml          # regenerate the example
```

```bash
fprime-wsts check-host examples/mission-sim/wsts/Mission             # what the host lacks, before building
```

Build both elements of the example (configures each when it has to):

```bash
fprime-wsts build examples/mission-sim/wsts/Mission
```

The end-to-end commands are in the README. If `fpp-*` tools complain about the Java
version, unset `JAVA_HOME` so the bundled JRE is used.

## Rules of thumb

- What a change can affect is told by path in `tests/affected.py`, for a checkout and for CI's jobs on a pull request
  (a push to main runs everything). A file no rule names affects every check. A rule may leave a check out only
  where the file is no input of it; a new end-to-end suite goes in its `E2E`.
- The Python tests keep what the FPP tools answered in `python/tests/build-fpp-cache/` (`fpp_cache.py`; found by the
  content of everything the tools read, so it is never stale; `WSTS_TEST_FPP_CACHE=off` runs them every time). It wraps
  `fpp.locate_defs`, `depend`, `check` and `analyze`: another function that runs a tool on the same models goes there
  too, and what an answer depends on goes in its key. Tests of the command line in a process of its own can use
  `cached_cli.py`.
- Never edit files under `examples/mission-sim/wsts/` or `examples/multidrop-sim/wsts/`. CI runs
  `fprime-wsts generate --check` on them (`wsts-system.yaml`, `cdh-radio.yaml` and
  `multidrop-sim/wsts-system.yaml`).
- After changing anything under `Wsts/`, rebuild both elements of the example before running
  e2e tests. Build them from the same checkout state: the GDS refuses to merge dictionaries
  whose project versions differ (`-dirty` on one of them). `fprime-wsts build` warns and
  `run --gds` stops with the versions when they do; `fprime-wsts build <system> --fresh`
  rebuilds them from one state.
- F´ v4.1 to v4.4 are supported (`fpp.FRAMEWORK_RELEASES`), and the C++ and the overlays must
  compile on all of them (v4.1 and v4.2 are tested with the framework's `Ref`: `tests/e2e-ref`). What differs is told by the framework, not by a version number of ours: a
  header it has (`WSTS_HAS_RAWTIME_CLOCK` in `Wsts/Os/SimRawTime.hpp`) or the FPP version it
  pins (`WSTS_FPP_ENUM_BY_VALUE`, before 3.3). The GDS comes in both versions too: where the
  installed `fprime-merge-dictionary` is that of 4.3 (it fails with `--name`, and on a name two
  elements share), `runner.merge_command` runs `gds_dictionary_merge.py`, 4.4's, copied unchanged:
  update it from fprime-gds, never edit it. To try a change on an older release, `tests/release/prepare.sh`.
- F´'s development branch (`tests/release/prepare.sh devel`, at a pinned commit: move it on now and then) is supported ahead
  of its release. Without `Os/Delegate.hpp` the framework selects its `Os` implementations as it compiles, by
  `config/<Service>Selection.hpp`: only a configuration module may choose (`Wsts/Os/Selection`, which the overlay's root adds
  last), and `wsts_register_os_implementation()` registers ours either way. A new `Os` implementation needs a selection header
  too. `fpp.analyze` goes to `fpp_native.py` when the tools' `fpp-to-json` says it is retired; both must give the same `Model`,
  in the same order (`python/tests/test_fpp_native.py`): what is read from the JSON must be read there too.
- A system may mix the two releases (`docs/user-guide/systems.md`, "Mixing F´ v4.3 and v4.4"). A build takes
  only its own release's FPP tools (`build --tools <element>=<venv>`); `generate` works with either's, and what
  it says about the tools on PATH is a notice, not in the report, which must not depend on them. Defaults differ
  on the wire (`FwSizeStoreType`), so nothing crosses a hub until flight configures them alike
  (`runner.wire_mismatch` warns). `runner.reconcile_releases` gives the merge one wording of what both
  releases define; it must never hide a definition that decodes differently.
- FPP keywords (`state`, `reg`, `text`, …) must be escaped with `$` when used as names.
- Instances of imported subtopologies are named by their own module (`SensorLink.uart`),
  not the deployment's. A substituted instance outside `Top` is patched in a copy of its
  module, which the overlay's root `CMakeLists.txt` redirects `add_fprime_subdirectory()`
  to (`docs/design.md`, "Instances inside subtopologies").
- Adding instances to a topology must not move flight port numbers. Health ping ports are
  numbered by instance name, not by position in the topology: `simulators.py` pins the
  flight targets, and `verify_flight_connections` compares the patched model with flight.
- FPP checks base IDs across every instance definition it reads, used in a topology or not.
- F´ lets the last registration of a configuration file win. Libraries are read before the
  overlay adds flight modules, so the overlay holds the simulation's override modules back
  (`WSTS_DEFERRED_MODULES`) and adds them last. The analysis root order must match.
- A flight library is kept when the model uses it or when it supplies configuration that a
  built module overrides (`kept_for_config` in `generate.py`). The example keeps
  `fprime-vxworks` for `VxWorksCfg.hpp` alone.
- `wsts-include/` is first on every module's include path. A header there must pass a
  flight driver's own module on to the real header (`WSTS_FLIGHT_DRIVER_BUILD`,
  `#include_next`): framework drivers are still compiled on the host.
- Flight CMake is never evaluated, only read (`flight_cmake.py`). Carry over literal values
  and report the rest; a reported statement names the manifest key that reproduces it.
- `BUILD_TESTING` is never set for the whole simulated build. `cmake.stub_variants` sets it
  as a variable of the one `add_fprime_subdirectory()` call that adds a listed module, with
  `__FPRIME_NO_UT_GEN__` on and the coverage flags emptied. `BUILD_UT` stays undefined: it
  changes the layout of framework classes.
- A module is read in the variant the build takes (`flight_cmake.in_variant`): SDK warnings
  and host requirements of a listed module come from its `if (BUILD_TESTING)` branch.
- The report is checked in and must be the same on every machine: `host_requirements` are
  read from text only. What one machine answers goes to `wsts-host.json` and `wsts-host.md`,
  which `--check` does not compare and git ignores.
- `cmake.cache` cannot set what `project()` has cached already (`CMAKE_CXX_FLAGS`,
  `CMAKE_BUILD_TYPE`): compiler flags go through `cmake.cxx_flags`.
- `fprime-util generate -DNAME=VALUE` takes the option directly. After `--`, or with a
  space in the value, it takes the text for a toolchain name.
- A tick source declares its period (`Control::setTickPeriod`): cycle clocks are granted
  their cycles from it on each tick. `tick` always counts flight ticks.
- A component with parameters asserts in `loadParameters()` if `prmGetOut` is unconnected.
- Autocoded handlers take enum and string arguments by `const&`.
- `fprime-wsts build <dir or manifest>` configures and builds an overlay, or every element
  of a system (`--element`, `--fresh`, `-D NAME=VALUE`, `--json`; logs in
  `wsts-logs/[<element>/]build.log`). It configures again only when what a build directory
  caches has changed, which it knows from `wsts-build.json` in the build directory. A flight
  submodule at another commit counts, for every element of a system at once: configuring writes
  the simulation project's version into a dictionary, and the merge refuses two of them. By hand,
  `fprime-util generate` fails if the build directory already exists: after regenerating
  an overlay, run only `fprime-util build`.
- Port types are nominal in FPP: a toolkit component cannot be connected where a project's
  port type is expected. `Wsts.SimRegister` is therefore written again per flight component
  (`registers.py`, into `WstsAdapted/` of the overlay), its ports found by signature. Nothing
  in the toolkit names a project's register interface component.
- What `scaffold` writes must build unedited, whatever the driver: a port or method it cannot tell the purpose of
  answers success and is a `TODO`. Nothing in `scaffold_cpp.py` names a project or a chip. A shape it gets wrong goes in
  `tests/release/own-shapes/` and `python/tests/test_scaffold.py`.
- The module of a replaced driver is still built where other modules use its ports or types (`types_only` in
  `generate.py`, `driver_types` in the report), without the driver's own sources. Chip headers (`samd.device_headers`)
  have names, never registers.
- What `init` fills in (`infer.py`, `survey.trial_generate`) is read from a literal in flight code or
  kept only if a trial generation succeeds with it. Anything else stays a `TODO:` in the starter
  manifest (`init` counts them); `generate` refuses a `TODO` in `main.start` and `main.stop`.
- A failed register read returns all ones to flight (the ports have no status) and counts in
  `BusErrors`. Interrupts of a register endpoint are the fault target `<endpoint>:irq`.
- `set(... CACHE ...)` in an overlay does not change a value an existing build directory has
  cached: after changing `cmake.cache` in a manifest, pass the value with `cmake -D` to the
  build directory or regenerate it with `fprime-util generate -f`. `fprime-wsts build` does
  the second by itself.
- Quiescence: `status` has `activity` (work flight software has been given and not finished)
  and `wait_quiescent` waits for zero and names the queues that hold work up. A message on
  a task's queue counts from send until its handler returns; one on a polled queue (a
  queued component) only while it is handled. A thread of the simulation that runs flight
  handlers itself holds an `Activity::Scope` meanwhile.
- Stepped time (`run --stepped`, `time.mode`, `set_stepped`; experimental, `docs/stepped-time.md`):
  a tick source brackets each tick with `Control::awaitTick()` and `finishTick()`, which in
  stepped time wait for the last tick's work instead of the wall clock. The bridge holds a
  `Control::ActionGate` around an action, so it falls between two ticks. A tick that does not
  finish within `WSTS_STEP_LIMIT_MS` pauses the simulation and sets `stuck` in `status`.
  In stepped time flight software is given simulated time (`Control::flightTime()`,
  `Wsts.SimTime`, `Wsts_Os_RawTime`) and runs on one thread at a time, in a fixed order
  (`Activity::enter()`/`awaitTurn()`; `Wsts_Os_Task` and the queue take the turn): two runs
  record the same bytes, which `tests/e2e/test_stepped.py` holds. Tasks are known to the
  turn from `Os::Task::start` (`Activity::expectTask`), start-up settles before the first
  tick and before any action (`Control::waitSettled`), and listeners are told at fixed
  points only (not from `onIdle`). Anything new that runs
  flight handlers on a thread of the simulation needs an `Activity::Scope`; anything that
  reads the host's clock on flight software's behalf breaks the comparison. `generate` lists calls in the built components' sources that wait on
  the host (`hostwait.py`, the Time section of the report; warnings only with
  `time.mode: stepped`). Framework components are not read: a new one that waits on the
  host goes in `hostwait.FRAMEWORK`.
- What blocks in stepped time (`docs/stepped-time.md`, "What blocks, sleeps or spins"): a task's sleep
  is simulated time (`Control::delay`), and its work is parked meanwhile (`Activity::park`). A
  thread found blocked in the kernel with the turn loses it (`Activity::watch`). So a wait of the
  toolkit's own on a thread that may have the turn (an answer over a socket, a condition variable)
  needs an `Activity::OwnWait`, or a slow host changes the order of a run. Toolkit code on a task
  thread reads a `steady_clock` that runs ahead with simulated time, and sleeps in simulated time.
- Tasks that hang in stepped time (`docs/stepped-time.md`, "A task that hangs"): at the step limit `Control::giveUpHung`
  parks their work from outside (`Activity::giveUp`), when `time.hung_task` says so: by default with a model whose
  `watches()` is true, so a new stock model with a watchdog in it overrides that. A wait for work to be finished goes through
  `finishWork()`, or gives up in its own loop as `settleDelivery()` does. `Activity::comeBack()` is called wherever
  a task returns from flight code to the toolkit: a new such place must call it first. The example's
  `model_set imu holds_bus 1` makes a task hang.
- Speed of stepped runs (`docs/stepped-time.md`, "How fast"): only the contender that gets the
  turn is woken (`Activity::wakeNextLocked()`), so anything new that may change who that is
  (readiness included) must call it, or `poke()` from outside; a record is turned into JSON only
  when it is recorded or a bridge client subscribes. After a change to `Activity`, `Control` or
  `Bus`, compare `fprime-wsts bench` with a `--baseline` taken before it on the same machine.
- Lockstep (`run <system> --stepped`, `WstsSystem.set_stepped/step`; phase 4 of
  `docs/stepped-time.md`): an element with `Control::lockstep()` takes a tick only when
  granted (`Control::grant`, the bridge's `advance`, which is handled outside the
  `ActionGate` and blocks its connection). The conductor (`lockstep.py`) grants each instant
  to the elements due at it, in parallel, with `expect.<link>`: what the other end had sent.
  Link messages carry the sender's `Control::elapsedNs()` (tick times period, not the
  epoch); in lockstep `LinkByteStream` holds them and `Control::onTick` delivers those sent
  before the tick's time (`Inbound::deliverDue`), each followed by `Control::settleDelivery()`
  (flight software finishes it before the next: a burst at once overflows a small queue).
  Anything new that carries bytes between elements must do the same, or two runs differ. `tests/e2e/test_lockstep.py` holds it.
- Exact replay (`docs/snapshots.md`, phase 1): an action is recorded at the tick it takes
  effect in (from outside: `m_tick + 1`; from a scenario inside a tick: `m_tick`), and in
  stepped time a scenario applies its actions between ticks (`Control::scenarioBetween`,
  under an `ActionGate` from the tick thread), as a client's were. In stepped time what only
  says how a run is driven (pause, resume, step, pace, scenarios, recordings) stays out of
  flight software (`drivenNotSimulated` and the real-time-only channels of `SimControl`):
  a replay is driven differently. Anything new that tells flight software how a run is
  driven must do the same, or a replay differs from what it replays.
- Snapshots (`snapshots.py`, `docs/user-guide/snapshots.md`): a snapshot is a run's journal
  (its recording from tick 0, the files it started with, `journal.json`) up to the pause it
  was taken at, not a process image. A restore starts the same build (SHA-256 of the
  executable) held, loads the journal as a scenario through the bridge once Python models
  are up, replays to that pause, and compares every bus record (`compare`). In a system the
  conductor grants each element the ticks it lacks (`Conductor.advance_to`). Anything new
  that gives flight software an input must come through the bridge or a scenario, so that
  it is recorded, or a restore differs; ground commands do not, and are not journaled.
- Snapshots of runs that have rebooted (`docs/snapshots.md`): the journal has every boot, after a line
  `{"op":"boot"}` each, and replays in `ReplayMode::JOURNAL`. What the `Conductor` does to a computer that goes
  down or boots is in no element's journal: it notes it (`_note`, `reboots.jsonl`) and a restore does it again
  (`_redo`, only while `_replaying`), so anything new it decides about a computer must be noted too. An
  action applied under an `ActionGate` that has had one is recorded `"together": true`, since work is
  finished between gates. What `resumeWorld` sets again is recorded `"src": "kept"` and not replayed.
- Reboots (`Wsts/Core/Boot`, `boots.py`, `docs/user-guide/reboots.md`): a reboot is a new process
  that joins the run at the current simulated time. The deployment goes down between two ticks
  (`Control::powerOff`, exit code 86) and who started it starts it again: `runner.Simulation`'s
  watcher thread, or in lockstep the `Conductor`, between two instants (`turn_over`; it finds the
  `Simulation` by its bridge address, `runner.supervisor`). What the next boot takes over is in
  `WSTS_BOOT_FILE` (`BootPage`, mapped, so that it is there after a crash; `boots._PAGE` is the same
  layout, held by `python/tests/test_reboots.py`) and `<file>.kept` (armed faults, actions that set
  something outside the computer: `staysSet`, `boots.STAYS_SET`; not those with `via`). A reset
  (all kinds of `BootKind` but `POWER_CYCLE`) leaves devices powered: `Model::save` of every model goes to
  `<file>.devices` as the process ends (`Control::saveDevices`; after a crash on `LastCall`'s thread, which
  the signal handler waits for without blocking in the kernel), and `restore()` comes after the parameters
  and what `<file>.kept` sets, before a scenario goes on. A new stock model implements both (an empty
  `save` returning true says that it holds nothing), and goes in `boots._SAVES`; a link's or relay's returns
  true. `boots.KINDS` are `BootKind`'s names. `reboot()` ends the process in the middle of the tick
  (`rebootNow`), a watchdog between two (`requestReboot`). A new action
  that sets a lasting value goes in both; new run state that a boot must take up (as pause and rate
  are) goes in `saveRun`/`resumeRun`. The peers of a link are told (`link_peer`,
  `LinkEnd::peerDown`): they drain what the computer had sent, drop what is sent to it, and both ends
  count from zero again; a new transport must implement it. In the `Conductor`, `state` holds the
  elements that are up and `down` the others, whose ticks still are instants. `Simulation.gone()`,
  not `sim.poll()`, says that a deployment has ended for good.
- Switched power (`Wsts/Core/Power`, `power.py`, `docs/user-guide/power.md`): a supply is on when its pin says so and
  it is fed (`power_feed`, a plant's), or as `power_set` holds it. `Bus::setPowered` keeps flight software from what is
  at an endpoint and address, and a lost device gets `Model::restore()` of what `save()` gave in `Power::start()`, then
  `onPower(false)`, then the actions `Control` kept (`staysSet`): so a new stock model whose `save` is empty needs an
  `onPower`, and a new kind of transaction must ask `Endpoint::dead`. Edges of input pins that follow come from
  `Power::onTick`, never inside flight software's own pin write. A computer on a supply (`power` of an element) is a
  supply without devices of the element whose pin it is: `status` and `advance` carry `power.<supply>`,
  `power_cuts.<supply>` and `power_down.<supply>`, by which `Conductor._switch_power` between two instants, or in real
  time `SystemSimulation._watch_power`, cuts it (`Simulation.cut_power`) and boots it again. Its pins being low,
  a computer that is down switches what it powers by `power_down`.
- Storage faults (`Wsts/Core/Storage`, `Bus::file...`, `docs/user-guide/storage.md`): the target of a fault is `file:<pattern>`
  or `file:<pattern>:open`, matched against the canonical flight path (`aimedAt` in `Bus.cpp`). `Wsts/Os/SimFile`,
  `SimFileSystem` and `SimDirectory` ask on every operation, only while `Bus::filesFaulted()`: a new operation there must
  too, and must tell `fileGrow`/`fileFreed` what it takes or gives back and `Storage` what it leaves unsynced, syncs, renames or removes.
  An `Os::File` has no room for more than a descriptor (`FW_HANDLE_MAX_SIZE`), so what an open file is called is in
  `Storage`, by descriptor. `full` keeps what still fits in the armed fault's `arg`, which `keepFaults` hands to
  the next boot. What was last synced is in `<boot file>.unsynced/` as it changes, and the next boot puts it back
  (`Storage::rollBack` in `resumeWorld`), so that it does not matter how the process ended. `cut_off` calls
  `Control::rebootNow` on the flight thread, in the middle of a handler.
- Plants (`dynamics.py`, `docs/dynamics.md`): a dynamics simulator named under `dynamics` is
  stepped by the lockstep `Conductor` before each instant (`_couple`): inputs given by queries
  (`gpio_get`, `model_get`, `reg_get`, not recorded), the plant stepped to the instant's time,
  the outputs that changed written, each action marked `"via": <plant>`. Writes and reads ride in
  the element's grant (`advance` with `actions` and `queries`: R1, `docs/dynamics.md`), and go as
  requests of their own only where a grant cannot carry them (then an element written to is
  read again: an edge runs a handler that may send on a link). In lockstep, what a link sends
  while an action holds the gate is stamped with the next tick's time (`Control::sendTimeNs`), or
  a receiver granted at the same instant takes it or not as the host's timing falls: anything new
  that sends between elements must stamp with it too. Anything new that gives a plant's values to flight software must be a
  bridge action, or a run is not journaled. A plant must be deterministic; the example's Python
  plant and its FMU (`plants/thermal_fmu`, `-ffp-contract=off`) compute the same bits, and
  `tests/e2e/test_dynamics.py` holds that their runs record the same bytes. A plant runs only
  in stepped time: a single deployment with plants is conducted as a system of one
  (`runner.conduct_deployment`). A snapshot keeps each plant's trace; a restore re-drives the
  plants along it during `advance_to` (`Conductor.shadow_plants`, `end_shadow`: each exchange
  compared to the bit, nothing written, `PlantMismatch` at the first that differs) and the same
  conductor couples on: a restore that hands a run to a new conductor loses the plants' state.
  In lockstep `Control::awaitTick` looks for due scenario actions again after a grant, before
  taking the tick: a journal started while the tick thread waits must not be a tick late. The
  `socket` and `fortytwo` plants run processes of their own (started in `start`, logs in the run's
  log directory); CI has no 42, so `python/tests/fortytwo/fake42` speaks its protocol, and
  `WSTS_42=<42's directory>` runs `test_fortytwo.py` against 42 itself. The
  example's plant sits at 21.5 C until the heater is on: e2e tests that use the
  sensor, the FPGA temperature or the switch in lockstep see it.
- VxWorks API shim (`Wsts/VxWorks`, `shims: [vxworks]`): `OK`, `ERROR`, `NO_WAIT` are
  enumerators, not macros, as `fprime-vxworks` makes them (F´ headers use the names). Its
  headers are found only when the manifest names the shim: the header index of `generate`
  leaves `Wsts/VxWorks/include` out otherwise, so `check-host` reports them missing and
  `generate` warns. A give or send hands the object to the first waiter itself. Whatever
  wakes a waiter `Activity::begin()`s a piece of work for it, which the woken thread
  `hold()`s until it blocks again (`releaseHeld()`: the shim's blocking calls, the counting
  queue's blocking receive, thread exit). Only task threads hold (`setTaskThread()`, set by
  `Wsts_Os_Task` and the shim): for any other thread the piece ends at once. Never touch the
  turn (`Activity::enter`, `awaitTurn`, `poke`) with the kernel's mutex held: the turn asks
  waiters whether they are ready under its own mutex, and they take the kernel's.
- Zephyr (`Wsts/Zephyr`, `docs/zephyr.md`): flight topologies cycle the timer in `while (1) timer.cycle()`, so
  `main()` never returns. `SimTick::cycle()` takes one tick; `start()` handles SIGINT and SIGTERM where
  flight software does not, and `cycle()` then ends the process between two ticks (`Control::endProcess`). The shim's
  headers define no macro that a flight or toolkit class uses as a name (`GPIO_INPUT` is an enumerator). A
  platform's `register_fprime_<platform>_deployment()` is read as `register_fprime_deployment()`
  (`fpp.deployment_function`), and `set(FPRIME_...)` before it is carried over (`flight_cmake.deployment_settings`).
- Without an operating system (`Wsts/Core/MainLoop`, `docs/samd.md`): flight software runs on the thread of its main
  loop alone, once a timer has called `MainLoop::start()`. A thread of the simulation that calls flight code itself
  (`Wsts.SimControl`: events, telemetry, responses) does it within a `MainLoop::Aside`, while the loop sleeps, and never
  around `Control::exec`, which may wait for a tick. A surrogate that would run flight code when something
  arrives (`SimByteStream`, `SimGpio`) hands it over with `MainLoop::post()`: a new one must too. The shim is macros
  of the assembler (`wsts-cortex-m.h`, in front of every source): the compiler does not know that `wfi` calls
  anything, so `wstsWfiEntry` keeps every register on x86-64, i386 and aarch64. `samd.py` writes the pin definitions
  that sources name. `flight_cmake.off_host()` leaves out what is under a comparison of `FPRIME_PLATFORM` with another
  platform, and `restricted_from_host()` goes by position: `restrict_platforms()` returns from the file it is in.
- Memory of a chip (`Wsts/Core/Memory`, `Wsts/Heap`, `memory.py`, `docs/user-guide/memory.md`): with `memory` in the manifest
  flight code is compiled with `-finstrument-functions`, and `__cyg_profile_func_enter/exit` keep a shadow stack in the
  chip's frame sizes, from `wsts-logs/memory.table`, which the runner writes from the `.elf` at each start (`WSTS_MEMORY`). So its
  settings need no rebuild, and `generate` never reads the `.elf`: the report is the same without it. Toolkit code that
  flight code calls and that is not on the chip runs within a `Memory::Outside`, or it is counted; anything reached from
  the hooks or the heap's wrappers may not allocate outside one either (it would come back to them). An overflow ends the
  process with `Memory::EXIT_CODE` (87), which `memory.py` repeats. `tests/chip` belongs to the commits in
  `tests/release/samd.sh`: make it again when they move.
- Speed of a chip (`Wsts/Core/Processor`, `processor.py`, `docs/user-guide/processor.md`): with `cpu` in the manifest every
  basic block of the main thread calls `__sanitizer_cov_trace_pc`, a step; `Wsts/Core` is compiled without (it would call itself,
  and be slow). `wsts-logs/cpu.table` (`WSTS_CPU`) says what a step takes and whose each function is: the simulation's do
  not count, so that two runs count the same. `tick_us` is divided by the steps of an ordinary tick, which a run of its own
  counts (`ordinary_steps`, kept in `wsts-cpu.json` beside the executable). `MainLoop::take` ends a pass, takes the ticks that came
  meanwhile and begins the next one as late as it is. What gives flight software a clock adds `Processor::aheadNs()`, which
  is 0 on every other thread. `tests/chip/cycles.json` has the same ticks of the real program in an emulator.
- Flight software's wall clock (`Wsts/Os/HostClock.cpp`, `docs/user-guide/control.md`): a
  deployment links `Wsts_Os_HostClock` whole, whose `INTERFACE` link options `--wrap` the C
  library's clock calls and `std::chrono::system_clock::now`. Setting `CLOCK_REALTIME` moves
  `Control`'s offset (`setFlightTimeNs`, `shiftFlightTime`), never the host's clock, and
  `Control::flightTimeNs()` (the host's clock or simulated time, plus the offset) is what every
  reading gives; absolute time-outs go through `Control::hostDeadlineNs`. The process drops
  `CAP_SYS_TIME` before `main`. Simulated time, `elapsedNs()` and links are never moved by the
  offset. `--wrap` renames every reference in the link, toolkit code included: simulation code
  that needs the host's own clock calls `Control::hostRealtimeNs()` (or a monotonic clock), and a
  new wrapper goes in the list of `Wsts/Os/CMakeLists.txt` too. `Wsts.SimTime`'s
  `SetCurrentTime`/`set_epoch` keep an epoch of the component, as `Svc.OsTime` does.
- Flight software's `reboot()` (`Wsts/Os/HostReboot.cpp`, wrapped as the clock calls are; `rebootLib.h` and
  `sysToMonitor` of the VxWorks shim): resets the simulated computer (`Control::rebootNow`) or, for a halt or
  power off, ends the deployment (`switchOff`). The process drops `CAP_SYS_BOOT` too, so that a call the
  linker does not see cannot reach the host.
- A simulation project pins the toolkit as a git submodule, `lib/fprime-wsts` (`toolkit.py`,
  added by `init` and `survey.py --starter-dir`). The generator writes paths relative to the
  toolkit that runs (`TOOLKIT_ROOT`), so `cli.main` hands a command on such a project to the
  pinned toolkit's package (`toolkit.delegate`, same Python, `WSTS_PINNED_TOOLKIT` set) when it
  is not the one running. A command that works on a simulation project goes in `cli.TARGETS`.
  A toolkit checkout inside a walked directory is never read as part of it
  (`fpp.is_toolkit_checkout`): a new directory walk must skip it too.
- `init` links the submodule's `.claude/skills/*` into the simulation project (`toolkit.link_skills`),
  so the skills run there as well as in a clone. Their text calls the checkout they are part of
  "the toolkit" and never assumes the current directory is it, or that its `lib/` is checked out;
  their scripts find it from `Path(__file__).resolve()`.
- `pip install` without `-e` makes a package that carries `Wsts/`, `catalog/`, `schemas/` and
  `library.cmake` in `fprime_wsts/_toolkit` (`python/setup.py`; `TOOLKIT_ROOT` is that directory
  then), with the commit it was built from in `source.json`: git's, or the one GitHub writes into
  `python/.git_archival.txt` of an archive. `init` pins that commit. Anything the toolkit reads at
  run time from outside `python/` goes in `CARRIED` of `setup.py`; `lib/` is not there, and
  `TOOLKIT_ROOT` may be in no git repository, or in somebody else's (`toolkit.built_from`).
  `python/tests/test_package.py` holds it.
- A simulation project may hold other projects (its flight project, those of a system's other
  elements, as submodules; `docs/user-guide/systems.md`). `fpp.other_projects` says which directories
  of it are not part of the build of the element being generated: a new walk of a simulation root
  must take it as `skip`. Only a simulation root is judged (a deployment inside a flight project may
  have a `settings.ini`). `toolkit.other_pins` notes elements whose project pins another toolkit
  commit; it is a notice, not in the report, which must be the same on every machine.
- `Wsts/Core/Signal.hpp` and `python/fprime_wsts/signals.py` are one language and must give the
  same values: change both, and the values `SignalTest` and `test_signals.py` share. A signal is
  evaluated at `Control::elapsedNs()` (never the host clock), and random ones hash the seed and
  the instant, so stepped runs stay identical.
- Each register a manifest gives `Wsts::RegisterMapI2c` or `Wsts::RegisterFile` is a channel of
  `wstsModelTlm`, a `WstsAdapted.ModelTelemetry` written per deployment (`model_tlm.py`), at the
  set-up anchor's base ID + 0x800 (inside the anchor's block, which has no IDs of its own).
  `Wsts.SimControl` publishes it with its own telemetry (`Control::addTelemetrySource`): it has
  no thread, and with `control: false` it is not generated.
- `wstsModels`, a `WstsAdapted.ModelControl` written per deployment (`model_cmd.py`, at the set-up
  anchor's base ID + 0x400), has `MODEL_SET` with the model as an enumeration of the deployment's
  models (and `ground_relay`), `WstsAdapted.<Deployment>Models`: named per deployment, since the
  merged dictionary of a system takes one definition per type name. It is the `model_set` action,
  as `wstsControl.MODEL_SET` (text) is. Not generated without models or with `control: false`; left
  out with a warning where the command dispatcher has no room (`check_capacity`'s `extra_opcodes`).
- `wstsEndpoints`, a `WstsAdapted.EndpointControl` written per deployment (`endpoint_cmd.py`, at the
  set-up anchor's base ID + 0x500), has `wstsControl`'s commands that name an endpoint with the
  endpoint as an enumeration per kind (`<Deployment>FaultTargets` with `<endpoint>:irq`,
  `ByteStreams`, `PacketEndpoints`, `GpioPins`, `I2cBuses`, `RegisterBlocks`); a command only where
  there is an endpoint of its kind (an FPP enumeration needs a constant). The forwarded commands of
  `forward.py` take the same enumerations of the other element's deployment, from its report's
  `endpoint_kind`. Without dispatcher room, generated command components are dropped in the order
  `wstsEndpoints`, `wstsModels`, forwards. A new action that names an endpoint goes in
  `endpoint_cmd.COMMANDS` too.
- Commands for an element the GDS does not reach (`forward.py`, `docs/systems.md`): the ground
  element of a system gets a `WstsAdapted.<Element>Element` (`wsts<Element>`, in `wstsControl`'s
  block from + 0x100) per element with `gds: false`, whose commands are that element's actions,
  sent to its bridge by `Wsts::ElementClient` (`WSTS_ELEMENT_BRIDGES`, set by the runner), never
  over a flight link. `generate_system` generates the ground element last, with the other
  elements' models from their reports (`manifest.forwards`). The command blocks the ground
  element's dispatcher until the other element answers (5 s at most); in lockstep the other
  element takes the action between two ticks. Its channels (`Reachable`, `Tick`, the element's
  endpoint traffic) are read from the element's bridge when `wstsControl` publishes, in real time
  only: in stepped time they would depend on the host. A new action an operator would use on such
  an element goes in `forward.COMMANDS` (or `endpoint_cmd.COMMANDS`, which both use) too.
- `wstsTlm`, a `WstsAdapted.SimTelemetry` written per deployment (`sim_tlm.py`, at `wstsControl`'s
  base ID + 0x800), has a channel group per bus endpoint, the timing and each link (`telemetry` in
  the manifest turns groups off). In stepped time it must write the same bytes in two runs (a
  system's telemetry crosses its links): rates use simulated time, and what depends on the host's
  clock (`Speed`) is written in real time only.
- A bridge client's devices leave the bus with it (`detachI2c`/`detachSpi` of its own), never
  the endpoint's others; a register block or a packet node it stood in for answers again
  (`replaceRegister`, `replacePacket`).
- Packets (SpaceWire, `docs/user-guide/spacewire.md`): `Bus::packetSend` routes as routers do
  (path addresses 0-31 consumed, the logical address 32-255 picks the `PacketDevice`, which
  receives from that byte on; `PACKET_ANY_ADDRESS` takes the rest). A node answers during the
  send through its `PacketSink`, as byte stream models do. `simulators.endpoint_kind` calls a
  surrogate with `bufferIn` and `bufferOut` a packet endpoint. `Wsts::rmapCrc` and
  `Components/SunSensor`'s CRC must agree with ECSS-E-ST-50-52C (table `00 91 E3 72`).
- Ground relay (`ground_relay`, `Wsts/Core/GroundRelay`): the device on the endpoint of a ground
  link's surrogate, connecting to the GDS (`WSTS_GROUND_ADDRESS`, set by `run --gds`). Uplink is
  an `inject_bytes` action with `via: ground` under an `ActionGate` (recorded `src: ground`,
  journaled); downlink is held up to `backlog` while no GDS is connected, so the GDS reads the
  stream from its first byte. Flight software never sees whether a GDS is there. A restore sets
  `WSTS_GROUND_HOLD_TICK`: no uplink up to the snapshot's tick. It is stopped in the anchor's
  `stopTasks` phase after `Control::beginStop()`: from there an `ActionGate` neither waits nor
  holds, since an action applied while tasks wind down would wait for work none finishes (FPP
  orders that phase's code by instance name, so some tasks are already told to exit). With
  `ground_relay.model` a model is the flight side of the relay's endpoint (`Wsts::GroundPort`,
  given `ground_endpoint`); `examples/mission-sim/Models/Transceiver` is the example.
  The relay's link (`uplink_bps`, `downlink_bps`, `downlink_buffer`, `passes`; parameters of the
  model `ground_relay`, so `model_set` changes them as an action) is paced by a thread of its own
  in `Control::elapsedNs()` (what flight software sends is dropped or not by simulated time). Bit and burst
  errors are faults (`bit_errors`, `burst_errors`: `Bus::applyErrors`, seeded by endpoint and
  fault id, counted in bits or bytes across sends). The GDS decodes downlink slower than an
  unpaced stepped run makes it: `tests/e2e-radio` holds the run to real time (`set_rate(1)`).
- Bus links (`kind: bus`, `Wsts/Core/LinkBus`): one master end and a list of board ends, made of
  a stream link per board named `<bus>.<board element>`. A board's end is a plain
  `LinkByteStream`; the master's is a `LinkBus` that sends on every branch. `wsts-system.json`
  describes each branch under `links` (`"bus"`) and the bus under `buses`, so the conductor,
  status, telemetry and scenarios need nothing of their own; faults on `<bus>.<board>` act at
  the board's end, on `<bus>` at the master's (`WstsSystem.resolve`), and `wait: any` changes
  only `links_expected_up`. Anything that reads `links` of a description sees branches.
- Link timing (`baud`, `latency_ms`, `tx_buffer`; `Wsts/Core/LinkTiming`): the sender stamps each
  message with the times it is on the line and has arrived at (`LinkTimer::plan`), the receiver
  holds it until then (`LinkInbox`). In lockstep the stamps are simulated time
  (`Control::sendInstantNs`), else the host's `CLOCK_MONOTONIC` read by system call (a task's own
  runs ahead), since elements' tick counts agree only in lockstep. All three transports use both
  classes and `LinkHeader`: a new one must too. A bus's ends log what they send in a shared file
  (`LinkLine`, `<bus>.line` in the link directory); the receiver looks for overlaps when it
  delivers, which in lockstep is after every tick that could have sent one. So `sendTimeNs` must
  never be before an instant others may already be taking (`m_grantTaken`). A link with timing is
  registered as the model `link.<name>`, so `model_set` changes it. New keys go in
  `system.TIMING_KEYS`, the schema, `manifest.describe_timing` and `LinkTimer`.
- Slowed tasks (fault kind `slow` on `task:<name>`; `docs/user-guide/control.md`, "Slow tasks"): the counting queue
  calls `Control::spendTaskTime` between taking a message and handling it. In stepped time the task becomes a
  `Sleeper` with `job` set, which waits for one simulated processor (`runProcessorLocked`: most urgent first,
  preempting), so delays and jobs wake in one order. Zero-cost messages of less urgent tasks wait too. Priorities
  come from `Os::Task::start`; `setLowestPriorityFirst` is generated for VxWorks (`generate.lowest_priority_first`,
  `time.highest_priority`). A new task of the simulation with a queue must be named to
  `Control::addSimulationTask` in the generated set-up, or a slowed flight task holds it up.
- Merged messages (`merge_messages`, `LinkInbox::reads`): the receiving end of a `bytestream` link joins
  what is due into reads of at most `read_size` (the surrogate's `chunk`), as TCP does. In lockstep that is all
  that is due at a tick, and each read is followed by `settleDelivery()`. A link that has the key, true or
  false, is registered as the model `link.<name>`. The example has it `false`, and its hubs
  do not need it so: their messages travel in F´ frames (`docs/systems.md`, "Framing a hub"). `survey.bytestream_role`
  tells such a hub from a ground link, which has the same components, by the hub's driver ports.
- `SimByteStream` in place of a socket driver (its topology code calls `configure()`) reports `ready` again two
  ticks after a send that failed, as the driver does when it has connected again: `Svc.ComStub` sends nothing before.
- `I2C_ANY_ADDRESS` (`address: any`): the device for the addresses of an endpoint that have none.
- `Bus` counts traffic per endpoint and per I2C address or register offset in `emit()`
  (`traffic()`, the bridge's `bus_stats`, `status --bus`, `final_status.bus_traffic`). A record
  is `unanswered` when nothing answered (no device, none at the address, `NO_DEVICE`); it is not
  recorded. A new transaction path must go through `emit()` and set it, and `Control::onRecord`
  posts `UNANSWERED` once per endpoint and address.
- `fidelity.py` and `drift.py` read the report: a new report key that says what is simulated
  goes into the inventory's endpoints or gaps, and into the drift comparison (an area of
  `diff_reports`; anything not compared there shows as "other changed"). Substitutions
  carry `endpoint_kind`, so that a reader knows what an endpoint without a model gives.
- Generating keeps `build-*`, `wsts-logs/`, the host check's files and a `files.sandbox`
  inside the generated directory (`generate.sandbox_top`; a sandbox may not be named as
  something `generate` writes); `--check` skips them too.
- A flight name a manifest depends on and the topology lacks leaves out what depends on it, not
  an error (one manifest for several flight branches): `generate` raises `fpp.MissingFlightName`
  with the entry where it used to raise, `_generate` drops the entry (`drop_entry`: a device takes
  its simulator and that simulator's connections, devices and clocks with it) and plans again, and
  the report lists it under `skipped`. A new check that rejects a missing flight name must raise
  `MissingFlightName` with its entry; names the simulation project owns stay `WstsError`. `--strict`
  and `requires` make the miss an error, with the message it always had. Leaving out must give
  what the manifest gives with those entries taken out by hand (`tests/test_lenient.py`).
- A new action goes in `Control::dispatch`, then `SimControl.fpp`/`.cpp`, `bridge.py`,
  `docs/reference.md`, and a test at each level.
- The MCP server's tools answer with JSON, and a failure an agent can act on is
  `{"error": ...}` (`mcp_server.answer`), not a protocol error. Its tools block in a worker
  thread; anything they wait on has a timeout. The GDS client's threads are not daemons:
  `serve()` ends the process with `os._exit` after closing the session.

## Using a simulation in a development loop

```bash
fprime-wsts run <generated dir> --gds --duration 30 --json
```

starts the deployment and a headless GDS, runs for 30 seconds, and prints a JSON summary
(exit code, final tick, bus counters, log directory). Exit status is non-zero if the
deployment exits on its own; if it stopped on an F´ assert, the summary has
`assert: {file, line, instances}` and the kept instance to substitute is named. Logs: `<generated dir>/wsts-logs/sim.log` and `gds.log`.

While a run is up, `fprime-wsts status <dir>` prints where it is and `fprime-wsts ctl <dir> <op>
field=value …` sends one action through the bridge (`--element` for one element of a system).
`--auto-ports` (`--wsts-auto-ports` in pytest) takes free ports for the bridge and the GDS, so
runs do not collide; the addresses in use are in `wsts-logs/wsts-run.json` while it runs.

For a GDS you can open in a browser (a human, or a browser-automation agent), use
`--gds-gui` instead of `--gds`: fprime-gds then serves its web UI on `--gds-gui-port`
(default 5000) at `--gds-gui-addr` (default `127.0.0.1`), and `fprime-wsts run` prints the
URL and reports it as `gds_gui` in `--json`. The GDS is otherwise the same one.

An agent with MCP can use the same through tools: `fprime-wsts mcp` (registered in
`.mcp.json`; `pip install -e './python[mcp]'`) builds, starts and stops runs, acts through
the bridge, sends commands and reads events and telemetry through the GDS
(`docs/user-guide/agents.md`, "The MCP server"). A new bridge action gets a tool there too
when an agent would use it directly; otherwise the `action` tool reaches it.

For closed-loop checks use pytest with `-p fprime_wsts.pytest_plugin`: the `wsts` fixture is
an `WstsBridge` (faults, injection, GPIO, status), and fprime-gds's `fprime_test_api`
fixture sends flight commands and asserts on events and telemetry. `tests/e2e/` shows the
patterns, including record and replay.

For a system of several elements (see `docs/systems.md`) the same command takes the system
directory, for example `examples/mission-sim/wsts/Mission`: every element starts, logs go to
`wsts-logs/<element>/`, and `--gds` uses the merged dictionary. In pytest use
`--wsts-system <dir>` and the `wsts_system` fixture; `wsts_system["payload"]` is one
element's `WstsBridge` (`tests/e2e/conftest.py`).

Things that surprise:

- Telemetry channels are downlinked about once a second with the latest value only; a
  free-running model can overwrite an injected value before it is seen.
- While the simulation is paused the flight rate groups, and so downlink, are stopped. In
  the example, pausing Payload alone does not stop its events: they go through the hub to
  Cdh, which keeps running.
- Events from Payload arrive late through the hub: one from before a `clear_histories()`
  can still turn up after it.
- Elements of a system keep separate tick counts and rates, and a pause reaches them one
  after another.
- `fprime-gds` will not start over an existing log directory; `fprime-wsts run` clears its own.
