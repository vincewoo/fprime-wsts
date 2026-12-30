// ======================================================================
// \title  SimGpio.hpp
// \brief  Simulation surrogate for a GPIO pin driver
// ======================================================================
#ifndef WSTS_SIM_GPIO_HPP
#define WSTS_SIM_GPIO_HPP

#include <string>

#include <Os/File.hpp>
#include <Os/Task.hpp>
#include <Wsts/Drv/SimGpio/SimGpioComponentAc.hpp>

namespace Wsts {

class SimGpio final : public SimGpioComponentBase {
  public:
    //! Pin configurations of Drv.LinuxGpioDriver, so topology code written against it
    //! compiles unchanged
    enum GpioConfiguration {
        GPIO_OUTPUT,
        GPIO_INPUT,
        GPIO_INTERRUPT_RISING_EDGE,
        GPIO_INTERRUPT_FALLING_EDGE,
        GPIO_INTERRUPT_BOTH_RISING_AND_FALLING_EDGES,
        MAX_GPIO_CONFIGURATION,
        // The names Zephyr.ZephyrGpioDriver has for the first two
        OUT = GPIO_OUTPUT,
        IN = GPIO_INPUT
    };

    explicit SimGpio(const char* compName);
    ~SimGpio();

    //! Bind this instance to a WSTS bus endpoint. Called from generated topology code.
    void wstsBind(const char* endpoint, const char* options = "");

    //! Stand-in for the driver's open(). The configuration selects which input edges raise
    //! the interrupt port; the device and pin arguments are accepted and ignored.
    template <typename Device, typename Line, typename... Rest>
    Os::File::Status open(Device&&, Line&&, GpioConfiguration configuration, Rest&&...) {
        m_configuration = configuration;
        this->opened();
        return Os::File::OP_OK;
    }
    //! The same for a driver that takes a pin described in one argument (a Zephyr gpio_dt_spec)
    template <typename Line>
    Os::File::Status open(Line&&, GpioConfiguration configuration) {
        m_configuration = configuration;
        this->opened();
        return Os::File::OP_OK;
    }
    template <typename... Args>
    Drv::GpioStatus start(Args&&...) {
        return Drv::GpioStatus::OP_OK;
    }
    // Samd21.GpioDriver of fprime-samd: its enumerations and set-up calls
    enum class Group : U8 { PA = 0, PB = 1 };
    enum class Pin : U8 {
        PIN_0, PIN_1, PIN_2, PIN_3, PIN_4, PIN_5, PIN_6, PIN_7,
        PIN_8, PIN_9, PIN_10, PIN_11, PIN_12, PIN_13, PIN_14, PIN_15,
        PIN_16, PIN_17, PIN_18, PIN_19, PIN_20, PIN_21, PIN_22, PIN_23,
        PIN_24, PIN_25, PIN_26, PIN_27, PIN_28, PIN_29, PIN_30, PIN_31,
    };
    enum class ExternalInterruptMode : U8 { NONE, RISING, FALLING, BOTH };
    //! An input pin. The pull-up or pull-down is ignored: the level is what is set on the endpoint
    template <typename PullMode>
    void configureInput(Group, Pin, PullMode, ExternalInterruptMode mode) {
        m_configuration = (mode == ExternalInterruptMode::RISING)    ? GPIO_INTERRUPT_RISING_EDGE
                          : (mode == ExternalInterruptMode::FALLING) ? GPIO_INTERRUPT_FALLING_EDGE
                          : (mode == ExternalInterruptMode::BOTH)    ? GPIO_INTERRUPT_BOTH_RISING_AND_FALLING_EDGES
                                                                     : GPIO_INPUT;
        this->opened();
    }
    //! An output pin, which drives its first level at once
    void configureOutput(Group group, Pin pin, Fw::Logic initial_state = Fw::Logic::LOW);

    void stop() {}
    void join() {}

  private:
    Drv::GpioStatus gpioWrite_handler(FwIndexType portNum, const Fw::Logic& state) override;
    Drv::GpioStatus gpioRead_handler(FwIndexType portNum, Fw::Logic& state) override;

    //! Input level changed on the simulated pin
    void edge(bool level);
    static Drv::GpioStatus toStatus(int status);
    //! Topology code has set the pin up: a flight driver refuses every access before (NOT_OPENED)
    void opened();

    std::string m_endpoint;
    GpioConfiguration m_configuration;
    bool m_opened = false;
    bool m_early = false;  //!< used before that
};

}  // namespace Wsts

#endif
