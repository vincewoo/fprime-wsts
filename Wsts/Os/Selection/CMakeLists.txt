####
# Wsts/Os/Selection: chooses the simulation's Os implementations for a whole build
#
# The F Prime after v4.4 selects the implementation of an Os interface when it compiles, for every
# module at once: only a configuration module may choose it, and the last one that does wins. A
# generated overlay adds this directory after the flight project's modules, and before the
# deployment. With earlier releases the deployment chooses them itself, and nothing adds it.
####
register_fprime_config(
        Wsts_Os_Selection
    INTERFACE
    CHOOSES_IMPLEMENTATIONS
        Wsts_Os_Queue
        Wsts_Os_RawTime
        Wsts_Os_Task
        Wsts_Os_File
)
