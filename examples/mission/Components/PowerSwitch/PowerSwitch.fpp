module Components {

  @ Switches the power of a device, or of another computer, through a GPIO output
  passive component PowerSwitch {

    @ The pin of the power switch
    output port switchWrite: Drv.GpioWrite

    event port logOut
    text event port logTextOut
    telemetry port tlmOut
    time get port timeCaller
    command recv port cmdIn
    command reg port cmdRegOut
    command resp port cmdResponseOut

    @ Turn the power on or off
    sync command POWER($state: Fw.On)

    event PowerSwitched($state: Fw.On) \
      severity activity high format "Power switched {}"

    event SwitchError(status: Drv.GpioStatus) \
      severity warning high format "Power switch pin write failed: {}"

    @ What the switch was last set to
    telemetry PowerState: Fw.On

  }

}
