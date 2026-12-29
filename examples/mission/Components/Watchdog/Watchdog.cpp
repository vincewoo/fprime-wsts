#include "Components/Watchdog/Watchdog.hpp"

#include <sys/reboot.h>
#include <unistd.h>

#include <cerrno>

#include <Fw/Logger/Logger.hpp>

namespace Components {

Watchdog::Watchdog(const char* compName)
    : WatchdogComponentBase(compName), m_serviced(true), m_level(false), m_services(0) {}

void Watchdog::run_handler(FwIndexType portNum, U32 context) {
    (void)portNum;
    (void)context;
    if (!m_serviced) {
        return;
    }
    m_level = !m_level;
    const Drv::GpioStatus status = this->serviceWrite_out(0, m_level ? Fw::Logic::HIGH : Fw::Logic::LOW);
    if (status != Drv::GpioStatus::OP_OK) {
        this->log_WARNING_HI_ServiceError(status);
        return;
    }
    this->tlmWrite_Services(++m_services);
}

void Watchdog::STOP_SERVICE_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
    m_serviced = false;
    this->log_WARNING_HI_ServiceStopped();
    this->cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK);
}

void Watchdog::RESTART_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
    this->log_WARNING_HI_Restarting();
    ::sync();
    (void)::reboot(RB_AUTOBOOT);  // returns only when it is refused
    Fw::Logger::log("[ERROR] reboot: errno %d\n", errno);
    this->cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::EXECUTION_ERROR);
}

}  // namespace Components
