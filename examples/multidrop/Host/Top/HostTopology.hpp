#ifndef HOST_HOSTTOPOLOGY_HPP
#define HOST_HOSTTOPOLOGY_HPP

#include <Fw/Time/TimeInterval.hpp>
#include <Host/Top/HostTopologyDefs.hpp>

namespace Host {

void setupTopology(const TopologyState& state);
void startRateGroups(const Fw::TimeInterval& interval);
void stopRateGroups();
void teardownTopology(const TopologyState& state);

}  // namespace Host

#endif
