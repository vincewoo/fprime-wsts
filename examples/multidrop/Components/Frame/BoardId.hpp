// ======================================================================
// \title  BoardId.hpp
// \brief  The board's identifier, which is its address on the shared line
//
// On a board it is written to program memory when the board is made (the BOARD_ID section),
// so that one software image serves every board. The host has none.
// ======================================================================
#ifndef MULTIDROP_BOARDID_HPP
#define MULTIDROP_BOARDID_HPP

#include <Fw/FPrimeBasicTypes.hpp>

namespace MultiDrop {

//! The identifier as programmed. Read with boardAddress().
extern volatile U8 g_boardId;

//! This board's address on the line, 0 to 31
U8 boardAddress();

}  // namespace MultiDrop

#endif
