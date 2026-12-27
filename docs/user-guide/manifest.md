# 3. Write the Manifest

The manifest says what the topology cannot: what to keep real, what answers behind each
bus, and how to start a deployment that has no `main()`. This page builds one up in the
order you usually need the keys. Every key is in the
[manifest reference](../reference.md#manifest-wstsyaml).

## Start minimal

```yaml title="wsts.yaml"
project: flight/my-mission            # the flight project, relative to this file
deployment: MyDeployment
topology: MyDeployment.MyDeployment   # only if Top/ has several
topology_dir: MyDeployment            # only if the topology is not in Top/ (found by itself when the deployment's CMakeLists.txt adds one directory with a topology, or when the topology is in the deployment's own directory)
```

With only this, `generate` replaces every instance whose component is in the
[built-in catalog](../reference.md#surrogate-catalog) and keeps everything else.

!!! tip "Completion and checking in your editor"

    The repository has JSON Schemas for both manifest files. With the YAML language server
    (the YAML extension of VS Code, and most other editors), a first line such as

    ```yaml
    # yaml-language-server: $schema=https://raw.githubusercontent.com/vincewoo/fprime-wsts/main/schemas/wsts.schema.json
    ```

    gives completion of keys, their descriptions, and a mark on a misspelt one while you
    type (`wsts-system.schema.json` for a system manifest). Manifests written by
    `fprime-wsts init` have the line. `generate` checks the same things and more: an unknown
    key is an error that names the key that was probably meant.

## Keep the ground link real

The GDS should connect to the simulated deployment exactly as it does to flight: through
the deployment's own communication stack. Keep the ground link driver:

```yaml
keep: [comDriver]
```

`keep` exempts an instance from substitution. A TCP ground link is not in the catalog
anyway, but listing it documents the decision and protects it if a catalog later learns
to replace it.

### A ground link that is not a socket

A radio behind a UART cannot be kept: its driver needs the hardware. Replace only the
driver, or the register interface component under it, and let a ground relay carry the
bytes on its endpoint to the GDS:

```yaml
substitute:
  - instance: radioUart
    with: Wsts.SimByteStream
    endpoint: radio
ground_relay:
  endpoint: radio
```

The radio manager, framer and deframer above it run as in flight, and the GDS reads what
the flight framer writes (say how it frames in `run.gds_args`). `fprime-wsts run --gds`
connects the two; without a GDS the relay drops downlink. What the GDS sends is applied as
an action, so it is recorded and journaled, and in stepped time it falls between two ticks.

When flight software does not hand the ground's bytes to a byte stream driver (a DMA engine
behind a register interface component, a radio with a command protocol of its own), a model
of that hardware stands between: it is the device on the hardware's endpoint, and the
relay's flight side on an endpoint of its own.

```yaml
ground_relay:
  endpoint: radioGround
  model: radio            # a model of `models`; it is given `ground_endpoint` and opens a Wsts::GroundPort
```

The example's `cdh-radio.yaml` does this with a transparent transceiver,
`mission-sim/Models/Transceiver`.

The relay can also stand for the link: its data rates and when the station is in view, in
simulated time. Bit errors are faults on the endpoint.

```yaml
ground_relay:
  endpoint: radio
  uplink_bps: 2400          # bits a second; 0 or none: no limit
  downlink_bps: 64000
  passes: {period: 5400, duration: 600}   # or a list of [start, end] seconds
```

All of these can be changed while a run is up (`fprime-wsts ctl <dir> model_set
model=ground_relay key=passes value=...`), and bit errors armed with `fault_set
endpoint=radio kind=bit_errors arg=100000` (a bit error rate of 1e-5). Details:
[Ground relay](../reference.md#ground-relay).

## Name instances

Wherever a manifest names an instance (`keep`, `substitute`, the ends of a system link) it
may give:

- the **qualified** FPP name, which always works: `MyDeployment.radioUart`,
  `SensorLink.uart`;
- the **base name** or any trailing part, when exactly one instance ends with it: `uart`.

Instances of imported subtopologies are named by their own module (`SensorLink.uart`), not
the deployment's. An ambiguous name is an error that lists the candidates.

## One manifest for several flight branches

A manifest written for one flight branch can be used on another that lacks some of the
instances it names. When a flight name is not in the topology, `generate` leaves out what
depends on it, warns, and lists what it left out under `skipped` in the report (and in a
"Left out" section of `wsts-report.md`):

| The manifest names | Left out when |
|---|---|
| an instance under `keep` or `substitute` | the instance is not in the topology |
| a model (`models`) | its endpoint is not there: the instance it is named after is missing |
| a device (`devices`) | its endpoint is not there. The simulator it puts on the bus goes with it: the subtopology it is part of, or the instance under `simulators.instances`, with the connections, devices and clocks of that simulator, and `simulators.headers` once no simulator is left |
| a connection (`simulators.connections`) | its flight end is not in the topology |
| a link of a [system](systems.md#the-system-manifest) | either end is not in its element |
| a piece of `setup.code` | a name it `requires` is not there (below) |

The result is what the manifest would give with those entries taken out by hand. Names the
simulation project owns (simulators, surrogates, models' classes) are never left out: a
missing one is an error, as before.

A typo in a flight name is therefore a warning (with "did you mean"), not an error. Two ways
to make a name necessary again:

```yaml
requires:                     # generation fails if one of these is not in the topology
  - sensorMgr
  - {component: Vendor.SensorUart}   # met by any instance of the component
```

and `fprime-wsts generate --strict`, which turns everything that would be left out into the
error it was before: use it in the CI of the branch the manifest is written for.

`setup.code` is C++, which the generator cannot read, so code that uses a simulator that may
be left out says so. Write `setup.code` as a list of pieces; a piece with `requires` is kept
only when every name it lists is a flight instance of the topology or a simulator that was not
left out:

```yaml
setup:
  headers: [Sim/Sched/Sched.hpp]
  code:
    - |
      // Always run
      Wsts::Dma::addRegion(...);
    - requires: [sensorUartDriver, Sim.Sensor]
      code: |
        // The sensor simulator's scheduler follows the model timer
        Sim::sensorSched.setTimeSource([]() { return model_timer.timeNs(); });
```

The pieces are joined in order, each on lines of its own; a list that keeps every piece gives
the same code as the text written as one block.

A test that needs what may be left out marks it, and is skipped on a branch without it
([Testing](testing.md#fixtures)):

```python
@pytest.mark.wsts_requires("sensorUartDriver")
def test_sensor_reading(fprime_test_api, wsts): ...
```

## Substitute what the catalog does not know

`substitute` makes explicit choices, and wins over the catalog:

```yaml
substitute:
  - instance: radioUart            # one instance...
    with: Wsts.SimByteStream
    endpoint: radio                # bus endpoint name; default: the instance's base name
    options: "chunk=256"           # passed to the surrogate's wstsBind()
  - component: Board.RegisterInterface   # ...or every instance of a component
    with: Wsts.SimRegister
```

Common cases:

| You have | Write |
|---|---|
| A project register interface component | `with: Wsts.SimRegister`, and a `kind: register` model ([Register blocks](registers.md)) |
| A project driver or manager with its own ports | `with:` your project surrogate ([Writing surrogates](surrogates.md)), or list it in your catalog |
| A replacement that talks over F´ ports only | `endpoint: none` |
| A surrogate whose port names differ | `ports: {flightName: surrogateName}`; an empty value drops the connection |
| Two substituted instances with the same base name | `endpoint:` on one of them |

## Put models behind the buses

Each substituted driver is a bus endpoint. Without a model behind it, an I2C transaction
gets an address error and a register read returns all ones. Attach models:

```yaml
models:
  - name: imu                      # used by model_set / MODEL_SET
    class: Wsts::RegisterMapI2c    # a stock model, or your own class
    endpoint: i2cBus
    kind: i2c                      # bytestream | i2c | spi | gpio | register | packet | none
    address: 0x68                  # i2c only
    params: {"0x75": "0x68"}       # each becomes model.set(key, value) at start-up
  - name: gps
    class: Wsts::ScriptedByteStream
    endpoint: gpsUart
    kind: bytestream
    params: {text: "$GPGGA,...\n", period: "10"}
```

A register of the stock register models can also be a signal that changes with simulated
time (`"0x02": "sine(offset=1400, amplitude=50, period=20) as u16be"`), and each register they
are given is a telemetry channel too. `fprime-wsts new-model` starts a model of your own and
adds it here.

[Device models](device-models.md) lists the stock models and shows how to write your own.

## Start a deployment that has no `main()`

A Linux deployment's `Main.cpp` is compiled unchanged. A deployment started by the target
OS (a VxWorks downloadable kernel module, for example) has entry points instead. Generate
a Linux `main()` that calls them:

```yaml
main:
  generate: true
  declarations: |
    extern "C" int cdhStart(const char* hostname, int port, int hubPort);
    extern "C" void cdhStop();
  start: cdhStart(hostname, port, 50050)   # hostname and port come from -a and -p
  stop: cdhStop()
```

`start` is any C++ expression, so other arguments of the entry point are written into it.

## Ticks, the bridge and the control component

```yaml
bridge: tcp:50100     # tcp:<port> | tcp:<host>:<port> | unix:<path> | none
tick_hz: 10           # only used when no tick source was substituted
control:              # or `control: none` to leave wstsControl out
  base_id: 0x10030000 # default: the first 0x1000 block above all flight IDs
```

The `wstsControl` instance is added above every flight ID, so flight IDs never move. Give
each deployment you run at the same time its own bridge port.

## A complete example

The example's Payload computer, slightly shortened:

```yaml title="examples/mission-sim/payload.yaml"
project: ../mission
deployment: Payload

catalogs: [wsts-catalog.yaml]        # (1)!

substitute:
  - instance: fpgaRegs               # (2)!
    with: Wsts.SimRegister

models:
  - {name: imu, class: Sim::ImuModel, header: Models/ImuModel.hpp,
     endpoint: i2cBus, kind: i2c, address: 0x68}                     # (3)!
  - {name: power, class: Wsts::RegisterMapI2c, endpoint: i2cBus, kind: i2c,
     address: 0x40, params: {"0x02": "0x6D 0x60", "0x04": "0x01 0xF4"}}
  - {name: adc, class: Wsts::LoopbackSpi, endpoint: spiBus, kind: spi}
  - {name: fpga, class: Wsts::RegisterFile, endpoint: fpgaRegs, kind: register,
     params: {"reg.0x00": "0xF00D0001", "mask.0x00": "0",
              "irq.number": "1", "irq.period": "20", "irq.status": "0x04"}}
  - {name: tempSensor, class: Wsts::ScriptedByteStream, endpoint: sensorUart,
     kind: bytestream, params: {text: "$TEMP,21.5\n", period: "20"}}

cmake:
  stub_variants: [Components/Imager] # (4)!
  cxx_flags:
    lib/sensor-lib/SensorLib/Units: ["-include cstring"]
  include_early: [host.cmake]
  depends: [Models]                  # (5)!

bridge: tcp:50101
```

1. The project's own catalog: a mirror surrogate for the GPIO driver, searched before the
   built-in catalog.
2. A register interface component of a library. No catalog knows it, so it is named here.
3. Two devices on one I2C bus, at different addresses: a project model and a stock one.
4. Host bridges, explained in [step 5](build.md).
5. The module that holds the project model, for the generated set-up that creates it.

Nothing here names the timer, I2C, SPI, UART or GPIO drivers: the catalogs replace them.

## Next

[4. Generate and read the report](generate.md).
