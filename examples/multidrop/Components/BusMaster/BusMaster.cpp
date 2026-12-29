#include <Components/BusMaster/BusMaster.hpp>

namespace MultiDrop {

BusMaster::BusMaster(const char* compName) : BusMasterComponentBase(compName) {}

void BusMaster::drvConnected_handler(FwIndexType portNum) {
    (void)portNum;
}

void BusMaster::PING_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U8 address) {
    if (address > MAX_ADDRESS || m_waiting) {
        this->log_WARNING_LO_RequestRefused(address);
        this->cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::VALIDATION_ERROR);
        return;
    }
    m_sequence = static_cast<U8>(m_sequence + 1);
    U8 bytes[FRAME_SIZE];
    encodeFrame(Frame{address, false, m_sequence}, bytes);
    Fw::Buffer buffer(bytes, FRAME_SIZE);
    // Nothing on the line from before is part of the reply. Noise may have looked like the start of a
    // frame, which would take the reply's first bytes for the rest of it
    m_parser.restart();
    if (this->drvSendOut_out(0, buffer) != Drv::ByteStreamStatus::OP_OK) {
        this->cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::EXECUTION_ERROR);
        return;
    }
    m_waiting = true;
    m_address = address;
    m_ticksLeft = TIMEOUT_TICKS;
    m_requests++;
    this->tlmWrite_Requests(m_requests);
    this->log_ACTIVITY_LO_RequestSent(address, m_sequence);
    this->cmdResponse_out(opCode, cmdSeq, Fw::CmdResponse::OK);
}

void BusMaster::drvReceiveIn_handler(FwIndexType portNum, Fw::Buffer& buffer, const Drv::ByteStreamStatus& status) {
    (void)portNum;
    if (status == Drv::ByteStreamStatus::OP_OK) {
        const U8* data = buffer.getData();
        Frame frame{0, false, 0};
        for (FwSizeType i = 0; i < buffer.getSize(); i++) {
            if (m_parser.push(data[i], frame)) {
                this->onFrame(frame);
            }
        }
        this->tlmWrite_BadFrames(m_parser.badFrames());
    }
    this->drvReceiveReturnOut_out(0, buffer);
}

void BusMaster::onFrame(const Frame& frame) {
    if (!m_waiting || !frame.reply || frame.address != m_address || frame.sequence != m_sequence) {
        m_dropped++;
        this->tlmWrite_Dropped(m_dropped);
        this->log_WARNING_LO_FrameDropped(frame.address, frame.reply, frame.sequence);
        return;
    }
    m_waiting = false;
    m_replies++;
    this->tlmWrite_Replies(m_replies);
    this->log_ACTIVITY_HI_ReplyReceived(frame.address, frame.sequence);
}

void BusMaster::run_handler(FwIndexType portNum, U32 context) {
    (void)portNum;
    (void)context;
    if (!m_waiting) {
        return;
    }
    if (m_ticksLeft > 0) {
        m_ticksLeft--;
        return;
    }
    m_waiting = false;
    m_timeouts++;
    this->tlmWrite_Timeouts(m_timeouts);
    this->log_WARNING_HI_ReplyTimeout(m_address, m_sequence);
}

}  // namespace MultiDrop
