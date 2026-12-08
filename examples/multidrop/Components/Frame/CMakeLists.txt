# The frame on the shared line, and the board identifier: plain C++ both ends use
register_fprime_module(
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/Frame.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/BoardId.cpp"
    HEADERS
        "${CMAKE_CURRENT_LIST_DIR}/Frame.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/BoardId.hpp"
    DEPENDS
        Fw_Types
)
