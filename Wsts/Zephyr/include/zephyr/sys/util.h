/*
 * zephyr/sys/util.h: the Zephyr API shim of fprime-wsts (docs/zephyr.md). The macros used most.
 */
#ifndef WSTS_ZEPHYR_SYS_UTIL_H
#define WSTS_ZEPHYR_SYS_UTIL_H

#ifndef BIT
#define BIT(n) (1UL << (n))
#endif
#ifndef ARRAY_SIZE
#define ARRAY_SIZE(array) (sizeof(array) / sizeof((array)[0]))
#endif
#ifndef ARG_UNUSED
#define ARG_UNUSED(x) (void)(x)
#endif

#endif
