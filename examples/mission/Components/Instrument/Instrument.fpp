module Components {

  @ A stand-in for a science instrument on the payload computer: it takes a sample when
  @ commanded and reports how long it has been running. It also sets the computer's clock
  @ when told the time.
  passive component Instrument {

    @ 1 Hz rate group
    sync input port run: Svc.Sched

    event port logOut
    text event port logTextOut
    telemetry port tlmOut
    time get port timeCaller
    command recv port cmdIn
    command reg port cmdRegOut
    command resp port cmdResponseOut

    @ Take one sample at the given gain
    sync command TAKE_SAMPLE(gain: U8)

    @ A sample was taken
    event SampleTaken(count: U32, gain: U8) \
      severity activity high format "Sample {} taken at gain {}"

    @ Set the payload computer's clock to the time given (seconds since 1970), as a time
    @ manager that takes the time from the ground does
    sync command SYNC_CLOCK(seconds: U32)

    @ The clock was set
    event ClockSynced(seconds: U32) \
      severity activity high format "Clock set to {} s"

    @ The clock could not be set
    event ClockSyncFailed(error: I32) \
      severity warning high format "Could not set the clock: errno {}"

    @ Samples taken since start-up
    telemetry Samples: U32

    @ Seconds since start-up
    telemetry Uptime: U32

  }

}
