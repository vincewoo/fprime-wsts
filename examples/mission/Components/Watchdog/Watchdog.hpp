#ifndef COMPONENTS_WATCHDOG_HPP
#define COMPONENTS_WATCHDOG_HPP

#include <atomic>

#include "Components/Watchdog/WatchdogComponentAc.hpp"

namespace Components {

class Watchdog final : public WatchdogComponentBase {
  public:
    explicit Watchdog(const char* compName);
    ~Watchdog() = default;

  private:
    void run_handler(FwIndexType portNum, U32 context) override;
    void STOP_SERVICE_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) override;
    void RESTART_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) override;

    std::atomic<bool> m_serviced;
    bool m_level;
    U32 m_services;
};

}  // namespace Components

#endif
