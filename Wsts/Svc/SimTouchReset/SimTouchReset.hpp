// ======================================================================
// \title  SimTouchReset.hpp
// \brief  In place of a component that reboots a board into its boot loader: does nothing
// ======================================================================
#ifndef WSTS_SIM_TOUCH_RESET_HPP
#define WSTS_SIM_TOUCH_RESET_HPP

#include <Fw/Types/SuccessEnumAc.hpp>
#include <Wsts/Svc/SimTouchReset/SimTouchResetComponentAc.hpp>

namespace Wsts {

class SimTouchReset final : public SimTouchResetComponentBase {
  public:
    explicit SimTouchReset(const char* compName) : SimTouchResetComponentBase(compName) {}
    ~SimTouchReset() = default;

    //! Stand-in for the component's configure(): the device to watch is accepted and ignored
    template <typename... Args>
    Fw::Success configure(Args&&...) {
        return Fw::Success::SUCCESS;
    }
};

}  // namespace Wsts

#endif
