# The examples

The repository has two: **Mission**, which exercises nearly everything the toolkit does, and
[**MultiDrop**](#multidrop-a-shared-serial-line), several boards on one shared serial line.

## Mission

A spacecraft with two flight computers joined by an F´ `GenericHub` over Ethernet, and its
simulation:

```
ground  <--TCP-->  Cdh (VxWorks)  <==hub over Ethernet==>  Payload (Linux)
```

| Directory | Contents |
|---|---|
| [`mission/`](mission) | The flight project. An ordinary F´ project that knows nothing about simulation; `fprime-wsts` only reads it |
| [`mission-sim/`](mission-sim) | The simulation project: the system manifest, a manifest per computer, and all simulation code. Its `wsts/Mission/` is generated and checked in, as is `wsts/CdhRadio/`, a variant of Cdh with a radio-like ground link (`cdh-radio.yaml`) |

**`Cdh`** is the command and data handling computer, a VxWorks downloadable kernel module
with no `main()`. Its rate groups are driven by a VxWorks watchdog timer. It talks to the
ground over TCP and sends commands with opcodes from `0x20000000` up through the hub to
the payload computer. Its serial temperature sensor and UART driver are not in the
deployment: they are inside the `SensorLink` subtopology of the project library
`lib/sensor-lib`, whose phase code opens the driver. The project overrides configuration
of that subtopology, of the framework and of the VxWorks platform library
(`config/project`, which adds a module of constants, `dep_config`, itself). The project's
root `CMakeLists.txt` sets the board that `lib/sensor-lib` requires and a compile
definition that both entry points check.

**`Payload`** is a Linux single-board computer with no ground link: its commands, events
and telemetry all travel through the hub. It has an IMU and a power monitor on one I2C
bus, a converter on SPI, the library's serial temperature sensor on a UART, a heater pin and an
over-temperature switch, an FPGA housekeeping block behind memory-mapped registers, a sun
sensor on a SpaceWire link, and an instrument. Its timer ticks at 20 Hz, Cdh's at 10 Hz.

### Build and run

```bash
fprime-wsts generate examples/mission-sim/wsts-system.yaml
```

```bash
fprime-wsts build examples/mission-sim/wsts/Mission
```

```bash
fprime-wsts run examples/mission-sim/wsts/Mission --gds
```

Both computers start, the hub link comes up, and one GDS commands either of them with the
merged dictionary. Each element has its own bridge: `tcp:50100` for Cdh, `tcp:50101` for
Payload. Use `--gds-gui` instead of `--gds` to get the GDS's browser GUI, whose URL the
command prints.

```bash
D=examples/mission-sim/wsts/Mission; pytest tests/e2e -p fprime_wsts.pytest_plugin --wsts-system $D --wsts-gds --dictionary $D/wsts-logs/MissionDictionary.json
```

runs the end-to-end tests against it.

`cdh-radio.yaml` is Cdh again, built on its own, with its ground link as if it were a radio
behind a UART: a ground relay carries it to the GDS.

```bash
fprime-wsts build examples/mission-sim/wsts/CdhRadio
```

```bash
D=examples/mission-sim/wsts/CdhRadio; pytest tests/e2e-radio -p fprime_wsts.pytest_plugin --wsts-deployment $D --wsts-gds --dictionary $D/build-artifacts/Linux/Cdh/dict/CdhTopologyDictionary.json
```

### Where each feature is

| Feature | In the example | End-to-end test |
|---|---|---|
| Drivers found and replaced from the surrogate catalog | Payload's timer, I2C, UART and GPIO drivers; Cdh's watchdog timer and UART | `test_payload.py`, `test_cdh.py` |
| A flight instance kept real | Cdh's ground link `comDriver` (`keep`) | every test: the GDS connects through it |
| A deployment for another OS, converted without its toolchain | Cdh (VxWorks), with a `main()` generated to call its entry points (`main` in `cdh.yaml`) | `test_cdh.py::test_watchdog_timer_surrogate_cycles_rate_groups` |
| Flight code that calls the VxWorks kernel, without guards | `Cdh/Heartbeat`: a task (`taskSpawn`), a watchdog (`wdStart`), binary and mutex semaphores, a message queue; `shims: [vxworks]` in `cdh.yaml` | `test_cdh.py` (the heartbeat tests, one in stepped time) |
| An instance inside a library subtopology | `SensorLink.uart` in `mission/lib/sensor-lib`, patched in a copy | `test_cdh.py` (the serial sensor tests) |
| Configuration overrides of the flight project | `mission/config/project`: CdhCore and SensorLink IDs, a longer downlink queue, 6 rate group ports, a 36-opcode table | `test_system.py::test_merged_dictionary_has_both_elements_and_the_project_ids` |
| A library kept for the configuration it supplies | `lib/fprime-vxworks`: `config/project` overrides its `VxWorksCfg.hpp` | Python tests (`test_flight_shapes.py`); the build |
| Flight code that includes a replaced driver's header | `SensorLink`'s `SubtopologyTopologyDefs.hpp` includes `VxWorksUartDriver.hpp` and holds a field of its baud rate type, used by the phase code; `wsts-include/` has the stand-in | the build; `test_cdh.py` (the serial sensor tests) |
| A project module that adds another | `config/project` adds `config/project/dep_config`, whose constants the overrides use | Python tests; the build |
| A flight root `CMakeLists.txt` that does more than include F´ | `set(SENSOR_LIB_BOARD …)`, without which `lib/sensor-lib` stops, and `add_compile_definitions(MISSION_VEHICLE_ID=2)`, which `Entry.cpp` and `Main.cpp` require | Python tests; the build |
| Configuration overrides of the simulation, which win over flight's | `mission-sim/config`: 10 rate group ports and an 80-opcode table, for the simulators | Python tests (`test_sim_project.py`) |
| A standalone simulation project | `mission-sim/`, with `project: ../mission` in each element manifest | all |
| Project surrogates in a catalog of their own | `Sim.SimLinuxGpio`, a mirror of `Drv.LinuxGpioDriver` (`wsts-catalog.yaml`) | `test_payload.py::test_mirror_surrogate_keeps_the_flight_dictionary` and the GPIO tests |
| A surrogate with no bus endpoint | Cdh's time source replaced by `SensorSim.SimTime` (`endpoint: none`) | `test_cdh.py::test_time_comes_from_the_surrogate_without_an_endpoint` |
| Flight software that sets its clock | `Payload.instrument.SYNC_CLOCK` calls `clock_settime`: Payload's clock and time stamps move, the workstation's do not | `test_payload.py::test_setting_the_clock_moves_flight_softwares_clock_not_the_hosts` |
| A watchdog, and flight software that restarts itself | `Wsts::Watchdog` on `watchdogPin`, serviced by `Components/Watchdog` ten times a second: `Payload.watchdog.STOP_SERVICE` has it reset the computer, `RESTART` calls `reboot()`. The devices keep their registers | `test_reboots.py::test_a_reset_leaves_the_registers_flight_software_wrote`, `test_a_missed_watchdog_resets_the_computer_and_repeats_to_the_byte` |
| A device flight software switches on and off, and that forgets its settings | `power` in `payload.yaml`: `Payload.imuSwitch.POWER` drives `imuPower`, the IMU's supply. `Components/ImuManager` configures the IMU again when it answers again | `test_power.py::test_the_imu_loses_its_settings_when_only_its_supply_is_cut` |
| A computer that switches another | `power` of `payload` in `wsts-system.yaml`: `Cdh.payloadSwitch.POWER` drives `payloadOff`, through `Cdh/BoardGpio`, a project driver on VxWorks' GPIO library that `cdh.yaml` replaces | `test_power.py::test_cdh_turns_payload_off_and_on` |
| Storage that is full, fails, or is cut off by a reset in the middle of a save | `SensorSim.prmDb` in Cdh keeps its file at `/ram0/SensorSimPrmDb.dat`: faults on `file:/ram0/*` | `test_storage.py` |
| Stock device models | `Wsts::ScriptedByteStream` (Payload's sensor) | `test_payload.py::test_flight_telemetry_comes_from_models` |
| A project device model | `Sim::ImuModel` in `mission-sim/Models`, set in g | `test_payload.py::test_project_model_takes_engineering_units` |
| A register interface component replaced, its driver kept | `fpgaRegs` (`SensorLib.RegisterInterface`, named in `payload.yaml`) becomes `Wsts.SimRegister`, written with that component's ports; `Components.FpgaMonitor` above it is flight code | `test_payload.py::test_flight_driver_reads_and_writes_the_register_block` |
| A register block with an interrupt | `Wsts::RegisterFile` on `fpgaRegs`: identity, write-1-to-clear status, a frame interrupt once a second | `test_payload.py::test_register_interrupt_is_serviced_by_flight_software`, `test_lost_and_duplicated_interrupts` |
| `MODEL_SET` with the model from a list | `Payload.wstsModels.MODEL_SET`, its `model` an enumeration of Payload's models (`WstsAdapted.PayloadModels`) | `test_payload.py::test_model_set_names_the_model_from_a_list` |
| Endpoint commands with the endpoint from a list | `Payload.wstsEndpoints`: `FAULT_SET` on `WstsAdapted.PayloadFaultTargets` (`fpgaRegs_irq` included), `GPIO_FORCE` on `PayloadGpioPins`, ... | `test_payload.py::test_commands_name_the_endpoint_from_a_list` |
| Register telemetry, and a signal of simulated time set while it runs | `wstsModelTlm.fpga_0x0000` … `fpga_0x0014`, one channel per register the manifest gives `fpga` | `test_payload.py::test_model_registers_are_telemetry` |
| Register faults, `REG_SET` and `IRQ_RAISE`, recording and replay, a register block in Python | on `fpgaRegs` and `fpgaRegs:irq` | `test_payload.py` (the register tests) |
| A mirror of the register interface | `mission-sim/Surrogates/SimRegisterInterface`, on `Wsts::RegisterSurrogate`: built, and used when `payload.yaml` names it | Python tests (`test_registers.py`); the build |
| A SpaceWire link, and an RMAP target | `spw` (`Components.SpwDriver`, a v4 driver on `Drv.PassiveBufferDriver`, named in `payload.yaml`) becomes `Wsts.SimSpaceWire`; `Components.SunSensor` reads the sun angle over RMAP from `Wsts::RmapTarget` at logical address 0xFE | `test_spacewire.py` (reads and the commands on the wire, an acknowledged write, a dropped reply, a wrong key, a node in Python) |
| Two devices on one bus | IMU at 0x68 and power monitor at 0x40 on `i2cBus` | `test_payload.py::test_two_devices_answer_on_one_i2c_bus` |
| Device simulators written as F´ components | `SensorSim.SerialSensorSim` behind Cdh's UART through `Wsts.BusByteStreamDevice` (`simulators`, `devices`), with its own command, parameter, events and telemetry; `PowerSim` behind Payload's I2C bus through `Wsts.BusI2cDevice` (`addr=0x40`), commanded from the GDS | `test_cdh.py`, `test_payload.py::test_component_device_takes_commands_from_the_gds` |
| A cycle source with a rate of its own | `SensorSim.simClock` at 125 Hz stepping `SensorSim.gyroSim` (`clocks`) | `test_cdh.py::test_fast_simulator_runs_at_its_own_rate` and the clock tests |
| A further library of the simulation | `mission-sim/lib/sim-common` (`libraries.sim`) | Python tests |
| CMake around the flight modules | `cmake.cache` (each element builds only its modules), `cmake.include` (`sim.cmake`), `cmake.depends` | Python tests; the build |
| A module that links the target's SDK, built in its stub variant | `mission/Components/Imager`: `CameraSdk.cpp` and `${SDK_ROOT}/3rdparty/lib/libcamsdk.a`, or `CameraStub.cpp` under `if (BUILD_TESTING)`; `cmake.stub_variants` in `payload.yaml` | `test_payload.py::test_stub_variant_of_the_camera_runs`; Python tests (`test_host_bridges.py`); the build |
| A library module that must keep its real variant | `mission/lib/sensor-lib/SensorLib/Units` exports `<units/convert.h>` in its real variant only, and Payload's topology code includes it: with `BUILD_TESTING` for the whole build it would not compile | the build |
| Code that needs an include the host compiler does not bring in | `Units/convert.cpp` uses `memcpy` without `<cstring>`; `cmake.cxx_flags` for that module in `payload.yaml`, for the whole build in `cdh.yaml` | the build; Python tests |
| A header of the target's sysroot | `Imager.cpp` includes `<board/revision.h>`; `mission-sim/host.cmake` (`cmake.include_early`) adds `mission-sim/host/include` | the build; `test_payload.py::test_stub_variant_of_the_camera_runs` |
| A host check before the build | `fprime-wsts check-host mission-sim/wsts-system.yaml`: clean as checked in; without `stub_variants` it lists the camera SDK's headers, library, package and file | Python tests (`test_host_bridges.py`); CI |
| Environment of the simulated deployment | `SENSOR_SIM_PROFILE` (`run.env` in `cdh.yaml`) | `test_cdh.py::test_environment_variable_reaches_the_simulator` |
| The sandbox of the files of flight software | `SensorSim.prmDb` saves `/ram0/SensorSimPrmDb.dat`; `files.sandbox: ./wsts-files` in `cdh.yaml` puts it at `wsts/Mission/cdh/wsts-files/ram0/` (relative to the generated directory), not in the log directory | `test_files.py::test_a_saved_parameter_database_lands_in_the_sandbox` |
| A system of several elements | `wsts-system.yaml`: two elements, their ID windows, the `hub` link | `test_system.py` |
| A hub with framing, over a link that merges messages as TCP does | `connections Hub` of both topologies (`Svc.ComQueue`, `Svc.FprimeFramer`, `Svc.ComStub`, `Svc.FrameAccumulator`, `Svc.FprimeDeframer`, `Svc.PassThroughRouter`); `merge_messages` of the `hub` link | `test_lockstep.py` (merged messages), `test_system.py` (failed sends) |
| A hub whose peer hangs | `Components.HubGuard`: `hubGuard` on both computers ([Framing a hub](../docs/systems.md#framing-a-hub)) | `test_system.py` (sends that time out) |
| Bursts of commands held off | `Components.CommandGate`: `cmdGate` on both computers, `payloadGate` in front of Cdh's hub ([Bursts of commands](../docs/systems.md#bursts-of-commands)) | `test_system.py` (a burst, responses that never come) |
| Faults on a link and on an element's endpoint | the `hub` link; `payload.hubDriver` | `test_system.py` |
| Pause, resume and time scale | each element, and the whole system | `test_system.py`, `test_cdh.py`, `test_payload.py` |
| Faults, injection, GPIO, I2C registers, model parameters | from the bridge and as `wstsControl` commands through the GDS | `test_payload.py`, `test_cdh.py` |
| Scenarios, recording, replay of stimulus and of device responses | Payload | `test_payload.py::test_scenario_file`, `test_record_then_replay_reproduces_the_run` |
| A device model in another process | an IMU served from Python over Payload's bridge | `test_payload.py::test_python_device_model` |
| A dynamics simulator in the loop (`dynamics`) | the thermal plant of Payload's heated panel (`mission-sim/plants/thermal.py`) on the heater pin, the serial sensor, the FPGA's temperature register and the over-temperature switch, stepped with the system in lockstep; the same plant as an FMI 2.0 FMU built from C (`plants/thermal_fmu`) | `test_dynamics.py` |
| The fidelity report | `mission-sim/wsts/Mission/<element>/wsts-report.md` | Python tests |
| A ground link that is not a socket, carried to the GDS by a ground relay, with a model between | `cdh-radio.yaml` (`wsts/CdhRadio`, a deployment of its own): Cdh's `comDriver` replaced by `Wsts.SimByteStream` on `radio`, `Sim::Transceiver` (`mission-sim/Models`) the device there and the flight side of the relay's endpoint `radioGround` (`ground_relay: {endpoint, model}`) | `tests/e2e-radio/test_ground_relay.py` (commands and telemetry, a fault on the relay's endpoint, a GDS command journaled and restored) |

## MultiDrop: a shared serial line

A flight computer and three small boards on one half-duplex serial line (RS-485-like), each
board running flight software of its own:

```
ground  <--TCP-->  Host  ==shared line==+== nodeA (address 1)
                                        +== nodeB (address 2)
                                        +== nodeC (address 3)
```

| Directory | Contents |
|---|---|
| [`multidrop/`](multidrop) | The flight project: `Host` (a framer, `MultiDrop.BusMaster`, that sends a request with a board's address and waits for the reply) and `Board` (`MultiDrop.BusResponder`, which answers its own address and ignores the rest; the address is the board identifier the factory programs) |
| [`multidrop-sim/`](multidrop-sim) | The simulation project: `wsts-system.yaml` joins the host and three elements of the one board deployment with a `kind: bus` link (the boards have no ground link: the host has `wstsNodeA`, `wstsNodeB`, `wstsNodeC`, whose commands go to each board's bridge; `tests/e2e-multidrop/test_board_commands.py`); `board.yaml` writes each board's identifier from `MULTIDROP`, which the system manifest sets per element (`env`). `models/multidrop_relay.py` is the interim way, a Python run model, for a toolkit without bus links. Its `wsts/MultiDrop/` is generated and checked in |

```bash
fprime-wsts generate examples/multidrop-sim/wsts-system.yaml
```

```bash
fprime-wsts build examples/multidrop-sim/wsts/MultiDrop
```

```bash
fprime-wsts run examples/multidrop-sim/wsts/MultiDrop --gds-gui
```

Send `Host.busMaster.PING` with an address: the board at that address answers
(`ReplyReceived`), an address nobody has times out (`ReplyTimeout`). `tests/e2e-multidrop`
checks that only the addressed board answers, a board cut off by
`fault_set("pwrbus.nodeB", "drop")` or stopped is silent while the others answer, and a
fault on `pwrbus` reaches every board.

What the examples do not show is covered by the Python tests instead: a manifest kept
inside the flight project (`test_generate.py`), `control: none`, surrogates with other
port names, `cmake.include_early`, statements of the flight root `CMakeLists.txt` that
are reported and not carried over, modules that link SDK files, the assert that
`fprime-wsts run` resolves (`test_flight_shapes.py`), and `BUILD_TESTING` set for the whole
build (`test_host_bridges.py`).
