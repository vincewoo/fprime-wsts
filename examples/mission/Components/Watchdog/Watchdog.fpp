module Components {

  @ Services the board's watchdog, an external circuit on a GPIO output: it resets the
  @ computer when the pin has not changed for three seconds. Also restarts the computer on
  @ command.
  passive component Watchdog {

    @ The watchdog's input pin
    output port serviceWrite: Drv.GpioWrite

    @ Rate group input: service the watchdog. A computer whose rate groups stand still is reset
    sync input port run: Svc.Sched

    event port logOut
    text event port logTextOut
    telemetry port tlmOut
    time get port timeCaller
    command recv port cmdIn
    command reg port cmdRegOut
    command resp port cmdResponseOut

    @ Stop servicing the watchdog, which then resets the computer
    sync command STOP_SERVICE

    @ Restart the computer through its operating system
    sync command RESTART

    event ServiceStopped \
      severity warning high format "Watchdog no longer serviced: it will reset the computer"

    event Restarting \
      severity warning high format "Restarting the computer"

    event ServiceError(status: Drv.GpioStatus) \
      severity warning high format "Watchdog pin write failed: {}" throttle 5

    @ Times the watchdog was serviced since the computer started
    telemetry Services: U32

  }

}
