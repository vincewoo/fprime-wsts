# The board's GPIO controller, through the VxWorks GPIO library: it builds for the VxWorks
# target only.
register_fprime_module(
    AUTOCODER_INPUTS
        "${CMAKE_CURRENT_LIST_DIR}/BoardGpio.fpp"
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/BoardGpio.cpp"
    HEADERS
        "${CMAKE_CURRENT_LIST_DIR}/BoardGpio.hpp"
)
