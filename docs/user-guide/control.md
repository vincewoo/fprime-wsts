# Control and Fault Injection

Everything you can do to a running simulation is an **action**, and every action is
available three ways: as an F´ command on `wstsControl` from the GDS, as a call on the
Python bridge, and as a line in a scenario file. From a shell, `fprime-wsts ctl <dir> <action>
field=value …` sends one through the bridge ([Run](run.md#looking-in-from-another-terminal)).

```mermaid
flowchart LR
  gds["GDS operator"]:::external -->|"wstsControl commands"| ctl["Wsts.SimControl"]:::toolkit
  py["Tests, scripts, agents"]:::user -->|"JSON over TCP"| br["Bridge"]:::toolkit
  sc["Scenario files"]:::user --> pl["Scenario player"]:::toolkit
  ctl --> act["Action dispatch<br/>(control core)"]:::toolkit
  br --> act
  pl --> act
  act -->|"faults, injection,<br/>pause, rate"| bus["Bus and tick"]:::toolkit

  classDef toolkit fill:#dcfce7,stroke:#15803d,color:#052e16
  classDef user fill:#f3e8ff,stroke:#7e22ce,color:#3b0764
  classDef external fill:#f1f5f9,stroke:#64748b,color:#0f172a,stroke-dasharray:4 3
```

## The actions

| Action | `wstsControl` command | Python (`WstsBridge`) | Effect |
|---|---|---|---|
| `pause`, `resume` | `SIM_PAUSE`, `SIM_RESUME` | `pause()`, `resume()` | Stop / restart the simulation tick, and with it the flight rate groups |
| `reboot` | `SIM_REBOOT` | `reboot()` | Power-cycle or reset the computer: it goes down, and boots again after its boot time ([Reboots](reboots.md)) |
| `step` | `SIM_STEP` | `step(5)` | Run for that many ticks, then pause again |
| `set_stepped` | `SIM_SET_STEPPED` | `set_stepped(True)` | Stepped time: ticks are taken when the last one is finished |
| `set_rate` | `SIM_SET_RATE` | `set_rate(2.0)` | Simulated time per wall-clock time (0.01–1000) |
| `fault_set` | `FAULT_SET`, and `wstsEndpoints.FAULT_SET` with the endpoint from a list | `fault_set(endpoint, kind, …)` | Arm a fault on an endpoint |
| `fault_clear` | `FAULT_CLEAR` | `fault_clear("*")` | Remove faults |
| `inject_bytes` | `INJECT_BYTES`, `INJECT_TEXT` | `inject_bytes()`, `inject_text()` | Bytes to flight software as if from the device |
| `gpio_force` | `GPIO_FORCE` | `gpio_force(endpoint, level)` | Drive a GPIO input |
| `i2c_reg_set` | `I2C_REG_SET` | `i2c_reg_set(endpoint, addr, reg, value)` | Set a register of a register-addressed I2C model |
| `reg_set` | `REG_SET` | `reg_set(endpoint, offset, value)` | Set a register of a register block |
| `irq_raise` | `IRQ_RAISE` | `raise_irq(endpoint, number)` | Raise an interrupt of a register block |
| `model_set` | `MODEL_SET`, and `wstsModels.MODEL_SET` with the model from a list | `model_set(model, key, value)` | Set a model parameter |
| `power_set` | `POWER_SET`, and `wstsEndpoints.POWER_SET` with the supply from a list | `power_set(supply, state)` | Switch a supply on or off, whatever its pin says ([Switched power](power.md)) |
| `file_corrupt`, `file_truncate` | `FILE_CORRUPT`, `FILE_TRUNCATE` | `file_corrupt(path, offset, count, mask)`, `file_truncate(path, size)` | Damage a file of flight software, as it is stored ([Storage faults](storage.md)) |
| `record_start`, `record_stop` | `RECORD_START`, `RECORD_STOP` | `record_start(path)`, `record_stop()` | Record bus traffic and actions |
| `scenario_load`, `_start`, `_stop` | `SCENARIO_LOAD`, … | `scenario_load()`, `run_scenario()` | Play a scenario or recording |
| `log` | | | A marker event (`SimLog`) |

`wstsControl` is the same component in every deployment, so its `MODEL_SET` takes the model's
name as text. Each deployment with models also has `wstsModels.MODEL_SET`, written for it, whose
`model` argument is an enumeration of its models: the GDS offers them as a list
([Model commands](../reference.md#model-commands)). Keys and values are text in both. In the same
way `wstsEndpoints`, written for each deployment, has the commands that name an endpoint
(`FAULT_SET`, `FAULT_CLEAR`, `INJECT_BYTES`, `GPIO_FORCE`, ...) with the endpoint from a list of
the deployment's endpoints of that kind ([Endpoint commands](../reference.md#endpoint-commands)).

The bridge also answers queries: `status()` (tick, run state, faults, bus counters,
endpoints), `bus_stats()` (the traffic of each endpoint and each I2C address or register
offset on it, below), `gpio_get(endpoint)` (the level flight last wrote), `bytes_sent(endpoint)`,
`register_accesses(endpoint)`, and with `subscribe()` a stream of every bus transaction
and action (`events()`, `wait_for(predicate)`).

## Stepping

Pause the simulation, set up what flight software should meet, and let it run for exactly
as many ticks as the test needs:

```python
sim.pause()
sim.i2c_reg_set("i2cBus", 0x40, 0x02, 0x10)     # while nothing runs
sim.step(5)                                      # five ticks of the flight rate groups, then paused again
assert sim.gpio_get("heaterPin") is False
```

`step()` returns when the simulation has paused again and flight software has finished
what those ticks caused (every message handled, no handler running), with the tick it
stopped at. An assertion right after it needs no timeout. The
ticks are still paced by the wall clock and the time scale (`set_rate(100)` makes a step
quick), and within a tick the flight threads run as the host schedules them: this is
control over how far time goes. For a deterministic order within a tick, use stepped time
(below).

## Stepped time (experimental)

By default ticks follow the wall clock. In **stepped time** a tick is taken as soon as
flight software has finished the last one, so a run goes as fast as the host computes and
no tick overlaps the next:

```bash
fprime-wsts run my-mission-sim/wsts/MyDeployment --stepped --duration 600 --json
```

runs ten minutes of flight time, to the tick, usually in seconds; the summary has
`sim_seconds`, `speed` and `tick_times`: the slowest ticks in host time, and how many took
longer than the tick period. Stepped time removes overruns (a tick waits for the last one
however long it takes), so these are where to look for a rate group that could overrun on
the target; the host is not the target, so they are a hint, never a failure
(`sim.tick_times()` asks a running simulation). `time: {mode: stepped}` in the manifest makes it the default,
and `sim.set_stepped(True)` switches a running simulation. Paused and stepped, a test
gets exact control:

```python
sim.pause(); sim.set_stepped(True)
sim.inject_text("sensorUart", "$TEMP,95.5\n")   # applied between two ticks
sim.step(1)                                      # the tick that reads it, finished
sim.step(1200)                                   # a minute at 20 Hz, in a moment
```

`fprime-wsts bench my-mission-sim/wsts/MyDeployment` measures how much faster than real time
it goes and which element's ticks take the longest. Keep its `--json` output, and
`--baseline <that file>` tells you later whether a change made the simulation slower.

What to know:

- **Check the report first.** The Time section of `wsts-report.md` lists the code in the
  deployment's components that waits on the host (sleeps, reads the host's clock, starts
  threads of its own, waits for another thread, blocks on a device), and says for each
  whether stepped time serves it, it keeps two runs from recording the same
  bytes, or it may keep a tick from finishing. `fprime-wsts survey` says the same before
  there is a manifest.
- **Sleeps are simulated time.** When a task of flight software sleeps (`Os::Task::delay`,
  `usleep`, `nanosleep`, `std::this_thread::sleep_for`, …) it is woken at its instant of
  simulated time, within the tick if the sleep is shorter. A handler that sleeps longer
  overruns its tick, as in flight: the ticks go on, and messages wait on its queue.
- **A thread that blocks in the host is passed over.** A task that reads a device, or waits
  for a semaphore another task gives, is noticed after some 20 ms of host time, and
  everything else goes on without it. The log says so once for each task, and `status` and
  the run summary count them (`turn_passed_on`). The run steps, but what such a task does is
  not in a fixed order: give its component a surrogate if you compare recordings, or if the
  20 ms make a run slow.
- If a handler never finishes (it waits for a device that stays silent, or for something only
  a later tick brings), the tick cannot finish. After ten seconds (`WSTS_STEP_LIMIT_MS`) the
  simulation pauses, and `status()["stuck"]` and the log name the queues that hold work, the
  task that is blocked and what it is blocked in. Such a component needs a surrogate, or the
  run real time. A deployment with a watchdog that is on goes on without the task instead, for
  the watchdog to catch it ([A task that hangs](reboots.md#a-task-that-hangs)).
- `set_rate(1)` paces stepped time for someone watching a GDS; `set_rate(0)` removes the
  limit.
- **Two runs are the same, byte for byte.** Flight software is given simulated time
  (2000-01-01T00:00:00Z plus the ticks taken; `time: {epoch: …}` in the manifest moves
  it), and its tasks run one at a time in a fixed order, so `--record` gives the same file
  every time. That makes a recording something to compare against after a change.
- The fixed order is not the flight scheduler's: tasks run in the order of their queues,
  whatever their priorities, and none preempts another.
- A project's own time component still gives the host's clock if it reads a monotonic
  clock or hardware, unless its surrogate asks the simulation (`Wsts::Control::flightTime`,
  as the example's `SensorSim/SimTime/SimTime.cpp` does); the wall clock is simulated time
  (see [Flight software's clock](#flight-softwares-clock)), and `Svc.PosixTime`,
  `Svc.ChronoTime` and `Svc.OsTime` are replaced for you. The report flags a surrogate that
  reads the host's clock.
- A whole system is stepped together, in [lockstep](systems.md#run-a-system-in-lockstep).

The design, and what is still to come, is in [Stepped time](../stepped-time.md).

## Flight software's clock

Flight software may set its wall clock: a time manager that takes the time from the ground
or a GPS receiver calls `clock_settime`, `settimeofday` or `adjtime`, and VxWorks code
calls `tickSet`. On the target that is its own clock. A simulated deployment never sets the
workstation's clock, even when it runs as root:

- Every simulated deployment is linked with wrappers of the C library's clock calls
  (`Wsts/Os/HostClock.cpp`). Setting `CLOCK_REALTIME` succeeds, as on the target, and moves
  an offset that the simulation keeps; the host's clock does not move.
- Every reading of the wall clock (`clock_gettime(CLOCK_REALTIME)`, `gettimeofday`, `time`,
  `timespec_get`, `std::chrono::system_clock`) gives flight software's clock: the host's
  clock in real time, simulated time in stepped time, plus that offset. `Wsts.SimTime` and
  `Os::RawTime` (of `CLOCK_REALTIME`, its default) give the same, so event and telemetry
  time stamps jump as they would on the target. Monotonic clocks are not moved, on the
  target either.
- A wait until an absolute time of the wall clock (`sem_timedwait`,
  `pthread_cond_timedwait`, `std::condition_variable::wait_until` of `system_clock`,
  `clock_nanosleep` with `TIMER_ABSTIME`, …) lasts as long as it would have: a jump forward
  does not end it at once, a jump back does not make it last a day.
- `adjtime` and `adjtimex` steps move the clock at once; a slew is not reproduced.
- The process gives up the privilege to set the host's clock (`CAP_SYS_TIME`) before
  anything runs, so a call the wrappers do not reach (code in a shared library, a system
  call of its own) fails with `EPERM` instead of moving the host's clock.
- `Wsts.SimTime`'s `SetCurrentTime` command, and `set_epoch`, set an epoch of that component,
  as `Svc.OsTime` does: its time stamps are kept from there, and the wall clock is not moved.
- `status()["clock_offset_ns"]` is how far flight software has moved its clock, and each
  move is a WSTS log event. The VxWorks shim's `tickSet` changes what `tickGet` reports from
  then on; delays and time-outs, counted from when they start, are not moved.
- The report's Time section lists the code that sets the clock (`time.sets_clock`).

Simulated time, the ticks, links, signals and the conductor of a system keep their own time:
none of them is moved. Wrapping needs Linux, glibc 2.30 or later and a GNU-compatible linker,
and reaches what is linked statically into the executable (the default for F´ modules).

## Faults

```python
sim.fault_set("i2cBus", "error", arg=3, count=5)              # next five transactions fail
sim.fault_set("sensorUart", "drop", direction="to_flight", ticks=40)   # 40 ticks of silence
sim.fault_set("i2cBus", "stuck", arg=0x7F, direction="to_flight")      # every byte read is 0x7F
sim.fault_clear("*")
```

`count` and `ticks` bound a fault (0 means unbounded); `direction` is `both`, `to_device`
(flight software → device) or `to_flight`.

| `kind` | Byte stream | I2C / SPI | GPIO | Register | `arg` |
|---|---|---|---|---|---|
| `drop` | Data discarded | Transaction fails | Write or input change ignored | Write lost; read all ones | |
| `corrupt` | Bytes XOR `arg` | Bytes XOR `arg` | | Value XOR `arg` | Mask |
| `delay` | Held `arg` ms | Held `arg` ms | Held `arg` ms | Held `arg` ms | ms |
| `duplicate` | Delivered twice | | | | |
| `error` | Send returns an error | Returns status `arg` | Returns status `arg` | Read all ones | Status |
| `stuck` | Data discarded | Read bytes all `arg` | Reads return `arg` | Reads return `arg` | Value |

I2C status values are those of `Drv.I2cStatus` (1 address, 2 write, 3 read, 5 other). A
register block's interrupts are a fault target of their own, `<endpoint>:irq`. A fault's
first application raises `FaultTriggered`, and its end `FaultExpired`, so a test can see
exactly when the fault was felt.

### Files

Files of flight software are fault targets too, by their path: a full storage, writes that fail, a reset in
the middle of a save. They have a page of their own, [Storage faults](storage.md).

```python
sim.fault_set("file:/ram0/*", "full", arg=1000)     # 1000 more bytes fit
```

### Slow tasks

The fault `slow` is one of a task, not of an endpoint: it makes flight software behave as on a
processor that is too slow for it.

```python
sim.fault_set("task:Payload.fpga", "slow", arg=120_000)   # each message costs 120 ms
sim.fault_set("task:*", "slow", arg=500, ticks=200)       # every flight task: 0.5 ms a message
```

`task:<name>` is an active component's task, by the name of its instance; an unknown name is
refused with the names there are. `task:main_loop` is the main loop of a deployment without an operating system
([Processor speed of a microcontroller](processor.md)). `arg` is the processor time each message the task takes costs,
in microseconds, before it is handled. `count` counts messages. On a system the target is
`<element>.task:<name>`, and a system scenario gives the element beside it:

```json
{"time": 2.0, "element": "payload", "op": "fault_set", "endpoint": "task:Payload.fpga", "kind": "slow", "arg": 120000}
```

**In stepped time** the tasks share one simulated processor while one of them is slowed. The most
urgent task with a message goes first, also in the middle of what another was at, and less urgent
tasks wait. The run stays repeatable to the byte. This is where to use it: the example above stops
`Payload` on the same assert at the same tick every time, since the queue of `fpga` fills up.

**In real time** the task keeps a processor of the host busy for as long. The host has several, so
other tasks are held up only if the process is pinned to one (`taskset`) and runs as root, which
gives tasks their priorities.

A health ping, a command and a rate group's cycle are messages alike: a task that is pinged once a
second and cycled once a second pays twice. Priorities are read as Linux has them, the highest
number first, or, for a deployment that uses `fprime-vxworks` or `fprime-zephyr` components or a shim of either, with 0
first; `time.highest_priority: low` or `high` in the manifest settles it. Tasks of the simulation
(`wstsControl`, simulator components) are never slowed. [What it leaves
out](../fidelity.md#an-overloaded-processor).

## From the GDS

`wstsControl` is an ordinary F´ component, so operators use it like any other: send
`FAULT_SET` with `i2cBus`, `ERROR`, `BOTH`, `3`, `5`, `0`, and watch the flight events.
Its telemetry, once a second, includes `SimTicks`, `SimRunState`, `SimTimeScale`,
`ActiveFaults`, `FaultHits`, `BusTransactions`, `BusBytes` and `BusErrors`.

In stepped time the ground does not see how the run is driven: `SimPaused`, `SimResumed`,
`SimRateSet` and the scenario and recording events are not posted to flight software, and
`SimRunState`, `SimTimeScale` and the scenario and recording channels are not written
([reference](../reference.md#wstssimcontrol)). `status` and the bridge's events still have
them. That keeps a replay identical to the run it replays.

!!! note "Command string length"

    Command string arguments are limited by `FW_CMD_STRING_MAX_SIZE` (40 characters by
    default). Name scenario files relative to the run's files directory, and send long
    payloads through the bridge or a scenario.

## Things that surprise

- **While paused, downlink stops too.** Pausing stops the flight rate groups, which also
  run the downlink, so the response to `SIM_PAUSE` arrives after the resume. Uplink does not
  depend on the rate groups, so `SIM_RESUME` gets through.
- **Telemetry is downlinked about once a second, latest value only.** A free-running model
  can overwrite an injected value before it is seen: silence it first
  (`model_set("tempSensor", "period", 0)`).
- **Injection works while paused.** `inject_bytes` from the bridge reaches flight software
  even when the tick is stopped.

## Python bridge basics

```python
from fprime_wsts.bridge import WstsBridge

with WstsBridge("tcp:50100") as sim:      # the manifest's bridge address
    sim.subscribe()
    sim.advance(20)                       # wait for 20 simulation ticks
    print(sim.status())
```

The wire protocol is newline-delimited JSON (`{"id": 1, "op": "status"}`), so any
language can drive it. See [Bridge protocol](../reference.md#bridge-protocol).
