// ======================================================================
// \title  SimRawTime.cpp
// \brief  The Os::RawTime of a simulated deployment: the host's clock, or simulated time
// ======================================================================
#include <Wsts/Os/SimRawTime.hpp>

#include <Wsts/Core/Control.hpp>

namespace Wsts {

namespace {

//! Whether a raw time reads the wall clock, which flight software may set (Control::flightTimeNs)
bool readsWallClock(const Os::Posix::RawTime::PosixRawTimeHandle& handle) {
#if WSTS_HAS_RAWTIME_CLOCK
    return handle.m_clock_id == CLOCK_REALTIME;
#else
    (void)handle;
    return true;  // F Prime 4.3 and before: CLOCK_REALTIME always
#endif
}

}  // namespace

Os::RawTimeInterface::Status SimRawTime::now() {
    Control& control = Control::get();
    auto* handle = static_cast<Os::Posix::RawTime::PosixRawTimeHandle*>(this->getHandle());
    std::uint64_t nanoseconds = 0;
    if (readsWallClock(*handle)) {
        // Flight software's wall clock: the host's, or simulated time, as it has set it
        nanoseconds = control.flightTimeNs();
    } else if (control.stepped()) {
        nanoseconds = control.simTimeNs();
    } else {
        return Os::Posix::RawTime::PosixRawTime::now();
    }
    handle->m_timespec.tv_sec = static_cast<time_t>(nanoseconds / 1000000000ull);
    handle->m_timespec.tv_nsec = static_cast<long>(nanoseconds % 1000000000ull);
    return Status::OP_OK;
}

}  // namespace Wsts
