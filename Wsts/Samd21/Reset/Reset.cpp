// ======================================================================
// \title  Reset.cpp
// \brief  A SAMD21's reset, by the hardware layer of fprime-samd: the simulated computer's
//
// Declared by the names the C++ compiler gives them, which is how the linker knows them.
// ======================================================================
#include <Wsts/Core/Boot.hpp>
#include <Wsts/Core/Control.hpp>

#include <fprime-samd/Drv/Types/ResetReasonEnumAc.hpp>

Samd21::ResetReason resetReason() __asm__("__wrap__ZN6Samd2118SystemInfoHardware13SystemInfoHal14getResetReasonEv");
void systemReset() __asm__("__wrap__ZN6Samd2118SystemInfoHardware13SystemInfoHal5resetEv");
void fatalReset() __asm__("__wrap__ZN6Samd2120FatalHandlerHardware15FatalHandlerHal5resetEv");

Samd21::ResetReason resetReason() {
    switch (Wsts::Boot::get().kind()) {
        case Wsts::BootKind::RESET:
            return Samd21::ResetReason::EXTERNAL;  // the reset pin
        case Wsts::BootKind::WATCHDOG:
            return Samd21::ResetReason::WATCHDOG_TIMER;
        case Wsts::BootKind::SOFTWARE:
        case Wsts::BootKind::CRASH:
            return Samd21::ResetReason::SYSTEM;
        case Wsts::BootKind::POWER_ON:
        case Wsts::BootKind::POWER_CYCLE:
        default:
            return Samd21::ResetReason::POWER_ON;
    }
}

void systemReset() {
    Wsts::Control::get().rebootNow(Wsts::BootKind::SOFTWARE, "system reset");
}

void fatalReset() {
    Wsts::Control::get().rebootNow(Wsts::BootKind::SOFTWARE, "fatal error");
}
