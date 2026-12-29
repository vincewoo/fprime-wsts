// ======================================================================
// \title  Transceiver.cpp
// \brief  A transparent transceiver between a flight UART and the ground relay
// ======================================================================
#include <Models/Transceiver.hpp>

namespace Sim {

bool Transceiver::set(const std::string& key, const std::string& value) {
    if (key == "endpoint") {
        m_endpoint = value;
        return true;
    }
    if (key == "ground_endpoint") {
        // What the ground sends goes to flight software as if the radio had received it: from
        // this model, on the flight UART's endpoint
        return m_ground.open(value, [this](const Wsts::Bytes& data) {
            m_fromGround += data.size();
            Wsts::Bus::get().byteStreamInject(m_endpoint, data);
        });
    }
    return false;
}

bool Transceiver::get(const std::string& key, std::string& value) {
    if (key == "to_ground") {
        value = std::to_string(m_toGround.load());
        return true;
    }
    if (key == "from_ground") {
        value = std::to_string(m_fromGround.load());
        return true;
    }
    return false;
}

bool Transceiver::save(Wsts::JsonObj& state) {
    // For a reset of the computer, which leaves the transceiver powered
    state.setNum("to_ground", static_cast<std::int64_t>(m_toGround.load()));
    state.setNum("from_ground", static_cast<std::int64_t>(m_fromGround.load()));
    return true;
}

void Transceiver::restore(const Wsts::JsonObj& state) {
    m_toGround.store(state.unum("to_ground"));
    m_fromGround.store(state.unum("from_ground"));
}

void Transceiver::onBytes(const Wsts::Bytes& tx, Wsts::ByteSink& reply) {
    (void)reply;
    m_toGround += tx.size();
    (void)m_ground.send(tx);
}

}  // namespace Sim
