// ======================================================================
// \title  Power.cpp
// \brief  Supplies that flight software switches: devices that lose their power
// ======================================================================
#include <Wsts/Core/Power.hpp>

#include <algorithm>
#include <cstdio>

#include <Wsts/Core/Control.hpp>

namespace Wsts {

const char* Power::stateName(State state) {
    return state == State::OFF ? "off" : state == State::SETTLING ? "settling" : "on";
}

Power& Power::get() {
    static Power* power = new Power;  // never destroyed, as the Bus
    return *power;
}

bool Power::Supply::wanted(bool pinLevel) const {
    if (!forced.empty()) {
        return forced == "on";
    }
    return fed && (pin.empty() || pinLevel == onWhenHigh);
}

// ----------------------------------------------------------------------
// Set-up
// ----------------------------------------------------------------------

void Power::addSupply(const std::string& name, const std::string& pin, bool onWhenHigh, std::uint32_t settleMs) {
    std::lock_guard<std::mutex> lock(m_mutex);
    Supply& supply = m_supplies[name];
    supply.pin = pin;
    supply.onWhenHigh = onWhenHigh;
    supply.settleNs = static_cast<std::uint64_t>(settleMs) * 1000000ull;
    m_any.store(true);
}

void Power::addDevice(const std::string& supply, const std::string& endpoint, std::uint32_t addr) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_supplies[supply].devices.push_back(Device{endpoint, addr});
}

void Power::addModel(const std::string& supply, const std::string& model) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_supplies[supply].models.push_back(model);
}

void Power::addListener(const std::string& supply, std::function<void(bool)> told) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_supplies[supply].listeners.push_back(std::move(told));
}

void Power::addJam(const std::string& supply, const std::string& endpoint) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_supplies[supply].jams.push_back(endpoint);
}

void Power::start() {
    if (!m_any.load()) {
        return;
    }
    std::lock_guard<std::recursive_mutex> switching(m_switching);
    const std::map<std::string, Model*> models = Control::get().models();
    std::vector<Supply> off;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        m_started = true;
        for (auto& entry : m_supplies) {
            Supply& supply = entry.second;
            std::string keeps;
            for (const std::string& name : supply.models) {
                JsonObj state;
                const auto model = models.find(name);
                if (model != models.end() && model->second->save(state)) {
                    supply.initial[name] = state;
                } else {
                    keeps += (keeps.empty() ? "" : ", ") + name;
                }
            }
            if (!keeps.empty()) {
                std::fprintf(stderr, "[WSTS] power %s: devices that will not lose what they hold with their power, since "
                                     "their models do not save it (Wsts::Model::save): %s\n", entry.first.c_str(), keeps.c_str());
            }
            // A pin that keeps the supply on while it is low has kept it on: nothing to settle
            supply.state = supply.wanted() ? State::ON : State::OFF;
            if (supply.state == State::OFF) {
                off.push_back(supply);
            }
        }
    }
    for (const Supply& supply : off) {
        this->gate(supply, false);
    }
}

// ----------------------------------------------------------------------
// Switching
// ----------------------------------------------------------------------

void Power::gate(const Supply& supply, bool on) {
    for (const Device& device : supply.devices) {
        Bus::get().setPowered(device.endpoint, device.addr, on);
    }
    for (const std::string& endpoint : supply.jams) {
        Bus::get().setJammed(endpoint, !on);
    }
    const std::map<std::string, Model*> models = Control::get().models();
    std::lock_guard<std::mutex> lock(m_mutex);
    for (const std::string& name : supply.models) {
        const auto model = models.find(name);
        if (model == models.end()) {
            continue;
        }
        if (on) {
            m_dead.erase(model->second);
        } else {
            m_dead.insert(model->second);
        }
    }
}

void Power::lose(const Supply& supply) {
    const std::map<std::string, Model*> models = Control::get().models();
    for (const std::string& name : supply.models) {
        const auto model = models.find(name);
        if (model == models.end()) {
            continue;
        }
        const auto initial = supply.initial.find(name);
        if (initial != supply.initial.end()) {
            model->second->restore(initial->second);
        }
        model->second->onPower(false);
    }
    for (const auto& told : supply.listeners) {
        told(false);
    }
    // What was set from outside the computer is there again, in the order it was set in
    std::vector<Kept> kept;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        for (const auto& entry : m_kept) {
            kept.push_back(entry.second);
        }
    }
    std::sort(kept.begin(), kept.end(), [](const Kept& a, const Kept& b) { return a.order < b.order; });
    for (const Kept& entry : kept) {
        const JsonObj& action = entry.action;
        const std::string op = action.str("op");
        if (op == "model_set") {
            const std::string name = action.str("model");
            const auto model = models.find(name);
            if (model != models.end() &&
                std::find(supply.models.begin(), supply.models.end(), name) != supply.models.end()) {
                (void)model->second->set(action.str("key"), action.str("value"));
            }
            continue;
        }
        const std::string endpoint = action.str("endpoint");
        const auto addr = static_cast<std::uint32_t>(action.num("addr"));
        const bool here = std::any_of(supply.devices.begin(), supply.devices.end(), [&](const Device& device) {
            return device.endpoint == endpoint &&
                   (op == "reg_set" || device.addr == Bus::WHOLE_ENDPOINT || device.addr == addr);
        });
        if (here && op == "i2c_reg_set") {
            (void)Bus::get().i2cPoke(endpoint, addr, static_cast<std::uint8_t>(action.num("reg")),
                                     static_cast<std::uint8_t>(action.num("value")));
        } else if (here && op == "reg_set") {
            (void)Bus::get().registerPoke(endpoint, action.unum("offset"), action.unum("value"));
        }
    }
}

void Power::apply(const std::string& name, const std::string& why) {
    std::lock_guard<std::recursive_mutex> switching(m_switching);
    Supply supply;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        Supply& live = m_supplies[name];
        const bool on = live.wanted();
        if (!m_started || on == (live.state != State::OFF)) {
            return;
        }
        live.state = !on ? State::OFF : live.settleNs > 0 ? State::SETTLING : State::ON;
        live.sinceNs = Control::get().elapsedNs();
        live.tellModels = on;
        live.cuts += on ? 0u : 1u;
        supply = live;
    }
    if (supply.state == State::OFF) {
        this->gate(supply, false);
        this->lose(supply);
    } else if (supply.state == State::ON) {
        this->gate(supply, true);
    }
    Control::get().powerSwitched(name, supply.state != State::OFF, why);
}

void Power::onPin(const std::string& endpoint, bool level) {
    if (!m_any.load()) {
        return;
    }
    std::vector<std::string> switched;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        for (auto& entry : m_supplies) {
            if (entry.second.pin == endpoint && entry.second.level != level) {
                entry.second.level = level;
                switched.push_back(entry.first);
            }
        }
    }
    for (const std::string& name : switched) {
        this->apply(name, endpoint + (level ? " high" : " low"));
    }
}

void Power::onTick() {
    if (!m_any.load()) {
        return;
    }
    std::vector<Supply> settled;
    std::vector<std::string> told;
    std::vector<std::function<void(bool)>> listeners;
    {
        std::lock_guard<std::recursive_mutex> switching(m_switching);
        {
            const std::uint64_t now = Control::get().elapsedNs();
            std::lock_guard<std::mutex> lock(m_mutex);
            for (auto& entry : m_supplies) {
                Supply& supply = entry.second;
                if (supply.state == State::SETTLING && now >= supply.sinceNs + supply.settleNs) {
                    supply.state = State::ON;
                    settled.push_back(supply);
                }
                if (supply.state == State::ON && supply.tellModels) {
                    supply.tellModels = false;
                    told.insert(told.end(), supply.models.begin(), supply.models.end());
                    listeners.insert(listeners.end(), supply.listeners.begin(), supply.listeners.end());
                }
            }
        }
        for (const Supply& supply : settled) {
            this->gate(supply, true);
        }
    }
    if (!told.empty()) {
        const std::map<std::string, Model*> models = Control::get().models();
        for (const std::string& name : told) {
            const auto model = models.find(name);
            if (model != models.end()) {
                model->second->onPower(true);
            }
        }
    }
    for (const auto& component : listeners) {
        component(true);
    }
    // Input pins that a device drives, or no longer does. Here, not where flight software drove
    // the switch: their interrupts come from outside the call that made them
    Bus::get().powerEdges();
}

bool Power::powered(const Model* model) {
    if (!m_any.load()) {
        return true;
    }
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_dead.count(model) == 0;
}

bool Power::unpowered(const std::string& model) {
    std::lock_guard<std::mutex> lock(m_mutex);
    for (const auto& entry : m_supplies) {
        const std::vector<std::string>& models = entry.second.models;
        if (entry.second.state == State::OFF && std::find(models.begin(), models.end(), model) != models.end()) {
            return true;
        }
    }
    return false;
}

// ----------------------------------------------------------------------
// Actions
// ----------------------------------------------------------------------

Power::Supply* Power::find(const std::string& name, std::string& error) {
    const auto it = m_supplies.find(name);
    if (it != m_supplies.end()) {
        return &it->second;
    }
    error = "no supply '" + name + "'";
    if (m_supplies.empty()) {
        error += ": the manifest names none (power)";
    } else {
        error += ". There are:";
        for (const auto& entry : m_supplies) {
            error += " " + entry.first;
        }
    }
    return nullptr;
}

bool Power::set(const std::string& name, const std::string& state, std::string& error) {
    if (state != "on" && state != "off" && state != "auto") {
        error = "state is on, off or auto (as the pin says)";
        return false;
    }
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        Supply* supply = this->find(name, error);
        if (supply == nullptr) {
            return false;
        }
        supply->forced = state == "auto" ? "" : state;
    }
    this->apply(name, state == "auto" ? "no longer held" : "held " + state);
    return true;
}

bool Power::feed(const std::string& name, bool on, std::string& error) {
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        Supply* supply = this->find(name, error);
        if (supply == nullptr) {
            return false;
        }
        supply->fed = on;
    }
    this->apply(name, on ? "its feed is back" : "its feed is gone");
    return true;
}

void Power::keepAction(const std::string& key, const JsonObj& action) {
    if (!m_any.load()) {
        return;
    }
    std::lock_guard<std::mutex> lock(m_mutex);
    Kept& kept = m_kept[key];
    kept.order = ++m_order;
    kept.action = action;
}

void Power::addTo(JsonObj& status) {
    if (!m_any.load()) {
        return;
    }
    std::lock_guard<std::mutex> lock(m_mutex);
    for (const auto& entry : m_supplies) {
        const Supply& supply = entry.second;
        status.set("power." + entry.first, stateName(supply.state));
        if (supply.devices.empty() && supply.models.empty() && supply.listeners.empty()) {
            status.setNum("power_cuts." + entry.first, supply.cuts);
            status.setBool("power_down." + entry.first, supply.wanted(false));
        }
    }
}

bool Power::state(const std::string& supply, State& state) {
    std::lock_guard<std::mutex> lock(m_mutex);
    const auto it = m_supplies.find(supply);
    if (it == m_supplies.end()) {
        return false;
    }
    state = it->second.state;
    return true;
}

void Power::reset() {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_any.store(false);
    m_started = false;
    m_supplies.clear();
    m_dead.clear();
    m_kept.clear();
    m_order = 0;
}

}  // namespace Wsts
