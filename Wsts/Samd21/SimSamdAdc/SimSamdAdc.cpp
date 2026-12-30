// ======================================================================
// \title  SimSamdAdc.cpp
// \brief  Simulation surrogate for the analog to digital converter of fprime-samd
// ======================================================================
#include <Wsts/Samd21/SimSamdAdc/SimSamdAdc.hpp>

namespace Wsts {

SimSamdAdc::SimSamdAdc(const char* compName)
    : SimSamdAdcComponentBase(compName), m_fullScale(0), m_channel(), m_channelConfigured(), m_busy(false), m_port(0), m_result(0) {}

void SimSamdAdc::wstsBind(const char* endpoint, const char* options) {
    this->bindRegister(endpoint, options, [](std::uint32_t) {});  // its interrupt is the end of a conversion
}

void SimSamdAdc::configure(VoltageReference ref, Resolution res, SampleCount samples, U8 samplingTime, Gain gain) {
    (void)ref;
    (void)samplingTime;
    (void)gain;
    // As in the driver: an average has 12 bits
    FW_ASSERT((samples == SampleCount::SAMPLES_1) || (res == Resolution::RES_12BIT), static_cast<FwAssertArgType>(res));
    m_fullScale = (res == Resolution::RES_8BIT) ? 0xFFu : (res == Resolution::RES_10BIT) ? 0x3FFu : 0xFFFu;
}

void SimSamdAdc::configureChannel(FwIndexType portNum, AdcChannel channel) {
    FW_ASSERT(m_fullScale != 0);
    FW_ASSERT((portNum >= 0) && (portNum < NUM_READADC_INPUT_PORTS), static_cast<FwAssertArgType>(portNum));
    FW_ASSERT(!m_channelConfigured[portNum], static_cast<FwAssertArgType>(portNum));
    m_channel[portNum] = static_cast<U32>(channel);
    m_channelConfigured[portNum] = true;
}

Samd21::AdcStatus SimSamdAdc::readAdc_handler(FwIndexType portNum) {
    if (m_fullScale == 0) {
        return Samd21::AdcStatus::ADC_NOT_CONFIGURED;
    }
    if (!m_channelConfigured[portNum]) {
        return Samd21::AdcStatus::ADC_INVALID_CHANNEL;
    }
    if (m_busy) {
        return Samd21::AdcStatus::ADC_BUSY;
    }
    std::uint64_t value = 0;
    if (this->registerRead(4u * static_cast<std::uint64_t>(m_channel[portNum]), 4, value) != 0) {
        value = 0;  // a converter always converts: an input nothing drives reads as ground here
    }
    m_result = static_cast<U32>((value > m_fullScale) ? m_fullScale : value);
    m_port = portNum;
    m_busy = true;
    return Samd21::AdcStatus::ADC_OK;
}

bool SimSamdAdc::activeIn_handler(FwIndexType portNum, U32 context) {
    (void)portNum;
    (void)context;
    if (!m_busy) {
        return false;
    }
    m_busy = false;  // first: the client may start the next conversion from here
    if (this->isConnected_adcResult_OutputPort(m_port)) {
        this->adcResult_out(m_port, m_result, Samd21::AdcStatus::ADC_OK);
    }
    return true;
}

}  // namespace Wsts
