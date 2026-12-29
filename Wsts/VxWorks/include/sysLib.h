/*
 * sysLib.h: the VxWorks API shim of fprime-wsts. The system clock, and the boot types of rebootLib.h.
 *
 * The system clock ticks in simulated time, sysClkRateGet() times a second (60 unless set),
 * from the first simulation tick after the shim first needs it. It stops while the
 * simulation is paused, follows the time scale, and in stepped time its ticks are issued
 * by the stepper, each when the work of the one before is finished.
 */
#ifndef WSTS_VXWORKS_SYSLIB_H
#define WSTS_VXWORKS_SYSLIB_H

#include <vxWorks.h>

/* How the computer starts again: reboot(), sysToMonitor() */
#define BOOT_NORMAL 0x00
#define BOOT_NO_AUTOBOOT 0x01
#define BOOT_CLEAR 0x02
#define BOOT_QUICK_AUTOBOOT 0x04

#ifdef __cplusplus
extern "C" {
#endif

/* reboot() without its hooks (rebootLib.h). Does not return */
STATUS sysToMonitor(int startType);

int sysClkRateGet(void);
/* 1 to 100000 ticks a second */
STATUS sysClkRateSet(int ticksPerSecond);

#ifdef __cplusplus
}
#endif

#endif
