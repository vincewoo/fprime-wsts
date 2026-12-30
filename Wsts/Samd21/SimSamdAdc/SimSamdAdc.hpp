// ======================================================================
// \title  SimSamdAdc.hpp
// \brief  Simulation surrogate for the analog to digital converter of fprime-samd
// ======================================================================
#ifndef WSTS_SIM_SAMD_ADC_HPP
#define WSTS_SIM_SAMD_ADC_HPP

#include <Wsts/Core/RegisterSurrogate.hpp>
#include <Wsts/Samd21/SimSamdAdc/SimSamdAdcComponentAc.hpp>

namespace Wsts {

class SimSamdAdc final : public SimSamdAdcComponentBase, public RegisterSurrogate {
  public:
    // The driver's configuration enumerations, so that topology code compiles unchanged
    enum class VoltageReference : U8 { INT1V = 0, INTVCC0 = 1, INTVCC1 = 2, VREFA = 3, VREFB = 4 };
    enum class Resolution : U8 { RES_8BIT = 0, RES_10BIT = 1, RES_12BIT = 2 };
    enum class SampleCount : U8 {
        SAMPLES_1 = 0,
        SAMPLES_2 = 1,
        SAMPLES_4 = 2,
        SAMPLES_8 = 3,
        SAMPLES_16 = 4,
        SAMPLES_32 = 5,
        SAMPLES_64 = 6,
        SAMPLES_128 = 7,
        SAMPLES_256 = 8,
        SAMPLES_512 = 9,
        SAMPLES_1024 = 10
    };
    enum class Gain : U8 { GAIN_1X = 0, GAIN_DIV2 = 0xF };
    enum class AdcChannel : U8 {
        AIN0 = 0,
        AIN1 = 1,
        AIN2 = 2,
        AIN3 = 3,
        AIN4 = 4,
        AIN5 = 5,
        AIN6 = 6,
        AIN7 = 7,
        AIN8 = 8,
        AIN9 = 9,
        AIN10 = 10,
        AIN11 = 11,
        AIN12 = 12,
        AIN13 = 13,
        AIN14 = 14,
        AIN15 = 15,
        AIN16 = 16,
        AIN17 = 17,
        AIN18 = 18,
        AIN19 = 19,
        TEMP = 0x18,
        BANDGAP = 0x19,
        SCALEDIOVCC = 0x1A
    };

    explicit SimSamdAdc(const char* compName);
    ~SimSamdAdc() = default;

    //! Bind this instance to a WSTS register endpoint. Called from generated topology code.
    void wstsBind(const char* endpoint, const char* options = "");

    void configure(VoltageReference ref, Resolution res, SampleCount samples, U8 samplingTime, Gain gain);
    void configureChannel(FwIndexType portNum, AdcChannel channel);

  private:
    Samd21::AdcStatus readAdc_handler(FwIndexType portNum) override;
    bool activeIn_handler(FwIndexType portNum, U32 context) override;

    U32 m_fullScale;  //!< the largest result; 0: not configured
    U32 m_channel[NUM_READADC_INPUT_PORTS];
    bool m_channelConfigured[NUM_READADC_INPUT_PORTS];
    bool m_busy;  //!< a result waits for activeIn
    FwIndexType m_port;
    U32 m_result;
};

}  // namespace Wsts

#endif
