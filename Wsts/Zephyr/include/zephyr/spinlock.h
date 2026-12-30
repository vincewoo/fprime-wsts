/*
 * zephyr/spinlock.h: the Zephyr API shim of fprime-wsts (docs/zephyr.md). Spin locks. A thread that finds one
 * taken lets others run until it is free.
 */
#ifndef WSTS_ZEPHYR_SPINLOCK_H
#define WSTS_ZEPHYR_SPINLOCK_H

#ifdef __cplusplus
extern "C" {
#endif

struct k_spinlock {
    int locked;
#ifdef __cplusplus
    k_spinlock() : locked(0) {}
#endif
};
typedef struct {
    int key;
} k_spinlock_key_t;

k_spinlock_key_t k_spin_lock(struct k_spinlock* l);
/* 0 when it was free and is taken now, else -EBUSY */
int k_spin_trylock(struct k_spinlock* l, k_spinlock_key_t* k);
void k_spin_unlock(struct k_spinlock* l, k_spinlock_key_t key);

#ifdef __cplusplus
}
#endif

#endif
