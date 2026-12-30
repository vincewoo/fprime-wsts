// ======================================================================
// \title  SimSamdI2c.hpp
// \brief  Simulation surrogate for the I2C driver of fprime-samd
// ======================================================================
#ifndef WSTS_SIM_SAMD_I2C_HPP
#define WSTS_SIM_SAMD_I2C_HPP

#include <string>

#include <Wsts/Samd21/SimSamdI2c/SimSamdI2cComponentAc.hpp>

namespace Wsts {

class SimSamdI2c final : public SimSamdI2cComponentBase {
  public:
    // The driver's configuration enumerations, so that topology code compiles unchanged
    enum class SclLowTimeout { DISABLED = 0, ENABLED = 1 };
    enum class InactiveTimeout { DISABLED = 0x0, TIMEOUT_55_US = 0x1, TIMEOUT_105_US = 0x2, TIMEOUT_205_US = 0x3 };
    enum class ClockStretchMode { ALWAYS = 0x0, AFTER_ACK = 0x1 };
    enum class Frequency : U32 {
        STANDARD_100KHZ = 100000,
        FAST_400KHZ = 400000,
        FAST_PLUS_1MHZ = 1000000,
        HIGH_SPEED_3400KHZ = 3400000
    };
    enum class ClientSclLowTimeout { DISABLED = 0x0, ENABLED = 0x1 };
    enum class HostSclLowTimeout { DISABLED = 0x0, ENABLED = 0x1 };
    enum class SdaHold { DISABLED = 0x0, HOLD_75_NS = 0x1, HOLD_450_NS = 0x2, HOLD_600_NS = 0x3 };
    enum class PinUsage { TWO_WIRE = 0x0, FOUR_WIRE = 0x1 };
    enum class RunInStandby { DISABLED, ENABLED };

    explicit SimSamdI2c(const char* compName);
    ~SimSamdI2c() = default;

    //! Bind this instance to a WSTS bus endpoint. Called from generated topology code.
    void wstsBind(const char* endpoint, const char* options = "");

    //! The bus's timing is accepted and ignored
    template <typename... Args>
    void configure(Samd21::SercomKind sercom, Args&&...) {
        m_sercom = sercom;
        m_configured = true;
    }

  private:
    enum class Kind { NONE, WRITE, READ, WRITE_READ };

    void write_handler(FwIndexType portNum, U32 addr, Fw::Buffer& buffer) override;
    void read_handler(FwIndexType portNum, U32 addr, Fw::Buffer& buffer) override;
    void writeRead_handler(FwIndexType portNum, U32 addr, Fw::Buffer& writeBuffer, Fw::Buffer& readBuffer) override;
    void reportTelemetryIn_handler(FwIndexType portNum, U32 context) override;
    bool activeIn_handler(FwIndexType portNum, U32 context) override;
    void CLEAR_ERRORS_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) override;

    void transact(Kind kind, FwIndexType portNum, U32 addr, Fw::Buffer* write, Fw::Buffer* read);
    //! What the driver asserts of its callers
    void check(U32 addr, const Fw::Buffer& buffer) const;
    void complete(Kind kind, FwIndexType portNum, Fw::Buffer& write, Fw::Buffer& read, Drv::I2cStatus status);

    std::string m_endpoint;
    Samd21::SercomKind m_sercom;
    bool m_configured;
    // The transaction whose outcome waits for activeIn
    Kind m_kind;
    FwIndexType m_port;
    Fw::Buffer m_write;
    Fw::Buffer m_read;
    Drv::I2cStatus m_status;
    bool m_notAcknowledged;
    U32 m_errors;
};

}  // namespace Wsts

#endif
