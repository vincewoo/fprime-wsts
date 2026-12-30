####
# What resets a SAMD21, and why it was: fprime-samd compiles its hardware layer in a test stub on a host,
# where a reset is counted and nothing else. The linker takes these functions in their place (--wrap), for
# a deployment that has one of them
####
register_fprime_module(
        Wsts_Samd21_Reset
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/Reset.cpp"
    DEPENDS
        fprime-samd_Drv_SystemInfo
        fprime-samd_Drv_Types
        Wsts_Core
)
set(WSTS_SAMD21_WRAPPED
    _ZN6Samd2118SystemInfoHardware13SystemInfoHal14getResetReasonEv
    _ZN6Samd2118SystemInfoHardware13SystemInfoHal5resetEv
    _ZN6Samd2120FatalHandlerHardware15FatalHandlerHal5resetEv
)
foreach (WSTS_SYMBOL IN LISTS WSTS_SAMD21_WRAPPED)
    # --undefined: the wrapper is taken from its static library wherever that stands on the link line
    target_link_options(Wsts_Samd21_Reset INTERFACE "LINKER:--wrap=${WSTS_SYMBOL},--undefined=__wrap_${WSTS_SYMBOL}")
endforeach ()
