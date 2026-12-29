module Payload {

  module Default {
    constant QUEUE_SIZE = 20
    constant STACK_SIZE = 64 * 1024
  }

  @ Messages waiting for hubQueue's task. hubGuard lets 170 messages wait, so with room for
  @ all of them and the link's status this queue cannot fill up.
  constant HUB_QUEUE_SIZE = 180

  # Every ID on this computer is at or above 0x20000000: the Cdh computer's command
  # splitter sends opcodes in that range through the hub.

  # ----------------------------------------------------------------------
  # Active component instances
  # ----------------------------------------------------------------------

  instance rateGroup10Hz: Svc.ActiveRateGroup base id 0x20001000 \
    queue size Default.QUEUE_SIZE \
    stack size Default.STACK_SIZE \
    priority 43

  instance rateGroup1Hz: Svc.ActiveRateGroup base id 0x20002000 \
    queue size Default.QUEUE_SIZE \
    stack size Default.STACK_SIZE \
    priority 42

  @ Its queue has room for the commands cmdGate lets through (20), and for its other calls
  instance cmdDisp: Svc.CommandDispatcher base id 0x20003000 \
    queue size 30 \
    stack size Default.STACK_SIZE \
    priority 41

  instance fpga: Components.FpgaMonitor base id 0x20004000 \
    queue size Default.QUEUE_SIZE \
    stack size Default.STACK_SIZE \
    priority 40

  # ----------------------------------------------------------------------
  # Passive component instances
  # ----------------------------------------------------------------------

  instance posixTime: Svc.PosixTime base id 0x20010000

  instance rateGroupDriver: Svc.RateGroupDriver base id 0x20011000

  instance textLogger: Svc.PassiveTextLogger base id 0x20012000

  instance instrument: Components.Instrument base id 0x20013000

  instance imu: Components.ImuManager base id 0x20014000

  instance power: Components.PowerMonitor base id 0x20015000

  @ The same serial temperature sensor as on the Cdh computer, from sensor-lib
  instance sensor: SensorLib.SerialSensor base id 0x20016000

  instance heater: Components.HeaterControl base id 0x20017000

  instance adc: Components.Adc base id 0x20018000

  @ The payload camera, through its vendor's SDK
  instance imager: Components.Imager base id 0x20019000

  @ The sun sensor on the SpaceWire network, read over RMAP
  instance sunSensor: Components.SunSensor base id 0x2001A000

  @ Services the board's watchdog circuit
  instance watchdog: Components.Watchdog base id 0x2001B000

  @ The power of the IMU
  instance imuSwitch: Components.PowerSwitch base id 0x2001C000

  # ----------------------------------------------------------------------
  # The hub to the Cdh computer
  # ----------------------------------------------------------------------

  instance hub: Svc.GenericHub base id 0x20020000

  @ Refuses commands from the hub that cmdDisp has no room for
  instance cmdGate: Components.CommandGate base id 0x20027000

  # Hub messages go over a byte stream, which does not keep them apart: TCP joins and splits
  # them as it likes. They travel in F Prime frames (start word, length, CRC), by the
  # framework's own communications components.

  @ Limits the messages that wait, and keeps the link going when sends time out
  instance hubGuard: Components.HubGuard base id 0x20028000

  @ Waits for the link to be up and sends one message at a time
  instance hubQueue: Svc.ComQueue base id 0x20005000 \
    queue size HUB_QUEUE_SIZE \
    stack size Default.STACK_SIZE \
    priority 44

  @ Puts each message in a frame
  instance hubFramer: Svc.FprimeFramer base id 0x20023000

  @ The driver's side: sends frames, reports how each went, passes received bytes on
  instance hubCom: Svc.ComStub base id 0x20021000

  @ Finds the frames in what was received, whatever reads they came in
  instance hubAccumulator: Svc.FrameAccumulator base id 0x20024000

  @ Checks a frame and takes the message out
  instance hubDeframer: Svc.FprimeDeframer base id 0x20025000

  @ Hands the message to the hub
  instance hubRouter: Svc.PassThroughRouter base id 0x20026000

  instance bufferManager: Svc.BufferManager base id 0x20022000

  # ----------------------------------------------------------------------
  # Hardware and operating system interfaces
  # ----------------------------------------------------------------------

  instance linuxTimer: Svc.LinuxTimer base id 0x20030000

  @ Ethernet link to the Cdh computer
  instance hubDriver: Drv.TcpClient base id 0x20031000

  @ I2C bus with the IMU (0x68) and the power monitor (0x40)
  instance i2cBus: Drv.LinuxI2cDriver base id 0x20032000

  instance sensorUart: Drv.PosixUartDriver base id 0x20033000

  instance heaterPin: Drv.LinuxGpioDriver base id 0x20034000

  instance switchPin: Drv.LinuxGpioDriver base id 0x20035000

  @ SPI bus with the instrument's converter
  instance spiBus: Drv.LinuxSpiDriver base id 0x20036000

  @ Registers of the FPGA's housekeeping block, and its interrupt
  instance fpgaRegs: SensorLib.RegisterInterface base id 0x20037000

  @ SpaceWire link to the payload's instruments (the sun sensor at logical address 0xFE)
  instance spw: Components.SpwDriver base id 0x20038000

  instance watchdogPin: Drv.LinuxGpioDriver base id 0x20039000

  @ The IMU has power while this pin is high
  instance imuPower: Drv.LinuxGpioDriver base id 0x2003A000

}
