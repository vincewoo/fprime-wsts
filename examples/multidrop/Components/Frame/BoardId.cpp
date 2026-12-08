#include <Components/Frame/BoardId.hpp>
#include <Components/Frame/Frame.hpp>

namespace MultiDrop {

// The board's linker script places this where the factory programs it; 1 until it is programmed
volatile U8 g_boardId = 1;

U8 boardAddress() {
    return static_cast<U8>(g_boardId & FRAME_ADDRESS_MASK);
}

}  // namespace MultiDrop
