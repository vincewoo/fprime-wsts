module Cdh {

  enum Ports_RateGroups {
    rateGroup10Hz
    rateGroup1Hz
  }

  deployment topology Cdh {

    # WSTS instances (generated)
    instance wstsSetup
    instance wstsControl
    instance wstsTlm
    instance wstsModels
    instance wstsEndpoints


    # ----------------------------------------------------------------------
    # Subtopologies
    # ----------------------------------------------------------------------

    # Framework subtopologies
    instance CdhCore.Subtopology
    instance ComCcsds.Subtopology

    # Library subtopology: the serial sensor and its UART driver
    instance SensorLink.Subtopology

    # ----------------------------------------------------------------------
    # Instances
    # ----------------------------------------------------------------------

    instance rateGroup10Hz
    instance rateGroup1Hz
    instance rateGroupDriver
    instance chronoTime
    instance cmdSplitter
    instance cmdGate
    instance payloadGate
    instance hub
    instance hubGuard
    instance hubQueue
    instance hubFramer
    instance hubCom
    instance hubAccumulator
    instance hubDeframer
    instance hubRouter
    instance comDriver
    instance hubDriver
    instance vxTimer
    instance heartbeat
    instance payloadSwitch
    instance payloadOff

    # ----------------------------------------------------------------------
    # Pattern graph specifiers
    # ----------------------------------------------------------------------

    command connections instance CdhCore.cmdDisp
    event connections instance CdhCore.events
    telemetry connections instance CdhCore.tlmSend
    text event connections instance CdhCore.textLogger
    health connections instance CdhCore.$health {
      # Flight targets, listed so that added simulator instances do not change ping port numbers (generated)
      rateGroup10Hz
      rateGroup1Hz
      CdhCore.cmdDisp
      CdhCore.events
      CdhCore.tlmSend
    }
    time connections instance chronoTime

    # ----------------------------------------------------------------------
    # Direct graph specifiers
    # ----------------------------------------------------------------------

    connections RateGroups {
      vxTimer.CycleOut -> rateGroupDriver.CycleIn

      rateGroupDriver.CycleOut[Ports_RateGroups.rateGroup10Hz] -> rateGroup10Hz.CycleIn
      rateGroup10Hz.RateGroupMemberOut[0] -> ComCcsds.Subtopology.comQueueRun
      rateGroup10Hz.RateGroupMemberOut[1] -> ComCcsds.Subtopology.aggregatorTimeout
      rateGroup10Hz.RateGroupMemberOut[2] -> CdhCore.Subtopology.cmdDispRun
      rateGroup10Hz.RateGroupMemberOut[3] -> CdhCore.Subtopology.eventsRun

      rateGroupDriver.CycleOut[Ports_RateGroups.rateGroup1Hz] -> rateGroup1Hz.CycleIn
      rateGroup1Hz.RateGroupMemberOut[0] -> CdhCore.Subtopology.tlmSendRun
      rateGroup1Hz.RateGroupMemberOut[1] -> CdhCore.Subtopology.healthRun
      rateGroup1Hz.RateGroupMemberOut[2] -> ComCcsds.Subtopology.bufferManagerSchedIn
      rateGroup1Hz.RateGroupMemberOut[3] -> SensorLink.Subtopology.uartRun
      rateGroup1Hz.RateGroupMemberOut[4] -> SensorLink.Subtopology.bufferManagerRun
      rateGroup1Hz.RateGroupMemberOut[5] -> heartbeat.run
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

      # Commands from the ground go to this computer's dispatcher or, by opcode, to the hub
      ComCcsds.Subtopology.commandOut     -> cmdSplitter.CmdBuff[0]
      cmdSplitter.LocalCmd[0]             -> cmdGate.cmdIn
      cmdGate.cmdOut                      -> CdhCore.Subtopology.seqCmdBuff
      CdhCore.Subtopology.seqCmdStatus    -> cmdGate.statusIn
      cmdGate.statusOut                   -> cmdSplitter.seqCmdStatus[0]
      cmdSplitter.forwardSeqCmdStatus[0]  -> ComCcsds.Subtopology.cmdResponseIn
    }

    connections Power {
      payloadSwitch.switchWrite -> payloadOff.gpioWrite
    }

    connections Hub {
      # Commands for the payload computer, and their responses
      cmdSplitter.RemoteCmd[0] -> payloadGate.cmdIn
      payloadGate.cmdOut       -> hub.cmdDispIn[0]
      hub.cmdRespOut[0]        -> payloadGate.statusIn
      payloadGate.statusOut    -> cmdSplitter.seqCmdStatus[0]

      # Events and telemetry from the payload computer join this computer's own
      hub.eventOut -> CdhCore.events.LogRecv
      hub.tlmOut   -> CdhCore.tlmSend.TlmRecv

      hub.allocate   -> ComCcsds.Subtopology.commsBufferGetCallee
      hub.deallocate -> ComCcsds.Subtopology.commsBufferSendIn

      # Hub -> guard -> queue -> framer -> guard -> Ethernet driver. Each buffer goes back the way it came, and
      # the status of each send lets the queue send the next message.
      hub.toBufferDriver          -> hubGuard.messageIn
      hubGuard.messageOut         -> hubQueue.bufferQueueIn[0]
      hubQueue.bufferReturnOut[0] -> hubGuard.messageReturnIn
      hubGuard.messageReturnOut   -> hub.toBufferDriverReturn
      hubQueue.dataOut            -> hubFramer.dataIn
      hubFramer.dataReturnOut     -> hubQueue.dataReturnIn
      hubFramer.comStatusOut      -> hubQueue.comStatusIn
      hubFramer.dataOut           -> hubCom.dataIn
      hubCom.dataReturnOut        -> hubFramer.dataReturnIn
      hubCom.comStatusOut         -> hubFramer.comStatusIn
      hubCom.drvSendOut           -> hubGuard.sendIn
      hubGuard.sendOut            -> hubDriver.$send
      hubDriver.ready             -> hubCom.drvConnected
      hubFramer.bufferAllocate    -> ComCcsds.Subtopology.commsBufferGetCallee
      hubFramer.bufferDeallocate  -> ComCcsds.Subtopology.commsBufferSendIn

      # Ethernet driver -> frame accumulator -> deframer -> hub
      hubDriver.$recv              -> hubCom.drvReceiveIn
      hubCom.drvReceiveReturnOut   -> hubDriver.recvReturnIn
      hubCom.dataOut               -> hubAccumulator.dataIn
      hubAccumulator.dataReturnOut -> hubCom.dataReturnIn
      hubAccumulator.dataOut       -> hubDeframer.dataIn
      hubDeframer.dataReturnOut    -> hubAccumulator.dataReturnIn
      hubDeframer.dataOut          -> hubRouter.dataIn
      hubRouter.dataReturnOut      -> hubDeframer.dataReturnIn
      hubRouter.allPacketsOut      -> hub.fromBufferDriver
      hub.fromBufferDriverReturn   -> hubRouter.allPacketsReturnIn
      hubAccumulator.bufferAllocate   -> ComCcsds.Subtopology.commsBufferGetCallee
      hubAccumulator.bufferDeallocate -> ComCcsds.Subtopology.commsBufferSendIn

      hubDriver.allocate                    -> ComCcsds.Subtopology.commsBufferGetCallee
      hubDriver.deallocate                  -> ComCcsds.Subtopology.commsBufferSendIn
    }


    # Simulator instances and their connections (generated from `simulators` in the manifest)
    instance SensorSim.Simulator

    connections WstsSimulators {
      rateGroup1Hz.RateGroupMemberOut[6] -> SensorSim.Simulator.schedIn
      rateGroup1Hz.RateGroupMemberOut[7] -> SensorSim.txBuffers.schedIn
    }

  }

}
