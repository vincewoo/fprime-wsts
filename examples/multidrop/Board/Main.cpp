// ======================================================================
// Board entry point
// ======================================================================
#include <signal.h>

#include <Board/Top/BoardTopology.hpp>
#include <Fw/Logger/Logger.hpp>
#include <Os/Os.hpp>

static void signalHandler(int signum) {
    (void)signum;
    Board::stopRateGroups();
}

int main() {
    Os::init();
    Board::TopologyState inputs{};
    signal(SIGINT, signalHandler);
    signal(SIGTERM, signalHandler);

    Board::setupTopology(inputs);
    Board::startRateGroups(Fw::TimeInterval(0, 100000));  // 10 Hz
    Board::teardownTopology(inputs);
    Fw::Logger::log("Exiting...\n");
    return 0;
}
