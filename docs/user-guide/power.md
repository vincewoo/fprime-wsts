# Switched power

Flight software often switches the power of what is around it: it turns an instrument on when it is
needed, cycles a sensor that has stopped answering, or cuts the power of another computer. In the
simulation, a **supply** is what a GPIO pin of flight software switches, and it powers devices of the
deployment, or a whole computer of the system.

A device without power does not answer, and it **loses its registers**. When its power returns, it is
as it was at the start of the run. A driver that configures its sensor only at start-up fails then,
as it does on the bench.

## Devices on a supply

In the deployment's manifest:

```yaml
power:
  - name: imuRail          # the supply's name in commands, telemetry and tests
    switch: imuPower       # the GPIO endpoint that switches it
    on_when: high          # the level of the pin that switches it on: high (default) or low
    settle_ms: 50          # simulated milliseconds until its devices answer (default 0)
    devices: [imu]
```

`devices` names what the supply powers, each of them:

- a model under `models`;
- a simulator under `devices`, with the component behind it;
- an endpoint: everything on it, also a device that a test serves.

A device has one supply. On an I2C bus the others go on answering: a supply that powers `imu` leaves
the power monitor on the same bus alone.

Without `switch`, nothing in flight software switches the supply. It is on until a test, a scenario
or a [plant](dynamics.md) switches it off.

The pin is the endpoint of the driver flight software writes to, such as `Drv.LinuxGpioDriver`. For a
GPIO driver of your own, substitute `Wsts.SimGpio` for it, as the example does with Cdh's
`BoardGpio`.

### While the power is off

| Endpoint | What flight software sees |
|---|---|
| I2C | An address error, as from an address where nothing is |
| SPI | Zeros |
| Registers | All ones, counted as a failed read; writes are lost; no interrupts |
| Byte stream | Silence; what is sent is lost |
| Packets (SpaceWire) | Nothing answers |
| GPIO input | Low |

They fail in the endpoint's traffic (`status --bus`), and are not counted as `unanswered`: that is for
addresses where the simulation has no device.

Some I2C devices hold the bus low through their input protection when their supply is off, and then
no device on that bus answers. `unpowered: jams_bus` on the supply does that.

### What a device loses

| | |
|---|---|
| Registers and state that flight software or time changed | Lost: as at the start of the run |
| Values set from outside (`model_set`, `reg_set`, `i2c_reg_set`), and what a plant gives | There when the power is back. They stand for the device's surroundings |
| Armed faults | Still armed |

A model of your own needs [`save()` and `restore()`](reboots.md#models-that-keep-what-they-hold): what
it saved at set-up is put back. If it has more to do, override `onPower(bool on)`, which is
called with `false` when the power goes and with `true` when the device answers again. A model with
neither keeps its registers, and the report's fidelity notes name it.

A simulator that is an F´ component gets the same from a public member function, called for each
component behind the adapter that has one:

```cpp
void wstsPower(bool on);  // false: forget what flight software wrote; true: it has its power back
```

## A computer on a supply

One computer of a system can switch another. In `wsts-system.yaml`, the element that is switched names
the pin:

```yaml
elements:
  payload:
    manifest: payload.yaml
    power: {switch: cdh.payloadOff, on_when: low}    # <element>.<endpoint>
```

When Cdh drives `payloadOff` high, Payload goes down with all its devices. When the pin is low again,
Payload boots after its [`boot_ms`](reboots.md#in-the-manifest). It is a power cycle, like one
that you ask for ([Reboots](reboots.md#what-a-reboot-keeps) has what is kept), and the cause is
`power switched off by cdh`. On Cdh the supply is called `payload`, after the element.

Pins are low while a computer starts. So choose `on_when` as the board does: with `low`, the
other computer has its power from the start and keeps it while Cdh reboots. With `high`, it goes down
whenever Cdh does, and it is off until Cdh's flight software switches it on: its first boot is then
number 2.

`wsts_system.down()` lists the computers that are off. `fprime-wsts run`, the pytest plugin and a
`with SystemSimulation(…)` switch computers; elements that you started one by one are not switched.

## Switch it in a test

Send the flight command that drives the pin, or switch the supply itself:

```python
wsts_system["payload"].power_set("imuRail", "off")     # whatever the pin says
wsts_system["payload"].power_set("imuRail", "auto")    # as the pin says again
wsts_system["cdh"].power_set("payload", "off")         # another computer
wsts_system["payload"].power()                         # {"imuRail": "settling"}
```

| From | |
|---|---|
| A scenario | `{"tick": 200, "op": "power_set", "supply": "imuRail", "state": "off"}`; in a system scenario with `"element"` |
| The GDS | `<Deployment>.wstsEndpoints.POWER_SET` with the supply from a list, or `wstsControl.POWER_SET` with its name |
| The command line | `fprime-wsts ctl <dir> power_set supply=imuRail state=off` |
| An agent | the MCP `power` tool |

A supply that is held `on` or `off` stays so over a reboot, as an armed fault does.

The event `SupplySwitched` says that a supply went on or off and why (`imuPower low`, `held off`). The
channel `wstsTlm.<supply>_Powered` holds what it is now, and `fprime-wsts status` prints it.

## A plant that switches a supply

A [plant](dynamics.md) such as a battery model can take a supply away:

```yaml
dynamics:
  - name: battery
    outputs:
      bus_voltage: {supply: imuRail, above: 4.5}
```

The supply is on when its pin says so **and** the plant feeds it. `power_set` overrides both.

## Repeatability

In stepped time and in lockstep a supply switches at the point of the run where flight software drives
the pin, and `settle_ms` is simulated time, so two runs record the same bytes. A computer is switched
between two instants of the run.

## Limits

- **Power is there or it is not.** Inrush, brown-out voltages, the load on a supply, and
  current through the data lines of a device that is off are not simulated.
- **A plant cannot cut the power of a computer that no other computer switches.** For that, use
  [`reboot`](reboots.md) at the time you choose.
- **In real time a computer that is switched goes down about 20 ms after the pin changes**, since the
  process that runs the system looks at the pins that often. An off and on that is shorter is not
  missed: the computer is power-cycled.
- **A run in which a computer was switched off cannot be [snapshotted](snapshots.md) afterwards**, as
  after any reboot. Switching devices is no obstacle.
