module Board {

  enum Ports_RateGroups {
    rateGroup10Hz
  }

  deployment topology Board {

    # WSTS instances (generated)
    instance wstsSetup


    instance rateGroup
    instance rateGroupDriver
    instance linuxTimer
    instance busUart
    instance busBuffers
    instance responder

    connections RateGroups {
      linuxTimer.CycleOut -> rateGroupDriver.CycleIn
      rateGroupDriver.CycleOut[Ports_RateGroups.rateGroup10Hz] -> rateGroup.CycleIn
      rateGroup.RateGroupMemberOut[0] -> busBuffers.schedIn
    }

    connections Bus {
      busUart.ready                 -> responder.drvConnected
      busUart.$recv                 -> responder.drvReceiveIn
      responder.drvReceiveReturnOut -> busUart.recvReturnIn
      responder.drvSendOut          -> busUart.$send
      busUart.allocate              -> busBuffers.bufferGetCallee
      busUart.deallocate            -> busBuffers.bufferSendIn
    }

  }

}
