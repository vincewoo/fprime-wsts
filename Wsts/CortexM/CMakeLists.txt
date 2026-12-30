####
# Wsts/CortexM: the instructions of an ARM Cortex-M that flight software writes in assembly
#
# A program without an operating system sleeps with asm("wfi") (or CMSIS' __WFI()) in its main loop,
# which no host assembles, or none in the sense meant. A deployment turns this on with
# `shims: [cortex-m]` in its manifest (docs/samd.md): the overlay then puts include/wsts-cortex-m.h in
# front of every source, whose assembler macros give those instructions a meaning on the host, and links
# this module into the deployment.
####
register_fprime_module(
        Wsts_CortexM
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/WaitForInterrupt.cpp"
    DEPENDS
        Wsts_Core
)

register_fprime_ut(
        Wsts_CortexM_ut
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/test/ut/CortexMTests.cpp"
    DEPENDS
        Wsts_Core
        Wsts_CortexM
)
