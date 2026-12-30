// ======================================================================
// \title  SimSamdSpi.hpp
// \brief  Simulation surrogate for the SPI driver of fprime-samd
// ======================================================================
#ifndef WSTS_SIM_SAMD_SPI_HPP
#define WSTS_SIM_SAMD_SPI_HPP

#include <string>

#include <Wsts/Samd21/SimSamdSpi/SimSamdSpiComponentAc.hpp>
#include <fprime-samd/Drv/Types/SercomKindEnumAc.hpp>

namespace Wsts {

class SimSamdSpi final : public SimSamdSpiComponentBase {
  public:
    // The driver's configuration enumerations, so that topology code compiles unchanged
    enum class DataOrder { MSB = 0, LSB = 1 };
    enum class ClockPolarity { IdleLow = 0, IdleHigh = 1 };
    enum class ClockPhase { SampleOnLeadingSck = 0, SampleOnTrailingSck = 1 };
    enum class DataInPinout { PAD0 = 0x0, PAD1 = 0x1, PAD2 = 0x2, PAD3 = 0x3 };
    enum class DataOutPinout {
        MOSI_0_SCK_1_CS_2 = 0x0,
        MOSI_2_SCK_3_CS_1 = 0x1,
        MOSI_3_SCK_1_CS_2 = 0x2,
        MOSI_0_SCK_3_CS_1 = 0x3
    };
    enum class RunInStandby { DISABLED, ENABLED };
    enum class HardwareChipSelect { DISABLED = 0, ENABLED = 1 };
    enum class CharacterSize { BITS_8 = 0x0, BITS_9 = 0x1 };

    explicit SimSamdSpi(const char* compName);
    ~SimSamdSpi() = default;

    //! Bind this instance to a WSTS bus endpoint. Called from generated topology code.
    void wstsBind(const char* endpoint, const char* options = "");

    //! All but who drives the chip select is accepted and ignored
    void configure(Samd21::SercomKind sercom,
                   U32 baud_rate_khz,
                   DataOrder data_order,
                   ClockPolarity clock_polarity,
                   ClockPhase clock_phase,
                   DataInPinout data_in_pinout,
                   DataOutPinout data_out_pinout,
                   RunInStandby run_in_standby,
                   HardwareChipSelect hardware_chipselect);
    Drv::SpiStatus setBaudRate(U32 baud_rate_khz);

  private:
    struct Reply {
        Fw::Buffer write;
        Fw::Buffer read;
        Drv::SpiStatus::T status = Drv::SpiStatus::SPI_OK;
        bool pending = false;
    };

    void SpiWriteRead_handler(FwIndexType portNum, Fw::Buffer& writeBuffer, Fw::Buffer& readBuffer) override;
    Drv::SpiStatus setBaudRate_handler(FwIndexType portNum, U32 baud_rate_khz) override;
    bool activeIn_handler(FwIndexType portNum, U32 context) override;

    Drv::SpiStatus::T transfer(FwIndexType slot, Fw::Buffer& writeBuffer, Fw::Buffer& readBuffer);
    bool deliver(Reply& record, FwIndexType slot);

    std::string m_endpoint;
    bool m_configured;
    bool m_hardwareChipSelect;
    Reply m_done[NUM_SPIWRITEREAD_INPUT_PORTS];
    //! Asked for while the slot's last outcome was not delivered yet
    Reply m_refused[NUM_SPIWRITEREAD_INPUT_PORTS];
};

}  // namespace Wsts

#endif
