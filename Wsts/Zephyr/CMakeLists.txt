####
# Wsts/Zephyr: the Zephyr API shim (docs/zephyr.md)
#
# The part of Zephyr's API that the topology and components of a project call themselves, beside
# the drivers of fprime-zephyr that surrogates replace: sleeping, the uptime, spin locks, printk, a
# reboot, and devices named in the device tree. A deployment turns it on with `shims: [zephyr]` in its
# manifest: the overlay then puts include/ on every module's include path (after the module's
# own directories) and links this module into the deployment.
####
register_fprime_module(
        Wsts_Zephyr
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/Zephyr.cpp"
    DEPENDS
        Fw_Time
        Fw_Types
        Os
        Wsts_Core
)
target_include_directories(Wsts_Zephyr PUBLIC "${CMAKE_CURRENT_LIST_DIR}/include")

# After F Prime v4.4 a test may not choose them: they are chosen for the whole build (Wsts/Os/Selection)
if (EXISTS "${FPRIME_FRAMEWORK_PATH}/Os/Delegate.hpp")
    set(WSTS_CHOOSES_QUEUE_TASK CHOOSES_IMPLEMENTATIONS Wsts_Os_Queue Wsts_Os_Task)
endif()
register_fprime_ut(
        Wsts_Zephyr_ut
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/test/ut/ZephyrTests.cpp"
    DEPENDS
        Fw_Types
        Os
        Wsts_Core
        Wsts_Drv_SimByteStream
        Wsts_Drv_SimGpio
        Wsts_Drv_SimI2c
        Wsts_Drv_SimSpi
        Wsts_Zephyr
    ${WSTS_CHOOSES_QUEUE_TASK}
)
