# 1. Survey the Deployment

Before writing anything, find out what in your deployment touches hardware, and how it
starts. Most of it `fprime-wsts` handles on its own; the survey tells you which few things
you will have to say in the manifest.

!!! tip "Let the toolkit survey for you"

    ```bash
    fprime-wsts survey my-mission          # a checkout of your flight project
    ```

    lists, for every deployment of the project, the instances that touch hardware and what
    the generator would do with each (replaced from the catalog, kept, or yours to decide),
    which byte stream drivers are the ground link, a hub link or a device, how the
    deployment starts, and the result of a trial generation. It writes nothing.
    [`fprime-wsts init`](simulation-project.md) makes the same survey and writes starter
    manifests from it. Come back to this page to understand the answers. The
    [`wsts-configure` agent skill](agents.md) does the survey and the interview for you.

## What to look for

Work through your deployment's `Top/` directory (`topology.fpp`, `instances.fpp`, the
topology `.cpp`) and its `Main.cpp`:

- [ ] **The deployment and its topology.** The deployment directory is the one containing
      `Top/`. If `Top/` defines more than one topology, note the one to simulate. A
      topology kept in another directory (named after the deployment, say) is found from
      the deployment's `CMakeLists.txt`, or named with `topology_dir`. A deployment with no
      `Top/` that registers its topology and `main()` together (the FPP files sit beside its
      `CMakeLists.txt`) is found as it is.
- [ ] **Drivers of the standard F´ interfaces** (`Drv.LinuxI2cDriver`, `Drv.LinuxSpiDriver`,
      `Drv.LinuxGpioDriver`, `Drv.PosixUartDriver`, `Drv.LinuxUartDriver`,
      `VxWorksDrv.VxWorksUartDriver`, those of [`fprime-zephyr`](../zephyr.md) and [`fprime-samd`](../samd.md)). These are replaced automatically from the catalog.
      Note what device sits behind each, because that device needs a model.
- [ ] **The tick source.** `Svc.LinuxTimer`, `VxWorksSvc.VxWatchDogTimer`, `Zephyr.ZephyrRateDriver` and `Samd21.RtcDriver` are replaced
      automatically. A project component that is both clock and tick (a "time unit"
      driver) is not, and the deployment would start and then do nothing.
- [ ] **The ground link.** Usually a `Drv.TcpClient` or `Drv.TcpServer` named `comDriver`.
      Keep it real, so the GDS connects as in flight. One that is not a socket (a radio
      UART) is substituted, and a `ground_relay` carries it to the GDS.
- [ ] **Project drivers.** Components of your project that reach hardware through ports of
      their own. `init` lists a [`scaffold` command](surrogates.md#drivers-with-ports-of-their-own) for each one it
      finds. Decide per driver (see the chart below).
- [ ] **Pins that switch power.** A GPIO output that turns a sensor, an instrument or another
      computer on and off can do the same in the simulation ([Switched power](power.md)).
- [ ] **A register interface component.** A component that FPGA or SoC drivers read and
      write 32-bit registers through, and that delivers interrupts. Replace that, not the
      drivers above it.
- [ ] **How the deployment starts.** Is there a `main()`? A VxWorks kernel module has entry
      points called from a start-up script instead; the manifest will generate a `main()`.
- [ ] **Other computers.** Is there a hub, a UART or a socket to another flight computer?
      Then you are simulating a [system](systems.md).
- [ ] **Simulators you already have.** Loopback components or simulators written for
      hand-built test deployments can be [added to the topology unchanged](simulators.md).
- [ ] **Modules that will not build on a workstation.** Modules that link a vendor SDK,
      include the target's sysroot headers, or have a stub under `if (BUILD_TESTING)`. The
      [host check](build.md) finds these for you.

Configuration overrides (`register_fprime_config(CONFIGURATION_OVERRIDES …)`), instances
inside library subtopologies, and platform libraries are all found and handled without
anything in the manifest.

## Choosing what to do with each hardware instance

```mermaid
flowchart TD
  q0{"Is its component<br/>in a catalog?"}
  q1{"Is it a register interface<br/>(read32 / write32 / interrupt)?"}
  q2{"Is the device protocol what<br/>you want to test?"}
  q3{"Should its commands, events,<br/>telemetry stay in the dictionary?"}
  a0["Nothing to do:<br/>replaced automatically"]:::toolkit
  a1["substitute with<br/>Wsts.SimRegister +<br/>a register model"]:::toolkit
  a2["Surrogate for the driver<br/>(fprime-wsts scaffold)<br/>+ a device model"]:::user
  a3["Surrogate for the whole<br/>device manager"]:::user
  a4["Mirror surrogate<br/>(fprime-wsts scaffold)"]:::user

  q0 -->|yes| q3
  q0 -->|no| q1
  q1 -->|yes| a1
  q1 -->|no| q2
  q2 -->|yes| a2
  q2 -->|no| a3
  q3 -->|no| a0
  q3 -->|yes| a4

  classDef flight fill:#dbeafe,stroke:#1d4ed8,color:#0b1f4d
  classDef toolkit fill:#dcfce7,stroke:#15803d,color:#052e16
  classDef user fill:#f3e8ff,stroke:#7e22ce,color:#3b0764
```

Replacing the driver is the default and usually right: everything above it runs as in
flight, and you write or reuse a device model. Replace the device manager only when its
protocol is complex and not what you are testing. [Fidelity](../fidelity.md#choosing-a-seam)
compares the options.

## The example's survey

For comparison, this is what the survey finds in the example's two computers:

=== "Payload (Linux)"

    | Found | Handled by |
    |---|---|
    | `Svc.LinuxTimer` at 20 Hz | Catalog: `Wsts.SimTick` |
    | I2C bus with an IMU (0x68) and a power monitor (0x40) | Catalog: `Wsts.SimI2c`; two models in `payload.yaml` |
    | SPI converter, serial sensor | Catalog; a loopback and a scripted model |
    | Heater pin, over-temperature switch | Project catalog: a mirror of `Drv.LinuxGpioDriver` |
    | `fpgaRegs`, a register interface of `lib/sensor-lib` | `substitute` with `Wsts.SimRegister`; a `Wsts::RegisterFile` model |
    | `Components/Imager` links a camera SDK, has a stub under `if (BUILD_TESTING)` | `cmake.stub_variants` |
    | `hubDriver` to Cdh | A system link |

=== "Cdh (VxWorks)"

    | Found | Handled by |
    |---|---|
    | No `main()`: entry points `cdhStart`, `cdhStop` | `main` in `cdh.yaml` |
    | `VxWorksSvc.VxWatchDogTimer` | Catalog: `Wsts.SimTick` |
    | `comDriver`, the ground link | `keep` |
    | A UART inside the `SensorLink` subtopology of a library | Catalog, by its qualified name `SensorLink.uart` |
    | `payloadOff`, a GPIO driver of the project that cuts Payload's power | `substitute` with `Wsts.SimGpio`; `power` of Payload in `wsts-system.yaml` |
    | A project time source | `substitute` with a simulation component, `endpoint: none` |
    | An existing serial sensor simulator component | `simulators`, `devices` |
    | `hubDriver` to Payload | A system link |

## Next

[2. Create a simulation project](simulation-project.md).
