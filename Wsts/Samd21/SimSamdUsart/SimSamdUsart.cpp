// ======================================================================
// \title  SimSamdUsart.cpp
// \brief  Simulation surrogate for the USART driver of fprime-samd
// ======================================================================
#include <Wsts/Samd21/SimSamdUsart/SimSamdUsart.hpp>

#include <algorithm>

namespace Wsts {

SimSamdUsart::SimSamdUsart(const char* compName)
    : SimSamdUsartComponentBase(compName),
      m_configured(false),
      m_started(false),
      m_rxBytes(0),
      m_txBytes(0),
      m_partial(0),
      m_buffer(false),
      m_data() {}

SimSamdUsart::~SimSamdUsart() {
    if (!m_endpoint.empty()) {
        Bus::get().unbind(m_endpoint);
    }
}

void SimSamdUsart::wstsBind(const char* endpoint, const char* options) {
    (void)options;
    m_endpoint = endpoint;
    Bus::get().bindByteStream(m_endpoint, [this](const Bytes& data) {
        std::lock_guard<std::mutex> lock(m_mutex);
        if (m_started) {  // before start() nothing takes what arrives
            m_received.insert(m_received.end(), data.begin(), data.end());
        }
    });
}

void SimSamdUsart::start() {
    FW_ASSERT(m_configured);
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        FW_ASSERT(!m_started);
        m_started = true;
    }
    if (this->isConnected_ready_OutputPort(0)) {
        this->ready_out(0);
    }
}

void SimSamdUsart::transmit(const Fw::Buffer& buffer) {
    // Whether anything is at the other end is not known to a UART
    const U8* data = buffer.getData();
    (void)Bus::get().byteStreamSend(m_endpoint, Bytes(data, data + buffer.getSize()));
}

void SimSamdUsart::send_handler(FwIndexType portNum, Fw::Buffer& fwBuffer) {
    (void)portNum;
    FW_ASSERT(m_configured);
    FW_ASSERT(fwBuffer.getData() != nullptr);
    if (m_sent.size() >= Samd21::UsartDriverConfig::USART_TX_BUFFER_N) {
        this->sendReturnOut_out(0, fwBuffer, Drv::ByteStreamStatus::SEND_RETRY);
        return;
    }
    m_txBytes += static_cast<U32>(fwBuffer.getSize());
    m_sent.push_back(fwBuffer);
    this->transmit(fwBuffer);
}

Drv::ByteStreamStatus SimSamdUsart::sendSync_handler(FwIndexType portNum, Fw::Buffer& sendBuffer) {
    (void)portNum;
    if (sendBuffer.getSize() > 0) {
        FW_ASSERT(sendBuffer.getData() != nullptr);
        this->transmit(sendBuffer);
    }
    return Drv::ByteStreamStatus::OP_OK;
}

void SimSamdUsart::recvReturnIn_handler(FwIndexType portNum, Fw::Buffer& fwBuffer) {
    (void)portNum;
    (void)fwBuffer;
}

void SimSamdUsart::schedIn_handler(FwIndexType portNum, U32 context) {
    (void)portNum;
    (void)context;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        if (!m_started) {
            return;
        }
        m_partial = m_received.size();
    }
    Fw::Time time = this->getTime();
    this->tlmWrite_rxOverflows(0, time);
    this->tlmWrite_rxOverruns(0, time);
    this->tlmWrite_rxBytes(m_rxBytes, time);
    this->tlmWrite_txBytes(m_txBytes, time);
}

bool SimSamdUsart::activeIn_handler(FwIndexType portNum, U32 context) {
    (void)portNum;
    (void)context;
    bool worked = false;
    // What client code sends from here on comes back at the next pass
    for (std::size_t count = m_sent.size(); count > 0; count--) {
        Fw::Buffer sent = m_sent.front();
        m_sent.pop_front();
        if (this->isConnected_sendReturnOut_OutputPort(0)) {
            this->sendReturnOut_out(0, sent, Drv::ByteStreamStatus::OP_OK);
        }
        worked = true;
    }
    // Whole buffers as they fill up, the rest once schedIn has looked
    U8* const data = m_data[m_buffer ? 1 : 0];
    std::size_t size = 0;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        const std::size_t whole = sizeof(m_data[0]);
        size = (m_received.size() >= whole) ? whole : std::min(m_partial, m_received.size());
        const auto end = m_received.begin() + static_cast<std::ptrdiff_t>(size);
        std::copy(m_received.begin(), end, data);
        m_received.erase(m_received.begin(), end);
        m_partial -= std::min(m_partial, size);
    }
    if (size > 0) {
        m_buffer = !m_buffer;
        m_rxBytes += static_cast<U32>(size);
        if (this->isConnected_recv_OutputPort(0)) {
            Fw::Buffer buffer(data, static_cast<Fw::Buffer::SizeType>(size));
            this->recv_out(0, buffer, Drv::ByteStreamStatus::OP_OK);
        }
        worked = true;
    }
    return worked;
}

}  // namespace Wsts
