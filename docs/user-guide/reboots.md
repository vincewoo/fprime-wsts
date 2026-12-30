# Reboots

A simulated computer can **reboot in the middle of a run**: it goes down, stays down for its boot
time, and boots again, while the rest of the simulation goes on. That is how you test what flight
software does after a watchdog reset, whether a system finds its other computers again, and how an
operator gets it back to work.

```python
wsts_system.reboot("payload")               # power-cycle a computer of a system, in a test
wsts_system.reboot("payload", reset=True)   # reset it: its devices stay powered
wsts.reboot()                               # a single deployment
```

There are two kinds, and the difference is in the devices around the computer:

| | Goes down | Its devices |
|---|---|---|
| **Power cycle** | You ask for it, or [another computer cuts its power](power.md#a-computer-on-a-supply) | Lost their power too: they start as at the start of a run |
| **Reset** | You ask for it, a [watchdog](#a-watchdog) expires, [flight software calls `reboot()`](#flight-software-that-reboots-itself), or it [crashes](#a-crash) and the manifest says that a crash is a reboot | Stay powered: they keep their registers |

Drivers often go wrong after a reset: a sensor that is already configured, an interrupt that is
still pending, a register pointer in the middle of a block. A power cycle does not show that.

A reboot is a new process of the same deployment that joins the run at the current simulated
time: F´ topologies are static objects, which cannot be built twice in one process.
`fprime-wsts run` and the pytest plugin start it. A deployment that you started by hand just
exits when it reboots.

## Ask for one

| From | A power cycle | A reset |
|---|---|---|
| A test | `wsts_system.reboot("payload", cause="brown-out")`, or `reboot()` of one element's bridge | the same with `reset=True` |
| A scenario | `{"tick": 200, "op": "reboot", "cause": "brown-out"}` | with `"reset": true` |
| A system scenario, in lockstep | `{"time": 10.0, "element": "payload", "op": "reboot"}` | with `"reset": true` |
| The GDS | `<Deployment>.wstsControl.SIM_REBOOT` with `POWER_CYCLE`; for a computer the GDS does not reach, `SIM_REBOOT` of the ground element's component for it (`Host.wstsNodeB`) | with `RESET` |
| The command line | `fprime-wsts ctl <dir> reboot --element payload` | with `reset=true` |
| An agent | the MCP `reboot` tool | with `reset` |

`cause` is a text of your own. After the boot, `wstsControl` tells flight software's ground system
about it: the event `SimBooted` has the number of the boot (the first is 1) and the cause, and the
channels `BootNumber`, `BootKind` (`POWER_ON`, `POWER_CYCLE`, `RESET`, `WATCHDOG`, `SOFTWARE`,
`CRASH`) and `BootCause` hold them. F´ cuts a text channel at `FW_TLM_STRING_MAX_SIZE` (40 characters by
default), so a long cause is whole only in the event. `fprime-wsts status` shows them too.

In real time and in plain stepped time `reboot()` returns when the computer is up again and its
links are connected. In lockstep it returns at once, since time only runs when you step it: the
computer goes down with the next `step()`, and is up again when its boot time has been stepped.

```python
wsts_system.reboot("payload")
wsts_system.step(seconds=0.5)
assert wsts_system.down() == ["payload"]     # status()["payload"] is {"down": True}
wsts_system.step(seconds=2)
assert wsts_system["payload"].status()["boot"] == 2
```

## A watchdog

`Wsts::Watchdog` is a watchdog circuit on a GPIO pin that flight software has to toggle. When it
does not, in simulated time, the computer is reset:

```yaml
models:
  - name: watchdog
    class: Wsts::Watchdog
    endpoint: watchdogPin
    kind: gpio
    params:
      timeout_ms: "3000"     # the longest time between two services
```

| Parameter | |
|---|---|
| `timeout_ms` | The longest time between two services (default 1000); 0 switches it off |
| `first_ms` | The same for the first service after a boot (default: as `timeout_ms`). 0: the watchdog starts with the first service |
| `edge` | The change of the pin that services it: `any` (default), `rising` or `falling` |

`model_get` reads `left_ms` (until it expires) and `services`. For a watchdog behind a register, as
in a processor or an FPGA, `Wsts::RegisterFile` has the parameters `watchdog.timeout_ms`,
`watchdog.first_ms`, `watchdog.service` (the offset of the register that services it) and
`watchdog.key` (the value that has to be written; any without it).

### A task that hangs

A deadlock, a loop without end, a driver that waits for a device that never answers: that is what a
watchdog is for. Two ways to see what yours does:

```python
# A task takes one message, and is at it for an hour of simulated time
wsts.fault_set("task:Payload.rateGroup10Hz", "slow", arg=3_600_000_000, count=1)
```

That costs no time on your machine, and repeats to the byte. While the task is at it, tasks that are less
urgent than it do not run, as on one processor. Tasks that are more urgent do, so a watchdog that such a task
services does not expire: a finding about your design, not about the simulation.

Or it hangs in flight code. The model of a device can hold a bus for ever (`model_set imu holds_bus 1` in the
example), or your code has a real deadlock. In real time the watchdog expires like any other. **In stepped time**,
which waits for every task to finish, the simulation waits ten seconds of your time (`WSTS_STEP_LIMIT_MS`), then
gives the task up and goes on without it. Everything that waits for that task hangs too, and is given up as
well. The watchdog expires if nothing else services it, and the cause names the task:
`watchdog on watchdogPin not serviced for 3000 ms: Payload.rateGroup10Hz hangs, and 1 more`.

A task that spins, rather than being blocked, keeps the simulated processor from less urgent tasks. This needs task
priorities; tasks without one share the processor.

`time.hung_task` in the manifest says when simulated time goes on:

| `hung_task` | |
|---|---|
| `watchdog` (default) | When a model is a watchdog that is switched on. Without one the run pauses and says which task it waits for (`stuck`): usually code that waits on the host, and [needs a surrogate](control.md#stepped-time-experimental) |
| `go_on` | Always. For flight software that watches its tasks itself, as `Svc.Health` does with its pings |
| `stop` | Never |

`status()["hung"]` names the tasks that hang. A run that ends while one still does has exit status 1: nothing had
caught it.

A model of your own that is a watchdog says so with `bool watches() override`, true while it is on.

To make a watchdog expire in a test, stop the service on its way:

```python
wsts_system["payload"].fault_set("watchdogPin", "drop", ticks=80)
wsts_system.step(seconds=8)
assert wsts_system["payload"].status()["boot_kind"] == "watchdog"
```

Give such a fault an end, or the next boot is reset in turn: faults outlive a reboot. A computer
that never services its watchdog reboots for as long as the run lasts, as it would on the bench.

While the responses of a recording are replayed, the models are bypassed and a watchdog's time stands
still. So does that of a register block while a model outside the process answers in its place.

A watchdog of a device of your own calls
`Wsts::Control::get().requestReboot(Wsts::BootKind::WATCHDOG, "why")`, for example from `onTick`.

## Flight software that reboots itself

A call of `reboot(RB_AUTOBOOT)` in flight software resets the simulated computer, never the host.
On VxWorks, with the [API shim](../vxworks-shim.md), `reboot()` of `rebootLib.h` and `sysToMonitor()`
do, and with [Zephyr's](../zephyr.md) `sys_reboot()`. The call does not return. `reboot(RB_POWER_OFF)`, `reboot(RB_HALT_SYSTEM)` and
`reboot(BOOT_NO_AUTOBOOT)` end the deployment, since nothing in the computer would start it again.

Like the clock calls, this covers what is linked into the deployment. A command that flight
software starts (`system("reboot")`) is not intercepted; replace that code in the simulation.

## A crash

**A crash ends the run unless you say otherwise.** An F´ assert in a test is usually a finding,
and a computer that quietly started again would hide it. With `on_exit: reboot`, a deployment that
ends by itself (an assert, a signal, a call of `exit`) is reset, as a watchdog would do it,
and the cause in its `SimBooted` event says what happened: `assert
Components/FpgaMonitor/FpgaMonitor.cpp:88`. After `max_boots` such reboots the run stops, and says
`boot loop`. Reboots you asked for do not count, nor do those of a watchdog or of `reboot()`.

## In the manifest

```yaml
reboot:
  on_exit: stop      # what a crash does: stop (default) the run, or reboot the computer
  boot_ms: 1000      # simulated milliseconds from going down to flight software's start-up
  clock: keeps       # flight software's clock: keeps going (default), or starts again at the epoch
  max_boots: 10      # with on_exit: reboot, crashes before the run stops as a boot loop
```

Every key has a default, and the section can be left out.

## What a reboot keeps

| | |
|---|---|
| Files of flight software | Kept, as they were when it went down |
| Memory, queues, messages under way | Lost |
| Registers and state of device models | Kept over a reset, lost with a power cycle |
| Values set from outside (`gpio_force`, `model_set`, `reg_set`, `i2c_reg_set`) | Set again. After a reset a register has the value that was written last, by you or by flight software |
| Pins the computer drives | Low until flight software drives them again. Over a reset too, so a device whose [supply](power.md) such a pin switches on loses its power |
| Armed faults | Still armed, with the count and time they had left |
| A [supply](power.md) held on or off | Still held |
| A scenario that was playing | Goes on. What it set while the computer was down is set when it boots; bytes, packets and interrupts it sent meanwhile are lost |
| What a [plant](dynamics.md) gives | The plant keeps running, and reads a pin of the computer as low while it is down. Its outputs are written again when the computer boots |
| Simulated time, the tick count | Go on: the next boot starts at the tick the run has got to |
| Pause, rate, the rest of a `step` | As they were |
| The ground link | Made again; the GDS stays up |
| Python models (`run.models`) | Keep running over a reset, with all they hold; started again after a power cycle |

To the other computers of a system, its links go down. What they send it is lost, a GPIO pin it
drove reads low, and both ends count their messages from zero when it is back.

A client that serves a device from a test (`serve_i2c`, …) is connected again, and serves again,
the next time the test uses it (`wsts_system["payload"]`, or `reconnect()` of a bridge of your
own). Until then nothing answers at that address: put a model that flight software needs at
start-up under `run.models`.

## Models that keep what they hold

Device models live in the process that goes down, so what they hold is written out as it ends, and
handed to the next boot. The stock models do that. A model of your own says what that is:

```cpp
// A reset leaves the device powered: the next boot finds what flight software wrote
bool save(Wsts::JsonObj& state) override {
    std::lock_guard<std::mutex> lock(m_mutex);
    state.set("registers", Wsts::toHex(m_registers)).setNum("pointer", m_pointer);
    return true;
}
void restore(const Wsts::JsonObj& state) override {
    std::lock_guard<std::mutex> lock(m_mutex);
    (void)Wsts::fromHex(state.str("registers"), m_registers);
    m_pointer = static_cast<std::uint8_t>(state.num("pointer"));
}
```

Save what flight software or time has changed. Parameters are set again before `restore()`, and
need not be there. **A model without `save()` starts afresh after a reset**: the report marks it, and
the log of the boot names it. So does `[WSTS] boot 2: devices that kept what they held: …` for the
others. `fprime-wsts new-model` writes both functions.

A simulator that is an F´ component can do the same: derive it from `Wsts::Model` too, and call
`Wsts::registerModel(compName, this)` in its constructor, as the example's `PowerSim` does. The
report cannot tell for components, so it does not list those that start afresh.

After a crash another thread does the saving, for two seconds at most. A process that is killed from
outside (`SIGKILL`), or that calls `_exit()`, saves nothing: the devices start afresh, and the log
says so.

For flight software that reads why it was reset, `onBoot(Wsts::BootKind)` tells a model at every
boot, the first included. `Wsts::RegisterFile` shows it in a register: the parameter `boot.kind` is
its offset, and it holds 0 (power on), 1 (power cycle), 2 (reset), 3 (watchdog), 4 (flight
software's `reboot()`) or 5 (crash).

## Logs and recordings

Each boot has a log and, when the run records, a recording of its own. The first keeps the name
you gave; the next ones are numbered:

```text
wsts-logs/payload/sim.log      payload.jsonl
wsts-logs/payload/sim.boot2.log    payload.boot2.jsonl
```

Ticks in the later recordings count on from the run's start. `--record-merged` puts an element's
boots one after the other. With `--json`, the summary of `fprime-wsts run` lists the boots, with
the tick, the kind and the cause of each.

## Repeatability

In stepped time and in lockstep a run with reboots gives the same recordings every time, as any
other: the computer goes down between two ticks and joins again at a tick that follows from
`boot_ms`. Crashes included, as long as what flight software does up to them repeats.

A run that has rebooted can be [snapshotted](snapshots.md), also while a computer is down.

## Limits

- **Only a task can hang alone.** If a thread of the simulation runs the flight code that hangs (the tick
  source calling a passive rate group, or bytes you inject being handled in the driver's callback), stepped
  time stops there, and no watchdog expires. In real time one does.
- **In lockstep, the process that started the run reboots it.** `fprime-wsts run --stepped` does
  while it runs. A second process that has paused such a run and steps it gets an error: resume
  the run instead.
- **A file is as the host has it**, unless you ask for more. Everything flight software wrote is there
  after the reboot, also what a real file system would have lost in its buffers. The faults
  `unsynced` and `cut_off` lose it, and reset the computer in the middle of a write ([Storage
  faults](storage.md#a-reset-in-the-middle-of-a-write)).
- A deployment's start-up is not slowed down to its real duration: `boot_ms` is the time before
  it begins, so give the time your computer takes from power-on to the first cycle.
