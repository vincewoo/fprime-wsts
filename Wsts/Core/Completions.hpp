// ======================================================================
// \title  Completions.hpp
// \brief  What a driver says later: transfers that are over, bytes that have arrived
//
// On the target a driver starts a transfer and returns. Its interrupt handler notes the outcome, and
// flight software hears of it on another port: when the main loop or a rate group next asks the driver for
// work, or from the handler. A surrogate does the transfer at once on the simulated bus, and keeps the
// outcome here until then. Surrogates that `fprime-wsts scaffold` starts use it.
// ======================================================================
#ifndef WSTS_CORE_COMPLETIONS_HPP
#define WSTS_CORE_COMPLETIONS_HPP

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <functional>
#include <mutex>
#include <utility>

#include <Wsts/Core/Bus.hpp>
#include <Wsts/Core/MainLoop.hpp>

namespace Wsts {

class Completions {
  public:
    using Work = std::function<void()>;

    //! For a driver that is asked for work: do this at the next deliver()
    void later(Work work) {
        std::lock_guard<std::mutex> lock(m_mutex);
        m_waiting.push_back(std::move(work));
    }

    //! The driver is asked for work. What is started from here on waits for the next call. True when
    //! there was something
    bool deliver() {
        std::deque<Work> now;
        {
            std::lock_guard<std::mutex> lock(m_mutex);
            now.swap(m_waiting);
        }
        for (const Work& work : now) {
            work();
        }
        return !now.empty();
    }

    //! For a driver that nothing asks, which calls from its interrupt handler: at the next tick, on the
    //! thread of flight software's main loop. Where there is no such loop (an operating system), at once
    static void interrupt(const Work& work) {
        if (!MainLoop::get().post(work)) {
            work();
        }
    }

  private:
    std::mutex m_mutex;
    std::deque<Work> m_waiting;
};

//! Bytes from the bus, for a driver to hand on
class ReceivedBytes {
  public:
    void push(const Bytes& data) {
        std::lock_guard<std::mutex> lock(m_mutex);
        m_bytes.insert(m_bytes.end(), data.begin(), data.end());
    }

    //! Takes up to `room` bytes. How many there were
    std::size_t take(std::uint8_t* to, std::size_t room) {
        std::lock_guard<std::mutex> lock(m_mutex);
        const std::size_t count = std::min(room, m_bytes.size());
        const auto end = m_bytes.begin() + static_cast<std::ptrdiff_t>(count);
        std::copy(m_bytes.begin(), end, to);
        m_bytes.erase(m_bytes.begin(), end);
        return count;
    }

    bool empty() {
        std::lock_guard<std::mutex> lock(m_mutex);
        return m_bytes.empty();
    }

  private:
    std::mutex m_mutex;
    std::deque<std::uint8_t> m_bytes;
};

}  // namespace Wsts

#endif
