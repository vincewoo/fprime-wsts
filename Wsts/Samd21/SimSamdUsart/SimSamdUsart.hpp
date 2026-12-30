// ======================================================================
// \title  SimSamdUsart.hpp
// \brief  Simulation surrogate for the USART driver of fprime-samd
// ======================================================================
#ifndef WSTS_SIM_SAMD_USART_HPP
#define WSTS_SIM_SAMD_USART_HPP

#include <deque>
#include <mutex>
#include <string>

#include <Wsts/Core/Bus.hpp>
#include <Wsts/Samd21/SimSamdUsart/SimSamdUsartComponentAc.hpp>
#include <samd-config/UsartDriverConfig.hpp>

namespace Wsts {

class SimSamdUsart final : public SimSamdUsartComponentBase {
  public:
    // The driver's configuration enumerations, so that topology code compiles unchanged
    enum class ClockMode : U8 { EXTERNAL = 0x0, INTERNAL = 0x1 };
    enum class CommunicationMode : U8 { ASYNC = 0x0, SYNC = 0x1 };
    enum class RxPinOut : U8 { PAD0 = 0, PAD1 = 1, PAD2 = 2, PAD3 = 3 };
    enum class TxPinOut : U8 { PAD0 = 0, PAD2_XCK_PAD3 = 1, PAD0_RTS_PAD2_CTS_PAD3 = 2 };
    enum class DataOrder : U8 { MSB_FIRST = 0x0, LSB_FIRST = 0x1 };
    enum class Parity : U8 { NONE, EVEN, ODD };
    enum class StopBits : U8 { ONE = 0x0, TWO = 0x1 };
    enum class DataBits : U8 { BITS_8 = 0x0, BITS_9 = 0x1, BITS_5 = 0x5, BITS_6 = 0x6, BITS_7 = 0x7 };
    enum class BaudRate : U32 {
        BAUD_9600 = 9600,
        BAUD_19200 = 19200,
        BAUD_38400 = 38400,
        BAUD_57600 = 57600,
        BAUD_115200 = 115200,
        BAUD_230400 = 230400,
        BAUD_460800 = 460800,
        BAUD_921600 = 921600,
    };

    explicit SimSamdUsart(const char* compName);
    ~SimSamdUsart();

    //! Bind this instance to a WSTS bus endpoint. Called from generated topology code.
    void wstsBind(const char* endpoint, const char* options = "");

    //! The SERCOM, its pins and the line's format are accepted and ignored
    template <typename... Args>
    void configure(Args&&...) {
        m_configured = true;
    }
    void start();

  private:
    void send_handler(FwIndexType portNum, Fw::Buffer& fwBuffer) override;
    void recvReturnIn_handler(FwIndexType portNum, Fw::Buffer& fwBuffer) override;
    void schedIn_handler(FwIndexType portNum, U32 context) override;
    bool activeIn_handler(FwIndexType portNum, U32 context) override;
    Drv::ByteStreamStatus sendSync_handler(FwIndexType portNum, Fw::Buffer& sendBuffer) override;

    void transmit(const Fw::Buffer& buffer);

    std::string m_endpoint;
    bool m_configured;
    bool m_started;
    std::deque<Fw::Buffer> m_sent;  //!< to be returned by activeIn
    U32 m_rxBytes;
    U32 m_txBytes;
    std::mutex m_mutex;           //!< what arrives does so on a thread of the simulation
    std::deque<U8> m_received;    //!< not delivered yet
    std::size_t m_partial;        //!< of those, how many schedIn has seen
    bool m_buffer;                //!< which one is delivered next: the driver has two as well
    U8 m_data[2][Samd21::UsartDriverConfig::USART_RX_BUFFER_SIZE];
};

}  // namespace Wsts

#endif
