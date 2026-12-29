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
// The environment of a later boot: WSTS_BOOT (its number, from 1), WSTS_BOOT_CAUSE,
// WSTS_START_TICK (the tick it joins the run at), WSTS_BOOT_CLOCK (`epoch`: flight software's
// clock starts again; otherwise it has kept going). fprime_wsts/boots.py is the other side.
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
    std::atomic<std::uint64_t> scenarioResponses;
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
    //! Someone starts the deployment again when it asks for it
    bool supervised() const { return m_supervised; }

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

    static BootPage s_none;
    BootPage* m_page = &s_none;
    BootPage m_before{};
    std::uint64_t m_number = 1;
    std::string m_cause;
    bool m_supervised = false;

    std::mutex m_mutex;  //!< what is kept, and its file
    std::string m_keptPath;
    std::FILE* m_keptFile = nullptr;
    std::map<std::string, Kept> m_kept;
    std::uint64_t m_order = 0;
    std::size_t m_lines = 0;  //!< written to the file since it was last rewritten
};

}  // namespace Wsts

#endif
