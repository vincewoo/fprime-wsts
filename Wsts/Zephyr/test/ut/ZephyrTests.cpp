// ======================================================================
// \title  ZephyrTests.cpp
// \brief  The Zephyr API shim: what the calls do, on the simulation's clock
//
// The simulation's ticks come from the built-in ticker.
// ======================================================================
#include <gtest/gtest.h>

#include <atomic>
#include <cerrno>
#include <chrono>
#include <functional>
#include <string>
#include <thread>

#include <Wsts/Core/Boot.hpp>
#include <Wsts/Core/Control.hpp>

#include <sys/wait.h>
#include <unistd.h>

#include <zephyr/device.h>
#include <zephyr/drivers/gpio.h>
#include <zephyr/drivers/i2c.h>
#include <zephyr/drivers/spi.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/printk.h>
#include <zephyr/sys/reboot.h>

// After Zephyr's, whose macros must not get in their way: generated code includes them in either order
#include <Wsts/Drv/SimByteStream/SimByteStream.hpp>
#include <Wsts/Drv/SimGpio/SimGpio.hpp>
#include <Wsts/Drv/SimI2c/SimI2c.hpp>
#include <Wsts/Drv/SimSpi/SimSpi.hpp>

using Wsts::Control;

int main(int argc, char** argv) {
    ::testing::InitGoogleTest(&argc, argv);
    return RUN_ALL_TESTS();
}

namespace {

bool eventually(const std::function<bool()>& condition) {
    const auto until = std::chrono::steady_clock::now() + std::chrono::seconds(5);
    while (!condition()) {
        if (std::chrono::steady_clock::now() > until) {
            return false;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    }
    return true;
}

//! The exit status of a child that does this
int inAChild(void (*body)()) {
    const pid_t child = ::fork();
    if (child == 0) {
        body();
        ::_exit(1);
    }
    int status = 0;
    (void)::waitpid(child, &status, 0);
    return WIFEXITED(status) ? WEXITSTATUS(status) : -1;
}

}  // namespace

TEST(Timeouts, AreKernelTicksRoundedUp) {
    EXPECT_EQ(K_MSEC(3000).ticks, 3 * CONFIG_SYS_CLOCK_TICKS_PER_SEC);
    EXPECT_EQ(K_SECONDS(2).ticks, K_MSEC(2000).ticks);
    EXPECT_EQ(K_MINUTES(1).ticks, K_SECONDS(60).ticks);
    EXPECT_EQ(K_USEC(1).ticks, 1) << "never shorter than asked";
    EXPECT_EQ(K_MSEC(-5).ticks, 0);
    EXPECT_TRUE(K_TIMEOUT_EQ(K_NO_WAIT, K_MSEC(0)));
    EXPECT_FALSE(K_TIMEOUT_EQ(K_FOREVER, K_NO_WAIT));
    EXPECT_EQ(k_ticks_to_us_floor64(1), 1000000u / CONFIG_SYS_CLOCK_TICKS_PER_SEC);
    EXPECT_EQ(k_ticks_to_ms_floor64(k_ms_to_ticks_ceil64(250)), 250u);
}

TEST(Time, SleepsAtLeastAsLongAsAsked) {
    const auto began = std::chrono::steady_clock::now();
    EXPECT_EQ(k_sleep(K_MSEC(20)), 0);
    EXPECT_EQ(k_msleep(10), 0);
    EXPECT_EQ(k_usleep(5000), 0);
    k_busy_wait(5000);
    EXPECT_GE(std::chrono::steady_clock::now() - began, std::chrono::milliseconds(40));
    k_yield();
    EXPECT_EQ(k_sleep(K_NO_WAIT), 0);
}

TEST(Time, TheUptimeIsSimulatedTime) {
    Control& control = Control::get();
    control.startInternalTicker(100);
    ASSERT_TRUE(eventually([]() { return k_uptime_get() >= 50; }));
    std::string error;
    ASSERT_TRUE(control.execLine(R"({"op": "pause"})", error)) << error;
    std::this_thread::sleep_for(std::chrono::milliseconds(50));
    const int64_t paused = k_uptime_get();
    std::this_thread::sleep_for(std::chrono::milliseconds(50));
    EXPECT_EQ(k_uptime_get(), paused);
    EXPECT_EQ(k_uptime_get_32(), static_cast<uint32_t>(paused));
    EXPECT_EQ(k_uptime_seconds(), static_cast<uint32_t>(paused / 1000));
    EXPECT_EQ(k_ticks_to_ms_floor64(static_cast<uint64_t>(k_uptime_ticks())), static_cast<uint64_t>(paused));
    int64_t since = paused - 7;
    EXPECT_EQ(k_uptime_delta(&since), 7);
    EXPECT_EQ(since, paused);
    ASSERT_TRUE(control.execLine(R"({"op": "resume"})", error)) << error;
    EXPECT_TRUE(eventually([paused]() { return k_uptime_get() > paused; }));
    control.stopInternalTicker();
}

TEST(SpinLock, KeepsOthersOut) {
    struct k_spinlock lock;
    k_spinlock_key_t key = k_spin_lock(&lock);
    k_spinlock_key_t other;
    EXPECT_EQ(k_spin_trylock(&lock, &other), -EBUSY);
    std::atomic<bool> in{false};
    std::thread waiter([&]() {
        const k_spinlock_key_t its = k_spin_lock(&lock);
        in.store(true);
        k_spin_unlock(&lock, its);
    });
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
    EXPECT_FALSE(in.load());
    k_spin_unlock(&lock, key);
    waiter.join();
    EXPECT_TRUE(in.load());
    EXPECT_EQ(k_spin_trylock(&lock, &other), 0);
    k_spin_unlock(&lock, other);
}

TEST(Devices, AreTheirNames) {
    const struct device* uart = DEVICE_DT_GET(DT_NODELABEL(cdc_acm_uart0));
    ASSERT_NE(uart, nullptr);
    EXPECT_STREQ(uart->name, "cdc_acm_uart0");
    EXPECT_TRUE(device_is_ready(uart));
    EXPECT_EQ(uart, DEVICE_DT_GET(DT_NODELABEL(cdc_acm_uart0))) << "the same one each time";
    EXPECT_NE(uart, DEVICE_DT_GET(DT_NODELABEL(uart1)));
    EXPECT_FALSE(device_is_ready(nullptr));
}

// What topology code calls on the drivers of fprime-zephyr, on what replaces them
TEST(Drivers, TakeWhatTheTopologyOfAZephyrProjectGivesThem) {
    static const struct gpio_dt_spec led = GPIO_DT_SPEC_GET(DT_NODELABEL(led0), gpios);
    const struct device* bus = DEVICE_DT_GET(DT_NODELABEL(i2c0));
    struct spi_config config = {};
    config.frequency = 1000000;
    Wsts::SimI2c i2c("i2c");
    Wsts::SimSpi spi("spi");
    Wsts::SimGpio gpio("gpio");
    Wsts::SimByteStream uart("uart");
    EXPECT_EQ(i2c.open(bus), Drv::I2cStatus::I2C_OK);
    EXPECT_TRUE(i2c.open("/dev/i2c-0")) << "Drv.LinuxI2cDriver's own";
    spi.configure(bus, config);
    EXPECT_EQ(gpio.open(led, Wsts::SimGpio::GpioConfiguration::OUT), Os::File::OP_OK);
    uart.configure(DEVICE_DT_GET(DT_NODELABEL(uart0)), 115200, UART_CFG_FLOW_CTRL_NONE);
    EXPECT_EQ(uart.start(3, 4096), Os::Task::OP_OK);
    uart.stop();
    EXPECT_EQ(uart.join(), Os::Task::OP_OK);
}

TEST(Console, PrintsToStandardError) {
    ::testing::internal::CaptureStderr();
    printk("%s %d\n", "ready", 7);
    EXPECT_EQ(::testing::internal::GetCapturedStderr(), "ready 7\n");
}

TEST(Reboot, ResetsTheSimulatedComputer) {
    EXPECT_EQ(inAChild([]() { sys_reboot(SYS_REBOOT_COLD); }), Wsts::Boot::EXIT_CODE);
    EXPECT_EQ(inAChild([]() { sys_reboot(SYS_REBOOT_WARM); }), Wsts::Boot::EXIT_CODE);
}
