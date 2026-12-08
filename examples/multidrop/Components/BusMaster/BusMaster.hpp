#ifndef MULTIDROP_BUSMASTER_HPP
#define MULTIDROP_BUSMASTER_HPP

#include <Components/BusMaster/BusMasterComponentAc.hpp>
#include <Components/Frame/Frame.hpp>

namespace MultiDrop {

class BusMaster final : public BusMasterComponentBase {
  public:
    //! Rate group ticks a reply may take
    static constexpr U32 TIMEOUT_TICKS = 5;

    explicit BusMaster(const char* compName);

  private:
    void run_handler(FwIndexType portNum, U32 context) override;
    void drvConnected_handler(FwIndexType portNum) override;
    void drvReceiveIn_handler(FwIndexType portNum, Fw::Buffer& buffer, const Drv::ByteStreamStatus& status) override;
    void PING_cmdHandler(FwOpcodeType opCode, U32 cmdSeq, U8 address) override;

    void onFrame(const Frame& frame);

    FrameParser m_parser;
    bool m_waiting = false;
    U8 m_address = 0;
    U8 m_sequence = 0;
    U32 m_ticksLeft = 0;
    U32 m_requests = 0;
    U32 m_replies = 0;
    U32 m_timeouts = 0;
    U32 m_dropped = 0;
};

}  // namespace MultiDrop

#endif
