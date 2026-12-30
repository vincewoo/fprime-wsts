####
# library.cmake: F Prime library entry point for the WSTS (Workstation Test Set) toolkit
#
# Add this repository to a project's `library_locations` (settings.ini) to make the Wsts.*
# surrogate components available. Generated simulation deployments do this automatically.
####
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Core")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Os")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/VxWorks")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Zephyr")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/CortexM")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Heap")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Drv/SimByteStream")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Drv/BusByteStreamDevice")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Drv/BusI2cDevice")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Drv/BusSpiDevice")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Drv/BusGpioDevice")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Drv/SimI2c")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Drv/SimSpi")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Drv/SimGpio")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Drv/SimRegister")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Drv/SimSpaceWire")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Svc/SimTick")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Svc/SimCycle")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Svc/SimControl")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Svc/SimSetup")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Svc/SimTime")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Svc/SimTouchReset")
# Surrogates for the drivers of fprime-samd use its port types: only where it is a library of the build
foreach (WSTS_LIBRARY_LOCATION IN LISTS FPRIME_LIBRARY_LOCATIONS)
    if (EXISTS "${WSTS_LIBRARY_LOCATION}/fprime-samd/Drv/UsartDriver/UsartDriver.fpp")
        add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Wsts/Samd21")
        break()
    endif()
endforeach()
