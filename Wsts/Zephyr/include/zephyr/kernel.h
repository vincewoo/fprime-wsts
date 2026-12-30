/*
 * zephyr/kernel.h: the Zephyr API shim of fprime-wsts (docs/zephyr.md). Sleeping, the uptime, and what the
 * header brings with it. Time is the simulation's.
 */
#ifndef WSTS_ZEPHYR_KERNEL_H
#define WSTS_ZEPHYR_KERNEL_H

#define WSTS_ZEPHYR_SHIM 1

#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include <zephyr/device.h>
#include <zephyr/spinlock.h>
#include <zephyr/sys/printk.h>
#include <zephyr/sys/util.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Kernel ticks: ten thousand a second, Zephyr's default on most boards */
#ifndef CONFIG_SYS_CLOCK_TICKS_PER_SEC
#define CONFIG_SYS_CLOCK_TICKS_PER_SEC 10000
#endif

typedef int64_t k_ticks_t;
typedef struct {
    k_ticks_t ticks;
} k_timeout_t;

/* A timeout, from microseconds: rounded up to a tick, as in the kernel. Negative: none */
static inline k_timeout_t wsts_zephyr_timeout_us(int64_t us) {
    k_timeout_t timeout;
    timeout.ticks = us <= 0 ? 0 : (us * CONFIG_SYS_CLOCK_TICKS_PER_SEC + 999999) / 1000000;
    return timeout;
}
static inline k_timeout_t wsts_zephyr_timeout_ticks(k_ticks_t ticks) {
    k_timeout_t timeout;
    timeout.ticks = ticks;
    return timeout;
}

#define K_NO_WAIT wsts_zephyr_timeout_ticks(0)
#define K_FOREVER wsts_zephyr_timeout_ticks(-1)
#define K_TICKS(t) wsts_zephyr_timeout_ticks(t)
#define K_USEC(t) wsts_zephyr_timeout_us((int64_t)(t))
#define K_MSEC(ms) wsts_zephyr_timeout_us((int64_t)(ms) * 1000)
#define K_SECONDS(s) wsts_zephyr_timeout_us((int64_t)(s) * 1000000)
#define K_MINUTES(m) K_SECONDS((int64_t)(m) * 60)
#define K_HOURS(h) K_MINUTES((int64_t)(h) * 60)
#define K_TIMEOUT_EQ(a, b) ((a).ticks == (b).ticks)

/* Each returns 0: nothing wakes a sleeping thread early here */
int32_t k_sleep(k_timeout_t timeout);
int32_t k_msleep(int32_t ms);
int32_t k_usleep(int32_t us);
void k_busy_wait(uint32_t usec_to_wait);
void k_yield(void);

/* Simulated time since the computer booted */
int64_t k_uptime_ticks(void);
int64_t k_uptime_get(void);
uint32_t k_uptime_get_32(void);
uint32_t k_uptime_seconds(void);
/* Milliseconds since *reftime, which becomes now */
int64_t k_uptime_delta(int64_t* reftime);

static inline uint64_t k_ticks_to_us_floor64(uint64_t t) { return t * 1000000u / CONFIG_SYS_CLOCK_TICKS_PER_SEC; }
static inline uint64_t k_ticks_to_ms_floor64(uint64_t t) { return t * 1000u / CONFIG_SYS_CLOCK_TICKS_PER_SEC; }
static inline uint64_t k_us_to_ticks_ceil64(uint64_t t) {
    return (t * CONFIG_SYS_CLOCK_TICKS_PER_SEC + 999999u) / 1000000u;
}
static inline uint64_t k_ms_to_ticks_ceil64(uint64_t t) { return k_us_to_ticks_ceil64(t * 1000u); }

#ifdef __cplusplus
}
#endif

#endif
