# DARTS Coupling (design draft)

**Status: draft. Of it, only R1 (the exchange carried in the grant) is built.** This draft couples a DARTS/Dshell dynamics simulation to an
F´ deployment that runs under fprime-wsts. The target is a rotorcraft project modelled on
JPL's HeliCAT-DARTS and Ingenuity. It builds on the plants of
[Dynamics Simulators](dynamics.md) (phases 0 to 4, built). The choices under
[What to decide](#what-to-decide) are open, and the answers decide the build order. The
spike of R1 showed that it needed a stamp ([Phase 0](#phase-0-what-the-r1-spike-showed)), which it
is built with ([Dynamics: the exchange in the grant](dynamics.md#the-exchange-in-the-grant)).

## The problem

A rotorcraft's flight software closes its loops much faster than the example does. Its inputs
are also larger:

- **Control at 500 Hz.** Ingenuity's flight control is a 500 Hz callback in F´ on the flight
  computer. The example's plant exchanges at 20 Hz.
- **Sensors faster than the cycle.** Ingenuity's IMU gives gyro samples at 3200 Hz and
  accelerometer samples at 1600 Hz. The flight computer downsamples them to 500 Hz. A plant
  output today is one scalar per exchange.
- **Images.** Ingenuity's navigation camera gives 640x480 frames at 30 Hz to a second
  computer, which runs vision and the navigation filter. A plant output today is a number or
  a short text.
- **Two computers.** The flight computer and the navigation computer talk over UART.
  HeliCAT varied the navigation computer's latency in its Monte Carlo runs. In lockstep, a
  link today has a fixed latency of one receiver tick.

DARTS owns the vehicle's dynamics, its environment and its sensor models (truth, noise, bias,
camera rendering). The toolkit owns flight software, its drivers and time. The coupling has to
keep what the toolkit gives: repeatable runs in stepped time, lockstep across elements, exact
replay, and snapshots.

## How DARTS couples to flight software

DARTS couples flight software at a fixed I/O step equal to one flight software cycle. That is
the same shape as the toolkit's plant exchange. How HeliCAT ran Ingenuity's F´ software is not
published.

| Source | What it says about flight software integration |
|---|---|
| [Dshell, DASC 1997](https://portal.karanadyn.com/static/pdf/dasc97.pdf) | Each tick is an I/O step. In closed loop, "the size of an I/O step is set to the length of one flight software RTI", made of whole integration steps. Models take commands in `startIoStep()` and send outputs in `endIoStep()`. Flight software attaches through "a small main() routine" that exchanges data and advances time, or by embedding Dshell. Models finish each tick, which gives the determinism closed loop needs |
| [DSENDS, AIAA 2016](https://portal.karanadyn.com/static/pdf/2016-aiaa-dsends.pdf) | C++ models joined by signals, built from Python (SWIG) as nested assemblies. Dshell "can be run as a server, with an external process controlling" it, or as a client, or as a C++ library embedded elsewhere |
| [DSENDS, SpaceOps 2012](https://portal.karanadyn.com/static/pdf/2012-SpaceOps-Dsends.pdf) | Run scripts in Python: `SimulationExecutive()`, `createAssemblies(config)`, `bindState()`, `resetState(0.0)`, then `step()` in a loop. DVar is a URL-like address for every body, joint, parameter, state and signal, for reading, writing and logging |
| [HeliCAT-DARTS, Aerospace 2024](https://portal.karanadyn.com/static/pdf/2024-helicat-mdpi.pdf) | An "FSW interface" model sends sensor data and receives control commands; "HeliCAT itself is not the FSW". Sensor models: IMU, altimeter, inclinometer (truth, noise, bias), and a camera (CAHVORE model, IRIS ray tracing) |
| [Flight Control System for NASA's Mars Helicopter, 2019](https://portal.karanadyn.com/static/pdf/2019-mars-heli.pdf) | Flight control is C++ "structured as a set of callbacks within the F’ flight software framework". It runs at 500 Hz on the flight computer, with vision and navigation on a Snapdragon (Linux) over UART. Rates: gyro 3200 Hz, accelerometer 1600 Hz, laser rangefinder 50 Hz, camera 30 Hz |
| [In-flight System Identification of Ingenuity, 2025](https://rotorcraft.arc.nasa.gov/Publications/files/Aagren_AIAA_2025.pdf) | "The final frequency sweeps were run with the full integrated flight software in HeliCAT" |
| [EELS-DARTS, Aerospace 2024](https://doi.org/10.3390/aerospace11100795) | Closes the loop with the autonomy stack over ROS topics. "It is common for DARTS simulators to interface with the full flight software (FSW) stack during later stages of a project" |

No source says whether HeliCAT ran F´ in its own process or in another, which rate drove the
exchange, whether drivers ran, or whether runs repeat. One likely reading, not checked: the
classic Dshell pattern, with an FSW interface model exchanging once per 500 Hz cycle and the
navigation computer's latency modelled.
[Karana Dynamics' kdFlex](https://www.karanadyn.com/products/kdflex) is the commercial
successor, built on the same Spatial Operator Algebra. It has a C++ and Python API and says it
accepts external control stacks. Its interfaces are not confirmed here.

## What the toolkit gives today

A plant is stepped by the lockstep conductor between instants (`Coupling.exchange`,
`lockstep.Conductor._couple`). It reads what flight software commanded, steps to the next
instant's time, and writes the outputs that changed as one bridge `batch` per element. The
run is journaled, replays exactly and records the same bytes twice. The plant kinds are
`python`, `fmu`, `socket` and `fortytwo`.

| Limit today | Why it matters for DARTS |
|---|---|
| One exchange per lockstep instant, at most the flight tick rate | A 500 Hz control cycle needs a 500 Hz tick and an exchange every 2 ms |
| About 0.3 ms per exchange carried in the grant (R1, built), plus the grant itself and the element's work per tick | At 500 instants a second, near real time for a light element ([measured](#phase-0-what-the-r1-spike-showed)) |
| One scalar per output per exchange | A 3200 Hz gyro gives 6 to 7 samples per 2 ms exchange |
| Actions are JSON lines; bytes travel as hex or text | A 640x480 8-bit frame is 307,200 bytes, 30 times a second: 9.2 MB/s raw, twice that as hex |
| Every action is a journal line | Samples and frames written inline would make journals very large |
| In lockstep, a link delivers at the receiver's next tick | A fixed latency; the `delay` fault waits in host time, which breaks repeatability |
| Inputs held over a step, one instant of latency | The same as Dshell's I/O step. Nothing to change |

## Options

### The DARTS plant

| | A. `python` plant (or a `darts` kind on top of it) | B. `socket` plant over a DARTS run script | C. Dshell inside the deployment (C++) |
|---|---|---|---|
| Where DARTS runs | In the conductor's Python process | In a process of its own: its own Python, or another machine | In one element's process, on its tick thread |
| Needs | DARTS's Python modules importable from the toolkit's Python (3.13 here) | A small run script that speaks the JSON protocol of `plant_socket.py` (`start`, `step`, `stop`) | Dshell's C++ libraries linked into the overlay |
| Cost per exchange | A Python call | A socket round trip (about 0.1 ms locally) | Microseconds |
| Systems, journal, restore | As every plant | As every plant | One element only; fights the journal ([Options](dynamics.md#options)) |

In A or B, `create()` (or the run script) builds the simulation from the project's
assemblies: `SimulationExecutive`, `createAssemblies`, `bindState`, `resetState`. Then
`step(t, dt, inputs)` writes flight software's commands into model inputs by DVar address,
calls `sim.step()` over `dt` in whole integration steps, and reads the sensor outputs by DVar.
The manifest names inputs and outputs by DVar path, as 42's are named by its variable names.

**Recommendation: B first, then A where DARTS imports cleanly.** B needs nothing from DARTS's
Python environment and keeps a crash in DARTS out of the conductor. Both share the run script.
A `darts` kind adds DVar names, a check of the paths when the plant starts, and a stand-in for
tests (as `fake42` is for 42).

### Rate

At a 500 Hz tick every instant is an exchange. Today an instant costs a grant per element and,
before it, the plant's reads and writes: three round trips or more.

| | What it does | Gain | Cost |
|---|---|---|---|
| R1. Exchange in the grant | The `advance` request carries the plant's actions to apply before the tick, and the queries to answer after it. One round trip per element per instant | Removes the separate reads and `batch` | A change to `advance` in `Bridge.cpp` and the conductor. The read must happen after the tick's work is quiescent, which `advance` already waits for |
| R2. Exchange at a `step` of its own | A plant already takes `step`; a coarser exchange than the tick | Fewer exchanges | Not for a 500 Hz loop: the control cycle needs fresh IMU data every cycle |
| R3. Multi-tick grants | Grant several ticks at once when no plant or link is due | Fewer grants for slow elements | Nothing for the 500 Hz element itself |
| R4. In-process plant | Option C above | Fastest | One element, and the journal problem |

**Recommendation: R1, with link messages sent during an action stamped at the next tick's
time** ([phase 0](#phase-0-what-the-r1-spike-showed) measured it and found why the stamp is
needed). R3 helps a system whose navigation computer ticks slower than the flight computer.

### Batched samples

A plant output may be a list of time-tagged samples: `[(t, [gx, gy, gz]), …]`, all in
`(t_k, t_k+1]`. The output mapping packs each sample into bytes (a `pack` format such as
`"<hhh"`, after `scale`), and writes them in one action into a FIFO device model that flight
software's driver drains, as it drains the real part's FIFO.

- A stock model, `Wsts::SampleFifo`, with a register view for SPI or I2C (a level register,
  a data register that pops, a watermark interrupt on `<endpoint>:irq`) and a byte stream view
  for UART sensors. A project's own IMU model can take the same `fifo.push` key instead.
- The model releases each sample when `Control::elapsedNs()` reaches its time tag, so the FIFO
  level and the data-ready interrupt move within the instant as on the real part.
- One action per exchange and FIFO: `model_set` with `key: fifo.push` and hex bytes.
  At 7 samples of 12 bytes every 2 ms that is about 84 KB/s of journal before JSON.

### Images

- **A frame store.** The plant writes each frame to the run's log directory, named by its
  SHA-256 (`frames/<hash>.raw`). The action carries the hash and the frame's time, not the
  bytes: `{"op": "frame_set", "model": "navcam", "frame": "<hash>", "t": …}`. The bridge reads
  the file (every element runs on the same machine). A journal keeps the hashes, and a snapshot
  keeps the frames it names.
- **A camera model.** `Wsts::FrameSource` holds the latest frame per camera. How flight
  software reads it depends on the project's camera driver: through a surrogate of the driver
  component (written per project by port signature, as `registers.py` writes
  `Wsts.SimRegister`), through `Wsts::Dma` into the buffer the driver reads, or through a stub
  of the vendor SDK (as the example's `Imager` has).
- **Rendering stays in the plant.** IRIS, or another renderer, runs on DARTS's side.

### Latency between computers

A flight computer and a navigation computer are a two-element system joined by a link. A link
message already carries the sender's `Control::elapsedNs()`, and in lockstep
`Inbound::deliverDue` delivers what was sent before the receiver's tick. A latency per link
adds to that time before delivery:

```yaml
links:
  - name: nav
    a: fc.navUart
    b: nc.fcUart
    latency: {fixed: 0.004, jitter: 0.002, seed: 7}   # seconds, in simulated time
```

The jitter is drawn from a hash of the seed and the message's index, as random signals are
(`Signal.hpp`), so two runs give the same delays. A Monte Carlo run varies the seed.

## What changes for a user

A sketch, to be fixed by the answers below:

```yaml
dynamics:
  - name: heli
    darts:
      run: sim/heli_plant.py               # the run script: builds the assemblies
      process: socket                      # or inline (route A)
      command: /opt/darts/bin/python {script} --port {port}
    params: {seed: 1, mass: 1.8}
    inputs:                                # flight software -> DARTS, by DVar path
      .Heli/Signals/rotorCmd/upper: {element: fc, model: escUpper, key: cmd}
      .Heli/Signals/rotorCmd/lower: {element: fc, model: escLower, key: cmd}
    outputs:                               # DARTS -> flight software
      .Heli/Sensors/IMU/samples:
        - {element: fc, model: imu, key: fifo.push, samples: true, pack: "<hhhhhh", scale: 100}
      .Heli/Sensors/LRF/range:
        - {element: fc, model: lrf, key: text, format: "R{:.3f}\n"}
      .Heli/Sensors/NavCam/frame:
        - {element: nc, model: navcam, frame: true}
```

```bash
fprime-wsts run wsts/Heli --stepped --duration 120     # DARTS stepped with the system
```

## Phase 0: what the R1 spike showed

A stand-in for a Dshell plant was coupled to the example system in lockstep, outside the
toolkit. Each exchange of the stand-in is one I/O step made of four RK4 integration steps. Its
inputs and outputs have DVar-like names (`.Heli/Signals/rotorCmd`, `.Heli/Sensors/IMU/rate`).
It read Payload's heater pin and a register of the FPGA block. It wrote the FPGA's temperature
register and the serial sensor's text at almost every exchange, as an IMU with noise would.
Three modes were measured, with the same conductor around them:

- **none**: no plant, only the grants;
- **current**: today's coupling: reads, the plant's step, a `batch`, a status read of the
  element written to, and then the grant;
- **R1**: the plant's actions and its queries carried in `advance`. The actions are applied
  before the grant, as `batch` applies them, and the queries are answered after the tick. That
  is one round trip per element per instant. A temporary change to `Bridge.cpp` did this, and
  it was taken out again.

The machine was a 4-core 2.3 GHz Xeon cloud VM. Each mode ran twice for 30 simulated seconds,
600 instants at Payload's 20 Hz. Every other instant is Payload's alone. At the others Cdh's
10 Hz tick is due too.

| Per instant at which Payload alone is due | none | current | R1 |
|---|---|---|---|
| Wall time | 1.15 to 1.29 ms | 2.06 ms | 1.45 to 1.50 ms |
| Of which the plant's coupling | | 0.79 ms: reads 0.19, `batch` about 0.3, status read 0.17 | About 0.3 ms: a longer `advance`, and 0.06 ms to step the plant |
| Payload's tick: flight software's own work (`tick_times`) | 0.75 to 0.82 ms | the same | the same |
| Projected for one element at 500 Hz with that much work per tick | 0.6 s per simulated second | 1.03 s | 0.74 s |

- **R1 removes about two thirds of the coupling's cost**, from 0.8 ms to about 0.3 ms per
  exchange, and about 30% of an instant. The whole system's 30 s took 3.3 s today, 2.8 to
  2.9 s with R1, and 2.7 to 2.9 s with no plant.
- **The floor is flight software's own work.** For a light element, an instant is its tick's
  work plus about 0.4 ms for the grant. R1 leaves both. The instants at which Cdh is due take
  8 ms, mostly Cdh's tick itself: 7.4 to 8.0 ms, the 12.5 cycles of its 125 Hz simulation clock
  in each 10 Hz tick. A 500 Hz element runs near real time unless its work per tick is small.
  Campaigns therefore need parallel runs (phase 6), as the draft expected. Faster single runs
  alone will not do it.
- **Single round trips to Payload between instants**: `status` 0.11 to 0.14 ms, `gpio_get` and
  `reg_get` 0.09 to 0.10 ms, a `batch` of one action 0.25 to 0.31 ms.
- **Same results.** Two runs of each mode recorded the same bytes on both elements. Today's
  coupling and R1 recorded the same bytes, and gave the same plant trace, exchange for
  exchange, in this case.
- **Payload's tick stayed at 20 Hz.** Its period is set in flight code (`Main.cpp`, 50 ms),
  and the toolkit does not change flight code. In stepped time the wall cost of a tick does
  not depend on its period, so the cost per instant carries over to 500 Hz. A real 500 Hz
  flight software brings its own work per tick.

**R1 alone lets the host's timing decide what a link delivers.** In a second case, the plant
also drove the over-temperature switch: 23 edges in 10 s. Each edge runs HeaterControl's
handler, which sends at once on the hub to Cdh. Today the conductor reads Payload's status after
the `batch`, so Cdh's grant at the same instant expects these messages and delivers them. R1
has no such read, and grants Payload and Cdh at once. A link waits only for the messages it
was told to expect, then delivers every message that has arrived and is due (`deliverDue`). So
whether Cdh takes these messages at that tick or at its next depends on which process gets
there first. With R1, Cdh's recording differed from today's, though four runs agreed with each
other. With Cdh's grant sent 5 ms late, as on a loaded host, it matched today's again.

**The fix that was tried: stamp what a link sends while an action holds the gate with the time
of the next tick**, the tick the action is recorded in. A receiver due at the same instant
then never takes such a message (`timeNs < beforeNs` fails), and its next tick always does.
The conductor's next expectations already count it. With this stamp (`Control::elapsedNs()`
plus a tick period while `m_actionOpen` holds), today's coupling and R1 gave the same bytes on
both elements, with and without the 5 ms delay. What changes against today: of Cdh's 1,813 hub
messages in 10 s, 25 arrived one Cdh tick later. All were in the same order, with the same
content.

What it means for the build (phase 2):

- **R1 needs the stamp, or a second round trip.** Without the stamp, an element whose plant
  writes must have its link counts read before any element at the far end of a link is
  granted. That costs a round trip of about 0.3 ms per instant whenever the far end is due at
  the same instant. A flight computer and a navigation computer at one rate would pay it at
  every instant. The stamp costs nothing at run time, but it moves such messages one tick later
  for every plant, as above.
- **The stamp also covers the ground relay's uplink and a scenario's actions in lockstep.**
  They run flight handlers between ticks too. Whether they are open to the same race today is
  not tested. It should be checked with the build, as a test like the 5 ms delay above.
- **A plant reads with the grant of its own element.** A plant whose element is not due at an
  instant needs separate reads at that instant, as today. So does the first exchange, before
  any grant has answered.

## Phases

| Phase | Delivers | Tests |
|---|---|---|
| 0. Draft and spike | This draft. A spike: a stand-in Dshell-style plant (an I/O step of whole integration steps, DVar-like names) coupled to the example, measuring wall time per instant, with and without R1 sketched outside the toolkit. *Done: [above](#phase-0-what-the-r1-spike-showed)* | The spike's numbers here |
| 1. DARTS plant | A `darts` kind on route B (and A where it imports), DVar names, a run script template | Python tests against a stand-in (`python/tests/darts/`); a test against real DARTS when `WSTS_DARTS` names it, as `WSTS_42` does |
| 2. Rate | R1: the exchange carried in the grant, with link messages sent during an action stamped at the next tick (*built*); R3 if a system needs it | C++ unit tests for `advance` and the stamp; Python conductor tests; e2e: a plant whose writes make flight software send on a link records the same bytes through R1 as through separate requests, with one element's grant delayed; an e2e speed check |
| 3. Batched samples | List-valued outputs, `pack`, `Wsts::SampleFifo` | Core unit tests for the model; Python tests for the conversion; e2e: flight software drains every sample, two runs the same, a restore re-drives |
| 4. Images | The frame store, `frame_set`, `Wsts::FrameSource`, one way into flight software | Core and Python tests; e2e with a small synthetic frame source |
| 5. Link latency | `latency` on links in lockstep, seeded | Core unit tests for delivery; `test_lockstep.py`-style repeatability |
| 6. Campaigns | A Monte Carlo runner: dispersions, seeds, parallel runs, branching from snapshots, a summary | Python tests; an e2e campaign of a few runs |

The answers may reorder phases 2 to 5. Each phase keeps passing
`fprime-wsts generate examples/mission-sim/wsts-system.yaml --check`, `mkdocs build --strict`,
the C++ unit tests, `pytest python/tests` and the e2e suite.

## Risks

- **DARTS may not be available here.** It is licensed software. If it cannot run in this
  environment or in CI, tests use a stand-in, and checks against DARTS run where it is.
- **Determinism of DARTS.** A restore re-drives the plant and compares it to the bit. DARTS
  must use a fixed integrator and seeded noise, and must not read the host's clock. Threaded
  solvers or renderers (IRIS on a GPU) may not give the same bits twice.
- **Speed.** 500 Hz lockstep may stay near real time even with R1. Monte Carlo of hundreds of
  flights then needs parallel runs, not faster ones.
- **Journal size.** Batched samples add tens of KB/s. Frames are kept by hash, but a long run
  still keeps every distinct frame it was given.
- **The flight computer's target.** Ingenuity's flight computer was not a Linux or VxWorks
  machine. A deployment for another target needs a conversion first
  ([Converting Other Targets](vxworks-conversion.md)).
- **Drivers the toolkit cannot see.** A camera reached through a vendor SDK, or an IMU behind
  DMA, needs a project-specific surrogate or stub before images or samples can reach it.

## What to decide

1. **Which simulator?** JPL's DARTS/Dshell, or Karana Dynamics' kdFlex, and which version?
   Can its Python be imported from the toolkit's Python (3.13), or does it need its own
   process? *Recommendation: route B (its own process) first, whatever the answer.*
2. **What to couple?** A DARTS run script, or the DVar paths of the actuator commands in and
   the sensor outputs out.
3. **Rates.** The flight software's control cycle, each sensor's rate (IMU, rangefinder,
   inclinometer, camera), and the actuators' command rate. *Recommendation: the tick at the
   control cycle; faster sensors as batched samples.*
4. **Computers.** One, or a flight computer and a navigation computer? Which OS on each?
5. **Sensors and drivers.** Which sensors reach flight software through which drivers and
   buses (SPI IMU with a FIFO, UART rangefinder, the camera's interface)? This decides the
   device models.
6. **Images.** Is the camera in the loop (vision navigation), and does rendering come from
   DARTS? *Recommendation: if not, leave phase 4 out.*
7. **Speed.** Is near real time acceptable, or must runs be much faster (Monte Carlo of
   hundreds of flights)? *Recommendation: parallel runs for campaigns (phase 6), R1 for each
   run.*
8. **Where DARTS runs.** This cloud environment, a project machine attached to a session, or
   only inside the project network? Can CI have it, or do tests use a stand-in?
   *Recommendation: a stand-in in CI in every case.*
