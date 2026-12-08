#ifndef BOARD_BOARDTOPOLOGY_HPP
#define BOARD_BOARDTOPOLOGY_HPP

#include <Board/Top/BoardTopologyDefs.hpp>
#include <Fw/Time/TimeInterval.hpp>

namespace Board {

void setupTopology(const TopologyState& state);
void startRateGroups(const Fw::TimeInterval& interval);
void stopRateGroups();
void teardownTopology(const TopologyState& state);

}  // namespace Board

#endif
