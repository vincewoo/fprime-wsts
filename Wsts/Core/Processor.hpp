// ======================================================================
// \title  Processor.hpp
// \brief  How long the main loop of flight software takes on the processor of its chip
//
// A pass of the main loop takes no simulated time by itself: the loop is never late. With `cpu` in the
// manifest, flight code is compiled with -fsanitize-coverage=trace-pc, so that it calls
// __sanitizer_cov_trace_pc() in every basic block: a step. The steps of a pass, times what a step takes on
// the chip, are the time of the pass. MainLoop then lets the ticks that come meanwhile find the loop at work.
//
// What a step takes comes from one number of the manifest (python/fprime_wsts/processor.py), by way of the
// file that WSTS_CPU names, which also says what each function of the executable belongs to. Code of the
// simulation is told by it and does not count.
//
// One thread is followed, the process's first: that of the main loop. docs/user-guide/processor.md
// ======================================================================
#ifndef WSTS_CORE_PROCESSOR_HPP
#define WSTS_CORE_PROCESSOR_HPP

#include <atomic>
#include <chrono>
#include <cstdint>
#include <mutex>
#include <string>
#include <system_error>
#include <vector>

#include <Wsts/Core/Json.hpp>

namespace Wsts {

class Processor {
  public:
    //! For status and telemetry
    struct Use {
        double load = 0.0;            //!< percent of simulated time at work, since takeRecent() was last asked
        double loadOfBoot = 0.0;      //!< ... and since the main loop began
        std::uint64_t lastNs = 0;     //!< the last pass
        std::uint64_t longestNs = 0;  //!< the longest pass
        std::uint64_t longestTick = 0;
        std::uint64_t latePasses = 0;  //!< passes longer than a tick
        std::uint64_t ticksLost = 0;   //!< ticks that found one before them still waiting for the loop
    };

    static Processor& get();

    //! Read the file. False, with why in `error`, when it cannot be: passes take no time then
    bool load(const std::string& path, std::error_code& error);
    //! Steps are counted (what a step takes may be 0: a run that finds out what an ordinary tick is)
    static bool active() { return s_active.load(std::memory_order_relaxed); }

    // ---- MainLoop, on the loop's thread ----

    //! Flight software goes on, `lateNs` after the tick that was taken last
    void begin(std::uint64_t lateNs);
    //! How long after that tick flight software is by now
    std::uint64_t positionNs() const;
    //! A pass has ended (polledOnly: what came after idle() was only looking for work, and is left out), after
    //! `extraNs` more than its steps say. Returns positionNs()
    std::uint64_t endPass(std::uint64_t extraNs, bool polledOnly);
    //! A pass that polls has found nothing to do for the first time since it did something
    void idle();
    //! The loop did not get to a tick before the next one came
    void lostTick() { m_ticksLost++; }

    // ---- For everybody ----

    //! What flight software's clocks are ahead of those of the simulation, in the middle of a pass: 0 on any
    //! other thread and where nothing is counted. Below zero in real time where the workstation takes longer
    std::int64_t aheadNs() const;
    //! Between two ticks: tell of the first pass that was longer than a tick, by an event
    void tell();

    Use use() const;
    //! use(), and `load` begins anew
    Use takeRecent();
    //! `cpu.<name>`, flat as every message of the bridge is. Nothing when nothing is counted
    void addTo(JsonObj& status) const;
    //! What ran in the longest pass: "Controller 40%, Fw 25%, ..."
    std::string longestPass() const;

    //! A basic block of the program is entered (the compiler's hook)
    void step(const void* at);
    //! Forget everything (unit tests)
    void reset();

  private:
    struct Function {
        std::uintptr_t start;
        std::uint32_t owner;  //!< in m_owners
    };
    struct Block {
        const void* at;
        std::uint32_t owner;
    };
    std::uint32_t ownerOf(const void* at) const;
    std::uint64_t ordinarySteps() const;

    static constexpr std::size_t BLOCKS = 1u << 16;
    // Owners that are no component: the simulation, and code that components share, which counts for the one that ran
    // last. MAIN is where that begins
    static constexpr std::uint32_t NOT_COUNTED = 0;
    static constexpr std::uint32_t SHARED = 1;
    static constexpr std::uint32_t MAIN = 2;
    static constexpr std::size_t MOST_PASSES = 4096;

    static std::atomic<bool> s_active;
    std::uint64_t m_stepPs = 0;  // picoseconds
    std::vector<Function> m_functions;  // by address
    std::vector<std::string> m_owners;
    std::vector<Block> m_blocks;  // hashed by address
    std::size_t m_known = 0;      // of them in use

    // The loop's thread only
    bool m_running = false;
    std::uint64_t m_baseNs = 0;
    std::uint64_t m_steps = 0;      // since begin()
    std::uint64_t m_idleSteps = 0;  // m_steps as idle() was called
    bool m_idle = false;
    std::uint32_t m_owner = MAIN;  // of the last step that a component has
    std::vector<std::uint32_t> m_ofPass;  // steps, by owner
    std::chrono::steady_clock::time_point m_began;

    std::atomic<std::uint64_t> m_busyNs{0};
    std::atomic<std::uint64_t> m_lastNs{0};
    std::atomic<std::uint64_t> m_longestNs{0};
    std::atomic<std::uint64_t> m_longestTick{0};
    std::atomic<std::uint64_t> m_latePasses{0};
    std::atomic<std::uint64_t> m_ticksLost{0};
    std::atomic<std::uint64_t> m_startTick{0};
    bool m_told = false;

    mutable std::mutex m_mutex;  // what follows; never held as anything else is called
    std::vector<std::uint32_t> m_longest;     // m_ofPass of the longest pass
    std::vector<std::uint32_t> m_passes;      // steps of the first passes
    std::uint64_t m_recentBusyNs = 0;
    std::uint64_t m_recentTick = 0;
};

}  // namespace Wsts

#endif
