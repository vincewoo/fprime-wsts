// ======================================================================
// Cdh topology set-up: the command and data handling computer, on VxWorks.
//
// It talks to the ground and reaches the payload computer through an F Prime hub over
// Ethernet. The serial sensor's driver is opened and started by phase code of the
// SensorLink subtopology, not here. Everything in this file is ordinary flight code; the
// simulated deployment builds it unchanged.
// ======================================================================
#include <Cdh/Top/CdhTopology.hpp>
#include <Cdh/Top/CdhTopologyAc.hpp>

#include <Fw/Logger/Logger.hpp>
#include <Fw/Types/MallocAllocator.hpp>
#include <Svc/FrameAccumulator/FrameDetector/FprimeFrameDetector.hpp>

using namespace Cdh;

namespace {

// 10 Hz base tick divided into the 10 Hz and 1 Hz rate groups
Svc::RateGroupDriver::DividerSet rateGroupDivisors{{{1, 0}, {10, 0}}};
Svc::ActiveRateGroup::ContextArray rateGroup10HzContext(0);
Svc::ActiveRateGroup::ContextArray rateGroup1HzContext(0);

Fw::MallocAllocator mallocator;

// Finds F Prime frames in the hub link's bytes
Svc::FrameDetectors::FprimeFrameDetector hubFrames;

enum TopologyConstants {
    COMMANDS_WAITING = 20,         // commands in progress at once, on each computer
    COMMAND_TIMEOUT_SECONDS = 10,  // without a response for so long, none is waited for
    COMM_PRIORITY = 34,
    HUB_PRIORITY = 33,
    HUB_QUEUE_DEPTH = 20,   // messages kept while the hub link is down or busy
    HUB_MESSAGES = 25,      // of the hub that wait anywhere: half of ComCcsds's buffers
    HUB_STORE_SIZE = 4096,  // received bytes in which hub frames are looked for
    TIMER_TICKS = 6,  // 60 Hz system clock / 6 = 10 Hz
    HEARTBEAT_PRIORITY = 50,
    HEARTBEAT_TICKS = 6,  // ten beats a second
    GPIO_CONTROLLER = 0,
    PAYLOAD_OFF_PIN = 12,
    //! Commands with opcodes from here up belong to the payload computer
    PAYLOAD_BASE_OPCODE = 0x20000000,
};

}  // namespace

namespace Cdh {

void setupTopology(const TopologyState& state) {
    initComponents(state);
    setBaseIds();
    connectComponents();
    configComponents(state);

    rateGroupDriver.configure(rateGroupDivisors);
    rateGroup10Hz.configure(rateGroup10HzContext);
    rateGroup1Hz.configure(rateGroup1HzContext);
    cmdSplitter.configure(PAYLOAD_BASE_OPCODE);
    cmdGate.configure(COMMANDS_WAITING, COMMAND_TIMEOUT_SECONDS);
    payloadGate.configure(COMMANDS_WAITING, COMMAND_TIMEOUT_SECONDS);

    // The hub's messages are its queue's one buffer port. Its other ports are not connected,
    // but every entry needs a depth.
    Svc::ComQueue::QueueConfigurationTable hubQueues;
    for (FwIndexType i = 0; i < Svc::ComQueue::TOTAL_PORT_COUNT; i++) {
        hubQueues.entries[i].depth = 1;
    }
    hubQueues.entries[Svc::ComQueue::COM_PORT_COUNT].depth = HUB_QUEUE_DEPTH;
    hubGuard.configure(HUB_MESSAGES);
    hubQueue.configure(hubQueues, 0, mallocator);
    hubAccumulator.configure(hubFrames, 0, mallocator, HUB_STORE_SIZE);

    // The payload computer has power while its pin is low
    if (payloadOff.open(GPIO_CONTROLLER, PAYLOAD_OFF_PIN, Cdh::BoardGpio::GPIO_OUTPUT) != Os::File::OP_OK) {
        Fw::Logger::log("[ERROR] Failed to open the pin of the payload computer's power\n");
    }
    payloadSwitch.configure(Fw::Logic::LOW);

    if (state.hostname != nullptr && state.port != 0) {
        comDriver.configure(state.hostname, state.port);
    }
    // The payload computer connects to this one
    if (hubDriver.configure("0.0.0.0", state.hubPort) != Drv::SOCK_SUCCESS) {
        Fw::Logger::log("[ERROR] Failed to configure the hub link\n");
    }

    regCommands();
    loadParameters();
    startTasks(state);

    Os::TaskString hubName("HubReceiveTask");
    hubDriver.start(hubName, HUB_PRIORITY, Default::STACK_SIZE);
    heartbeat.start(HEARTBEAT_PRIORITY, HEARTBEAT_TICKS);
    if (state.hostname != nullptr && state.port != 0) {
        Os::TaskString name("ReceiveTask");
        comDriver.start(name, COMM_PRIORITY, Default::STACK_SIZE);
    }
}

void startRateGroups() {
    vxTimer.startTimerTick(TIMER_TICKS);
}

void stopRateGroups() {
    vxTimer.quit();
}

void teardownTopology(const TopologyState& state) {
    heartbeat.stop();
    stopTasks(state);
    freeThreads(state);

    comDriver.stop();
    (void)comDriver.join();
    hubDriver.stop();
    (void)hubDriver.join();

    tearDownComponents(state);
    hubAccumulator.cleanup();
    hubQueue.cleanup();
}

}  // namespace Cdh
