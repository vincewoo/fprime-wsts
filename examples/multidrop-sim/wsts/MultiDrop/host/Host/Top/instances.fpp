module Host {

  module Default {
    constant QUEUE_SIZE = 10
    constant STACK_SIZE = 64 * 1024
  }

  instance rateGroup: Svc.ActiveRateGroup base id 0x10001000 \
    queue size Default.QUEUE_SIZE \
    stack size Default.STACK_SIZE \
    priority 43

  instance rateGroupDriver: Svc.RateGroupDriver base id 0x10002000

  instance posixTime: Wsts.SimTime base id 0x10003000

  instance linuxTimer: Wsts.SimTick base id 0x10004000

  @ The ground link
  instance comDriver: Drv.TcpClient base id 0x10005000

  @ The shared serial line to the boards
  instance busUart: Wsts.SimByteStream base id 0x10006000

  instance busBuffers: Svc.BufferManager base id 0x10007000

  instance busMaster: MultiDrop.BusMaster base id 0x10008000

}
