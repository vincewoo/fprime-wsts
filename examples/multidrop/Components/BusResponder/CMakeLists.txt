register_fprime_module(
    AUTOCODER_INPUTS
        "${CMAKE_CURRENT_LIST_DIR}/BusResponder.fpp"
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/BusResponder.cpp"
    DEPENDS
        Components_Frame
)
