// ======================================================================
// \title  HostReboot.cpp
// \brief  Flight software's reboot(): the simulated computer's, never the host's
//
// Linked with `--wrap=reboot` as the clock calls are (HostClock.cpp). On Linux, reboot(2) with
// RB_AUTOBOOT restarts the machine, if the process may: here it resets the simulated computer
// (Wsts/Core/Boot.hpp). It does not return, as on the target. The capability a call around the
// wrapper would need is given up with that for the clock.
// ======================================================================
#include <Wsts/Core/Control.hpp>

#include <cerrno>

#include <sys/reboot.h>

extern "C" {

int __wrap_reboot(int how);

int __wrap_reboot(int how) {
    switch (static_cast<unsigned>(how)) {
        case static_cast<unsigned>(RB_AUTOBOOT):
        case 0xA1B2C3D4u:  // LINUX_REBOOT_CMD_RESTART2: with an argument for the boot loader
        case 0x45584543u:  // RB_KEXEC
            Wsts::Control::get().rebootNow(Wsts::BootKind::SOFTWARE, "flight software called reboot()");
        case static_cast<unsigned>(RB_HALT_SYSTEM):
        case static_cast<unsigned>(RB_POWER_OFF):
            Wsts::Control::get().switchOff(static_cast<unsigned>(how) == static_cast<unsigned>(RB_HALT_SYSTEM)
                                               ? "reboot(RB_HALT_SYSTEM)"
                                               : "reboot(RB_POWER_OFF)");
        case static_cast<unsigned>(RB_ENABLE_CAD):
        case static_cast<unsigned>(RB_DISABLE_CAD):
            return 0;
        default:
            errno = EINVAL;
            return -1;
    }
}

}  // extern "C"
