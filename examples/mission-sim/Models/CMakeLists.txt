# Device models: plain C++ on the WSTS bus, no F Prime model
register_fprime_library(
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/ImuModel.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/Transceiver.cpp"
    HEADERS
        "${CMAKE_CURRENT_LIST_DIR}/ImuModel.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/Transceiver.hpp"
    DEPENDS
        Wsts_Core
)
