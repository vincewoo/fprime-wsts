# Processor speed of a microcontroller

A SAMD21 runs at 48 MHz, and everything flight software does in a tick has to fit between two ticks. A workstation
is hundreds of times faster, so in a simulation the main loop is never late.

With a `cpu` section in the manifest it can be. Each pass of the main loop then takes as much simulated time as it
would on the chip, and a loop that is too slow falls behind: passes start late, and ticks are lost.

This is for deployments without an operating system, whose main loop sleeps with `wfi` ([SAMD21](../samd.md)). Where
there are tasks, [the fault `slow`](control.md#slow-tasks) shows an overloaded processor.

## Set it up

You give one number: how long the main loop is at work in an ordinary tick on your chip.

```yaml title="wsts.yaml"
cpu:
  tick_us: 496
```

Then build and run as usual:

```bash
fprime-wsts build wsts.yaml
```

```bash
fprime-wsts run wsts/MyDeployment --gds-gui
```

The first run after a build takes a second or so longer: it finds out how much code an ordinary tick runs.

### Measure it on the chip

Set a spare pin before the work of the loop and clear it before the loop sleeps:

```c++
while (true) {
    debugPin.set();
    cycler.cycle();
    debugPin.clear();
    asm("wfi");
}
```

On an oscilloscope, take the width of the pulse that most ticks have. When a tick has several pulses, add them up. Ticks
that do more, once a second for example, come out longer in the simulation by themselves.

### Without an oscilloscope

Start from the chip's clock. The simulation then guesses, with an average taken from one other project:

```yaml
cpu:
  mhz: 48
```

If your chip sends a time that it measures itself, correct the guess with it. `Svc.PassiveRateGroup` has one,
`MaxCycleTime`. Read it on the chip and in the simulation, and divide the first by the second:

```yaml
cpu:
  mhz: 48
  scale: 1.4        # the chip says 1,120 us, the simulation 800
```

Clear both with the rate group's command `CLEAR_STATISTICS` before you read them: the first tick after a boot is a long
one.

`tick_us`, `mhz` and `scale` are read at the start of a run. After a change, `fprime-wsts generate wsts.yaml` is enough.
Only adding or removing the whole section needs a build. The simulation has to be built with GCC.

## What a run says

At its end, and in `fprime-wsts status` while it is up:

```text
main loop: 91.3% of the processor; longest pass 223.41 ms at tick 1; 21 longer than a tick, 14 ticks lost
  in the longest: PassiveRateGroup 31%, StaticTlmPacketizer 22%, I2cTester 12%, main 9%, SystemInfo 6%
```

The second line says which components the longest pass was spent in. Code that components share, such as the framework's
serialization, counts for the component that ran last before it.

| Where | What |
|---|---|
| Flight software's own clocks | Go on during a pass. Times that rate groups measure and time tags of events are those of the chip |
| Flight software's timer driver | Sees every tick, so its own count of missed ones goes up (`CycleOverrun` of `Samd21.RtcDriver`) |
| Telemetry of `wstsTlm` | `CpuLoad` (percent, since the last value), `CpuLongestPass` (microseconds), `CpuTicksLost`. `telemetry: {cpu: false}` leaves them out |
| Event of `wstsControl` | `MainLoopLate`, once per boot, at the first pass that is longer than a tick |
| `status`, the bridge, `run --json` | `cpu`: `load`, `last_us`, `longest_us`, `longest_tick`, `longest`, `late_passes`, `ticks_lost` |

In a test:

```python
def test_a_command_does_not_make_the_loop_late(wsts, fprime_test_api):
    fprime_test_api.send_and_assert_command("MyDeployment.camera.TAKE_PICTURE")
    assert wsts.status()["cpu"]["ticks_lost"] == 0
```

## When the loop is late

- **A pass shorter than a tick** changes nothing: the loop sleeps until the next one.
- **A longer one** delays the next. The tick that came meanwhile is waiting, so the loop goes on at once.
- **When more ticks come during a pass**, only the last is still waiting at its end. The others are lost: the timer's
  interrupt handler sees them, the loop does not.
- **Received bytes and interrupts of pins** wait until the loop gets to them.

In stepped time a run repeats to the byte, late passes included.

### Slow it down on purpose

The fault `slow` takes the main loop as `task:main_loop`, with and without a `cpu` section:

```python
sim.fault_set("task:main_loop", "slow", arg=300_000, count=1)   # the next pass takes 300 ms more
```

## How far to trust it

The simulation counts the branches that flight code takes, and multiplies them by a time that follows from your number.

This was checked with `fprime-samd`'s reference project, whose program was also run in an emulator of the processor. With
the time of an ordinary tick given, the ticks in which 16 of 17 commands arrive came out between 1.09 and 1.39 times
the emulator's time, and all ticks together within 10%. The 17th, an I2C write, does in one tick what the chip does in
two. **It has not been compared with a real board**, and the emulator does not know how long peripherals take to answer.

- **Drivers count as an average.** They are replaced, so what they do is only in the number you measured. A driver that
  waits in a loop for a slow device takes longer in the ticks where it does.
- **Interrupt handlers take no time of their own.** With DMA they are short. A handler that runs for each received byte
  takes more, and only what it took in the ticks you measured is counted.
- **Receive buffers do not overflow**: bytes wait, however late the loop is.
- **The guess from `mhz` is rough.** It comes from one project, built for size.
- **A division or a floating point calculation** counts as any other code, but takes a Cortex-M0+ far longer. A
  component that does many comes out too fast.

A [snapshot](snapshots.md) goes on with the time it was taken with, also when the manifest has another one by then.
