#include <Components/Frame/Frame.hpp>

namespace MultiDrop {

namespace {
U8 check(U8 header, U8 sequence) {
    return static_cast<U8>(header ^ sequence ^ 0x5A);
}
}  // namespace

void encodeFrame(const Frame& frame, U8 (&bytes)[FRAME_SIZE]) {
    const U8 header = static_cast<U8>((frame.address & FRAME_ADDRESS_MASK) | (frame.reply ? FRAME_REPLY : 0));
    bytes[0] = FRAME_SYNC;
    bytes[1] = header;
    bytes[2] = frame.sequence;
    bytes[3] = check(header, frame.sequence);
}

bool FrameParser::push(U8 byte, Frame& frame) {
    if (m_count == 0 && byte != FRAME_SYNC) {
        return false;  // between frames: wait for the sync byte
    }
    m_bytes[m_count++] = byte;
    if (m_count < FRAME_SIZE) {
        return false;
    }
    m_count = 0;
    const U8 header = m_bytes[1];
    if (m_bytes[3] != check(header, m_bytes[2]) || (header & 0x60) != 0) {
        m_badFrames++;
        return false;
    }
    frame.address = static_cast<U8>(header & FRAME_ADDRESS_MASK);
    frame.reply = (header & FRAME_REPLY) != 0;
    frame.sequence = m_bytes[2];
    return true;
}

}  // namespace MultiDrop
