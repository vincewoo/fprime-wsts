// ======================================================================
// \title  ImuModel.cpp
// \brief  Device model of the Payload IMU
// ======================================================================
#include <Models/ImuModel.hpp>

#include <algorithm>
#include <cmath>
#include <cstdlib>

namespace Sim {

ImuModel::ImuModel() {
    m_registers[REG_WHO_AM_I] = 0x68;
    writeAxis(2, 1.0);
}

void ImuModel::writeAxis(int axis, double g) {
    long raw = std::lround(g * LSB_PER_G);
    raw = raw > 32767 ? 32767 : (raw < -32768 ? -32768 : raw);  // the sensor saturates
    const auto word = static_cast<std::uint16_t>(static_cast<std::int16_t>(raw));
    m_registers[REG_ACCEL_XOUT_H + 2 * axis] = static_cast<std::uint8_t>(word >> 8);
    m_registers[REG_ACCEL_XOUT_H + 2 * axis + 1] = static_cast<std::uint8_t>(word & 0xFF);
}

bool ImuModel::set(const std::string& key, const std::string& value) {
    char* end = nullptr;
    if (key == "who_am_i") {
        const long id = std::strtol(value.c_str(), &end, 0);
        if (end == value.c_str() || *end != '\0' || id < 0 || id > 255) {
            return false;
        }
        std::lock_guard<std::mutex> lock(m_mutex);
        m_registers[REG_WHO_AM_I] = static_cast<std::uint8_t>(id);
        return true;
    }
    if (key == "holds_bus") {
        if (value != "0" && value != "1") {
            return false;
        }
        {
            std::lock_guard<std::mutex> lock(m_mutex);
            m_holdsBus = value == "1";
        }
        m_released.notify_all();
        return true;
    }
    const int axis = key == "accel_x" ? 0 : key == "accel_y" ? 1 : key == "accel_z" ? 2 : -1;
    if (axis < 0) {
        return false;
    }
    const double g = std::strtod(value.c_str(), &end);
    if (end == value.c_str() || *end != '\0' || !std::isfinite(g)) {
        return false;
    }
    std::lock_guard<std::mutex> lock(m_mutex);
    writeAxis(axis, g);
    return true;
}

bool ImuModel::get(const std::string& key, std::string& value) {
    char* end = nullptr;
    const long reg = key.compare(0, 4, "reg.") == 0 ? std::strtol(key.c_str() + 4, &end, 0) : -1;
    if (end == nullptr || end == key.c_str() + 4 || *end != '\0' || reg < 0 || reg > 255) {
        return false;
    }
    std::lock_guard<std::mutex> lock(m_mutex);
    value = std::to_string(m_registers[static_cast<std::size_t>(reg)]);
    return true;
}

int ImuModel::transact(std::uint32_t addr, const Wsts::Bytes& write, Wsts::Bytes& read) {
    (void)addr;
    std::unique_lock<std::mutex> lock(m_mutex);
    m_released.wait(lock, [this]() { return !m_holdsBus; });  // with the lock released: the rest of the model works
    if (!write.empty()) {
        m_pointer = write[0];  // register address, then data to write
        for (std::size_t i = 1; i < write.size(); i++) {
            m_registers[m_pointer] = write[i];
            m_pointer = static_cast<std::uint8_t>(m_pointer + 1);
        }
    }
    for (std::uint8_t& byte : read) {
        byte = m_registers[m_pointer];
        m_pointer = static_cast<std::uint8_t>(m_pointer + 1);
    }
    return 0;
}

bool ImuModel::pokeRegister(std::uint8_t reg, std::uint8_t value) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_registers[reg] = value;
    return true;
}

// A reset of the computer leaves the IMU powered: the next boot finds what flight software wrote
bool ImuModel::save(Wsts::JsonObj& state) {
    std::lock_guard<std::mutex> lock(m_mutex);
    state.set("registers", Wsts::toHex(Wsts::Bytes(m_registers.begin(), m_registers.end())));
    state.setNum("pointer", m_pointer);
    return true;
}

void ImuModel::restore(const Wsts::JsonObj& state) {
    Wsts::Bytes bytes;
    std::lock_guard<std::mutex> lock(m_mutex);
    if (Wsts::fromHex(state.str("registers"), bytes) && bytes.size() == m_registers.size()) {
        std::copy(bytes.begin(), bytes.end(), m_registers.begin());
    }
    m_pointer = static_cast<std::uint8_t>(state.num("pointer"));
}

}  // namespace Sim
