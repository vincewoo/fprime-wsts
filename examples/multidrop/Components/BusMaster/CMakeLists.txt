register_fprime_module(
    AUTOCODER_INPUTS
        "${CMAKE_CURRENT_LIST_DIR}/BusMaster.fpp"
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/BusMaster.cpp"
    DEPENDS
        Components_Frame
)
