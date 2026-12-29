// ======================================================================
// \title  Power.hpp
// \brief  Supplies that flight software switches: devices that lose their power
//
// A supply gives power to devices on the bus, and is switched by a GPIO pin flight software
// drives (docs/user-guide/power.md). Without power a device does not answer: an I2C address
// error, zeros on SPI, all ones from a register block, silence on a byte stream or a SpaceWire
// link, a low input pin. When its power returns it is as it was when it was first switched on: what
// flight software had written is gone, and what was set from outside the computer (a test, a
// plant) is there.
//
// The bus knows devices by where they are, an endpoint and an address on it (Bus::setPowered), so
// a model outside the process that stands in for one loses its power too.
//
// A supply may also be that of another computer of the system: then it has no devices here, and
// who runs the system reads its state (the bridge's status) and starts or stops that computer.
// ======================================================================
#ifndef WSTS_CORE_POWER_HPP
#define WSTS_CORE_POWER_HPP

#include <atomic>
#include <cstdint>
#include <functional>
#include <map>
#include <mutex>
#include <set>
#include <string>
#include <vector>

#include <Wsts/Core/Bus.hpp>
#include <Wsts/Core/Json.hpp>

namespace Wsts {

class Model;

class Power {
  public:
    enum class State : std::uint8_t {
        OFF,
        SETTLING,  //!< it has its power back, and its devices do not answer yet
        ON,
    };
    static const char* stateName(State state);

    static Power& get();

    // ---- Set-up (generated) ----

    //! A supply that the GPIO endpoint `pin` switches: on while the pin is high (`onWhenHigh`) or
    //! low. Without a pin (empty) it is on unless power_set or a plant says otherwise. Its devices
    //! answer `settleMs` of simulated time after the power is back
    void addSupply(const std::string& name, const std::string& pin, bool onWhenHigh, std::uint32_t settleMs);
    //! What it powers: the device at `addr` of an endpoint (Bus::WHOLE_ENDPOINT: all of it)
    void addDevice(const std::string& supply, const std::string& endpoint, std::uint32_t addr = Bus::WHOLE_ENDPOINT);
    //! ... and the model that is that device, by the name it is registered with: it loses what it holds
    void addModel(const std::string& supply, const std::string& model);
    //! ... or a simulator component that is told when it loses its power (false), and when it has it
    //! back (true): powerComponent()
    void addListener(const std::string& supply, std::function<void(bool)> told);
    //! An I2C bus on which nothing answers while this supply is off: a device without power
    //! that holds its lines low
    void addJam(const std::string& supply, const std::string& endpoint);
    //! The models have their parameters: from here on the pins count
    void start();

    // ---- Running ----

    //! Whether there is a supply at all
    bool any() const { return m_any.load(); }
    //! Flight software drove a pin
    void onPin(const std::string& endpoint, bool level);
    //! The start of a tick, before the models': devices whose supply has settled answer from here on
    void onTick();
    //! Whether the model has its power
    bool powered(const Model* model);
    //! Whether a model is powered by a supply that is off now (its supply's pin fell with the reset)
    bool unpowered(const std::string& model);

    //! The power_set action: `state` is on or off, whatever the pin and a plant say, or auto
    bool set(const std::string& supply, const std::string& state, std::string& error);
    //! The power_feed action, a plant's: whether there is anything to switch on
    bool feed(const std::string& supply, bool on, std::string& error);
    //! An action that set something outside the computer: a device keeps it over a loss of power
    void keepAction(const std::string& key, const JsonObj& action);

    //! `power.<supply>`: off, settling or on. For that of another computer (without devices here) also what
    //! who runs the system needs: `power_cuts.<supply>`, how often it went off since this computer booted
    //! (one may be over by the time anybody looks), and `power_down.<supply>`, whether it is on while this
    //! computer is down, its pins low
    void addTo(JsonObj& status);
    bool state(const std::string& supply, State& state);
    void reset();

  private:
    struct Device {
        std::string endpoint;
        std::uint32_t addr;
    };
    struct Supply {
        std::string pin;
        bool onWhenHigh = true;
        std::uint64_t settleNs = 0;
        bool level = false;   //!< of the pin, which is low when the computer starts
        bool fed = true;
        std::string forced;   //!< on, off, or empty: as the pin and the feed say
        State state = State::ON;
        std::uint64_t sinceNs = 0;
        std::uint32_t cuts = 0;  //!< times it went off
        bool tellModels = false;  //!< its models are told at a tick that they have power
        std::vector<Device> devices;
        std::vector<std::string> models;
        std::vector<std::function<void(bool)>> listeners;
        std::vector<std::string> jams;
        std::map<std::string, JsonObj> initial;  //!< what each model held when it was set up
        bool wanted(bool pinLevel) const;
        bool wanted() const { return this->wanted(level); }
    };
    struct Kept {
        std::uint64_t order = 0;
        JsonObj action;
    };

    Power() = default;
    //! Switch as the supply's inputs say now, and say why
    void apply(const std::string& name, const std::string& why);
    void gate(const Supply& supply, bool on);
    void lose(const Supply& supply);
    Supply* find(const std::string& name, std::string& error);

    std::atomic<bool> m_any{false};
    std::mutex m_mutex;                 //!< of everything here; never held while a model or the bus is called
    std::recursive_mutex m_switching;   //!< one change at a time, through to its end
    bool m_started = false;
    std::map<std::string, Supply> m_supplies;
    std::set<const Model*> m_dead;
    std::map<std::string, Kept> m_kept;
    std::uint64_t m_order = 0;
};

template <class T>
auto powerComponentOr(const std::string& supply, T* component, int) -> decltype(component->wstsPower(true), void()) {
    Power::get().addListener(supply, [component](bool on) { component->wstsPower(on); });
}
template <class T>
void powerComponentOr(const std::string& supply, T* component, long) {
    (void)supply;
    (void)component;
}
//! An F Prime component of the simulation that is a device on this supply, or a part of one. If it
//! has a `void wstsPower(bool on)`, that is called when the power goes (false: forget what flight
//! software wrote) and when it is back (true); else it only stops answering
template <class T>
void powerComponent(const std::string& supply, T* component) {
    powerComponentOr(supply, component, 0);
}

}  // namespace Wsts

#endif
