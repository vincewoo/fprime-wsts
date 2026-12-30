module Wsts {

  @ Simulation surrogate for Samd21.I2cDriver of fprime-samd. A transaction is made on the WSTS bus
  @ endpoint this instance is bound to when it is asked for, and its completion delivered in the main loop.
  @ Its commands, events and telemetry are the driver's.
  passive component SimSamdI2c {

    @ Start a write
    sync input port write: [Samd21.I2cClientPorts] Drv.I2cRequest

    @ Start a read
    sync input port read: [Samd21.I2cClientPorts] Drv.I2cRequest

    @ Start a write followed by a read
    sync input port writeRead: [Samd21.I2cClientPorts] Drv.I2cWriteReadRequest

    @ The outcome of a write
    output port writeComplete: [Samd21.I2cClientPorts] Drv.I2cCallback

    @ The outcome of a read
    output port readComplete: [Samd21.I2cClientPorts] Drv.I2cCallback

    @ The outcome of a write and read
    output port writeReadComplete: [Samd21.I2cClientPorts] Drv.I2cWriteReadCallback

    match writeComplete with write
    match readComplete with read
    match writeReadComplete with writeRead

    @ Port for requesting the current time
    time get port timeCaller

    import Fw.Event

    import Fw.Channel

    import Fw.Command

    @ Port for periodically writing telemetry
    sync input port reportTelemetryIn: Svc.Sched

    @ Delivers completions. Called by the main loop
    sync input port activeIn: Svc.ActiveSched

    event I2cBusError(sercom: Samd21.SercomKind, err: Samd21.I2cDriver.I2cError) \
      severity warning low \
      id 0 \
      format "{} I2C Master error: {}" \
      throttle 10

    event UnexpectedInterrupt(sercom: Samd21.SercomKind, err: Samd21.I2cDriver.I2CInterrupt) \
      severity warning high \
      id 1 \
      format "I2C {} raised a {} interrupt in an expected IDLE state" \
      throttle 5

    event InvalidDmaReply(
                           sercom: Samd21.SercomKind
                           $channel: Samd21.I2cDriver.DmaChannel
                           expected: Samd21.I2cDriver.DmaChannel
                         ) \
      severity warning high \
      id 2 \
      format "I2C {} got a DMA reply from {} while expecting a reply from {}" \
      throttle 5

    event StalledTransactionRecovered(
                                       sercom: Samd21.SercomKind
                                       stuckState: U8
                                       intflag: U8
                                       status: U16
                                     ) \
      severity warning high \
      id 3 \
      format "I2C {} recovered a stalled transaction in state {}: INTFLAG=0x{x} STATUS=0x{x}" \
      throttle 5

    @ Running count of bus errors reported by this I2C peripheral
    telemetry BusErrorCount: U32 id 0

    @ Current I2c bus state
    telemetry BusState: Samd21.I2cDriver.I2cBusState id 1

    @ Is the host holding the SCL waiting on the software/DMA
    telemetry ClockHold: bool id 2

    @ Did the client ACK the read address or NACK?
    telemetry ReceiveNotAcknowledged: bool id 3

    @ I2C Bus interrupt bit flags
    telemetry DeviceOnBus: Samd21.I2cDriver.DeviceOnBusFlag id 4

    @ Running count of stalled transactions force-recovered by the watchdog
    telemetry StallRecoveryCount: U32 id 5

    @ Clear the [BusErrorCount] channel and re-arm the throttled warning events
    sync command CLEAR_ERRORS opcode 0

  }

}
