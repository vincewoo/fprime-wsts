# Reference

## Command line

| Command | Purpose |
|---|---|
| `fprime-wsts survey [DIR]... [--deployment NAME]... [--no-trial] [--json]` | For every F´ project under the directories (default: the current one), list each deployment's hardware instances and what the generator would do with each, byte stream drivers by role (ground link, hub link, device), register interface components, tick and time sources, entry points, ID range, and the result of a trial generation with a minimal manifest. Writes nothing. Exit status 1 when no project is found |
| `fprime-wsts init <repository URL or directory>... [--ref REF]... [--output DIR] [--deployment NAME]... [--no-trial] [--no-submodule] [--models] [--json]` | Given the URL of a flight project's git repository, clone it (with its submodules) into the simulation project as a git submodule at `flight/<name>`, at `--ref` (a tag, branch or commit; default: the latest tag, or the default branch without tags). Given the root of a checkout, use it in place (`project: ../<name>`); with `--ref`, clone it as a submodule under its `origin` URL. Several projects, given before the options, make a system: one `--ref` for each in the same order, or none, and `--output` is needed; two deployments of the same name become elements named after their repositories. Then the same survey of that flight project, then a simulation project written from it: `wsts.yaml` for one deployment, or `<element>.yaml` for each and `wsts-system.yaml` for several, and a `.gitignore`. Default directory: `<project>-sim` in the current directory for a clone (beside the toolkit when run inside its checkout), beside the flight project for a directory. What flight code or a trial generation answers is filled in (`main`, `substitute`, `shims`, `cmake.stub_variants`, a system's `links` and `ids`, a larger command dispatcher table in `config/`), and decisions it cannot make are marked `TODO`. Never overwrites a file, and refuses a directory inside the flight project. A new project (no manifest in the directory yet) also gets the running toolkit as a git submodule at `lib/fprime-wsts`, at the commit of the package or checkout it runs from, and links to its [agent skills](user-guide/agents.md) in `.claude/skills`; the directory becomes a git repository if it is in none. Nothing is committed. `--no-submodule` leaves the toolkit and the skills out. In `--json`, `toolkit` and `flight` (a list) say what was done. `--models` also starts a device model for each bus endpoint the survey finds, as `new-model` does (`Models/<Endpoint>Model.hpp`, `.cpp`, the module and `library.cmake`), named in the manifests with `cmake.depends: [Models]`; an I2C one at `address: any`. A hub link end gets none: the other element is its device |
| `fprime-wsts flight [SIM] [--ref REF \| --sandbox DIR \| --pinned] [--element NAME \| --project NAME] [--json]` | The flight software a simulation project (default: the current directory) simulates. Alone: its version, and the sandbox in use. `--ref` fetches the submodule's repository, checks it and its own submodules out at a tag, branch or commit, and stops using a sandbox; it refuses a submodule with uncommitted changes. `--sandbox` has every command read the flight project from another checkout, on this machine only (`.wsts-local.json` in the simulation project, which it adds to `.gitignore`); the manifests stay as they are. `--pinned` goes back. `--element` names a computer of the system. With `--ref`, one that shares its checkout with others gets a submodule of its own, `flight/<project>-<element>`, and `project:` in its manifest names it. `--project` names a flight project, for every element simulated from it (its path, or the last part of it) when the manifests name several, as in [a system with a version per computer](user-guide/systems.md#computers-on-different-flight-software-versions) |
| `fprime-wsts generate <wsts.yaml> [--project DIR] [--output DIR] [--check] [--json]` | Create or refresh a simulated deployment. `--project` defaults to the manifest's `project`, else the nearest `settings.ini` above the manifest. `--check` writes nothing and exits 1 if the output is out of date |
| `fprime-wsts generate <wsts-system.yaml> [--output DIR] [--check] [--json]` | The same for every element of a [system](systems.md), plus `wsts-system.json` |
| `fprime-wsts add-element SIM [SOURCE] [--ref REF] [--deployment NAME] [--name NAME] [--no-trial] [--models] [--json]` | Add a computer to the simulation project `SIM` (or to the system manifest given, when the project has several): see [Adding a computer](user-guide/systems.md#adding-a-computer). `SOURCE` is its flight project: a repository's URL, cloned as a submodule at `flight/<name>`, at `--ref` (default: the latest tag); or a directory, used in place (with `--ref`, cloned). Without `SOURCE`, or when `SOURCE` is a flight project that is simulated already, that checkout is used; a `--ref` that differs from its version gives the new computer a submodule of its own, `flight/<project>-<element>`. The deployment is `--deployment`, or the only one that is not simulated. Its starter manifest, `<element>.yaml`, is written as `init` writes one; a deployment that is simulated already from the same checkout shares the manifest there is. The system manifest gets the element, and a link when each side has one hub driver without a link; a board whose manifest others on a bus share joins that bus. A project with one deployment manifest gets a `wsts-system.yaml`. An element whose flight IDs or F´ version keep its dictionary from being merged gets `gds: false`. The system manifest is edited as text, only where it then says what it did plus the addition; the rest is printed to add by hand. When it fails before that, the project is left as it was. Nothing is committed |
| `fprime-wsts build [DIR or manifest] [-j N] [--element NAME]... [--fresh] [-D NAME=VALUE]... [--tools ELEMENT=VENV]... [--keep-going] [--project DIR] [--json]` | Configure and build a generated deployment, or every element of a generated system; given a manifest, `generate` first. The configure step (`fprime-util generate`, with the report's `configure_options` and the `-D` options) runs when there is no build directory, when one was left unfinished, with `--fresh`, and when what a build directory caches has changed since this command configured it (the overlay's cache entries, its `settings.ini`, the options, the commit of a flight project that is a submodule (then for every element of a system); recorded in `wsts-build.json` in the build directory). The configure steps of several elements run side by side, then the builds one after another. `--tools` builds an element with the F´ tools of another virtual environment, for [a system that mixes F´ releases](user-guide/systems.md#mixing-f-v43-and-v44). A build directory configured by hand is used as it is. Output goes to `DIR/wsts-logs/build.log` (`wsts-logs/<element>/build.log` for a system). Exit status 1 when a build fails; it stops at the first element that fails unless `--keep-going` |
| `fprime-wsts run [DIR] [--gds] [--gds-gui] [--gds-port P] [--gds-gui-port P] [--gds-gui-addr A] [--scenario F] [--scenario-mode stimulus\|responses] [--record F] [--duration S] [--bridge ADDR] [--auto-ports] [--stepped \| --realtime] [--files-dir DIR] [--env NAME=VALUE]... [--journal] [--from SNAPSHOT] [--json]` | Run a built simulated deployment, optionally with the GDS. `--stepped` runs in [stepped time](stepped-time.md) (experimental): ticks are taken as fast as flight software finishes them, and `--duration` counts simulated seconds. A system runs in [lockstep](stepped-time.md#phase-4-what-is-built): its elements are stepped together on one time base, and a plain `--scenario F` is a [system scenario](#system-scenarios). `--realtime` overrides a manifest that says `time: {mode: stepped}`. `--auto-ports` takes free ports for the bridge, the GDS link and the GDS GUI in place of the fixed ones, and gives the GDS sockets of its own, so several runs fit on one machine. `--gds` is headless; `--gds-gui` starts the browser GUI (implies `--gds`) and prints its URL. Logs go to `DIR/wsts-logs`. `--env` sets an environment variable of the deployment, over the manifest's `run.env`. `--journal` keeps a journal of the run's inputs in its log directory, so that it can be snapshotted; it needs stepped time (lockstep, for a system). `--from SNAPSHOT` starts from a [snapshot](user-guide/snapshots.md): the same build replays the snapshot's journal, is checked record by record, and holds paused at the snapshot's tick (`--duration` then counts from there); the directory defaults to the snapshot's, and `--scenario`, `--record` and `--realtime` do not go with it |
| `fprime-wsts snapshot DIR PATH [--resume \| --stay-paused] [--timeout S] [--json]` | [Snapshot](user-guide/snapshots.md) the run of a generated directory (or of its log directory) that keeps a journal: paused between two ticks, quiescent, its journal so far saved in the new directory PATH. A system is snapshotted as a whole, at one instant. The run goes on if it was running, unless `--stay-paused` |
| `fprime-wsts snapshots [DIR] [--json]` | The snapshots under a directory (oldest first), or what one holds: what it is of, the tick (each element's), simulated seconds, when it was taken |
| `fprime-wsts run [SYSTEM DIR] [--gds] [--gds-gui] [--auto-ports] [--duration S] [--scenario ELEMENT=F]... [--scenario-mode M] [--record [ELEMENT=]F]... [--record-merged F] [--scenario-merged F] [--env [ELEMENT.]NAME=VALUE]... [--json]` | Run every element of a generated system, with their links, and optionally one GDS on the ground element with the merged dictionary. `--scenario payload=F` plays a scenario on one element; `--record payload=F` records one element, and a plain `--record F` every element, each to `<stem>.<element>.<suffix>`. `--record-merged F` records every element to one file, one line per recording line, each with `"element": <name>`: the lines are per element in the system's element order, each element's in the order it recorded them, not re-sorted (ticks are relative to each element's own recording start). Each element records to a temp file under the log directory while the run is up; they are merged when it stops, and removed once the merge succeeds (a failed merge names the element and leaves them). `--scenario-merged F` is its inverse: the file is split by `element` and each element plays its own part from start-up, in `--scenario-mode` (`stimulus` or `responses`). `--record-merged` cannot be given with `--record`, nor `--scenario-merged` with `--scenario`; both are errors on a single deployment, which has `--record`/`--scenario` for its one file. `--env NAME=VALUE` goes to every element, `--env payload.NAME=VALUE` to one |
| `fprime-wsts bench [DIR] [--duration S] [--runs N] [--baseline FILE] [--tolerance PERCENT] [--json]` | Measure how much faster than real time a built deployment or system runs in stepped time, flat out: the median of N runs (default 3) of S simulated seconds (default 60), and the host time of each element's ticks. The runs take free ports and keep their logs out of `DIR`. `--baseline` compares with an earlier `--json` output from the same machine: exit status 1 when this one is more than PERCENT (default 25) slower |
| `fprime-wsts status [DIR] [--element NAME] [--bus] [--json]` | The state of the simulation running from a generated directory, read through its bridge: tick, run state, rate, links, bus counters, faults, scenario, endpoints. For a system, every element or the one named. `--bus` adds the traffic of each endpoint (the `bus_stats` query, below): a line each, and the addresses nothing answered; in `--json`, under `bus_traffic`. Exit status 2 when nothing answers |
| `fprime-wsts mcp [--cwd DIR]` | Serve the Model Context Protocol on stdio, for an agent: tools that build and start simulations (on free ports), act on them through their bridges, send flight commands and read events and telemetry through their GDS, and read their logs. The client starts it and it ends with the client, stopping the runs it started. Needs the `mcp` package (`pip install 'mcp>=1.2,<2'`, Python 3.10 or later). [Configuring with an Agent](user-guide/agents.md#the-mcp-server) lists the tools |
| `fprime-wsts ctl DIR [--element NAME] OP [FIELD=VALUE]...` | Send one [action](#actions) (or a bridge query such as `gpio_get`) to a running simulation and print the answer as JSON: `fprime-wsts ctl DIR fault_set endpoint=i2cBus kind=error arg=3 count=5`. A value is a JSON value where it reads as one (`3`, `true`), else text, in which `\n`, `\t` and `\xNN` are those characters (`'text=$TEMP,48.0\n'`). In a system, `pause`, `resume`, `set_rate`, `fault_clear` and `status` go to every element unless `--element` names one; any other action needs `--element` |
| `fprime-wsts check-host <DIR or manifest> [--project DIR] [--json]` | List what the host must provide for the simulated build (system headers, libraries, packages, SDK files, sanitizer runtime) and whether it does, with the host and flight compilers. Compiles nothing of the project. Exit status 1 when something is missing; a check that cannot be made is a warning. Given a generated directory it also writes `wsts-host.md` and `wsts-host.json` there |
| `fprime-wsts report [DIR] [--json]` | Print a generated deployment's fidelity report, and the host check of this machine if `generate` or `check-host` left one |
| `fprime-wsts memory <.elf, DIR or manifest> [--ram N] [--interrupt-levels N] [--json]` | What a program built for a microcontroller takes of its RAM, what is left for the stack and what interrupts need, without a run ([Memory of a microcontroller](user-guide/memory.md)) |
| `fprime-wsts scaffold <Component> [--project DIR] [--name NAME] [--output DIR] [--manifest FILE] [--kind KIND]` | Write a [surrogate with the driver's own ports](user-guide/surrogates.md#drivers-with-ports-of-their-own). In a simulation project it goes to `Surrogates/`, into the build and into the manifest (`--manifest` where there are several). `--kind`: `i2c`, `spi`, `bytestream`, `gpio`, `timer` or `other`, when the guess is wrong |
| `fprime-wsts new-model <Name> --kind i2c\|spi\|bytestream\|gpio\|register\|packet [--endpoint E] [--address A\|any] [--python] [--project DIR] [--manifest FILE] [--namespace NS] [--json]` | Start a [device model](user-guide/device-models.md#start-one-with-new-model) that builds and answers from the first run, with TODOs where the device's behaviour goes. C++: `Models/<Name>.hpp` and `.cpp` in the simulation project (default: the current directory), added to `Models/CMakeLists.txt` (made, or added to when `new-model` made it), and `library.cmake` when there is none. `--python`: `pymodels/<name>.py`, which defines `serve(sim)`. The model is named in the manifest (`--manifest`, else the project's one deployment manifest) under `models` with `cmake.depends: [Models]`, or under `run.models`, edited as text so its comments stay; what cannot be placed is printed to add by hand. Its name there is the class name with a lowercase first letter. An I2C or packet model is at `address: any` unless `--address` says (for a packet model a SpaceWire logical address, 0x20 to 0xff). Never overwrites a file |

Errors the user can fix are printed as `fprime-wsts: error: …` with exit code 2.

A command given a path in a simulation project that pins the toolkit (a `lib/fprime-wsts`
in the directory of the path or one above it) is run by that toolkit when it is not the
one running: `generate`, `check-host`, `build`, `report`, `run`, `bench`, `status`, `ctl`,
`flight`, `scaffold` (by `--output` or `--project`) and `new-model` (by `--project`). It runs in the same Python environment with the pinned
`python/` first on the path, and says so on stderr. A `lib/fprime-wsts` that is not checked
out is an error ([Simulation project](user-guide/simulation-project.md#the-toolkit-submodule)).

`fprime-wsts build --json` prints `{output, ok, elements: {<name>: {directory, configure, reason,
stage, exit_code, seconds, log, binary}}}` and sends the build output to the log only.
`configure` is `configure`, `reconfigure` or `keep`, with the `reason`; `stage` is the step
reached (`configure` or `build`). An element that failed has `errors` in place of `binary`:
the compiler, linker and CMake error lines of its log, at most 20.

`fprime-wsts run --json` prints one summary when the run ends: `deployment`, `exit_code`,
`exited_early`, `interrupted`, `seconds`, `logs`, `bridge`, `gds_port`, `gds_gui`, `final_status`
(for a system `bridge` is per element). While a run is up, `wsts-run.json` in its log
directory holds the addresses it uses (`bridge` or `elements: {<name>: <bridge>}`,
`gds_port`, `gds_gui`, `zmq_transport`, `dictionary`, `pid`); `fprime-wsts status`, `fprime-wsts ctl`, `fprime-wsts mcp`,
`WstsSystem(<directory>)` and `fprime_wsts.bridge.bridge_address(<directory>)` read it, so
they find a run started with `--auto-ports`. It is removed when the run stops. A run in
stepped time adds `stepped`, `sim_seconds` (simulated time reached), `speed` (simulated
over wall time), `tick_times` (how long the ticks took in host time: below, `tick_times`
under the bridge's queries; in a system, in each element's `final_status`) and, when a tick
did not finish, `stuck` (the queues that held work, and the tasks blocked in the host; the exit status is then 1), and `hung` when tasks still hung at the end
([A task that hangs](user-guide/reboots.md#a-task-that-hangs); 1 as well). The text
summary names the slowest ticks, and how many took longer than the tick period. When the
deployment exits on its own and its log ends with an F´ assert, the summary has
`assert: {file, line, instances}` (and `id` when the log printed a file ID, `0x…:line`,
which is resolved with `hashes.txt` of the build cache). `instances` are the instances of
the component the file belongs to, each with `kept: true` if the simulation did not
substitute it. The same is printed on standard error, with the `substitute` entry to add
when a kept instance is the cause. A deployment that stops before it opens its bridge is
reported the same way, with `error` in the summary and exit code 2.

## Manifest (`wsts.yaml`)

Only `deployment` is required. An unknown key is an error, which names the key that was
probably meant (`substitutes`: did you mean `substitute`?) or the section it belongs under
(`stub_variants` goes under `cmake:`). `schemas/wsts.schema.json` and
`schemas/wsts-system.schema.json` describe the two manifest files for editors.

A manifest either lives in the flight project, or names the flight project with `project`
and makes its own directory a standalone **simulation project** (see
[Where simulation code lives](surrogate-guide.md#where-simulation-code-lives)). Paths to
flight things (`deployment`, `sources`, `main.sources`, `cmake.*_subdirectories`,
`libraries`) are always relative to the flight project root. Paths to simulation things
(`catalogs`, `output`) are relative to the simulation project when there is one, else to
the flight project root.

```yaml
project: ../flight               # flight project root, relative to this file (standalone simulation project)
deployment: Payload              # deployment directory (the one containing Top/)
topology: Payload.Payload        # only needed if Top/ defines more than one topology
topology_dir: Payload            # the directory of the topology, relative to the deployment, when it is not Top/ (default: Top/,
                                 # else the one directory the deployment's CMakeLists.txt adds that defines a topology,
                                 # else the deployment's own directory when its FPP files define one). `.` names that last
                                 # case: one register_fprime_deployment() registers the model and main() together, and
                                 # the overlay does the same
output: wsts/Payload              # default: wsts/<deployment> in the simulation project, else in the flight project

keep: [comDriver]                # instances never substituted (see "Instance names")
requires: [sensorMgr]            # flight names that must be in the topology; a missing one is an error. Other
                                 # flight names that are missing only leave out what depends on them (--strict:
                                 # an error). An instance, or {component: Vendor.SensorMgr}
gpio_endpoints: [ppsOut]         # GPIO endpoints with no surrogate: a model or `setup` code drives them through the
                                 # bus, and a gpio link of a system may end at one (see "Links" in systems.md)
substitute:                      # explicit choices; override the catalog
  - instance: radioUart          # an instance name ...
    with: Wsts.SimByteStream
    endpoint: radio              # bus endpoint name; default is the instance's base name.
                                 # `endpoint: none`: the surrogate does not use the bus
    options: "chunk=256"         # passed to the surrogate's wstsBind()
    register_endpoint: true      # the surrogate reads registers through ports of its own shape: its endpoint
                                 # takes a `kind: register` model (see "Register blocks")
    bytestream_endpoint: true    # the surrogate serves a byte stream through ports of its own shape (a polled
                                 # UART): a link of a system may end at it (see "Links" in systems.md)
    gpio_endpoint: true          # the surrogate serves a GPIO pin through ports of its own shape (a pulse-capture
                                 # driver): a gpio link of a system may end at it (see "Links" in systems.md)
    ports: {runIn: schedIn, regOut: }   # flight port -> surrogate port; empty = the surrogate has none
    queue_size: 10               # for a queued or active surrogate replacing an instance without one
    stack_size: 64 * 1024        # active surrogates only, as are priority and cpu
    priority: 30
  - component: Proj.FpgaDriver   # ... or every instance of a component
    with: Proj.SimFpga

ground_relay:                    # a ground link that is not a socket (a radio behind a UART): carried to the GDS over TCP
  endpoint: radio                # the byte stream endpoint of the ground link's surrogate (see "Ground relay")
  # model: radio                 # or: a model of `models` is the flight side of an endpoint of the relay's own
  backlog: 4194304               # bytes of downlink held while no GDS is connected (default 4 MiB; 0 drops them)
  uplink_bps: 2400               # the link, in simulated time (see "Ground relay"): bits a second each way, 0 = no limit
  downlink_bps: 64000
  downlink_buffer: 65536         # bytes of downlink a paced link queues before it drops a send (default 64 KiB)
  passes: [[0, 600], [5400, 6000]]   # seconds when the station is in view; or {period: 5400, duration: 600, offset: 0}

telemetry: {bus: true, timing: true, links: true, models: true}   # what the generator adds (see "Simulation telemetry")
models:                          # in-process C++ device models
  - name: imu                    # used by model_set / MODEL_SET
    class: Wsts::RegisterMapI2c
    header: Wsts/Core/Models.hpp  # default
    endpoint: i2cBus
    kind: i2c                    # bytestream | i2c | spi | gpio | register | packet | none
    address: 0x68                # i2c: the device address; packet: the SpaceWire logical address
                                 # (32-255); `any`: every address no other device on the endpoint has
    params: {"0x75": "0x68"}     # each becomes model.set(key, value) at start-up
    telemetry: true              # default: a channel per register of a stock register model (below)
  - name: fpga                   # a block of memory-mapped registers (see "Register blocks")
    class: Wsts::RegisterFile
    endpoint: fpgaRegs           # the endpoint of a substituted register interface instance
    kind: register               # one block per endpoint; offsets and widths are the model's
    params: {"reg.0x00": "0xF00D0001", "irq.period": "20"}

simulators:                      # F´ instances the simulation adds (see "Simulator components")
  topologies: [SensorSim.Simulator]      # subtopologies, by qualified name
  instances: [SensorSim.powerModel]      # single instances, by qualified name
  headers: [SensorSim/Top/SubtopologyTopologyDefs.hpp]   # included for their phase code
  connections:                           # between added instances and flight ones
    - rateGroup1Hz.RateGroupMemberOut -> SensorSim.Simulator.schedIn
devices:                         # adapter instances that are the device on a bus endpoint
  - instance: SensorSim.sensorPort       # an instance of the adapter for that endpoint's kind:
    endpoint: uart                       # BusByteStreamDevice, BusI2cDevice, BusSpiDevice or
                                         # BusGpioDevice
    options: "chunk=256"         # passed to wstsServe(): chunk=<bytes> on a byte stream
                                 # endpoint, addr=<n> (required) on an I2C endpoint

clocks:                          # rates of the simulation's own cycle sources
  - instance: SensorSim.simClock         # an instance of Wsts.SimCycle, added by `simulators`
    hz: 125                              # cycles per second of simulated time, up to 100000

ids: [0x00000000, 0x0FFFFFFF]    # the IDs that reach this deployment, as flight software routes them (a
                                 # Svc.CmdSplitter sends opcodes from one ID up to another computer): simulator
                                 # instances outside it are an error. Optional; a system's `ids` for the
                                 # element wins. The WSTS instances go inside it too

control:                         # or `control: none`
  enabled: true
  base_id: 0x10030000            # default: first 0x1000 block above all flight IDs
bridge: tcp:50100                # tcp:<port> | tcp:<host>:<port> | unix:<path> | none
tick_hz: 10                      # only used when no tick source was substituted
time:
  mode: realtime                 # or stepped: ticks are taken when flight software has finished the last one
                                 # (experimental; `fprime-wsts run --stepped` / `--realtime` choose per run)
  epoch: 2030-01-01T00:00:00Z    # where simulated time starts in stepped time: a date and time (UTC unless it
                                 # says otherwise) or seconds since 1970. Default 2000-01-01T00:00:00Z
  journal: false                 # true: runs keep a journal (run --journal), to be snapshotted; needs mode: stepped
  highest_priority: low          # which task priority is the most urgent on the target, for the fault `slow`: low (0, as
                                 # on VxWorks) or high. Default: low with fprime-vxworks or fprime-zephyr components or a shim
  hung_task: watchdog            # a task that never finishes, in stepped time: time goes on without it if a watchdog is
                                 # on; stop: the run pauses; go_on: it always goes on (user-guide/reboots.md)
reboot:                          # how the computer reboots (docs/user-guide/reboots.md); each key has this default
  on_exit: stop                  # a crash stops the run; reboot: the computer is reset
  boot_ms: 1000                  # simulated milliseconds from going down to the start-up of flight software
  clock: keeps                   # flight software's clock has kept going; epoch: it starts again
  max_boots: 10                  # with on_exit: reboot, crashes before the run stops and reports a boot loop
power:                           # supplies that are switched during a run (docs/user-guide/power.md)
  - name: imuRail                # required: letters, digits, _ and -
    switch: imuPower             # the GPIO endpoint flight software switches it with; default: none, it is on
    on_when: high                # the level of that pin at which it is on: high (default) or low
    settle_ms: 50                # simulated milliseconds from power to the devices' answers; default 0
    devices: [imu]               # required: models, bus devices (`devices`) or endpoints
    unpowered: absent            # or jams_bus: off, its I2C devices hold the bus and nothing on it answers
memory:                          # counts what flight software takes of a microcontroller's RAM (docs/user-guide/memory.md)
  elf: MyDeployment.elf          # required: the program built for the chip, relative to this file
  ram: 32768                     # bytes of RAM; default: that of the program
  warn_below: 1024               # bytes left at which MemoryLow is sent (default)
  on_overflow: stop              # the run ends and says where (default); report: an event only; reset: the computer is reset
  interrupt_levels: 1            # interrupts that can be in progress at once (default)

cpu:                             # the main loop takes time, as on a microcontroller (docs/user-guide/processor.md)
  tick_us: 496                   # what it takes in an ordinary tick on the chip, measured; or, for a guess:
  # mhz: 48                      # the chip's clock
  # scale: 1                     # with mhz: how many times longer than the guess (default 1)

catalogs: [wsts-catalog.yaml]    # project surrogate catalogs, searched before the built-in one
sources:
  fpp: [...]                     # topology model files (default: the AUTOCODER_INPUTS of the topology directory's
                                 # CMakeLists.txt, Top/ or `topology_dir`; inputs of other autocoders are handed on)
  topology: [...]                # hand-written topology sources (default: SOURCES of that CMakeLists.txt)
main:
  sources: [...]                 # default: SOURCES of register_fprime_deployment
  generate: true                 # write a Linux main() for a deployment that has none
  declarations: |
    extern "C" int start(const char* hostname, int port);
  start: start(hostname, port)   # hostname and port come from -a and -p
  stop: stop()
setup:                           # C++ run by the generated set-up once the surrogates are bound and the
  headers: [Proj/Dma/Dma.hpp]    # models attached, before the runtime starts. Or just `setup: |` with the text
  code: |                        # or a list of pieces: text, or {code, requires: [...]}, kept only when every
                                 # name it requires is in the topology or a simulator that is not left out
    Wsts::Dma::addRegion(Proj::Dma::hostBase(), Proj::Dma::physicalBase(), Proj::Dma::size());
cmake:
  extra_subdirectories: [Lib/Math]   # modules with no FPP model that components depend on
  exclude_subdirectories: [...]      # modules to leave out, wherever they are added (project, library, framework)
  build_on_host: [...]               # modules that restrict_platforms() keeps off a Linux host, built anyway
  depends: [Proj_Math]               # extra link dependencies of the topology module
  cache:                             # CMake cache variables, set before F´ reads the libraries
    SIM_COMPONENTS: [SerialSensorSim, Top]   # a list becomes a CMake list
    SIM_LEVEL: 2
  include: [sim.cmake]               # CMake included after all modules, before the deployment
  include_early: [options.cmake]     # CMake included before the framework and libraries are read
  stub_variants: [Components/Imager] # modules read with BUILD_TESTING set: their stub variant (see "Bridging the host")
  cxx_flags: ["-include cstring"]    # flags of the host C++ compiler; or {<module directory>: [flags]}
  bits: 32                           # 32-bit executable (x86 -m32); default 64
libraries:
  keep: [...]                        # flight libraries to build although nothing in the model uses them
  drop: [...]
  sim: [lib/sim-common]              # further libraries of the simulation (relative to the simulation project)
run:
  env:                               # environment of the simulated deployment when it is run
    SIM_PROFILE: ./profiles/calm.txt # ./ or ../ : a path relative to this file
    SIM_SEED: 42
  models: [models/thermo.py]         # Python device models started with the run (each defines serve(sim))
  gds_args: [--framing-selection, fprime]   # added to the fprime-gds command line of a run with --gds
fpp_exclude: ["*/Experimental/*"]    # FPP files to leave out of the analysis
defines: [MY_SIM_FLAG]               # compile definitions, in addition to WSTS_SIM=1
host:
  ignore: [vendor/gen.h, -lcodec]    # names the host check does not report (header, -l<library>, package, SDK entry)
shims: [vxworks]                     # operating system APIs the toolkit implements for project code (see "Shims")
files:
  sandbox: ./wsts-files              # where the files of flight software land on the host (see "Files"),
                                     # relative to the generated directory; default: the files directory of the run
```

### Instance names

A topology's instances include those of the subtopologies it imports, each under its
qualified FPP name: `Cdh.vxTimer` is defined in the deployment's own module,
`SensorLink.uart` in the `SensorLink` subtopology of a library. Wherever a manifest names
an instance (`keep`, `substitute: - instance:`, the ends of a system's `links`) it may give:

- the qualified name, which always works: `SensorLink.uart`;
- the base name, or any trailing part of the qualified name, when exactly one instance
  ends with it: `uart`. A name that fits several instances is an error that lists them.

A flight name that is not in the topology leaves out what depends on it (a `keep` or
`substitute` entry, a model or device on its endpoint with the simulator the device serves, a
connection, a link, a `setup.code` piece that `requires` it), with a warning and an entry
under `skipped` in the report: `{key, name, missing, reason}`, and `because` on what went with
another entry. Names under `requires` must be there; `generate --strict` makes every such
name an error. See [several flight branches](user-guide/manifest.md#one-manifest-for-several-flight-branches).

Catalog `replaces` entries match by component, so they apply to subtopology instances
without being asked. The report, the dictionary differences and `wstsBind` calls use
qualified names.

A bus endpoint is named after the instance's base name. When two substituted instances
share one (a `uart` in each of two subtopologies), generation stops and asks for an
`endpoint:` on one of them:

```yaml
substitute:
  - {instance: GpsLink.uart, with: Wsts.SimByteStream, endpoint: gpsUart}
```

An instance defined outside the deployment's `Top` directory is retyped in a copy of its
FPP file, and the overlay builds that copy in place of the original module. Nothing in
the manifest asks for this. See
[Instances inside subtopologies](design.md#instances-inside-subtopologies).

There are no manifest keys for configuration overrides either: files replaced with
`register_fprime_config(CONFIGURATION_OVERRIDES …)` are found and applied as the build
applies them. If the analysis picks the wrong file (two configuration modules of one
project overriding the same file, for instance), list the unwanted one under
`fpp_exclude`.

### Register blocks

A **register interface component** is what flight device drivers read and write
memory-mapped registers through, and what delivers the hardware's interrupts to them. It
is a component of the project or of one of its libraries, so no catalog lists it: the
manifest names it, and puts a model of the register block on its endpoint.

```yaml
substitute:
  - component: Board.RegisterInterface   # every instance; or `instance: fpgaRegs` for one
    with: Wsts.SimRegister
models:
  - {name: fpga, class: Wsts::RegisterFile, endpoint: fpgaRegs, kind: register,
     params: {"reg.0x00": "0xF00D0001", "irq.period": "20", "irq.status": "0x04"}}
```

Each instance is one endpoint, named after the instance's base name (`endpoint:` gives
another name, and is needed when two substituted instances share a base name). An
endpoint has one register block. Offsets and widths are not in the manifest: they are the
model's.

**A surrogate for register interface components.** `Wsts.SimRegister` has five ports:
`read32In`, `write32In`, `read64In`, `write64In` (input) and `interrupt` (output), with
port types of the toolkit. A flight component has port types of its own, and FPP connects
a port only to one of the same type. So unless the flight component's connected ports
already are those of `Wsts.SimRegister`, the generator writes the surrogate again for it:
a component `WstsAdapted.<Module>_<Component>` in the overlay
(`WstsAdapted/<Module>_<Component>/`), with the flight component's port names and port
types. No `ports:` mapping is needed, whatever the ports are called. The ports are
recognised by their signatures:

| Role | Port |
|---|---|
| read32, read64 | input port, one unsigned integer argument (the offset), returning `U32` or `U64` |
| write32, write64 | input port, two unsigned integer arguments (offset, then a `U32` or `U64` value), returning nothing |
| interrupt | output port with one unsigned integer argument (the number) or none, returning nothing, of a port type that is not the framework's |

A component may have several ports of one role, and need not have all five. Every output
port with the interrupt's shape is called for each interrupt. Command, event, telemetry
and time ports are left out: the flight component's commands and events leave the
dictionary, and the report lists them. A connected port of any other shape is an error
that names it: drop the connection with `ports: {<port>: }` if the simulation can do
without it, or write a mirror surrogate
([A register block](surrogate-guide.md#a-register-block)), which is also how the flight
component's commands and events are kept. Arguments of types other than the built-in
unsigned integers (a project's alias for the offset, say) are not recognised.

The surrogate accepts `configure(...)` and `open(...)` with any arguments, which is what
flight topology code usually calls to open the device (`open` returns `true`). Its
`wstsBind` options are `irq=serial` (the default: one interrupt at a time), `irq=direct`
and `irq=off`.

Behaviour on the bus:

- **A read that fails returns all ones.** The read ports have no status. A fault, an
  offset the model does not have, an endpoint without a model, a bridge model that does not
  answer within two seconds, an exhausted recording: flight software reads `0xFFFFFFFF`
  (or 64 bits of ones), and the access counts in `BusErrors`. No event is raised for the
  read itself; a fault's first application raises `FaultTriggered` as on any endpoint.
- **A write that fails is lost.** Flight software cannot tell.
- **64-bit accesses** reach the model as one access of width 8. `Wsts::RegisterFile`
  serves them as two 32-bit registers, the low half at the offset; a model without 64-bit
  accesses returns an error, and the read is all ones.
- **Interrupts** are raised by the model (`Wsts::Bus::registerInterrupt`, or
  `RegisterFile::raise`), by `irq_raise`, or by a recording. The flight handler runs on the
  thread that raised it: for a model, the simulation's tick thread. That is never the
  flight thread that reads and writes the registers, as an interrupt context is not.
  Deliveries are serialised, so a handler is not re-entered. A handler that posts a
  message to its component's queue, which is what a handler in interrupt context has to
  do, needs nothing more.

`Wsts::RegisterFile` (in `Wsts/Core/Models.hpp`) is the stock model: 32-bit registers at
offsets that are multiples of 4. Parameters, in the manifest and through `model_set`:

| Parameter | Meaning |
|---|---|
| `reg.<offset>` | Value of a register. The first use defines the register, with this as its reset value |
| `reset.<offset>` | Reset value |
| `mask.<offset>` | Write mask: the bits flight software can write (default all) |
| `w1c.<offset>` | `1`: writing a 1 clears the bit instead of setting it |
| `rc.<offset>` | `1`: a flight read returns the value and clears the register |
| `strict` | `1` (default): an access to an offset that is not defined fails. `0`: undefined offsets are plain memory |
| `reset` | `1`: every register back to its reset value |
| `irq.period`, `irq.number` | Raise interrupt `irq.number` every `irq.period` ticks (0: never) |
| `irq.status`, `irq.bits` | Before raising it, set `irq.bits` (default 1) in the register at `irq.status` |

In C++ a model derived from it adds `define()`, a hook per register that runs after a
flight read or write (`onRead`, `onWrite`), `setBits()` and `raise()`.

The report has a "Register blocks" section: each replaced instance, its endpoint and
model, which instances read and write through it, and where its interrupt goes.

**A project surrogate with ports of its own shape.** A driver that is not a register
interface can still read its values from registers: an analog-to-digital driver whose
port takes a channel and returns a conversion, not a register value, for instance. Its
surrogate reads the endpoint with `Wsts::Bus::get().registerRead()` itself, and says so with
`register_endpoint: true` on its `substitute` entry, or on its catalog entry:

```yaml
substitute:
  - {instance: adc, with: Proj.SimAdc, register_endpoint: true}
models:
  - {name: adcBlock, class: Wsts::RegisterFile, endpoint: adc, kind: register,
     params: {"reg.0x14": "2034"}}
```

The generator then attaches the model to the endpoint as it does for a register interface
component. It cannot check the register map: what an offset means is the surrogate's and the
model's. There are no ports to report as register accesses and no interrupt (the report lists
every input port of the surrogate that the topology connects as an access). `register_endpoint`
with `endpoint: none` is an error: the block is attached to an endpoint.

### Set-up code

`setup` adds C++ to the generated `WstsGenerated::setup()`, in a block of its own, after
the surrogates are bound and the models attached and before the runtime (bridge,
recorder, scenario, tick) starts. `setup.headers` are included in that file. It is for
what the manifest cannot express: registering a DMA address translation, or calling a
setter of a flight library that only its unit tests call. The topology's instances are
constructed by then and not yet started. Keep it to a few lines that call functions of
the simulation project.

### Simulator components

`simulators` adds F´ instances to the simulated topology. They are defined in FPP that
the generator can find: in a standalone simulation project, or anywhere in the flight
project or its libraries. See
[Device simulators as F´ components](surrogate-guide.md#device-simulators-as-f-components).

| Key | Meaning |
|---|---|
| `topologies` | Subtopologies to add whole, by qualified name (`<module>.<topology>`). Every instance in them is added, with their internal connections |
| `instances` | Single instances to add, by qualified name |
| `headers` | Headers the phase code of those instances needs. They are included through `WstsCompat.hpp`, because the flight `<Deployment>TopologyDefs.hpp` cannot know them |
| `connections` | Connections with at least one end on an added instance, as `<source> -> <target>` |

An end of a connection is `<instance>.<port>` or `<subtopology>.<exported port>`, where
the instance or subtopology is a flight one or an added one, named as in
[Instance names](#instance-names). A port number in brackets is optional. Without one:

- an output port array (a rate group's `RateGroupMemberOut`) gets the lowest number that
  nothing uses, written into the patched topology. Flight connections keep their numbers.
  When all are taken, generation stops and names the instance, its size and the constant
  that sets it (`ActiveRateGroupOutputPorts`);
- a single output port must be unconnected: an output drives one input.

For a substituted flight instance the surrogate's port names are used. FPP's `$` escapes
may be written or left out (`sensorPort.recv` or `sensorPort.$recv`).

What the generator checks, and what it does to keep flight as it is:

- **IDs.** An added instance keeps the base ID in its definition. It must not overlap a
  flight instance, another added instance or the WSTS instances. The WSTS instances are
  placed above every ID in use, added instances included, unless `control.base_id` says
  otherwise. When the manifest gives `ids: [first, last]` (the IDs that reach this
  deployment), every added instance must lie inside it, and so must the WSTS instances. The
  error names the instances outside the window and the highest flight ID. Flight software
  may route by ID: a `Svc.CmdSplitter` sends the opcodes from one ID up to another
  computer, so a command to an instance above that line is never answered.
- **Health.** Ping ports are numbered by instance name over all instances the health
  pattern reaches, and flight code indexes its ping table by that number. When an added
  instance has ping ports, the patched topology lists the flight targets explicitly
  (`health connections instance $health { ... }`), so flight numbers stay and added
  instances are not pinged.
- **Commands, events, telemetry, time.** The topology's patterns connect added instances
  like any other. The number of instances with commands is checked against the command
  dispatcher's ports, and the opcode total against `CMD_DISPATCHER_DISPATCH_TABLE_SIZE`;
  the parameter total is reported against `PRMDB_NUM_DB_ENTRIES`.
- **Parameters.** If the flight topology has `param connections`, added instances use
  the flight parameter database. If it has none, an added instance with parameters must be
  connected to a `Svc.PrmDb` in the simulation's own FPP.

`devices` names adapter instances, one per kind of bus endpoint. `Wsts.BusByteStreamDevice`
offers `Drv.ByteStreamDriver` (with `allocate` and `deallocate`) to a simulator and is the
device on a byte stream endpoint. `Wsts.BusI2cDevice`, `Wsts.BusSpiDevice` and
`Wsts.BusGpioDevice` are the same for I2C, SPI and GPIO endpoints: they offer the driver
interface their simulator plays the device behind, and answer the bus's transactions
synchronously from it. The endpoint must be bound by a surrogate of the same kind, and for
byte stream, SPI and GPIO cannot also have a model, another device or a system link; on an
I2C endpoint each address has one device, and a model at another address coexists.
`wstsServe` options: `chunk=<bytes>`, the largest buffer per `recv` (default 1024), on a
byte stream endpoint; `addr=<n>`, required, the address the device answers, on an I2C
endpoint.

### Clocks

`clocks` gives each `Wsts.SimCycle` instance its rate. The instance must be one that
`simulators` adds, be of that component, and have its `CycleOut` connected; a
`Wsts.SimCycle` that `clocks` does not list is an error too. `hz` may be fractional, down
to 0.001. The generated set-up calls `wstsClock(hz)` on the instance. Behaviour (simulated
time, pause, spacing, threading) is described under
[A rate of its own](surrogate-guide.md#device-simulators-as-f-components).

### Surrogates without a bus endpoint

`endpoint: none` on a `substitute` entry, or on a catalog entry, says the surrogate talks
to the flight components over F´ ports only. No `wstsBind` call is generated, the instance
is not an endpoint for `models`, `devices` or system links (naming it there is an error),
and the report says "no bus endpoint". An `endpoint: <name>` on a `substitute` entry
overrides a catalog's `none`.

### Libraries, CMake and configuration of the simulation

A standalone simulation project is an F´ library (its `library.cmake` builds its
modules). `libraries.sim` lists further libraries the simulation uses: ones vendored
inside the simulation project, or outside it. Each must have a `library.cmake`. Each is a
root of its own: of the FPP analysis, of module names and header paths, and in the
overlay's `library_locations`, before the simulation project itself. A library that lies
inside another root is still its own root, so its modules have the names they have
wherever else the library is used (`SimCommon_Types`, not
`lib_sim-common_SimCommon_Types`). The simulation project's own `settings.ini`, if it has
one, is not read.

`cmake.include` and `cmake.include_early` name CMake files, relative to the simulation
project, that the overlay's root `CMakeLists.txt` includes:

| Key | Where | What exists there | Use it for |
|---|---|---|---|
| `include_early` | After `find_package(FPrime)`, before the framework's and the libraries' modules are added | The F´ CMake API and the cache; no module targets | Variables and functions a library's `library.cmake` expects |
| `include` | After every framework, library, flight and simulation module is added (and after the simulation's configuration overrides), before the deployment | Every module target except the deployment's | `add_library(<Alias> ALIAS <target>)`, `target_link_libraries` edges between existing modules, `target_include_directories` |

A module may name an alias in `DEPENDS` although the alias is only defined in `include`:
CMake resolves link names when it generates, after all of it has been read.

**Configuration overrides.** A module of the simulation that registers
`CONFIGURATION_OVERRIDES` replaces configuration for the simulated build only:

```cmake
# <simulation project>/config/CMakeLists.txt, added by its library.cmake
register_fprime_config(
    CONFIGURATION_OVERRIDES
        "${CMAKE_CURRENT_LIST_DIR}/AcConstants.fpp"
        "${CMAKE_CURRENT_LIST_DIR}/CommandDispatcherImplCfg.hpp"
    INTERFACE
)
```

F´ lets the last registration of a file name win. The overlay holds such modules back
while the simulation's library is read and adds them after the flight project's modules,
so the simulation's file wins over the framework's, a library's and the flight project's,
including a file that only the flight project supplies. The analysis uses the same order.
This is how a simulation raises `ActiveRateGroupOutputPorts`,
`CmdDispatcherComponentCommandPorts`, `CMD_DISPATCHER_DISPATCH_TABLE_SIZE` or
`PRMDB_NUM_DB_ENTRIES` for the instances it adds. Requirements: the call is in a
`CMakeLists.txt` of its own directory (not in `library.cmake` itself), and each file
replaces one that some earlier module supplies; both are checked. The report lists these
overrides apart from flight's.

### What the simulated build takes from the flight build

Design and reasons: [design.md](design.md#what-is-taken-from-the-flight-build).

- **Libraries.** A flight library is built if the patched model uses a file of it, if it is
  under `libraries.keep`, or if it supplies a configuration file that a module of the build
  overrides with `CONFIGURATION_OVERRIDES`. `libraries.drop` on a library of the last kind is
  an error. The report has `libraries.kept`, `libraries.dropped` and, for libraries kept for
  configuration alone, `libraries.kept_for_configuration: [{library, supplies, file,
  overridden_by}]`.
- **Headers of replaced drivers.** `wsts-include/` holds a stand-in for each header of a
  replaced component that no instance uses any more (`driver_headers` in the report).
- **Modules that add other modules** are added once, by their parent (`nested_modules` in
  the report: `[{module, added_by, in}]`).
- **The flight root `CMakeLists.txt`.** Plain `set()` and `option()` before F´ is read
  become cache entries, and plain compile definitions are copied. Everything else that is
  not F´ boilerplate is a warning with the manifest key to use. `cmake.cache` and `defines`
  win over what is carried. The report has
  `flight_cmake: {file, carried_over: [{line, statement, as}], not_carried_over: [{line,
  statement, why, key}]}`.
- **`cmake.exclude_subdirectories`** leaves a module out wherever it is added. One that the
  overlay would add itself is simply not added; one that a library, the framework or another
  module adds is skipped by the overlay's `add_fprime_subdirectory()` (`excluded_modules` in
  the report). Something else must then provide whatever depended on it: a module of the
  simulation, given the original's target name with `add_library(<name> ALIAS <target>)` in a
  file named under `cmake.include`.
- **`cmake.build_on_host`** lists module directories (relative to the flight project) whose
  `CMakeLists.txt` calls `restrict_platforms()` for a platform other than Linux, and that
  the simulated build adds anyway. Flight's own build of such a module is a unit-test
  build or a cross build, so they are often flight logic that a hardware-driven test left
  off the host: a device manager whose test harness needs the target's types. The overlay
  defines `restrict_platforms()` ahead of F´'s, which passes the call through for every
  module but these, and the planner no longer asks for a surrogate for an instance of one.
  Whatever the module needs from the target's toolchain has to exist on the host: this
  does not supply it, and `check-host` and the build say what is missing. Errors: a path
  that is no module directory, the deployment's own directories, and one that
  `cmake.exclude_subdirectories` leaves out. Report: `built_on_host`.
- **Link dependencies that are files of the target's SDK** are reported as warnings, with
  the ways out: take the module's stub variant if it has one, substitute the instances that
  need the module, drop the library, exclude the module, or point the variable at a host
  build with `cmake.cache`. A module is read in the variant the build takes.

### Bridging the host

Recipes and reasons:
[Building on a host that lacks the target's toolchain](vxworks-conversion.md#building-on-a-host-that-lacks-the-targets-toolchain).

- **`cmake.stub_variants`** lists module directories, relative to the flight project
  (`../` allowed, so a module of any library can be named). Each is read with
  `BUILD_TESTING` set, for that `CMakeLists.txt` alone: no unit-test target, no sanitizer or
  coverage flags, no `BUILD_UT`. Errors: a path that is no module directory, the
  deployment's own directories, a module that `cmake.exclude_subdirectories` leaves out, a
  module of a library that is not built, and a module that the build does not add. A module
  with nothing under `if (BUILD_TESTING)` is a warning. Report: `stub_variants`, and
  `testing_variants: [{module, selected, instances, with_build_testing, without,
  registers_unit_tests, variant_with_build_testing_lacks: {depends, include_directories,
  functions}}]` for every module of the build that has such a branch, listed or not.
- **`cmake.cxx_flags`** is a list of flags for every C++ source of the build, or a mapping
  from a module directory to its flags (`"*"` for every module). One entry is one flag
  with its argument. Report: `cxx_flags`.
- **`cmake.bits`** builds the simulated deployment as a 32-bit executable (x86 `-m32`).
  The generated root `CMakeLists.txt` appends `-m32` to `CMAKE_C_FLAGS`,
  `CMAKE_CXX_FLAGS` and `CMAKE_EXE_LINKER_FLAGS` after `project()`, not through
  `cmake.cache`: `project()` has cached those variables already. Absent or 64, none of the
  lines are written. `check-host` compiles a trivial program with the host compiler,
  `-m32` and `cmake.cxx_flags`; when that fails it lists a missing 32-bit runtime
  (`gcc-multilib`/`g++-multilib` on Debian/Ubuntu). Report: `host_requirements.bits`, only
  when it is 32.
- **`BUILD_TESTING` for the whole build** (`cmake.cache`, the flight root `CMakeLists.txt`,
  the flight `default_cmake_options`) is a warning that says what it turns on.
- **`host.ignore`** names what `check-host` should not report.
- **The host check** reads `host_requirements` of the report, which `generate` writes from
  text alone, so that it is the same on every machine: `modules`, `system_headers:
  {<header>: [{module, file, line, condition?}]}`, `libraries`, `packages: {<name>:
  {required, components, needed_by}}`, `sdk_paths`, `search` (include and link directories
  from the simulation's CMake files, `cxx_flags`), `sanitizers`, `bits` (when the manifest
  asks for 32), `flight_toolchain`,
  `flight_compiler`, `ignore`. What a machine answers is in `wsts-host.json` beside the
  report (`compiler`, `flight_compiler`, `missing: [{kind, name, needed_by, remedies,
  hint?}]`, `notes`, `warnings`, `ok`); that file is not compared by `--check` and is not
  meant to be checked in.

### Shims

`shims` lists operating system APIs that project code calls and the toolkit implements on
the host: `vxworks`, the [VxWorks API shim](vxworks-shim.md) (`Wsts/VxWorks`), and `zephyr`, a
small part of [Zephyr's](zephyr.md#code-that-calls-zephyr) (`Wsts/Zephyr`). A third, `cortex-m`, is for
programs without an operating system: it gives `wfi` and a few other instructions in inline assembly
[a meaning on the host](samd.md#the-main-loop) (`Wsts/CortexM`), through a header in front of every source.
For each of the others, the overlay puts the shim's headers on every module's include
path (after the module's own), links the shim into the deployment as a whole archive, and
the host check counts its headers as provided. The calls it implements in simulated time
are left out of the report's "Code that waits on the host". Report: `shims`, and a section
"Operating system shims". Without it, a module that includes one of its headers without a
guard is a warning that names the key, and `check-host` gives the key as the first remedy.

### Files

Every simulated deployment maps the file system of flight software into one **sandbox**
directory on the host: `Os::File`, `Os::FileSystem` and `Os::Directory` of the deployment
(the overlay chooses `Wsts_Os_File` for all three) hand what flight software names — a
target path such as `/ram0/logs/events.log` or `/tffs0/data.bin`, or a relative name such
as `PrmDb.dat` — to the host under that directory, with the same path under it. What the
target had as mounts is a directory tree the sandbox makes when a write needs it;
climbing above the root of the flight file system stays at its root. A path cannot name
anything outside the sandbox, and the raw I/O API of the VxWorks shim (`open()`,
`read()`, `write()` of `ioLib`) does not go through it.

Relative names resolve against the working directory of flight software, which starts at
the root of the sandbox: what `Os::FileSystem::getWorkingDirectory` reports, and what
`changeWorkingDirectory` changes.

`files.sandbox` is where the sandbox is. A relative path is relative to the **generated
directory** of the deployment (the one that holds `wsts-report.json`; for an element of a
system, the element's own directory, such as `wsts/Mission/cdh/`), not to the manifest:
`./wsts-files` in the example's `cdh.yaml` is `wsts/Mission/cdh/wsts-files/`. An absolute
path is used as it is, and `~` is the user's home. The default is the files directory of
the run (`WSTS_DIR`, the log directory unless `run --files-dir` says otherwise), so that
the files of flight software land where they always did. A sandbox of its own —
`./wsts-files`, say — survives the clearing of the log directory between runs.

A sandbox inside the generated directory survives regeneration too: `generate` keeps the
directory at its top (`wsts-files`) and `generate --check` does not compare what is in it.
It cannot be the generated directory itself, nor under a name that `generate` writes there
(the deployment's directory, `WstsAdapted`, `wsts-include`, …) or that `run` clears
(`wsts-logs`). Report: `files`, as written in the manifest, and a line under "Simulation
build and run inputs".

### Dynamics

`dynamics` lists **plants**: dynamics simulators stepped on the simulation's own time
([dynamics.md](dynamics.md), user guide: [Dynamics Simulators](user-guide/dynamics.md)). In
stepped time the run is conducted in lockstep (a single deployment as a system of one), and
before every instant the conductor reads each plant's inputs from the simulation, steps the
plant to the instant's time, and writes the outputs that changed, as bridge actions.

```yaml
dynamics:
  - name: thermal                  # its trace: wsts-logs/dynamics-thermal.jsonl
    python: plants/thermal.py      # or fmu: plants/Thermal.fmu; relative to the manifest
    params: {C: 5.0, P: 10.0}      # create(params), or the FMU's parameters by name
    step: 0.05                     # seconds per exchange; default: before every instant
    inputs:                        # read after an instant
      heater: {gpio: heaterPin}
    outputs:                       # written before the next instant, when they change
      T:
        - {model: tempSensor, key: text, format: "$TEMP,{:.1f}\n"}
        - {model: fpga, key: reg.0x0C, scale: 10, round: true}
        - {gpio: switchPin, above: 45, hysteresis: 5}
```

| Mapping | As an input | As an output |
|---|---|---|
| `gpio: <endpoint>` | The level flight software last wrote (`gpio_get`): 1.0 or 0.0 | `gpio_force`: a level, so a threshold or a truth value; an edge reaches flight software as an interrupt |
| `model: <name>`, `key` | `model_get`: a number where the text is one, else the text | `model_set` of the value as text |
| `register: <endpoint>`, `offset` | `reg_get`: the register, without a flight read | `reg_set`, a whole number |
| `i2c: <endpoint>`, `addr`, `reg` | | `i2c_reg_set`, a byte |
| `supply: <name>` | | `power_feed`: whether a [supply](user-guide/power.md) has anything to give, by a threshold or a truth value |
| `bytes: <endpoint>`, `format` | | `inject_bytes` of the formatted text, when it changes |

Transforms, in this order: `scale` and `add` (value × scale + add); for an output then a
threshold, `above` or `below` (true while the value is past it), with `hysteresis` (how far
back it must go to change again); `round` (to the nearest whole number; implied for
registers); `format` (a Python format string of the value). A plant's output that is text
already is written as it is. One output may go to several places (a list). In a system
manifest each mapping names its `element` (it may be left out when there is one).

A **Python plant** is a file that defines `create(params)`, which returns an object with
`step(t, dt, inputs) -> outputs` (`t`: simulated seconds since start-up at the start of the
step; `dt`: its length; inputs and outputs: dicts by name) and optionally `start(t0)` and
`stop()`. An **FMU** is an FMI 2.0 or 3.0 co-simulation FMU for this machine, loaded with
`ctypes`; its inputs and outputs are the variables of those names (`causality` input and
output), and `params` are set before initialisation. A plant with `step` exchanges at its
start plus whole steps, holding its inputs over each; one without, before every instant.

A **socket** plant runs in a process of its own (`fprime_wsts.plant_socket`): `socket:` is its
address (`tcp:<host>:<port>`, `tcp:<port>`, `unix:<path>`), or a mapping with `address` and
`command`, the server's command line, which is started with the plant in the manifest's
directory (`python` is the conductor's Python; `{address}` and `{port}` are replaced; port 0 is
a free one) and logs to `wsts-logs/dynamics-<name>.log`. The protocol is line-delimited JSON:

| Request | Answer |
|---|---|
| `{"op": "start", "plant", "t0", "params", "inputs": [names], "outputs": [names]}` | `{"ok": true}` |
| `{"op": "step", "t", "dt", "inputs": {name: value}}` | `{"ok": true, "outputs": {name: value}}` |
| `{"op": "stop"}` | `{"ok": true}`; the server may then close |

A failure is `{"ok": false, "error": "..."}`, which stops the conductor with the error. Numbers
are JSON numbers; a double written in its shortest form reads back as the same double.
`python -m fprime_wsts.plant_socket <plant.py> --address <address>` serves a Python plant.

A **fortytwo** plant is NASA's 42 (`fprime_wsts.fortytwo`): `fortytwo:` is a case directory of
42, or a mapping with `case` and `executable` (default: `$FORTYTWO`, else `42` on the `PATH`;
a path that starts with `./` or `../` is relative to the manifest). The case must run in FAST
time without graphics and have one `TXRX` socket, a server that blocks, and the others `OFF`
(`python -m fprime_wsts.fortytwo <case> <new case> --prefix SC[0].qn --step 0.05` makes one so).
42 runs in its own directory on a copy of the case in the log directory, with a free port.
Inputs and outputs are 42's variables as it writes them, with an index for a component of a
vector (`SC[0].svb[1]`, `SC[0].Whl[0].H`); an input vector's other components are those 42
last sent. An exchange is a whole number of 42's steps (`DTSIM`), and 42's `TIME` must move by
`DTSIM` at every step. 42 takes no `params`.

Every action a plant writes carries `"via": "<name>"`, which the recording and the journal
keep. Report: `dynamics`, with each plant's path relative to the generated directory, and a
line under "Simulation build and run inputs". `generate` checks that the models and
endpoints a plant names exist.

### Ground relay

A deployment whose ground link is a socket keeps its driver (`keep`), and the GDS connects
to it as in flight. One whose ground link is not a socket (a radio behind a UART, a
SpaceWire or DMA-fed serial link) has its driver replaced by a byte stream surrogate, and
`ground_relay` carries that surrogate's endpoint to the GDS: `Wsts::GroundRelay` is the
device on the endpoint and connects to the GDS as `Drv.TcpClient` would, at
`WSTS_GROUND_ADDRESS` (`fprime-wsts run --gds` sets it to the GDS's port, and the GDS
listens). Everything above the endpoint, the driver's own framing and buffering, a radio
manager, the framer and deframer, is flight code.

- **Bytes, not frames.** The relay neither adds nor removes anything; the GDS must expect
  what the flight framer writes (`run.gds_args`).
- **Downlink** is written as flight software sends it. While no GDS is connected it is held,
  up to `backlog` bytes, whole sends, oldest dropped first, and written first when one
  connects, so the GDS reads the stream from its first byte (a GDS that joins a CCSDS stream
  mid-packet can lose every packet after it). `backlog: 0` drops it instead, as with no
  station in view. Flight software sees none of this: the surrogate is always ready.
- **Uplink** is applied as an `inject_bytes` action with `"via": "ground"`, under the same
  gate as a bridge client's: recorded (`src: ground`), journaled, and between two ticks in
  stepped time. It posts no `INJECTED` event. Faults on the endpoint act on both directions.
- **Restores.** `run --from` sets `WSTS_GROUND_HOLD_TICK` to the snapshot's tick: the relay
  connects, but reads nothing from the GDS until the run is past that tick, so the replay
  and its check get only what the journal holds. A command sent while the restored run is
  paused there is applied once it is resumed or stepped.
- **A model between.** When what flight software talks to is not the ground's byte stream (a
  DMA engine on a register endpoint, a radio with a command protocol of its own), the relay
  is given an endpoint of its own and a model is its flight side: `ground_relay: {endpoint:
  radioGround, model: radio}`. The generated set-up gives that model the parameter
  `ground_endpoint`, after it is attached on its own endpoint, and the model opens a
  `Wsts::GroundPort` there (`Wsts/Core/GroundRelay.hpp`): `send()` towards the ground,
  and a handler for what the ground sends, called on the thread that applies the uplink
  action. What the model sends on the endpoint is recorded with `src: flight`, being the
  flight side of it. In `responses` replay the model still hears the ground's actions,
  while what it gave flight software is replayed from the recording as well; replay such a
  run in `stimulus` mode, as a restore does. `mission-sim/Models/Transceiver` is the smallest
  such model.
- **The link.** The relay can stand for the radio link as well as for the station's
  socket, in simulated time (`Control::elapsedNs()`), so a stepped run gives the same
  result twice:
  - `uplink_bps`, `downlink_bps`: bits a second. What the GDS sends, or flight software
    sends, waits in a queue and is passed on as the rate allows, in pieces: a command frame
    reaches the flight deframer over several ticks, as from a radio. 0 (the default) passes
    it on at once. Downlink beyond `downlink_buffer` bytes queued is dropped whole sends at
    a time (`ground.dropped_bytes`); the uplink queue is not bounded.
  - `passes`: when the station is in view. A list of `[start, end]` windows in seconds, or a
    mapping `{period, duration, offset}` for a pass every `period` seconds from `offset`.
    Outside a pass the uplink is discarded (`ground.uplink_dropped_bytes`) and so is the
    downlink (`ground.dropped_bytes`); at loss of signal what is queued is discarded, and
    `sim.log` has a line at each acquisition and loss. With no `passes` the link is always up.
  - Bit errors and bursts are faults on the endpoint (`bit_errors`, `burst_errors`, see
    "Faults"), in either direction.

  Every one of them can be changed while a run is up, as the relay's parameters:
  `model_set ground_relay <key> <value>` with `uplink_bps`, `downlink_bps`,
  `downlink_buffer`, `passes` (`"0-600,5400-6000"`, empty for always up), `pass_period`,
  `pass_duration` and `pass_offset`. That is an action: recorded, journaled and restored.
  `model_get` reads them back, and `in_pass` too. Flight software sees none of this, as
  with a radio whose link is down: it keeps sending.
- **Stopping.** The generated set-up calls `Control::beginStop()` and stops the relay in the
  `stopTasks` phase: from there on an action from outside neither waits for a tick nor for
  the work it caused, which no task may be left to finish.
- **Status:** `ground.up`, `ground.endpoint`, `ground.connections`, `ground.uplink_bytes`,
  `ground.downlink_bytes`, `ground.held_bytes`, `ground.dropped_bytes`, `ground.in_pass`,
  `ground.queued_uplink`, `ground.queued_downlink` (bytes waiting for the rate),
  `ground.uplink_dropped_bytes` (`WstsBridge.status()["ground"]`).

Errors: no surrogate bound to the endpoint, one that is not a byte stream surrogate (unless
`bytestream_endpoint`), a byte stream model or a link end on the endpoint, a model named
`ground_relay`, and a socket ground link the manifest also keeps. With `model`: no such
model, an endpoint a surrogate is bound to, and one another model uses. Of the link: a rate
or buffer that is not a whole number, a window that ends before it starts, a periodic pass
without `period` and `duration` or longer than its period, and negative times. Report:
`ground_relay: {endpoint, instance}` (or `{endpoint, model}`), and a fidelity note.

### Surrogates of another kind, or with other port names

A `substitute` entry, or a catalog entry, may say how a surrogate differs in shape:

- `ports` maps flight port names to the surrogate's. Port types and directions must still
  match. An empty value says the surrogate has no such port: flight connections on it are
  commented out in the patched model and listed as fidelity notes. Renames and removals
  are applied wherever the connection is written: in the deployment's topology, in a
  subtopology, or in the `port x = instance.port` line that exports it.
- `queue_size`, `stack_size`, `priority`, `cpu` are written into the instance definition
  when the surrogate is queued or active. A queued or active surrogate that replaces an
  instance without a queue gets `queue size 10` and a warning if none is given.
  Attributes the surrogate's kind does not take are removed.

- `bytestream_endpoint`, `gpio_endpoint`, `i2c_endpoint` and `spi_endpoint` (`true`) say what the surrogate's endpoint
  carries, when its ports have names of their own and do not tell. Models, simulators and links of that kind
  may then use it. On an SPI endpoint, `<endpoint>_<n>` is chip *n* of a driver that selects chips itself.

In a catalog, `ports` applies whatever is replaced and `ports_for: {<component>: {...}}`
to one replaced component.

### CMake cache variables

`cmake.cache` entries are written as `set(<NAME> "<value>" CACHE STRING ...)` in the
overlay's root `CMakeLists.txt`, before `find_package(FPrime)`, so a library that reads
them in its `library.cmake` sees them. A list is written as a CMake list. Precedence,
highest first: `-D` on the command line (`fprime-util generate -DNAME=...`), then
`cmake.cache`, then the flight project's `default_cmake_options`, from which a variable
that `cmake.cache` sets is left out.

`project()` has already run where the entries are written, and it puts some variables in
the cache itself: `CMAKE_<LANG>_FLAGS…`, `CMAKE_<LANG>_COMPILER`, the linker flags,
`CMAKE_BUILD_TYPE`, `CMAKE_INSTALL_PREFIX`. An entry for one of those changes nothing, and
the generator warns. Compiler flags go under `cmake.cxx_flags`. The others are passed when
configuring, as `fprime-util generate -DNAME=VALUE` (directly: after `--`, and for a value
with a space in it, `fprime-util` takes the text for the name of a toolchain); the report
lists them as `configure_options`, and `fprime-wsts build` passes them.

## System manifest (`wsts-system.yaml`)

For a flight system of several computers. See [systems.md](systems.md).

```yaml
system: Mission                  # required: a name for the system
ground: cdh                      # element the GDS connects to; default: the first
output: wsts/Mission             # default: wsts/<system>, relative to this file
merge: [--permissive, --prefer-primary, --namespace-all]   # options of fprime-merge-dictionary for `run --gds`
elements:                        # required: element name -> deployment manifest
  cdh:
    manifest: cdh.yaml           # relative to this file
    ids: [0x00000000, 0x1FFFFFFF]  # IDs routed to this element; its WSTS instances go inside
    bridge: tcp:50100            # default: the manifest's, else tcp:50100, tcp:50101, ...
  payload: payload.yaml         # short form
  camera:
    manifest: camera.yaml
    power: {switch: cdh.cameraPower, on_when: high}   # the GPIO endpoint of another element that switches this
                                 # computer (docs/user-guide/power.md); on_when: high (default) or low
  sensor:
    manifest: sensor.yaml
    gds: false                   # leave its dictionary out of the GDS's (and out of the version
                                 # check): its items reach the ground only as another element's
links:
  - name: hub                    # also the name faults are addressed by
    kind: bytestream             # default; datagram: connectionless, one message per datagram;
                                 # gpio: a level from the pin flight software at `a` writes to an input at `b`;
                                 # bus: one master at `a`, a list of boards at `b` (see "Bus links" in systems.md)
    a: cdh.hubDriver             # <element>.<instance>: a byte stream driver instance;
                                 # qualified names work too (cdh.RadioLink.uart)
    b: payload.hubDriver
    baud: 115200                 # the line's timing, all optional (see "Link timing" in systems.md): bits a second,
    bits_per_byte: 10            # bits on the line per byte (default 10, a UART's 8N1),
    latency_ms: 2.5              # propagation; the only one a gpio link takes,
    tx_buffer: 65536             # bytes that may wait for the line at an end before a message is lost
                                 # (a bus also: duplex: half or full, collisions: true or false)
    merge_messages: false        # true: several sends may come in one read, as on a TCP connection; bytestream links
                                 # only (see "Merging messages" in systems.md)
```

An instance at the end of a link is substituted even if no catalog entry replaces its
component (with `Wsts.SimByteStream`, chosen by `link`). It cannot be listed under `keep`,
and its endpoint cannot also have a `bytestream` model.

A `gpio` link carries a pin level, one direction only (`a` drives `b`; the reverse is a second
link with the ends swapped): a `Wsts::LinkGpio` model, its ends replaced by `Wsts.SimGpio`
unless a surrogate says `gpio_endpoint: true`, and an end may instead be a pin listed under
`gpio_endpoints` of its element's manifest ([Links](systems.md#links)).

`dynamics` takes the same plants as a deployment's manifest ([Dynamics](#dynamics)), each mapping
with the `element` it reads or writes: a plant can read one computer's actuator and give another's
sensor what it sees. They go to `wsts-system.json`, and the system's conductor steps them.

A `datagram` link carries the same traffic over connectionless Unix datagram sockets: a
`Wsts::LinkDatagram` model instead of `Wsts::LinkByteStream`, one `sendto()` per message
(length, the times it is on the line and has arrived at, bytes), each end bound at
`<WSTS_LINK_DIR>/<link>.a.sock` (`a`) and `<link>.b.sock` (`b`) — `address` and
`address_b` set the two paths. It has no connection: a send with no peer's socket is
dropped in real time and held in an outbox in lockstep. Faults, recording and replay apply
as on a stream link; it counts in `links` but never in `links_up`.

## Surrogate catalog

```yaml
surrogates:
  - surrogate: Wsts.SimTick
    replaces: [Svc.LinuxTimer, VxWorksSvc.VxWatchDogTimer]
    options: "mode=block"
    options_for: {VxWorksSvc.VxWatchDogTimer: "mode=thread tick_hz=60"}
    compat: |      # C++ for topology code: declarations that lived in the driver's header
      ...
```

A catalog entry may also carry `ports`, `ports_for`, `queue_size`, `stack_size`, `priority`
and `cpu` (see [Surrogates of another kind](#surrogates-of-another-kind-or-with-other-port-names)), and `needs`,
components without which the entry is left out: those of a library whose types the surrogate's own FPP uses.

Built-in surrogates (`catalog/wsts-catalog.yaml`):

| Surrogate | Interface | Replaces | `wstsBind` options |
|---|---|---|---|
| `Wsts.SimByteStream` | `Drv.ByteStreamDriver` + `allocate`, `deallocate`, `run` | `Drv.PosixUartDriver`, `Drv.LinuxUartDriver`, `VxWorksDrv.VxWorksUartDriver`; any byte stream driver at the end of a system link (`Drv.TcpClient`, `Drv.TcpServer`, `Drv.Udp`) | `chunk=<bytes>` largest buffer per `recv` (default 1024) |
| `Wsts.SimI2c` | `Drv.I2c` | `Drv.LinuxI2cDriver` | |
| `Wsts.SimSpi` | `Drv.Spi` | `Drv.LinuxSpiDriver` | |
| `Wsts.SimGpio` | `Drv.Gpio` (one pin per instance) | `Drv.LinuxGpioDriver` | |
| `Wsts.SimRegister` | 32-bit and 64-bit register reads and writes, an interrupt output ([Register blocks](#register-blocks)) | nothing by itself: the manifest names a project's register interface component | `irq=serial\|direct\|off` |
| `Wsts.SimSpaceWire` | `Drv.PassiveBufferDriver` (one packet a buffer) + `allocate`, `deallocate`, `run` ([SpaceWire](user-guide/spacewire.md)) | nothing by itself: F´ has no SpaceWire driver, so the manifest names the project's | |
| `Wsts.SimTick` | `Drv.Tick` | `Svc.LinuxTimer`, `VxWorksSvc.VxWatchDogTimer` | `mode=block\|thread\|interrupt`, `tick_hz=<n>`. `interrupt`: the [main loop](samd.md#a-project-with-its-own-drivers) of a program without an operating system takes a tick at each `wfi` |
| `Wsts.SimTime` | `Svc.Time` (the time port; no bus endpoint) | `Svc.PosixTime`, `Svc.ChronoTime`, `Svc.OsTime` | |

Those for the drivers of `fprime-zephyr` and `fprime-samd` are in [zephyr.md](zephyr.md#what-replaces-what)
and [samd.md](samd.md#what-replaces-what).

Stock components that are not surrogates, for instances the simulation adds:
`Wsts.BusByteStreamDevice`, `Wsts.BusI2cDevice`, `Wsts.BusSpiDevice` and
`Wsts.BusGpioDevice` (the device on a byte stream, I2C, SPI or GPIO endpoint, see
`devices`) and `Wsts.SimCycle` (a cycle source with its own rate, see `clocks`).

## Actions

Used identically by the bridge, scenario files and (through its commands) `Wsts.SimControl`.

| `op` | Fields | Effect |
|---|---|---|
| `pause`, `resume` | | Stop / restart the simulation tick |
| `reboot` | `cause`=`requested`, `reset`=false | Power-cycle the computer: it goes down when the tick it is in is finished, and `fprime-wsts run` (or whoever started it) boots it again after `reboot.boot_ms`. With `reset` its devices stay powered, and keep their registers. See [Reboots](user-guide/reboots.md). `status` has `boot`, the number of this boot, `boot_kind` and `boot_cause`, why it booted, and `reboot`, the cause, from the action until it is down |
| `step` | `ticks`=1 | Run until the tick count is `ticks` higher, then pause (`SimPaused`). Exact from a paused simulation and from a scenario; `pause` or `resume` ends a step under way. `status` has `stepping`, the ticks still to go |
| `set_stepped` | `stepped`=true, `lockstep` | Stepped time: a tick is taken when flight software has finished the last one, not when the wall clock says so; what a bridge client sends is applied between two ticks. `false` returns to real time. `status` has `stepped`, `sim_seconds`, `tick_period_ns`, `clock_offset_ns` (how far flight software has set its wall clock, in either mode) and, after a tick that did not finish, `stuck`. `lockstep: true` (an element of a system stepped as a whole): a tick is taken only when the system's conductor grants one (`advance`), and what links bring is held until the first tick after the simulated time it was sent at (what flight software sends while an action is applied, between two ticks, counts as sent at the next tick, which the action is recorded in); `step` is then refused. `lockstep: false` delivers what the links hold |
| `set_rate` | `rate` (0.01–1000) | Simulated time per wall-clock time. In stepped time a limit, and 0 (the default there) is none |
| `fault_set` | `endpoint`, `kind`, `dir`=`both`, `arg`=0, `count`=0, `ticks`=0 | Arm a fault; `count`/`ticks` of 0 mean unbounded |
| `fault_clear` | `endpoint`=`*` | Remove faults |
| `inject_bytes` | `endpoint`, `data` (hex) or `text`, `via` | Bytes to flight software as if from the device. `via: ground` marks what a [ground relay](#ground-relay) received from the GDS: recorded with `src: ground`, and no `INJECTED` event |
| `inject_packet` | `endpoint`, `data` (hex) | One packet to flight software on a packet (SpaceWire) endpoint, as if a node had sent it |
| `gpio_force` | `endpoint`, `level` | Drive a GPIO input |
| `i2c_reg_set` | `endpoint`, `addr`, `reg`, `value` | Set a register of a register-addressed I2C model |
| `reg_set` | `endpoint`, `offset`, `value` | Set a register of the register block on an endpoint, without a flight write (no write mask, no hook). 64-bit values may be given as `"0x…"` strings |
| `irq_raise` | `endpoint`, `number`=0 | Raise an interrupt of the register block on an endpoint |
| `model_set` | `model`, `key`, `value` | Set a model parameter |
| `file_corrupt` | `path`, `offset`=0, `count`=1, `mask`=255 | XOR `count` bytes of a file of flight software from `offset` (negative: from the end) with `mask`, as it is stored. `path` is as flight software names it. See [Storage faults](user-guide/storage.md) |
| `file_truncate` | `path`, `size`=0 | Cut a file of flight software off after `size` bytes |
| `power_set` | `supply`, `state`: `on`, `off` or `auto` | Switch a supply of the manifest's `power`, or another computer this one powers, whatever its pin and a plant say; `auto` gives it back to them. See [Switched power](user-guide/power.md) |
| `power_feed` | `supply`, `on` | A plant's: whether there is anything to switch on. Off, the supply is off whatever its pin says |
| `record_start` / `record_stop` | `path` | Record bus traffic and actions |
| `scenario_load` | `path`, `mode`=`stimulus` | Load a scenario or recording. `mode`: `stimulus`, `responses`, or `journal` for the journal of a snapshot, all boots of a run in one file ([Snapshots](snapshots.md#phases-2-to-4-what-is-built)) |
| `scenario_start` / `scenario_stop` | | |
| `log` | `text` | Marker event |

Relative `path` values resolve against the directory in `WSTS_DIR` (`fprime-wsts run` sets it
to the log directory, or `--files-dir`).

### Faults

`dir` is `both`, `to_device` (flight software → device) or `to_flight`.

| `kind` | Byte stream | I2C / SPI | GPIO | Register | Packet (SpaceWire) | `arg` |
|---|---|---|---|---|---|---|
| `drop` | Data discarded | Transaction fails (write or read error) | Write ignored; input change ignored | A write is lost; a read fails (all ones) | The packet is lost | |
| `corrupt` | Every byte XOR `arg` | Written or read bytes XOR `arg` | | The value written or read XOR `arg` | Every byte XOR `arg`, its address bytes too: it may go astray, and its CRCs fail | 8-bit mask; for a register all 32 bits |
| `delay` | Held for `arg` ms | Held for `arg` ms | Held for `arg` ms | Held for `arg` ms | Held for `arg` ms | milliseconds |
| `duplicate` | Delivered twice | | | | Delivered twice | |
| `error` | Send returns an error status | Transaction returns status `arg` | Call returns status `arg` | The model is not reached; a read is all ones | The send fails (the buffer driver interface has no status: the surrogate returns the buffer, and the packet is not sent) | driver status value (0 means 1) |
| `stuck` | Data discarded | Read bytes all `arg` | Reads return `arg`; writes ignored | Reads return `arg`; writes ignored | The packet is lost | value |
| `bit_errors` | One bit flipped every `arg` bits on average | | | | One bit flipped every `arg` bits on average | mean bits between errors (a bit error rate of 1/`arg`); not 0 |
| `burst_errors` | A burst every `arg` bytes on average: 1 to 16 consecutive bytes replaced by random ones | | | | As for a byte stream | mean bytes between bursts; not 0 |

`slow` is a fault of a task and has no endpoint: the target is `task:<name>`, or `task:*` for every
task of flight software. Each message the task takes costs `arg` microseconds of processor time (at
least 1) before it is handled; `count` counts messages, and `dir` means nothing
([Slow tasks](user-guide/control.md#slow-tasks)). `task:main_loop` is the main loop of a deployment without an
operating system, whose passes count as messages ([Processor speed](user-guide/processor.md)).

Files of flight software are the targets `file:<path>` (`*` in it stands for any characters) and, for opening them,
`file:<path>:open`, which takes `error` and `delay`. On `file:<path>`, `to_device` is writing and `to_flight` reading:

| `kind` on `file:<path>` | Effect | `arg` |
|---|---|---|
| `drop`, `corrupt`, `delay`, `error`, `stuck`, `bit_errors`, `burst_errors` | On what is written or read ([Storage faults](user-guide/storage.md#what-can-go-wrong)); `duplicate` is refused | As above; for `error` a status of `Os::File`, 1 to 11, or 0 for `OTHER_ERROR` |
| `full` | That many more bytes fit; removing and truncating give room back. `count` counts writes that did not fit | bytes. `arg` of the armed fault is what fits now |
| `cut_off` | The computer is reset when that many more bytes are written, once | bytes |
| `unsynced` | At the next boot each file has what it had when it was last synced. `count` counts files that lost data | |

`bit_errors` and `burst_errors` act on byte streams and packets: the errors fall where the
count of bits or bytes since the last one says, across sends, as on a serial line, and a
send can have several or none. `count` counts errors (bursts), not sends. Where they fall
comes from a generator seeded with the endpoint's name and the fault's number, never the
host: two stepped runs get the same errors. They apply after `corrupt`, and not to what
`drop` or `stuck` discarded.

On a ground link an error can cost more than the frame it falls in: when it makes the frame's
length field larger, the flight deframer waits for that many bytes, and takes the commands
that follow for them.

For I2C, status values are those of `Drv.I2cStatus` (1 address, 2 write, 3 read, 5 other).

On a register endpoint a write travels `to_device`, and a read `to_flight`: a fault in one
direction leaves the other alone. Register ports have no status, so the status of a failed
access (1 nothing there, 2 write, 3 read, 4 width, 5 other; or `arg` of an `error` fault)
is in the recording and not in flight software, which reads all ones.

The interrupts of a register endpoint are a fault target of their own, named
`<endpoint>:irq`. Faults on the endpoint itself do not touch them.

| `kind` on `<endpoint>:irq` | Effect |
|---|---|
| `drop` | The interrupt is lost |
| `duplicate` | It is delivered twice |
| `delay` | It is held for `arg` ms, on the thread that raised it |
| `corrupt` | The interrupt number XOR `arg` |

## Scenario and recording files

One JSON object per line. Blank lines and lines starting with `#` are ignored.

- Action lines have `tick` (relative to scenario start) and the action fields above. A
  step at tick T applies at the start of tick T in real time. In stepped time it applies
  between ticks T-1 and T, after T-1's work is finished and before T is taken, as an
  action from a bridge client does: a `pause` there leaves T untaken, and a `step` after
  it takes the same ticks it took when it was recorded. The recorder writes an action
  with the tick it takes effect in: one applied by a scenario inside a tick, at that tick;
  one from outside, at the next tick to begin. So a stepped run that a client drove
  between steps replays from its recording to the same bytes (`tests/e2e/test_stepped.py`).
  Recordings made before this rule replay their actions from outside one tick earlier.
- Recording lines have `rec` (`bs_tx`, `bs_rx`, `i2c`, `spi`, `gpio_out`, `gpio_in`,
  `reg_rd`, `reg_wr`, `reg_irq`, `pkt_tx`, `pkt_rx`),
  `tick`, `endpoint`, `src` (`flight`, `model`, `link`, `inject`, `ground`, `replay`) and the data. They are
  ignored in `stimulus` mode and replayed in `responses` mode. A packet flight software sent
  (`pkt_tx`) has its whole `data`, its `status`, and the logical address it was routed to
  (`addr`; none for a packet without one); a packet to flight software (`pkt_rx`) has its
  `data`, and in `responses` mode is delivered again at its tick, the nodes bypassed. Recorded I2C and SPI
  responses are served in the order flight software asks for them, separately for each
  endpoint and, on I2C, each device address: devices that share a bus keep their own
  responses even when the replay interleaves their transactions differently.
- Register lines:

  ```json
  {"rec": "reg_rd", "tick": 4, "endpoint": "fpgaRegs", "src": "flight", "offset": "0xc", "width": 4, "read": "d7000000", "status": 0}
  {"rec": "reg_wr", "tick": 4, "endpoint": "fpgaRegs", "src": "flight", "offset": "0x10", "width": 4, "write": "2a000000", "status": 0}
  {"rec": "reg_irq", "tick": 20, "endpoint": "fpgaRegs", "src": "model", "number": 1}
  ```

  `offset` is a `"0x…"` string, because an offset may use all 64 bits. `read` and `write`
  are the value as little-endian bytes, `width` of them. In `responses` mode recorded reads
  are served separately for each endpoint and offset, in the order they were recorded for
  that offset; when those are used up, a read of the offset fails (status 5, all ones).
  Writes are recorded and reach no model, and interrupts come from the recording: those a
  model raises during the replay are suppressed.

A **merged recording** (`fprime-wsts run <system> --record-merged F`) is the same lines,
each with `"element": <name>` as its first field: every element's recording in one file,
the elements in the order of the system's elements, and within one element in the order it
recorded them. Ticks stay relative to each element's own recording start, so the lines are
not in tick order across elements and are not re-sorted. `--scenario-merged F` (or
`WSTS_SCENARIO` per element, split by the launcher) turns it back into one file per element,
with the key removed, and plays each on its element from start-up.

## Bridge protocol

Newline-delimited JSON. A client sends `{"id": n, "op": …}` and receives
`{"id": n, "ok": true, …}` or `{"id": n, "ok": false, "error": "…"}`. Beyond the actions:

| `op` | Purpose |
|---|---|
| `status` | Tick, run state, fault and scenario state, bus counters, endpoint names, and `links` / `links_up` (link ends of a system element, and how many have a connected peer: a datagram link counts in `links` and never in `links_up`). Also what flight software has been given and not finished: `counting` (the deployment's queue counts it), `activity` (messages waiting for a task or being handled, and work of the simulation's own threads, now), `work` (the total since start-up) and `busy_ticks` (ticks taken while work of an earlier one was outstanding). With [`memory`](user-guide/memory.md) in the manifest, `memory.<value>` (Python's `status()` gives them as `memory`): `ram`, `static`, `left` (for the stack), `least_free`, `stack`, `heap`, `interrupts`, `tick`, `calls` and `path` of the deepest point, and `queue.<name>.depth` and `.most`. With [`cpu`](user-guide/processor.md), `cpu.<value>` (gathered as `cpu`): `load` (percent, since the boot), `last_us` and `longest_us` (passes of the main loop), `longest_tick`, `longest` (what ran in it), `late_passes`, `ticks_lost`, and `step_ps` and `ordinary_steps`, from which the times come. `power.<supply>`: `off`, `settling` or `on` (`WstsBridge.status()` gathers them into `power`); for one that powers another computer also `power_cuts.<supply>`, how often it went off since this computer booted, and `power_down.<supply>`, whether it is on while this computer is down. `exchange_in_grant`: `advance` takes a plant's actions and queries (an element built by an older toolkit lacks it, and the conductor asks it separately). For stepped time: `lockstep`, `settled` (start-up has settled), `turn_passed_on` (the threads that blocked in the host in the middle of the run and were passed over, `<task> (<times>), …`; absent when there were none), `stuck` (where the work of a tick that did not finish is), `hung` (the tasks that simulated time goes on without, `<task> since tick <n>, …`), `scenario_due` (the scenario has steps to apply before the next tick, or an action is being applied), and for each link `link.<name>.sent` and `link.<name>.received`, the messages its end sent (or holds for a peer not yet connected, in lockstep) and received (`WstsBridge.status()` gathers them into `link_traffic`). A link with timing adds, in microseconds of simulated time, `.busy_us` (the line has carried what this end sent for), `.queue_us` (until all it has sent is on its way) and `.longest_wait_us`, and the messages `.lost` (no room in the transmit buffer) and received garbled by `.collisions` |
| `advance` (`ticks`=1, `expect.<link>`, `timeout_ms`=30000, `actions`, `queries`) | Lockstep only: the conductor of a system grants ticks and waits until they are taken and finished. `expect.<link>`: the messages that link will have received before the tick (what the other end had sent); the tick waits for them, and if they do not come within `WSTS_STEP_LIMIT_MS` it does not finish (`stuck` names the link). Answers the status, with `done` and `applied`. It carries the exchange of the [plants](#dynamics) with the element: `actions`, applied before the grant as a `batch` is (if one fails, nothing is granted and `applied` says how many were), and `queries`, one per line (`gpio_get`, `model_get`, `reg_get` with their fields), answered after the ticks as `query.<i>`, from 0, as the query itself would answer (`level` or `value`). Both are checked before anything is applied or granted; a query that fails after the ticks fails the request, with the ticks taken |
| `model_get` (`model`, `key`) | A model's value as text, `value` (`Model::get`: `text`, `hex`, `period` of `Wsts::ScriptedByteStream`; a register of `Wsts::RegisterMapI2c`, by number; `reg.<offset>` of `Wsts::RegisterFile`; `mem.<address>` of `Wsts::RmapTarget`, a byte). Reading changes nothing and is not recorded |
| `reg_get` (`endpoint`, `offset`) | A register of the block on a register endpoint, as `"0x…"`, without a flight read: no read hook, a read-clears register not cleared, nothing on the bus. Fails at an offset the block has not defined |
| `go` | Let a boot that was started with `WSTS_BOOT_HOLD` go on |
| `batch` (`actions`) | Several actions, one JSON object per line of `actions`, applied in order between the same two ticks (one `ActionGate`), each executed and recorded as if it had come by itself. Stops at the first that fails; `applied` says how many were. `step`, `batch`, recording and scenario actions are refused. What a plant's coupling writes |
| `wait_quiescent` (`timeout_ms`=1000) | Wait until `activity` is zero: flight software has finished everything it was given (and, in stepped time, the tick being taken is finished). Answers `quiescent`, `activity` and, when it is not, `holding`: the queues with work outstanding, as `<queue>: <messages>, …`. Meaningful while paused |
| `subscribe` | Start receiving `{"ev": "rec", …}`, `{"ev": "action", …}` and `{"ev": "sim_event", …}` |
| `gpio_get` (`endpoint`) | Level flight software last wrote |
| `bus_stats` | The traffic of each endpoint since start-up (endpoints nothing has used yet with zeros), flat: `bus.<endpoint>.<counter>` with `transactions`, `to_device` (what flight software did: sends, reads, writes, transfers, pin writes), `to_flight` (what reached it unasked: received bytes, input levels, interrupts), `bytes_to_device`, `bytes_to_flight`, `errors`, `unanswered`, `fault_hits` (an endpoint's interrupts included) and `last_tick`; and `bus.<endpoint>.at.<address>.<counter>` (`transactions`, `errors`, `unanswered`) for each I2C address and register offset, the address in hex (`0x68`). `unanswered` counts what nothing answered: no device on the endpoint, none at the I2C address, nothing at the register offset (`NO_DEVICE`, from the bus or a `RegisterFile` that has not defined the offset). Byte streams and GPIO pins have no answer to miss (a client may serve them by subscribing) and are never `unanswered`. `WstsBridge.bus_stats()` nests them: `{endpoint: {counter: n, …, "addresses": {"0x68": {…}}}}` |
| `tick_times` | Stepped time: how long the ticks took in host time, each from its start until its work was finished (the cycles of the simulation's own clocks in it included, the pace of `set_rate` and what was done between two ticks not), flat: `ticks` (ticks timed), `mean_us`, `max_us`, `over_period` (ticks that took longer than the tick period: on the target they could have overrun, which stepped time hides) and `slowest.<i>.tick`, `slowest.<i>.us` for the five slowest, slowest first. Ticks taken in real time, and one that did not finish (`stuck`), are not timed. A hint, never a failure: the host is not the target, and nothing of it reaches flight software, so two runs still record the same bytes. `WstsBridge.tick_times()` nests it: `{"ticks", "mean_ms", "max_ms", "over_period", "slowest": [{"tick", "ms"}, …]}` |
| `attach` (`endpoint`, `kind`: `i2c`\|`spi`, `addr`) | Become the device model (at `addr`; for SPI, the endpoint's one device). When the client disconnects, its devices leave the bus and other devices on the endpoint stay. The sim then sends `{"ev": "i2c_req", "rid", "endpoint", "addr", "write", "rlen"}` and waits up to 2 s for `{"op": "reply", "rid", "status", "data"}` |
| `attach` (`endpoint`, `kind`: `packet`, `addr`: 32–255 or `"any"`) | Become the node at a logical address of a packet (SpaceWire) endpoint, in place of a model there, which answers again when the client disconnects. The sim sends `{"ev": "pkt_req", "rid", "endpoint", "addr", "data", "rlen": 0}` with each packet routed there, from its logical address on, and waits for `{"op": "reply", "rid", "status": 0, "data"}`: the reply packet, or empty for none. Packets at other times go through `inject_packet` |
| `attach` (`endpoint`, `kind`: `register`) | Become the register block. The sim sends `{"ev": "reg_req", "rid", "endpoint", "access": "read", "offset": "0x…", "width", "rlen"}` or `{…, "access": "write", "offset", "width", "value": "0x…", "rlen": 0}` and waits up to 2 s for `{"op": "reply", "rid", "status", "data"}`, where `data` is the value read as little-endian hex (`width` bytes; empty for a write). Raise the block's interrupts with `irq_raise`. When the client disconnects, the block that was on the endpoint before answers again |

Byte stream and GPIO models need no `attach`: subscribe, watch `bs_tx` / `gpio_out`
records, and answer with `inject_bytes` / `gpio_force`.

`run.models` in the manifest names Python files that define `serve(sim)`; `fprime-wsts run`
starts them in one process (`python -m fprime_wsts.models --bridge <address> <file>...`, log
in `wsts-logs/models.log`) against a deployment started paused, and resumes it when every
`serve` has returned. The report lists them under `run.models`.

`WstsBridge.step()` returns when the ticks have been taken and flight software is quiescent
again; `wait_quiescent()` waits for that by itself and raises with the queues that hold
work up.

`fprime_wsts.bridge.WstsBridge` wraps all of this (`step`, `wait_quiescent`, `bus_stats`, `serve_i2c`, `serve_spi`,
`serve_bytestream`, `serve_gpio`,
`serve_register`, `raise_irq`, `reg_set`, `register_accesses`, `model_get`, `reg_get`, `batch`,
and `submit` to wait on several simulations at once). `fprime_wsts.bridge.WstsSystem` holds one `WstsBridge` per element of a
system and addresses faults by link name. In lockstep it steps the system as a whole:
`set_stepped()`, `step(seconds=…)` or `step(instants=…)`, `time()`, `run_scenario(path)`,
through `fprime_wsts.lockstep.Conductor`, which has bridge connections of its own (`advance`
blocks its connection until the ticks are finished). The conductor steps the system's plants
([Dynamics](#dynamics)) before each instant, their writes and reads carried in the grants; `dynamics()` is what they were last given and
gave, and `WstsSystem(..., dynamics=False)` leaves them out.

### System scenarios

In lockstep a scenario can be written for the whole system, on one time base
(`fprime-wsts run <system> --stepped --scenario F`, `WstsSystem.run_scenario(F)`). Each line
is an action with `time`, in simulated seconds from the start of the scenario, and the
`element` it is for, or for `fault_set` and `fault_clear` the `link` (faulted at its `a` end,
`direction` as for `WstsSystem.fault_set`):

```json
{"time": 1.0, "element": "payload", "op": "inject_bytes", "endpoint": "sensorUart", "text": "$TEMP,95.5\n"}
{"time": 2.0, "link": "hub", "op": "fault_set", "kind": "drop", "direction": "b_to_a"}
{"time": 3.0, "link": "hub", "op": "fault_clear"}
```

An action is applied between two instants, once the system's time has reached its own: the
injection above after the instant at 1.0 s, before Payload's tick 21 and Cdh's tick 11. Each
element records it at the tick it takes effect in, its own: Payload's 21. Lines at one time keep their order; blank lines and
lines starting with `#` are skipped.

## Environment variables read by a simulated deployment

| Variable | Meaning |
|---|---|
| `WSTS_BRIDGE` | Bridge address, overriding the manifest |
| `WSTS_SCENARIO`, `WSTS_SCENARIO_MODE` | Scenario to load and start at start-up |
| `WSTS_RECORD` | File to record to from start-up |
| `WSTS_DIR` | Base directory for relative scenario and recording paths; also the sandbox of the files of flight software when `WSTS_FILES_DIR` is not set |
| `WSTS_FILES_DIR` | The sandbox of the files of flight software (see "Files"), over `WSTS_DIR`. Set by `fprime-wsts run` from the manifest's `files.sandbox` |
| `WSTS_STEPPED` | `1`: stepped time; `0`: real time, whatever the manifest's `time.mode`. Set by `fprime-wsts run --stepped` / `--realtime` |
| `WSTS_LOCKSTEP` | `1`: an element of a system stepped as a whole (implies stepped time): its ticks are granted by the conductor. Set by `fprime-wsts run <system> --stepped` |
| `WSTS_EPOCH` | Where simulated time starts, seconds since 1970, over the manifest's `time.epoch` |
| `WSTS_STEP_LIMIT_MS` | Stepped time: wall-clock milliseconds a tick may take to finish before it is reported and the simulation pauses, or goes on without the tasks that hang (default 10000) |
| `WSTS_HUNG_TASK` | `watchdog`, `stop` or `go_on`, over the manifest's `time.hung_task` |
| `WSTS_GROUND_ADDRESS` | `host:port` the [ground relay](#ground-relay) connects to. Set by `fprime-wsts run --gds`; without it the relay drops downlink |
| `WSTS_GROUND_HOLD_TICK` | The ground relay reads nothing from the GDS up to this tick. Set by `fprime-wsts run --from` to the snapshot's tick |
| `WSTS_BOOT_FILE` | Where the deployment keeps what its next boot takes over (and in `<file>.kept`; what its devices hold, as it ends, in `<file>.devices`), for who starts it again when it exits with code 86. Set by `fprime-wsts run`, as the next ones are; without it a deployment that reboots just exits |
| `WSTS_BOOT`, `WSTS_BOOT_CAUSE`, `WSTS_START_TICK` | A later boot: its number, why, and the tick it joins the run at |
| `WSTS_BOOT_HOLD` | `1`: a later boot takes no tick until the bridge's `go`, so that Python models are back at their endpoints first |
| `WSTS_BOOT_CLOCK` | `epoch`: flight software's clock starts again with this boot (`reboot.clock`) |
| `WSTS_START_PAUSED` | `1`: start paused. `fprime-wsts run` sets it for a deployment with `run.models`, and resumes once they are attached |
| `WSTS_MEMORY` | The file with what each function takes of the chip's stack (`memory`), which `fprime-wsts run` writes from the chip's program at every start |
| `WSTS_CPU` | The file with what a step of flight code takes on the chip (`cpu`), and what each function belongs to, which `fprime-wsts run` writes at every start |
| any in `run.env` or `--env` | Set by `fprime-wsts run` and the pytest plugin for the simulator components' phase code |
| `WSTS_LINK_DIR` | Directory of the link sockets of a system. A stream link is `<link>.sock`; a datagram link binds `<link>.a.sock` at its `a` end and `<link>.b.sock` at its `b` end. Set by `fprime-wsts run`; without it links stay down |

### Signals

The registers of `Wsts::RegisterMapI2c` and `Wsts::RegisterFile` (and the `value` of a model
`new-model` starts) take a signal of simulated time in place of a number: stored in the
register on every tick, until a number is given (in the manifest, with `model_set`,
`i2c_reg_set`, `reg_set`). `Wsts/Core/Signal.hpp` and `python/fprime_wsts/signals.py` are the
same language, and give the same values.

| Function (arguments by position or by name, all optional) | Value at `t` seconds |
|---|---|
| `sine(offset=0, amplitude=1, period=1, phase=0)` | `offset + amplitude·sin(2π(t/period + phase))` |
| `square(low=0, high=1, period=1, duty=0.5, phase=0)` | `high` for the first `duty` of each period, else `low` |
| `triangle(low=0, high=1, period=1, phase=0)` | `low` → `high` → `low` over each period |
| `sawtooth(low=0, high=1, period=1, phase=0)` | `low` → `high` over each period |
| `ramp(from=0, to=1, start=0, duration=1)` | `from` until `start`, linearly to `to` over `duration`, then `to` |
| `step(before=0, after=1, at=0)` | `before` until `at`, then `after` |
| `noise(sd=1, mean=0, seed=0)` | Gaussian; a hash of the seed and the instant, so the same in every run |
| `uniform(low=0, high=1, seed=0)` | Uniform in [low, high); the same |

`t` is simulated time in seconds (tick count times tick period: the same in two runs in
stepped time); `+ - * /` and parentheses combine terms; arguments do not depend on `t`.
`<expression> as <format>` says how the value is stored: `u8`, `s8`, `u16`, `s16`, `u24`,
`s24`, `u32` or `s32`, rounded half away from zero and held at the ends of the range. For
`RegisterMapI2c` the value fills as many registers from the one named, with `be` or `le`
(`u16be`) when wider than a byte; the default is `u8`. For `RegisterFile` it is the low bits
of the 32-bit word, no byte order; the default is `u32`. `generate` checks the signals of these
two models; a model of the project checks its own parameters.

```yaml
params:
  "0x02": "sine(offset=14000, amplitude=500, period=30) / 1.25 as u16be"   # RegisterMapI2c
  "reg.0x0C": "215 + noise(sd=2) as s16"                                    # RegisterFile
```

### Register telemetry

Each register a manifest gives `Wsts::RegisterMapI2c` (`"<register>"`) or `Wsts::RegisterFile`
(`reg.<offset>`) a value is a telemetry channel of `wstsModelTlm`, with the register's current
value: `<model>_0x<register>` (`power_0x02`, `fpga_0x000c`). A value of one to four bytes, or a
signal stored in as many, is one channel, of the width (`U8`, `U16`, `U32`) and sign (`I…`) of the
signal's format, big-endian in the order given otherwise; a longer list of bytes is a `U8`
channel per register. A `RegisterFile` register is a `U32`, or the signal's format.
`telemetry: false` on a model leaves its registers out.

`wstsModelTlm` is a passive `WstsAdapted.ModelTelemetry` written for the deployment
(`WstsAdapted/ModelTelemetry/` of the overlay), at the set-up anchor's base ID + 0x800. `Wsts.SimControl`
writes its channels with its own, once a second (once a simulated second in stepped time),
through `Wsts::Control::addTelemetrySource`; with `control: false` there is none, and
`generate` warns. The report lists each model's channels; telemetry packets omit them, as they
omit `wstsControl`'s.

### Model commands

`wstsModels` (a passive `WstsAdapted.ModelControl` written for the deployment, at the set-up
anchor's base ID + 0x400) has `MODEL_SET(model, key, value)` with the model as an enumeration,
`WstsAdapted.<Deployment>Models`: a GDS offers the deployment's models as a list
(`Payload.wstsModels.MODEL_SET  model=[tempSensor ▾]`). Its constants are the models of the
manifest, in order, and `ground_relay` when the deployment has a ground relay; a model name that
is not a C++ identifier is written with `_` (`temp-sensor` → `temp_sensor`; a C++ keyword gets a
trailing `_`; two models that come out the same are an error). The command is the `model_set`
action, recorded and replayed as `wstsControl.MODEL_SET` is; a failure answers
`EXECUTION_ERROR` and `wstsControl` posts `ActionFailed`. Keys and values stay text.
`wstsControl.MODEL_SET`, which takes the model's name as text, stays as it was.

The enumeration is named after the deployment because each element of a system has its own, and
the GDS's merged dictionary takes one definition per type name. There is none with
`control: false`, nor without models; where the command dispatcher has no room for another
instance with commands, `generate` leaves it out with a warning. The report has it under
`control.model_commands` (instance, base ID, enumeration, constant and model of each).

### Endpoint commands

`wstsEndpoints` (a passive `WstsAdapted.EndpointControl` written for the deployment, at the set-up
anchor's base ID + 0x500) has `wstsControl`'s commands that name a bus endpoint, with the endpoint
as an enumeration of the deployment's endpoints of the kind the command acts on, so that a GDS
offers only those (`Payload.wstsEndpoints.GPIO_FORCE  endpoint=[heaterPin ▾] level=[HIGH ▾]`):

| Command (opcode) | Endpoint enumeration | Action |
|---|---|---|
| `FAULT_SET` (0x01), `FAULT_CLEAR` (0x02) | `<Deployment>FaultTargets`: every endpoint, and `<endpoint>:irq` for the interrupts of a register endpoint (constant `<endpoint>_irq`) | `fault_set`, `fault_clear` |
| `FAULT_CLEAR_ALL` (0x0C) | | `fault_clear` of every fault (`*`) |
| `INJECT_BYTES` (0x03), `INJECT_TEXT` (0x04) | `<Deployment>ByteStreams` | `inject_bytes` |
| `INJECT_PACKET` (0x0B) | `<Deployment>PacketEndpoints` | `inject_packet` |
| `GPIO_FORCE` (0x05) | `<Deployment>GpioPins` | `gpio_force` |
| `I2C_REG_SET` (0x06) | `<Deployment>I2cBuses` | `i2c_reg_set` |
| `REG_SET` (0x07), `IRQ_RAISE` (0x08) | `<Deployment>RegisterBlocks` | `reg_set`, `irq_raise` |
| `POWER_SET` (0x0E; `state`: `AUTO`, `ON` or `OFF`) | `<Deployment>Supplies`: the supplies of the manifest, and the computers it powers | `power_set` |

The other arguments are `wstsControl`'s. The endpoints are those of the bound surrogates (not
`Wsts.SimTick`'s), the GPIO ends of links declared without an instance and `gpio_endpoints`; a
command is there only where the deployment has an endpoint of its kind. Constants are written as
model names are (`i2c-0` → `i2c_0`; two endpoints that come out the same are an error). Each
command is its action, recorded and replayed as `wstsControl`'s is; a failure answers
`EXECUTION_ERROR` and `wstsControl` posts `ActionFailed`. `wstsControl`'s commands, which take the
endpoint's name as text, stay as they were (and reach a link name too).

There is none with `control: false`. Where the command dispatcher has no room, `generate` leaves
the generated command components out with a warning, `wstsEndpoints` first, then `wstsModels`,
then the commands for other elements. The report has it under `control.endpoint_commands`
(instance, base ID, commands, and the constants of each enumeration with the endpoint each names).

### Commands for other elements

In a system, the ground element has a component for each element with `gds: false`:
`WstsAdapted.<Element>Element`, instance `wsts<Element>` (the element's name with its first letter
capital; other characters than letters, digits and `_` as `_`), at `wstsControl`'s base ID +
0x100 × (1 + its place among them), seven at most. Its commands are that element's actions,
sent to the element's bridge (`Wsts::ElementClient`, addresses from `WSTS_ELEMENT_BRIDGES`):
`MODEL_SET` (opcode 0x00, the model an enumeration of the element's models, only where it has
some), the [endpoint commands](#endpoint-commands) with the endpoint an enumeration of the
element's endpoints of the command's kind (each only where the element has one; the
enumerations are named after the element's deployment), `SIM_PAUSE` (0x09), `SIM_RESUME`
(0x0A) and `SIM_REBOOT` (0x0D; `kind`: `POWER_CYCLE` or `RESET`). Events: `Applied(commandName)` and `Failed(commandName, reason)`; a failure answers
`EXECUTION_ERROR`. Channels, published with `wstsControl`'s in real time only: `Reachable`,
`Tick`, `SimSeconds`, `Paused`, `ActiveFaults`, `LinksUp`, and per bus endpoint of the element
`<endpoint>_BytesOut`, `_BytesIn`, `_Errors`, `_Unanswered`. The report lists them under
`control.forwards`. Where the command dispatcher
has no room, they are left out with a warning. See [Systems](systems.md#commanding-an-element-the-gds-does-not-reach).

### Simulation telemetry

`wstsTlm` (a passive `WstsAdapted.SimTelemetry` written for the deployment, at
`wstsControl`'s base ID + 0x800) has the simulation's own channels, published with
`wstsControl`'s:

| Group | Channels | Value |
|---|---|---|
| `bus` | `<endpoint>_FromFlight`, `_ToFlight`, `_BytesOut`, `_BytesIn`, `_Errors`, `_Unanswered` (U64) | The endpoint's traffic since start-up, as `bus_stats` counts it |
| | `<endpoint>_RateOut`, `_RateIn` (F32) | Bytes per simulated second since the last publication |
| | `<supply>_Powered` (bool) | A [supply](user-guide/power.md) is on and its devices answer |
| `timing` | `SimSeconds` (F64), `BusyTicks` (U64) | Simulated time; ticks taken while work of an earlier one was outstanding |
| | `LateTicks` (U64) | Real time: ticks taken after the next was already due, the host not keeping up (not the first after a pause) |
| | `Speed` (F32) | Real time only: simulated seconds per second of the host's clock since the last publication. Not written in stepped time, where a system's telemetry crosses its links and two runs must send the same bytes |
| `links` | `<link>_Sent`, `_Received` (U64), `_Up` (bool) | Messages each way on a link to another element; the other end is connected |
| | `<link>_Load`, `_Queue` (F32), `_Lost` (U64) | A link with timing: percent of the time since the last publication the line carried what this element sent; milliseconds until all it has sent is on its way; messages its transmit buffer had no room for |
| | `<link>_Collisions` (U64) | A bus with collisions: messages received that another end garbled |
| `memory` | `MemoryFree`, `MemoryLeastFree` (I32), `StackDeepest`, `HeapEstimate` | With [`memory`](user-guide/memory.md) in the manifest: bytes of the chip's memory left at the deepest point since the last publication, and of this boot (below zero: too many); the stack at its deepest; what is held of the heap |
| `cpu` | `CpuLoad` (F32, percent), `CpuLongestPass` (U64, microseconds), `CpuTicksLost` (U64) | With [`cpu`](user-guide/processor.md) in the manifest: how much of the time since the last publication the main loop was at work, on the chip; its longest pass of this boot; the ticks it did not get to |

The endpoints are those of the bound surrogates (not `Wsts.SimTick`'s) and the GPIO ends of
links; the links are the system's. Every group is on; the manifest turns them off:

```yaml
telemetry:              # or `telemetry: false` for every group
  models: true          # register channels (wstsModelTlm)
  bus: false
  timing: true
  links: true
  memory: true          # with a `memory` section
  cpu: true             # with a `cpu` section
```

Without `wstsControl` (`control: false`) there is no `wstsTlm`. The report's
`sim_telemetry` says what was written.

## `Wsts.SimControl`

Commands mirror the actions (see the README); `SIM_STEP` (`ticks`) is `step`,
`SIM_SET_STEPPED` (`stepped`) is `set_stepped` and `SIM_REBOOT` (`kind`: `POWER_CYCLE` or `RESET`) is `reboot`; `POWER_SET` (`supply`, `state`: `AUTO`, `ON` or `OFF`) is `power_set`; `FILE_CORRUPT` (`path`, `offset`, `count`, `mask`) and `FILE_TRUNCATE` (`path`, `size`) are `file_corrupt` and `file_truncate`; `REG_SET` (`endpoint`, `offset`, `value`,
both 64 bits) and `IRQ_RAISE` (`endpoint`, `number`) are those of the register kind. Events: `SimPaused`, `SimResumed`,
`SimRateSet`, `FaultArmed`, `FaultTriggered` (first application of a fault only),
`FaultExpired`, `FaultsCleared`, `Injected`, `ScenarioLoaded`, `ScenarioStarted`,
`ScenarioCompleted`, `ScenarioStopped`, `ScenarioError`, `RecordStarted`,
`RecordStopped`, `ActionFailed`, `SimLog`, `SimBooted` (`boot`, `cause`: at the start of every boot but the first), `SupplySwitched` (`supply`, `state`, `cause`), `MemoryLow` (`left`, `total`, `calls`) and `MemoryOverflow` (`missing`, `total`, `calls`) with [`memory`](user-guide/memory.md) in the manifest, `MainLoopLate` (`took`, `period`, `what`) at the first pass of a [main loop](user-guide/processor.md) that is longer than a tick, `UnansweredTraffic` (`endpoint`, `kind`: `i2c`, `spi` or
`register`, `address`: the first access of flight software that nothing answered at that endpoint and
address, once each; `unanswered` on the bridge's event stream, with the address in `a` and its high
32 bits in `b`). Telemetry, once a second: `SimTicks`,
`SimRunState`, `SimTimeScale`, `ActiveFaults`, `FaultHits`, `ScenarioRunState`,
`ScenarioStep`, `ScenarioSteps`, `Recording`, `BusTransactions`, `BusBytes`, `BusErrors`, `BootNumber`, `BootKind`, `BootCause`.

In stepped time, what only says how the run is driven stays out of flight software:
the events `SimPaused`, `SimResumed`, `SimRateSet` and those of scenarios and recordings,
and the channels `SimRunState`, `SimTimeScale`, `ScenarioRunState`, `ScenarioStep`,
`ScenarioSteps` and `Recording`. Pausing, stepping and a pace change nothing for flight
software there, and a replay is driven differently from the run it replays; posted as F´
events they would change its event counters and its downlink, and the replay would differ.
They are still in the simulation's log and on the bridge's event stream (`sim_event`), and
in `status`. In real time all of them are posted as before.

Command string arguments are limited by the project's `FW_CMD_STRING_MAX_SIZE` (40
characters by default). Name scenario files relative to `WSTS_DIR`, and send long payloads
through the bridge or a scenario file.
