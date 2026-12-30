/*
 * zephyr/drivers/gpio.h: the Zephyr API shim of fprime-wsts (docs/zephyr.md). What a topology passes to
 * ZephyrGpioDriver::open(). The calls of the GPIO API are not here. The device tree's pin numbers
 * and flags are not known: a pin is told by the node it is of.
 */
#ifndef WSTS_ZEPHYR_DRIVERS_GPIO_H
#define WSTS_ZEPHYR_DRIVERS_GPIO_H

#include <zephyr/device.h>
#include <zephyr/sys/util.h>

typedef uint8_t gpio_pin_t;
typedef uint16_t gpio_dt_flags_t;
typedef uint32_t gpio_flags_t;
typedef uint32_t gpio_port_pins_t;

#define GPIO_ACTIVE_LOW (1 << 0)
#define GPIO_ACTIVE_HIGH (0 << 0)
/* Not macros, as in Zephyr: F Prime's GPIO drivers, and what replaces them, have enumerators of these names */
enum { GPIO_INPUT = 1 << 16, GPIO_OUTPUT = 1 << 17 };

struct gpio_dt_spec {
    const struct device* port;
    gpio_pin_t pin;
    gpio_dt_flags_t dt_flags;
};

#define GPIO_DT_SPEC_GET_BY_IDX(node, prop, idx) {wsts_zephyr_device(node), (idx), 0}
#define GPIO_DT_SPEC_GET(node, prop) GPIO_DT_SPEC_GET_BY_IDX(node, prop, 0)
#define GPIO_DT_SPEC_GET_OR(node, prop, value) GPIO_DT_SPEC_GET_BY_IDX(node, prop, 0)

#endif
