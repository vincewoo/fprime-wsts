module Wsts {

  @ Simulation surrogate for Samd21.ProcTime of fprime-samd: the time since the computer booted, on the
  @ time base of the processor. Simulated time in stepped time.
  passive component SimSamdProcTime {

    @ Port to retrieve time
    sync input port getTime: Fw.Time

  }

}
