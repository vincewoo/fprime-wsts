module Payload {

  enum Ports_RateGroups {
    rateGroup10Hz
    rateGroup1Hz
  }

  deployment topology Payload {

    # WSTS instances (generated)
    instance wstsSetup
    instance wstsControl
    instance wstsTlm
    instance wstsModelTlm
    instance wstsModels
    instance wstsEndpoints


    # ----------------------------------------------------------------------
    # Instances
    # ----------------------------------------------------------------------

    instance rateGroup10Hz
    instance rateGroup1Hz
    instance cmdDisp
    instance cmdGate
    instance fpga
    instance posixTime
    instance rateGroupDriver
    instance textLogger
    instance instrument
    instance imu
    instance power
    instance sensor
    instance heater
    instance adc
    instance imager
    instance sunSensor
    instance watchdog
    instance imuSwitch
    instance hub
    instance hubGuard
    instance hubQueue
    instance hubFramer
    instance hubCom
    instance hubAccumulator
    instance hubDeframer
    instance hubRouter
    instance bufferManager
    instance linuxTimer
    instance hubDriver
    instance i2cBus
    instance sensorUart
    instance heaterPin
    instance switchPin
    instance watchdogPin
    instance imuPower
    instance spiBus
    instance fpgaRegs
    instance spw

    # ----------------------------------------------------------------------
    # Pattern graph specifiers
    # ----------------------------------------------------------------------

    # This computer has no ground link of its own: its events and telemetry go through
    # the hub to the Cdh computer, and its commands arrive the same way.
    command connections instance cmdDisp
    event connections instance hub
    telemetry connections instance hub
    text event connections instance textLogger
    time connections instance posixTime

    # ----------------------------------------------------------------------
    # Direct graph specifiers
    # ----------------------------------------------------------------------

    connections RateGroups {
      linuxTimer.CycleOut -> rateGroupDriver.CycleIn

      rateGroupDriver.CycleOut[Ports_RateGroups.rateGroup10Hz] -> rateGroup10Hz.CycleIn
      rateGroup10Hz.RateGroupMemberOut[0] -> imu.run
      rateGroup10Hz.RateGroupMemberOut[1] -> fpga.run
      rateGroup10Hz.RateGroupMemberOut[2] -> sunSensor.run
      rateGroup10Hz.RateGroupMemberOut[3] -> watchdog.run

      rateGroupDriver.CycleOut[Ports_RateGroups.rateGroup1Hz] -> rateGroup1Hz.CycleIn
      rateGroup1Hz.RateGroupMemberOut[0] -> instrument.run
      rateGroup1Hz.RateGroupMemberOut[1] -> cmdDisp.run
      rateGroup1Hz.RateGroupMemberOut[2] -> heater.run
      rateGroup1Hz.RateGroupMemberOut[3] -> power.run
      rateGroup1Hz.RateGroupMemberOut[4] -> sensorUart.run
      rateGroup1Hz.RateGroupMemberOut[5] -> adc.run
      # bufferManager.schedIn is left unconnected: it reports telemetry, telemetry goes
      # through the hub, and the hub takes its buffers from that same buffer manager.
    }

    connections Hub {
      # Commands from the Cdh computer, and their responses
      hub.cmdDispOut[0]       -> cmdGate.cmdIn
      cmdGate.cmdOut          -> cmdDisp.seqCmdBuff[0]
      cmdDisp.seqCmdStatus[0] -> cmdGate.statusIn
      cmdGate.statusOut       -> hub.cmdRespIn[0]

      hub.allocate   -> bufferManager.bufferGetCallee
      hub.deallocate -> bufferManager.bufferSendIn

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
      hubFramer.bufferAllocate    -> bufferManager.bufferGetCallee
      hubFramer.bufferDeallocate  -> bufferManager.bufferSendIn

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
      hubAccumulator.bufferAllocate   -> bufferManager.bufferGetCallee
      hubAccumulator.bufferDeallocate -> bufferManager.bufferSendIn

      hubDriver.allocate                    -> bufferManager.bufferGetCallee
      hubDriver.deallocate                  -> bufferManager.bufferSendIn
    }

    connections Devices {
      # IMU and power monitor on one I2C bus, at different addresses
      imu.i2cWriteRead   -> i2cBus.writeRead
      imu.i2cWrite       -> i2cBus.write
      power.i2cWriteRead -> i2cBus.writeRead

      # The IMU's power switch
      imuSwitch.switchWrite -> imuPower.gpioWrite

      # Serial temperature sensor on a UART
      sensorUart.ready           -> sensor.drvConnected
      sensorUart.$recv           -> sensor.drvReceiveIn
      sensor.drvReceiveReturnOut -> sensorUart.recvReturnIn
      sensor.drvSendOut          -> sensorUart.$send
      sensorUart.allocate        -> bufferManager.bufferGetCallee
      sensorUart.deallocate      -> bufferManager.bufferSendIn

      # Heater enable pin and over-temperature switch
      heater.heaterWrite      -> heaterPin.gpioWrite
      heater.switchRead       -> switchPin.gpioRead
      switchPin.gpioInterrupt -> heater.switchTripped

      # The board's watchdog circuit
      watchdog.serviceWrite -> watchdogPin.gpioWrite

      # Converter on the SPI bus
      adc.spiWriteRead -> spiBus.SpiWriteRead

      # FPGA housekeeping block: memory-mapped registers and an interrupt
      fpga.regRead       -> fpgaRegs.read32In
      fpga.regWrite      -> fpgaRegs.write32In
      fpgaRegs.interrupt -> fpga.interruptIn

      # Sun sensor on the SpaceWire link: RMAP commands out, replies back
      sunSensor.toBufferDriver         -> spw.bufferIn
      spw.bufferInReturn               -> sunSensor.toBufferDriverReturn
      spw.bufferOut                    -> sunSensor.fromBufferDriver
      sunSensor.fromBufferDriverReturn -> spw.bufferOutReturn
      spw.allocate                     -> bufferManager.bufferGetCallee
      spw.deallocate                   -> bufferManager.bufferSendIn
    }


    # Simulator instances and their connections (generated from `simulators` in the manifest)
    instance PayloadSim.powerDevice
    instance PayloadSim.powerSim

    connections WstsSimulators {
      PayloadSim.powerDevice.transact -> PayloadSim.powerSim.transaction
      PayloadSim.powerDevice.poke -> PayloadSim.powerSim.poke
    }

  }

}
