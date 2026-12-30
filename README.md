# F' Workstation Test Set (WSTS)

A Workstation Test Set (WSTS) toolkit for [F´](https://fprime.jpl.nasa.gov/): it runs
flight software on a developer workstation against simulated hardware. It takes an
existing F´ deployment and produces a new deployment that runs natively on a Linux host,
with the hardware-facing components replaced by simulation surrogates. The flight
deployment is not modified, and it does not have to target Linux: a VxWorks deployment
converts the same way.

The name comes from the Workstation Test Set used on the Mars Science Laboratory mission,
the software-only test environment that is the spiritual ancestor of this idea.

It is meant for integration testing in CI, closed-loop development by people or agents,
and systems and operations testing.

## How it fits together

Every piece of a simulated deployment comes from one of four places, and the diagrams in
these documents colour them the same way:

| | Comes from | Examples |
|---|---|---|
| 🟦 | **Flight software**, used unchanged | project components, `Main.cpp`, topology code, the F´ framework |
| 🟩 | **fprime-wsts**, the same for every project | stock surrogates, bus, control core, bridge, stock device models, the generator |
| 🟧 | **Generated** by `fprime-wsts generate` | patched topology model, `WstsSetup.cpp`, `WstsCompat.hpp`, build files, fidelity report |
| 🟪 | **Written by you** for your project | manifest, project surrogates and catalogs, device models, scenarios, tests |

A simulated deployment is one Linux process. Flight software runs as in flight down to
the driver ports; below them, surrogates hand each transaction to the WSTS bus, where
faults are applied, traffic is recorded and device models answer:

```mermaid
flowchart TB
  gds["F´ GDS"]:::external
  client["Tests, scripts, agents,<br/>Python device models"]:::user
  scenarios["Scenario files"]:::user

  subgraph proc["Simulated deployment: one Linux process"]
    fsw["Flight components and topology code<br/>(ground link kept real)"]:::flight
    glue["Generated topology wiring and set-up<br/>patched FPP, WstsSetup.cpp, WstsCompat.hpp"]:::generated
    surr["Stock surrogates<br/>Wsts.SimI2c, SimSpi, SimGpio, SimByteStream"]:::toolkit
    psurr["Project surrogates"]:::user
    tick["Wsts.SimTick"]:::toolkit
    ctl["Wsts.SimControl"]:::toolkit
    bus["Wsts bus<br/>fault table, recorder"]:::toolkit
    models["Stock device models"]:::toolkit
    pmodels["Project device models"]:::user
    core["Control core<br/>run state, ticks, scenario player"]:::toolkit
    bridge["Socket bridge"]:::toolkit
  end

  gds <-->|"TCP, flight dictionary<br/>plus WSTS entries"| fsw
  fsw -->|"Drv.I2c, Spi, Gpio,<br/>ByteStream ports"| surr
  fsw -->|"project driver ports"| psurr
  tick -->|"cycles rate groups"| fsw
  tick -->|"each tick"| core
  fsw -->|"SIM_* commands"| ctl
  ctl --> core
  surr --> bus
  psurr --> bus
  bus --> models
  bus --> pmodels
  glue -.->|"binds endpoints,<br/>attaches models"| bus
  scenarios --> core
  core -->|"faults, injection"| bus
  bridge --> core
  bus <-->|"observation,<br/>remote models"| bridge
  client <-->|"JSON over TCP"| bridge

  classDef flight fill:#dbeafe,stroke:#1d4ed8,color:#0b1f4d
  classDef toolkit fill:#dcfce7,stroke:#15803d,color:#052e16
  classDef generated fill:#ffedd5,stroke:#c2410c,color:#431407
  classDef user fill:#f3e8ff,stroke:#7e22ce,color:#3b0764
  classDef external fill:#f1f5f9,stroke:#64748b,color:#0f172a,stroke-dasharray:4 3
  style proc fill:none,stroke:#94a3b8,color:#475569
```

The simulated deployment is built from an overlay project that the generator writes next
to (or outside) the flight project. The flight project is only read:

```mermaid
flowchart LR
  subgraph flight["Flight project (read only)"]
    ftop["Topology model and code<br/>Top/*.fpp, *Topology.cpp, Main.cpp"]:::flight
    fcomp["Components, F´ framework"]:::flight
  end
  subgraph yours["Simulation sources (yours)"]
    man["wsts.yaml"]:::user
    pcode["Project catalogs,<br/>surrogates, device models"]:::user
  end
  subgraph kit["fprime-wsts"]
    cat["Surrogate catalog"]:::toolkit
    gen["fprime-wsts generate"]:::toolkit
    lib["Wsts library<br/>Core, Drv, Svc"]:::toolkit
  end
  over["Overlay project wsts/&lt;Deployment&gt;/<br/>patched FPP, WstsSetup.cpp, WstsCompat.hpp,<br/>CMake files, fidelity report"]:::generated
  exe["Simulated deployment<br/>(Linux executable)"]:::neutral

  ftop --> gen
  man --> gen
  cat --> gen
  pcode --> gen
  gen --> over
  over -->|"fprime-util build"| exe
  ftop -.->|"Main.cpp and topology<br/>code compiled as is"| exe
  fcomp -.-> exe
  lib -.-> exe
  pcode -.-> exe

  classDef flight fill:#dbeafe,stroke:#1d4ed8,color:#0b1f4d
  classDef toolkit fill:#dcfce7,stroke:#15803d,color:#052e16
  classDef generated fill:#ffedd5,stroke:#c2410c,color:#431407
  classDef user fill:#f3e8ff,stroke:#7e22ce,color:#3b0764
  classDef neutral fill:#ffffff,stroke:#334155,color:#0f172a
  style flight fill:none,stroke:#94a3b8,color:#475569
  style yours fill:none,stroke:#94a3b8,color:#475569
  style kit fill:none,stroke:#94a3b8,color:#475569
```

Most projects write only the manifest and, where the stock models are not enough, a few
device models. [docs/design.md](docs/design.md) has more detailed diagrams of each part.

## What you get

- **Device simulators as F´ components**: simulators a project already has as components
  are added to the simulated topology from the manifest and put behind a bus endpoint with
  the adapter for its kind (`Wsts.BusByteStreamDevice`, `BusI2cDevice`, `BusSpiDevice`,
  `BusGpioDevice`), with their own commands, telemetry and scheduling.
- **Surrogate components** for the standard driver interfaces: `Wsts.SimByteStream` (UART),
  `Wsts.SimI2c`, `Wsts.SimSpi`, `Wsts.SimGpio`, `Wsts.SimTick`, and `Wsts.SimSpaceWire` for
  SpaceWire drivers. They are ordinary F´ components, and projects write their own the same
  way.
- **Memory-mapped registers**: `Wsts.SimRegister` takes the place of a project's register
  interface component, so drivers of FPGA blocks and SoC peripherals run as in flight
  against a model of the registers and their interrupts.
- **Device models to start from**: stock models (register maps, scripted serial devices,
  register blocks) whose registers take signals of simulated time (`sine`, `ramp`, `noise`,
  …) and appear as telemetry channels, and `fprime-wsts new-model` (or `init --models`) for a
  model of your own that builds and answers from the first run.
- **`fprime-wsts generate`**: finds the hardware instances in a topology, retypes them to
  surrogates, wires in the WSTS control component, and writes a buildable overlay project.
  Hand-written topology code is reused unchanged.
- **Simulation control**: pause, resume, stepping by ticks and time scale; fault injection on any bus endpoint, task
  or file; direct input/output injection; scenario files; recording and replay. The same actions are
  available as F´ commands (`Wsts.SimControl`, with its own events and telemetry), over a
  socket bridge, and in scenario files. Telemetry generated per deployment shows each bus
  endpoint's traffic (and what nothing answered), the run's timing and each system link.
- **A builder, a launcher and a Python client** for tests and agents: `fprime-wsts build`, `fprime-wsts run`, the `WstsBridge`
  class, and pytest fixtures.
- **Multi-computer systems**: several deployments run as one simulated system, with the
  UART, Ethernet, GPIO or multi-drop links between them carried by WSTS, one GDS on a merged
  dictionary, and faults on the links. See [docs/systems.md](docs/systems.md).
- **Repeatable runs** (experimental): in stepped time two runs record the same bytes, a run
  can be [snapshotted](docs/user-guide/snapshots.md) and restored, and a
  [dynamics simulator](docs/user-guide/dynamics.md) can close the loop between actuators and
  sensors.
- **A fidelity report** for every generated deployment, stating what was replaced and what
  the simulation does not reproduce.

## Install

Requirements: Linux, git, a C++ compiler, Python 3.10 or later with `venv` (CMake and the F´
tools come with the `pip install` below). On Ubuntu or Debian:
`sudo apt install build-essential git python3-dev python3-venv`.

In a virtual environment:

```bash
pip install "fprime-wsts[fprime] @ https://github.com/vincewoo/fprime-wsts/archive/refs/tags/v0.3.0.tar.gz#subdirectory=python"
```

Leave `[fprime]` out in an environment that has your project's F´ tools already.
[Installation](docs/getting-started/installation.md) has the details, and
[Your own flight project](#your-own-flight-project) is the next step.

## Try the example

The example is in the repository, so this takes a clone:

```bash
git clone --recurse-submodules https://github.com/vincewoo/fprime-wsts.git && cd fprime-wsts
```

```bash
python3 -m venv venv && . venv/bin/activate
```

```bash
pip install -r lib/fprime/requirements.txt -e ./python
```

Or open the repository in its dev container (`.devcontainer/`, for VS Code or Codespaces),
which does all of this when it is created
([Installation](docs/getting-started/installation.md#or-open-it-in-a-dev-container)).

The main example, *Mission*, uses nearly every part of the toolkit
([examples/README.md](examples/README.md) maps each feature to where it is, and describes a
second, smaller example of boards on a shared serial line). It is the flight software of a
spacecraft with two computers joined by an F´ `GenericHub`:

```
ground  <--TCP-->  Cdh (VxWorks)  <==hub over Ethernet==>  Payload (Linux)
```

- `examples/mission` is the flight project. `Cdh` is a VxWorks downloadable kernel module
  with no `main()`, driven by a watchdog timer; its serial sensor and UART driver are
  inside a subtopology of a project library, and the project overrides configuration of
  that library and of the framework. `Payload` is a Linux single-board computer with an
  IMU and a power monitor on I2C, a converter on SPI, a serial sensor, a heater pin, an
  over-temperature switch, an FPGA block behind registers and a sun sensor on SpaceWire. It
  has no ground link of its own.
- `examples/mission-sim` is its simulation project, which only reads the flight project.
  It holds the system manifest, a manifest per computer, and all simulation code: device
  simulators written as F´ components, a model on a 125 Hz clock of its own, a mirror
  surrogate, a device model, a vendored library and configuration overrides of its own.

Generate the simulated system, build both computers and run it:

```bash
fprime-wsts generate examples/mission-sim/wsts-system.yaml
```

```bash
fprime-wsts check-host examples/mission-sim/wsts/Mission
```

```bash
fprime-wsts build examples/mission-sim/wsts/Mission
```

```bash
fprime-wsts run examples/mission-sim/wsts/Mission --gds
```

`check-host` lists what the build needs from the workstation that the flight toolchain's
sysroot would have provided (system headers, libraries, packages, SDK files), before
anything is compiled. `generate` prints a summary of the same.

Both computers start, the hub link comes up, and one GDS commands either of them with the
merged dictionary. Add `--gds-gui` for the GDS's browser GUI instead of the headless GDS;
`fprime-wsts run` prints its URL (`http://127.0.0.1:5000/` by default). No VxWorks toolchain
is involved at any point.

### Your own flight project

```bash
fprime-wsts init https://github.com/my-org/my-mission.git --ref v1.2.0
```

This writes a simulation project, `my-mission-sim`, with starter manifests, the flight software at
that tag and this toolkit, both as git submodules. `--models` adds a device model to start from for
every bus endpoint. Later, `fprime-wsts flight my-mission-sim --ref v1.3.0` moves it to another
release, and `--sandbox ../my-mission` reads the flight software from a checkout you are developing
in. The computers of a system can each be at
[a version of their own](docs/user-guide/systems.md#computers-on-different-flight-software-versions), and
`fprime-wsts add-element my-mission-sim <repository>`
[adds a computer](docs/user-guide/systems.md#adding-a-computer) later. The
[user guide](https://vincewoo.github.io/fprime-wsts/) takes it from there.

## Driving a simulation

From Python (tests, scripts, agents):

```python
from fprime_wsts.bridge import WstsBridge

with WstsBridge("tcp:50101") as sim:                   # the Payload computer
    sim.subscribe()
    sim.fault_set("i2cBus", "error", arg=3, count=5)    # five failed I2C transactions
    sim.inject_text("sensorUart", "$TEMP,48.0\n")       # bytes "from the device"
    sim.gpio_force("switchPin", True)                   # drive an input pin
    sim.advance(20)                                     # wait 20 simulation ticks
    print(sim.gpio_get("heaterPin"), sim.status())
```

From a shell, while it runs:

```bash
fprime-wsts ctl examples/mission-sim/wsts/Mission --element payload fault_set endpoint=i2cBus kind=error arg=3 count=5
```

From the ground system, with the commands on the `wstsControl` instance: `SIM_PAUSE`,
`SIM_RESUME`, `SIM_STEP`, `SIM_SET_STEPPED`, `SIM_SET_RATE`, `FAULT_SET`, `FAULT_CLEAR`, `INJECT_BYTES`, `INJECT_TEXT`, `INJECT_PACKET`,
`GPIO_FORCE`, `I2C_REG_SET`, `REG_SET`, `IRQ_RAISE`, `MODEL_SET`, `SCENARIO_LOAD`, `SCENARIO_START`,
`SCENARIO_STOP`, `RECORD_START`, `RECORD_STOP`.

From a scenario file, one action per line, keyed on simulation ticks:

```json
{"tick": 20, "op": "inject_bytes", "endpoint": "sensorUart", "text": "$TEMP,95.5\n"}
{"tick": 25, "op": "gpio_force", "endpoint": "switchPin", "level": true}
{"tick": 40, "op": "fault_set", "endpoint": "i2cBus", "kind": "error", "arg": 3, "ticks": 30}
```

```bash
fprime-wsts run <generated deployment> --gds --scenario overtemp.jsonl --record run1.jsonl
```

A recording is itself a scenario: load it again to replay the run.

## Documentation

The **[user guide](https://vincewoo.github.io/fprime-wsts/)** walks through the toolkit and
through simulating your own deployment, step by step. Its sources are in `docs/` (built
with `mkdocs.yml`); the reference documents below are published there too.

| | |
|---|---|
| [docs/design.md](docs/design.md) | Architecture, how the transform works, roadmap |
| [docs/reference.md](docs/reference.md) | Manifest, catalog, actions, faults, scenario and bridge formats, CLI |
| [docs/systems.md](docs/systems.md) | Systems of several compute elements: links, ID windows, running and controlling |
| [docs/fidelity.md](docs/fidelity.md) | What the simulation reproduces and what it does not |
| [docs/surrogate-guide.md](docs/surrogate-guide.md) | Writing surrogates and device models |
| [docs/vxworks-conversion.md](docs/vxworks-conversion.md) | Converting a non-Linux deployment |
| [docs/vxworks-shim.md](docs/vxworks-shim.md) | The VxWorks API shim: flight code that calls the VxWorks kernel, unchanged |
| [docs/zephyr.md](docs/zephyr.md) | Deployments on a microcontroller with Zephyr: what replaces its drivers, and flight code that calls Zephyr |
| [docs/samd.md](docs/samd.md) | Deployments on a SAMD21, or another microcontroller without an operating system: the main loop, `fprime-samd`'s drivers, and a project's own |
| [docs/user-guide/memory.md](docs/user-guide/memory.md) | How much of a microcontroller's memory a run needs: stack, interrupts, overflow |
| [docs/user-guide/processor.md](docs/user-guide/processor.md) | A main loop that is too slow for its ticks on a microcontroller: late passes, lost ticks |
| [docs/stepped-time.md](docs/stepped-time.md), [docs/snapshots.md](docs/snapshots.md), [docs/dynamics.md](docs/dynamics.md) | Designs of stepped time, snapshots and dynamics simulators, and what is built of each |
| [AGENTS.md](AGENTS.md) | Working in this repository, and using the toolkit from an agent |

## Configuring your own project with an agent

The repository has [agent skills](.claude/skills) for Claude Code. `fprime-wsts init` sets them up in the
simulation project it creates: start Claude Code there and ask it to "finish setting up this WSTS
simulation". In a clone of this repository, ask it to "set up a WSTS simulation of", then your flight
project's repository and tag, or the path of a checkout:

- **`wsts-configure`** surveys the project's deployments and hardware drivers, asks what only
  you know (entry points, which components reach hardware, which computers are linked),
  writes a simulation project (`../my-mission-sim`, with the flight software and the toolkit as
  submodules) with a manifest per deployment or a whole system, then
  generates, builds and runs it, and works through each error until it runs.
- **`wsts-device-model`** writes a device model from a datasheet and checks it against the
  real device over its serial, I2C, SPI or GPIO interface.
- **`wsts-sync`** brings a simulation project back in step after the flight project moves
  on or the toolkit pin is bumped. It finds what would change before writing anything,
  follows renames, brings you the new devices as decisions, rebuilds, runs and retests,
  and can set up CI for the simulation project.
- **`wsts-fidelity`** reviews what the simulation can be trusted for: what is flight code,
  what is replaced, and what answers on every bus endpoint. It ranks the gaps for your
  purpose, with the next step for each, in `FIDELITY.md`.

Once a simulation builds, `fprime-wsts mcp` (an MCP server, registered in `.mcp.json`;
`pip install 'mcp>=1.2,<2'`) lets an agent build, start and stop it, act on it through
the bridge, and send commands and read events and telemetry through its GDS, as tools
([Configuring with an Agent](docs/user-guide/agents.md#the-mcp-server)).

## Running the tests

```bash
pytest python/tests
```

With `pip install pytest-xdist`, `pytest python/tests -n auto --dist worksteal` runs them on
every core: four to five minutes on four, and one and a half from the second time on, when the
FPP tools' answers are kept (in `python/tests/build-fpp-cache/`). `tests/affected.py` prints which of
the checks below what you changed can affect. The C++ unit tests need googletest
(`git -C lib/fprime submodule update --init --depth 1 googletest`):

```bash
fprime-util generate --ut && (cd Wsts/Core && fprime-util check) && (cd Wsts/Os && fprime-util check) && (cd Wsts/VxWorks && fprime-util check) && (cd Wsts/Zephyr && fprime-util check) && (cd Wsts/Heap && fprime-util check) && (cd Wsts/CortexM && fprime-util check)
```

End-to-end, after building the simulated system (the merged dictionary is written when
the system starts):

```bash
D=examples/mission-sim/wsts/Mission; pytest tests/e2e -p fprime_wsts.pytest_plugin --wsts-system $D --wsts-gds --dictionary $D/wsts-logs/MissionDictionary.json
```

## Status

Built and tested against F´ v4.4.2, on Linux. Flight projects on
[F´ v4.1 to v4.3](docs/getting-started/installation.md#flight-software-on-f-v43) work too, those on v4.3 also in
[one system with v4.4](docs/user-guide/systems.md#mixing-f-v43-and-v44). F´'s development branch works as well, ahead of
its next release.

- **Working:** everything under [What you get](#what-you-get) but the repeatable runs, with
  multi-element systems with byte stream, datagram, GPIO and multi-drop bus links; 32-bit builds; a
  [VxWorks API shim](docs/vxworks-shim.md) for flight code that calls the VxWorks kernel; deployments for
  microcontrollers that run [Zephyr](docs/zephyr.md), or [no operating system](docs/samd.md) (SAMD21); and
  a sandbox that flight software's file paths are mapped into.
- **Experimental:** [stepped time](docs/user-guide/control.md#stepped-time-experimental)
  (`run --stepped`). Ticks are taken as fast as flight software finishes them, and two runs
  give the same recording byte for byte. A system runs in lockstep, its elements on one time
  base. [Snapshots](docs/user-guide/snapshots.md) and
  [dynamics simulators](docs/user-guide/dynamics.md) (Python, FMUs, NASA's 42) build on it.
  Code that waits on the host gets in the way; the generated report lists it.
- **Not built:** big-endian builds, and the [DARTS coupling](docs/darts.md), which is a draft.

The [roadmap](docs/design.md#roadmap) has the details.

## License

Apache License 2.0, the license of F´ itself: see [LICENSE](LICENSE) and [NOTICE](NOTICE).
The submodules under `lib/` keep their own licenses.
