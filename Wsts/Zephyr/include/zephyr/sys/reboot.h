/*
 * zephyr/sys/reboot.h: the Zephyr API shim of fprime-wsts (docs/zephyr.md). Resets the simulated computer
 * (docs/user-guide/reboots.md).
 */
#ifndef WSTS_ZEPHYR_SYS_REBOOT_H
#define WSTS_ZEPHYR_SYS_REBOOT_H

#ifdef __cplusplus
extern "C" {
#endif

#define SYS_REBOOT_WARM 0
#define SYS_REBOOT_COLD 1

void sys_reboot(int type) __attribute__((noreturn));

#ifdef __cplusplus
}
#endif

#endif
