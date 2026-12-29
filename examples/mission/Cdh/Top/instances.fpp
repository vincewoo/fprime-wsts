module Cdh {

  module Default {
    constant QUEUE_SIZE = 10
    constant STACK_SIZE = 64 * 1024
  }

  @ Messages waiting for hubQueue's task. hubGuard lets 25 messages wait, so with room for
  @ all of them and the link's status this queue cannot fill up.
  constant HUB_QUEUE_SIZE = 30

  # Every ID on this computer is below 0x20000000: the command splitter sends opcodes from
  # there up to the payload computer. CdhCore and the SensorLink subtopology of sensor-lib
  # are placed by the project's configuration (config/project).

  # ----------------------------------------------------------------------
  # Active component instances
  # ----------------------------------------------------------------------

  instance rateGroup10Hz: Svc.ActiveRateGroup base id 0x10001000 \
    queue size Default.QUEUE_SIZE \
    stack size Default.STACK_SIZE \
    priority 43

  instance rateGroup1Hz: Svc.ActiveRateGroup base id 0x10002000 \
    queue size Default.QUEUE_SIZE \
    stack size Default.STACK_SIZE \
    priority 42

  # ----------------------------------------------------------------------
  # Passive component instances
  # ----------------------------------------------------------------------

  instance chronoTime: Svc.ChronoTime base id 0x10010000

  instance rateGroupDriver: Svc.RateGroupDriver base id 0x10011000

  # ----------------------------------------------------------------------
  # The hub to the payload computer
  # ----------------------------------------------------------------------

  @ Sends commands for the payload computer (opcodes from 0x20000000) to the hub
  instance cmdSplitter: Svc.CmdSplitter base id 0x10012000

  @ Refuses commands for this computer that its dispatcher has no room for
  instance cmdGate: Components.CommandGate base id 0x1001A000

  @ Refuses commands for the payload computer that the hub has no buffers for
  instance payloadGate: Components.CommandGate base id 0x1001B000

  instance hub: Svc.GenericHub base id 0x10013000

  # Hub messages go over a byte stream, which does not keep them apart: TCP joins and splits
  # them as it likes. They travel in F Prime frames (start word, length, CRC), by the
  # framework's own communications components.

  @ Limits the messages that wait, and keeps the link going when sends time out
  instance hubGuard: Components.HubGuard base id 0x1001C000

  @ Waits for the link to be up and sends one message at a time
  instance hubQueue: Svc.ComQueue base id 0x10003000 \
    queue size HUB_QUEUE_SIZE \
    stack size Default.STACK_SIZE \
    priority 44

  @ Puts each message in a frame
  instance hubFramer: Svc.FprimeFramer base id 0x10016000

  @ The driver's side: sends frames, reports how each went, passes received bytes on
  instance hubCom: Svc.ComStub base id 0x10014000

  @ Finds the frames in what was received, whatever reads they came in
  instance hubAccumulator: Svc.FrameAccumulator base id 0x10017000

  @ Checks a frame and takes the message out
  instance hubDeframer: Svc.FprimeDeframer base id 0x10018000

  @ Hands the message to the hub
  instance hubRouter: Svc.PassThroughRouter base id 0x10019000

  @ The computer's heartbeat: a watchdog, a semaphore and a task of the VxWorks kernel
  instance heartbeat: Cdh.Heartbeat base id 0x10015000

  @ The power of the payload computer
  instance payloadSwitch: Components.PowerSwitch base id 0x1001D000

  # ----------------------------------------------------------------------
  # Hardware and operating system interfaces
  # ----------------------------------------------------------------------

  @ Link to the ground system
  instance comDriver: Drv.TcpClient base id 0x10020000

  @ Ethernet link to the payload computer, which connects to this one
  instance hubDriver: Drv.TcpServer base id 0x10021000

  @ Watchdog timer that drives the rate groups from interrupt context
  instance vxTimer: VxWorksSvc.VxWatchDogTimer base id 0x10022000

  @ Cuts the power of the payload computer while it is high: a computer that is starting, or
  @ is down, leaves it low and the payload computer on
  instance payloadOff: Cdh.BoardGpio base id 0x10023000

  # The serial sensor's driver is not here: it is inside the SensorLink subtopology of
  # lib/sensor-lib

}
