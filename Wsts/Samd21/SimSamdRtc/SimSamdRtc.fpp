module Wsts {

  @ Simulation surrogate for Samd21.RtcDriver of fprime-samd: the tick source. Its interrupt is the
  @ simulation's tick, which wakes the main loop of flight software (Wsts/Core/MainLoop.hpp).
  passive component SimSamdRtc {

    @ Cycles the rate groups if a tick has come since the last call. Called by the main loop
    sync input port activeIn: Svc.ActiveSched

    import Drv.Tick

    import Fw.Channel

    time get port timeGetOut

    @ Ticks that came before the work of the last was finished
    telemetry CycleOverrun: U16 id 0

  }

}
