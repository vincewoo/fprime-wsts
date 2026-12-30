module Wsts {

  @ Kind of fault applied to transactions on a WSTS bus endpoint
  enum SimFaultKind : U8 {
    DROP = 0      @< Discard the data or write; I2C and SPI transactions and register reads fail
    CORRUPT = 1   @< XOR every byte with the low 8 bits of arg; a register value with all of arg
    DELAY = 2     @< Hold the transaction for arg milliseconds
    DUPLICATE = 3 @< Deliver byte stream data, or a register interrupt, twice
    ERROR = 4     @< Return driver status arg to flight software
    STUCK = 5     @< Reads return arg; writes are ignored
    BIT_ERRORS = 6 @< Byte streams and packets: flip a bit every arg bits on average
    BURST_ERRORS = 7 @< Byte streams and packets: replace 1 to 16 bytes every arg bytes on average
    SLOW = 8      @< A task (endpoint task:<name> or task:*): each message costs arg microseconds
    FULL = 9      @< Files (endpoint file:<path>, * for any characters): arg more bytes fit
    CUT_OFF = 10  @< Files: the computer is reset when arg more bytes are written
    UNSYNCED = 11 @< Files: a reset loses what was written and not synced
  }

  @ Direction a fault applies to
  enum SimFaultDir : U8 {
    BOTH = 0
    TO_DEVICE = 1 @< Flight software to device
    TO_FLIGHT = 2 @< Device to flight software
  }

  enum SimRunState : U8 {
    RUNNING = 0
    PAUSED = 1
  }

  enum SimScenarioState : U8 {
    IDLE = 0
    LOADED = 1
    RUNNING = 2
    COMPLETED = 3
    FAILED = 4
  }

  @ How a scenario or recording is replayed
  enum SimReplayMode : U8 {
    STIMULUS = 0  @< Re-apply actions against the live device models
    RESPONSES = 1 @< Also replay recorded device responses, bypassing the models
  }

  @ What a reboot asked for from the ground takes the power from
  enum SimRebootKind : U8 {
    POWER_CYCLE = 1 @< The computer and its devices: device models start afresh
    RESET = 2       @< Nothing: the computer starts again, and its devices keep their registers
  }

  @ Why the simulated computer booted
  enum SimBootKind : U8 {
    POWER_ON = 0    @< The first boot of the run
    POWER_CYCLE = 1 @< Asked for: the computer and its devices lost their power
    RESET = 2       @< Asked for: the computer alone was reset
    WATCHDOG = 3    @< A watchdog was not serviced in time
    SOFTWARE = 4    @< Flight software called reboot()
    CRASH = 5       @< It ended by itself: a failed assert, a signal, exit()
  }

  @ What a supply of the simulation does (docs/user-guide/power.md)
  enum SimPowerState : U8 {
    AUTO = 0 @< It is on or off as the pin that switches it says
    ON = 1   @< On, whatever the pin says
    OFF = 2  @< Off, whatever the pin says
  }

  @ Command, telemetry and event front end of the WSTS simulation control core.
  @ Wired into simulated deployments automatically; never part of a flight topology.
  @
  @ String arguments are limited by the project's FW_CMD_STRING_MAX_SIZE (40 characters
  @ by default), whatever size is declared here. File arguments may therefore be given
  @ relative to the directory in the WSTS_DIR environment variable, and longer payloads
  @ are better sent through the bridge or a scenario file.
  active component SimControl {

    # ----------------------------------------------------------------------
    # Standard ports
    # ----------------------------------------------------------------------

    command recv port cmdIn
    command reg port cmdRegOut
    command resp port cmdResponseOut
    event port logOut
    text event port logTextOut
    telemetry port tlmOut
    time get port timeCaller

    @ Raised by the simulation tick to publish telemetry and pending events
    internal port tickNotify() drop

    # ----------------------------------------------------------------------
    # Commands: simulation run control
    # ----------------------------------------------------------------------

    @ Stop advancing simulation time; flight rate groups stop cycling
    async command SIM_PAUSE opcode 0x00

    @ Resume advancing simulation time
    async command SIM_RESUME opcode 0x01

    @ Set the simulation time scale relative to the wall clock
    async command SIM_SET_RATE(
      rate: F32 @< 1.0 is real time; 2.0 runs twice as fast
    ) opcode 0x02

    @ Choose how simulation time advances
    async command SIM_SET_STEPPED(
      stepped: bool @< True: a tick is taken when the last one is finished. False: ticks follow the wall clock
    ) opcode 0x04

    @ Advance simulation time by a number of ticks, then pause
    async command SIM_STEP(
      ticks: U32 @< Ticks to run for, counted from the current tick
    ) opcode 0x03

    @ Reboot this simulated computer: it goes down when the tick is finished, and boots again
    async command SIM_REBOOT(
      kind: SimRebootKind
    ) opcode 0x05

    # ----------------------------------------------------------------------
    # Commands: fault injection
    # ----------------------------------------------------------------------

    @ Arm a fault on a bus endpoint, a task or files of flight software
    async command FAULT_SET(
      endpoint: string size 40 @< Bus endpoint name, task:<name> or file:<path>
      kind: SimFaultKind
      direction: SimFaultDir
      arg: U32 @< Mask, milliseconds, status, stuck value or mean distance between errors, depending on kind
      count: U32 @< Number of transactions to affect; 0 for no limit
      ticks: U32 @< Simulation ticks until the fault expires; 0 for no limit
    ) opcode 0x10

    @ Clear the faults on one endpoint, or on all endpoints with "*"
    async command FAULT_CLEAR(
      endpoint: string size 40
    ) opcode 0x11

    # ----------------------------------------------------------------------
    # Commands: direct input/output injection
    # ----------------------------------------------------------------------

    @ Deliver bytes, given in hex, to flight software as if received from the device
    async command INJECT_BYTES(
      endpoint: string size 40
      data: string size 200 @< Hex digits, e.g. 24475047
    ) opcode 0x20

    @ Deliver a packet, given in hex, to flight software as if received from the network
    async command INJECT_PACKET(
      endpoint: string size 40
      data: string size 200 @< Hex digits of the whole packet, e.g. 2001A5
    ) opcode 0x27

    @ Deliver a text string to flight software as if received from the device
    async command INJECT_TEXT(
      endpoint: string size 40
      $text: string size 200
    ) opcode 0x21

    @ Drive a GPIO input pin
    async command GPIO_FORCE(
      endpoint: string size 40
      level: Fw.Logic
    ) opcode 0x22

    @ Set a register of a simulated I2C device
    async command I2C_REG_SET(
      endpoint: string size 40
      addr: U32 @< I2C device address
      $reg: U8
      value: U8
    ) opcode 0x23

    @ Set a register of a simulated register block, without a flight write
    async command REG_SET(
      endpoint: string size 40
      offset: U64 @< Byte offset of the register in the block
      value: U64
    ) opcode 0x25

    @ Raise an interrupt of a simulated register block
    async command IRQ_RAISE(
      endpoint: string size 40
      number: U32 @< Interrupt number handed to flight software
    ) opcode 0x26

    @ Set a parameter of a device model
    async command MODEL_SET(
      model: string size 40
      key: string size 40
      value: string size 120
    ) opcode 0x24

    @ Damage a file of flight software, as it is stored
    async command FILE_CORRUPT(
      path: string size 200 @< As flight software names it
      offset: I32 @< Of the first byte; negative: from the end
      count: U32 @< Bytes to change
      mask: U8 @< Each is XORed with it
    ) opcode 0x29

    @ Cut a file of flight software off, as it is stored
    async command FILE_TRUNCATE(
      path: string size 200 @< As flight software names it
      $size: U32 @< Bytes that are left
    ) opcode 0x2A

    @ Switch a supply of the simulated devices, or of another computer that this one powers
    async command POWER_SET(
      supply: string size 40
      $state: SimPowerState
    ) opcode 0x28

    # ----------------------------------------------------------------------
    # Commands: scenarios and recording
    # ----------------------------------------------------------------------

    @ Load a scenario or recording file
    async command SCENARIO_LOAD(
      path: string size 200
      mode: SimReplayMode
    ) opcode 0x30

    @ Start the loaded scenario at the current tick
    async command SCENARIO_START opcode 0x31

    @ Stop the running scenario
    async command SCENARIO_STOP opcode 0x32

    @ Start recording bus traffic and simulation actions to a file
    async command RECORD_START(
      path: string size 200
    ) opcode 0x33

    @ Stop recording
    async command RECORD_STOP opcode 0x34

    # ----------------------------------------------------------------------
    # Events
    # ----------------------------------------------------------------------

    event SimPaused(tick: U32) \
      severity activity high id 0x00 \
      format "Simulation paused at tick {}"

    event SimResumed(tick: U32) \
      severity activity high id 0x01 \
      format "Simulation resumed at tick {}"

    event SimRateSet(rate: string size 20) \
      severity activity high id 0x02 \
      format "Simulation time scale set to {}"

    @ The simulated computer has booted again and joined the run at the current simulated time
    event SimBooted(boot: U32, cause: string size 80) \
      severity warning high id 0x03 \
      format "Simulated computer booted again: boot {}, {}"

    event FaultArmed(faultId: U32, endpoint: string size 40, kind: string size 20, arg: U32) \
      severity activity high id 0x10 \
      format "Fault {} armed on {}: {} arg {}"

    event FaultTriggered(faultId: U32, endpoint: string size 40, kind: string size 20) \
      severity warning low id 0x11 \
      format "Fault {} on {} first applied: {}"

    event FaultExpired(faultId: U32, endpoint: string size 40, kind: string size 20, hits: U32) \
      severity activity high id 0x12 \
      format "Fault {} on {} ({}) expired after {} applications"

    event FaultsCleared(endpoint: string size 40, count: U32) \
      severity activity high id 0x13 \
      format "Faults cleared on {}: {}"

    @ The first access of flight software that nothing answered at an address of an endpoint
    @ (no device, none at the I2C address, nothing at the register offset). Once per endpoint
    @ and address; the counts are in the bus traffic (fprime-wsts status --bus)
    event UnansweredTraffic(endpoint: string size 40, kind: string size 20, address: U64) \
      severity warning low id 0x14 \
      format "Nothing answered flight software on {} ({}) at 0x{x}: no model there"

    event Injected(endpoint: string size 40, what: string size 40, a: U32, b: U32) \
      severity activity low id 0x20 \
      format "Injected on {}: {} ({}, {})"

    @ A supply was switched on or off: its devices have power, or lost it with what they held
    event SupplySwitched(supply: string size 40, $state: Fw.On, cause: string size 80) \
      severity activity high id 0x21 \
      format "Power {}: {} ({})"

    @ Little is left of the memory of the chip that the deployment is built for (`memory` in the manifest):
    @ told once, with the functions that ran. Bytes of stack, and of heap, on that chip
    event MemoryLow($left: U32, $total: U32, calls: string size 160) \
      severity warning high id 0x22 \
      format "{} of {} bytes left for the stack in: {}"

    @ The chip does not have the memory this took: there, something else would have been overwritten
    event MemoryOverflow(missing: U32, $total: U32, calls: string size 160) \
      severity warning high id 0x23 \
      format "Out of memory: {} bytes more than the {} there are, in: {}"

    @ A pass of the main loop took longer than a tick, on the chip that `cpu` in the manifest tells the speed of: told
    @ once, with what ran in it. The loop comes late to the next tick, or not at all to some
    event MainLoopLate(took: U32, period: U32, what: string size 160) \
      severity warning high id 0x24 \
      format "A pass of the main loop took {} us, and a tick is {} us: {}"

    event ScenarioLoaded(path: string size 120, steps: U32) \
      severity activity high id 0x30 \
      format "Scenario {} loaded with {} steps"

    event ScenarioStarted(path: string size 120, steps: U32) \
      severity activity high id 0x31 \
      format "Scenario {} started, {} steps"

    event ScenarioCompleted(path: string size 120, steps: U32) \
      severity activity high id 0x32 \
      format "Scenario {} completed after {} steps"

    event ScenarioStopped(path: string size 120, step: U32) \
      severity activity high id 0x33 \
      format "Scenario {} stopped at step {}"

    event ScenarioError(message: string size 120) \
      severity warning high id 0x34 \
      format "Scenario error: {}"

    event RecordStarted(path: string size 120) \
      severity activity high id 0x35 \
      format "Recording to {}"

    event RecordStopped(lines: U32) \
      severity activity high id 0x36 \
      format "Recording stopped after {} lines"

    event ActionFailed(message: string size 120) \
      severity warning high id 0x40 \
      format "Simulation action failed: {}"

    event SimLog(message: string size 120) \
      severity activity low id 0x41 \
      format "WSTS: {}"

    # ----------------------------------------------------------------------
    # Telemetry
    # ----------------------------------------------------------------------

    @ Simulation ticks since start
    telemetry SimTicks: U64 id 0x00

    telemetry SimRunState: SimRunState id 0x01

    @ Simulation time scale relative to the wall clock
    telemetry SimTimeScale: F32 id 0x02

    @ Faults currently armed
    telemetry ActiveFaults: U32 id 0x03

    @ Total number of transactions a fault has been applied to
    telemetry FaultHits: U32 id 0x04

    telemetry ScenarioRunState: SimScenarioState id 0x05

    @ Next scenario step to execute
    telemetry ScenarioStep: U32 id 0x06

    @ Steps in the loaded scenario
    telemetry ScenarioSteps: U32 id 0x07

    telemetry Recording: bool id 0x08

    @ Transactions seen on the simulation bus
    telemetry BusTransactions: U32 id 0x09

    @ Bytes moved over the simulation bus
    telemetry BusBytes: U32 id 0x0A

    @ Transactions that returned an error status to flight software
    telemetry BusErrors: U32 id 0x0B

    @ Which boot of the simulated computer this is, from 1
    telemetry BootNumber: U32 id 0x0C

    telemetry BootKind: SimBootKind id 0x0D

    @ What the last reboot was for; empty in the first boot
    telemetry BootCause: string size 80 id 0x0E

  }

}
