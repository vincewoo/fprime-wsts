module Wsts {

  @ Simulation surrogate for Samd21.UsartDriver of fprime-samd. Bytes flight software sends go to the
  @ WSTS bus endpoint this instance is bound to; bytes a device model, a ground relay or an injection
  @ puts on that endpoint come out of the recv port, in the main loop. The DMA ports are left out: there
  @ is no DMA controller. Its telemetry is the driver's.
  passive component SimSamdUsart {

    @ Port invoked when the driver is ready to send/receive data
    output port ready: Drv.ByteStreamReady

    @ Port invoked by the driver when it receives data
    output port $recv: Drv.ByteStreamData

    @ Send data. The buffer comes back through sendReturnOut, from activeIn
    sync input port $send: Fw.BufferSend

    @ Port returning ownership of data received on $send port
    output port sendReturnOut: Drv.ByteStreamData

    @ Port receiving back ownership of data sent out on $recv port
    sync input port recvReturnIn: Fw.BufferSend

    @ Takes what has arrived without filling the driver's buffer
    sync input port schedIn: Svc.Sched

    @ Returns sent buffers and delivers received bytes. Called by the main loop
    sync input port activeIn: Svc.ActiveSched

    @ Send data, blocking
    sync input port sendSync: Drv.ByteStreamSend

    import Fw.Channel

    time get port timeCaller

    @ Bytes the hardware dropped: none here
    telemetry rxOverflows: U32 id 0

    @ Total bytes received by Usart.
    telemetry rxBytes: U32 id 1

    @ Total bytes sent by Usart
    telemetry txBytes: U32 id 2

    @ Buffers dropped because the main loop came too late: none here
    telemetry rxOverruns: U32 id 3

  }

}
