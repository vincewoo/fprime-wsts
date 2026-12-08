// ======================================================================
// Host topology set-up: the flight computer, master of the shared serial line to the boards
// ======================================================================
#include <Host/Top/HostTopology.hpp>
#include <Host/Top/HostTopologyAc.hpp>

#include <cstring>

#include <Fw/Logger/Logger.hpp>
#include <Fw/Types/MallocAllocator.hpp>

using namespace Host;

namespace {

Svc::RateGroupDriver::DividerSet rateGroupDivisors{{{1, 0}}};
Svc::ActiveRateGroup::ContextArray rateGroupContext(0);

Fw::MallocAllocator mallocator;

enum TopologyConstants {
    COMM_PRIORITY = 34,
    BUS_PRIORITY = 30,
    BUFFER_MANAGER_ID = 300,
    BUFFER_SIZE = 256,
    BUFFER_COUNT = 20,
};

}  // namespace

namespace Host {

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

    if (state.hostname != nullptr && state.port != 0) {
        comDriver.configure(state.hostname, state.port);
    }
    // The RS-485 transceiver of the line to the boards
    if (!busUart.open("/dev/ttyS2", Drv::PosixUartDriver::BAUD_115K, Drv::PosixUartDriver::NO_FLOW,
                      Drv::PosixUartDriver::PARITY_NONE, BUFFER_SIZE)) {
        Fw::Logger::log("[ERROR] Failed to open the bus UART\n");
    }
    regCommands();
    startTasks(state);
    if (state.hostname != nullptr && state.port != 0) {
        Os::TaskString name("ReceiveTask");
        comDriver.start(name, COMM_PRIORITY, Default::STACK_SIZE);
    }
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
    comDriver.stop();
    (void)comDriver.join();

    tearDownComponents(state);
    busBuffers.cleanup();
    deinitComponents(state);
}

}  // namespace Host
