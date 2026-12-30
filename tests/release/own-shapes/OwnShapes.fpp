@ Drivers of a project's own in shapes that `fprime-wsts scaffold` has to understand: python/tests/test_scaffold.py
@ reads what it writes for each, and tests/release/samd-own-drivers.sh compiles it
module Shapes {

  enum BusStatus { OK, BUSY, NO_ACK, BUS_ERROR }
  enum Chip { FLASH, RADIO }
  port RegRead($address: U8, offset: U16, ref data: Fw.Buffer) -> BusStatus
  port RegWrite($address: U8, offset: U16, ref data: Fw.Buffer) -> BusStatus
  port Start($address: U8, ref $write: Fw.Buffer, ref $read: Fw.Buffer)
  port Done(ref $write: Fw.Buffer, ref $read: Fw.Buffer, status: BusStatus)
  port Transfer(chip: U8, ref tx: Fw.Buffer, ref rx: Fw.Buffer) -> bool
  port Bytes(ref data: Fw.Buffer, status: BusStatus)
  port Give(ref data: Fw.Buffer)
  port Poll -> bool
  port SetPin($high: bool)
  port GetPin -> Fw.Logic
  port Edge(level: Fw.Logic)
  port Beat(count: U32)
  port Convert(channel: U8, ref value: U16) -> BusStatus

  @ Answers within the call, and puts the number of a register in front
  passive component RegisterI2c {
    guarded input port readRegister: RegRead
    guarded input port writeRegister: RegWrite
  }

  @ Nothing asks it for work: it reports from its interrupt handler. Its name says nothing
  passive component Sensors {
    sync input port i2cStart: Start
    output port i2cDone: Done
    sync input port i2cRead: Start
    output port i2cReadDone: Done
  }

  @ Two buffers, and a chip by its number
  passive component SpiMaster {
    guarded input port transfer: Transfer
  }

  @ Buffers from a manager, a status with what is received, and no poll
  passive component Radio {
    sync input port $send: Give
    output port sendDone: Bytes
    output port $recv: Bytes
    output port allocate: Fw.BufferGet
    output port deallocate: Fw.BufferSend
  }

  @ Flight software comes for the bytes
  passive component PolledUart {
    sync input port $write: Give
    sync input port $read: Bytes
    sync input port run: Svc.Sched
  }

  passive component Pin {
    sync input port $set: SetPin
    sync input port $get: GetPin
    output port changed: Edge
  }

  @ Ticks from its interrupt handler, at a rate that nothing here says
  passive component Heart {
    output port beat: Beat
    output port cycle: Svc.Cycle
  }

  @ Of no kind that there is
  passive component Converter {
    sync input port convert: Convert
    sync command CALIBRATE opcode 0
    command recv port cmdIn
    command reg port cmdRegOut
    command resp port cmdResponseOut
  }

  @ Work in a handler of its own thread
  active component QueuedI2c {
    async input port start: Start
    output port done: Done
    sync input port poll: Poll
  }

}
