// ======================================================================
// \title  Watchdog.hpp
// \brief  A watchdog that resets the simulated computer when flight software does not service it
//
// Timed in simulated time, and looked at once per tick. When the time is up the computer is reset
// as a watchdog circuit does it: flight software starts again, the devices around it stay powered
// and keep what they hold (docs/user-guide/reboots.md).
//
// A task that hangs keeps a tick of stepped time from finishing. With a watchdog that is on, simulated
// time goes on without the task after a while, and the time of the watchdog runs out if nothing else
// services it (Control::HungTask).
// ======================================================================
#ifndef WSTS_CORE_WATCHDOG_HPP
#define WSTS_CORE_WATCHDOG_HPP

#include <atomic>
#include <cstdint>
#include <mutex>
#include <string>

#include <Wsts/Core/Bus.hpp>
#include <Wsts/Core/Control.hpp>

namespace Wsts {

//! The timer of a watchdog, for a model that has one among other things (RegisterFile). Not
//! locked: the model's lock covers it. Times are Control::elapsedNs()
class WatchdogTimer {
  public:
    //! The longest time between two services, in milliseconds; 0: the watchdog is off
    void timeout(std::uint64_t ms, std::uint64_t now);
    //! The longest time to the first service after a boot; 0: it starts with the first service.
    //! As timeout() unless set
    void first(std::uint64_t ms, std::uint64_t now);
    //! The computer boots: the time to the first service begins
    void start(std::uint64_t now);
    void service(std::uint64_t now);
    //! Its time stands still up to now: nothing could have serviced it (the models are bypassed
    //! while a recording's responses are replayed)
    void hold(std::uint64_t now) { m_last = now; }
    //! Whether the time is up: true once
    bool expired(std::uint64_t now);
    //! Milliseconds left; 0 when it is off or has not started
    std::uint64_t left(std::uint64_t now) const;
    std::uint64_t timeoutMs() const { return m_timeoutMs; }
    //! The time that was allowed, in milliseconds
    std::uint64_t limitMs() const;

    //! Reset the computer: it goes down once the tick is finished
    static void reset(const std::string& endpoint, std::uint64_t limitMs);

  private:
    std::uint64_t m_timeoutMs = 0;
    std::uint64_t m_firstMs = 0;
    bool m_hasFirst = false;
    bool m_serviced = false;
    bool m_expired = false;
    std::uint64_t m_last = 0;
};

//! An external watchdog on a GPIO pin that flight software has to toggle.
//! For one behind a register, see the `watchdog.` parameters of RegisterFile (Models.hpp).
//!
//! Parameters (manifest `params`, model_set, MODEL_SET):
//!   timeout_ms   the longest time between two services, in simulated milliseconds (default
//!                1000); 0: off
//!   first_ms     the same for the first service after a boot (default: as timeout_ms); 0: the
//!                watchdog starts with the first service
//!   edge         the change of the pin that services it: any (default), rising or falling
//! Values (model_get): timeout_ms, left_ms (until it expires), services (since the run began)
class Watchdog : public Model, public GpioDevice {
  public:
    Watchdog();
    bool set(const std::string& key, const std::string& value) override;
    bool get(const std::string& key, std::string& value) override;
    void onTick(std::uint64_t tick) override;
    void onWrite(bool level) override;
    bool save(JsonObj& state) override;
    void restore(const JsonObj& state) override;
    void onBoot(BootKind kind) override;
    void onPower(bool on) override;
    bool watches() override;

  private:
    enum class Edge : std::uint8_t { ANY, RISING, FALLING };

    std::mutex m_mutex;
    WatchdogTimer m_timer;
    std::string m_endpoint;
    Edge m_edge = Edge::ANY;
    bool m_level = false;  //!< a pin of a computer that has just been reset is low
    std::uint64_t m_services = 0;
};

}  // namespace Wsts

#endif
