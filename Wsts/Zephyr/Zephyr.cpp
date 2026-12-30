// ======================================================================
// \title  Zephyr.cpp
// \brief  The Zephyr API shim: time, spin locks, printk, reboot, devices by name
//
// A sleep is F Prime's own (Os::Task::delay): simulated time in stepped time, with the
// turn given up meanwhile (Wsts/Os/SimTask).
// ======================================================================
#include <cerrno>
#include <cstdarg>
#include <cstdio>
#include <map>
#include <mutex>
#include <string>
#include <thread>

#include <Fw/Time/TimeInterval.hpp>
#include <Os/Task.hpp>
#include <Wsts/Core/Control.hpp>

#include <zephyr/device.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/printk.h>
#include <zephyr/sys/reboot.h>

namespace {

void sleepUs(std::uint64_t us) {
    if (us == 0) {
        std::this_thread::yield();
        return;
    }
    (void)Os::Task::delay(Fw::TimeInterval(static_cast<U32>(us / 1000000u), static_cast<U32>(us % 1000000u)));
}

std::uint64_t uptimeNs() {
    return Wsts::Control::get().uptimeNs();
}

}  // namespace

extern "C" {

int32_t k_sleep(k_timeout_t timeout) {
    if (timeout.ticks < 0) {
        for (;;) {  // K_FOREVER: nothing here wakes it
            sleepUs(3600u * 1000000ull);
        }
    }
    sleepUs(k_ticks_to_us_floor64(static_cast<std::uint64_t>(timeout.ticks)));
    return 0;
}

int32_t k_msleep(int32_t ms) {
    return k_sleep(K_MSEC(ms));
}

int32_t k_usleep(int32_t us) {
    return k_sleep(K_USEC(us));
}

void k_busy_wait(uint32_t usec_to_wait) {
    sleepUs(usec_to_wait);
}

void k_yield(void) {
    std::this_thread::yield();
}

int64_t k_uptime_ticks(void) {
    return static_cast<int64_t>(uptimeNs() / (1000000000u / CONFIG_SYS_CLOCK_TICKS_PER_SEC));
}

int64_t k_uptime_get(void) {
    return static_cast<int64_t>(uptimeNs() / 1000000u);
}

uint32_t k_uptime_get_32(void) {
    return static_cast<uint32_t>(k_uptime_get());
}

uint32_t k_uptime_seconds(void) {
    return static_cast<uint32_t>(k_uptime_get() / 1000);
}

int64_t k_uptime_delta(int64_t* reftime) {
    const int64_t now = k_uptime_get();
    const int64_t delta = now - *reftime;
    *reftime = now;
    return delta;
}

k_spinlock_key_t k_spin_lock(struct k_spinlock* l) {
    while (__atomic_exchange_n(&l->locked, 1, __ATOMIC_ACQUIRE) != 0) {
        std::this_thread::yield();
    }
    k_spinlock_key_t key;
    key.key = 0;
    return key;
}

int k_spin_trylock(struct k_spinlock* l, k_spinlock_key_t* k) {
    if (__atomic_exchange_n(&l->locked, 1, __ATOMIC_ACQUIRE) != 0) {
        return -EBUSY;
    }
    k->key = 0;
    return 0;
}

void k_spin_unlock(struct k_spinlock* l, k_spinlock_key_t key) {
    (void)key;
    __atomic_store_n(&l->locked, 0, __ATOMIC_RELEASE);
}

void vprintk(const char* fmt, va_list ap) {
    (void)std::vfprintf(stderr, fmt, ap);
}

void printk(const char* fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vprintk(fmt, ap);
    va_end(ap);
}

void sys_reboot(int type) {
    Wsts::Control::get().rebootNow(Wsts::BootKind::SOFTWARE, type == SYS_REBOOT_WARM
                                                                 ? "flight software called sys_reboot(SYS_REBOOT_WARM)"
                                                                 : "flight software called sys_reboot(SYS_REBOOT_COLD)");
}

const struct device* wsts_zephyr_device(const char* name) {
    // Asked for while static objects are made, and never destroyed: they may be used until the end
    static std::mutex* mutex = new std::mutex;
    static std::map<std::string, device>* devices = new std::map<std::string, device>;
    std::lock_guard<std::mutex> lock(*mutex);
    const auto found = devices->emplace(name, device{nullptr, nullptr, nullptr}).first;
    found->second.name = found->first.c_str();
    return &found->second;
}

const struct device* device_get_binding(const char* name) {
    return wsts_zephyr_device(name);
}

bool device_is_ready(const struct device* dev) {
    return dev != nullptr;
}

}  // extern "C"
