// ======================================================================
// \title  BoardGpio.hpp
// \brief  A pin of the command and data handling board's GPIO controller
// ======================================================================
#ifndef CDH_BOARD_GPIO_HPP
#define CDH_BOARD_GPIO_HPP

#include <Cdh/BoardGpio/BoardGpioComponentAc.hpp>
#include <Os/File.hpp>

namespace Cdh {

class BoardGpio final : public BoardGpioComponentBase {
  public:
    enum GpioConfiguration { GPIO_OUTPUT, GPIO_INPUT };

    explicit BoardGpio(const char* compName);
    ~BoardGpio() = default;

    //! Take a pin of a controller. An output is low from here on
    Os::File::Status open(U32 controller, U32 pin, GpioConfiguration configuration);

  private:
    Drv::GpioStatus gpioWrite_handler(FwIndexType portNum, const Fw::Logic& state) override;
    Drv::GpioStatus gpioRead_handler(FwIndexType portNum, Fw::Logic& state) override;

    U32 m_pin = 0;
    bool m_open = false;
};

}  // namespace Cdh

#endif
