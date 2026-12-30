####
# Wsts/Samd21: surrogates for the drivers of fprime-samd, F Prime's library for the Microchip SAMD21
#
# Their ports have types of that library (Svc.ActiveSched, Samd21.AdcRead), and their dictionaries its
# enumerations, so they are built only where it is part of the build (library.cmake). docs/samd.md
####
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Reset")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/SimSamdAdc")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/SimSamdDma")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/SimSamdI2c")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/SimSamdProcTime")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/SimSamdRtc")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/SimSamdSpi")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/SimSamdUsart")
