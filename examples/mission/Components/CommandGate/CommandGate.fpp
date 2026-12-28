module Components {

  @ Limits how many commands wait for their responses at once. Svc.CommandDispatcher asserts when
  @ a command's response finds its queue full, and Svc.GenericHub when it gets no buffer: a burst
  @ of commands does both. This stands in front of either, and refuses what is over its limit
  @ with a BUSY response.
  passive component CommandGate {

    @ Commands from their source
    sync input port cmdIn: Fw.Com

    @ Commands let through, to the dispatcher or the hub
    output port cmdOut: Fw.Com

    @ Responses from the dispatcher or the hub
    sync input port statusIn: Fw.CmdResponse

    @ Responses to the source: those that came in, and BUSY for a command refused
    output port statusOut: Fw.CmdResponse

    event port logOut
    text event port logTextOut
    telemetry port tlmOut
    time get port timeCaller

    @ A command was refused. The throttle is cleared once no more than half the limit are waiting.
    event CommandRefused(opCode: FwOpcodeType, waiting: U32) \
      severity warning high format "Command 0x{x} refused: {} commands are waiting for their responses" \
      throttle 5

    @ No response came for a long time (the link to the other computer was lost, or a component
    @ does not answer): the commands are no longer counted
    event ResponsesMissing(commands: U32) \
      severity warning low format "No response to {} commands: not waiting for them any more"

    @ Commands refused since start-up
    telemetry CommandsRefused: U32

  }

}
