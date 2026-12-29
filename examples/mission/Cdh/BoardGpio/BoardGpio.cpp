// ======================================================================
// \title  BoardGpio.cpp
// \brief  A pin of the command and data handling board's GPIO controller
// ======================================================================
#include <Cdh/BoardGpio/BoardGpio.hpp>

#include <vxWorks.h>
#include <subsys/gpio/vxbGpioLib.h>

namespace Cdh {

namespace {
constexpr U32 PINS_PER_CONTROLLER = 32;
}

BoardGpio::BoardGpio(const char* compName) : BoardGpioComponentBase(compName) {}

Os::File::Status BoardGpio::open(U32 controller, U32 pin, GpioConfiguration configuration) {
    m_pin = controller * PINS_PER_CONTROLLER + pin;
    if (vxbGpioAlloc(m_pin) != OK) {
        return Os::File::NO_PERMISSION;
    }
    const bool output = configuration == GPIO_OUTPUT;
    if (output && vxbGpioSetValue(m_pin, GPIO_VALUE_LOW) != OK) {
        return Os::File::OTHER_ERROR;
    }
    if (vxbGpioSetDir(m_pin, output ? GPIO_DIR_OUTPUT : GPIO_DIR_INPUT) != OK) {
        return Os::File::OTHER_ERROR;
    }
    m_open = true;
    return Os::File::OP_OK;
}

Drv::GpioStatus BoardGpio::gpioWrite_handler(FwIndexType portNum, const Fw::Logic& state) {
    (void)portNum;
    if (!m_open) {
        return Drv::GpioStatus::NOT_OPENED;
    }
    return vxbGpioSetValue(m_pin, (state == Fw::Logic::HIGH) ? GPIO_VALUE_HIGH : GPIO_VALUE_LOW) == OK
               ? Drv::GpioStatus::OP_OK
               : Drv::GpioStatus::UNKNOWN_ERROR;
}

Drv::GpioStatus BoardGpio::gpioRead_handler(FwIndexType portNum, Fw::Logic& state) {
    (void)portNum;
    if (!m_open) {
        return Drv::GpioStatus::NOT_OPENED;
    }
    state = (vxbGpioGetValue(m_pin) == GPIO_VALUE_HIGH) ? Fw::Logic::HIGH : Fw::Logic::LOW;
    return Drv::GpioStatus::OP_OK;
}

}  // namespace Cdh
