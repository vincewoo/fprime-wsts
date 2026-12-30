module Wsts {

  @ Simulation surrogate for Samd21.SpiDriver of fprime-samd. A transfer is made on the WSTS bus endpoint
  @ this instance is bound to when it is asked for, and its completion delivered in the main loop.
  passive component SimSamdSpi {

    @ Start a transfer. The port number is the device's slot
    guarded input port SpiWriteRead: [Drv.AsyncSpiCfg.SpiDriverPorts] Drv.SpiWriteReadRequest

    @ Its outcome, from activeIn
    output port SpiWriteReadComplete: [Drv.AsyncSpiCfg.SpiDriverPorts] Drv.SpiWriteReadCallback

    @ Delivers completions. Called by the main loop
    sync input port activeIn: Svc.ActiveSched

    @ Change the clock's rate: accepted, and makes no difference
    sync input port setBaudRate: Samd21.SpiBaudRate

    @ A chip select that software drives
    output port chipSelectGpioOut: [Drv.AsyncSpiCfg.SpiDriverPorts] Drv.GpioWrite

  }

}
