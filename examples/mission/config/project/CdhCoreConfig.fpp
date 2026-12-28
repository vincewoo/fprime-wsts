module CdhCoreConfig {
    # Project override: CdhCore sits at 0x05000000 on this vehicle (framework default 0x01000000)
    constant BASE_ID = MissionIds.CDH_CORE
    
    module QueueSizes {
        @ Room for the commands cmdGate lets through (20), and for the dispatcher's other calls
        constant cmdDisp     = 30
        constant events      = 10
        constant tlmSend     = 10
        constant $health     = 25
    }
    

    module StackSizes {
        constant cmdDisp     = 64 * 1024
        constant events      = 64 * 1024
        constant tlmSend     = 64 * 1024
    }

    module Priorities {
        constant cmdDisp     = 35
        constant $health     = 24
        constant events      = 23
        constant tlmSend     = 22

    }

    module CpuAffinities {
        constant cmdDisp     = Os.TASK_DEFAULT
        constant events      = Os.TASK_DEFAULT
        constant tlmSend     = Os.TASK_DEFAULT
    }
}
