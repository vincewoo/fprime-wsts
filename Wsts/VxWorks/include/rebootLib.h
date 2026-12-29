/*
 * rebootLib.h: the VxWorks API shim of fprime-wsts. Rebooting the computer.
 *
 * reboot() runs the hooks, the last one added first, and resets the simulated computer: its
 * devices keep what they hold, and it boots again after its boot time (`reboot` in the
 * manifest, docs/user-guide/reboots.md). It does not return. With BOOT_NO_AUTOBOOT the
 * computer stays in its boot loader: the deployment ends.
 */
#ifndef WSTS_VXWORKS_REBOOTLIB_H
#define WSTS_VXWORKS_REBOOTLIB_H

#include <vxWorks.h>

#include <sysLib.h>

#ifdef __cplusplus
extern "C" {
#endif

/* The routine is called with reboot()'s startType. At most 16 of them */
STATUS rebootHookAdd(FUNCPTR rebootHook);

/* reboot() by another name: the host's C library has a function called that too */
void wstsVxReboot(int startType);

static __inline__ void reboot(int startType) {
    wstsVxReboot(startType);
}

#ifdef __cplusplus
}
#endif

#endif
