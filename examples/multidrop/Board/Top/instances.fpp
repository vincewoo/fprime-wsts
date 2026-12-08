module Board {

  module Default {
    constant QUEUE_SIZE = 10
    constant STACK_SIZE = 32 * 1024
  }

  # A board's IDs never reach the ground: it has no ground link, and the host reports for it

  instance rateGroup: Svc.ActiveRateGroup base id 0x40001000 \
    queue size Default.QUEUE_SIZE \
    stack size Default.STACK_SIZE \
    priority 43

  instance rateGroupDriver: Svc.RateGroupDriver base id 0x40002000

  instance linuxTimer: Svc.LinuxTimer base id 0x40003000

  @ The board's drop on the shared serial line
  instance busUart: Drv.PosixUartDriver base id 0x40004000

  instance busBuffers: Svc.BufferManager base id 0x40005000

  instance responder: MultiDrop.BusResponder base id 0x40006000

}
