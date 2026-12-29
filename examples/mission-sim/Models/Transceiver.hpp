// ======================================================================
// \title  Transceiver.hpp
// \brief  A transparent transceiver between a flight UART and the ground relay
// ======================================================================
#ifndef SIM_TRANSCEIVER_HPP
#define SIM_TRANSCEIVER_HPP

#include <atomic>
#include <cstdint>
#include <string>

#include <Wsts/Core/Bus.hpp>
#include <Wsts/Core/Control.hpp>
#include <Wsts/Core/GroundRelay.hpp>

namespace Sim {

//! The device on a flight UART that puts what flight software sends on the air, and hands it
//! what comes back: the smallest model that stands between flight software and a ground relay
//! (`ground_relay: {endpoint, model}`). A radio or a DMA engine does the same from a register
//! endpoint, with its own protocol in between; this one passes the bytes as they are.
//!
//! Parameters: `ground_endpoint` (the relay's endpoint; given by the generated set-up).
//! Values (model_get): `to_ground`, `from_ground` (bytes passed each way).
class Transceiver : public Wsts::Model, public Wsts::ByteStreamDevice {
  public:
    bool set(const std::string& key, const std::string& value) override;
    bool get(const std::string& key, std::string& value) override;
    void onBytes(const Wsts::Bytes& tx, Wsts::ByteSink& reply) override;
    bool save(Wsts::JsonObj& state) override;
    void restore(const Wsts::JsonObj& state) override;

  private:
    std::string m_endpoint;  //!< the flight UART's, where what the ground sends goes
    Wsts::GroundPort m_ground;
    std::atomic<std::uint64_t> m_toGround{0};
    std::atomic<std::uint64_t> m_fromGround{0};
};

}  // namespace Sim

#endif
