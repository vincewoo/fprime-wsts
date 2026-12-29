#include "Components/PowerSwitch/PowerSwitch.hpp"

namespace Components {

PowerSwitch::PowerSwitch(const char* compName) : PowerSwitchComponentBase(compName), m_onLevel(Fw::Logic::HIGH) {}

void PowerSwitch::configure(Fw::Logic onLevel) {
    m_onLevel = onLevel;
    (void)this->write(Fw::On::ON);
}

Drv::GpioStatus PowerSwitch::write(Fw::On state) {
    const bool high = (state == Fw::On::ON) == (m_onLevel == Fw::Logic::HIGH);
    const Drv::GpioStatus status = this->switchWrite_out(0, high ? Fw::Logic::HIGH : Fw::Logic::LOW);
    if (status == Drv::GpioStatus::OP_OK) {
        this->tlmWrite_PowerState(state);
    } else {
        this->log_WARNING_HI_SwitchError(status);
    }
    return status;
}

void PowerSwitch::POWER_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, const Fw::On& state) {
    if (this->write(state) != Drv::GpioStatus::OP_OK) {
        this->cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::EXECUTION_ERROR);
        return;
    }
    this->log_ACTIVITY_HI_PowerSwitched(state);
    this->cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK);
}

}  // namespace Components
