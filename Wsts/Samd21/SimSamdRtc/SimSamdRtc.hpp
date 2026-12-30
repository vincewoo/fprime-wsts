// ======================================================================
// \title  SimSamdRtc.hpp
// \brief  Simulation surrogate for the real time clock of fprime-samd: the tick source
// ======================================================================
#ifndef WSTS_SIM_SAMD_RTC_HPP
#define WSTS_SIM_SAMD_RTC_HPP

#include <Wsts/Samd21/SimSamdRtc/SimSamdRtcComponentAc.hpp>

namespace Wsts {

class SimSamdRtc final : public SimSamdRtcComponentBase {
  public:
    // The driver's configuration enumerations, so that topology code compiles unchanged
    enum class TickRate {
        TICK_1_HZ = 1,
        TICK_2_HZ = 2,
        TICK_4_HZ = 4,
        TICK_8_HZ = 8,
        TICK_16_HZ = 16,
        TICK_32_HZ = 32,
        TICK_64_HZ = 64,
        TICK_128_HZ = 128,
    };
    enum class ClockSource { InternalOscillator, ExternalOscillator, UltraLowPowerOscillator };

    explicit SimSamdRtc(const char* compName);
    ~SimSamdRtc() = default;

    void configure(ClockSource source, TickRate rate);
    void enable();

  private:
    bool activeIn_handler(FwIndexType portNum, U32 context) override;

    U32 m_rateHz;
    bool m_pending;  //!< the interrupt has come, and activeIn has not acted on it
    U16 m_overruns;
};

}  // namespace Wsts

#endif
