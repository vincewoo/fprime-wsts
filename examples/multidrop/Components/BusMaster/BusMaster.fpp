module MultiDrop {

  @ The host's end of the shared line: frames a request for one board, sends it on the line's
  @ UART and waits for that board's reply. One request at a time: the line is half duplex.
  passive component BusMaster {

    @ Ticks the reply timeout
    guarded input port run: Svc.Sched

    @ The UART is open
    sync input port drvConnected: Drv.ByteStreamReady

    @ Bytes from the line
    guarded input port drvReceiveIn: Drv.ByteStreamData

    @ Returns the buffers drvReceiveIn brought
    output port drvReceiveReturnOut: Fw.BufferSend

    @ Bytes to the line
    output port drvSendOut: Drv.ByteStreamSend

    event port logOut
    text event port logTextOut
    telemetry port tlmOut
    time get port timeCaller
    command recv port cmdIn
    command reg port cmdRegOut
    command resp port cmdResponseOut

    @ Ask the board at an address (0 to 31) to answer
    guarded command PING(address: U8)

    event RequestSent(address: U8, seqNum: U8) \
      severity activity low format "Request sent to board {}, number {}"

    event ReplyReceived(address: U8, seqNum: U8) \
      severity activity high format "Board {} answered request {}"

    event ReplyTimeout(address: U8, seqNum: U8) \
      severity warning high format "Board {} did not answer request {}"

    @ A frame that is not the reply waited for: a request, another address, another sequence,
    @ or a reply when none is waited for
    event FrameDropped(address: U8, reply: bool, seqNum: U8) \
      severity warning low format "Frame dropped: address {}, reply {}, sequence {}"

    event RequestRefused(address: U8) \
      severity warning low format "Request to board {} refused: an address is 0 to 31, and one request at a time"

    telemetry Requests: U32
    telemetry Replies: U32
    telemetry Timeouts: U32
    telemetry Dropped: U32
    @ Frames whose check byte was wrong
    telemetry BadFrames: U32

  }

}
