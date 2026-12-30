# Simulators as F´ Components

Many projects already have device simulators written as F´ components, for hand-built
test deployments where a loopback stood in for the driver. They go into a generated
deployment unchanged, behind the stock surrogate, with their own commands, events,
telemetry, parameters and scheduling.

```mermaid
flowchart LR
  mgr["Flight manager<br/>SensorLib.SerialSensor"]:::flight
  sur["Flight UART instance,<br/>retyped: Wsts.SimByteStream"]:::toolkit
  bus["Wsts bus endpoint 'uart'<br/>faults, recorder, bridge"]:::toolkit
  dev["Adapter<br/>Wsts.BusByteStreamDevice"]:::toolkit
  sim["Simulator component<br/>SensorSim.SerialSensorSim"]:::user
  rg["Flight rate group"]:::flight
  gds["F´ GDS"]:::external

  mgr <-->|"Drv.ByteStreamDriver"| sur <--> bus <--> dev <-->|"Drv.ByteStreamDriver"| sim
  rg -->|"a free port"| sim
  gds <-.->|"commands, telemetry,<br/>parameters"| sim

  classDef flight fill:#dbeafe,stroke:#1d4ed8,color:#0b1f4d
  classDef toolkit fill:#dcfce7,stroke:#15803d,color:#052e16
  classDef user fill:#f3e8ff,stroke:#7e22ce,color:#3b0764
  classDef external fill:#f1f5f9,stroke:#64748b,color:#0f172a,stroke-dasharray:4 3
```

!!! question "Component or C++ model?"

    Use a **component** when the simulator exists already, when operators should command
    and observe it from the ground system, when it needs parameters, or when it is several
    components wired together. Use a [C++ model](device-models.md) when the device is
    simple and only tests talk to it: a model costs no IDs, no command dispatcher or rate
    group capacity, and no topology changes.

## What you write

### 1. The simulator

A client of the driver interface. For a serial device, the four ports of
`Drv.ByteStreamDriverClient` (`drvConnected`, `drvReceiveIn`, `drvReceiveReturnOut`,
`drvSendOut`), under any names.

### 2. Its instances, in a subtopology

The simulator, whatever it needs (a buffer manager for its transmit buffers) and one
`Wsts.BusByteStreamDevice` adapter per endpoint. A subtopology keeps it together and keeps
flight names out:

```fpp title="my-mission-sim/SensorSim/Top/SensorSim.fpp"
module SensorSim {
  # IDs above the flight IDs and inside the share that reaches this deployment (`ids`)
  instance sensorSim: SensorSim.SerialSensorSim base id 0x18000000 queue size 10
  instance sensorPort: Wsts.BusByteStreamDevice base id 0x18002000

  topology Simulator {
    instance sensorSim
    instance sensorPort
    connections Device {
      sensorPort.ready              -> sensorSim.drvConnected
      sensorPort.$recv              -> sensorSim.drvReceiveIn
      sensorSim.drvReceiveReturnOut -> sensorPort.recvReturnIn
      sensorSim.drvSendOut          -> sensorPort.$send
    }
    port schedIn = sensorSim.schedIn
  }
}
```

Give simulator instances a block of IDs that flight does not use, inside the share of IDs
that reaches this deployment. Flight software may route by ID: a `Svc.CmdSplitter` sends every
opcode from one ID up to another computer, so a command to a simulator above that line is
never answered, and nothing says why. Put the instances just above the highest flight ID and
say what the deployment's share is with `ids: [first, last]` in the manifest: `generate` stops
at a simulator instance outside it. Flight IDs never move; a collision is an error.

### 3. The manifest entries

```yaml
simulators:
  topologies: [SensorSim.Simulator]                   # whole subtopologies
  instances: []                                       # or single instances
  headers: [SensorSim/Top/SubtopologyTopologyDefs.hpp]   # for their phase code
  connections:                                        # to flight instances
    - rateGroup1Hz.RateGroupMemberOut -> SensorSim.Simulator.schedIn
devices:
  - {instance: SensorSim.sensorPort, endpoint: uart}  # the adapter is the device on 'uart'
```

A connection to a rate group's output array without a port number gets the lowest free
port; flight connections keep theirs. When all are taken, generation stops and names the
constant to raise (`ActiveRateGroupOutputPorts`), which the simulation can override for
its own build (below).

What the generator checks for you: IDs do not overlap, simulator instances lie inside the
`ids` window when the manifest gives one, health ping numbering of flight
instances does not move (simulator instances are not pinged), and the command dispatcher
has enough ports and opcode table entries.

## A rate of its own

A simulator that must run faster than any flight rate group, or at a rate that is not a
multiple of the flight tick, gets a clock from the simulation: a `Wsts.SimCycle` driving a
rate group that the simulation defines.

```fpp
instance simClock: Wsts.SimCycle base id 0x18004000
instance fastGroup: Svc.PassiveRateGroup base id 0x18005000

topology Simulator {
  instance simClock
  instance fastGroup
  instance gyroSim
  connections FastRateGroup {
    simClock.CycleOut -> fastGroup.CycleIn
    fastGroup.RateGroupMemberOut[0] -> gyroSim.schedIn
  }
}
```

```yaml
clocks:
  - {instance: SensorSim.simClock, hz: 125}
```

A clock follows **simulated** time: pause stops it with the flight rate groups, and
`set_rate` scales it. Its count does not drift, its cycles are spaced within a tick rather
than burst, and it runs on its own thread, so a slow handler delays that clock only.

## Run-time inputs

A simulator often needs a data file or a seed that the flight `main()` has no option for.
Read it from the environment in phase code, with a fallback:

```fpp
instance starSim: Sim.StarSim base id 0x18010000 {
  phase Fpp.ToCpp.Phases.configComponents """
  Sim::starSim.configure(std::getenv("SIM_STAR_CATALOGUE"));
  """
}
```

```yaml
run:
  env:
    SIM_STAR_CATALOGUE: ./data/stars.bin     # ./ or ../ : relative to the manifest
    SIM_SEED: 42
```

`fprime-wsts run` and the pytest plugin set these; `--env NAME=VALUE` (or `--wsts-env` in
pytest) overrides them for one run.

## Configuration for the simulated build

Adding instances can outgrow flight's configuration: rate group ports, command dispatcher
ports, the opcode table, parameter database entries. A configuration module in the
simulation project raises them for the simulated build only, and wins over flight's:

```cmake title="my-mission-sim/config/CMakeLists.txt"
register_fprime_config(
    CONFIGURATION_OVERRIDES
        "${CMAKE_CURRENT_LIST_DIR}/AcConstants.fpp"
        "${CMAKE_CURRENT_LIST_DIR}/CommandDispatcherImplCfg.hpp"
    INTERFACE
)
```

Add it from `library.cmake` with `add_fprime_subdirectory()`. The call must be in a
`CMakeLists.txt` of its own directory, and each file must replace one that something
earlier supplies.

## Notes

- **Parameters.** A simulator with parameters needs a parameter database, its own `Svc.PrmDb` where flight has none.
  Have the database read its file in `configComponents`, after it is configured. The phase `readParameters` runs only if
  the flight topology calls `readParameters()`, and one without a database often does not.
- **Threading.** What flight sends is delivered from inside the flight driver's `send`, on
  the sender's thread. Prefer an `async` receive port on the simulator, so delivery only
  queues. The simulator's sends reach flight on the simulator's thread, through the fault
  table.
- **Buffers.** Return received buffers on the adapter's `recvReturnIn`, as you would to a
  UART driver. A send copies, so the simulator keeps its buffer.
- **Pause.** A simulator on a flight rate group stops with it. Injection from the bridge
  still reaches flight software while paused.
- **Other buses.** Every bus kind has an adapter: `Wsts.BusByteStreamDevice` for a byte
  stream endpoint, `Wsts.BusI2cDevice`, `Wsts.BusSpiDevice` and `Wsts.BusGpioDevice` for the
  others. The bus's device interface is synchronous on all of them, so the simulator's ports
  to the adapter are synchronous and it answers from inside the call:
  - **I2C** — `sync input port transaction: Wsts.I2cDeviceTransact`, which takes the address
    and both buffers and returns the status; the simulator fills the read buffer in place.
    Set the address the device answers with `options: addr=<n>` on the `devices` entry.
    Several adapters may share one endpoint, each at its own address, and they coexist with
    `i2c` models at other addresses. A `sync input port poke: Wsts.I2cDevicePoke` takes the
    `i2c_reg_set` action; unconnected, the action reports that the device does not support it.
  - **SPI** — `sync input port transfer: Wsts.SpiDeviceTransfer`. One adapter per endpoint:
    the endpoint is the chip select.
  - **GPIO** — the adapter imports `Drv.Gpio`, so the simulator connects to it as it would to
    a real GPIO driver: `gpioWrite` drives the line towards flight software (whose interrupt
    fires on an edge), `gpioRead` reads the level flight last drove. What flight writes
    arrives on the adapter's `pinWrite` output port.
  A register endpoint takes no adapter: its device is a register model under `models`.

The example's Cdh computer has all of this: `examples/mission-sim/SensorSim/` and
`cdh.yaml`. Its Payload computer has an I2C device as an F Prime component:
`examples/mission-sim/PowerSim/` and `payload.yaml`. The
[simulator keys](../reference.md#simulator-components) and
[clocks](../reference.md#clocks) are in the reference.
