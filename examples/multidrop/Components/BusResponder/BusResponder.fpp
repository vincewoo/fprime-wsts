module MultiDrop {

  @ A board's end of the shared line: answers the requests for this board's address, and
  @ ignores the frames for other boards and the other boards' replies
  passive component BusResponder {

    sync input port drvConnected: Drv.ByteStreamReady

    sync input port drvReceiveIn: Drv.ByteStreamData

    output port drvReceiveReturnOut: Fw.BufferSend

    output port drvSendOut: Drv.ByteStreamSend

  }

}
