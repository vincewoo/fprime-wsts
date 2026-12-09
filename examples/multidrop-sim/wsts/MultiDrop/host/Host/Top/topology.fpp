module Host {

  enum Ports_RateGroups {
    rateGroup10Hz
  }

  deployment topology Host {

    # WSTS instances (generated)
    instance wstsSetup
    instance wstsControl
    instance wstsTlm
    instance wstsEndpoints
    instance wstsNodeA
    instance wstsNodeB
    instance wstsNodeC


    instance CdhCore.Subtopology
    instance ComCcsds.Subtopology

    instance rateGroup
    instance rateGroupDriver
    instance posixTime
    instance linuxTimer
    instance comDriver
    instance busUart
    instance busBuffers
    instance busMaster

    command connections instance CdhCore.cmdDisp
    event connections instance CdhCore.events
    telemetry connections instance CdhCore.tlmSend
    text event connections instance CdhCore.textLogger
    health connections instance CdhCore.$health
    time connections instance posixTime

    connections RateGroups {
      linuxTimer.CycleOut -> rateGroupDriver.CycleIn
      rateGroupDriver.CycleOut[Ports_RateGroups.rateGroup10Hz] -> rateGroup.CycleIn
      rateGroup.RateGroupMemberOut[0] -> CdhCore.Subtopology.tlmSendRun
      rateGroup.RateGroupMemberOut[1] -> ComCcsds.Subtopology.comQueueRun
      rateGroup.RateGroupMemberOut[2] -> CdhCore.Subtopology.cmdDispRun
      rateGroup.RateGroupMemberOut[3] -> ComCcsds.Subtopology.aggregatorTimeout
      rateGroup.RateGroupMemberOut[4] -> CdhCore.Subtopology.healthRun
      rateGroup.RateGroupMemberOut[5] -> ComCcsds.Subtopology.bufferManagerSchedIn
      rateGroup.RateGroupMemberOut[6] -> CdhCore.Subtopology.eventsRun
      rateGroup.RateGroupMemberOut[7] -> busMaster.run
    }

    connections Communications {
      comDriver.allocate   -> ComCcsds.Subtopology.commsBufferGetCallee
      comDriver.deallocate -> ComCcsds.Subtopology.commsBufferSendIn

      comDriver.$recv                          -> ComCcsds.Subtopology.drvReceiveIn
      ComCcsds.Subtopology.drvReceiveReturnOut -> comDriver.recvReturnIn

      ComCcsds.Subtopology.drvSendOut -> comDriver.$send
      comDriver.ready                 -> ComCcsds.Subtopology.drvConnected
    }

    connections ComCcsds_CdhCore {
      CdhCore.Subtopology.eventsPktSend  -> ComCcsds.Subtopology.comPacketQueueIn[ComCcsds.Ports_ComPacketQueue.EVENTS]
      CdhCore.Subtopology.tlmSendPktSend -> ComCcsds.Subtopology.comPacketQueueIn[ComCcsds.Ports_ComPacketQueue.TELEMETRY]

      ComCcsds.Subtopology.commandOut  -> CdhCore.Subtopology.seqCmdBuff
      CdhCore.Subtopology.seqCmdStatus -> ComCcsds.Subtopology.cmdResponseIn
    }

    connections Bus {
      busUart.ready              -> busMaster.drvConnected
      busUart.$recv              -> busMaster.drvReceiveIn
      busMaster.drvReceiveReturnOut -> busUart.recvReturnIn
      busMaster.drvSendOut       -> busUart.$send
      busUart.allocate           -> busBuffers.bufferGetCallee
      busUart.deallocate         -> busBuffers.bufferSendIn
    }

  }

}
