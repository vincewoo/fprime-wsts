#ifndef COMPONENTS_IMU_MANAGER_HPP
#define COMPONENTS_IMU_MANAGER_HPP

#include "Components/ImuManager/ImuManagerComponentAc.hpp"

namespace Components {

class ImuManager final : public ImuManagerComponentBase {
  public:
    static constexpr U32 I2C_ADDRESS = 0x68;
    static constexpr U8 REG_CONFIG = 0x1A;
    static constexpr U8 LOW_PASS_44_HZ = 3;  //!< the IMU starts with a bandwidth of 260 Hz
    static constexpr U8 REG_ACCEL_XOUT_H = 0x3B;
    static constexpr U8 REG_WHO_AM_I = 0x75;

    explicit ImuManager(const char* compName);
    ~ImuManager() = default;

  private:
    void run_handler(FwIndexType portNum, U32 context) override;

    //! Read `size` bytes starting at register `reg`
    Drv::I2cStatus readRegisters(U8 reg, U8* data, U32 size);

    //! Set the low-pass filter
    Drv::I2cStatus writeConfiguration();

    bool m_detected;
    bool m_configured;  //!< since the last failed read: an IMU that did not answer may have lost its power
    bool m_failing;
    U32 m_errors;
    U32 m_consecutiveErrors;
};

}  // namespace Components

#endif
