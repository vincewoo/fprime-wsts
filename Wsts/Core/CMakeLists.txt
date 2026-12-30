####
# Wsts/Core: simulation backplane, control core, bridge and reference models.
#
# Plain C++ (no F Prime dependencies) so that it can be reasoned about and unit tested on
# its own. Simulation-only code: it uses the C++ standard library freely.
####
find_package(Threads REQUIRED)

register_fprime_module(
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/Activity.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/Json.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/LastCall.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/Bus.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/Boot.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/Control.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/Clock.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/Bridge.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/ElementClient.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/Models.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/Signal.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/Watchdog.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/Power.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/Storage.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/Dma.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/RegisterSurrogate.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/Link.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/LinkRegistry.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/LinkDatagram.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/LinkGpio.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/LinkBus.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/LinkLine.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/LinkTiming.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/GroundRelay.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/MainLoop.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/Memory.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/Processor.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/Runtime.cpp"
    HEADERS
        "${CMAKE_CURRENT_LIST_DIR}/Activity.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/Json.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/LastCall.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/Bus.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/Boot.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/Control.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/Clock.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/Bridge.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/ElementClient.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/Models.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/Signal.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/Watchdog.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/Power.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/Storage.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/Dma.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/RegisterSurrogate.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/Link.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/LinkRegistry.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/LinkDatagram.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/LinkGpio.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/LinkBus.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/LinkLine.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/LinkTiming.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/GroundRelay.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/MainLoop.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/Memory.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/Processor.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/Completions.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/Runtime.hpp"
    DEPENDS
        Threads::Threads
)

# The module has no F Prime dependencies to inherit include paths from
target_include_directories(Wsts_Core PUBLIC "${CMAKE_CURRENT_LIST_DIR}/../..")

# Every bus transaction, message and tick goes through this module, and F Prime builds without
# optimization unless told otherwise: it is optimized by itself, and flight code keeps its flags.
# Not where a build type says how to compile, nor for unit tests (coverage). No fused
# multiply-add: signals give the same values on every machine, and in Python
if(NOT CMAKE_BUILD_TYPE AND NOT BUILD_TESTING)
    target_compile_options(Wsts_Core PRIVATE -O2 -ffp-contract=off)
endif()

# With `cpu` in the manifest every basic block of flight code calls Processor.cpp. That must not call itself, and
# nothing here counts: left out, it does not slow the simulation down either
if(CMAKE_CXX_COMPILER_ID STREQUAL "GNU")
    target_compile_options(Wsts_Core PRIVATE -fno-sanitize-coverage=trace-pc)
endif()

register_fprime_ut(
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/test/ut/CoreTestMain.cpp"
    DEPENDS
        Wsts_Core
)
