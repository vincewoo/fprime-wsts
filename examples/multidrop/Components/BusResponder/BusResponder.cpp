#include <Components/BusResponder/BusResponder.hpp>
#include <Components/Frame/BoardId.hpp>

namespace MultiDrop {

BusResponder::BusResponder(const char* compName) : BusResponderComponentBase(compName) {}

void BusResponder::drvConnected_handler(FwIndexType portNum) {
    (void)portNum;
}

void BusResponder::drvReceiveIn_handler(FwIndexType portNum, Fw::Buffer& buffer, const Drv::ByteStreamStatus& status) {
    (void)portNum;
    if (status == Drv::ByteStreamStatus::OP_OK) {
        const U8* data = buffer.getData();
        Frame frame{0, false, 0};
        for (FwSizeType i = 0; i < buffer.getSize(); i++) {
            if (!m_parser.push(data[i], frame)) {
                continue;
            }
            if (frame.reply || frame.address != boardAddress()) {
                m_ignored++;  // another board's request, or another board's reply
                continue;
            }
            U8 bytes[FRAME_SIZE];
            encodeFrame(Frame{frame.address, true, frame.sequence}, bytes);
            Fw::Buffer reply(bytes, FRAME_SIZE);
            (void)this->drvSendOut_out(0, reply);
            m_answered++;
        }
    }
    this->drvReceiveReturnOut_out(0, buffer);
}

}  // namespace MultiDrop
