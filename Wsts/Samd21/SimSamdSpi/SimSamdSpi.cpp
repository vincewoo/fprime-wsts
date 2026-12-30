// ======================================================================
// \title  SimSamdSpi.cpp
// \brief  Simulation surrogate for the SPI driver of fprime-samd
// ======================================================================
#include <Wsts/Samd21/SimSamdSpi/SimSamdSpi.hpp>

#include <algorithm>
#include <cstring>

#include <Wsts/Core/Bus.hpp>

namespace Wsts {

SimSamdSpi::SimSamdSpi(const char* compName)
    : SimSamdSpiComponentBase(compName), m_configured(false), m_hardwareChipSelect(false) {}

void SimSamdSpi::wstsBind(const char* endpoint, const char* options) {
    (void)options;
    m_endpoint = endpoint;
}

void SimSamdSpi::configure(Samd21::SercomKind,
                           U32,
                           DataOrder,
                           ClockPolarity,
                           ClockPhase,
                           DataInPinout,
                           DataOutPinout,
                           RunInStandby,
                           HardwareChipSelect hardware_chipselect) {
    m_hardwareChipSelect = (hardware_chipselect == HardwareChipSelect::ENABLED);
    m_configured = true;
    if (!m_hardwareChipSelect) {
        // The driver deselects every device, and asserts that it can: their pins are configured before it
        for (FwIndexType slot = 0; slot < this->getNum_chipSelectGpioOut_OutputPorts(); slot++) {
            if (this->isConnected_chipSelectGpioOut_OutputPort(slot)) {
                const Drv::GpioStatus status = this->chipSelectGpioOut_out(slot, Fw::Logic::HIGH);
                FW_ASSERT(status == Drv::GpioStatus::OP_OK, static_cast<FwAssertArgType>(status.e), slot);
            }
        }
    }
}

Drv::SpiStatus SimSamdSpi::setBaudRate(U32) {
    return m_configured ? Drv::SpiStatus::SPI_OK : Drv::SpiStatus::SPI_CONFIG_ERR;
}

Drv::SpiStatus SimSamdSpi::setBaudRate_handler(FwIndexType portNum, U32 baud_rate_khz) {
    (void)portNum;
    return this->setBaudRate(baud_rate_khz);
}

Drv::SpiStatus::T SimSamdSpi::transfer(FwIndexType slot, Fw::Buffer& writeBuffer, Fw::Buffer& readBuffer) {
    if (!m_configured) {
        return Drv::SpiStatus::SPI_CONFIG_ERR;
    }
    const bool select = !m_hardwareChipSelect && this->isConnected_chipSelectGpioOut_OutputPort(slot);
    if (select && this->chipSelectGpioOut_out(slot, Fw::Logic::LOW) != Drv::GpioStatus::OP_OK) {
        return Drv::SpiStatus::SPI_OTHER_ERR;
    }
    const Bytes write(writeBuffer.getData(), writeBuffer.getData() + writeBuffer.getSize());
    Bytes read(readBuffer.getSize(), 0);
    const int status = Bus::get().spiTransfer(m_endpoint, write, read);
    (void)std::memcpy(readBuffer.getData(), read.data(), std::min<std::size_t>(read.size(), readBuffer.getSize()));
    if (select) {
        (void)this->chipSelectGpioOut_out(slot, Fw::Logic::HIGH);
    }
    return (status == 0) ? Drv::SpiStatus::SPI_OK : Drv::SpiStatus::SPI_OTHER_ERR;
}

void SimSamdSpi::SpiWriteRead_handler(FwIndexType portNum, Fw::Buffer& writeBuffer, Fw::Buffer& readBuffer) {
    // What the driver asserts of its callers
    FW_ASSERT(writeBuffer.getSize() == readBuffer.getSize(), static_cast<FwAssertArgType>(writeBuffer.getSize()));
    FW_ASSERT((writeBuffer.getSize() > 0) && (writeBuffer.getSize() <= 0xFFFF));
    const bool refused = m_done[portNum].pending;
    Reply& reply = refused ? m_refused[portNum] : m_done[portNum];
    FW_ASSERT(!reply.pending, static_cast<FwAssertArgType>(portNum));
    reply.status = refused ? Drv::SpiStatus::SPI_BUSY_ERR : this->transfer(portNum, writeBuffer, readBuffer);
    reply.write = writeBuffer;
    reply.read = readBuffer;
    reply.pending = true;
}

bool SimSamdSpi::deliver(Reply& record, FwIndexType slot) {
    if (!record.pending) {
        return false;
    }
    Reply reply = record;
    record.pending = false;  // first: the client may start the next transfer from here
    if (this->isConnected_SpiWriteReadComplete_OutputPort(slot)) {
        this->SpiWriteReadComplete_out(slot, reply.write, reply.read, reply.status);
    }
    return true;
}

bool SimSamdSpi::activeIn_handler(FwIndexType portNum, U32 context) {
    (void)portNum;
    (void)context;
    bool delivered = false;
    for (FwIndexType slot = 0; slot < NUM_SPIWRITEREAD_INPUT_PORTS; slot++) {
        delivered = this->deliver(m_refused[slot], slot) || delivered;
        delivered = this->deliver(m_done[slot], slot) || delivered;
    }
    return delivered;
}

}  // namespace Wsts
