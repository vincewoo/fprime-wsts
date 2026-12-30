/*
 * zephyr/device.h: the Zephyr API shim of fprime-wsts (docs/zephyr.md). A device is its name, and is
 * always ready. Drivers' own calls are not here: what flight software says to a device goes through
 * its F Prime driver, which a surrogate replaces.
 */
#ifndef WSTS_ZEPHYR_DEVICE_H
#define WSTS_ZEPHYR_DEVICE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h> /* as the kernel's headers bring it: generated topology code relies on it */

#include <zephyr/devicetree.h>

#ifdef __cplusplus
extern "C" {
#endif

struct device {
    const char* name;
    const void* config;
    void* data;
};

/* The device of a name: always the same one */
const struct device* wsts_zephyr_device(const char* name);

#define DEVICE_DT_GET(node) wsts_zephyr_device(node)
#define DEVICE_DT_GET_OR_NULL(node) wsts_zephyr_device(node)

const struct device* device_get_binding(const char* name);
bool device_is_ready(const struct device* dev);

#ifdef __cplusplus
}
#endif

#endif
