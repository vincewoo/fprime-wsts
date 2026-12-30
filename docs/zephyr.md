# Zephyr deployments

A flight project for a microcontroller that runs Zephyr, with
[`fprime-zephyr`](https://github.com/fprime-community/fprime-zephyr), is simulated on a
workstation like any other: its topology, its components and its `main()` are compiled
unchanged with the host's compiler, and what reaches the board is replaced. Zephyr itself,
its `west` workspace and its toolchain are not needed.

[F´'s reference project for Zephyr](https://github.com/fprime-community/fprime-zephyr-reference)
is what this is tested with. Nothing in its simulation is filled in by hand:

```bash
git clone https://github.com/fprime-community/fprime-zephyr-reference
git -C fprime-zephyr-reference submodule update --init lib/fprime lib/fprime-zephyr
```

```bash
pip install -r fprime-zephyr-reference/lib/fprime/requirements.txt
```

```bash
fprime-wsts init ./fprime-zephyr-reference --output zephyr-sim
```

```bash
fprime-wsts build zephyr-sim/wsts.yaml
```

```bash
fprime-wsts run zephyr-sim/wsts/ReferenceDeployment --gds-gui
```

The toolkit's tests of it (`tests/e2e-zephyr`) send commands and read telemetry over the
simulated UART, reboot the board by a command, and compare two runs in stepped time byte
for byte. CI runs them at the commits `tests/release/zephyr.sh` names.

## What replaces what

| Component of `fprime-zephyr` | In the simulation |
|---|---|
| `Zephyr.ZephyrUartDriver` | `Wsts.SimByteStream`. When it is the ground link, `init` puts a [ground relay](user-guide/manifest.md#a-ground-link-that-is-not-a-socket) on it, so the GDS connects. A rate group still polls `schedIn` |
| `Zephyr.ZephyrRateDriver` | `Wsts.SimTick`: `configure(ms)` is the tick's period, and each `cycle()` in the topology's loop takes one tick |
| `Zephyr.ZephyrTime` | `Wsts.SimTime` |
| `Zephyr.ZephyrI2cDriver`, `ZephyrSpiDriver`, `ZephyrGpioDriver` | `Wsts.SimI2c`, `Wsts.SimSpi`, `Wsts.SimGpio` |
| `Zephyr.ZephyrTouchReset` | `Wsts.SimTouchReset`, which does nothing: there is no USB port to be touched |

Their telemetry channels and events are not in the simulated dictionary; packets that list
the UART driver's channels are generated without them.

A `main()` that cycles the timer for ever has no way to end. When the run is stopped, the
simulation ends between two ticks, with exit status 0. A `main()` that handles SIGINT or
SIGTERM itself is left to do so.

## Code that calls Zephyr

```yaml title="wsts.yaml"
shims: [zephyr]
```

`init` writes this line when project code includes a Zephyr header without a guard. The
headers of `Wsts/Zephyr/include` are then found after each module's own, and `Wsts_Zephyr` is
linked into the deployment. They are a small part of Zephyr's API: what topologies, `main()`
and a few components call beside their drivers.

| Header | What is there |
|---|---|
| `zephyr/kernel.h` | `k_sleep`, `k_msleep`, `k_usleep`, `k_busy_wait`, `k_yield`; `K_MSEC` and the other timeouts; `k_uptime_get`, `k_uptime_ticks`, `k_uptime_seconds`, `k_uptime_delta`; tick conversions |
| `zephyr/spinlock.h` | `k_spin_lock`, `k_spin_trylock`, `k_spin_unlock` |
| `zephyr/sys/printk.h` | `printk`, which prints to standard error, in `sim.log` |
| `zephyr/sys/reboot.h` | `sys_reboot`, which [resets the simulated computer](user-guide/reboots.md) |
| `zephyr/sys/util.h` | `BIT`, `ARRAY_SIZE` and the like |
| `zephyr/device.h`, `zephyr/devicetree.h` | `DEVICE_DT_GET`, `DT_NODELABEL`, `DT_ALIAS`, `device_is_ready` |
| `zephyr/drivers/uart.h`, `gpio.h`, `i2c.h`, `spi.h` | The types a topology passes to its drivers (`gpio_dt_spec`, `spi_config`), and none of the calls |

Anything else does not compile, and that is the point at which to decide: guard the code
with `#ifndef WSTS_SIM`, or write a [surrogate](surrogate-guide.md) for the component.
`WSTS_ZEPHYR_SHIM` is defined by `zephyr/kernel.h` for code that has to tell.

What to know of it:

- **Sleeps are F´'s own** (`Os::Task::delay`): in stepped time they are simulated time.
- **The uptime is simulated time since the last boot**, in whole ticks of the simulation. It
  does not move while the simulation is paused, nor before the timer has started.
- **A device is its name.** There is no device tree: nothing checks that a node exists, every
  device is ready, and a `gpio_dt_spec` holds no pin number.
- **`CONFIG_...` macros** come from a board's configuration, which is not read. Give those
  that project code uses as `defines` in the manifest, for example
  `CONFIG_DYNAMIC_THREAD_STACK_SIZE=8192`.
- **Task priorities** are Zephyr's: 0 is the most urgent, which matters to
  [slowed tasks](user-guide/control.md#slow-tasks).

## What the project's CMake is read for

`register_fprime_zephyr_deployment()` registers a deployment as
`register_fprime_deployment()` does, and so does any other
`register_fprime_<platform>_deployment()`. A plain `set(FPRIME_... <value>)` before it, which the
framework reads (`FPRIME_TLM_PACKETIZER_OMIT_LIST`), is set in the simulated build too.

Flight tables are sized for the board. The command dispatcher's is usually too small for the
simulation's commands as well; `init` then writes a copy of `CommandDispatcherImplCfg.hpp` with a
larger one, for the simulated build only. A deployment that uses telemetry packets omits the
simulation's own channels from them; its state is in `fprime-wsts status`.

## What is not covered

- **Components that call Zephyr's driver, sensor, file system or network APIs themselves**
  (`zephyr/drivers/sensor.h`, `zephyr/fs/fs.h`). `survey` marks them "decide". Replace the
  component, or guard the calls.
- **Kernel objects**: threads, semaphores, message queues, work queues, timers and
  interrupts of Zephyr's own. F´'s (`Os::Task`, `Os::Queue`, `Os::Mutex`) work as everywhere.
- **`Zephyr.LoRa` and `Zephyr.ZephyrADCDriver`** have no surrogate in the catalog.
- **What the board limits**: memory, stack sizes, flash, processor speed and 32-bit types
  ([Fidelity](fidelity.md); `cmake.bits: 32` builds for a 32-bit host).
- **Other microcontroller platforms** (Arduino, STM32) have drivers of their own, which the catalog
  does not have yet. For the SAMD21 without Zephyr, see [SAMD21 deployments](samd.md).
