// ======================================================================
// \title  Frame.hpp
// \brief  The frame on the shared serial line
//
// Four bytes: a sync byte, a header (bit 7: a reply from a board, bits 0-4: the board's
// address, 0 to 31), a sequence number and a check byte. The host sends requests; only the
// board whose address the header carries answers, with the same address and sequence and
// the reply bit set.
// ======================================================================
#ifndef MULTIDROP_FRAME_HPP
#define MULTIDROP_FRAME_HPP

#include <Fw/FPrimeBasicTypes.hpp>

namespace MultiDrop {

enum FrameConstants : U8 {
    FRAME_SYNC = 0xA5,
    FRAME_SIZE = 4,
    FRAME_REPLY = 0x80,
    FRAME_ADDRESS_MASK = 0x1F,
    MAX_ADDRESS = 31,
};

struct Frame {
    U8 address;  //!< 0 to 31
    bool reply;  //!< from a board
    U8 sequence;
};

//! The four bytes of a frame
void encodeFrame(const Frame& frame, U8 (&bytes)[FRAME_SIZE]);

//! Finds frames in a byte stream, one byte at a time
class FrameParser {
  public:
    //! Take one byte; true when it completes a valid frame, which is then in `frame`. A frame
    //! whose check byte is wrong is counted and skipped.
    bool push(U8 byte, Frame& frame);
    //! Forget a frame that is not complete: what comes next starts a new one
    void restart() { m_count = 0; }
    U32 badFrames() const { return m_badFrames; }

  private:
    U8 m_bytes[FRAME_SIZE] = {0, 0, 0, 0};
    U8 m_count = 0;
    U32 m_badFrames = 0;
};

}  // namespace MultiDrop

#endif
