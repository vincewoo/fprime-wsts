/*
 * zephyr/drivers/spi.h: the Zephyr API shim of fprime-wsts (docs/zephyr.md). What a topology passes to
 * ZephyrSpiDriver::configure(). The calls of the SPI API are not here.
 */
#ifndef WSTS_ZEPHYR_DRIVERS_SPI_H
#define WSTS_ZEPHYR_DRIVERS_SPI_H

#include <zephyr/device.h>
#include <zephyr/drivers/gpio.h>

typedef uint32_t spi_operation_t;

#define SPI_OP_MODE_MASTER 0U
#define SPI_OP_MODE_SLAVE BIT(0)
#define SPI_MODE_CPOL BIT(1)
#define SPI_MODE_CPHA BIT(2)
#define SPI_MODE_LOOP BIT(3)
#define SPI_TRANSFER_MSB (0U)
#define SPI_TRANSFER_LSB BIT(4)
#define SPI_WORD_SET(word_size) ((word_size) << 5)

struct spi_cs_control {
    struct gpio_dt_spec gpio;
    uint32_t delay;
    bool cs_is_gpio;
};
struct spi_config {
    uint32_t frequency;
    spi_operation_t operation;
    uint16_t slave;
    struct spi_cs_control cs;
    uint16_t word_delay;
};

#endif
