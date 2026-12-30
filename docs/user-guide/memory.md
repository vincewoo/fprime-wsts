# Memory of a microcontroller

A SAMD21 has 16 or 32 KiB of RAM. Variables, the stack and interrupt handlers share it, and nothing on the chip
says when the stack has grown into the variables: flight software goes on, and fails later somewhere else. A
workstation has memory without end, so a simulation does not show this by itself.

With a `memory` section in the manifest it does. A run then says how much of the chip's memory is left, warns when
it gets low, and stops where the chip would have run out.

## Set it up

You need the program built for the chip: the `.elf` file that your flight build links, before it is made into a
`.hex`, `.bin` or `.uf2`. Its names must be in it (it is not stripped). Debug information is not needed.

1. **Look at the program.** This needs no simulation:

    ```bash
    fprime-wsts memory build-artifacts/samd21g17/MyDeployment/bin/MyDeployment.elf
    ```

    ```text
    CuriosityReference.elf: 16,384 bytes of RAM
      variables: 4,132 bytes (25%)
      left for the stack: 12,248 bytes
      no heap: nothing in the program takes memory from one
      of that, kept for interrupts: 1,320 bytes (the deepest is EIC_Handler)
      an F Prime assert that fails takes up to 616 bytes of stack more
      largest variables:
            652  CuriosityReference::comDriver
            560  CuriosityReference::framer
    ```

2. **Name it in the manifest.** The path is relative to the manifest:

    ```yaml title="wsts.yaml"
    memory:
      elf: ../flight/build-artifacts/samd21g17/MyDeployment/bin/MyDeployment.elf
    ```

3. **Build and run the simulation:**

    ```bash
    fprime-wsts build wsts.yaml
    ```

    ```bash
    fprime-wsts run wsts/MyDeployment --gds-gui
    ```

Build the program for the chip again when flight code changes: the simulation reads the file at the start of
every run. It says so when the file lacks components that the simulation runs, but it cannot tell that a function
in it is an older version. The simulation has to be built with GCC.

## What a run says

At its end, and in `fprime-wsts status` while it is up:

```text
memory: at least 9,836 of 12,248 bytes free; stack 1,092, interrupts 1,320
  deepest at tick 1: main 112 > RtcDriver 128 > PassiveRateGroupDriver 152 > PassiveRateGroup 112 > I2cDriver 580
```

The second line names the components whose functions were on the stack at its deepest, and the bytes each took.
Commands are often what goes deepest, so send the ones that matter to you.

| Where | What |
|---|---|
| Telemetry of `wstsTlm` | `MemoryFree` (the least since the last value), `MemoryLeastFree` (of this boot), `StackDeepest`, `HeapEstimate`. `telemetry: {memory: false}` leaves them out |
| Events of `wstsControl` | `MemoryLow`, once per boot, with less than `warn_below` bytes left; `MemoryOverflow` |
| `status`, the bridge, `run --json` | `memory`: `left`, `least_free`, `stack`, `interrupts`, `heap`, `calls`, `path` (every function) and `queues` |

In a test:

```python
def test_the_longest_command_fits(wsts, fprime_test_api):
    fprime_test_api.send_and_assert_command("MyDeployment.camera.TAKE_PICTURE")
    assert wsts.status()["memory"]["least_free"] > 1024
```

`queues` gives the most messages that ever waited in each queue, and its depth. A queue that never fills is
memory to win back. `Svc.BufferManager` has a channel of its own for its pool, `HiBuffs`.

## Running out

```yaml
memory:
  elf: MyDeployment.elf
  ram: 32768             # try a chip with other RAM; default: that of the program
  warn_below: 1024       # bytes left at which MemoryLow is sent (default)
  on_overflow: stop      # default; report: an event, and the run goes on; reset: the computer is reset
  interrupt_levels: 1    # how many interrupts can be in progress at once, one interrupting the other (default)
```

- `stop`: the run ends with exit code 1, and says at which tick and in which calls.
- `report`: `MemoryOverflow` is sent, and flight software goes on as if the memory were there.
- `reset`: the simulated computer [is reset](reboots.md), with the cause `out of memory`. After
  `reboot.max_boots` such resets the run stops.

What a real chip does is none of these reliably: it depends on which variables are overwritten.

These settings are read at the start of a run. After a change, `fprime-wsts generate wsts.yaml` is enough: nothing
is built again.

## How it is counted, and how far to trust it

The simulation notes which functions of flight software are running. What each one takes of the stack is read from
the instructions of the chip's program, so the sizes are the chip's, not the workstation's. What interrupt handlers
take on top is their deepest path in the program, always kept free.

This was checked with `fprime-samd`'s reference project, whose program was also run in an emulator of the processor.
For 17 of its 18 commands the simulation says at most 40 bytes more than the emulator, of about 3,000, and never less.
The 18th, an I2C write, comes out 320 bytes higher.

- **Replaced drivers count with their deepest case.** They do not run, so what they would have done is not known.
  This is why the I2C write comes out high.
- **Calls through a pointer inside a driver or an interrupt handler are not followed.** `fprime-wsts memory` lists the
  functions. A handler that does its work there needs more than is said.
- **Only what ran is counted.** A command that was not sent, or an error path not taken, may go deeper.
- **Failed asserts** take the bytes that `fprime-wsts memory` names on top.
- **The heap is an estimate**: what flight software holds at that moment, in the workstation's sizes, which are larger
  where objects hold pointers, plus what an allocator adds. Fragmentation is not modelled.
- **Only the main loop is counted**, for deployments without an operating system. With active components
  `generate` warns: the stacks of tasks are not looked at.
- **Flash** is not looked at. Processor time is a [section of its own](processor.md).
- On a chip whose configuration makes log strings short, the event cuts the calls. `status` has all of them.

A [snapshot](snapshots.md) restored after the chip's program was built again may count differently from the run
it was taken of.
