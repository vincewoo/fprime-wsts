#ifndef MULTIDROP_BUSRESPONDER_HPP
#define MULTIDROP_BUSRESPONDER_HPP

#include <Components/BusResponder/BusResponderComponentAc.hpp>
#include <Components/Frame/Frame.hpp>

namespace MultiDrop {

//! A board has no ground link: what it counts it keeps (a debugger, or the host's view of it)
class BusResponder final : public BusResponderComponentBase {
  public:
    explicit BusResponder(const char* compName);

    U32 answered() const { return m_answered; }
    U32 ignored() const { return m_ignored; }

  private:
    void drvConnected_handler(FwIndexType portNum) override;
    void drvReceiveIn_handler(FwIndexType portNum, Fw::Buffer& buffer, const Drv::ByteStreamStatus& status) override;

    FrameParser m_parser;
    U32 m_answered = 0;
    U32 m_ignored = 0;
};

}  // namespace MultiDrop

#endif
