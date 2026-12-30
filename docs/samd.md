# SAMD21 deployments, and others without an operating system

A flight project for a microcontroller that runs F´ without an operating system is simulated on a
workstation like any other: its topology, its components and its `main()` are compiled unchanged with
the host's compiler, and what reaches the chip is replaced. The ARM toolchain and Microchip's headers
are not needed.

This page is about two kinds of project:

- one that uses [`fprime-samd`](https://github.com/fprime-community/fprime-samd), the F´ community's
  library for the Microchip SAMD21. Its drivers are in the catalog, and `init` is enough;
- one [with drivers of its own](#a-project-with-its-own-drivers), for a SAMD21 or another
  Cortex-M. What a program without an operating system needs beside its drivers works the same, and each
  driver needs a surrogate.

[The reference project of `fprime-samd`](https://github.com/fprime-community/fprime-samd-reference) is
what this is tested with. Nothing in its simulation is filled in by hand:

```bash
git clone --recurse-submodules https://github.com/fprime-community/fprime-samd-reference
```

```bash
pip install -r fprime-samd-reference/lib/fprime/requirements.txt -r fprime-samd-reference/lib/fprime-samd/requirements.txt
```

```bash
fprime-wsts init ./fprime-samd-reference --deployment CuriosityReference --output samd-sim
```

```bash
fprime-wsts build samd-sim/wsts.yaml
```

```bash
fprime-wsts run samd-sim/wsts/CuriosityReference --gds-gui
```

The toolkit's tests of it (`tests/e2e-samd`) send commands and read events and telemetry over the
simulated UART, talk to devices on I2C and SPI, read an analog input, reset the processor by a
command, and compare two runs in stepped time byte for byte. CI runs them at the commits
`tests/release/samd.sh` names, with one component added that uses the drivers the reference does not.

## What replaces what

| Component of `fprime-samd` | In the simulation |
|---|---|
| `Samd21.RtcDriver` | `Wsts.SimSamdRtc`, the tick source: `configure(source, rate)` gives the tick's period |
| `Samd21.UsartDriver` | `Wsts.SimSamdUsart`. When it is the ground link, `init` puts a [ground relay](user-guide/manifest.md#a-ground-link-that-is-not-a-socket) on it, so the GDS connects |
| `Samd21.I2cDriver` | `Wsts.SimSamdI2c`: write, read and write-read, one at a time. The outcome comes back from the main loop |
| `Samd21.SpiDriver` | `Wsts.SimSamdSpi`, with the chip select of each port on its pin |
| `Samd21.AdcDriver` | `Wsts.SimSamdAdc`: analog input *n* is the [register](reference.md#register-blocks) at offset 4·*n* of its endpoint, in counts |
| `Samd21.GpioDriver` | `Wsts.SimGpio`, with interrupts on the edges it is configured for |
| `Samd21.DmaDriver` | `Wsts.SimSamdDma`, which does nothing. The connections of the other drivers to it are left out |
| `Samd21.ProcTime` | `Wsts.SimSamdProcTime`: the time since the last boot |

Commands, events and telemetry of the drivers stay in the dictionary. Counters of things that do not
happen here (overflows of the receiver, stalls of the bus) stay at zero.

The reset of the processor (`Samd21.SystemInfo`'s command, and a FATAL event) is a
[reboot of the simulated computer](user-guide/reboots.md), and the reset reason that flight software
reads afterwards says how it went down: `POWER_ON`, `EXTERNAL`, `WATCHDOG_TIMER` or `SYSTEM`.

`PinMux.hpp` takes its pin definitions from a header of the device. The simulated build gets a header
with those that the deployment's sources name (`PINMUX_PA22D_SERCOM5_PAD0`), with the values their
names say.

## The main loop

```c++
while (true) {
    cycler.cycle();
    asm("wfi");
}
```

Such a program is one loop, which sleeps until the next interrupt. In the simulation the interrupt is
the tick: `wfi` waits for the next one, and the work of a tick is what the loop does from one `wfi` to
the next. Pausing, stepping and the time scale work as elsewhere, and in stepped time two runs are the
same.

```yaml title="wsts.yaml"
shims: [cortex-m]
```

`init` writes this line when a source has such an instruction in inline assembly. The shim
(`Wsts/CortexM`) gives these a meaning on the host, and flight code is not changed:

| Instruction | In the simulation |
|---|---|
| `wfi`, `wfe` | Wait for the next tick |
| `cpsid`, `cpsie`, `sev`, `dsb`, `dmb`, `isb` | Nothing: there is one thread, and nothing interrupts it |
| `bkpt` | A trap, which ends the process |

Another instruction does not assemble, and the compiler names its line: guard it with
`#ifndef WSTS_SIM`. CMSIS functions (`__WFI()`, `__disable_irq()`, `NVIC_EnableIRQ()`) come from a header of the
device, and the stand-in for that header has them, `__WFI()` as `wfi`.

- **What arrives from outside** (received bytes, edges of a pin) is handed to flight software by the
  main loop at the next tick, never on another thread. The simulation's own events and telemetry come while the
  loop sleeps.
- **One tick is one pass.** Interrupts of peripherals do not wake the loop between two ticks, so what
  takes several passes (a transfer that starts another) takes as many ticks.
- **A loop that never sleeps** waits for the next tick once `Samd21.RtcDriver` has been asked for work
  100 times with none to do.
- **The program has no end.** When the run is stopped, the simulation ends between two ticks, with exit
  status 0.

## What the build changes for the host

- **Storage of Os objects.** A project may make it as small as its target allows
  (`FW_MUTEX_HANDLE_MAX_SIZE` and the like in `PlatformCfg.fpp`). The host's do not fit, so the
  simulated build uses a copy with those raised. The report lists them under "Handle sizes".
- **Heap operators.** A `main()` that defines `operator new` and `operator delete` to trap keeps them for
  its own code. The simulation and the C++ library go on using the host's.
- **Autocoders of a library**, registered in the root `CMakeLists.txt` with
  `register_fprime_build_autocoder()` (the static command dispatcher of `fprime-samd`), run in the
  simulated build too, so the simulation's commands are dispatched as flight's are.
- **Modules for the target only.** What stands below `restrict_platforms(Samd21)`, or under
  `if (FPRIME_PLATFORM STREQUAL ...)` for another platform, is not built.

The simulation's own telemetry channels are not in the static telemetry packets of `fprime-samd`; its
state is in `fprime-wsts status`. A ground link that is framed with the F´ protocol
(`Svc.FprimeDeframer`) and not the CCSDS' needs the GDS to be told; `init` writes this too:

```yaml title="wsts.yaml"
run:
  gds_args: [--framing-selection, fprime]
```

## A project with its own drivers

`init` works on such a project as well. It deals with the main loop, the handle sizes and the heap operators as
above, finds the drivers that cannot run on a workstation, and writes into the manifest what to do about each.

1. **Survey the project and start the simulation.**

    ```bash
    fprime-wsts init ./my-flight-project --deployment MyDeployment --output my-sim
    ```

2. **Write a surrogate for each driver.** `my-sim/wsts.yaml` lists the commands. Run them in `my-sim`:

    ```bash
    fprime-wsts scaffold Board.Uart
    ```

    ```bash
    fprime-wsts scaffold Board.SensorBus
    ```

    Each one builds as it is written, and the manifest names it from then on.
    [Drivers with ports of their own](user-guide/surrogates.md#drivers-with-ports-of-their-own) says what it does
    and what to check. A driver with the ports of an F´ interface (`Drv.ByteStreamDriver`, `Drv.I2c`, `Drv.Spi`,
    `Drv.Gpio`, `Drv.Tick`) can take a stock surrogate instead:

    ```yaml title="wsts.yaml"
    substitute:
      - {instance: timer, with: Wsts.SimTick, options: "mode=interrupt"}
      - {instance: comUart, with: Wsts.SimByteStream}
      - {instance: sensorBus, with: Wsts.SimI2c}
    ```

3. **Check the timer and the ground link.** The timer is the one that has to be right, since its rate is that of
    the whole simulation. `scaffold` prints a `TODO` when it could not find the rate in the arguments of the method
    that starts the timer. `init` puts the ground relay on the UART behind the ground link, also when a component of
    yours is between the two: check that `ground_relay` in the manifest names that UART.

4. **Build and run it.**

    ```bash
    fprime-wsts build wsts.yaml
    ```

    ```bash
    fprime-wsts run wsts/MyDeployment --gds-gui
    ```

    `status` should show ticks going up, and the GDS events of flight software. Then add
    [a model](user-guide/device-models.md) for each device that a test needs an answer from.

If the drivers reach the chip through one small layer of your own, a component, replace that and keep the
drivers.

Two things of such a project need nothing from you:

- **The chip's header.** Topology code that says `uart.configure(SERCOM5, PIN_PA18)` includes `sam.h` or the like.
  The simulated build gets a stand-in with the names that the deployment's sources use. It has no registers:
  code that reads or writes one is in a driver, which is replaced.
- **Ports and types in a driver's module.** Other components use them, so the module is still built, without the
  driver's own sources, also when it stands below `restrict_platforms()`. The report lists these modules.

The toolkit's tests do these steps on a copy of the reference project with an I2C, an SPI and a UART driver
and a timer whose ports are their own (`tests/release/samd-own-drivers.sh`), and send commands through
what comes out (`tests/e2e-samd-own`).

## What is not covered

- **Other chips' libraries.** Only `fprime-samd`'s drivers are in the catalog. A SAMD51, or a SAMD21 with
  Arduino's core or Microchip's ASF or Harmony, is a project with its own drivers.
- **Registers of the chip.** Code that writes to `PORT->Group[0].OUTSET.reg` has to be behind a component that is
  replaced, or guarded.
- **Interrupt timing.** No handler runs in the middle of flight code, so races between the two do not
  show.
- **What the chip limits**: flash and 32-bit types ([Fidelity](fidelity.md); `cmake.bits: 32`
  builds for a 32-bit host). The main loop takes time when the manifest says how long an ordinary tick takes on the chip:
  [Processor speed of a microcontroller](user-guide/processor.md). Its RAM and stack are counted when the manifest names the chip's program:
  [Memory of a microcontroller](user-guide/memory.md).
