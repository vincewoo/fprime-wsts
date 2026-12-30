// ======================================================================
// \title  Memory.hpp
// \brief  How much of a microcontroller's memory a run takes
//
// The stack of this process says nothing about the chip's: its frames are larger, and it has megabytes.
// Which function calls which is the same, though. `fprime-wsts run` reads what each function takes from the
// program built for the chip (python/fprime_wsts/memory.py) and writes it to a table, by the function's
// address in this executable. Flight code is compiled with -finstrument-functions where the manifest has
// `memory`, so that every function tells as it is entered and left; the frames of the chip are added up here.
//
// One thread is followed, the process's first: the main loop of flight software without an operating
// system. Without a table (WSTS_MEMORY) nothing is measured. docs/user-guide/memory.md
// ======================================================================
#ifndef WSTS_CORE_MEMORY_HPP
#define WSTS_CORE_MEMORY_HPP

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <mutex>
#include <string>
#include <system_error>
#include <unordered_map>
#include <utility>
#include <vector>

#include <Wsts/Core/Json.hpp>

namespace Wsts {

class Memory {
  public:
    //! What an overflow does
    enum class Overflow : std::uint8_t {
        STOP,    //!< the process ends, with EXIT_CODE: the run is over
        REPORT,  //!< the run goes on, on memory the chip does not have
        RESET    //!< the simulated computer is reset
    };
    //! How a process that ran out of memory ends: `fprime-wsts run` tells it from a crash
    static constexpr int EXIT_CODE = 87;
    //! What a function of the table is
    enum Flags : std::uint32_t {
        FLIGHT = 1,  //!< the chip's program has it
        DRIVER = 2,  //!< a surrogate's: its frame is that of the driver it stands in for
        MAIN = 4,    //!< main(): counting begins as it is entered
        OURS = 8,    //!< of the simulation: takes nothing on the chip
        COMPONENT = 16  //!< of a component's class
    };

    //! For status and telemetry
    struct Use {
        std::int64_t left = 0;       //!< bytes there are for the stack, and for the heap where it shares them
        std::int64_t leastFree = 0;  //!< of these, what was left at worst; below zero: it overflowed
        std::int64_t free = 0;       //!< ... and at worst since takeRecent() was last asked
        std::uint32_t stack = 0;     //!< the deepest stack
        std::uint32_t heap = 0;      //!< the most heap, an estimate
        std::uint32_t interrupts = 0;  //!< kept for interrupts
    };
    //! The most messages a queue has held
    struct QueueUse {
        const void* at = nullptr;
        std::string name;
        std::uint64_t depth = 0;
        std::uint64_t most = 0;
    };

    static Memory& get();

    //! Read a table. False, with why in `error`, when it cannot be: nothing is measured then
    bool load(const std::string& path, std::error_code& error);
    //! Something is being measured
    static bool active() { return s_active.load(std::memory_order_relaxed); }

    //! A function of flight software is entered, and left (the compiler's hooks)
    void enter(const void* function);
    void leave(const void* function);

    //! The heap of the chip's program is counted (its program has one, sharing what the stack grows into)
    bool countsHeap() const { return active() && m_countsHeap; }
    //! Memory was taken by the function that runs, if it is one of flight software's, and given back
    void taken(const void* memory, std::size_t size);
    void released(const void* memory);

    //! Toolkit code runs on the thread of flight software: what it takes from the heap is not flight's
    class Outside {
      public:
        Outside();
        ~Outside();
        Outside(const Outside&) = delete;
        Outside& operator=(const Outside&) = delete;
    };

    //! Between two ticks: tell of what has happened, by events. The hooks only note it: they may be in the
    //! middle of anything
    void tell();

    Use use() const;
    //! use(), and `free` begins anew
    Use takeRecent();
    //! The chain of calls at the deepest point, each with the bytes it takes on the chip
    std::string path() const;
    //! The same by component: "main 112 > ComStub 48 > FprimeRouter 384"
    std::string calls() const;
    //! Who knows the queues (Wsts/Os/CountedQueue)
    void setQueues(std::function<std::vector<QueueUse>()> queues);
    //! The queue that lies in these bytes is the simulation's own: not told of
    void ignoreQueue(const void* at, std::size_t size);
    //! `memory.<name>`, flat as every message of the bridge is. Nothing when nothing is measured
    void addTo(JsonObj& status) const;

    //! What an overflow does instead of ending the process or the computer (unit tests)
    void setOverflowHandler(std::function<void(Overflow, const std::string&)> handler);
    //! Forget everything (unit tests)
    void reset();

  private:
    struct Entry {
        const void* function = nullptr;
        std::uint32_t frame = 0;
        std::uint32_t extra = 0;  //!< what it calls that the run does not show
        std::uint32_t flags = 0;
        std::uint32_t name = 0;  //!< in m_names
    };
    struct Step {
        const void* function;
        const Entry* entry;  //!< nullptr: not in the table
        std::uint32_t depth;
    };
    const Entry* find(const void* function) const;
    void check(std::uint32_t stack);
    std::vector<const Entry*> deepest() const;

    static constexpr std::size_t MOST_STEPS = 4096;

    static std::atomic<bool> s_active;
    bool m_countsHeap = false;
    bool m_counting = false;  // main() runs
    std::vector<Entry> m_table;  // hashed by address, a power of two long
    std::vector<std::string> m_names;
    std::vector<Step> m_steps;
    std::size_t m_beyond = 0;  // functions entered that m_steps has no room for
    std::int64_t m_left = 0;
    std::uint32_t m_start = 0;
    std::uint32_t m_interrupts = 0;
    std::uint32_t m_ram = 0;
    std::uint32_t m_static = 0;
    std::uint32_t m_warnBelow = 0;
    Overflow m_overflow = Overflow::STOP;
    std::function<void(Overflow, const std::string&)> m_handler;

    std::atomic<std::uint32_t> m_stack{0};
    std::atomic<std::uint32_t> m_heap{0};
    std::atomic<std::int64_t> m_mostUsed{0};
    std::atomic<std::int64_t> m_recentUsed{0};
    std::atomic<std::uint64_t> m_deepestTick{0};
    std::uint32_t m_heapNow = 0;
    std::unordered_map<const void*, std::uint32_t> m_blocks;
    bool m_warned = false;
    bool m_overflowed = false;
    std::atomic<bool> m_tellLow{false};
    std::atomic<bool> m_tellOverflow{false};

    mutable std::mutex m_mutex;  // what follows; never held as anything else is called
    std::vector<const Entry*> m_deepest;
    std::function<std::vector<QueueUse>()> m_queues;
    std::vector<std::pair<const void*, std::size_t>> m_ignored;
};

}  // namespace Wsts

#endif
