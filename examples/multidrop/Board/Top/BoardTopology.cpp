// ======================================================================
// Board topology set-up: one of the boards on the shared serial line
// ======================================================================
#include <Board/Top/BoardTopology.hpp>
#include <Board/Top/BoardTopologyAc.hpp>

#include <cstring>

#include <Fw/Logger/Logger.hpp>
#include <Fw/Types/MallocAllocator.hpp>

using namespace Board;

namespace {

Svc::RateGroupDriver::DividerSet rateGroupDivisors{{{1, 0}}};
Svc::ActiveRateGroup::ContextArray rateGroupContext(0);

Fw::MallocAllocator mallocator;

enum TopologyConstants {
    BUS_PRIORITY = 30,
    BUFFER_MANAGER_ID = 400,
    BUFFER_SIZE = 256,
    BUFFER_COUNT = 10,
};

}  // namespace

namespace Board {

void setupTopology(const TopologyState& state) {
    initComponents(state);
    setBaseIds();
    connectComponents();
    configComponents(state);

    rateGroupDriver.configure(rateGroupDivisors);
    rateGroup.configure(rateGroupContext);

    Svc::BufferManager::BufferBins bins;
    (void)std::memset(&bins, 0, sizeof(bins));
    bins.bins[0].bufferSize = BUFFER_SIZE;
    bins.bins[0].numBuffers = BUFFER_COUNT;
    busBuffers.setup(BUFFER_MANAGER_ID, 0, mallocator, bins);

    if (!busUart.open("/dev/ttyS0", Drv::PosixUartDriver::BAUD_115K, Drv::PosixUartDriver::NO_FLOW,
                      Drv::PosixUartDriver::PARITY_NONE, BUFFER_SIZE)) {
        Fw::Logger::log("[ERROR] Failed to open the bus UART\n");
    }
    startTasks(state);
    busUart.start(BUS_PRIORITY, Default::STACK_SIZE);
}

void startRateGroups(const Fw::TimeInterval& interval) {
    linuxTimer.startTimer(interval);
}

void stopRateGroups() {
    linuxTimer.quit();
}

void teardownTopology(const TopologyState& state) {
    stopTasks(state);
    freeThreads(state);

    busUart.quitReadThread();
    (void)busUart.join();

    tearDownComponents(state);
    busBuffers.cleanup();
    deinitComponents(state);
}

}  // namespace Board
