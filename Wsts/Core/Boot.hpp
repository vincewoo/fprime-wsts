// ======================================================================
// \title  Boot.hpp
// \brief  What a computer's next boot needs to know about this one
//
// A reboot is a new process that joins the run at the current simulated time (docs/user-guide/reboots.md).
// F Prime topologies are static objects that cannot be built twice in one process, so the
// deployment ends and whoever started it (`fprime-wsts run`, a test, the conductor of a system in
// lockstep) starts it again. That may happen at any moment, a crash included, so what the next
// boot needs is kept outside the process as it changes: in a file named by WSTS_BOOT_FILE, mapped
// into memory (BootPage: the tick, how the run is driven, where its scenario is), and in a second
// one beside it, `<file>.kept`: the faults that are armed, and the values that something outside
// the computer has set (a test, an operator). They stand for the world outside, which a reboot
// does not change.
//
// A reset leaves the devices around the computer powered, and they keep what they hold. Device
// models live in this process, so what they hold is written out as it ends, in a third file:
// `<file>.devices` (Control::saveDevices, Model::save). After a power cycle there is none.
//
// The environment of a later boot: WSTS_BOOT (its number, from 1), WSTS_BOOT_CAUSE,
// WSTS_START_TICK (the tick it joins the run at), WSTS_BOOT_CLOCK (`epoch`: flight software's
// clock starts again; otherwise it has kept going), WSTS_BOOT_HOLD (`1`: it waits for the bridge's
// `go` before it takes a tick, for what has to be in place first). fprime_wsts/boots.py is the other side.
// ======================================================================
#ifndef WSTS_CORE_BOOT_HPP
#define WSTS_CORE_BOOT_HPP

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <map>
#include <mutex>
#include <string>
#include <vector>

#include <Wsts/Core/Json.hpp>

namespace Wsts {

//! Why a computer boots. All but a power cycle are resets: its devices stay powered
enum class BootKind : std::uint64_t {
    POWER_ON = 0,     //!< the first boot of a run
    POWER_CYCLE = 1,  //!< asked for from outside: the computer and its devices lost their power
    RESET = 2,        //!< asked for from outside: the computer alone was reset
    WATCHDOG = 3,     //!< a watchdog was not serviced in time (Watchdog.hpp)
    SOFTWARE = 4,     //!< flight software called reboot()
    CRASH = 5,        //!< it ended by itself: a failed assert, a signal, exit()
};
//! "power on", "power cycle", "reset", "watchdog", "software", "crash"
const char* bootKindName(BootKind kind);

//! The mapped file, read by fprime_wsts/boots.py too: keep the two alike (all little-endian, eight bytes each)
struct BootPage {
    static constexpr std::size_t PATH = 1024;
    static constexpr std::size_t CAUSE = 128;
    std::atomic<std::uint64_t> magic;
    std::atomic<std::uint64_t> tick;
    std::atomic<std::uint64_t> periodNs;
    std::atomic<std::uint64_t> stepUntil;       //!< a `step` ends at this tick; 0: none
    std::atomic<std::uint64_t> paused;
    std::atomic<std::uint64_t> stepped;
    std::atomic<std::uint64_t> lockstep;
    std::atomic<std::uint64_t> rateMicro;       //!< real time: a millionth of the time scale
    std::atomic<std::uint64_t> steppedRateMicro;
    std::atomic<std::int64_t> clockOffsetNs;    //!< flight software has set its clock by this
    std::atomic<std::uint64_t> scenarioRunning;
    std::atomic<std::uint64_t> scenarioStartTick;
    std::atomic<std::uint64_t> scenarioNext;
    std::atomic<std::uint64_t> scenarioMode;        //!< ReplayMode
    std::atomic<std::uint64_t> rebootKind;  //!< BootKind of the reboot it ended with; 0: it ended by itself
    char scenarioPath[PATH];
    char rebootCause[CAUSE];  //!< asked to reboot, for this cause
};

class Boot {
  public:
    static constexpr std::uint64_t MAGIC = 0x31544f4f42535457ull;  //!< "WTSBOOT1"
    //! What a deployment that was asked to reboot exits with: start it again
    static constexpr int EXIT_CODE = 86;

    static Boot& get();

    //! Keep what the next boot needs in `path`. For a later boot (`number` > 1) take over what
    //! the last one left there. False, with a message, if the file cannot be used.
    bool open(const std::string& path, std::uint64_t number, const std::string& cause);

    std::uint64_t number() const { return m_number; }
    const std::string& cause() const { return m_cause; }
    BootKind kind() const { return m_kind; }
    //! Someone starts the deployment again when it asks for it
    bool supervised() const { return m_supervised; }
    //! The file it was opened with; empty when nothing starts the deployment again
    const std::string& path() const { return m_path; }

    //! Where this boot writes. Ordinary memory when nothing starts the deployment again.
    BootPage& page() { return *m_page; }
    //! What the last boot left (zeros for the first)
    const BootPage& before() const { return m_before; }

    //! An action that the next boot applies again, in place of an earlier one of the same key
    void keep(const std::string& key, const JsonObj& action);
    void drop(const std::string& key);
    //! Those the last boot left, in the order they were set, and forget them: applied again they are kept again
    std::vector<JsonObj> takeKept();
    //! They have been applied: the file holds what this boot keeps, and no more
    void settleKept();

    //! What devices hold as this boot ends, for the next: begin the file, then each device
    void saveDevices();
    void saveDevice(const std::string& model, const JsonObj& state);
    //! Whether the last boot left what its devices held, and what that is by the model's name
    bool devicesSaved() const { return m_devicesSaved; }
    const std::map<std::string, JsonObj>& devices() const { return m_devices; }

    //! Set the scenario's path in the page
    void scenarioPath(const std::string& path);
    //! Set the cause of the reboot that is asked for
    void rebootCause(const std::string& cause);

    //! Forget everything (unit tests)
    void reset();

  private:
    struct Kept {
        std::uint64_t order;
        std::string line;
    };
    Boot() = default;
    void append(const std::string& line);
    void rewrite();
    void load();
    void loadDevices();

    static BootPage s_none;
    BootPage* m_page = &s_none;
    BootPage m_before{};
    std::uint64_t m_number = 1;
    std::string m_cause;
    BootKind m_kind = BootKind::POWER_ON;
    bool m_supervised = false;

    std::string m_path;
    std::mutex m_mutex;  //!< what is kept, and its file
    std::string m_keptPath;
    std::FILE* m_keptFile = nullptr;
    std::map<std::string, Kept> m_kept;
    std::uint64_t m_order = 0;
    std::string m_devicesPath;
    std::FILE* m_devicesFile = nullptr;  //!< written once, as the process ends
    bool m_devicesSaved = false;
    std::map<std::string, JsonObj> m_devices;
    std::size_t m_lines = 0;  //!< written to the file since it was last rewritten
};

}  // namespace Wsts

#endif
