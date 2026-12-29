#ifndef COMPONENTS_POWER_SWITCH_HPP
#define COMPONENTS_POWER_SWITCH_HPP

#include "Components/PowerSwitch/PowerSwitchComponentAc.hpp"

namespace Components {

class PowerSwitch final : public PowerSwitchComponentBase {
  public:
    explicit PowerSwitch(const char* compName);
    ~PowerSwitch() = default;

    //! The level of the pin that gives power, and the power on: called once the pin is open.
    //! A pin that is low until then keeps the power off (onLevel HIGH) or on (onLevel LOW)
    void configure(Fw::Logic onLevel);

  private:
    void POWER_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, const Fw::On& state) override;

    Drv::GpioStatus write(Fw::On state);

    Fw::Logic m_onLevel;
};

}  // namespace Components

#endif
