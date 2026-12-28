module Components {

  @ Keeps a hub's link from stopping its computer when the other end hangs: the connection stays
  @ open, nothing is taken from it, and every send blocks until it times out.
  @
  @ It stands at both ends of the hub's queue. In front of it, it limits how many messages wait
  @ and drops the rest, so that Svc.GenericHub always gets a buffer. Behind it, it takes a send
  @ that timed out for a lost message: Svc.ComStub would try ten times and then wait for a new
  @ connection, which does not come while the old one is open.
  passive component HubGuard {

    @ Messages from the hub
    sync input port messageIn: Fw.BufferSend

    @ Messages let through, to the queue
    output port messageOut: Fw.BufferSend

    @ Messages the queue is done with
    sync input port messageReturnIn: Fw.BufferSend

    @ Messages back to the hub: those the queue returned, and those dropped
    output port messageReturnOut: Fw.BufferSend

    @ Frames to send
    sync input port sendIn: Drv.ByteStreamSend

    @ Frames to the driver
    output port sendOut: Drv.ByteStreamSend

    event port logOut
    text event port logTextOut
    time get port timeCaller

    @ Messages were lost. Reported when there is room again: the report itself may be a message
    @ for the hub.
    event MessagesLost(dropped: U32, timedOut: U32) \
      severity warning high format "Hub link was stalled: {} messages dropped, {} sends timed out"

  }

}
