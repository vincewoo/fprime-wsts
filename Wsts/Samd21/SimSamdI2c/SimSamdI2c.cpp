// ======================================================================
// \title  SimSamdI2c.cpp
// \brief  Simulation surrogate for the I2C driver of fprime-samd
// ======================================================================
#include <Wsts/Samd21/SimSamdI2c/SimSamdI2c.hpp>

#include <algorithm>
#include <cstring>

#include <Wsts/Core/Bus.hpp>

namespace Wsts {

SimSamdI2c::SimSamdI2c(const char* compName)
    : SimSamdI2cComponentBase(compName),
      m_configured(false),
      m_kind(Kind::NONE),
      m_port(0),
      m_notAcknowledged(false),
      m_errors(0) {}

void SimSamdI2c::wstsBind(const char* endpoint, const char* options) {
    (void)options;
    m_endpoint = endpoint;
}

void SimSamdI2c::check(U32 addr, const Fw::Buffer& buffer) const {
    FW_ASSERT(m_configured);
    FW_ASSERT(addr <= 0x7F, static_cast<FwAssertArgType>(addr));
    FW_ASSERT(buffer.getData() != nullptr);
    FW_ASSERT(buffer.getSize() <= 255, static_cast<FwAssertArgType>(buffer.getSize()));
}

void SimSamdI2c::transact(Kind kind, FwIndexType portNum, U32 addr, Fw::Buffer* write, Fw::Buffer* read) {
    Fw::Buffer none;
    if (m_kind != Kind::NONE) {
        // One at a time, and the last one's outcome has not been delivered: refused at once, as by the driver
        this->complete(kind, portNum, (write != nullptr) ? *write : none, (read != nullptr) ? *read : none,
                       Drv::I2cStatus::I2C_OTHER_ERR);
        return;
    }
    Bytes out;
    if (write != nullptr) {
        this->check(addr, *write);
        FW_ASSERT(write->getSize() > 0);
        out.assign(write->getData(), write->getData() + write->getSize());
    }
    Bytes in;
    if (read != nullptr) {
        this->check(addr, *read);
        in.resize(read->getSize(), 0);
    }
    const int status = Bus::get().i2cTransact(m_endpoint, addr, out, in);
    if (read != nullptr) {
        (void)std::memcpy(read->getData(), in.data(), std::min<std::size_t>(in.size(), read->getSize()));
    }
    m_notAcknowledged = (status != 0);
    if (status == 0) {
        m_status = Drv::I2cStatus::I2C_OK;
    } else if (kind == Kind::WRITE_READ) {
        // A device that does not acknowledge the write is found out without an error of the bus
        m_status = (status == Drv::I2cStatus::I2C_READ_ERR) ? Drv::I2cStatus::I2C_READ_ERR : Drv::I2cStatus::I2C_WRITE_ERR;
    } else {
        m_status = (kind == Kind::READ) ? Drv::I2cStatus::I2C_READ_ERR : Drv::I2cStatus::I2C_WRITE_ERR;
    }
    if (status != 0 && (kind != Kind::WRITE_READ || m_status == Drv::I2cStatus::I2C_READ_ERR)) {
        m_errors++;
        this->log_WARNING_LO_I2cBusError(m_sercom, Samd21::I2cDriver_I2cError::LENGTH_ERROR);
    }
    m_kind = kind;
    m_port = portNum;
    m_write = (write != nullptr) ? *write : none;
    m_read = (read != nullptr) ? *read : none;
}

void SimSamdI2c::complete(Kind kind, FwIndexType portNum, Fw::Buffer& write, Fw::Buffer& read, Drv::I2cStatus status) {
    switch (kind) {
        case Kind::WRITE:
            if (this->isConnected_writeComplete_OutputPort(portNum)) {
                this->writeComplete_out(portNum, write, status);
            }
            break;
        case Kind::READ:
            if (this->isConnected_readComplete_OutputPort(portNum)) {
                this->readComplete_out(portNum, read, status);
            }
            break;
        case Kind::WRITE_READ:
            if (this->isConnected_writeReadComplete_OutputPort(portNum)) {
                this->writeReadComplete_out(portNum, write, read, status);
            }
            break;
        case Kind::NONE:
        default:
            break;
    }
}

void SimSamdI2c::write_handler(FwIndexType portNum, U32 addr, Fw::Buffer& buffer) {
    this->transact(Kind::WRITE, portNum, addr, &buffer, nullptr);
}

void SimSamdI2c::read_handler(FwIndexType portNum, U32 addr, Fw::Buffer& buffer) {
    this->transact(Kind::READ, portNum, addr, nullptr, &buffer);
}

void SimSamdI2c::writeRead_handler(FwIndexType portNum, U32 addr, Fw::Buffer& writeBuffer, Fw::Buffer& readBuffer) {
    this->transact(Kind::WRITE_READ, portNum, addr, &writeBuffer, &readBuffer);
}

bool SimSamdI2c::activeIn_handler(FwIndexType portNum, U32 context) {
    (void)portNum;
    (void)context;
    if (m_kind == Kind::NONE) {
        return false;
    }
    if (m_status == Drv::I2cStatus::I2C_OK) {
        this->log_WARNING_LO_I2cBusError_ThrottleClear();
    }
    const Kind kind = m_kind;
    Fw::Buffer write = m_write;
    Fw::Buffer read = m_read;
    m_kind = Kind::NONE;  // first: the client may start the next transaction from here
    this->complete(kind, m_port, write, read, m_status);
    return true;
}

void SimSamdI2c::reportTelemetryIn_handler(FwIndexType portNum, U32 context) {
    (void)portNum;
    (void)context;
    const Fw::Time now = this->getTime();
    this->tlmWrite_BusErrorCount(m_errors, now);
    this->tlmWrite_StallRecoveryCount(0, now);
    this->tlmWrite_BusState(Samd21::I2cDriver_I2cBusState::IDLE, now);
    this->tlmWrite_ClockHold(false, now);
    this->tlmWrite_ReceiveNotAcknowledged(m_notAcknowledged, now);
    this->tlmWrite_DeviceOnBus(Samd21::I2cDriver_DeviceOnBusFlag::NONE, now);
}

void SimSamdI2c::CLEAR_ERRORS_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
    m_errors = 0;
    this->log_WARNING_LO_I2cBusError_ThrottleClear();
    this->cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK);
}

}  // namespace Wsts
