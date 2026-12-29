# Reboots

A simulated computer can be **power-cycled in the middle of a run**: it goes down, stays down for
its boot time, and boots again, while the rest of the simulation goes on. That is how you test
what flight software does after a watchdog reset, whether a system finds its other computers
again, and how an operator gets it back to work.

```python
wsts_system.reboot("payload")          # a computer of a system, in a test
wsts.reboot()                          # a single deployment
```

A reboot is a new process of the same deployment that joins the run at the current simulated
time: F´ topologies are static objects, which cannot be built twice in one process.
`fprime-wsts run` and the pytest plugin start it. A deployment that you started by hand just
exits when it is asked to reboot.

## Ask for one

| From | How |
|---|---|
| A test | `wsts_system.reboot("payload", cause="watchdog")`, or `reboot()` of one element's bridge |
| A scenario | `{"tick": 200, "op": "reboot", "cause": "watchdog"}` |
| A system scenario, in lockstep | `{"time": 10.0, "element": "payload", "op": "reboot"}` |
| The GDS | `<Deployment>.wstsControl.SIM_REBOOT`; for a computer the GDS does not reach, `SIM_REBOOT` of the ground element's component for it (`Host.wstsNodeB`) |
| The command line | `fprime-wsts ctl <dir> reboot --element payload` |
| An agent | the MCP `reboot` tool |

`cause` is a text of your own. After the boot, the event `SimBooted` on `wstsControl` has it, with
the number of the boot (the first is 1).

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

## In the manifest

```yaml
reboot:
  on_exit: stop      # what a crash does: stop (default) the run, or reboot the computer
  boot_ms: 1000      # simulated milliseconds from going down to flight software's start-up
  clock: keeps       # flight software's clock: keeps going (default), or starts again at the epoch
  max_boots: 10      # with on_exit: reboot, crashes before the run stops as a boot loop
```

Every key has a default, and the section can be left out.

**A crash ends the run unless you say otherwise.** An F´ assert in a test is usually a finding,
and a computer that quietly started again would hide it. With `on_exit: reboot`, a deployment that
ends by itself (an assert, a signal, a call of `exit`) is started again, as a watchdog would do it,
and the cause in its `SimBooted` event says what happened: `assert
Components/FpgaMonitor/FpgaMonitor.cpp:88`. After `max_boots` such reboots the run stops, and says
`boot loop`. Reboots you asked for do not count.

## What a reboot keeps

It is the power that goes: the computer, and the devices that hang off it.

| | |
|---|---|
| Files of flight software | Kept, as they were when the power went |
| Memory, queues, messages under way | Lost |
| Registers and state of device models | Lost: a device starts as it does at the start of a run |
| Values set from outside (`gpio_force`, `model_set`, `reg_set`, `i2c_reg_set`) | Set again |
| Armed faults | Still armed, with the count and time they had left |
| A scenario that was playing | Goes on. What it set while the computer was down is set when it boots; bytes, packets and interrupts it sent meanwhile are lost |
| What a [plant](dynamics.md) gives | The plant keeps running, and reads a pin of the computer as low while it is down. Its outputs are written again when the computer boots |
| Simulated time, the tick count | Go on: the next boot starts at the tick the run has got to |
| Pause, rate, the rest of a `step` | As they were |
| The ground link | Made again; the GDS stays up |
| Python models (`run.models`) | Started again with the computer |

To the other computers of a system, its links go down. What they send it is lost, a GPIO pin it
drove reads low, and both ends count their messages from zero when it is back.

A client that serves a device from a test (`serve_i2c`, …) is connected again, and serves again,
the next time the test uses it (`wsts_system["payload"]`, or `reconnect()` of a bridge of your
own). Until then nothing answers at that address: put a model that flight software needs at
start-up under `run.models`.

## Logs and recordings

Each boot has a log and, when the run records, a recording of its own. The first keeps the name
you gave; the next ones are numbered:

```text
wsts-logs/payload/sim.log      payload.jsonl
wsts-logs/payload/sim.boot2.log    payload.boot2.jsonl
```

Ticks in the later recordings count on from the run's start. `--record-merged` puts an element's
boots one after the other. With `--json`, the summary of `fprime-wsts run` lists the boots, with
the tick and the cause of each.

## Repeatability

In stepped time and in lockstep a run with reboots gives the same recordings every time, as any
other: the computer goes down between two ticks and joins again at a tick that follows from
`boot_ms`. Crashes included, as long as what flight software does up to them repeats.

## Limits

- **Only a whole power cycle.** A processor reset that leaves its devices powered, and switching
  a single device off, are not simulated.
- **A run that has rebooted cannot be [snapshotted](snapshots.md).** Take the snapshot before the
  first reboot.
- **In lockstep, the process that started the run reboots it.** `fprime-wsts run --stepped` does
  while it runs. A second process that has paused such a run and steps it gets an error: resume
  the run instead.
- **A file is as the host has it.** Everything flight software wrote is there after the reboot,
  also what a real file system would have lost in its buffers.
- A deployment's start-up is not slowed down to its real duration: `boot_ms` is the time before
  it begins, so give the time your computer takes from power-on to the first cycle.
