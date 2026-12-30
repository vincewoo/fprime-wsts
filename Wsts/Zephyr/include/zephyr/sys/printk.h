/*
 * zephyr/sys/printk.h: the Zephyr API shim of fprime-wsts (docs/zephyr.md). Written to the deployment's
 * standard error (wsts-logs/sim.log).
 */
#ifndef WSTS_ZEPHYR_SYS_PRINTK_H
#define WSTS_ZEPHYR_SYS_PRINTK_H

#include <stdarg.h>

#ifdef __cplusplus
extern "C" {
#endif

void printk(const char* fmt, ...) __attribute__((format(printf, 1, 2)));
void vprintk(const char* fmt, va_list ap) __attribute__((format(printf, 1, 0)));

#ifdef __cplusplus
}
#endif

#endif
