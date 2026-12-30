// ======================================================================
// \title  CoreTestMain.cpp
// \brief  Unit tests for the WSTS core: JSON, bus, faults, control, scenarios, recording, links,
//         registers
// ======================================================================
#include <gtest/gtest.h>

#include <unistd.h>
#include <arpa/inet.h>
#include <poll.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/resource.h>
#include <netinet/in.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <algorithm>
#include <atomic>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <thread>

#include <Wsts/Core/Boot.hpp>
#include <Wsts/Core/Bridge.hpp>
#include <Wsts/Core/Bus.hpp>
#include <Wsts/Core/Clock.hpp>
#include <Wsts/Core/Completions.hpp>
#include <Wsts/Core/Activity.hpp>
#include <Wsts/Core/Control.hpp>
#include <Wsts/Core/Dma.hpp>
#include <Wsts/Core/ElementClient.hpp>
#include <Wsts/Core/GroundRelay.hpp>
#include <Wsts/Core/LastCall.hpp>
#include <Wsts/Core/Link.hpp>
#include <Wsts/Core/LinkBus.hpp>
#include <Wsts/Core/LinkDatagram.hpp>
#include <Wsts/Core/LinkRegistry.hpp>
#include <Wsts/Core/LinkGpio.hpp>
#include <Wsts/Core/Memory.hpp>
#include <Wsts/Core/Signal.hpp>
#include <Wsts/Core/Models.hpp>
#include <Wsts/Core/Power.hpp>
#include <Wsts/Core/RegisterSurrogate.hpp>
#include <Wsts/Core/Watchdog.hpp>

namespace {

using Wsts::Bus;
using Wsts::Bytes;
using Wsts::Control;
using Wsts::JsonObj;

Bytes text(const std::string& s) {
    return Bytes(s.begin(), s.end());
}

bool run(const std::string& line, std::string* error = nullptr) {
    std::string local;
    const bool ok = Control::get().execLine(line, local);
    if (error != nullptr) {
        *error = local;
    }
    return ok;
}

std::string tempFile(const char* name) {
    return std::string("/tmp/wsts-ut-") + std::to_string(::getpid()) + "-" + name;
}

bool eventually(const std::function<bool()>& condition) {
    for (int i = 0; i < 500; i++) {
        if (condition()) {
            return true;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    return condition();
}

class CoreTest : public ::testing::Test {
  protected:
    void SetUp() override {
        Control::get().reset();
        Bus::get().bindByteStream("uart", [this](const Bytes& data) { received.push_back(data); });
        Bus::get().bindGpio("pin", [this](bool level) { edges.push_back(level); });
        Bus::get().attachI2c("i2c", 0x68, &imu);
    }
    void TearDown() override { Control::get().reset(); }

    int readRegister(std::uint8_t reg, std::uint8_t& value) {
        Bytes read(1, 0);
        const int status = Bus::get().i2cTransact("i2c", 0x68, Bytes{reg}, read);
        value = read[0];
        return status;
    }

    std::vector<Bytes> received;
    std::vector<bool> edges;
    Wsts::RegisterMapI2c imu;
};

// ----------------------------------------------------------------------
// JSON
// ----------------------------------------------------------------------

TEST(Json, ParsesFlatObjects) {
    JsonObj obj;
    std::string error;
    ASSERT_TRUE(obj.parse(R"({"op": "fault_set", "arg": 0x10, "count": 3, "level": true, "text": "a\nb\"c"})", error));
    EXPECT_EQ(obj.str("op"), "fault_set");
    EXPECT_EQ(obj.num("arg"), 16);
    EXPECT_EQ(obj.num("count"), 3);
    EXPECT_TRUE(obj.flag("level"));
    EXPECT_EQ(obj.str("text"), "a\nb\"c");
    EXPECT_EQ(obj.num("missing", 7), 7);
}

TEST(Json, RoundTripsThroughDump) {
    JsonObj obj;
    obj.set("text", "line\n\"quoted\"").setNum("n", -5).setBool("b", false);
    JsonObj again;
    std::string error;
    ASSERT_TRUE(again.parse(obj.dump(), error)) << error;
    EXPECT_EQ(again.str("text"), "line\n\"quoted\"");
    EXPECT_EQ(again.num("n"), -5);
    EXPECT_FALSE(again.flag("b", true));
}

TEST(Json, RejectsMalformedAndNestedInput) {
    JsonObj obj;
    std::string error;
    EXPECT_FALSE(obj.parse("not json", error));
    EXPECT_FALSE(obj.parse(R"({"a": {"b": 1}})", error));
    EXPECT_FALSE(obj.parse(R"({"a": "unterminated)", error));
}

TEST(Json, HexHelpers) {
    Bytes data;
    ASSERT_TRUE(Wsts::fromHex("0x48 65 6c6C6f", data));
    EXPECT_EQ(data, text("Hello"));
    EXPECT_EQ(Wsts::toHex(data), "48656c6c6f");
    EXPECT_FALSE(Wsts::fromHex("abc", data));
    EXPECT_FALSE(Wsts::fromHex("zz", data));
}

// ----------------------------------------------------------------------
// Bus
// ----------------------------------------------------------------------

TEST_F(CoreTest, ByteStreamReachesDeviceAndBack) {
    Wsts::LoopbackByteStream loopback;
    Bus::get().attachByteStream("uart", &loopback);
    EXPECT_EQ(Bus::get().byteStreamSend("uart", text("ping")), 0);
    ASSERT_EQ(received.size(), 1u);
    EXPECT_EQ(received[0], text("ping"));
}

TEST_F(CoreTest, ByteStreamDeviceSeesBoundFlightSideAndDetachesItself) {
    // What a device adapter (Wsts.BusByteStreamDevice) needs from the bus
    Wsts::LoopbackByteStream adapter;
    Wsts::LoopbackByteStream other;
    EXPECT_TRUE(Bus::get().byteStreamBound("uart"));  // the fixture binds the flight side
    EXPECT_FALSE(Bus::get().byteStreamBound("nobody"));
    Bus::get().attachByteStream("uart", &adapter);
    Bus::get().detachByteStream("uart", &other);  // not the device there: nothing happens
    EXPECT_EQ(Bus::get().byteStreamSend("uart", text("a")), 0);
    EXPECT_EQ(received.size(), 1u);
    Bus::get().detachByteStream("uart", &adapter);
    EXPECT_EQ(Bus::get().byteStreamSend("uart", text("b")), 0);
    EXPECT_EQ(received.size(), 1u);
    // A device's reply is recorded as model traffic and passes the fault table
    Wsts::Fault drop;
    drop.endpoint = "uart";
    drop.kind = Wsts::FaultKind::DROP;
    drop.dir = Wsts::FaultDir::TO_FLIGHT;
    (void)Bus::get().addFault(drop);
    Bus::get().byteStreamInject("uart", text("lost"), "model");
    EXPECT_EQ(received.size(), 1u);
}

TEST_F(CoreTest, I2cRegisterModel) {
    ASSERT_TRUE(imu.set("0x75", "0x68"));
    ASSERT_TRUE(imu.set("0x3B", "1, 2 3"));
    EXPECT_FALSE(imu.set("0x3B", "999"));
    std::uint8_t value = 0;
    EXPECT_EQ(readRegister(0x75, value), 0);
    EXPECT_EQ(value, 0x68);
    Bytes read(3, 0);
    EXPECT_EQ(Bus::get().i2cTransact("i2c", 0x68, Bytes{0x3B}, read), 0);
    EXPECT_EQ(read, (Bytes{1, 2, 3}));
    // Nothing answers at another address
    EXPECT_EQ(Bus::get().i2cTransact("i2c", 0x10, Bytes{0}, read), 1);
}

TEST_F(CoreTest, GpioLoopbackInputAndEdges) {
    bool level = true;
    EXPECT_EQ(Bus::get().gpioRead("pin", level), 0);
    EXPECT_FALSE(level);
    EXPECT_EQ(Bus::get().gpioWrite("pin", true), 0);
    EXPECT_EQ(Bus::get().gpioRead("pin", level), 0);
    EXPECT_TRUE(level) << "an undriven pin reads back what was written";
    EXPECT_TRUE(Bus::get().gpioOutput("pin"));

    Bus::get().gpioSetInput("pin", false);
    Bus::get().gpioSetInput("pin", false);
    Bus::get().gpioSetInput("pin", true);
    EXPECT_EQ(edges, (std::vector<bool>{false, true})) << "one callback per level change";
}

// What a device adapter (Wsts.BusI2cDevice, Wsts.BusSpiDevice, Wsts.BusGpioDevice) needs from
// the bus: it implements the device interface and attaches and detaches itself

class TestI2cDevice : public Wsts::I2cDevice {
  public:
    int transact(std::uint32_t addr, const Bytes& write, Bytes& read) override {
        calls++;
        this->addr = addr;
        lastWrite = write;
        read = reply;
        return 0;
    }
    int calls = 0;
    std::uint32_t addr = 0;
    Bytes lastWrite;
    Bytes reply;
};

class TestSpiDevice : public Wsts::SpiDevice {
  public:
    int transfer(const Bytes& write, Bytes& read) override {
        calls++;
        lastWrite = write;
        for (std::size_t i = 0; i < read.size(); i++) {
            read[i] = static_cast<std::uint8_t>(i + 1);
        }
        return 0;
    }
    int calls = 0;
    Bytes lastWrite;
};

class TestGpioDevice : public Wsts::GpioDevice {
  public:
    void onWrite(bool level) override {
        calls++;
        levels.push_back(level);
    }
    int calls = 0;
    std::vector<bool> levels;
};

TEST_F(CoreTest, TwoI2cDevicesShareABusAndDetachByAddress) {
    TestI2cDevice power;
    TestI2cDevice other;
    power.reply = text("P");
    other.reply = text("O");
    Bus::get().attachI2c("bus", 0x40, &power);
    Bus::get().attachI2c("bus", 0x41, &other);
    Bytes read(1, 0);
    EXPECT_EQ(Bus::get().i2cTransact("bus", 0x40, Bytes{2}, read), 0);
    EXPECT_EQ(read, text("P"));
    EXPECT_EQ(Bus::get().i2cTransact("bus", 0x41, Bytes{3}, read), 0);
    EXPECT_EQ(read, text("O"));
    EXPECT_EQ(power.addr, 0x40);
    EXPECT_EQ(power.lastWrite, Bytes{2});
    // A detach that is not the device at the address leaves it alone
    Bus::get().detachI2c("bus", 0x40, &other);
    EXPECT_EQ(Bus::get().i2cTransact("bus", 0x40, Bytes{2}, read), 0);
    // Its own detach takes the address off the bus; the other address keeps answering
    Bus::get().detachI2c("bus", 0x40, &power);
    EXPECT_EQ(Bus::get().i2cTransact("bus", 0x40, Bytes{2}, read), 1);
    EXPECT_EQ(Bus::get().i2cTransact("bus", 0x41, Bytes{3}, read), 0);
    EXPECT_EQ(read, text("O"));
}

TEST_F(CoreTest, SpiDeviceAnswersAndDetachesItself) {
    TestSpiDevice device;
    TestSpiDevice other;
    Bus::get().attachSpi("cs", &device);
    Bytes write{text("hello")};
    Bytes read(3, 0);
    EXPECT_EQ(Bus::get().spiTransfer("cs", write, read), 0);
    EXPECT_EQ(device.calls, 1);
    EXPECT_EQ(device.lastWrite, text("hello"));
    EXPECT_EQ(read, (Bytes{1, 2, 3}));
    Bus::get().detachSpi("cs", &other);  // not the device there: nothing happens
    read.assign(2, 0);
    EXPECT_EQ(Bus::get().spiTransfer("cs", write, read), 0);
    EXPECT_EQ(device.calls, 2);
    Bus::get().detachSpi("cs", &device);
    // Nothing attached: MISO floats as zeros
    read.assign(2, 0);
    EXPECT_EQ(Bus::get().spiTransfer("cs", write, read), 0);
    EXPECT_EQ(read, (Bytes{0, 0}));
}

TEST_F(CoreTest, EachChipOfASpiBusMayHaveADevice) {
    TestSpiDevice shared;
    TestSpiDevice second;
    Bus::get().attachSpi("bus", &shared);
    Bus::get().attachSpi("bus_2", &second);
    Bytes read(1, 0);
    EXPECT_EQ(Bus::get().spiTransfer("bus", 2u, text("a"), read), 0);
    EXPECT_EQ(second.lastWrite, text("a"));
    EXPECT_EQ(shared.calls, 0);
    // A chip without a device of its own: the one of the bus
    EXPECT_EQ(Bus::get().spiTransfer("bus", 1u, text("b"), read), 0);
    EXPECT_EQ(shared.lastWrite, text("b"));
    // A fault of the chip's endpoint is that chip's alone
    ASSERT_TRUE(run(R"({"op":"fault_set","endpoint":"bus_2","kind":"error","arg":7})"));
    EXPECT_EQ(Bus::get().spiTransfer("bus", 2u, text("a"), read), 7);
    EXPECT_EQ(Bus::get().spiTransfer("bus", 1u, text("b"), read), 0);
    Bus::get().detachSpi("bus", &shared);
    Bus::get().detachSpi("bus_2", &second);
}

TEST(Completions, WhatIsStartedWhileDeliveringWaitsForTheNextCall) {
    Wsts::Completions completions;
    std::vector<int> done;
    EXPECT_FALSE(completions.deliver());
    completions.later([&]() {
        done.push_back(1);
        completions.later([&]() { done.push_back(3); });
    });
    completions.later([&]() { done.push_back(2); });
    EXPECT_TRUE(completions.deliver());
    EXPECT_EQ(done, (std::vector<int>{1, 2}));
    EXPECT_TRUE(completions.deliver());
    EXPECT_EQ(done, (std::vector<int>{1, 2, 3}));
    EXPECT_FALSE(completions.deliver());
    // No main loop runs here: an interrupt handler's work is done at once
    Wsts::Completions::interrupt([&]() { done.push_back(4); });
    EXPECT_EQ(done.back(), 4);
}

TEST(Completions, ReceivedBytesAreTakenInOrder) {
    Wsts::ReceivedBytes received;
    EXPECT_TRUE(received.empty());
    received.push(text("abc"));
    received.push(text("de"));
    std::uint8_t to[4] = {};
    EXPECT_EQ(received.take(to, sizeof(to)), 4u);
    EXPECT_EQ(Bytes(to, to + 4), text("abcd"));
    EXPECT_EQ(received.take(to, sizeof(to)), 1u);
    EXPECT_EQ(to[0], 'e');
    EXPECT_TRUE(received.empty());
    EXPECT_EQ(received.take(to, sizeof(to)), 0u);
}

TEST_F(CoreTest, GpioDeviceSeesFlightWritesAndDetachesItself) {
    TestGpioDevice device;
    TestGpioDevice other;
    Bus::get().attachGpio("switch", &device);
    EXPECT_EQ(Bus::get().gpioWrite("switch", true), 0);
    EXPECT_EQ(Bus::get().gpioWrite("switch", false), 0);
    ASSERT_EQ(device.levels.size(), 2u);
    EXPECT_TRUE(device.levels[0]);
    EXPECT_FALSE(device.levels[1]);
    Bus::get().detachGpio("switch", &other);  // not the device there: nothing happens
    EXPECT_EQ(Bus::get().gpioWrite("switch", true), 0);
    EXPECT_EQ(device.calls, 3);
    Bus::get().detachGpio("switch", &device);
    EXPECT_EQ(Bus::get().gpioWrite("switch", false), 0);
    EXPECT_EQ(device.calls, 3);
}

// ----------------------------------------------------------------------
// Faults
// ----------------------------------------------------------------------

TEST_F(CoreTest, ErrorFaultIsCountBounded) {
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "i2c", "kind": "error", "arg": 3, "count": 2})"));
    std::uint8_t value = 0;
    EXPECT_EQ(readRegister(0, value), 3);
    EXPECT_EQ(readRegister(0, value), 3);
    EXPECT_EQ(readRegister(0, value), 0);
    EXPECT_EQ(Bus::get().activeFaults(), 0u);
    EXPECT_EQ(Bus::get().counters().faultHits, 2u);
    EXPECT_EQ(Bus::get().counters().errors, 2u);
}

TEST_F(CoreTest, FaultExpiresAfterTicks) {
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "i2c", "kind": "drop", "ticks": 2})"));
    std::uint8_t value = 0;
    EXPECT_NE(readRegister(0, value), 0);
    Control::get().onTick();
    EXPECT_NE(readRegister(0, value), 0);
    Control::get().onTick();
    EXPECT_EQ(readRegister(0, value), 0);
}

TEST_F(CoreTest, CorruptStuckAndDirection) {
    ASSERT_TRUE(imu.set("0", "0x0F"));
    std::uint8_t value = 0;
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "i2c", "kind": "corrupt", "arg": 0xFF, "dir": "to_flight", "count": 1})"));
    EXPECT_EQ(readRegister(0, value), 0);
    EXPECT_EQ(value, 0xF0);
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "i2c", "kind": "stuck", "arg": 0x7F, "dir": "to_flight"})"));
    EXPECT_EQ(readRegister(0, value), 0);
    EXPECT_EQ(value, 0x7F);
    ASSERT_TRUE(run(R"({"op": "fault_clear", "endpoint": "i2c"})"));
    EXPECT_EQ(readRegister(0, value), 0);
    EXPECT_EQ(value, 0x0F);
}

TEST_F(CoreTest, ByteStreamDropDuplicateAndInject) {
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "uart", "kind": "drop", "dir": "to_flight", "count": 1})"));
    ASSERT_TRUE(run(R"({"op": "inject_bytes", "endpoint": "uart", "text": "lost"})"));
    EXPECT_TRUE(received.empty());
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "uart", "kind": "duplicate", "dir": "to_flight", "count": 1})"));
    ASSERT_TRUE(run(R"({"op": "inject_bytes", "endpoint": "uart", "data": "4142"})"));
    ASSERT_EQ(received.size(), 2u);
    EXPECT_EQ(received[0], text("AB"));
    EXPECT_EQ(received[1], text("AB"));
}

// ----------------------------------------------------------------------
// Packets (a SpaceWire network)
// ----------------------------------------------------------------------

namespace {
//! A node that keeps what it receives and answers each packet with `reply`, if any
class TestPacketNode : public Wsts::PacketDevice {
  public:
    void onPacket(const Bytes& packet, Wsts::PacketSink& sink) override {
        packets.push_back(packet);
        if (!reply.empty()) {
            sink.send(reply);
        }
    }
    std::vector<Bytes> packets;
    Bytes reply;
};

//! Flight software's side of a packet endpoint
struct PacketFlight {
    explicit PacketFlight(const std::string& endpoint) {
        Bus::get().bindPacket(endpoint, [this](const Bytes& packet) { received.push_back(packet); });
    }
    std::vector<Bytes> received;
};

Bytes bytes(std::initializer_list<int> values) {
    Bytes out;
    for (int v : values) {
        out.push_back(static_cast<std::uint8_t>(v));
    }
    return out;
}
}  // namespace

TEST_F(CoreTest, APacketIsRoutedByItsLogicalAddressAndAnswered) {
    PacketFlight flight("spw");
    TestPacketNode instrument;
    TestPacketNode other;
    instrument.reply = bytes({0x20, 0x01, 0xAA});
    Bus::get().attachPacket("spw", 0xFE, &instrument);
    Bus::get().attachPacket("spw", 0x40, &other);
    // Two path address bytes, consumed by the routers on the way; the node keeps its logical address
    EXPECT_EQ(Bus::get().packetSend("spw", bytes({0x03, 0x01, 0xFE, 0x01, 0x42})), 0);
    ASSERT_EQ(instrument.packets.size(), 1u);
    EXPECT_EQ(instrument.packets[0], bytes({0xFE, 0x01, 0x42}));
    EXPECT_TRUE(other.packets.empty());
    ASSERT_EQ(flight.received.size(), 1u) << "the reply, during the send";
    EXPECT_EQ(flight.received[0], bytes({0x20, 0x01, 0xAA}));
    // The route of a packet
    std::size_t start = 0;
    std::uint32_t logical = 0;
    EXPECT_TRUE(Bus::packetRoute(bytes({0x05, 0x41, 0x00}), start, logical));
    EXPECT_EQ(start, 1u);
    EXPECT_EQ(logical, 0x41u);
    EXPECT_FALSE(Bus::packetRoute(bytes({0x01, 0x02}), start, logical)) << "path addresses only";
}

TEST_F(CoreTest, APacketNothingReceivesIsUnansweredAndAnyAddressTakesTheRest) {
    PacketFlight flight("spw");
    EXPECT_EQ(Bus::get().packetSend("spw", bytes({0x50, 0x01})), 0) << "a sender cannot tell";
    EXPECT_EQ(Bus::get().packetSend("spw", bytes({0x01})), 0) << "no logical address";
    const auto traffic = Bus::get().traffic().at("spw");
    EXPECT_EQ(traffic.unanswered, 2u);
    EXPECT_EQ(traffic.byAddress.at(0x50).unanswered, 1u);
    EXPECT_EQ(traffic.byAddress.count(0x01), 0u) << "a packet without a logical address has no address";
    Wsts::SimEvent event;
    std::vector<std::string> unanswered;
    while (Control::get().popEvent(event)) {
        if (event.code == Wsts::SimEvent::UNANSWERED) {
            unanswered.push_back(event.text + "@" + std::to_string(event.a));
        }
    }
    EXPECT_EQ(unanswered[0], "packet@80");

    TestPacketNode fallback;
    TestPacketNode named;
    Bus::get().attachPacket("spw", Wsts::PACKET_ANY_ADDRESS, &fallback);
    Bus::get().attachPacket("spw", 0x60, &named);
    (void)Bus::get().packetSend("spw", bytes({0x50, 0x02}));
    (void)Bus::get().packetSend("spw", bytes({0x60, 0x03}));
    EXPECT_EQ(fallback.packets, (std::vector<Bytes>{bytes({0x50, 0x02})}));
    EXPECT_EQ(named.packets, (std::vector<Bytes>{bytes({0x60, 0x03})}));
    Bus::get().detachPacket("spw", 0x60, &fallback);  // not the node there: nothing happens
    (void)Bus::get().packetSend("spw", bytes({0x60, 0x04}));
    EXPECT_EQ(named.packets.size(), 2u);
    Bus::get().detachPacket("spw", 0x60, &named);
    (void)Bus::get().packetSend("spw", bytes({0x60, 0x05}));
    EXPECT_EQ(fallback.packets.size(), 2u) << "the rest of the addresses";

    // A node that stands in for another gives the address back
    TestPacketNode standIn;
    EXPECT_EQ(Bus::get().attachPacket("spw", 0x60, &named), nullptr);
    EXPECT_EQ(Bus::get().attachPacket("spw", 0x60, &standIn), &named);
    (void)Bus::get().packetSend("spw", bytes({0x60, 0x06}));
    EXPECT_EQ(standIn.packets.size(), 1u);
    Bus::get().replacePacket("spw", 0x60, &standIn, &named);
    (void)Bus::get().packetSend("spw", bytes({0x60, 0x07}));
    EXPECT_EQ(named.packets.back(), bytes({0x60, 0x07}));
}

TEST_F(CoreTest, PacketFaultsAndInjection) {
    PacketFlight flight("spw");
    TestPacketNode node;
    Bus::get().attachPacket("spw", 0x40, &node);
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "spw", "kind": "error", "arg": 7, "dir": "to_device", "count": 1})"));
    EXPECT_EQ(Bus::get().packetSend("spw", bytes({0x40, 0x01})), 7);
    EXPECT_TRUE(node.packets.empty());
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "spw", "kind": "drop", "dir": "to_device", "count": 1})"));
    EXPECT_EQ(Bus::get().packetSend("spw", bytes({0x40, 0x02})), 0);
    EXPECT_TRUE(node.packets.empty());
    EXPECT_EQ(Bus::get().traffic().at("spw").unanswered, 0u) << "lost, not unanswered";
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "spw", "kind": "duplicate", "dir": "to_device", "count": 1})"));
    (void)Bus::get().packetSend("spw", bytes({0x40, 0x03}));
    EXPECT_EQ(node.packets.size(), 2u);
    // Corrupting the address sends the packet astray
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "spw", "kind": "corrupt", "arg": 1, "dir": "to_device", "count": 1})"));
    (void)Bus::get().packetSend("spw", bytes({0x40, 0x04}));
    EXPECT_EQ(node.packets.size(), 2u);
    EXPECT_EQ(Bus::get().traffic().at("spw").byAddress.at(0x41).unanswered, 1u);

    std::string error;
    EXPECT_FALSE(run(R"({"op": "inject_packet", "endpoint": "spw", "data": ""})", &error));
    EXPECT_FALSE(run(R"({"op": "inject_packet", "endpoint": "nowhere", "data": "20"})", &error));
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "spw", "kind": "drop", "dir": "to_flight", "count": 1})"));
    ASSERT_TRUE(run(R"({"op": "inject_packet", "endpoint": "spw", "data": "2001"})"));
    EXPECT_TRUE(flight.received.empty());
    ASSERT_TRUE(run(R"({"op": "inject_packet", "endpoint": "spw", "data": "200102"})"));
    EXPECT_EQ(flight.received, (std::vector<Bytes>{bytes({0x20, 0x01, 0x02})}));
}

TEST_F(CoreTest, PacketsAreRecordedAndTheirAnswersReplayed) {
    const std::string path = tempFile("packets.jsonl");
    PacketFlight flight("spw");
    TestPacketNode node;
    node.reply = bytes({0x20, 0x99});
    Bus::get().attachPacket("spw", 0x40, &node);
    ASSERT_TRUE(run(R"({"op": "record_start", "path": ")" + path + R"("})"));
    Control::get().onTick();
    (void)Bus::get().packetSend("spw", bytes({0x02, 0x40, 0x07}));
    ASSERT_TRUE(run(R"({"op": "record_stop"})"));
    std::ifstream file(path);
    std::vector<std::string> lines;
    std::string line;
    while (std::getline(file, line)) {
        lines.push_back(line);
    }
    ASSERT_EQ(lines.size(), 2u);
    EXPECT_EQ(lines[0], R"({"addr":64,"data":"024007","endpoint":"spw","rec":"pkt_tx","src":"flight","status":0,"tick":1})");
    EXPECT_EQ(lines[1], R"({"data":"2099","endpoint":"spw","rec":"pkt_rx","src":"model","tick":1})");

    // Responses: the recorded answer reaches flight software, and the node is bypassed
    flight.received.clear();
    node.packets.clear();
    ASSERT_TRUE(run(R"({"op": "scenario_load", "path": ")" + path + R"(", "mode": "responses"})"));
    ASSERT_TRUE(run(R"({"op": "scenario_start"})"));
    (void)Bus::get().packetSend("spw", bytes({0x02, 0x40, 0x07}));
    EXPECT_TRUE(node.packets.empty());
    EXPECT_TRUE(flight.received.empty()) << "the node's live answer is not given";
    Control::get().onTick();
    EXPECT_EQ(flight.received, (std::vector<Bytes>{bytes({0x20, 0x99})}));
    std::remove(path.c_str());
}

// ----------------------------------------------------------------------
// The RMAP target (ECSS-E-ST-50-52C)
// ----------------------------------------------------------------------

namespace {
//! An RMAP command as an initiator writes it: target, protocol 1, instruction, key, reply
//! address, initiator, transaction ID, extended address, address, length, header CRC, and for
//! a write or read-modify-write the data and its CRC
Bytes rmapCommand(std::uint8_t target, std::uint8_t code, std::uint8_t key, const Bytes& replyAddress,
                  std::uint8_t initiator, std::uint16_t transaction, std::uint32_t address, std::uint32_t length,
                  const Bytes& data = Bytes(), bool withData = false) {
    const auto replyWords = static_cast<std::uint8_t>((replyAddress.size() + 3) / 4);
    Bytes out{target, 0x01, static_cast<std::uint8_t>(0x40 | (code << 2) | replyWords), key};
    for (std::size_t i = replyAddress.size(); i < replyWords * 4U; i++) {
        out.push_back(0x00);  // padding first
    }
    out.insert(out.end(), replyAddress.begin(), replyAddress.end());
    out.push_back(initiator);
    out.push_back(static_cast<std::uint8_t>(transaction >> 8));
    out.push_back(static_cast<std::uint8_t>(transaction));
    out.push_back(0x00);
    for (int shift = 24; shift >= 0; shift -= 8) {
        out.push_back(static_cast<std::uint8_t>(address >> shift));
    }
    for (int shift = 16; shift >= 0; shift -= 8) {
        out.push_back(static_cast<std::uint8_t>(length >> shift));
    }
    out.push_back(Wsts::rmapCrc(out));
    if (withData) {
        out.insert(out.end(), data.begin(), data.end());
        out.push_back(Wsts::rmapCrc(data));
    }
    return out;
}

constexpr std::uint8_t WRITE_VERIFY_ACK_INC = 0xF;  // 1111
constexpr std::uint8_t WRITE_ACK_INC = 0xB;         // 1011
constexpr std::uint8_t WRITE_INC = 0x9;             // 1001: no reply
constexpr std::uint8_t READ_INC = 0x3;              // 0011
constexpr std::uint8_t RMW = 0x7;                   // 0111

struct RmapBench {
    RmapBench() : flight("spw") {
        Bus::get().attachPacket("spw", 0xFE, &target);
    }
    //! The reply to one command, or empty
    Bytes send(const Bytes& command) {
        flight.received.clear();
        (void)Bus::get().packetSend("spw", command);
        return flight.received.empty() ? Bytes() : flight.received.front();
    }
    PacketFlight flight;
    Wsts::RmapTarget target;
};
}  // namespace

TEST_F(CoreTest, TheRmapCrcIsTheStandardsOne) {
    // The table of ECSS-E-ST-50-52C starts 00 91 E3 72
    EXPECT_EQ(Wsts::rmapCrc(bytes({0x01})), 0x91);
    EXPECT_EQ(Wsts::rmapCrc(bytes({0x02})), 0xE3);
    EXPECT_EQ(Wsts::rmapCrc(bytes({0x03})), 0x72);
    // Packets of fprime-community's CommLib decode tests: a write reply and a write command header
    EXPECT_EQ(Wsts::rmapCrc(bytes({0x54, 0x01, 0x28, 0x00, 0x76, 0x00, 0x05})), 0xC4);
    EXPECT_EQ(Wsts::rmapCrc(bytes({0x54, 0x01, 0x70, 0x00, 0x76, 0x00, 0x05, 0x00, 0, 0, 0, 1, 0, 0, 1})), 0xF0);
}

TEST_F(CoreTest, AnRmapTargetIsWrittenAndReadBack) {
    RmapBench bench;
    ASSERT_TRUE(bench.target.set("key", "0x20"));
    ASSERT_TRUE(bench.target.set("base", "0x1000"));
    // A verified, acknowledged write; the reply comes back by the path the command gave
    const Bytes write = rmapCommand(0xFE, WRITE_VERIFY_ACK_INC, 0x20, bytes({0x03}), 0x67, 0x1234, 0x1010, 4,
                                    bytes({0xDE, 0xAD, 0xBE, 0xEF}), true);
    const Bytes ack = bench.send(write);
    // Path 03 (the reply address, its padding dropped), initiator 67, protocol 1, instruction
    // as a reply (00 1111 01), status 0, target FE, transaction 1234, header CRC
    Bytes expected = bytes({0x03, 0x67, 0x01, 0x3D, 0x00, 0xFE, 0x12, 0x34});
    expected.push_back(Wsts::rmapCrc(expected.data() + 1, expected.size() - 1));
    EXPECT_EQ(ack, expected);
    EXPECT_EQ(bench.target.peek(0x1010, 4), bytes({0xDE, 0xAD, 0xBE, 0xEF}));

    // A read of the same: reserved byte, length, header CRC, data, data CRC
    const Bytes data = bench.send(rmapCommand(0xFE, READ_INC, 0x20, Bytes(), 0x67, 0x0002, 0x100E, 6));
    ASSERT_EQ(data.size(), 12u + 6u + 1u);
    EXPECT_EQ(data[0], 0x67) << "no reply address: straight to the initiator's logical address";
    EXPECT_EQ(data[2], 0x0C) << "the command's instruction as a reply: 00, command 0011, no reply address words";
    EXPECT_EQ(data[3], 0x00);
    EXPECT_EQ(bytes({data[8], data[9], data[10]}), bytes({0, 0, 6}));
    EXPECT_EQ(data[11], Wsts::rmapCrc(data.data(), 11));
    EXPECT_EQ(Bytes(data.begin() + 12, data.begin() + 18), bytes({0x00, 0x00, 0xDE, 0xAD, 0xBE, 0xEF}));
    EXPECT_EQ(data[18], Wsts::rmapCrc(data.data() + 12, 6));
    EXPECT_EQ(bench.target.commands(), 2u);

    // A write that asks for no reply gets none
    EXPECT_TRUE(bench.send(rmapCommand(0xFE, WRITE_INC, 0x20, Bytes(), 0x67, 3, 0x1000, 1, bytes({0x55}), true)).empty());
    EXPECT_EQ(bench.target.peek(0x1000, 1), bytes({0x55}));
}

TEST_F(CoreTest, AnRmapTargetReportsWhatTheStandardSays) {
    RmapBench bench;
    ASSERT_TRUE(bench.target.set("size", "0x100"));
    ASSERT_TRUE(bench.target.set("mem.0x10", "0x11 0x22 0x33 0x44"));
    const auto status = [&bench](const Bytes& command) {
        const Bytes reply = bench.send(command);
        return reply.size() > 3 ? static_cast<int>(reply[3]) : -1;
    };
    EXPECT_EQ(status(rmapCommand(0xFE, READ_INC, 0x07, Bytes(), 0x67, 1, 0x10, 4)), 3) << "wrong key";
    EXPECT_EQ(status(rmapCommand(0xFE, READ_INC, 0x00, Bytes(), 0x67, 1, 0xFE, 4)), 10) << "past the end";
    EXPECT_EQ(status(rmapCommand(0xFE, 0x6, 0x00, Bytes(), 0x67, 1, 0x10, 4)), 2) << "command code 0110 is not used";
    EXPECT_EQ(status(rmapCommand(0xFE, 0x5, 0x00, Bytes(), 0x67, 1, 0x10, 4)), -1) << "0101 is not used either, and asks for no reply";
    // A header CRC that is wrong: discarded, no reply
    Bytes corrupt = rmapCommand(0xFE, READ_INC, 0x00, Bytes(), 0x67, 1, 0x10, 4);
    corrupt.back() ^= 0x01;
    EXPECT_EQ(status(corrupt), -1);
    EXPECT_EQ(bench.target.discarded(), 1u);
    EXPECT_EQ(status(bytes({0xFE, 0x02, 0x00})), -1) << "another protocol";

    // A data CRC that is wrong: a verified write writes nothing, an unverified one writes
    Bytes verified = rmapCommand(0xFE, WRITE_VERIFY_ACK_INC, 0, Bytes(), 0x67, 2, 0x10, 2, bytes({0xAA, 0xBB}), true);
    verified.back() ^= 0xFF;
    EXPECT_EQ(status(verified), 4);
    EXPECT_EQ(bench.target.peek(0x10, 2), bytes({0x11, 0x22}));
    Bytes unverified = rmapCommand(0xFE, WRITE_ACK_INC, 0, Bytes(), 0x67, 3, 0x10, 2, bytes({0xAA, 0xBB}), true);
    unverified.back() ^= 0xFF;
    EXPECT_EQ(status(unverified), 4);
    EXPECT_EQ(bench.target.peek(0x10, 2), bytes({0xAA, 0xBB}));
    Bytes early = rmapCommand(0xFE, WRITE_ACK_INC, 0, Bytes(), 0x67, 4, 0x10, 4, bytes({1, 2, 3, 4}), true);
    early.resize(early.size() - 2);
    EXPECT_EQ(status(early), 5) << "the packet ended before its data";
    Bytes extra = rmapCommand(0xFE, WRITE_ACK_INC, 0, Bytes(), 0x67, 5, 0x10, 1, bytes({1}), true);
    extra.push_back(0x00);
    EXPECT_EQ(status(extra), 6);

    // Read-modify-write: the old value comes back, the masked bits change
    const Bytes rmw = bench.send(rmapCommand(0xFE, RMW, 0, Bytes(), 0x67, 6, 0x12, 4, bytes({0xFF, 0x00, 0x0F, 0xF0}), true));
    ASSERT_GE(rmw.size(), 15u);
    EXPECT_EQ(rmw[3], 0);
    EXPECT_EQ(Bytes(rmw.begin() + 12, rmw.begin() + 14), bytes({0x33, 0x44}));
    EXPECT_EQ(bench.target.peek(0x12, 2), bytes({0x3F, 0x04}));
    EXPECT_EQ(status(rmapCommand(0xFE, RMW, 0, Bytes(), 0x67, 7, 0x12, 3, bytes({1, 2, 3}), true)), 11);
}

TEST_F(CoreTest, AnRmapTargetsMemoryCanFollowASignal) {
    RmapBench bench;
    EXPECT_FALSE(bench.target.set("mem.0x20", "1000 as u16")) << "two bytes need their order";
    EXPECT_FALSE(bench.target.set("mem.0x5000", "0x01")) << "outside memory";
    ASSERT_TRUE(bench.target.set("mem.0x20", "1000 as u16be"));
    EXPECT_EQ(bench.target.peek(0x20, 2), bytes({0x03, 0xE8}));
    bench.target.onTick(1);
    EXPECT_EQ(bench.target.peek(0x20, 2), bytes({0x03, 0xE8}));
    // Flight software's write ends it
    (void)bench.send(rmapCommand(0xFE, WRITE_ACK_INC, 0, Bytes(), 0x67, 1, 0x21, 1, bytes({0x00}), true));
    ASSERT_TRUE(bench.target.set("mem.0x22", "7 as u8"));  // another one, elsewhere
    bench.target.onTick(2);
    EXPECT_EQ(bench.target.peek(0x20, 3), bytes({0x03, 0x00, 0x07}));
}

TEST_F(CoreTest, GpioStuckFault) {
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "pin", "kind": "stuck", "arg": 1})"));
    bool level = false;
    EXPECT_EQ(Bus::get().gpioWrite("pin", false), 0);
    EXPECT_EQ(Bus::get().gpioRead("pin", level), 0);
    EXPECT_TRUE(level);
}

TEST_F(CoreTest, FaultEventsAreReportedOncePerFault) {
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "i2c", "kind": "error", "count": 3})"));
    std::uint8_t value = 0;
    for (int i = 0; i < 3; i++) {
        (void)readRegister(0, value);
    }
    std::vector<Wsts::SimEvent::Code> codes;
    Wsts::SimEvent event;
    while (Control::get().popEvent(event)) {
        codes.push_back(event.code);
    }
    EXPECT_EQ(codes, (std::vector<Wsts::SimEvent::Code>{Wsts::SimEvent::FAULT_ARMED, Wsts::SimEvent::FAULT_TRIGGERED,
                                                        Wsts::SimEvent::FAULT_EXPIRED}));
}

// ----------------------------------------------------------------------
// Control
// ----------------------------------------------------------------------

TEST_F(CoreTest, RejectsBadActions) {
    std::string error;
    EXPECT_FALSE(run(R"({"op": "nope"})", &error));
    EXPECT_NE(error.find("unknown op"), std::string::npos);
    EXPECT_FALSE(run(R"({"op": "fault_set", "endpoint": "missing", "kind": "drop"})", &error));
    EXPECT_NE(error.find("unknown endpoint"), std::string::npos);
    EXPECT_FALSE(run(R"({"op": "fault_set", "endpoint": "i2c", "kind": "melt"})", &error));
    EXPECT_FALSE(run(R"({"op": "set_rate", "rate": 0})", &error));
    EXPECT_FALSE(run(R"({"op": "inject_bytes", "endpoint": "uart", "data": "xyz"})", &error));
    EXPECT_FALSE(run(R"({"op": "model_set", "model": "ghost", "key": "a", "value": "b"})", &error));
    EXPECT_FALSE(run("{broken", &error));
}

TEST_F(CoreTest, ActivityCountsOutstandingWork) {
    Wsts::Activity& activity = Wsts::Activity::get();
    EXPECT_FALSE(activity.counting()) << "no counting queue in this executable";
    EXPECT_TRUE(activity.waitQuiescent(std::chrono::milliseconds(0)));
    activity.begin();
    {
        Wsts::Activity::Scope scope;
        EXPECT_EQ(activity.pending(), 2u);
        EXPECT_EQ(activity.pendingElsewhere(), 1u) << "this thread's own scope is not work it waits for";
    }
    EXPECT_FALSE(activity.waitQuiescent(std::chrono::milliseconds(10)));
    std::thread worker([&activity]() {
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
        activity.end();
    });
    EXPECT_TRUE(activity.waitQuiescent(std::chrono::milliseconds(2000)));
    worker.join();
    activity.end();  // one too many: stays at zero
    EXPECT_EQ(activity.pending(), 0u);
    EXPECT_EQ(activity.total(), 2u);
    EXPECT_EQ(activity.holders(), "");
}

TEST_F(CoreTest, ATickTakenWhileWorkIsOutstandingIsCounted) {
    Control& control = Control::get();
    control.onTick();
    EXPECT_EQ(control.status().busyTicks, 0u);
    EXPECT_EQ(control.status().activity, 0u) << "a tick is work only while it is being taken";
    Wsts::Activity::get().begin();  // a handler still running when the next tick comes
    control.onTick();
    control.onTick();
    Wsts::Activity::get().end();
    control.onTick();
    const Wsts::SimStatus status = control.status();
    EXPECT_EQ(status.busyTicks, 2u);
    EXPECT_EQ(status.toJson().num("busy_ticks", -1), 2);
    EXPECT_EQ(status.toJson().num("activity", -1), 0);
    EXPECT_FALSE(status.counting);
    {
        // Injected bytes are delivered on the caller's thread: work for as long as that takes
        Wsts::Activity::Scope scope;
        control.onTick();
    }
    EXPECT_EQ(control.status().busyTicks, 2u) << "the tick source's own scope does not make a tick busy";
}

// ----------------------------------------------------------------------
// Stepped time: the built-in ticker stands for a tick source (Wsts.SimTick brackets its
// ticks with the same two calls)
// ----------------------------------------------------------------------

namespace {
struct Ticker {
    explicit Ticker(std::uint32_t hz) { Control::get().startInternalTicker(hz); }
    ~Ticker() { Control::get().stopInternalTicker(); }
};
}  // namespace

TEST_F(CoreTest, SteppedTimeDoesNotWaitForTheWallClock) {
    Control& control = Control::get();
    ASSERT_TRUE(run(R"({"op": "pause"})"));
    ASSERT_TRUE(run(R"({"op": "set_stepped", "stepped": true})"));
    EXPECT_TRUE(control.status().stepped);
    Ticker ticker(10);  // ten ticks a second, were this real time
    const auto started = std::chrono::steady_clock::now();
    ASSERT_TRUE(run(R"({"op": "step", "ticks": 600})"));
    ASSERT_TRUE(eventually([&control]() { return control.paused(); }));
    EXPECT_LT(std::chrono::steady_clock::now() - started, std::chrono::seconds(5)) << "a minute of simulated time";
    const Wsts::SimStatus status = control.status();
    EXPECT_EQ(status.tick, 600u) << "exactly the ticks asked for";
    EXPECT_DOUBLE_EQ(status.simSeconds, 60.0);
    EXPECT_EQ(status.tickPeriodNs, 100000000u);
    EXPECT_DOUBLE_EQ(status.rate, 0.0) << "no limit unless one is set";
    EXPECT_TRUE(status.toJson().flag("stepped"));
    // Back in real time the same ticker follows the clock again
    ASSERT_TRUE(run(R"({"op": "set_stepped", "stepped": false})"));
    ASSERT_TRUE(run(R"({"op": "resume"})"));
    std::this_thread::sleep_for(std::chrono::milliseconds(250));
    EXPECT_LE(control.tick(), 604u);
    EXPECT_GE(control.tick(), 601u);
}

TEST_F(CoreTest, ATickIsTakenWhenTheLastOneIsFinished) {
    Control& control = Control::get();
    control.setStepped(true);
    // Flight software: every tick gives it one piece of work
    control.addTickListener([](std::uint64_t, bool paused) {
        if (!paused) {
            Wsts::Activity::get().begin();
        }
    });
    Ticker ticker(1000);
    ASSERT_TRUE(eventually([&control]() { return control.tick() == 1; }));
    std::this_thread::sleep_for(std::chrono::milliseconds(60));
    EXPECT_EQ(control.tick(), 1u) << "sixty tick periods of wall time: no second tick while the first is unfinished";
    for (std::uint64_t tick = 2; tick <= 5; tick++) {
        Wsts::Activity::get().end();  // the handler returns
        ASSERT_TRUE(eventually([&control, tick]() { return control.tick() == tick; }));
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
        EXPECT_EQ(control.tick(), tick);
    }
    EXPECT_EQ(control.status().busyTicks, 0u);
    control.setStepped(false);  // lets the last tick go
    Wsts::Activity::get().end();
}

TEST_F(CoreTest, AnActionWhileTheDeploymentStopsDoesNotWaitForItsTasks) {
    Control& control = Control::get();
    control.setStepped(true);
    // A task's work that will never finish: the task was told to exit
    std::thread([]() { Wsts::Activity::get().begin(); }).join();
    ASSERT_GT(Wsts::Activity::get().pendingElsewhere(), 0u);
    control.beginStop();
    EXPECT_TRUE(control.stopping());
    const auto start = std::chrono::steady_clock::now();
    {
        Control::ActionGate gate;  // a ground relay's uplink, say
    }
    EXPECT_LT(std::chrono::steady_clock::now() - start, std::chrono::milliseconds(500))
        << "not the step limit's ten seconds";
    Wsts::Activity::get().end();
    control.setStepped(false);
    control.reset();
    EXPECT_FALSE(control.stopping());
}

TEST_F(CoreTest, TickTimesKeepTheSlowestTicks) {
    Wsts::TickTimes times;
    const std::uint64_t ns[] = {100, 900, 300, 900, 50, 700, 1200, 200};
    for (std::uint64_t i = 0; i < 8; i++) {
        times.add(i + 1, ns[i], 800);
    }
    EXPECT_EQ(times.ticks, 8u);
    EXPECT_EQ(times.maxNs, 1200u);
    EXPECT_EQ(times.totalNs, 4350u);
    EXPECT_EQ(times.overPeriod, 3u) << "900, 900 and 1200 ns against a period of 800";
    ASSERT_EQ(times.slowest.size(), Wsts::TickTimes::SLOWEST);
    const std::uint64_t ticks[] = {7, 2, 4, 6, 3};  // of two equal ticks the earlier first
    for (std::size_t i = 0; i < Wsts::TickTimes::SLOWEST; i++) {
        EXPECT_EQ(times.slowest[i].tick, ticks[i]) << "place " << i;
    }
    Wsts::JsonObj obj;
    times.addTo(obj);
    EXPECT_EQ(obj.num("ticks"), 8);
    EXPECT_EQ(obj.num("over_period"), 3);
    EXPECT_DOUBLE_EQ(obj.real("max_us"), 1.2);
    EXPECT_EQ(obj.num("slowest.0.tick"), 7);
    EXPECT_DOUBLE_EQ(obj.real("slowest.0.us"), 1.2);
    EXPECT_EQ(obj.num("slowest.4.tick"), 3);
    EXPECT_FALSE(obj.has("slowest.5.tick"));
}

TEST_F(CoreTest, SteppedTimeTimesItsTicksInHostTime) {
    Control& control = Control::get();
    std::atomic<std::uint64_t> slowTick{0};
    // Flight software: one tick keeps a handler busy for 30 ms of host time
    control.addTickListener([&slowTick](std::uint64_t tick, bool paused) {
        if (!paused && tick == slowTick.load()) {
            Wsts::Activity::get().begin();
            std::thread([]() {
                std::this_thread::sleep_for(std::chrono::milliseconds(30));
                Wsts::Activity::get().end();
            }).detach();
        }
    });
    {
        Ticker realTime(1000);  // a period of 1 ms
        ASSERT_TRUE(eventually([&control]() { return control.tick() >= 5; }));
    }
    EXPECT_EQ(control.tickTimes().ticks, 0u) << "real time is not timed";
    // The tick source starts again in stepped time: one that is in the middle of a real-time
    // wait when stepping begins takes its next tick unbracketed, and that tick is not timed
    ASSERT_TRUE(run(R"({"op": "pause"})"));
    ASSERT_TRUE(run(R"({"op": "set_stepped", "stepped": true})"));
    Ticker ticker(1000);
    const std::uint64_t first = control.tick() + 1;
    slowTick.store(first + 2);
    ASSERT_TRUE(run(R"({"op": "step", "ticks": 10})"));
    ASSERT_TRUE(eventually([&control, first]() { return control.paused() && control.tick() == first + 9; }));
    ASSERT_TRUE(eventually([&control]() { return control.tickTimes().ticks == 10; }));
    const Wsts::TickTimes times = control.tickTimes();
    ASSERT_FALSE(times.slowest.empty());
    EXPECT_EQ(times.slowest[0].tick, first + 2) << "the tick whose work took longest";
    EXPECT_GE(times.slowest[0].ns, 30000000u);
    EXPECT_GE(times.overPeriod, 1u);
    EXPECT_EQ(times.maxNs, times.slowest[0].ns);
    control.setStepped(false);
}

TEST_F(CoreTest, InSteppedTimeAReplayAppliesRecordedActionsBetweenTheSameTicks) {
    Control& control = Control::get();
    // The tick at which flight software receives what a probe endpoint is given
    std::vector<std::uint64_t> received_at;
    Bus::get().bindByteStream("probe", [&received_at](const Bytes&) { received_at.push_back(Control::get().tick()); });
    const std::string path = tempFile("between.jsonl");
    ASSERT_TRUE(run(R"({"op": "pause"})"));
    ASSERT_TRUE(run(R"({"op": "set_stepped", "stepped": true})"));
    ASSERT_TRUE(run(R"({"op": "record_start", "path": ")" + path + R"("})"));
    Ticker ticker(1000);
    // A client between steps, as a test drives a paused simulation
    ASSERT_TRUE(run(R"({"op": "step", "ticks": 5})"));
    ASSERT_TRUE(eventually([&control]() { return control.paused() && control.tick() == 5; }));
    ASSERT_TRUE(run(R"({"op": "inject_bytes", "endpoint": "probe", "text": "x"})"));
    ASSERT_TRUE(run(R"({"op": "step", "ticks": 3})"));
    ASSERT_TRUE(eventually([&control]() { return control.paused() && control.tick() == 8; }));
    ASSERT_TRUE(run(R"({"op": "record_stop"})"));
    ASSERT_EQ(received_at, (std::vector<std::uint64_t>{5})) << "between the fifth tick and the sixth";

    // Recorded at the tick each takes effect in: the one after the last tick taken
    std::ifstream file(path);
    std::vector<std::pair<std::string, std::int64_t>> actions;
    std::string line;
    while (std::getline(file, line)) {
        JsonObj obj;
        std::string error;
        ASSERT_TRUE(obj.parse(line, error)) << line;
        if (obj.has("op")) {
            actions.emplace_back(obj.str("op"), obj.num("tick"));
        }
    }
    const std::vector<std::pair<std::string, std::int64_t>> expected = {
        {"step", 1}, {"inject_bytes", 6}, {"step", 6}};
    EXPECT_EQ(actions, expected);

    // Replayed from where the run is (paused, at tick 8): the same steps and the bytes at
    // the same place between two ticks, five ticks into the replay
    ASSERT_TRUE(run(R"({"op": "scenario_load", "path": ")" + path + R"(", "mode": "stimulus"})"));
    ASSERT_TRUE(run(R"({"op": "scenario_start"})"));
    ASSERT_TRUE(eventually([&control]() { return control.paused() && control.tick() == 16; }))
        << "a paused replay takes its first step itself; tick " << control.tick();
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
    EXPECT_EQ(control.tick(), 16u) << "and pauses where the run it replays did";
    EXPECT_EQ(received_at, (std::vector<std::uint64_t>{5, 13}));
    EXPECT_EQ(control.status().scenarioState, Wsts::ScenarioState::COMPLETED);
    control.setStepped(false);
    std::remove(path.c_str());
}

TEST_F(CoreTest, ALimitPacesSteppedTime) {
    Control& control = Control::get();
    control.setStepped(true);
    std::string error;
    EXPECT_FALSE(run(R"({"op": "set_rate", "rate": 5000})", &error));
    EXPECT_NE(error.find("0 (as fast as it goes)"), std::string::npos);
    ASSERT_TRUE(run(R"({"op": "set_rate", "rate": 2})"));
    EXPECT_DOUBLE_EQ(control.status().rate, 2.0);
    Ticker ticker(100);
    std::this_thread::sleep_for(std::chrono::milliseconds(300));
    const std::uint64_t paced = control.tick();
    EXPECT_GE(paced, 30u);
    EXPECT_LE(paced, 75u) << "about sixty: 100 Hz at twice real time for 0.3 s";
    ASSERT_TRUE(run(R"({"op": "set_rate", "rate": 0})"));
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
    EXPECT_GT(control.tick(), paced + 200) << "the limit is gone";
    control.setStepped(false);
    EXPECT_FALSE(run(R"({"op": "set_rate", "rate": 0})")) << "real time has no 'as fast as it goes'";
}

TEST_F(CoreTest, AnActionFromOutsideFallsBetweenTwoTicks) {
    Control& control = Control::get();
    control.setStepped(true);
    std::atomic<bool> hold{true};
    std::atomic<bool> inTick{false};
    // A tick whose work takes a while
    control.addTickListener([&](std::uint64_t, bool paused) {
        if (!paused) {
            inTick.store(true);
            Wsts::Activity::get().begin();
        }
    });
    std::thread flight([&]() {
        while (hold.load()) {
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        inTick.store(false);
        Wsts::Activity::get().end();
    });
    Ticker ticker(1000);
    ASSERT_TRUE(eventually([&]() { return inTick.load(); }));
    std::atomic<int> applied{0};
    std::atomic<std::uint64_t> appliedAt{0};
    std::thread client([&]() {
        Control::ActionGate gate;  // what the bridge holds around an action
        EXPECT_FALSE(inTick.load()) << "not inside a tick";
        appliedAt.store(control.tick());
        applied.store(1);
        std::this_thread::sleep_for(std::chrono::milliseconds(40));
        EXPECT_EQ(control.tick(), appliedAt.load()) << "and no tick starts while it is being applied";
        applied.store(2);
    });
    std::this_thread::sleep_for(std::chrono::milliseconds(30));
    EXPECT_EQ(applied.load(), 0) << "the tick is not finished: the action waits";
    hold.store(false);
    flight.join();
    client.join();
    EXPECT_EQ(applied.load(), 2);
    EXPECT_EQ(appliedAt.load(), 1u);
    control.setStepped(false);
    Wsts::Activity::get().reset();
}

TEST_F(CoreTest, ATickThatDoesNotFinishIsReportedAndPauses) {
    Control& control = Control::get();
    control.setStepped(true);
    control.setStepLimit(40);
    Wsts::Activity::get().setReporter([]() { return std::string("Payload.camera: 1"); });
    control.addTickListener([](std::uint64_t tick, bool paused) {
        if (!paused && tick == 3) {
            Wsts::Activity::get().begin();  // a handler that never returns
        }
    });
    Ticker ticker(1000);
    ASSERT_TRUE(eventually([&control]() { return control.paused(); }));
    EXPECT_EQ(control.tick(), 3u);
    EXPECT_EQ(control.stuck(), "Payload.camera: 1");
    EXPECT_EQ(control.status().toJson().str("stuck"), "Payload.camera: 1");
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
    EXPECT_EQ(control.tick(), 3u) << "it does not run on";
    Wsts::Activity::get().end();
    ASSERT_TRUE(run(R"({"op": "resume"})"));
    EXPECT_EQ(control.stuck(), "") << "a resume starts afresh";
    ASSERT_TRUE(eventually([&control]() { return control.tick() > 10; }));
    Wsts::Activity::get().setReporter(nullptr);
    control.setStepped(false);
}

TEST_F(CoreTest, ClockCyclesBelongToTheirTickInSteppedTime) {
    Control& control = Control::get();
    ASSERT_TRUE(run(R"({"op": "pause"})"));
    control.setStepped(true);
    std::atomic<std::uint64_t> count{0};
    Wsts::CycleClock clock;
    ASSERT_TRUE(clock.configure(1000.0, [&count]() { count++; }));
    clock.start();
    Ticker ticker(10);
    // Five ticks of 100 ms: 500 cycles of a 1 kHz clock, all issued before the step is
    // finished, although the step ends in a pause and no wall time is waited for
    const auto started = std::chrono::steady_clock::now();
    ASSERT_TRUE(run(R"({"op": "step", "ticks": 5})"));
    ASSERT_TRUE(eventually([&control]() { return control.paused(); }));
    ASSERT_TRUE(Wsts::Activity::get().waitQuiescent(std::chrono::milliseconds(2000)));
    EXPECT_EQ(count.load(), 500u);
    EXPECT_EQ(clock.overruns(), 0u);
    EXPECT_LT(std::chrono::steady_clock::now() - started, std::chrono::milliseconds(400)) << "half a second, simulated";
    clock.stop();
    control.setStepped(false);
}

TEST_F(CoreTest, CyclesLeftOverFromRealTimeComeWithTheFirstTickOfSteppedTime) {
    Control& control = Control::get();
    Wsts::CycleClock clock;
    ASSERT_TRUE(clock.configure(1000.0, []() {}));
    clock.start();
    Ticker ticker(10);
    // Paused in the middle of a tick, most of whose cycles are still to come
    ASSERT_TRUE(eventually([&]() { return control.status().tick >= 2 && clock.pending() > 50; }));
    ASSERT_TRUE(run(R"({"op": "pause"})"));
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
    ASSERT_GT(clock.pending(), 0u);
    const std::uint64_t clockStart = clock.cycles() + clock.pending();
    const std::uint64_t tick = control.status().tick;
    control.setStepped(true);
    ASSERT_TRUE(run(R"({"op": "step", "ticks": 3})"));
    ASSERT_TRUE(eventually([&]() { return control.paused() && control.status().tick == tick + 3; }));
    ASSERT_TRUE(control.waitQuiescent(std::chrono::milliseconds(2000)));
    EXPECT_EQ(clock.pending(), 0u);
    EXPECT_EQ(clock.cycles(), clockStart + 3u * 100u);
    clock.stop();
    control.setStepped(false);
}

// ----------------------------------------------------------------------
// One at a time: the turn that flight code takes in stepped time
// ----------------------------------------------------------------------

TEST_F(CoreTest, TheTurnGoesToTheReadyContenderOfLowestRank) {
    Wsts::Activity& activity = Wsts::Activity::get();
    EXPECT_FALSE(activity.enter()) << "in real time nothing is taken";
    activity.setExclusive(true);
    ASSERT_TRUE(activity.enter());
    ASSERT_TRUE(activity.enter()) << "again, by the thread that has it";
    EXPECT_TRUE(activity.hasTurn());
    std::mutex orderMutex;
    std::vector<int> order;
    std::atomic<bool> ready{false};
    auto contender = [&](int rank) {
        ASSERT_TRUE(activity.enter(static_cast<std::uint64_t>(rank)));
        {
            std::lock_guard<std::mutex> lock(orderMutex);
            order.push_back(rank);
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(2));
        activity.leave();
    };
    std::thread third(contender, 30);
    std::thread first(contender, 10);
    std::thread second(contender, 20);
    // A task between two messages: nothing to do yet, so it is passed over although its rank is lowest
    std::thread task([&]() {
        const Wsts::Activity::Ready hasMessage = [&ready]() { return ready.load(); };
        ASSERT_TRUE(activity.awaitTurn(5, hasMessage));
        {
            std::lock_guard<std::mutex> lock(orderMutex);
            order.push_back(5);
        }
        activity.leave();
    });
    std::this_thread::sleep_for(std::chrono::milliseconds(40));
    EXPECT_TRUE(order.empty()) << "the turn is taken";
    activity.leave();
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
    EXPECT_TRUE(order.empty()) << "taken twice, given up once";
    activity.leave();
    first.join();
    second.join();
    third.join();
    EXPECT_EQ(order, (std::vector<int>{10, 20, 30})) << "whichever thread got there first";
    ready.store(true);
    activity.poke();
    task.join();
    EXPECT_EQ(order.back(), 5);
    EXPECT_FALSE(activity.hasTurn());
}

#if defined(__linux__)
TEST_F(CoreTest, AThreadWhoseTurnItIsNotIsLeftAsleep) {
    // What a run's speed rests on: a deployment has many tasks, and each message that wakes them
    // all, for one to go on, costs as many switches as there are tasks
    Wsts::Activity& activity = Wsts::Activity::get();
    activity.setExclusive(true);
    std::atomic<bool> ready{false};
    std::atomic<long> switches{-1};
    std::thread bystander([&]() {
        const Wsts::Activity::Ready hasMessage = [&ready]() { return ready.load(); };
        ASSERT_TRUE(activity.awaitTurn(1000, hasMessage));
        struct rusage usage;
        ASSERT_EQ(::getrusage(RUSAGE_THREAD, &usage), 0);
        switches.store(usage.ru_nvcsw);
        activity.leave();
    });
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
    for (int i = 0; i < 1000; i++) {
        ASSERT_TRUE(activity.enter());
        activity.poke();
        activity.leave();
        std::this_thread::sleep_for(std::chrono::microseconds(20));  // time for it to wake, if it were woken
    }
    ready.store(true);
    activity.poke();
    bystander.join();
    EXPECT_LT(switches.load(), 100) << "woken for turns that were not its own";
}
#endif

TEST_F(CoreTest, AContenderThatBecomesReadyAsItGoesToSleepIsNotForgotten) {
    // A message is sent without the lock of the turn: not there at the contender's first look, there
    // at the second, which finds the contender to be the next and has no one asleep to wake
    Wsts::Activity& activity = Wsts::Activity::get();
    activity.setExclusive(true);
    std::atomic<int> looks{0};
    std::atomic<bool> taken{false};
    std::thread task([&]() {
        const Wsts::Activity::Ready fromTheSecondLook = [&looks]() { return looks.fetch_add(1) > 0; };
        taken.store(activity.awaitTurn(1000, fromTheSecondLook));
        activity.leave();
    });
    const bool came = eventually([&taken]() { return taken.load(); });
    EXPECT_TRUE(came);
    activity.setExclusive(false);  // lets it go if it was forgotten
    task.join();
}

TEST_F(CoreTest, AWaitForWorkElsewhereEndsWithThatWork) {
    // A link's delivery waits inside the tick, whose own scope is outstanding all along
    Wsts::Activity& activity = Wsts::Activity::get();
    Wsts::Activity::Scope tick;
    activity.begin();
    std::thread worker([&activity]() {
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
        activity.end();
    });
    const auto started = std::chrono::steady_clock::now();
    EXPECT_TRUE(activity.waitQuiescent(std::chrono::milliseconds(5000)));
    EXPECT_LT(std::chrono::steady_clock::now() - started, std::chrono::milliseconds(2500)) << "woken, not timed out";
    worker.join();
}

TEST_F(CoreTest, RecordsAreWrittenOutOnlyForATapThatWantsThem) {
    int asked = 0;
    int taken = 0;
    bool wanted = false;
    Control::get().setRecordTap([&taken](const JsonObj&) { taken++; }, [&]() { asked++; return wanted; });
    (void)Bus::get().byteStreamSend("uart", {1, 2, 3});
    EXPECT_EQ(asked, 1);
    EXPECT_EQ(taken, 0);
    wanted = true;
    (void)Bus::get().byteStreamSend("uart", {1, 2, 3});
    EXPECT_EQ(taken, 1);
    Control::get().setRecordTap(nullptr);
}

TEST_F(CoreTest, WorkOfTheSimulationTakesTheTurnAndStartUpHoldsTheTasks) {
    Wsts::Activity& activity = Wsts::Activity::get();
    activity.setExclusive(true);
    activity.holdTasks(true);
    {
        Wsts::Activity::Scope scope;  // a tick, a delivery: not held by start-up
        EXPECT_TRUE(activity.hasTurn());
        Wsts::Activity::Scope nested;
        EXPECT_TRUE(activity.hasTurn());
    }
    EXPECT_FALSE(activity.hasTurn());
    std::atomic<int> ran{0};
    std::thread starting([&]() {
        ASSERT_TRUE(activity.enter(Wsts::Activity::TASK_START_RANK + 1));
        ran.store(1);
        // A task that ends inside its routine never gives the turn up itself
        activity.abandon();
    });
    std::this_thread::sleep_for(std::chrono::milliseconds(30));
    EXPECT_EQ(ran.load(), 0) << "tasks wait for start-up to be over";
    activity.holdTasks(false);
    starting.join();
    EXPECT_EQ(ran.load(), 1);
    ASSERT_TRUE(activity.enter());
    activity.leave();
    // Leaving stepped time lets everyone go
    ASSERT_TRUE(activity.enter());
    std::thread waiting([&]() { EXPECT_FALSE(activity.enter()); });
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
    activity.setExclusive(false);
    waiting.join();
    activity.leave();
}

TEST_F(CoreTest, TasksBeginInTheOrderTheyWereStartedHoweverLateTheirThreadsCome) {
    Wsts::Activity& activity = Wsts::Activity::get();
    activity.setExclusive(true);
    const std::uint64_t first = Wsts::Activity::TASK_START_RANK;
    const std::uint64_t atQueue = Wsts::Activity::TASK_RANK;
    // Os::Task::start() of two tasks: known at once, on the thread that starts them
    activity.expectTask(first);
    activity.expectTask(first + 1);
    EXPECT_FALSE(activity.tasksSettled());
    std::mutex orderMutex;
    std::vector<std::uint64_t> order;
    auto task = [&](std::uint64_t rank, int lateMs) {
        std::this_thread::sleep_for(std::chrono::milliseconds(lateMs));  // the host runs the thread when it will
        ASSERT_TRUE(activity.enter(rank));
        {
            std::lock_guard<std::mutex> lock(orderMutex);
            order.push_back(rank);
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(2));
        activity.abandon();
    };
    std::thread second(task, first + 1, 0);
    std::thread queued([&]() {
        // A task at its queue with a message comes after every task that has not begun
        const Wsts::Activity::Ready hasMessage = []() { return true; };
        ASSERT_TRUE(activity.awaitTurn(atQueue, hasMessage));
        {
            std::lock_guard<std::mutex> lock(orderMutex);
            order.push_back(atQueue);
        }
        activity.leave();
    });
    std::this_thread::sleep_for(std::chrono::milliseconds(40));
    EXPECT_TRUE(order.empty()) << "the task started first has not come yet";
    std::thread late(task, first, 0);
    late.join();
    second.join();
    queued.join();
    EXPECT_EQ(order, (std::vector<std::uint64_t>{first, first + 1, atQueue}));
    EXPECT_TRUE(activity.tasksSettled());
    // A task whose thread could not be started holds no one up
    activity.expectTask(first + 2);
    std::thread third(task, first + 3, 0);
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
    EXPECT_EQ(order.size(), 3u);
    activity.unexpectTask(first + 2);
    third.join();
    EXPECT_EQ(order.back(), first + 3);
    // In real time an expectation is taken back by the thread when it comes, and nothing waits
    activity.setExclusive(false);
    activity.expectTask(first + 4);
    EXPECT_FALSE(activity.enter(first + 4));
    activity.setExclusive(true);
    EXPECT_TRUE(activity.tasksSettled());
    activity.setExclusive(false);
}

TEST_F(CoreTest, TheFirstSteppedTickWaitsForStartUpToSettle) {
    Control& control = Control::get();
    Wsts::Activity& activity = Wsts::Activity::get();
    control.setStepped(true);
    activity.holdTasks(true);  // what the runtime does in stepped time
    // Start-up started a task, and left a message for another one on its queue
    activity.expectTask(Wsts::Activity::TASK_START_RANK);
    activity.begin();
    std::atomic<bool> begun{false};
    Ticker ticker(1000);
    std::thread task([&]() {
        std::this_thread::sleep_for(std::chrono::milliseconds(30));  // a thread the host runs late
        ASSERT_TRUE(activity.enter(Wsts::Activity::TASK_START_RANK));
        begun.store(true);
        activity.abandon();  // at its queue
    });
    std::this_thread::sleep_for(std::chrono::milliseconds(80));
    EXPECT_TRUE(begun.load()) << "the first tick asked for lets the tasks go";
    EXPECT_EQ(control.tick(), 0u) << "the message left by start-up is not handled yet";
    activity.end();
    ASSERT_TRUE(eventually([&control]() { return control.tick() >= 3; }));
    EXPECT_EQ(control.status().busyTicks, 0u) << "start-up work is not the first tick's";
    task.join();
    control.setStepped(false);
}

TEST_F(CoreTest, SteppedTimeTellsListenersAtFixedPointsOnly) {
    Control& control = Control::get();
    ASSERT_TRUE(run(R"({"op": "pause"})"));
    ASSERT_TRUE(run(R"({"op": "set_stepped", "stepped": true})"));
    std::mutex callsMutex;
    std::vector<std::pair<std::uint64_t, bool>> calls;
    control.addTickListener([&](std::uint64_t tick, bool paused) {
        std::lock_guard<std::mutex> lock(callsMutex);
        calls.emplace_back(tick, paused);
    });
    Ticker ticker(1000);
    std::this_thread::sleep_for(std::chrono::milliseconds(100));  // a hundred tick periods, paused
    {
        std::lock_guard<std::mutex> lock(callsMutex);
        EXPECT_EQ(calls, (std::vector<std::pair<std::uint64_t, bool>>{{0, true}})) << "once, when start-up has settled";
        calls.clear();
    }
    ASSERT_TRUE(run(R"({"op": "step", "ticks": 2})"));
    ASSERT_TRUE(eventually([&control]() { return control.tick() == 2 && control.paused(); }));
    std::this_thread::sleep_for(std::chrono::milliseconds(50));
    std::lock_guard<std::mutex> lock(callsMutex);
    EXPECT_EQ(calls, (std::vector<std::pair<std::uint64_t, bool>>{{1, false}, {2, false}, {2, true}}))
        << "every tick, and the one that leaves it paused once more";
    control.setStepped(false);
}

TEST_F(CoreTest, WhatIsDoneWhilePausedIsFinishedBeforeTheNextTick) {
    Control& control = Control::get();
    ASSERT_TRUE(run(R"({"op": "pause"})"));
    ASSERT_TRUE(run(R"({"op": "set_stepped", "stepped": true})"));
    // Wsts.SimControl: told now and then while paused, it handles that on a thread of its own
    std::atomic<int> told{0};
    std::atomic<bool> handling{false};
    control.addTickListener([&](std::uint64_t, bool paused) {
        if (paused && !handling.exchange(true)) {
            told++;
            Wsts::Activity::get().begin();
        }
    });
    Ticker ticker(1000);
    ASSERT_TRUE(eventually([&told]() { return told.load() > 0; }));
    ASSERT_TRUE(run(R"({"op": "step", "ticks": 1})"));
    std::this_thread::sleep_for(std::chrono::milliseconds(40));
    EXPECT_EQ(control.tick(), 0u) << "the handler of the last notification is still running";
    Wsts::Activity::get().end();
    ASSERT_TRUE(eventually([&control]() { return control.tick() == 1 && control.paused(); }));
    EXPECT_EQ(control.status().busyTicks, 0u);
    EXPECT_EQ(told.load(), 1);
    control.setStepped(false);
}

TEST_F(CoreTest, FlightSoftwareIsGivenSimulatedTimeInSteppedTime) {
    Control& control = Control::get();
    std::uint32_t seconds = 0;
    std::uint32_t microseconds = 0;
    control.flightTime(seconds, microseconds);
    EXPECT_GT(seconds, 1700000000u) << "real time: the host's clock";
    control.setTickPeriod(50000000);  // 20 Hz
    control.setStepped(true);
    control.flightTime(seconds, microseconds);
    EXPECT_EQ(seconds, 946684800u) << "2000-01-01T00:00:00Z unless an epoch is set";
    EXPECT_EQ(microseconds, 0u);
    for (int i = 0; i < 25; i++) {
        control.onTick();
    }
    control.flightTime(seconds, microseconds);
    EXPECT_EQ(seconds, 946684801u);
    EXPECT_EQ(microseconds, 250000u);
    control.setEpoch(1893456000);  // 2030-01-01
    EXPECT_EQ(control.simTimeNs(), 1893456001250000000ull);
    control.setStepped(false);
}

TEST_F(CoreTest, FlightSoftwareSetsItsOwnWallClockNeverTheHosts) {
    Control& control = Control::get();
    const std::uint64_t host = Control::hostRealtimeNs();
    EXPECT_GT(host, 1700000000ull * 1000000000ull) << "the host's clock, read by the system call";
    // Real time: a day ahead of the host, whatever the host's clock does meanwhile
    const std::uint64_t day = 86400ull * 1000000000ull;
    control.setFlightTimeNs(host + day);
    EXPECT_NEAR(static_cast<double>(control.clockOffsetNs()), static_cast<double>(day), 1e8);
    EXPECT_NEAR(static_cast<double>(control.flightTimeNs() - Control::hostRealtimeNs()), static_cast<double>(day), 1e8);
    EXPECT_LT(Control::hostRealtimeNs() - host, 1000000000ull) << "the host's clock did not move";
    // An absolute time-out of flight software's clock is the same instant of the host's
    const std::uint64_t at = control.flightTimeNs() + 5;
    EXPECT_EQ(control.hostDeadlineNs(at), at - static_cast<std::uint64_t>(control.clockOffsetNs()));
    std::uint32_t seconds = 0;
    std::uint32_t microseconds = 0;
    control.flightTime(seconds, microseconds);
    EXPECT_NEAR(static_cast<double>(seconds), static_cast<double>((host + day) / 1000000000ull), 2.0);
    EXPECT_EQ(control.status().clockOffsetNs, control.clockOffsetNs());
    // Stepped time: simulated time, moved by the same offset; a jump back is a jump back
    control.reset();
    control.setTickPeriod(50000000);
    control.setStepped(true);
    control.setFlightTimeNs(946684800ull * 1000000000ull - 3600ull * 1000000000ull);
    EXPECT_EQ(control.clockOffsetNs(), -3600ll * 1000000000ll);
    control.flightTime(seconds, microseconds);
    EXPECT_EQ(seconds, 946684800u - 3600u);
    control.shiftFlightTime(1500000000);
    control.onTick();
    EXPECT_EQ(control.flightTimeNs(), (946684800ull - 3600ull + 1ull) * 1000000000ull + 550000000ull);
    EXPECT_EQ(control.simTimeNs(), 946684800ull * 1000000000ull + 50000000ull) << "simulated time is not moved";
    EXPECT_EQ(control.elapsedNs(), 50000000ull);
    // A time-out of 2 s from now on flight software's clock is 2 s from now on the host's
    const std::uint64_t deadline = control.hostDeadlineNs(control.flightTimeNs() + 2000000000ull);
    EXPECT_NEAR(static_cast<double>(deadline - Control::hostRealtimeNs()), 2e9, 1e8);
    EXPECT_NEAR(static_cast<double>(Control::hostRealtimeNs()), static_cast<double>(host), 5e9);
    control.reset();
    EXPECT_EQ(control.clockOffsetNs(), 0);
}

TEST_F(CoreTest, StepRunsForSomeTicksAndPauses) {
    Control& control = Control::get();
    // A tick source takes a tick only while the simulation is not paused
    auto ticks = [&control](int tries) {
        int taken = 0;
        for (int i = 0; i < tries; i++) {
            if (!control.paused()) {
                control.onTick();
                taken++;
            }
        }
        return taken;
    };
    EXPECT_EQ(ticks(2), 2);
    ASSERT_TRUE(run(R"({"op": "pause"})"));
    ASSERT_TRUE(run(R"({"op": "step", "ticks": 3})"));
    EXPECT_FALSE(control.paused());
    EXPECT_EQ(control.status().stepping, 3u);
    EXPECT_EQ(ticks(10), 3) << "three ticks, then paused";
    EXPECT_TRUE(control.paused());
    EXPECT_EQ(control.status().tick, 5u);
    EXPECT_EQ(control.status().stepping, 0u);
    EXPECT_EQ(control.status().toJson().num("stepping", -1), 0);

    // One tick by default; a resume ends a step that is under way, and so does a pause
    ASSERT_TRUE(run(R"({"op": "step"})"));
    EXPECT_EQ(ticks(10), 1);
    ASSERT_TRUE(run(R"({"op": "step", "ticks": 5})"));
    EXPECT_EQ(ticks(2), 2);
    ASSERT_TRUE(run(R"({"op": "resume"})"));
    EXPECT_EQ(ticks(10), 10) << "no pause after the remaining three";
    ASSERT_TRUE(run(R"({"op": "step", "ticks": 5})"));
    ASSERT_TRUE(run(R"({"op": "pause"})"));
    ASSERT_TRUE(run(R"({"op": "resume"})"));
    EXPECT_EQ(ticks(10), 10);

    std::string error;
    EXPECT_FALSE(control.execLine(R"({"op": "step", "ticks": 0})", error));
    EXPECT_NE(error.find("ticks must be"), std::string::npos);
}

TEST_F(CoreTest, PauseRateAndModels) {
    Wsts::ScriptedByteStream sensor;
    ASSERT_TRUE(sensor.set("endpoint", "uart"));
    Control::get().addModel("sensor", &sensor);
    ASSERT_TRUE(run(R"({"op": "model_set", "model": "sensor", "key": "text", "value": "hi"})"));
    ASSERT_TRUE(run(R"({"op": "model_set", "model": "sensor", "key": "period", "value": "2"})"));
    for (int i = 0; i < 4; i++) {
        Control::get().onTick();
    }
    EXPECT_EQ(received.size(), 2u);

    ASSERT_TRUE(run(R"({"op": "pause"})"));
    EXPECT_TRUE(Control::get().paused());
    ASSERT_TRUE(run(R"({"op": "resume"})"));
    ASSERT_TRUE(run(R"({"op": "set_rate", "rate": 2.5})"));
    EXPECT_DOUBLE_EQ(Control::get().rate(), 2.5);
    ASSERT_TRUE(run(R"({"op": "i2c_reg_set", "endpoint": "i2c", "addr": 0x68, "reg": 5, "value": 9})"));
    EXPECT_EQ(imu.peekRegister(5), 9);
}

// ----------------------------------------------------------------------
// Scenarios and recording
// ----------------------------------------------------------------------

TEST_F(CoreTest, ScenarioRunsStepsAtTheirTicks) {
    const std::string path = tempFile("scenario.jsonl");
    {
        std::ofstream file(path);
        file << "# comment\n\n"
             << R"({"tick": 1, "op": "inject_bytes", "endpoint": "uart", "text": "one"})" << "\n"
             << R"({"tick": 3, "op": "gpio_force", "endpoint": "pin", "level": true})" << "\n";
    }
    ASSERT_TRUE(run(R"({"op": "scenario_load", "path": ")" + path + R"("})"));
    EXPECT_EQ(Control::get().status().scenarioSteps, 2u);
    ASSERT_TRUE(run(R"({"op": "scenario_start"})"));
    Control::get().onTick();
    EXPECT_EQ(received.size(), 1u);
    Control::get().onTick();
    EXPECT_TRUE(edges.empty());
    Control::get().onTick();
    EXPECT_EQ(edges, (std::vector<bool>{true}));
    EXPECT_EQ(Control::get().status().scenarioState, Wsts::ScenarioState::COMPLETED);
    std::remove(path.c_str());
}

TEST_F(CoreTest, ScenarioLoadReportsBadFiles) {
    std::string error;
    EXPECT_FALSE(run(R"({"op": "scenario_load", "path": "/no/such/file"})", &error));
    EXPECT_FALSE(run(R"({"op": "scenario_start"})", &error));
    const std::string path = tempFile("bad.jsonl");
    {
        std::ofstream file(path);
        file << "{\"tick\": 1}\n";
    }
    EXPECT_FALSE(run(R"({"op": "scenario_load", "path": ")" + path + R"("})", &error));
    EXPECT_NE(error.find(":1:"), std::string::npos) << error;
    std::remove(path.c_str());
}

TEST_F(CoreTest, RecordingReplaysAsStimulusAndAsResponses) {
    const std::string path = tempFile("recording.jsonl");
    ASSERT_TRUE(imu.set("0", "0x11"));
    ASSERT_TRUE(run(R"({"op": "record_start", "path": ")" + path + R"("})"));
    std::uint8_t value = 0;
    Control::get().onTick();
    EXPECT_EQ(readRegister(0, value), 0);
    Control::get().onTick();
    ASSERT_TRUE(run(R"({"op": "inject_bytes", "endpoint": "uart", "text": "stim"})"));
    Control::get().onTick();
    EXPECT_EQ(readRegister(0, value), 0);
    ASSERT_TRUE(run(R"({"op": "record_stop"})"));
    received.clear();

    // Stimulus replay: the injection happens again, at the tick it took effect in. It came
    // after the second tick, so it is recorded at the third, the first that began after it
    ASSERT_TRUE(run(R"({"op": "scenario_load", "path": ")" + path + R"(", "mode": "stimulus"})"));
    EXPECT_EQ(Control::get().status().scenarioSteps, 1u);
    ASSERT_TRUE(run(R"({"op": "scenario_start"})"));
    Control::get().onTick();
    Control::get().onTick();
    EXPECT_TRUE(received.empty()) << "not earlier than it happened";
    Control::get().onTick();
    ASSERT_EQ(received.size(), 1u);
    EXPECT_EQ(received[0], text("stim"));

    // Response replay: flight software sees the recorded register value, not the live model
    ASSERT_TRUE(imu.set("0", "0x99"));
    ASSERT_TRUE(run(R"({"op": "scenario_load", "path": ")" + path + R"(", "mode": "responses"})"));
    ASSERT_TRUE(run(R"({"op": "scenario_start"})"));
    EXPECT_TRUE(Bus::get().replay());
    EXPECT_EQ(readRegister(0, value), 0);
    EXPECT_EQ(value, 0x11);
    EXPECT_EQ(readRegister(0, value), 0);
    EXPECT_EQ(value, 0x11);
    EXPECT_NE(readRegister(0, value), 0) << "the recording holds two responses";
    ASSERT_TRUE(run(R"({"op": "scenario_stop"})"));
    EXPECT_FALSE(Bus::get().replay());
    EXPECT_EQ(readRegister(0, value), 0);
    EXPECT_EQ(value, 0x99);
    std::remove(path.c_str());
}

// Two devices on one I2C bus are polled at different rates, so a replay that starts at
// another point of the schedule interleaves them differently: each address is served its
// own responses
TEST_F(CoreTest, ReplayedResponsesAreKeptApartByI2cAddress) {
    Wsts::RegisterMapI2c power;
    Bus::get().attachI2c("i2c", 0x40, &power);
    ASSERT_TRUE(imu.set("0", "0x11"));
    ASSERT_TRUE(power.set("0", "0x22"));
    auto read = [](std::uint32_t addr) {
        Bytes data(1, 0);
        EXPECT_EQ(Bus::get().i2cTransact("i2c", addr, Bytes{0}, data), 0);
        return data[0];
    };
    const std::string path = tempFile("two-devices.jsonl");
    ASSERT_TRUE(run(R"({"op": "record_start", "path": ")" + path + R"("})"));
    read(0x68);
    read(0x68);
    read(0x40);
    ASSERT_TRUE(run(R"({"op": "record_stop"})"));

    ASSERT_TRUE(imu.set("0", "0x99"));
    ASSERT_TRUE(power.set("0", "0x88"));
    ASSERT_TRUE(run(R"({"op": "scenario_load", "path": ")" + path + R"(", "mode": "responses"})"));
    ASSERT_TRUE(run(R"({"op": "scenario_start"})"));
    EXPECT_EQ(read(0x40), 0x22);
    EXPECT_EQ(read(0x68), 0x11);
    EXPECT_EQ(read(0x68), 0x11);
    ASSERT_TRUE(run(R"({"op": "scenario_stop"})"));
    EXPECT_EQ(read(0x40), 0x88);
    std::remove(path.c_str());
}


// ----------------------------------------------------------------------
// Registers
// ----------------------------------------------------------------------

TEST(Json, UnsignedSixtyFourBitValues) {
    JsonObj obj;
    obj.setHex("offset", 0xFFFFFFFF00000010ull);
    EXPECT_EQ(obj.dump(), R"({"offset":"0xffffffff00000010"})");
    JsonObj parsed;
    std::string error;
    ASSERT_TRUE(parsed.parse(R"({"offset": "0xffffffff00000010", "small": 16, "neg": -1})", error)) << error;
    EXPECT_EQ(parsed.unum("offset"), 0xFFFFFFFF00000010ull);
    EXPECT_EQ(parsed.unum("small"), 16u);
    EXPECT_EQ(parsed.unum("neg", 7), 7u);
    EXPECT_EQ(parsed.unum("missing", 3), 3u);
}

class RegisterTest : public ::testing::Test {
  protected:
    void SetUp() override {
        Control::get().reset();
        Wsts::Dma::reset();
        ASSERT_TRUE(block.set("endpoint", "fpga"));
        Bus::get().attachRegister("fpga", &block);
        Bus::get().bindRegister("fpga", [this](std::uint32_t number) {
            std::lock_guard<std::mutex> lock(mutex);
            interrupts.push_back(number);
            interruptThread = std::this_thread::get_id();
        });
    }
    void TearDown() override { Control::get().reset(); }

    std::uint32_t read32(std::uint64_t offset, int* status = nullptr) {
        std::uint64_t value = 0;
        const int result = Bus::get().registerRead("fpga", offset, 4, value);
        if (status != nullptr) {
            *status = result;
        }
        return static_cast<std::uint32_t>(value);
    }
    int write32(std::uint64_t offset, std::uint32_t value) { return Bus::get().registerWrite("fpga", offset, 4, value); }
    std::size_t interruptCount() {
        std::lock_guard<std::mutex> lock(mutex);
        return interrupts.size();
    }

    Wsts::RegisterFile block;
    std::mutex mutex;
    std::vector<std::uint32_t> interrupts;
    std::thread::id interruptThread;
};

TEST_F(RegisterTest, ReadAndWriteThroughTheBus) {
    ASSERT_TRUE(block.set("reg.0x00", "0xC0DE0001"));
    ASSERT_TRUE(block.set("reg.0x10", "5"));
    int status = -1;
    EXPECT_EQ(read32(0x00, &status), 0xC0DE0001u);
    EXPECT_EQ(status, 0);
    EXPECT_EQ(write32(0x10, 0x12345678), 0);
    EXPECT_EQ(read32(0x10), 0x12345678u);
    EXPECT_EQ(block.peek(0x10), 0x12345678u);

    // An undefined offset fails, and flight reads all ones
    EXPECT_EQ(read32(0x40, &status), 0xFFFFFFFFu);
    EXPECT_EQ(status, Wsts::RegisterStatus::NO_DEVICE);
    EXPECT_EQ(write32(0x40, 1), Wsts::RegisterStatus::NO_DEVICE);
    // ... unless the block is plain memory
    ASSERT_TRUE(block.set("strict", "0"));
    EXPECT_EQ(write32(0x40, 7), 0);
    EXPECT_EQ(read32(0x40, &status), 7u);
    EXPECT_EQ(status, 0);

    const Wsts::BusCounters counters = Bus::get().counters();
    EXPECT_EQ(counters.transactions, 7u);
    EXPECT_EQ(counters.bytes, 28u);
    EXPECT_EQ(counters.errors, 2u);
}

TEST_F(RegisterTest, RegisterSemantics) {
    // Write mask: only the low byte is writable
    block.define(0x04, 0xAB00, 0x000000FF);
    EXPECT_EQ(write32(0x04, 0xFFFFFF12), 0);
    EXPECT_EQ(read32(0x04), 0xAB12u);
    // Write 1 to clear
    block.define(0x08, 0x0F, 0xFFFFFFFF, Wsts::RegisterFile::WRITE_1_TO_CLEAR);
    EXPECT_EQ(write32(0x08, 0x05), 0);
    EXPECT_EQ(read32(0x08), 0x0Au);
    // Read clears
    ASSERT_TRUE(block.set("reg.0x0C", "0x30"));
    ASSERT_TRUE(block.set("rc.0x0C", "1"));
    EXPECT_EQ(read32(0x0C), 0x30u);
    EXPECT_EQ(read32(0x0C), 0u);
    // Reset values
    ASSERT_TRUE(block.set("reset", "1"));
    EXPECT_EQ(block.peek(0x04), 0xAB00u);
    EXPECT_EQ(block.peek(0x08), 0x0Fu);
    EXPECT_EQ(block.peek(0x0C), 0x30u);
    // Hooks run after the access, and may use the model
    std::vector<std::pair<std::uint64_t, std::uint32_t>> seen;
    block.onWrite(0x04, [&](std::uint64_t offset, std::uint32_t value) {
        seen.emplace_back(offset, value);
        block.setBits(0x08, 0x100);
    });
    block.onRead(0x08, [&](std::uint64_t offset, std::uint32_t value) { seen.emplace_back(offset, value); });
    EXPECT_EQ(write32(0x04, 0x34), 0);
    EXPECT_EQ(read32(0x08), 0x10Fu);
    ASSERT_EQ(seen.size(), 2u);
    EXPECT_EQ(seen[0], (std::pair<std::uint64_t, std::uint32_t>(0x04, 0xAB34)));
    EXPECT_EQ(seen[1], (std::pair<std::uint64_t, std::uint32_t>(0x08, 0x10F)));
    // Bad parameters
    EXPECT_FALSE(block.set("reg.0x02", "1")) << "offsets are multiples of 4";
    EXPECT_FALSE(block.set("reg.0x10", "0x100000000"));
    EXPECT_FALSE(block.set("bogus.0x10", "1"));
    EXPECT_FALSE(block.set("reg.0x10", "x"));
}

TEST_F(RegisterTest, SixtyFourBitAccessIsTwoRegisters) {
    block.define(0x20, 0);
    block.define(0x24, 0);
    EXPECT_EQ(Bus::get().registerWrite("fpga", 0x20, 8, 0x1122334455667788ull), 0);
    EXPECT_EQ(block.peek(0x20), 0x55667788u);
    EXPECT_EQ(block.peek(0x24), 0x11223344u);
    std::uint64_t value = 0;
    EXPECT_EQ(Bus::get().registerRead("fpga", 0x20, 8, value), 0);
    EXPECT_EQ(value, 0x1122334455667788ull);
    // The high half is not defined here: the access fails as a whole
    block.define(0x30, 1);
    EXPECT_EQ(Bus::get().registerRead("fpga", 0x30, 8, value), Wsts::RegisterStatus::NO_DEVICE);
    EXPECT_EQ(value, ~0ull);
    // Only 4 and 8 bytes exist
    EXPECT_EQ(Bus::get().registerRead("fpga", 0x20, 2, value), Wsts::RegisterStatus::WIDTH_ERR);
    EXPECT_EQ(Bus::get().registerWrite("fpga", 0x20, 1, 0), Wsts::RegisterStatus::WIDTH_ERR);
    EXPECT_EQ(block.peek(0x20), 0x55667788u);
}

//! A device with 32-bit accesses only
class NarrowBlock : public Wsts::RegisterDevice {
  public:
    int read(std::uint64_t, unsigned width, std::uint64_t& value) override {
        value = 0x77;
        return (width == 4) ? 0 : static_cast<int>(Wsts::RegisterStatus::WIDTH_ERR);
    }
    int write(std::uint64_t, unsigned width, std::uint64_t) override {
        return (width == 4) ? 0 : static_cast<int>(Wsts::RegisterStatus::WIDTH_ERR);
    }
};

TEST_F(RegisterTest, AttachingTwiceReplacesAndAnUnattachedEndpointReadsAllOnes) {
    ASSERT_TRUE(block.set("reg.0", "1"));
    NarrowBlock second;
    EXPECT_EQ(Bus::get().attachRegister("fpga", &second), &block);
    EXPECT_EQ(read32(0), 0x77u) << "one block per endpoint: the last one attached answers";
    // The second block leaves and gives the endpoint back; that only works while it is the one there
    Bus::get().replaceRegister("fpga", &second, &block);
    EXPECT_EQ(read32(0), 1u);
    Bus::get().replaceRegister("fpga", &second, nullptr);
    EXPECT_EQ(read32(0), 1u);
    EXPECT_EQ(Bus::get().attachRegister("fpga", &second), &block);
    std::uint64_t wide = 0;
    EXPECT_EQ(Bus::get().registerRead("fpga", 0, 8, wide), Wsts::RegisterStatus::WIDTH_ERR);
    EXPECT_EQ(wide, ~0ull);
    EXPECT_FALSE(Bus::get().registerPoke("fpga", 0, 1)) << "this device has no poke";

    std::uint64_t value = 0;
    EXPECT_EQ(Bus::get().registerRead("nothing", 0x10, 4, value), Wsts::RegisterStatus::NO_DEVICE);
    EXPECT_EQ(value, 0xFFFFFFFFull);
    EXPECT_EQ(Bus::get().registerWrite("nothing", 0x10, 4, 1), Wsts::RegisterStatus::NO_DEVICE);
    Bus::get().detach("fpga");
    EXPECT_EQ(read32(0), 0xFFFFFFFFu);
    // An interrupt nobody is bound to is recorded and goes nowhere
    Bus::get().registerInterrupt("nothing", 1);
    EXPECT_EQ(Bus::get().counters().errors, 4u);
    EXPECT_EQ(Bus::get().counters().transactions, 8u);
}

TEST_F(RegisterTest, FaultsOnReadsAndWrites) {
    ASSERT_TRUE(block.set("reg.0x10", "0x000000F0"));
    int status = 0;

    // ERROR: status to the surrogate, the register is not reached, flight reads all ones
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "fpga", "kind": "error", "arg": 9, "count": 2})"));
    EXPECT_EQ(read32(0x10, &status), 0xFFFFFFFFu);
    EXPECT_EQ(status, 9);
    EXPECT_EQ(write32(0x10, 1), 9);
    EXPECT_EQ(block.peek(0x10), 0xF0u);
    EXPECT_EQ(read32(0x10, &status), 0xF0u) << "the fault was bounded to two accesses";

    // DROP: a read fails; a write is lost and flight cannot tell
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "fpga", "kind": "drop"})"));
    EXPECT_EQ(read32(0x10, &status), 0xFFFFFFFFu);
    EXPECT_EQ(status, Wsts::RegisterStatus::READ_ERR);
    EXPECT_EQ(write32(0x10, 0x55), 0);
    EXPECT_EQ(block.peek(0x10), 0xF0u);
    ASSERT_TRUE(run(R"({"op": "fault_clear", "endpoint": "fpga"})"));

    // STUCK: reads return arg, writes are ignored
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "fpga", "kind": "stuck", "arg": "0xDEADBEEF"})"));
    EXPECT_EQ(read32(0x10, &status), 0xDEADBEEFu);
    EXPECT_EQ(status, 0);
    EXPECT_EQ(write32(0x10, 0x55), 0);
    EXPECT_EQ(block.peek(0x10), 0xF0u);
    ASSERT_TRUE(run(R"({"op": "fault_clear", "endpoint": "fpga"})"));

    // CORRUPT: all 32 bits of arg, in the direction of the fault
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "fpga", "kind": "corrupt", "arg": "0x80000001", "dir": "to_flight"})"));
    EXPECT_EQ(read32(0x10), 0x800000F1u);
    EXPECT_EQ(write32(0x10, 0x0F), 0);
    EXPECT_EQ(block.peek(0x10), 0x0Fu) << "a to_flight fault leaves writes alone";
    ASSERT_TRUE(run(R"({"op": "fault_clear"})"));
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "fpga", "kind": "corrupt", "arg": "0xFF00", "dir": "to_device"})"));
    EXPECT_EQ(write32(0x10, 0x0F), 0);
    EXPECT_EQ(block.peek(0x10), 0xFF0Fu);
    EXPECT_EQ(read32(0x10), 0xFF0Fu) << "a to_device fault leaves reads alone";
    ASSERT_TRUE(run(R"({"op": "fault_clear"})"));

    // DELAY holds the access
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "fpga", "kind": "delay", "arg": 40, "count": 1})"));
    const auto before = std::chrono::steady_clock::now();
    EXPECT_EQ(read32(0x10), 0xFF0Fu);
    EXPECT_GE(std::chrono::steady_clock::now() - before, std::chrono::milliseconds(40));

    const Wsts::BusCounters counters = Bus::get().counters();
    EXPECT_EQ(counters.errors, 3u) << "the two ERROR accesses and the dropped read";
    EXPECT_EQ(counters.faultHits, 9u);
}

TEST_F(RegisterTest, InterruptReachesTheHandlerOnTheThreadThatRaisedIt) {
    ASSERT_TRUE(block.set("irq.number", "3"));
    ASSERT_TRUE(block.set("irq.period", "2"));
    ASSERT_TRUE(block.set("irq.status", "0x08"));
    ASSERT_TRUE(block.set("irq.bits", "0x4"));
    ASSERT_TRUE(block.set("w1c.0x08", "1"));
    Control::get().addModel("fpga", &block);

    std::thread::id tickThread;
    std::thread ticker([&]() {
        tickThread = std::this_thread::get_id();
        for (int i = 0; i < 4; i++) {
            Control::get().onTick();
        }
    });
    ticker.join();
    ASSERT_EQ(interruptCount(), 2u) << "every second tick";
    EXPECT_EQ(interrupts[0], 3u);
    EXPECT_EQ(interruptThread, tickThread);
    EXPECT_NE(interruptThread, std::this_thread::get_id()) << "not the thread that reads the registers";
    // What a flight handler does next, on its own thread: read the status and clear it
    EXPECT_EQ(read32(0x08), 0x4u);
    EXPECT_EQ(write32(0x08, 0x4), 0);
    EXPECT_EQ(read32(0x08), 0u);

    // The action, as a bridge client, a scenario or the IRQ_RAISE command would send it
    ASSERT_TRUE(run(R"({"op": "irq_raise", "endpoint": "fpga", "number": 7})"));
    ASSERT_EQ(interruptCount(), 3u);
    EXPECT_EQ(interrupts[2], 7u);
    std::string error;
    EXPECT_FALSE(run(R"({"op": "irq_raise", "endpoint": "nowhere", "number": 7})", &error));
    EXPECT_NE(error.find("unknown endpoint"), std::string::npos);
}

TEST_F(RegisterTest, InterruptFaultsHaveATargetOfTheirOwn) {
    ASSERT_TRUE(block.set("reg.0x10", "1"));
    // Faults on the endpoint act on register traffic, not on interrupts
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "fpga", "kind": "drop"})"));
    block.raise(1);
    EXPECT_EQ(interruptCount(), 1u);
    ASSERT_TRUE(run(R"({"op": "fault_clear"})"));

    // A lost interrupt, once
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "fpga:irq", "kind": "drop", "count": 1})"));
    block.raise(2);
    EXPECT_EQ(interruptCount(), 1u);
    EXPECT_EQ(read32(0x10), 1u) << "reads are not affected";
    block.raise(2);
    EXPECT_EQ(interruptCount(), 2u);

    // A duplicated one
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "fpga:irq", "kind": "duplicate", "count": 1})"));
    block.raise(5);
    ASSERT_EQ(interruptCount(), 4u);
    EXPECT_EQ(interrupts[2], 5u);
    EXPECT_EQ(interrupts[3], 5u);

    std::string error;
    EXPECT_FALSE(run(R"({"op": "fault_set", "endpoint": "nowhere:irq", "kind": "drop"})", &error));
    EXPECT_NE(error.find("unknown endpoint"), std::string::npos);
}

TEST_F(RegisterTest, RegSetActionPokesTheModel) {
    block.define(0x10, 0, 0x0000000F);
    ASSERT_TRUE(run(R"({"op": "reg_set", "endpoint": "fpga", "offset": "0x10", "value": "0xCAFE"})"));
    EXPECT_EQ(read32(0x10), 0xCAFEu) << "a poke is not subject to the write mask";
    ASSERT_TRUE(run(R"({"op": "reg_set", "endpoint": "fpga", "offset": 20, "value": 3})"));
    EXPECT_EQ(block.peek(20), 3u);
    std::string error;
    EXPECT_FALSE(run(R"({"op": "reg_set", "endpoint": "uart", "offset": 0, "value": 1})", &error));
    EXPECT_NE(error.find("no register block"), std::string::npos);
    EXPECT_FALSE(run(R"({"op": "reg_set", "endpoint": "fpga", "offset": 2, "value": 1})", &error));
    EXPECT_FALSE(run(R"({"op": "reg_set", "endpoint": "fpga", "value": 1})", &error));
    EXPECT_NE(error.find("offset"), std::string::npos);
}

TEST_F(RegisterTest, RecordingHoldsRegisterTrafficAndReplaysIt) {
    const std::string path = tempFile("registers.jsonl");
    ASSERT_TRUE(block.set("reg.0x10", "0x11"));
    ASSERT_TRUE(block.set("reg.0x14", "0x22"));
    ASSERT_TRUE(run(R"({"op": "record_start", "path": ")" + path + R"("})"));
    Control::get().onTick();
    EXPECT_EQ(read32(0x10), 0x11u);
    EXPECT_EQ(read32(0x10), 0x11u);
    EXPECT_EQ(read32(0x14), 0x22u);
    EXPECT_EQ(write32(0x14, 0x33), 0);
    Control::get().onTick();
    block.raise(4);
    Control::get().onTick();
    ASSERT_TRUE(run(R"({"op": "irq_raise", "endpoint": "fpga", "number": 9})"));
    ASSERT_TRUE(run(R"({"op": "record_stop"})"));

    // The lines, as the recorder writes them
    std::ifstream file(path);
    std::vector<JsonObj> lines;
    std::string line;
    while (std::getline(file, line)) {
        JsonObj obj;
        std::string error;
        ASSERT_TRUE(obj.parse(line, error)) << line;
        lines.push_back(obj);
    }
    ASSERT_EQ(lines.size(), 7u);
    EXPECT_EQ(lines[0].dump(),
              R"({"endpoint":"fpga","offset":"0x10","read":"11000000","rec":"reg_rd","src":"flight","status":0,"tick":1,"width":4})");
    EXPECT_EQ(lines[3].dump(),
              R"({"endpoint":"fpga","offset":"0x14","rec":"reg_wr","src":"flight","status":0,"tick":1,"width":4,"write":"33000000"})");
    EXPECT_EQ(lines[4].dump(), R"({"endpoint":"fpga","number":4,"rec":"reg_irq","src":"model","tick":2})");
    EXPECT_EQ(lines[5].str("rec"), "reg_irq");
    EXPECT_EQ(lines[5].str("src"), "inject");
    EXPECT_EQ(lines[6].str("op"), "irq_raise");
    EXPECT_EQ(lines[6].num("tick"), 4) << "raised after the third tick: it takes effect in the fourth";

    // Stimulus replay: the injected interrupt happens again, the model's own does not
    interrupts.clear();
    ASSERT_TRUE(run(R"({"op": "scenario_load", "path": ")" + path + R"(", "mode": "stimulus"})"));
    EXPECT_EQ(Control::get().status().scenarioSteps, 1u);
    ASSERT_TRUE(run(R"({"op": "scenario_start"})"));
    for (int i = 0; i < 3; i++) {
        Control::get().onTick();
    }
    EXPECT_EQ(interruptCount(), 0u);
    Control::get().onTick();
    ASSERT_EQ(interruptCount(), 1u);
    EXPECT_EQ(interrupts[0], 9u);

    // Response replay: recorded reads per offset, whatever the order; the model is bypassed
    interrupts.clear();
    ASSERT_TRUE(block.set("reg.0x10", "0x99"));
    ASSERT_TRUE(block.set("reg.0x14", "0x88"));
    ASSERT_TRUE(run(R"({"op": "scenario_load", "path": ")" + path + R"(", "mode": "responses"})"));
    ASSERT_TRUE(run(R"({"op": "scenario_start"})"));
    int status = 0;
    EXPECT_EQ(read32(0x14, &status), 0x22u);
    EXPECT_EQ(read32(0x10), 0x11u);
    EXPECT_EQ(write32(0x14, 0x44), 0);
    EXPECT_EQ(block.peek(0x14), 0x88u) << "writes do not reach the model during a replay";
    block.raise(1);
    EXPECT_EQ(interruptCount(), 0u) << "the model's interrupts are replaced by the recording";
    EXPECT_EQ(read32(0x10), 0x11u);
    // The recording has two reads of 0x10 and one of 0x14: after that, reads fail
    EXPECT_EQ(read32(0x10, &status), 0xFFFFFFFFu);
    EXPECT_EQ(status, Wsts::RegisterStatus::OTHER_ERR);
    EXPECT_EQ(read32(0x14, &status), 0xFFFFFFFFu);
    EXPECT_EQ(status, Wsts::RegisterStatus::OTHER_ERR);
    for (int i = 0; i < 4; i++) {  // the injected interrupt is in the fourth tick
        Control::get().onTick();
    }
    ASSERT_EQ(interruptCount(), 2u) << "the model's interrupt from the recording, and the injected one";
    EXPECT_EQ(interrupts[0], 4u);
    EXPECT_EQ(interrupts[1], 9u);
    EXPECT_FALSE(Bus::get().replay()) << "the scenario has completed";
    EXPECT_EQ(read32(0x10), 0x99u);
    std::remove(path.c_str());
}

TEST_F(RegisterTest, SurrogateHelperForwardsAndSerialisesInterrupts) {
    block.define(0x10, 0x10);
    block.define(0x14, 0);
    std::atomic<int> inside{0};
    std::atomic<int> overlaps{0};
    std::atomic<int> delivered{0};
    {
        Wsts::RegisterSurrogate surrogate;
        surrogate.bindRegister("fpga", "", [&](std::uint32_t) {
            if (inside.fetch_add(1) != 0) {
                overlaps++;
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(2));
            inside--;
            delivered++;
        });
        EXPECT_EQ(surrogate.registerRead32(0x10), 0x10u);
        surrogate.registerWrite64(0x10, 0x0000000200000001ull);
        EXPECT_EQ(surrogate.registerRead64(0x10), 0x0000000200000001ull);
        EXPECT_EQ(surrogate.registerRead32(0x80), 0xFFFFFFFFu) << "a failed read is all ones";
        std::uint64_t value = 0;
        EXPECT_EQ(surrogate.registerRead(0x80, 4, value), Wsts::RegisterStatus::NO_DEVICE);
        EXPECT_EQ(surrogate.registerFailures(), 2u);

        // Two sources raise at once: the flight handler is entered one at a time
        std::thread a([&]() { for (int i = 0; i < 10; i++) { block.raise(1); } });
        std::thread b([&]() { for (int i = 0; i < 10; i++) { Bus::get().registerInterrupt("fpga", 2, "inject"); } });
        a.join();
        b.join();
        EXPECT_EQ(delivered.load(), 20);
        EXPECT_EQ(overlaps.load(), 0);
        EXPECT_EQ(surrogate.registerInterrupts(), 20u);
    }
    // The surrogate is gone: an interrupt is not delivered into it
    block.raise(1);
    EXPECT_EQ(delivered.load(), 20);

    Wsts::RegisterSurrogate quiet;
    quiet.bindRegister("fpga", "irq=off", [&](std::uint32_t) { delivered++; });
    block.raise(1);
    EXPECT_EQ(delivered.load(), 20);
}

TEST(Dma, RegionsTranslateBothWays) {
    Wsts::Dma::reset();
    std::vector<std::uint8_t> receive(256), transmit(64);
    ASSERT_TRUE(Wsts::Dma::addRegion(receive.data(), 0x80000000ull, receive.size()));
    ASSERT_TRUE(Wsts::Dma::addRegion(transmit.data(), 0x80001000ull, transmit.size()));
    EXPECT_FALSE(Wsts::Dma::addRegion(receive.data() + 8, 0x90000000ull, 16)) << "overlaps in host memory";
    EXPECT_FALSE(Wsts::Dma::addRegion(&receive, 0x800000F0ull, 32)) << "overlaps in physical memory";

    std::uint64_t physical = 0;
    ASSERT_TRUE(Wsts::Dma::toPhysical(receive.data() + 16, physical));
    EXPECT_EQ(physical, 0x80000010ull);
    ASSERT_TRUE(Wsts::Dma::toPhysical(transmit.data(), physical));
    EXPECT_EQ(physical, 0x80001000ull) << "two buffers have two addresses";
    EXPECT_FALSE(Wsts::Dma::toPhysical(&physical, physical));

    EXPECT_EQ(Wsts::Dma::toVirtual(0x80000010ull, 8), receive.data() + 16);
    EXPECT_EQ(Wsts::Dma::toVirtual(0x800000F8ull, 8), receive.data() + 248);
    EXPECT_EQ(Wsts::Dma::toVirtual(0x800000F8ull, 9), nullptr) << "runs past the end of the region";
    EXPECT_EQ(Wsts::Dma::toVirtual(0x70000000ull), nullptr);
    EXPECT_EQ(Wsts::Dma::toVirtual(0), nullptr);

    // A project's own functions take over
    Wsts::Dma::setTranslator(
        [](const void*, std::uint64_t& out) { out = 0x1234; return true; },
        [](std::uint64_t address, std::size_t) -> void* { return reinterpret_cast<void*>(address + 1); });
    ASSERT_TRUE(Wsts::Dma::toPhysical(nullptr, physical));
    EXPECT_EQ(physical, 0x1234u);
    EXPECT_EQ(Wsts::Dma::toVirtual(0x10), reinterpret_cast<void*>(0x11));
    Wsts::Dma::setTranslator(nullptr, nullptr);
    Wsts::Dma::removeRegion(receive.data());
    EXPECT_EQ(Wsts::Dma::toVirtual(0x80000010ull, 8), nullptr);
    Wsts::Dma::reset();
}

// The model of docs/surrogate-guide.md, "A register block": a time unit that is both the
// source of the flight cycles (through its interrupt) and the source of time. The flight
// driver on top of it is kept as it is.
class TimeUnitModel : public Wsts::RegisterFile {
  public:
    enum : std::uint64_t { REVISION = 0x00, IRQ_STATUS = 0x08, SECONDS = 0x10, SUBSECONDS = 0x14 };
    enum : std::uint32_t { IRQ_CYCLE = 0x1, IRQ_PPS = 0x2, IRQ_NUMBER = 0 };

    explicit TimeUnitModel(std::uint64_t periodNs) : m_periodNs(periodNs) {
        this->define(REVISION, 0x00010002, 0);                                // read only
        this->define(IRQ_STATUS, 0, 0xFFFFFFFF, WRITE_1_TO_CLEAR);
        this->define(SECONDS, 0, 0);
        this->define(SUBSECONDS, 0, 0);
        // This model is the simulation's tick source: no internal ticker is started
        Control::get().registerTickSource();
        Control::get().setTickPeriod(periodNs);
    }
    ~TimeUnitModel() { this->stop(); }

    //! One flight cycle: simulation time first, then the registers, then the interrupt
    void cycle() {
        Control& control = Control::get();
        control.onTick();
        const std::uint64_t now = control.tick() * m_periodNs;
        this->poke(SECONDS, now / 1000000000ull);
        this->poke(SUBSECONDS, now % 1000000000ull);
        const bool pps = (now / 1000000000ull) != ((now - m_periodNs) / 1000000000ull);
        this->setBits(IRQ_STATUS, IRQ_CYCLE | (pps ? static_cast<std::uint32_t>(IRQ_PPS) : 0u));
        this->raise(IRQ_NUMBER);
    }

    void start() {
        m_quit.store(false);
        m_thread = std::thread([this]() {
            Control& control = Control::get();
            auto next = std::chrono::steady_clock::now();
            while (!m_quit.load()) {
                const double rate = std::max(0.001, control.rate());
                next += std::chrono::nanoseconds(static_cast<std::int64_t>(static_cast<double>(m_periodNs) / rate));
                const auto now = std::chrono::steady_clock::now();
                if (next < now) {
                    next = now;  // fell behind: do not burst to catch up
                }
                std::this_thread::sleep_until(next);
                if (control.paused()) {
                    control.onIdle();
                } else if (!m_quit.load()) {
                    this->cycle();
                }
            }
        });
    }
    void stop() {
        m_quit.store(true);
        if (m_thread.joinable()) {
            m_thread.join();
        }
    }

  private:
    std::uint64_t m_periodNs;
    std::atomic<bool> m_quit{false};
    std::thread m_thread;
};

TEST(RegisterTimeUnit, InterruptCyclesFlightAndRegistersFollowSimulatedTime) {
    Control::get().reset();
    TimeUnitModel unit(250000000);  // 4 Hz
    ASSERT_TRUE(unit.set("endpoint", "timeUnit"));
    Bus::get().attachRegister("timeUnit", &unit);
    EXPECT_TRUE(Control::get().hasTickSource());
    EXPECT_EQ(Control::get().tickPeriodNs(), 250000000u);

    // The flight driver's side: the interrupt handler only notes the interrupt; its own
    // thread then reads the status register, clears it, and reads the time
    Wsts::RegisterSurrogate regif;
    std::atomic<int> pending{0};
    regif.bindRegister("timeUnit", "", [&](std::uint32_t) { pending++; });
    EXPECT_EQ(regif.registerRead32(TimeUnitModel::REVISION), 0x00010002u);

    int cycles = 0;
    int pps = 0;
    for (int i = 0; i < 5; i++) {
        unit.cycle();
        ASSERT_EQ(pending.exchange(0), 1);
        const std::uint32_t status = regif.registerRead32(TimeUnitModel::IRQ_STATUS);
        regif.registerWrite32(TimeUnitModel::IRQ_STATUS, status);
        cycles += (status & TimeUnitModel::IRQ_CYCLE) ? 1 : 0;
        pps += (status & TimeUnitModel::IRQ_PPS) ? 1 : 0;
    }
    EXPECT_EQ(cycles, 5);
    EXPECT_EQ(pps, 1) << "one second boundary in five cycles of 250 ms";
    EXPECT_EQ(Control::get().tick(), 5u);
    EXPECT_EQ(regif.registerRead32(TimeUnitModel::SECONDS), 1u);
    EXPECT_EQ(regif.registerRead32(TimeUnitModel::SUBSECONDS), 250000000u);
    EXPECT_EQ(regif.registerRead32(TimeUnitModel::IRQ_STATUS), 0u);
    regif.registerWrite32(TimeUnitModel::SECONDS, 99);
    EXPECT_EQ(regif.registerRead32(TimeUnitModel::SECONDS), 1u) << "read only";

    // On its own thread, pause stops the interrupts and so the flight cycles
    ASSERT_TRUE(run(R"({"op": "set_rate", "rate": 50})"));
    unit.start();
    ASSERT_TRUE(eventually([&]() { return pending.load() >= 3; }));
    ASSERT_TRUE(run(R"({"op": "pause"})"));
    std::this_thread::sleep_for(std::chrono::milliseconds(30));
    const int held = pending.load();
    std::this_thread::sleep_for(std::chrono::milliseconds(50));
    EXPECT_EQ(pending.load(), held);
    ASSERT_TRUE(run(R"({"op": "resume"})"));
    ASSERT_TRUE(eventually([&]() { return pending.load() > held; }));
    unit.stop();
    regif.unbindRegister();
    Control::get().reset();
}

}  // namespace

// ----------------------------------------------------------------------
// The ground relay
// ----------------------------------------------------------------------

namespace {

//! A ground system as the GDS is to the relay: it listens, and the relay connects
class TestGround {
  public:
    TestGround() {
        m_listener = ::socket(AF_INET, SOCK_STREAM, 0);
        sockaddr_in address{};
        address.sin_family = AF_INET;
        address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        address.sin_port = 0;
        EXPECT_EQ(::bind(m_listener, reinterpret_cast<sockaddr*>(&address), sizeof(address)), 0);
        EXPECT_EQ(::listen(m_listener, 1), 0);
        socklen_t size = sizeof(address);
        EXPECT_EQ(::getsockname(m_listener, reinterpret_cast<sockaddr*>(&address), &size), 0);
        port = ntohs(address.sin_port);
    }
    ~TestGround() {
        this->drop();
        (void)::close(m_listener);
    }
    std::string address() const { return "127.0.0.1:" + std::to_string(port); }
    void accept() { m_fd = ::accept(m_listener, nullptr, nullptr); }
    void drop() {
        if (m_fd >= 0) {
            (void)::close(m_fd);
            m_fd = -1;
        }
    }
    void send(const std::string& data) { EXPECT_EQ(::send(m_fd, data.data(), data.size(), 0), static_cast<ssize_t>(data.size())); }
    //! What the relay downlinks within `ms` milliseconds
    std::string receiveFor(int ms) {
        std::string got;
        char buffer[256];
        const auto until = std::chrono::steady_clock::now() + std::chrono::milliseconds(ms);
        while (std::chrono::steady_clock::now() < until) {
            pollfd waiting{m_fd, POLLIN, 0};
            if (::poll(&waiting, 1, 10) <= 0) {
                continue;
            }
            const ssize_t n = ::recv(m_fd, buffer, sizeof(buffer), 0);
            if (n <= 0) {
                break;
            }
            got.append(buffer, static_cast<std::size_t>(n));
        }
        return got;
    }
    //! What the relay downlinked, until `size` bytes have come
    std::string receive(std::size_t size) {
        std::string got;
        char buffer[256];
        while (got.size() < size) {
            const ssize_t n = ::recv(m_fd, buffer, sizeof(buffer), 0);
            if (n <= 0) {
                break;
            }
            got.append(buffer, static_cast<std::size_t>(n));
        }
        return got;
    }
    std::uint16_t port = 0;

  private:
    int m_listener = -1;
    int m_fd = -1;
};

//! The flight side of the radio endpoint: what reached flight software
struct TestRadio {
    TestRadio() {
        Bus::get().bindByteStream("radio", [this](const Bytes& data) {
            std::lock_guard<std::mutex> lock(mutex);
            received.append(data.begin(), data.end());
        });
    }
    std::string got() {
        std::lock_guard<std::mutex> lock(mutex);
        return received;
    }
    std::mutex mutex;
    std::string received;
};

}  // namespace

TEST_F(CoreTest, AGroundRelayCarriesTheGroundLinkBothWays) {
    TestRadio radio;
    TestGround ground;
    Wsts::GroundRelay relay;
    ASSERT_TRUE(relay.set("endpoint", "radio"));
    EXPECT_FALSE(relay.set("address", "no port"));
    ASSERT_TRUE(relay.set("address", ground.address()));
    Bus::get().attachByteStream("radio", &relay);

    // Before the ground system is there, downlink is held for it, and it reads the stream from
    // its first byte
    EXPECT_EQ(Bus::get().byteStreamSend("radio", text("early")), 0);
    EXPECT_EQ(relay.heldBytes(), 5u);
    EXPECT_EQ(relay.droppedBytes(), 0u);

    relay.start();
    ground.accept();
    ASSERT_TRUE(eventually([&]() { return relay.up(); }));
    EXPECT_EQ(ground.receive(5), "early");
    EXPECT_EQ(relay.heldBytes(), 0u);
    EXPECT_EQ(relay.downlinkBytes(), 5u);
    EXPECT_EQ(Wsts::GroundRelay::active(), &relay);
    EXPECT_FALSE(relay.set("address", "127.0.0.1:1")) << "configured before it starts";

    // Downlink: the bytes flight software sends, as they are
    EXPECT_EQ(Bus::get().byteStreamSend("radio", text("frame-1")), 0);
    EXPECT_EQ(ground.receive(7), "frame-1");
    EXPECT_EQ(relay.downlinkBytes(), 12u);

    // Uplink: an action, recorded, and no INJECTED event for it
    const std::string path = tempFile("ground.jsonl");
    ASSERT_TRUE(run(R"({"op": "record_start", "path": ")" + path + R"("})"));
    ground.send("cmd-1");
    ASSERT_TRUE(eventually([&]() { return radio.got() == "cmd-1"; })) << radio.got();
    ASSERT_TRUE(eventually([&]() { return relay.uplinkBytes() == 5u; }));
    ASSERT_TRUE(run(R"({"op": "record_stop"})"));
    Wsts::SimEvent event;
    while (Control::get().popEvent(event)) {
        EXPECT_NE(event.code, Wsts::SimEvent::INJECTED) << "the ground's commands are not injections";
    }
    std::ifstream file(path);
    std::vector<JsonObj> lines;
    std::string line;
    while (std::getline(file, line)) {
        JsonObj parsed;
        std::string error;
        ASSERT_TRUE(parsed.parse(line, error)) << error;
        if (parsed.str("op") != "record_start") {
            lines.push_back(parsed);
        }
    }
    file.close();
    ASSERT_EQ(lines.size(), 2u);
    EXPECT_EQ(lines[0].str("rec"), "bs_rx");
    EXPECT_EQ(lines[0].str("src"), "ground");
    EXPECT_EQ(lines[1].str("op"), "inject_bytes");
    EXPECT_EQ(lines[1].str("via"), "ground");
    EXPECT_EQ(lines[1].str("data"), "636d642d31");

    JsonObj status;
    Wsts::GroundRelay::status(status);
    EXPECT_TRUE(status.flag("ground.up"));
    EXPECT_EQ(status.str("ground.endpoint"), "radio");
    EXPECT_EQ(status.num("ground.uplink_bytes"), 5);
    EXPECT_EQ(status.num("ground.connections"), 1);

    // The ground system goes away: the relay connects again (the listener's backlog takes the
    // connection at once, so it is not seen down for long)
    EXPECT_EQ(relay.connections(), 1u);
    ground.drop();
    ground.accept();
    ASSERT_TRUE(eventually([&]() { return relay.connections() == 2u && relay.up(); }));
    EXPECT_EQ(Bus::get().byteStreamSend("radio", text("frame-2")), 0);
    EXPECT_EQ(ground.receive(7), "frame-2");

    relay.stop();
    EXPECT_EQ(Wsts::GroundRelay::active(), nullptr);

    // Replayed with recorded responses: the uplink is delivered once, from its action
    radio.received.clear();
    ASSERT_TRUE(run(R"({"op": "scenario_load", "path": ")" + path + R"(", "mode": "responses"})"));
    ASSERT_TRUE(run(R"({"op": "scenario_start"})"));
    for (int i = 0; i < 3; i++) {
        Control::get().onTick();
    }
    ASSERT_TRUE(eventually([&]() { return radio.got() == "cmd-1"; })) << radio.got();
    std::this_thread::sleep_for(std::chrono::milliseconds(50));
    EXPECT_EQ(radio.got(), "cmd-1") << "not twice";
    std::remove(path.c_str());
}

TEST_F(CoreTest, AGroundRelayDoesNotHearTheGroundUntilARestoreIsPastItsSnapshot) {
    TestRadio radio;
    TestGround ground;
    Wsts::GroundRelay relay;
    ASSERT_TRUE(relay.set("endpoint", "radio"));
    ASSERT_TRUE(relay.set("address", ground.address()));
    Bus::get().attachByteStream("radio", &relay);
    const std::uint64_t snapshotTick = Control::get().tick() + 2;
    ::setenv("WSTS_GROUND_HOLD_TICK", std::to_string(snapshotTick).c_str(), 1);
    relay.start();
    ::unsetenv("WSTS_GROUND_HOLD_TICK");
    ground.accept();
    ASSERT_TRUE(eventually([&]() { return relay.up(); }));

    // The replay is under way: what the ground sends waits, and downlink still reaches it
    ground.send("cmd-2");
    while (Control::get().tick() < snapshotTick) {
        Control::get().onTick();
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(300));
    EXPECT_EQ(radio.got(), "") << "not while the replay is at the snapshot's tick";
    EXPECT_EQ(relay.uplinkBytes(), 0u);
    EXPECT_EQ(Bus::get().byteStreamSend("radio", text("tm")), 0);
    EXPECT_EQ(ground.receive(2), "tm");

    // Past it, the run is the ground's again
    Control::get().onTick();
    ASSERT_TRUE(eventually([&]() { return radio.got() == "cmd-2"; })) << radio.got();
    relay.stop();
}

TEST_F(CoreTest, AModelCanBeTheFlightSideOfAGroundRelay) {
    TestGround ground;
    Wsts::GroundRelay relay;
    ASSERT_TRUE(relay.set("endpoint", "radioGround"));
    ASSERT_TRUE(relay.set("address", ground.address()));
    Bus::get().attachByteStream("radioGround", &relay);

    // A radio model: what it puts on the air goes to the ground, what the ground sends comes to it
    std::mutex mutex;
    std::string heard;
    Wsts::GroundPort port;
    EXPECT_FALSE(port.isOpen());
    EXPECT_EQ(port.send(text("lost")), 0) << "not open: nothing is sent";
    ASSERT_TRUE(port.open("radioGround", [&](const Bytes& data) {
        std::lock_guard<std::mutex> lock(mutex);
        heard.append(data.begin(), data.end());
    }));
    EXPECT_FALSE(port.open("elsewhere", [](const Bytes&) {})) << "one endpoint";
    EXPECT_EQ(port.endpoint(), "radioGround");

    EXPECT_EQ(port.send(text("beacon")), 0);  // before the ground system is there: held
    relay.start();
    ground.accept();
    EXPECT_EQ(ground.receive(6), "beacon");
    EXPECT_EQ(port.send(text("tm")), 0);
    EXPECT_EQ(ground.receive(2), "tm");
    ground.send("tc");
    ASSERT_TRUE(eventually([&]() {
        std::lock_guard<std::mutex> lock(mutex);
        return heard == "tc";
    }));
    EXPECT_EQ(relay.uplinkBytes(), 2u);

    // Faults on the relay's endpoint act on the model's side as on a surrogate's
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "radioGround", "kind": "error", "dir": "to_device", "arg": 3})"));
    EXPECT_EQ(port.send(text("x")), 3);
    ASSERT_TRUE(run(R"({"op": "fault_clear"})"));

    relay.stop();
    port.close();
    EXPECT_FALSE(port.isOpen());
    EXPECT_FALSE(Bus::get().byteStreamBound("radioGround"));
}

//! A device on "link" that keeps what flight software sent it
struct LinkSink : public Wsts::ByteStreamDevice {
    void onBytes(const Bytes& tx, Wsts::ByteSink& reply) override {
        (void)reply;
        got.insert(got.end(), tx.begin(), tx.end());
    }
    Bytes got;
};

std::size_t bitsSet(const Bytes& data) {
    std::size_t bits = 0;
    for (const std::uint8_t b : data) {
        bits += static_cast<std::size_t>(__builtin_popcount(b));
    }
    return bits;
}

TEST_F(CoreTest, BitErrorsFlipBitsAtTheirRateAndCountThemselves) {
    LinkSink sink;
    Bus::get().attachByteStream("link", &sink);
    std::string error;
    EXPECT_FALSE(run(R"({"op": "fault_set", "endpoint": "link", "kind": "bit_errors", "arg": 0})"));
    // A bit error rate of 1e-3 over 80000 bits: about 80 flips, wherever the sends are cut
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "link", "kind": "bit_errors", "dir": "to_device", "arg": 1000})"));
    for (int i = 0; i < 100; i++) {
        EXPECT_EQ(Bus::get().byteStreamSend("link", Bytes(100, 0)), 0);
    }
    ASSERT_EQ(sink.got.size(), 10000u);
    const std::size_t flips = bitsSet(sink.got);
    EXPECT_GT(flips, 45u);
    EXPECT_LT(flips, 125u);
    // Only towards the device
    received.clear();
    Bus::get().byteStreamInject("uart", Bytes(100, 0));
    ASSERT_TRUE(run(R"({"op": "fault_clear"})"));

    // `count` counts errors: three, and the fault is gone
    sink.got.clear();
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "link", "kind": "bit_errors", "arg": 50, "count": 3})"));
    for (int i = 0; i < 20; i++) {
        (void)Bus::get().byteStreamSend("link", Bytes(100, 0));
    }
    EXPECT_EQ(bitsSet(sink.got), 3u);
    EXPECT_EQ(Bus::get().activeFaults(), 0u);
    Bus::get().detach("link");
}

TEST_F(CoreTest, BurstErrorsReplaceRunsOfBytes) {
    // Towards flight software, on the fixture's uart
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "uart", "kind": "burst_errors", "arg": 500, "count": 4})"));
    for (int i = 0; i < 50; i++) {
        Bus::get().byteStreamInject("uart", Bytes(200, 0));
    }
    Bytes all;
    for (const Bytes& piece : received) {
        all.insert(all.end(), piece.begin(), piece.end());
    }
    ASSERT_EQ(all.size(), 10000u);
    std::size_t touched = 0;
    std::size_t runs = 0;
    for (std::size_t i = 0; i < all.size(); i++) {
        if (all[i] != 0) {
            touched++;
            runs += (i == 0 || all[i - 1] == 0) ? 1 : 0;
        }
    }
    EXPECT_GE(runs, 1u);
    EXPECT_LE(runs, 4u) << "four bursts, which may touch";
    EXPECT_LE(touched, 64u) << "at most sixteen bytes a burst";
    EXPECT_EQ(Bus::get().activeFaults(), 0u);
}

TEST_F(CoreTest, AGroundRelaysLinkKeepsItsRatesInSimulatedTime) {
    TestRadio radio;
    TestGround ground;
    Wsts::GroundRelay relay;
    ASSERT_TRUE(relay.set("endpoint", "radio"));
    ASSERT_TRUE(relay.set("address", ground.address()));
    ASSERT_TRUE(relay.set("uplink_bps", "800"));    // 100 bytes a second: 10 a tick of 100 ms
    ASSERT_TRUE(relay.set("downlink_bps", "1600"));  // 20 a tick
    ASSERT_TRUE(relay.set("downlink_buffer", "60"));
    EXPECT_FALSE(relay.set("uplink_bps", "fast"));
    Bus::get().attachByteStream("radio", &relay);
    Control& control = Control::get();
    control.setTickPeriod(100000000);
    relay.start();
    ground.accept();
    ASSERT_TRUE(eventually([&]() { return relay.up(); }));

    // Uplink: 50 bytes take five ticks to cross, whenever the ground sent them
    ground.send(std::string(50, 'u'));
    ASSERT_TRUE(eventually([&]() { return relay.queuedUplink() == 50u; }));
    std::this_thread::sleep_for(std::chrono::milliseconds(50));
    EXPECT_EQ(radio.got().size(), 0u) << "no simulated time has passed";
    control.onTick();
    ASSERT_TRUE(eventually([&]() { return radio.got().size() == 10u; })) << radio.got().size();
    for (int i = 0; i < 4; i++) {
        control.onTick();
    }
    ASSERT_TRUE(eventually([&]() { return radio.got().size() == 50u; })) << radio.got().size();
    EXPECT_EQ(relay.queuedUplink(), 0u);

    // Downlink: 40 bytes reach the ground over two ticks; a send that does not fit the radio's
    // buffer is lost whole
    EXPECT_EQ(Bus::get().byteStreamSend("radio", Bytes(40, 'd')), 0);
    EXPECT_EQ(Bus::get().byteStreamSend("radio", Bytes(30, 'x')), 0);
    EXPECT_EQ(relay.droppedBytes(), 30u);
    EXPECT_EQ(relay.queuedDownlink(), 40u);
    EXPECT_EQ(ground.receiveFor(50), "");
    control.onTick();
    EXPECT_EQ(ground.receiveFor(100), std::string(20, 'd'));
    control.onTick();
    EXPECT_EQ(ground.receiveFor(100), std::string(20, 'd'));

    // While the deployment runs, as model_set does: back to as fast as it comes
    ASSERT_TRUE(relay.set("uplink_bps", "0"));
    ground.send("now");
    ASSERT_TRUE(eventually([&]() { return radio.got().size() == 53u; }));
    std::string value;
    ASSERT_TRUE(relay.get("downlink_bps", value));
    EXPECT_EQ(value, "1600");
    relay.stop();
    control.setTickPeriod(0);
}

TEST_F(CoreTest, AGroundRelaysLinkIsUpOnlyInItsPasses) {
    TestRadio radio;
    TestGround ground;
    Wsts::GroundRelay relay;
    ASSERT_TRUE(relay.set("endpoint", "radio"));
    ASSERT_TRUE(relay.set("address", ground.address()));
    EXPECT_FALSE(relay.set("passes", "2-1"));
    EXPECT_FALSE(relay.set("passes", "1"));
    ASSERT_TRUE(relay.set("passes", "0.3-0.5, 1-1.2"));
    Bus::get().attachByteStream("radio", &relay);
    Control& control = Control::get();
    control.setTickPeriod(100000000);
    relay.start();
    ground.accept();
    ASSERT_TRUE(eventually([&]() { return relay.up(); }));

    // t = 0: no station in view. Downlink is lost, and what the ground sends is discarded
    EXPECT_FALSE(relay.inPass());
    EXPECT_EQ(Bus::get().byteStreamSend("radio", text("tm")), 0);
    EXPECT_EQ(relay.droppedBytes(), 2u);
    ground.send("tc");
    ASSERT_TRUE(eventually([&]() { return relay.uplinkDroppedBytes() == 2u; }));
    EXPECT_EQ(radio.got(), "");

    // t = 0.3 s: in view
    for (int i = 0; i < 3; i++) {
        control.onTick();
    }
    EXPECT_TRUE(relay.inPass());
    EXPECT_EQ(Bus::get().byteStreamSend("radio", text("tm")), 0);
    EXPECT_EQ(ground.receive(2), "tm");
    ground.send("tc");
    ASSERT_TRUE(eventually([&]() { return radio.got() == "tc"; }));

    // t = 0.5 s: out of view again, until 1 s
    control.onTick();
    control.onTick();
    EXPECT_FALSE(relay.inPass());
    JsonObj status;
    Wsts::GroundRelay::status(status);
    EXPECT_FALSE(status.flag("ground.in_pass"));
    EXPECT_EQ(status.num("ground.uplink_dropped_bytes"), 2);

    // A periodic schedule, set while it runs (model_set): 0.2 s in every second, from 0.4 s
    ASSERT_TRUE(relay.set("passes", ""));
    Wsts::registerModel("relay_under_test", &relay);
    ASSERT_TRUE(run(R"({"op": "model_set", "model": "relay_under_test", "key": "pass_period", "value": "1"})"));
    ASSERT_TRUE(relay.set("pass_duration", "0.2"));
    ASSERT_TRUE(relay.set("pass_offset", "0.4"));
    EXPECT_TRUE(relay.inPass()) << "0.5 s";
    control.onTick();
    EXPECT_FALSE(relay.inPass()) << "0.6 s";
    for (int i = 0; i < 8; i++) {
        control.onTick();
    }
    EXPECT_TRUE(relay.inPass()) << "1.4 s";
    relay.stop();
    control.setTickPeriod(0);
}

TEST_F(CoreTest, AGroundRelayWithoutAnAddressStaysDown) {
    ::unsetenv("WSTS_GROUND_ADDRESS");
    Wsts::GroundRelay relay;
    ASSERT_TRUE(relay.set("endpoint", "radio"));
    Bus::get().attachByteStream("radio", &relay);
    EXPECT_EQ(Bus::get().byteStreamSend("radio", text("held")), 0);
    relay.start();
    EXPECT_FALSE(relay.up());
    EXPECT_EQ(Wsts::GroundRelay::active(), nullptr);
    EXPECT_EQ(relay.droppedBytes(), 4u) << "no ground system will come for what was held";
    EXPECT_EQ(Bus::get().byteStreamSend("radio", text("abc")), 0);
    EXPECT_EQ(relay.droppedBytes(), 7u);
    EXPECT_EQ(relay.heldBytes(), 0u);
    std::string value;
    ASSERT_TRUE(relay.get("dropped_bytes", value));
    EXPECT_EQ(value, "7");
    EXPECT_FALSE(relay.get("unknown", value));
}

TEST_F(CoreTest, AGroundRelaysBacklogKeepsTheNewestWholeSends) {
    Wsts::GroundRelay relay;
    ASSERT_TRUE(relay.set("endpoint", "radio"));
    EXPECT_FALSE(relay.set("backlog", "lots"));
    ASSERT_TRUE(relay.set("backlog", "10"));
    Bus::get().attachByteStream("radio", &relay);
    for (const char* send : {"aaaa", "bbbb", "cccc"}) {
        EXPECT_EQ(Bus::get().byteStreamSend("radio", text(send)), 0);
    }
    EXPECT_EQ(relay.heldBytes(), 8u) << "bbbb and cccc";
    EXPECT_EQ(relay.droppedBytes(), 4u) << "aaaa, whole";
    EXPECT_EQ(Bus::get().byteStreamSend("radio", text("too long for it")), 0);
    EXPECT_EQ(relay.heldBytes(), 8u) << "a send longer than the backlog is not held";
    EXPECT_EQ(relay.droppedBytes(), 19u);

    TestGround ground;
    ASSERT_TRUE(relay.set("address", ground.address()));
    relay.start();
    ground.accept();
    EXPECT_EQ(ground.receive(8), "bbbbcccc");
    relay.stop();

    // No backlog: as with no station in view
    Wsts::GroundRelay dropping;
    ASSERT_TRUE(dropping.set("endpoint", "radio"));
    ASSERT_TRUE(dropping.set("backlog", "0"));
    Bus::get().attachByteStream("radio", &dropping);
    EXPECT_EQ(Bus::get().byteStreamSend("radio", text("gone")), 0);
    EXPECT_EQ(dropping.heldBytes(), 0u);
    EXPECT_EQ(dropping.droppedBytes(), 4u);
}

// ----------------------------------------------------------------------
// Links between elements
// ----------------------------------------------------------------------

// Both ends live in this one process here, on two endpoints of the same bus. In a system
// each end is in its own deployment.
TEST_F(CoreTest, LinkCarriesBytesBetweenEndpointsBothWays) {
    std::mutex mutex;
    std::vector<Bytes> atA;
    std::vector<Bytes> atB;
    Bus::get().bindByteStream("linkA", [&](const Bytes& data) {
        std::lock_guard<std::mutex> lock(mutex);
        atA.push_back(data);
    });
    Bus::get().bindByteStream("linkB", [&](const Bytes& data) {
        std::lock_guard<std::mutex> lock(mutex);
        atB.push_back(data);
    });
    const std::string path = tempFile("link.sock");
    Wsts::LinkByteStream a;
    Wsts::LinkByteStream b;
    ASSERT_TRUE(a.set("endpoint", "linkA") && a.set("link", "x") && a.set("role", "listen") && a.set("address", path));
    ASSERT_TRUE(b.set("endpoint", "linkB") && b.set("link", "x") && b.set("role", "connect") && b.set("address", path));
    EXPECT_FALSE(a.set("role", "sideways"));
    Bus::get().attachByteStream("linkA", &a);
    Bus::get().attachByteStream("linkB", &b);

    // Nothing at the far end yet: the bytes are lost, as on an unplugged cable
    EXPECT_EQ(Bus::get().byteStreamSend("linkA", text("lost")), 0);
    EXPECT_EQ(a.dropped(), 1u);

    b.start();  // the connecting side may come up first
    a.start();
    ASSERT_TRUE(eventually([&]() { return a.up() && b.up(); }));
    EXPECT_EQ(Wsts::LinkByteStream::started(), 2u);
    EXPECT_EQ(Wsts::LinkByteStream::connected(), 2u);

    EXPECT_EQ(Bus::get().byteStreamSend("linkA", text("to b")), 0);
    EXPECT_EQ(Bus::get().byteStreamSend("linkA", text("again")), 0);
    EXPECT_EQ(Bus::get().byteStreamSend("linkB", text("to a")), 0);
    ASSERT_TRUE(eventually([&]() {
        std::lock_guard<std::mutex> lock(mutex);
        return atB.size() == 2 && atA.size() == 1;
    }));
    {
        // Each send arrives whole and in order
        std::lock_guard<std::mutex> lock(mutex);
        EXPECT_EQ(atB[0], text("to b"));
        EXPECT_EQ(atB[1], text("again"));
        EXPECT_EQ(atA[0], text("to a"));
    }

    // A fault on one endpoint cuts that direction of the link
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "linkA", "kind": "drop", "dir": "to_device"})"));
    EXPECT_EQ(Bus::get().byteStreamSend("linkA", text("dropped")), 0);
    EXPECT_EQ(Bus::get().byteStreamSend("linkB", text("passes")), 0);
    ASSERT_TRUE(eventually([&]() {
        std::lock_guard<std::mutex> lock(mutex);
        return atA.size() == 2;
    }));
    {
        std::lock_guard<std::mutex> lock(mutex);
        EXPECT_EQ(atB.size(), 2u);
    }

    // One end going away takes the link down; it comes back when that end restarts
    b.stop();
    ASSERT_TRUE(eventually([&]() { return !a.up(); }));
    b.start();
    ASSERT_TRUE(eventually([&]() { return a.up() && b.up(); }));
    a.stop();
    b.stop();
    EXPECT_EQ(Wsts::LinkByteStream::started(), 0u);
    Bus::get().detach("linkA");
    Bus::get().detach("linkB");
}

// While recorded responses are replayed, what the linked element sent comes from the
// recording, like the output of any other model
TEST_F(CoreTest, LinkTrafficIsReplacedByTheRecordingDuringReplay) {
    Bus::get().setReplay(true);
    Bus::get().byteStreamInject("uart", text("live"), "link");
    EXPECT_TRUE(received.empty());
    Bus::get().byteStreamInject("uart", text("recorded"), "replay");
    ASSERT_EQ(received.size(), 1u);
    EXPECT_EQ(received[0], text("recorded"));
    Bus::get().setReplay(false);
    Bus::get().byteStreamInject("uart", text("live"), "link");
    EXPECT_EQ(received.size(), 2u);
}

// The other end of a link is a live element, not a model: while recorded responses are
// replayed, what flight software sends still reaches it
TEST_F(CoreTest, FlightOutputReachesALinkPeerDuringReplay) {
    class Counter : public Wsts::ByteStreamDevice {
      public:
        explicit Counter(bool peer) : m_peer(peer) {}
        void onBytes(const Bytes&, Wsts::ByteSink&) override { seen++; }
        bool peer() const override { return m_peer; }
        int seen = 0;

      private:
        bool m_peer;
    };
    Counter model(false);
    Counter link(true);
    Bus::get().attachByteStream("modelPort", &model);
    Bus::get().attachByteStream("linkPort", &link);
    Bus::get().setReplay(true);
    EXPECT_EQ(Bus::get().byteStreamSend("modelPort", text("x")), 0);
    EXPECT_EQ(Bus::get().byteStreamSend("linkPort", text("x")), 0);
    Bus::get().setReplay(false);
    EXPECT_EQ(model.seen, 0);
    EXPECT_EQ(link.seen, 1);
    Bus::get().detach("modelPort");
    Bus::get().detach("linkPort");
}

TEST_F(CoreTest, LinkWithoutAnAddressStaysDown) {
    ::unsetenv("WSTS_LINK_DIR");
    Wsts::LinkByteStream link;
    ASSERT_TRUE(link.set("link", "alone"));
    link.start();
    EXPECT_FALSE(link.up());
    EXPECT_EQ(Wsts::LinkByteStream::started(), 0u);
}

// ----------------------------------------------------------------------
// Bus links: one master, several boards on one wire
// ----------------------------------------------------------------------

namespace {
//! A master endpoint and three boards, all in this one process
struct BusOfThree {
    BusOfThree() {
        for (const char* name : {"master", "boardA", "boardB", "boardC"}) {
            const std::string endpoint = name;
            Bus::get().bindByteStream(endpoint, [this, endpoint](const Bytes& data) {
                std::lock_guard<std::mutex> lock(mutex);
                at[endpoint].push_back(data);
            });
        }
        EXPECT_TRUE(master.set("endpoint", "master") && master.set("link", "pwr") && master.set("role", "master") &&
                    master.set("branches", "A,B,C"));
        const char* boardNames[] = {"A", "B", "C"};
        for (std::size_t i = 0; i < 3; i++) {
            const std::string board = boardNames[i];
            const std::string path = tempFile(("bus." + board + ".sock").c_str());
            EXPECT_TRUE(master.set("address." + board, path));
            EXPECT_TRUE(boards[i].set("endpoint", "board" + board) && boards[i].set("link", "pwr." + board) &&
                        boards[i].set("role", "connect") && boards[i].set("address", path));
            Bus::get().attachByteStream("board" + board, &boards[i]);
        }
        Bus::get().attachByteStream("master", &master);
    }
    ~BusOfThree() {
        master.stop();
        for (Wsts::LinkByteStream& board : boards) {
            board.stop();
        }
        for (const char* name : {"master", "boardA", "boardB", "boardC"}) {
            Bus::get().detach(name);
        }
    }
    std::size_t count(const std::string& endpoint) {
        std::lock_guard<std::mutex> lock(mutex);
        return at[endpoint].size();
    }
    std::vector<Bytes> seen(const std::string& endpoint) {
        std::lock_guard<std::mutex> lock(mutex);
        return at[endpoint];
    }
    std::mutex mutex;
    std::map<std::string, std::vector<Bytes>> at;
    Wsts::LinkBus master;
    Wsts::LinkByteStream boards[3];
};
}  // namespace

TEST_F(CoreTest, BusLinkTakesItsParametersBeforeItStarts) {
    Wsts::LinkBus bus;
    EXPECT_FALSE(bus.set("role", "listen")) << "the master's end has role master";
    EXPECT_TRUE(bus.set("role", "master"));
    EXPECT_FALSE(bus.set("branches", "")) << "at least one board";
    EXPECT_FALSE(bus.set("branches", "A,,B"));
    EXPECT_FALSE(bus.set("branches", "A,B,A")) << "each board once";
    EXPECT_TRUE(bus.set("branches", "A,B"));
    EXPECT_EQ(bus.branches(), 2u);
    EXPECT_NE(bus.branch("A"), nullptr);
    EXPECT_EQ(bus.branch("Z"), nullptr);
    EXPECT_FALSE(bus.set("colour", "blue"));
}

TEST_F(CoreTest, BusLinkSendsToEveryBoardAndHearsEachOfThem) {
    BusOfThree bus;
    bus.master.start();
    for (Wsts::LinkByteStream& board : bus.boards) {
        board.start();
    }
    ASSERT_TRUE(eventually([&]() { return bus.master.up() == 3; }));
    // Each branch is a link of its own, named <bus>.<board>
    EXPECT_EQ(Wsts::LinkByteStream::started(), 6u);
    EXPECT_EQ(Wsts::LinkByteStream::find("pwr.B"), bus.master.branch("B"));

    // What the master sends, every board hears
    EXPECT_EQ(Bus::get().byteStreamSend("master", text("to 2")), 0);
    ASSERT_TRUE(eventually([&]() { return bus.count("boardA") == 1 && bus.count("boardB") == 1 && bus.count("boardC") == 1; }));
    EXPECT_EQ(bus.seen("boardC")[0], text("to 2"));

    // What one board sends, the master hears; the other boards do not
    EXPECT_EQ(Bus::get().byteStreamSend("boardB", text("from 2")), 0);
    ASSERT_TRUE(eventually([&]() { return bus.count("master") == 1; }));
    EXPECT_EQ(bus.seen("master")[0], text("from 2"));
    std::this_thread::sleep_for(std::chrono::milliseconds(30));
    EXPECT_EQ(bus.count("boardA"), 1u);
    EXPECT_EQ(bus.count("boardC"), 1u);

    // Two boards answering at once: both arrive, whole
    EXPECT_EQ(Bus::get().byteStreamSend("boardA", text("one")), 0);
    EXPECT_EQ(Bus::get().byteStreamSend("boardC", text("three")), 0);
    ASSERT_TRUE(eventually([&]() { return bus.count("master") == 3; }));
    const std::vector<Bytes> master = bus.seen("master");
    EXPECT_TRUE(std::find(master.begin(), master.end(), text("one")) != master.end());
    EXPECT_TRUE(std::find(master.begin(), master.end(), text("three")) != master.end());

    // A fault on one board's endpoint silences that board alone
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "boardB", "kind": "drop", "dir": "both"})"));
    EXPECT_EQ(Bus::get().byteStreamSend("master", text("again")), 0);
    ASSERT_TRUE(eventually([&]() { return bus.count("boardA") == 2 && bus.count("boardC") == 2; }));
    EXPECT_EQ(Bus::get().byteStreamSend("boardB", text("unheard")), 0);
    std::this_thread::sleep_for(std::chrono::milliseconds(30));
    EXPECT_EQ(bus.count("boardB"), 1u);
    EXPECT_EQ(bus.count("master"), 3u);
    ASSERT_TRUE(run(R"({"op": "fault_clear", "endpoint": "boardB"})"));
}

TEST_F(CoreTest, ABoardThatIsNotThereIsSilent) {
    BusOfThree bus;
    bus.master.start();
    bus.boards[0].start();
    bus.boards[2].start();  // B never comes
    ASSERT_TRUE(eventually([&]() { return bus.master.up() == 2; }));
    EXPECT_EQ(Bus::get().byteStreamSend("master", text("anyone")), 0);
    ASSERT_TRUE(eventually([&]() { return bus.count("boardA") == 1 && bus.count("boardC") == 1; }));
    EXPECT_EQ(bus.master.branch("B")->dropped(), 1u) << "no board at that drop";
    EXPECT_EQ(bus.master.branch("A")->dropped(), 0u);

    // B comes late, and from then on hears the master
    bus.boards[1].start();
    ASSERT_TRUE(eventually([&]() { return bus.master.up() == 3; }));
    EXPECT_EQ(Bus::get().byteStreamSend("master", text("now")), 0);
    ASSERT_TRUE(eventually([&]() { return bus.count("boardB") == 1; }));
    EXPECT_EQ(bus.seen("boardB")[0], text("now"));
}

TEST_F(CoreTest, InLockstepABusBranchIsHeldAndCountedAsAnyLink) {
    Control& control = Control::get();
    control.setLockstep(true);
    Ticker ticker(10);
    BusOfThree bus;
    bus.master.start();
    // Before any board is connected the master's send waits for each of them
    EXPECT_EQ(Bus::get().byteStreamSend("master", text("early")), 0);
    EXPECT_EQ(bus.master.branch("A")->sent(), 1u);
    EXPECT_EQ(bus.master.branch("C")->sent(), 1u);
    for (Wsts::LinkByteStream& board : bus.boards) {
        board.start();
    }
    ASSERT_TRUE(eventually([&]() {
        return bus.boards[0].received() == 1 && bus.boards[1].received() == 1 && bus.boards[2].received() == 1;
    }));
    EXPECT_EQ(bus.count("boardA"), 0u) << "held until a tick";
    ASSERT_TRUE(control.grant(1));
    ASSERT_TRUE(control.awaitGranted(std::chrono::milliseconds(2000)));
    EXPECT_EQ(bus.count("boardA"), 1u);
    EXPECT_EQ(bus.count("boardB"), 1u);
    EXPECT_EQ(bus.count("boardC"), 1u);
}

// ----------------------------------------------------------------------
// Datagram links: a connectionless transport with the same delivery
// ----------------------------------------------------------------------

namespace {
//! Two ends of a datagram link in this one process, on the endpoints linkA and linkB. Each
//! binds its own socket file, as the two ends of a system do in their own processes.
struct DatagramPair {
    DatagramPair() {
        Bus::get().bindByteStream("linkA", [this](const Bytes& data) {
            std::lock_guard<std::mutex> lock(mutex);
            atA.push_back(data);
            atATick.push_back(Control::get().tick());
        });
        Bus::get().bindByteStream("linkB", [this](const Bytes& data) {
            std::lock_guard<std::mutex> lock(mutex);
            atB.push_back(data);
            atBTick.push_back(Control::get().tick());
        });
        const std::string base = tempFile("datagram");
        pathA = base + ".a.sock";
        pathB = base + ".b.sock";
        (void)a.set("endpoint", "linkA");
        (void)a.set("link", "dgram");
        (void)a.set("role", "listen");
        (void)a.set("address", pathA);
        (void)a.set("address_b", pathB);
        (void)b.set("endpoint", "linkB");
        (void)b.set("link", "dgram");
        (void)b.set("role", "connect");
        (void)b.set("address", pathA);
        (void)b.set("address_b", pathB);
        Bus::get().attachByteStream("linkA", &a);
        Bus::get().attachByteStream("linkB", &b);
    }
    ~DatagramPair() {
        a.stop();
        b.stop();
        Bus::get().detach("linkA");
        Bus::get().detach("linkB");
    }
    std::size_t sizeAtA() {
        std::lock_guard<std::mutex> lock(mutex);
        return atA.size();
    }
    std::size_t sizeAtB() {
        std::lock_guard<std::mutex> lock(mutex);
        return atB.size();
    }

    std::mutex mutex;
    std::vector<Bytes> atA;
    std::vector<Bytes> atB;
    std::vector<std::uint64_t> atATick;
    std::vector<std::uint64_t> atBTick;
    std::string pathA;
    std::string pathB;
    Wsts::LinkDatagram a;
    Wsts::LinkDatagram b;
};
}  // namespace

TEST_F(CoreTest, DatagramLinkCarriesMessagesBothWaysWholeAndInOrder) {
    DatagramPair pair;
    EXPECT_FALSE(pair.a.set("role", "sideways"));
    pair.a.start();
    pair.b.start();
    // Each end binds a socket file of its own: neither is the other's
    EXPECT_NE(pair.pathA, pair.pathB);
    EXPECT_EQ(Wsts::LinkRegistry::started(), 2u) << "a datagram link is started...";
    EXPECT_EQ(Wsts::LinkRegistry::connected(), 0u) << "...and has no connection to be up";
    EXPECT_EQ(Wsts::LinkByteStream::started(), 2u) << "the bridge's counters cover every kind";

    EXPECT_EQ(Bus::get().byteStreamSend("linkA", text("to b")), 0);
    EXPECT_EQ(Bus::get().byteStreamSend("linkA", text("again")), 0);
    EXPECT_EQ(Bus::get().byteStreamSend("linkB", text("to a")), 0);
    ASSERT_TRUE(eventually([&]() { return pair.sizeAtB() == 2 && pair.sizeAtA() == 1; }));
    {
        // One message is one datagram: it arrives whole, in the order it was sent
        std::lock_guard<std::mutex> lock(pair.mutex);
        EXPECT_EQ(pair.atB[0], text("to b"));
        EXPECT_EQ(pair.atB[1], text("again"));
        EXPECT_EQ(pair.atA[0], text("to a"));
    }
    EXPECT_EQ(pair.a.dropped(), 0u);
    EXPECT_EQ(pair.a.sent(), 2u);
    EXPECT_EQ(pair.a.received(), 1u);
    EXPECT_EQ(pair.b.sent(), 1u);
    EXPECT_EQ(pair.b.received(), 2u);

    // The bridge counts it among the links, reports its traffic, and knows it by name
    JsonObj traffic;
    Wsts::LinkRegistry::traffic(traffic);
    EXPECT_EQ(traffic.num("link.dgram.sent", -1), 1) << "the end started last is what the registry reports";
    EXPECT_EQ(traffic.num("link.dgram.received", -1), 2) << traffic.dump();
    EXPECT_EQ(Wsts::LinkRegistry::find("dgram"), &pair.a);
    EXPECT_EQ(Wsts::LinkRegistry::find("nothing"), nullptr);

    // A fault on one endpoint cuts that direction, as on a stream link
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "linkA", "kind": "drop", "dir": "to_device"})"));
    EXPECT_EQ(Bus::get().byteStreamSend("linkA", text("dropped")), 0);
    EXPECT_EQ(Bus::get().byteStreamSend("linkB", text("passes")), 0);
    ASSERT_TRUE(eventually([&]() { return pair.sizeAtA() == 2; }));
    EXPECT_EQ(pair.sizeAtB(), 2u) << "only what the faulted endpoint sends is cut";
}

TEST_F(CoreTest, DatagramLinkWithoutAPeerDropsInRealTime) {
    DatagramPair pair;
    pair.a.start();
    // Nothing is bound at the peer's path: a datagram goes nowhere, and is not retried
    EXPECT_EQ(Bus::get().byteStreamSend("linkA", text("into the void")), 0);
    EXPECT_EQ(pair.a.dropped(), 1u);
    EXPECT_EQ(pair.a.sent(), 0u);
    std::this_thread::sleep_for(std::chrono::milliseconds(50));
    EXPECT_EQ(pair.a.dropped(), 1u) << "no retry";

    // The peer appears: the next message goes
    pair.b.start();
    EXPECT_EQ(Bus::get().byteStreamSend("linkA", text("to b")), 0);
    ASSERT_TRUE(eventually([&]() { return pair.sizeAtB() == 1; }));
    EXPECT_EQ(pair.a.dropped(), 1u) << "the one dropped earlier is not resurrected";
    EXPECT_EQ(pair.a.sent(), 1u);
}

TEST_F(CoreTest, DatagramLinkWithoutAnAddressStaysDown) {
    ::unsetenv("WSTS_LINK_DIR");
    Wsts::LinkDatagram link;
    ASSERT_TRUE(link.set("link", "alone"));
    link.start();
    EXPECT_EQ(Wsts::LinkRegistry::started(), 0u);
    EXPECT_FALSE(link.isUp());
}

// The role picks the socket file: end a binds <link>.a.sock, end b <link>.b.sock, and each
// sends to the other's. Both ends derive it from WSTS_LINK_DIR, as the generated set-up
// relies on.
TEST_F(CoreTest, DatagramLinkTakesItsSocketFilesFromTheLinkDirAndItsRole) {
    const std::string directory = tempFile("dgramdir");
    (void)::mkdir(directory.c_str(), 0700);
    ::setenv("WSTS_LINK_DIR", directory.c_str(), 1);
    DatagramPair pair;
    ASSERT_TRUE(pair.a.set("address", "") && pair.a.set("address_b", ""));
    ASSERT_TRUE(pair.b.set("address", "") && pair.b.set("address_b", ""));
    pair.a.set("link", "hubLink");
    pair.b.set("link", "hubLink");
    pair.a.start();
    pair.b.start();
    // The two files are told apart by the role, and neither end unlinked the other's
    EXPECT_EQ(::access((directory + "/hubLink.a.sock").c_str(), F_OK), 0) << "end a (listen) binds .a.sock";
    EXPECT_EQ(::access((directory + "/hubLink.b.sock").c_str(), F_OK), 0) << "end b (connect) binds .b.sock";
    EXPECT_EQ(Bus::get().byteStreamSend("linkA", text("a to b")), 0);
    EXPECT_EQ(Bus::get().byteStreamSend("linkB", text("b to a")), 0);
    ASSERT_TRUE(eventually([&]() { return pair.sizeAtA() == 1 && pair.sizeAtB() == 1; }));
    pair.a.stop();
    pair.b.stop();
    (void)::unlink((directory + "/hubLink.a.sock").c_str());
    (void)::unlink((directory + "/hubLink.b.sock").c_str());
    (void)::rmdir(directory.c_str());
    ::unsetenv("WSTS_LINK_DIR");
}

TEST_F(CoreTest, InLockstepADatagramSentBeforeThePeerExistsIsHeldThenDelivered) {
    Control& control = Control::get();
    control.setLockstep(true);
    Ticker ticker(10);  // 100 ms ticks
    DatagramPair pair;
    pair.a.start();
    // The peer has bound no socket yet: in lockstep that must not decide what it gets
    EXPECT_EQ(Bus::get().byteStreamSend("linkA", text("early")), 0);
    EXPECT_EQ(pair.a.dropped(), 0u);
    EXPECT_EQ(pair.a.sent(), 1u) << "held, and counted as sent";
    EXPECT_EQ(pair.sizeAtB(), 0u);
    pair.b.start();
    ASSERT_TRUE(eventually([&]() { return pair.b.received() == 1; })) << "it went when the peer bound its socket";
    EXPECT_EQ(pair.sizeAtB(), 0u) << "held until a tick";

    ASSERT_TRUE(control.grant(2));
    ASSERT_TRUE(control.awaitGranted(std::chrono::milliseconds(2000)));
    ASSERT_EQ(pair.sizeAtB(), 1u) << "sent at 0 ms, delivered at the first tick after";
    {
        std::lock_guard<std::mutex> lock(pair.mutex);
        EXPECT_EQ(pair.atB[0], text("early"));
        EXPECT_EQ(pair.atBTick[0], 1u);
    }

    // What the peer sends comes back the same way: held until the receiving end's next tick
    EXPECT_EQ(Bus::get().byteStreamSend("linkB", text("reply")), 0);
    ASSERT_TRUE(eventually([&]() { return pair.a.received() == 1; }));
    EXPECT_EQ(pair.sizeAtA(), 0u) << "no tick, no delivery";
    pair.a.expect(1);  // what the conductor says will have arrived
    ASSERT_TRUE(control.grant(1));
    ASSERT_TRUE(control.awaitGranted(std::chrono::milliseconds(2000)));
    ASSERT_EQ(pair.sizeAtA(), 1u);
    {
        std::lock_guard<std::mutex> lock(pair.mutex);
        EXPECT_EQ(pair.atA[0], text("reply"));
        EXPECT_EQ(pair.atATick[0], 3u);
    }

    // The end of lockstep delivers what is held, as for a stream link
    EXPECT_EQ(Bus::get().byteStreamSend("linkB", text("held")), 0);
    ASSERT_TRUE(eventually([&]() { return pair.a.received() == 2; }));
    EXPECT_EQ(pair.sizeAtA(), 1u);
    control.setLockstep(false);
    // By this thread or the link's own, whichever takes it first
    EXPECT_TRUE(eventually([&]() { return pair.sizeAtA() == 2; }));
    control.setStepped(false);
}

TEST_F(CoreTest, InLockstepADatagramKeepsTheOrderItsMessagesWereSentIn) {
    Control& control = Control::get();
    control.setLockstep(true);
    Ticker ticker(10);
    DatagramPair pair;
    pair.a.start();
    // All three are held (the peer has not bound its socket yet) and must arrive in order
    for (const char* message : {"one", "two", "three"}) {
        EXPECT_EQ(Bus::get().byteStreamSend("linkA", text(message)), 0);
    }
    EXPECT_EQ(pair.a.dropped(), 0u);
    pair.b.start();
    ASSERT_TRUE(eventually([&]() { return pair.b.received() == 3; }));
    EXPECT_EQ(pair.sizeAtB(), 0u);
    pair.b.expect(3);
    ASSERT_TRUE(control.grant(1));
    ASSERT_TRUE(control.awaitGranted(std::chrono::milliseconds(2000)));
    ASSERT_EQ(pair.sizeAtB(), 3u);
    {
        std::lock_guard<std::mutex> lock(pair.mutex);
        EXPECT_EQ(pair.atB[0], text("one"));
        EXPECT_EQ(pair.atB[1], text("two"));
        EXPECT_EQ(pair.atB[2], text("three"));
    }
    control.setStepped(false);
}

// ----------------------------------------------------------------------
// GPIO links between elements
// ----------------------------------------------------------------------

// Both ends live in this one process here, on two endpoints of the same bus. In a system
// each end is in its own deployment.
TEST_F(CoreTest, LinkGpioCarriesLevelsBetweenEndpoints) {
    std::mutex mutex;
    std::vector<bool> atA;
    std::vector<bool> atB;
    Bus::get().bindGpio("linkA", [&](bool level) {
        std::lock_guard<std::mutex> lock(mutex);
        atA.push_back(level);
    });
    Bus::get().bindGpio("linkB", [&](bool level) {
        std::lock_guard<std::mutex> lock(mutex);
        atB.push_back(level);
    });
    const std::string path = tempFile("gpio.sock");
    Wsts::LinkGpio a;
    Wsts::LinkGpio b;
    ASSERT_TRUE(a.set("endpoint", "linkA") && a.set("link", "sep") && a.set("role", "listen") && a.set("address", path));
    ASSERT_TRUE(b.set("endpoint", "linkB") && b.set("link", "sep") && b.set("role", "connect") && b.set("address", path));
    EXPECT_FALSE(a.set("role", "sideways"));
    Bus::get().attachGpio("linkA", &a);
    Bus::get().attachGpio("linkB", &b);

    // Nothing at the far end yet: the level is lost, as on a wire with nothing connected
    EXPECT_EQ(Bus::get().gpioWrite("linkA", true), 0);
    EXPECT_EQ(a.dropped(), 1u);

    b.start();  // the connecting side may come up first
    a.start();
    ASSERT_TRUE(eventually([&]() { return a.up() && b.up(); }));
    EXPECT_EQ(Wsts::LinkByteStream::started(), 2u) << "the shared registry covers gpio links";
    EXPECT_EQ(Wsts::LinkByteStream::connected(), 2u);

    // Flight software at end a drives the pin: the level arrives at end b as an input,
    // and b's interrupt handler sees an edge
    EXPECT_EQ(Bus::get().gpioWrite("linkA", true), 0);
    ASSERT_TRUE(eventually([&]() {
        std::lock_guard<std::mutex> lock(mutex);
        return atB.size() == 1;
    }));
    {
        std::lock_guard<std::mutex> lock(mutex);
        EXPECT_TRUE(atB[0]);
        EXPECT_TRUE(atA.empty()) << "the reverse direction is a second link";
    }
    EXPECT_EQ(a.sent(), 1u) << "the link that was down did not send";
    EXPECT_EQ(b.received(), 1u);

    // And the other way: b drives its pin, a sees the level change from the one it drove
    EXPECT_EQ(Bus::get().gpioWrite("linkB", false), 0);
    ASSERT_TRUE(eventually([&]() {
        std::lock_guard<std::mutex> lock(mutex);
        return atA.size() == 1;
    }));
    {
        std::lock_guard<std::mutex> lock(mutex);
        EXPECT_FALSE(atA[0]);
    }
    EXPECT_EQ(b.sent(), 1u);
    EXPECT_EQ(a.received(), 1u);

    // The bridge status sees a gpio link like a byte stream one: same keys, same registry
    JsonObj traffic;
    Wsts::LinkByteStream::traffic(traffic);
    EXPECT_EQ(traffic.num("link.sep.sent", -1), 1) << traffic.dump();
    EXPECT_EQ(traffic.num("link.sep.received", -1), 1) << traffic.dump();
    EXPECT_EQ(Wsts::LinkByteStream::find("sep"), nullptr) << "find() is for byte stream links";

    a.stop();
    b.stop();
    EXPECT_EQ(Wsts::LinkByteStream::started(), 0u);
    Bus::get().detach("linkA");
    Bus::get().detach("linkB");
}

// In lockstep a level is held until the tick after the one it was sent at, and the conductor
// is told how many messages will have arrived so that a tick does not start without them.
TEST_F(CoreTest, LinkGpioInLockstepHoldsWhatItBrings) {
    Control& control = Control::get();
    control.setLockstep(true);
    Ticker ticker(10);  // 100 ms ticks
    std::mutex mutex;
    std::vector<bool> atB;
    Bus::get().bindGpio("linkA", [](bool) {});
    Bus::get().bindGpio("linkB", [&](bool level) {
        std::lock_guard<std::mutex> lock(mutex);
        atB.push_back(level);
    });
    const std::string path = tempFile("gpio-lockstep.sock");
    Wsts::LinkGpio a;
    Wsts::LinkGpio b;
    ASSERT_TRUE(a.set("endpoint", "linkA") && a.set("link", "sep") && a.set("role", "listen") && a.set("address", path));
    ASSERT_TRUE(b.set("endpoint", "linkB") && b.set("link", "sep") && b.set("role", "connect") && b.set("address", path));
    Bus::get().attachGpio("linkA", &a);
    Bus::get().attachGpio("linkB", &b);
    a.start();
    b.start();
    ASSERT_TRUE(eventually([&]() { return a.up() && b.up(); }));

    EXPECT_EQ(Bus::get().gpioWrite("linkA", true), 0);
    ASSERT_TRUE(eventually([&]() { return b.received() == 1; }));
    {
        std::lock_guard<std::mutex> lock(mutex);
        EXPECT_TRUE(atB.empty()) << "held until a tick";
    }
    b.expect(1);  // what the conductor says will have arrived
    ASSERT_TRUE(control.grant(1));
    ASSERT_TRUE(control.awaitGranted(std::chrono::milliseconds(2000)));
    ASSERT_TRUE(eventually([&]() {
        std::lock_guard<std::mutex> lock(mutex);
        return atB.size() == 1;
    }));
    {
        std::lock_guard<std::mutex> lock(mutex);
        EXPECT_TRUE(atB[0]);
    }

    // The end of lockstep delivers what is still held, as for a byte stream link
    EXPECT_EQ(Bus::get().gpioWrite("linkA", false), 0);
    ASSERT_TRUE(eventually([&]() { return b.received() == 2; }));
    control.setLockstep(false);
    ASSERT_TRUE(eventually([&]() {
        std::lock_guard<std::mutex> lock(mutex);
        return atB.size() == 2;
    }));
    {
        std::lock_guard<std::mutex> lock(mutex);
        EXPECT_FALSE(atB[1]);
    }

    a.stop();
    b.stop();
    Bus::get().detach("linkA");
    Bus::get().detach("linkB");
}

// ----------------------------------------------------------------------
// Lockstep: the elements of a system stepped together (docs/stepped-time.md, phase 4)
// ----------------------------------------------------------------------

TEST_F(CoreTest, InLockstepATickIsTakenOnlyWhenTheConductorGrantsOne) {
    Control& control = Control::get();
    EXPECT_FALSE(control.grant(1)) << "not in lockstep";
    ASSERT_TRUE(run(R"({"op": "set_stepped", "stepped": true, "lockstep": true})"));
    EXPECT_TRUE(control.stepped()) << "lockstep is a kind of stepped time";
    EXPECT_TRUE(control.status().toJson().flag("lockstep"));
    Ticker ticker(10);
    std::this_thread::sleep_for(std::chrono::milliseconds(80));
    EXPECT_EQ(control.tick(), 0u) << "not paused, and still no tick: none was granted";
    ASSERT_TRUE(control.grant(3));
    ASSERT_TRUE(control.awaitGranted(std::chrono::milliseconds(2000)));
    EXPECT_EQ(control.tick(), 3u) << "exactly the ticks granted, and finished";
    EXPECT_EQ(control.status().stepping, 0u);
    EXPECT_TRUE(control.status().settled);
    // Pausing does not stop a grant: a pause is for the conductor to see
    ASSERT_TRUE(run(R"({"op": "pause"})"));
    ASSERT_TRUE(control.grant(2));
    ASSERT_TRUE(control.awaitGranted(std::chrono::milliseconds(2000)));
    EXPECT_EQ(control.tick(), 5u);
    // Its own step would take the element out of step with the others
    std::string error;
    EXPECT_FALSE(run(R"({"op": "step", "ticks": 1})", &error));
    EXPECT_NE(error.find("conductor"), std::string::npos) << error;
    // Back to real time ends lockstep too
    ASSERT_TRUE(run(R"({"op": "set_stepped", "stepped": false})"));
    EXPECT_FALSE(control.lockstep());
    EXPECT_FALSE(control.grant(1));
}

TEST_F(CoreTest, InLockstepAScenarioAppliesItsActionsBetweenTicksToo) {
    // An element's journal replays in lockstep: its actions before the tick they were recorded
    // at, also while the element waits for the conductor, and a pause it holds is the conductor's
    Control& control = Control::get();
    std::vector<std::uint64_t> received_at;
    Bus::get().bindByteStream("probe", [&received_at](const Bytes&) { received_at.push_back(Control::get().tick()); });
    const std::string path = tempFile("lockstep-scenario.jsonl");
    {
        std::ofstream file(path);
        file << R"({"tick": 3, "op": "inject_bytes", "endpoint": "probe", "text": "x"})" << "\n";
        file << R"({"tick": 5, "op": "pause"})" << "\n";
    }
    ASSERT_TRUE(run(R"({"op": "set_stepped", "stepped": true, "lockstep": true})"));
    ASSERT_TRUE(run(R"({"op": "scenario_load", "path": ")" + path + R"("})"));
    ASSERT_TRUE(run(R"({"op": "scenario_start"})"));
    Ticker ticker(10);
    ASSERT_TRUE(control.grant(4));
    ASSERT_TRUE(control.awaitGranted(std::chrono::milliseconds(2000)));
    EXPECT_EQ(received_at, (std::vector<std::uint64_t>{2})) << "between the second tick and the third";
    // The pause is due before tick 5: applied while the element waits for its next grant
    ASSERT_TRUE(eventually([&control]() { return control.paused(); }));
    EXPECT_EQ(control.tick(), 4u);
    // The scenario completes once its last action has been applied: just after the pause shows
    EXPECT_TRUE(eventually([&control]() { return control.status().scenarioState == Wsts::ScenarioState::COMPLETED; }));
    ASSERT_TRUE(run(R"({"op": "set_stepped", "stepped": false})"));
    std::remove(path.c_str());
}

TEST_F(CoreTest, InLockstepAScenarioStartedWhileTheTickWaitsIsAppliedBeforeTheGrantedTick) {
    // A restore starts its journal from outside while the tick thread already waits for the
    // conductor; a grant that comes at once must not take the tick before the actions due
    // ahead of it (they were recorded at that tick)
    Control& control = Control::get();
    std::vector<std::uint64_t> received_at;
    Bus::get().bindByteStream("probe", [&received_at](const Bytes&) { received_at.push_back(Control::get().tick()); });
    const std::string path = tempFile("lockstep-late-scenario.jsonl");
    {
        std::ofstream file(path);
        file << R"({"tick": 1, "op": "inject_bytes", "endpoint": "probe", "text": "x"})" << "\n";
    }
    ASSERT_TRUE(run(R"({"op": "set_stepped", "stepped": true, "lockstep": true})"));
    Ticker ticker(10);
    ASSERT_TRUE(control.grant(1));
    ASSERT_TRUE(control.awaitGranted(std::chrono::milliseconds(2000)));
    for (int i = 0; i < 20; i++) {
        std::this_thread::sleep_for(std::chrono::milliseconds(i % 7));  // anywhere in the tick thread's wait
        const std::uint64_t before = control.tick();
        ASSERT_TRUE(run(R"({"op": "scenario_load", "path": ")" + path + R"("})"));
        ASSERT_TRUE(run(R"({"op": "scenario_start"})"));
        ASSERT_TRUE(control.grant(1));
        ASSERT_TRUE(control.awaitGranted(std::chrono::milliseconds(2000)));
        ASSERT_EQ(received_at.size(), static_cast<std::size_t>(i + 1));
        EXPECT_EQ(received_at.back(), before) << "applied between tick " << before << " and the next, round " << i;
        EXPECT_EQ(control.tick(), before + 1);
    }
    ASSERT_TRUE(run(R"({"op": "set_stepped", "stepped": false})"));
    std::remove(path.c_str());
}

namespace {
//! Two ends of a link in this one process, on the endpoints linkA and linkB
struct LinkedPair {
    LinkedPair() {
        Bus::get().bindByteStream("linkA", [this](const Bytes& data) {
            std::lock_guard<std::mutex> lock(mutex);
            atA.push_back(data);
        });
        Bus::get().bindByteStream("linkB", [this](const Bytes& data) {
            std::lock_guard<std::mutex> lock(mutex);
            atB.push_back(data);
            atBTick.push_back(Control::get().tick());
        });
        const std::string path = tempFile("lockstep.sock");
        (void)a.set("endpoint", "linkA");
        (void)a.set("link", "x");
        (void)a.set("role", "listen");
        (void)a.set("address", path);
        (void)b.set("endpoint", "linkB");
        (void)b.set("link", "x");
        (void)b.set("role", "connect");
        (void)b.set("address", path);
        Bus::get().attachByteStream("linkA", &a);
        Bus::get().attachByteStream("linkB", &b);
    }
    ~LinkedPair() {
        a.stop();
        b.stop();
        Bus::get().detach("linkA");
        Bus::get().detach("linkB");
    }
    std::size_t sizeAtB() {
        std::lock_guard<std::mutex> lock(mutex);
        return atB.size();
    }
    std::mutex mutex;
    std::vector<Bytes> atA;
    std::vector<Bytes> atB;
    std::vector<std::uint64_t> atBTick;
    Wsts::LinkByteStream a;
    Wsts::LinkByteStream b;
};
}  // namespace

TEST_F(CoreTest, InLockstepWhatALinkBringsWaitsForTheTickAfterItWasSent) {
    Control& control = Control::get();
    control.setLockstep(true);
    Ticker ticker(10);  // 100 ms ticks
    LinkedPair pair;
    pair.a.start();
    // Sent before the peer is there: in lockstep it waits for it instead of being lost
    EXPECT_EQ(Bus::get().byteStreamSend("linkA", text("early")), 0);
    EXPECT_EQ(pair.a.dropped(), 0u);
    EXPECT_EQ(pair.a.sent(), 1u);
    pair.b.start();
    ASSERT_TRUE(eventually([&]() { return pair.b.received() == 1; })) << "it went when the peer came";
    EXPECT_EQ(pair.sizeAtB(), 0u) << "held until a tick";

    ASSERT_TRUE(control.grant(2));
    ASSERT_TRUE(control.awaitGranted(std::chrono::milliseconds(2000)));
    ASSERT_EQ(pair.sizeAtB(), 1u) << "sent at 0 ms, delivered at the first tick after";
    EXPECT_EQ(pair.atBTick[0], 1u);

    // Sent at 200 ms (between ticks 2 and 3): the next tick, at 300 ms, takes it
    EXPECT_EQ(Bus::get().byteStreamSend("linkA", text("at 200 ms")), 0);
    ASSERT_TRUE(eventually([&]() { return pair.b.received() == 2; }));
    std::this_thread::sleep_for(std::chrono::milliseconds(30));
    EXPECT_EQ(pair.sizeAtB(), 1u) << "no tick, no delivery";
    pair.b.expect(2);  // what the conductor says will have arrived
    ASSERT_TRUE(control.grant(1));
    ASSERT_TRUE(control.awaitGranted(std::chrono::milliseconds(2000)));
    ASSERT_EQ(pair.sizeAtB(), 2u);
    EXPECT_EQ(pair.atB[1], text("at 200 ms"));
    EXPECT_EQ(pair.atBTick[1], 3u);

    EXPECT_EQ(pair.a.sent(), 2u);
    JsonObj traffic;
    Wsts::LinkByteStream::traffic(traffic);
    // Both ends are in this process and share the name: the one started last is reported
    EXPECT_EQ(traffic.num("link.x.sent", -1), 0) << traffic.dump();
    EXPECT_EQ(traffic.num("link.x.received", -1), 2) << traffic.dump();
    EXPECT_EQ(Wsts::LinkByteStream::find("x"), &pair.a);
    EXPECT_EQ(Wsts::LinkByteStream::find("y"), nullptr);
}

TEST_F(CoreTest, InLockstepATickDoesNotStartWithoutWhatTheConductorSaidHadBeenSent) {
    Control& control = Control::get();
    control.setLockstep(true);
    control.setStepLimit(60);
    Ticker ticker(10);
    LinkedPair pair;
    pair.a.start();
    pair.b.start();
    ASSERT_TRUE(eventually([&]() { return pair.a.up() && pair.b.up(); }));
    pair.b.expect(1);  // and nothing comes
    ASSERT_TRUE(control.grant(1));
    ASSERT_TRUE(control.awaitGranted(std::chrono::milliseconds(2000)));
    EXPECT_TRUE(control.paused());
    EXPECT_NE(control.stuck().find("link x: 0 of the 1 messages"), std::string::npos) << control.stuck();
    EXPECT_EQ(control.status().stepping, 0u) << "nothing left granted: the conductor stops";
}

TEST_F(CoreTest, TheEndOfLockstepDeliversWhatALinkHolds) {
    Control& control = Control::get();
    control.setLockstep(true);
    LinkedPair pair;
    pair.a.start();
    pair.b.start();
    ASSERT_TRUE(eventually([&]() { return pair.a.up() && pair.b.up(); }));
    EXPECT_EQ(Bus::get().byteStreamSend("linkA", text("held")), 0);
    ASSERT_TRUE(eventually([&]() { return pair.b.received() == 1; }));
    EXPECT_EQ(pair.sizeAtB(), 0u);
    control.setLockstep(false);
    // By this thread or the link's own, whichever takes it first
    EXPECT_TRUE(eventually([&]() { return pair.sizeAtB() == 1; }));
    EXPECT_TRUE(control.stepped()) << "still stepped: only lockstep ended";
    // Outside lockstep a link delivers at once, as before
    EXPECT_EQ(Bus::get().byteStreamSend("linkA", text("at once")), 0);
    ASSERT_TRUE(eventually([&]() { return pair.sizeAtB() == 2; }));
    control.setStepped(false);
}

// ----------------------------------------------------------------------
// Cycle clocks
// ----------------------------------------------------------------------

TEST(CycleSchedule, CountIsExactAtANonIntegerRatio) {
    // 1000 Hz against a 64 Hz tick: 15.625 cycles per tick
    Wsts::CycleSchedule schedule(1000 * 1000);
    const std::uint64_t tickNs = 15625000;
    std::uint64_t last = 0;
    bool first = true;
    for (std::uint64_t tick = 0; tick < 64000; tick++) {
        std::vector<std::uint64_t> offsets;
        schedule.advance(tickNs, offsets);
        ASSERT_TRUE(offsets.size() == 15 || offsets.size() == 16) << "tick " << tick;
        for (const std::uint64_t offset : offsets) {
            ASSERT_LT(offset, tickNs);
            const std::uint64_t at = tick * tickNs + offset;
            if (!first) {
                ASSERT_EQ(at - last, 1000000u) << "cycles are one millisecond apart in simulated time";
            }
            first = false;
            last = at;
        }
    }
    EXPECT_EQ(schedule.issued(), 1000000u) << "1000 s of simulated time at 1000 Hz";
}

TEST(CycleSchedule, SlowAndFractionalRates) {
    // 2 Hz against 64 Hz: a cycle every 32nd tick, the first on the first tick
    Wsts::CycleSchedule slow(2 * 1000);
    std::vector<int> ticksWithACycle;
    for (int tick = 0; tick < 128; tick++) {
        std::vector<std::uint64_t> offsets;
        slow.advance(15625000, offsets);
        if (!offsets.empty()) {
            EXPECT_EQ(offsets.size(), 1u);
            EXPECT_EQ(offsets[0], 0u) << "in phase with the tick";
            ticksWithACycle.push_back(tick);
        }
    }
    EXPECT_EQ(ticksWithACycle, (std::vector<int>{0, 32, 64, 96}));
    // 0.5 Hz, and a tick period that is not a whole number of cycles: 3 Hz against 10 Hz
    Wsts::CycleSchedule half(500);
    Wsts::CycleSchedule three(3000);
    std::vector<std::uint64_t> offsets;
    for (int tick = 0; tick < 100; tick++) {
        half.advance(100000000, offsets);
        three.advance(100000000, offsets);
    }
    EXPECT_EQ(half.issued(), 5u);
    EXPECT_EQ(three.issued(), 30u);
}

TEST_F(CoreTest, ClockRejectsBadRates) {
    Wsts::CycleClock clock;
    EXPECT_FALSE(clock.configure(0.0, nullptr));
    EXPECT_FALSE(clock.configure(-5.0, nullptr));
    EXPECT_FALSE(clock.configure(Wsts::CycleClock::MAX_HZ + 1.0, nullptr));
    EXPECT_TRUE(clock.configure(1000.0, nullptr));
    EXPECT_DOUBLE_EQ(clock.hz(), 1000.0);
}

//! Tick the control core as a tick source would: `count` ticks of `periodNs` simulated
//! time, paced by the wall clock at the current time scale
void tickPaced(int count, std::uint64_t periodNs) {
    auto next = std::chrono::steady_clock::now();
    for (int i = 0; i < count; i++) {
        Control::get().onTick();
        next += std::chrono::nanoseconds(static_cast<std::int64_t>(static_cast<double>(periodNs) / Control::get().rate()));
        std::this_thread::sleep_until(next);
    }
}

TEST_F(CoreTest, ClockFollowsTicksPauseAndRate) {
    const std::uint64_t tickNs = 15625000;  // 64 Hz
    std::atomic<std::uint64_t> count{0};
    Wsts::CycleClock clock;
    ASSERT_TRUE(clock.configure(1000.0, [&count]() { count++; }));
    Control::get().setTickPeriod(tickNs);
    clock.start();
    std::this_thread::sleep_for(std::chrono::milliseconds(30));
    EXPECT_EQ(count.load(), 0u) << "no ticks, no cycles: the clock does not run by itself";

    // Half a second of simulated time at twice real time: exactly 500 cycles
    ASSERT_TRUE(run(R"({"op": "set_rate", "rate": 2})"));
    const auto started = std::chrono::steady_clock::now();
    tickPaced(32, tickNs);
    ASSERT_TRUE(eventually([&]() { return clock.pending() == 0; }));
    const auto elapsed = std::chrono::steady_clock::now() - started;
    EXPECT_EQ(count.load(), 500u);
    EXPECT_EQ(clock.cycles(), 500u);
    EXPECT_EQ(clock.overruns(), 0u);
    EXPECT_LT(elapsed, std::chrono::milliseconds(450)) << "0.5 s of simulated time took 0.25 s at rate 2";
    ASSERT_TRUE(run(R"({"op": "set_rate", "rate": 1})"));

    // Paused: what the last tick granted is held, and idle calls grant nothing
    Control::get().onTick();
    ASSERT_TRUE(run(R"({"op": "pause"})"));
    std::this_thread::sleep_for(std::chrono::milliseconds(10));
    const std::uint64_t atPause = count.load();
    EXPECT_LT(atPause, 516u);
    for (int i = 0; i < 20; i++) {
        Control::get().onIdle();
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    EXPECT_EQ(count.load(), atPause) << "no cycles while paused";

    // Resumed: the held cycles come out spaced as they were, not in a burst, and one more
    // tick grants one tick's worth
    ASSERT_TRUE(run(R"({"op": "resume"})"));
    std::this_thread::sleep_for(std::chrono::milliseconds(3));
    EXPECT_LE(count.load() - atPause, 6u) << "about 1 per millisecond, not 16 at once";
    ASSERT_TRUE(eventually([&]() { return clock.pending() == 0; }));
    EXPECT_EQ(count.load(), 516u);
    Control::get().onTick();
    ASSERT_TRUE(eventually([&]() { return clock.pending() == 0; }));
    const std::uint64_t afterOneTick = count.load() - 516u;
    EXPECT_TRUE(afterOneTick == 15 || afterOneTick == 16);
    EXPECT_EQ(clock.overruns(), 0u);
    clock.stop();
}

TEST_F(CoreTest, ClockCyclesAreEvenlySpacedWithinATick) {
    // 125 Hz against a 10 Hz tick: 12.5 cycles per tick, 8 ms apart
    std::mutex mutex;
    std::vector<std::chrono::steady_clock::time_point> times;
    Wsts::CycleClock clock;
    ASSERT_TRUE(clock.configure(125.0, [&]() {
        std::lock_guard<std::mutex> lock(mutex);
        times.push_back(std::chrono::steady_clock::now());
    }));
    Control::get().setTickPeriod(100000000);
    clock.start();
    const auto firstTick = std::chrono::steady_clock::now();
    tickPaced(20, 100000000);
    ASSERT_TRUE(eventually([&]() { return clock.pending() == 0; }));
    clock.stop();
    ASSERT_EQ(times.size(), 250u);
    std::vector<double> gaps;
    for (std::size_t i = 1; i < times.size(); i++) {
        gaps.push_back(std::chrono::duration<double, std::milli>(times[i] - times[i - 1]).count());
    }
    std::sort(gaps.begin(), gaps.end());
    const double median = gaps[gaps.size() / 2];
    const double phase = std::chrono::duration<double, std::milli>(times[0] - firstTick).count();
    std::printf("[ clock    ] 125 Hz on a 10 Hz tick: gaps min %.2f ms, median %.2f ms, 95%% %.2f ms, max %.2f ms; "
                "first cycle %.2f ms after the first tick\n",
                gaps.front(), median, gaps[gaps.size() * 95 / 100], gaps.back(), phase);
    EXPECT_NEAR(median, 8.0, 1.0);
    EXPECT_LT(gaps[gaps.size() * 95 / 100], 16.0) << "no bursts at the tick boundaries";
    EXPECT_LT(phase, 20.0) << "cycle 0 is issued at the first tick";
}

TEST_F(CoreTest, ClockMeasuresTheTickWhenNoSourceDeclaresIt) {
    // A project tick surrogate that only calls onTick(): the period is taken from the ticks
    std::atomic<std::uint64_t> count{0};
    Wsts::CycleClock clock;
    ASSERT_TRUE(clock.configure(200.0, [&count]() { count++; }));
    clock.start();
    EXPECT_EQ(Control::get().tickPeriodNs(), 0u);
    tickPaced(26, 20000000);  // 50 Hz for about half a second
    ASSERT_TRUE(eventually([&]() { return clock.pending() == 0; }));
    EXPECT_NEAR(static_cast<double>(Control::get().tickPeriodNs()), 20000000.0, 2000000.0);
    EXPECT_NEAR(static_cast<double>(count.load()), 100.0, 12.0) << "4 cycles per tick from the second tick on";
    clock.stop();
}

TEST_F(CoreTest, SlowClockCallbackDropsCyclesInsteadOfPilingUp) {
    std::atomic<std::uint64_t> count{0};
    Wsts::CycleClock clock;
    ASSERT_TRUE(clock.configure(1000.0, [&count]() {
        count++;
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
    }));
    Control::get().setTickPeriod(15625000);
    clock.start();
    tickPaced(16, 15625000);
    EXPECT_GT(clock.overruns(), 100u);
    EXPECT_LE(clock.pending(), 64u);
    clock.stop();
    EXPECT_LT(count.load(), 40u);
}

// A deployment may keep its components in globals, as a microcontroller's does: they are destroyed when the
// process exits, after the function-local statics of this file were. A component that calls the singletons
// from its destructor (a surrogate unbinds its endpoint) must still find them.
namespace {
struct UnbindsAtExit {
    ~UnbindsAtExit() {
        Bus::get().unbind("exitEndpoint");
        (void)Wsts::Bridge::get().running();
        (void)Control::get().elapsedNs();
    }
};
UnbindsAtExit g_unbindsAtExit;  // constructed before the singletons it uses are first called
}  // namespace

TEST(Exit, SingletonsOutliveGlobalsThatUseThem) {
    EXPECT_EXIT(
        {
            Bus::get().bindByteStream("exitEndpoint", [](const Bytes&) {});
            std::exit(0);
        },
        ::testing::ExitedWithCode(0), "");
}

// ----------------------------------------------------------------------
// Signals
// ----------------------------------------------------------------------

namespace {
double signalAt(const std::string& text, double seconds) {
    Wsts::Signal signal;
    std::string error;
    EXPECT_TRUE(Wsts::Signal::parse(text, signal, error)) << error;
    return signal.at(static_cast<std::uint64_t>(seconds * 1e9 + 0.5));
}
std::string signalError(const std::string& text) {
    Wsts::StoredSignal stored;
    std::string error;
    EXPECT_FALSE(Wsts::StoredSignal::parse(text, stored, error)) << text;
    return error;
}
}  // namespace

TEST(SignalTest, FunctionsOfSimulatedTime) {
    EXPECT_DOUBLE_EQ(signalAt("sine(offset=25, amplitude=5, period=60)", 15), 30);
    EXPECT_NEAR(signalAt("sine(25, 5, 60)", 45), 20, 1e-9);
    EXPECT_DOUBLE_EQ(signalAt("square(low=0, high=1, period=2, duty=0.25)", 0.25), 1);
    EXPECT_DOUBLE_EQ(signalAt("square(low=0, high=1, period=2, duty=0.25)", 1), 0);
    EXPECT_DOUBLE_EQ(signalAt("triangle(0, 10, 4)", 1), 5);
    EXPECT_DOUBLE_EQ(signalAt("triangle(0, 10, 4)", 3), 5);
    EXPECT_DOUBLE_EQ(signalAt("sawtooth(0, 10, 4)", 3), 7.5);
    EXPECT_DOUBLE_EQ(signalAt("ramp(from=12, to=10, start=10, duration=20)", 5), 12);
    EXPECT_DOUBLE_EQ(signalAt("ramp(from=12, to=10, start=10, duration=20)", 20), 11);
    EXPECT_DOUBLE_EQ(signalAt("ramp(from=12, to=10, start=10, duration=20)", 99), 10);
    EXPECT_DOUBLE_EQ(signalAt("step(before=1, after=2, at=3)", 2.5), 1);
    EXPECT_DOUBLE_EQ(signalAt("step(before=1, after=2, at=3)", 3), 2);
    EXPECT_DOUBLE_EQ(signalAt("(t + 1) * 2 - 0x10 / 4", 3), 4);
    EXPECT_DOUBLE_EQ(signalAt("-step(at=0)", 1), -1);
}

// Random samples are a hash of the seed and the instant: the same in every run, whatever
// was read before, and the same as python/fprime_wsts/signals.py computes
TEST(SignalTest, NoiseIsDeterministic) {
    EXPECT_DOUBLE_EQ(signalAt("noise(sd=0.1, seed=3)", 1.5), signalAt("noise(sd=0.1, seed=3)", 1.5));
    EXPECT_NE(signalAt("noise(seed=3)", 1.5), signalAt("noise(seed=4)", 1.5));
    EXPECT_NEAR(signalAt("uniform(1, 2, seed=7) * 1000", 1.5), 1291.3598704631711, 1e-6);
    double sum = 0;
    for (int i = 0; i < 2000; i++) {
        const double sample = signalAt("uniform(low=-1, high=1)", i * 0.01);
        EXPECT_GE(sample, -1);
        EXPECT_LT(sample, 1);
        sum += signalAt("noise(sd=1, mean=5)", i * 0.01);
    }
    EXPECT_NEAR(sum / 2000, 5, 0.1);
}

TEST(SignalTest, Formats) {
    Wsts::StoredSignal stored;
    std::string error;
    ASSERT_TRUE(Wsts::StoredSignal::parse("step(before=-2, after=70000, at=1) as s16be", stored, error)) << error;
    EXPECT_EQ(stored.format.toBytes(stored.signal.at(0)), (std::vector<std::uint8_t>{0xFF, 0xFE}));
    EXPECT_EQ(stored.format.toBytes(stored.signal.at(1000000000ull)), (std::vector<std::uint8_t>{0x7F, 0xFF}));
    ASSERT_TRUE(Wsts::StoredSignal::parse("0x1234 + 0.4 as u16le", stored, error)) << error;
    EXPECT_TRUE(stored.signal.constant());
    EXPECT_EQ(stored.format.toBytes(stored.signal.at(0)), (std::vector<std::uint8_t>{0x34, 0x12}));
    ASSERT_TRUE(Wsts::StoredSignal::parse("-1 as s8", stored, error));
    EXPECT_EQ(stored.format.encode(-1), 0xFFu);
    EXPECT_EQ(stored.format.encode(-500), 0x80u);
    ASSERT_TRUE(Wsts::StoredSignal::parse("2.5 as u24be", stored, error));
    EXPECT_EQ(stored.format.encode(2.5), 3u);  // half away from zero
}

TEST(SignalTest, ErrorsSayWhatIsWrong) {
    EXPECT_NE(signalError("sine(1, period=0)").find("period must be greater than 0"), std::string::npos);
    EXPECT_NE(signalError("foo(1)").find("unknown function 'foo'"), std::string::npos);
    EXPECT_NE(signalError("sine(amp=1)").find("has no argument 'amp'"), std::string::npos);
    EXPECT_NE(signalError("sine(phase=1, 2)").find("positional argument"), std::string::npos);
    EXPECT_NE(signalError("sine(period=t)").find("must not depend on t"), std::string::npos);
    EXPECT_NE(signalError("1 as u12").find("unknown format"), std::string::npos);
    EXPECT_NE(signalError("(1 + 2").find("expected ')'"), std::string::npos);
}

TEST_F(CoreTest, RegisterMapI2cStoresSignals) {
    Wsts::RegisterMapI2c device;
    ASSERT_TRUE(device.set("0x10", "step(before=0x0102, after=0x0304, at=1) as u16be"));
    EXPECT_EQ(device.peekRegister(0x10), 0x01);
    EXPECT_EQ(device.peekRegister(0x11), 0x02);
    device.update(2000000000ull);
    EXPECT_EQ(device.peekRegister(0x10), 0x03);
    EXPECT_EQ(device.peekRegister(0x11), 0x04);
    // A multi-byte format needs its byte order; a one-byte one does not
    EXPECT_FALSE(device.set("0x20", "t as u16"));
    EXPECT_TRUE(device.set("0x20", "t * 10"));
    device.update(3000000000ull);
    EXPECT_EQ(device.peekRegister(0x20), 30);
    // Bytes over any byte of a signal end it
    ASSERT_TRUE(device.set("0x11", "0x55"));
    device.update(0);
    EXPECT_EQ(device.peekRegister(0x10), 0x03);
    EXPECT_EQ(device.peekRegister(0x11), 0x55);
    ASSERT_TRUE(device.pokeRegister(0x20, 7));
    device.update(9000000000ull);
    EXPECT_EQ(device.peekRegister(0x20), 7);
}

TEST_F(CoreTest, RegisterFileStoresSignals) {
    Wsts::RegisterFile block;
    ASSERT_TRUE(block.set("reg.0x8", "step(before=5, after=-1, at=1) as s16"));
    EXPECT_EQ(block.peek(0x8), 5u);
    block.update(1000000000ull);
    EXPECT_EQ(block.peek(0x8), 0xFFFFu);
    ASSERT_TRUE(block.set("reg.0xC", "sawtooth(0, 1000, 10)"));
    block.update(2500000000ull);
    EXPECT_EQ(block.peek(0xC), 250u);
    EXPECT_FALSE(block.set("reg.0x10", "t as u16be"));  // a register has no byte order
    EXPECT_FALSE(block.set("reg.0x12", "t"));           // not a register offset
    ASSERT_TRUE(block.set("reg.0xC", "9"));
    block.update(5000000000ull);
    EXPECT_EQ(block.peek(0xC), 9u);
    ASSERT_TRUE(block.set("reg.0x8", "t"));
    ASSERT_TRUE(block.poke(0x8, 3));
    block.update(5000000000ull);
    EXPECT_EQ(block.peek(0x8), 3u);
}

// What a deployment publishes with the WSTS telemetry (the channels of its models'
// registers) is called when Wsts.SimControl publishes, and forgotten on reset
// Each endpoint counts its own traffic: what flight software did, what came to it, the
// bytes each way, errors, what nothing answered, by I2C address or register offset
TEST_F(CoreTest, TrafficIsCountedPerEndpointAndAddress) {
    std::uint8_t value = 0;
    ASSERT_EQ(readRegister(0x75, value), 0);
    Bytes read(2, 0);
    EXPECT_EQ(Bus::get().i2cTransact("i2c", 0x40, Bytes{0x02}, read), 1);  // no device at 0x40
    EXPECT_EQ(Bus::get().i2cTransact("i2c", 0x40, Bytes{0x02}, read), 1);
    ASSERT_EQ(Bus::get().byteStreamSend("uart", Bytes{1, 2, 3}), 0);
    Bus::get().byteStreamInject("uart", Bytes{9, 9}, "inject");
    Bytes miso(4, 0);
    EXPECT_EQ(Bus::get().spiTransfer("spi", Bytes{0x80, 0, 0, 0}, miso), 0);  // MISO floats
    std::uint64_t word = 0;
    EXPECT_EQ(Bus::get().registerRead("fpga", 0x10, 4, word), Wsts::RegisterStatus::NO_DEVICE);
    const auto traffic = Bus::get().traffic();

    const Wsts::EndpointTraffic& i2c = traffic.at("i2c");
    EXPECT_EQ(i2c.transactions, 3u);
    EXPECT_EQ(i2c.toDevice, 3u);
    EXPECT_EQ(i2c.toFlight, 0u);
    EXPECT_EQ(i2c.bytesToDevice, 3u);
    EXPECT_EQ(i2c.bytesToFlight, 1u + 2u + 2u);
    EXPECT_EQ(i2c.errors, 2u);
    EXPECT_EQ(i2c.unanswered, 2u);
    EXPECT_EQ(i2c.byAddress.at(0x68).transactions, 1u);
    EXPECT_EQ(i2c.byAddress.at(0x68).unanswered, 0u);
    EXPECT_EQ(i2c.byAddress.at(0x40).transactions, 2u);
    EXPECT_EQ(i2c.byAddress.at(0x40).unanswered, 2u);

    const Wsts::EndpointTraffic& uart = traffic.at("uart");
    EXPECT_EQ(uart.toDevice, 1u);
    EXPECT_EQ(uart.toFlight, 1u);
    EXPECT_EQ(uart.bytesToDevice, 3u);
    EXPECT_EQ(uart.bytesToFlight, 2u);
    EXPECT_EQ(uart.unanswered, 0u) << "a byte stream may be served by a subscribed client";
    EXPECT_EQ(traffic.at("spi").unanswered, 1u);
    EXPECT_EQ(traffic.at("fpga").unanswered, 1u);
    EXPECT_EQ(traffic.at("fpga").byAddress.at(0x10).errors, 1u);

    // Faults count with the endpoint they hit, its interrupts included
    std::string error;
    ASSERT_TRUE(Control::get().execLine(R"({"op": "fault_set", "endpoint": "i2c", "kind": "error", "arg": 3})", error)) << error;
    (void)readRegister(0x75, value);
    EXPECT_EQ(Bus::get().traffic().at("i2c").faultHits, 1u);
    Control::get().reset();
    EXPECT_TRUE(Bus::get().traffic().empty());
}

TEST_F(CoreTest, UnansweredTrafficIsReportedOncePerAddress) {
    Bytes read(1, 0);
    for (int i = 0; i < 3; i++) {
        (void)Bus::get().i2cTransact("i2c", 0x40, Bytes{0}, read);
        (void)Bus::get().i2cTransact("i2c", 0x41, Bytes{0}, read);
        (void)Bus::get().i2cTransact("i2c", 0x68, Bytes{0}, read);  // answered
    }
    std::uint64_t word = 0;
    (void)Bus::get().registerRead("fpga", 0x123456789ull * 4, 4, word);
    std::vector<Wsts::SimEvent> unanswered;
    Wsts::SimEvent event;
    while (Control::get().popEvent(event)) {
        if (event.code == Wsts::SimEvent::UNANSWERED) {
            unanswered.push_back(event);
        }
    }
    ASSERT_EQ(unanswered.size(), 3u);
    EXPECT_EQ(unanswered[0].endpoint, "i2c");
    EXPECT_EQ(unanswered[0].text, "i2c");
    EXPECT_EQ(unanswered[0].a, 0x40u);
    EXPECT_EQ(unanswered[1].a, 0x41u);
    EXPECT_EQ(unanswered[2].text, "register");
    EXPECT_EQ((static_cast<std::uint64_t>(unanswered[2].b) << 32) | unanswered[2].a, 0x123456789ull * 4);
    EXPECT_EQ(std::string(unanswered[2].toJson().str("event")), "unanswered");
}

// Real time: a tick taken after the next was already due is late (the host fell behind),
// except the first one after a pause, which is behind its schedule by the pause
TEST_F(CoreTest, RealTimeCountsLateTicksButNotAfterAPause) {
    std::atomic<bool> quit{false};
    std::string error;
    auto behind = []() { return Wsts::Control::Clock::now() - std::chrono::seconds(1); };
    auto next = behind();
    ASSERT_TRUE(Control::get().awaitTick(1000, next, quit));
    EXPECT_EQ(Control::get().status().lateTicks, 0u) << "the first tick has no schedule to be behind";
    next = behind();
    ASSERT_TRUE(Control::get().awaitTick(1000, next, quit));
    EXPECT_EQ(Control::get().status().lateTicks, 1u);
    next = Wsts::Control::Clock::now() + std::chrono::milliseconds(1);
    ASSERT_TRUE(Control::get().awaitTick(1000, next, quit));
    EXPECT_EQ(Control::get().status().lateTicks, 1u) << "on time";
    ASSERT_TRUE(Control::get().execLine(R"({"op": "pause"})", error)) << error;
    next = behind();
    EXPECT_FALSE(Control::get().awaitTick(1000, next, quit));
    ASSERT_TRUE(Control::get().execLine(R"({"op": "resume"})", error)) << error;
    next = behind();
    ASSERT_TRUE(Control::get().awaitTick(1000, next, quit));
    EXPECT_EQ(Control::get().status().lateTicks, 1u) << "behind by the pause, not late";
    EXPECT_EQ(Control::get().status().toJson().num("late_ticks"), 1);
}

// A bridge client that served an I2C address and an SPI device takes only those away when
// it disconnects: another device on the same endpoint stays
TEST_F(CoreTest, BridgeClientDetachesOnlyWhatItServed) {
    Wsts::RegisterMapI2c power;
    ASSERT_TRUE(power.set("0", "0x22"));
    Bus::get().attachI2c("i2c", 0x40, &power);
    Wsts::Bridge& bridge = Wsts::Bridge::get();
    ASSERT_TRUE(bridge.start("tcp:0"));
    const int fd = ::socket(AF_INET, SOCK_STREAM, 0);
    ASSERT_GE(fd, 0);
    sockaddr_in where{};
    where.sin_family = AF_INET;
    where.sin_port = htons(static_cast<std::uint16_t>(bridge.port()));
    where.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    ASSERT_EQ(::connect(fd, reinterpret_cast<sockaddr*>(&where), sizeof(where)), 0);
    const std::string requests = R"({"op": "attach", "id": 1, "endpoint": "i2c", "kind": "i2c", "addr": 104})" "\n"
                                 R"({"op": "attach", "id": 2, "endpoint": "spi", "kind": "spi"})" "\n";
    ASSERT_EQ(::write(fd, requests.data(), requests.size()), static_cast<ssize_t>(requests.size()));
    // Both attached once both answers are back
    std::string answers;
    char chunk[512];
    while (std::count(answers.begin(), answers.end(), '\n') < 2) {
        const ssize_t n = ::read(fd, chunk, sizeof(chunk));
        ASSERT_GT(n, 0);
        answers.append(chunk, static_cast<std::size_t>(n));
    }
    ::close(fd);
    // The client is gone: 0x68 (where it stood in for the IMU) and the SPI device are gone with it
    Bytes read(1, 0);
    for (int i = 0; i < 200 && Bus::get().i2cTransact("i2c", 0x68, Bytes{0}, read) != 1; i++) {
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }
    EXPECT_EQ(Bus::get().i2cTransact("i2c", 0x68, Bytes{0}, read), 1);
    // ... and the power monitor at 0x40 still answers
    EXPECT_EQ(Bus::get().i2cTransact("i2c", 0x40, Bytes{0}, read), 0);
    EXPECT_EQ(read[0], 0x22);
    Bytes miso(1, 0xAA);
    EXPECT_EQ(Bus::get().spiTransfer("spi", Bytes{1}, miso), 0);
    EXPECT_EQ(Bus::get().traffic().at("spi").unanswered, 1u) << "no SPI device any more";
    bridge.stop();
}

TEST_F(CoreTest, TelemetrySourcesArePublishedTogether) {
    int published = 0;
    Control::get().addTelemetrySource([&published] { published++; });
    Control::get().addTelemetrySource([&published] { published += 10; });
    Control::get().publishTelemetrySources();
    EXPECT_EQ(published, 11);
    Control::get().reset();
    Control::get().publishTelemetrySources();
    EXPECT_EQ(published, 11);
}

TEST_F(CoreTest, I2cDeviceAtAnyAddressAnswersTheRest) {
    Wsts::RegisterMapI2c catchAll;
    Wsts::RegisterMapI2c own;
    ASSERT_TRUE(catchAll.set("0", "0xAA"));
    ASSERT_TRUE(own.set("0", "0xBB"));
    Bus::get().attachI2c("anyBus", Wsts::I2C_ANY_ADDRESS, &catchAll);
    Bus::get().attachI2c("anyBus", 0x40, &own);
    Bytes data(1, 0);
    EXPECT_EQ(Bus::get().i2cTransact("anyBus", 0x40, Bytes{0}, data), 0);
    EXPECT_EQ(data[0], 0xBB);
    EXPECT_EQ(Bus::get().i2cTransact("anyBus", 0x13, Bytes{0}, data), 0);
    EXPECT_EQ(data[0], 0xAA);
    EXPECT_TRUE(Bus::get().i2cPoke("anyBus", 0x13, 0, 0x77));
    EXPECT_EQ(catchAll.peekRegister(0), 0x77);
}

// ----------------------------------------------------------------------
// What a dynamics coupling reads and writes (docs/dynamics.md)
// ----------------------------------------------------------------------

TEST_F(CoreTest, ModelsAnswerTheValuesACouplingReads) {
    Wsts::ScriptedByteStream sensor;
    Wsts::RegisterFile block;
    Wsts::RmapTarget node;
    ASSERT_TRUE(sensor.set("text", "$TEMP,21.5\n"));
    ASSERT_TRUE(sensor.set("period", "20"));
    ASSERT_TRUE(imu.set("0x3B", "0x12 0x34"));
    ASSERT_TRUE(block.set("reg.0x0C", "215"));
    ASSERT_TRUE(node.set("mem.0x10", "0x2A"));
    Control& control = Control::get();
    control.addModel("sensor", &sensor);
    control.addModel("imu", &imu);
    control.addModel("block", &block);
    control.addModel("node", &node);
    std::string value;
    std::string error;
    ASSERT_TRUE(control.modelGet("sensor", "text", value, error)) << error;
    EXPECT_EQ(value, "$TEMP,21.5\n");
    ASSERT_TRUE(control.modelGet("sensor", "period", value, error));
    EXPECT_EQ(value, "20");
    ASSERT_TRUE(control.modelGet("imu", "0x3C", value, error));
    EXPECT_EQ(value, "52");
    ASSERT_TRUE(control.modelGet("block", "reg.0x0C", value, error));
    EXPECT_EQ(value, "215");
    ASSERT_TRUE(control.modelGet("node", "mem.0x10", value, error));
    EXPECT_EQ(value, "42");
    EXPECT_FALSE(control.modelGet("block", "reg.0x10", value, error)) << "not defined";
    EXPECT_NE(error.find("no value 'reg.0x10'"), std::string::npos);
    EXPECT_FALSE(control.modelGet("ghost", "x", value, error));
    EXPECT_NE(error.find("unknown model 'ghost'"), std::string::npos);
}

TEST_F(CoreTest, AReadClearsRegisterIsPeekedWithoutClearingIt) {
    Wsts::RegisterFile block;
    ASSERT_TRUE(block.set("reg.0x04", "0x5"));
    ASSERT_TRUE(block.set("rc.0x04", "1"));
    Bus::get().attachRegister("regs", &block);
    std::uint64_t value = 0;
    ASSERT_TRUE(Bus::get().registerPeek("regs", 0x04, value));
    EXPECT_EQ(value, 0x5u);
    ASSERT_TRUE(Bus::get().registerPeek("regs", 0x04, value)) << "a peek is not a flight read";
    EXPECT_EQ(value, 0x5u);
    EXPECT_FALSE(Bus::get().registerPeek("regs", 0x08, value));
    EXPECT_FALSE(Bus::get().registerPeek("nowhere", 0x04, value));
    EXPECT_EQ(Bus::get().traffic().count("regs"), 0u) << "nothing went over the bus";
}

namespace {

//! One request to the bridge on a connected socket, and its answer
JsonObj ask(int fd, const std::string& request) {
    const std::string line = request + "\n";
    EXPECT_EQ(::write(fd, line.data(), line.size()), static_cast<ssize_t>(line.size()));
    std::string answer;
    char c = 0;
    while (::read(fd, &c, 1) == 1 && c != '\n') {
        answer += c;
    }
    JsonObj parsed;
    std::string error;
    EXPECT_TRUE(parsed.parse(answer, error)) << answer;
    return parsed;
}

int connectBridge(int port) {
    const int fd = ::socket(AF_INET, SOCK_STREAM, 0);
    sockaddr_in where{};
    where.sin_family = AF_INET;
    where.sin_port = htons(static_cast<std::uint16_t>(port));
    where.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    EXPECT_EQ(::connect(fd, reinterpret_cast<sockaddr*>(&where), sizeof(where)), 0);
    return fd;
}

}  // namespace

TEST_F(CoreTest, TheBridgeReadsModelsAndRegistersAndAppliesABatch) {
    Wsts::ScriptedByteStream sensor;
    Wsts::RegisterFile block;
    ASSERT_TRUE(block.set("reg.0x0C", "215"));
    Bus::get().attachRegister("regs", &block);
    Control::get().addModel("sensor", &sensor);
    Control::get().addModel("block", &block);
    Wsts::Bridge& bridge = Wsts::Bridge::get();
    ASSERT_TRUE(bridge.start("tcp:0"));
    // After the bridge, which taps the records for its subscribers
    std::vector<JsonObj> recorded;
    Control::get().setRecordTap([&recorded](const JsonObj& line) {
        if (line.has("op")) {
            recorded.push_back(line);
        }
    });
    const int fd = connectBridge(bridge.port());

    JsonObj answer = ask(fd, R"({"id": 1, "op": "model_get", "model": "block", "key": "reg.0x0C"})");
    EXPECT_TRUE(answer.flag("ok"));
    EXPECT_EQ(answer.str("value"), "215");
    answer = ask(fd, R"({"id": 2, "op": "reg_get", "endpoint": "regs", "offset": "0xc"})");
    EXPECT_TRUE(answer.flag("ok"));
    EXPECT_EQ(answer.unum("value"), 215u);
    answer = ask(fd, R"({"id": 3, "op": "model_get", "model": "sensor", "key": "nothing"})");
    EXPECT_FALSE(answer.flag("ok", true));
    EXPECT_TRUE(recorded.empty()) << "reading is not an action";

    // Two actions in one request, each executed and recorded as if it had come by itself
    JsonObj batch;
    batch.setNum("id", 4).set("op", "batch").set(
        "actions",
        R"({"op": "model_set", "model": "sensor", "key": "text", "value": "$TEMP,30.00\n", "via": "thermal"})" "\n"
        R"({"op": "gpio_force", "endpoint": "pin", "level": true, "via": "thermal"})" "\n");
    answer = ask(fd, batch.dump());
    EXPECT_TRUE(answer.flag("ok")) << answer.str("error");
    EXPECT_EQ(answer.num("applied"), 2);
    std::string text;
    std::string error;
    ASSERT_TRUE(Control::get().modelGet("sensor", "text", text, error));
    EXPECT_EQ(text, "$TEMP,30.00\n");
    ASSERT_EQ(recorded.size(), 2u);
    EXPECT_EQ(recorded[0].str("op"), "model_set");
    EXPECT_EQ(recorded[0].str("via"), "thermal") << "the coupling's mark is kept in the recording";
    EXPECT_FALSE(recorded[0].has("id"));
    EXPECT_EQ(recorded[1].str("op"), "gpio_force");

    // A batch stops at the first action that fails, and says how many were applied
    batch.setNum("id", 5).set("actions",
                              R"({"op": "model_set", "model": "sensor", "key": "period", "value": "3"})" "\n"
                              R"({"op": "model_set", "model": "ghost", "key": "a", "value": "b"})" "\n"
                              R"({"op": "model_set", "model": "sensor", "key": "period", "value": "4"})" "\n");
    answer = ask(fd, batch.dump());
    EXPECT_FALSE(answer.flag("ok", true));
    EXPECT_EQ(answer.num("applied"), 1);
    EXPECT_NE(answer.str("error").find("action 2 of the batch"), std::string::npos) << answer.str("error");
    ASSERT_TRUE(Control::get().modelGet("sensor", "period", text, error));
    EXPECT_EQ(text, "3");
    // ... and refuses what would not stay between two ticks
    batch.setNum("id", 6).set("actions", R"({"op": "step", "ticks": 2})");
    answer = ask(fd, batch.dump());
    EXPECT_FALSE(answer.flag("ok", true));
    EXPECT_NE(answer.str("error").find("cannot be batched"), std::string::npos);
    ::close(fd);
    bridge.stop();
}

// ----------------------------------------------------------------------
// The timing of a link: baud rate, latency, collisions
// ----------------------------------------------------------------------

namespace {
//! Take ticks, once everything sent has reached the other end
void takeTicks(std::uint64_t ticks) {
    ASSERT_TRUE(Control::get().grant(ticks));
    ASSERT_TRUE(Control::get().awaitGranted(std::chrono::milliseconds(2000)));
}

//! A message from `pair.a` that has reached the other end's process
void sendAcross(LinkedPair& pair, const Bytes& data) {
    ASSERT_EQ(Bus::get().byteStreamSend("linkA", data), 0);
    ASSERT_TRUE(eventually([&]() { return pair.b.received() == pair.a.sent(); }));
}

//! The bus of three with a baud rate at every end, in lockstep, connected and one tick in
struct TimedBus : public BusOfThree {
    explicit TimedBus(const char* duplex = "half", bool collisions = true) : ticker(inLockstep(10)) {
        const std::string line = tempFile("bus.line");
        (void)std::remove(line.c_str());
        std::vector<Wsts::Model*> ends = {&master, &boards[0], &boards[1], &boards[2]};
        for (Wsts::Model* end : ends) {
            EXPECT_TRUE(end->set("baud", "1000"));  // a byte takes 10 ms
            EXPECT_TRUE(end->set("duplex", duplex));
            if (collisions) {
                EXPECT_TRUE(end->set("line", line));
            }
        }
        master.start();
        for (Wsts::LinkByteStream& board : boards) {
            board.start();
        }
        EXPECT_TRUE(eventually([&]() { return master.up() == 3 && boards[0].up() && boards[1].up() && boards[2].up(); }));
        takeTicks(1);
    }
    //! Lockstep before the ticker starts: one that is waiting for the wall clock when lockstep comes
    //! takes a tick that was not granted, and everything is a tick later in some runs
    static std::uint32_t inLockstep(std::uint32_t hz) {
        Control::get().setLockstep(true);
        return hz;
    }
    //! Everything sent so far has reached the process it was sent to
    void arrive() {
        const char* names[] = {"A", "B", "C"};
        ASSERT_TRUE(eventually([&]() {
            for (std::size_t i = 0; i < 3; i++) {
                Wsts::LinkByteStream& branch = *master.branch(names[i]);
                if (boards[i].received() != branch.sent() || branch.received() != boards[i].sent()) {
                    return false;
                }
            }
            return true;
        }));
    }
    Ticker ticker;
};
}  // namespace

TEST_F(CoreTest, ALinkThatMergesDeliversWhatHasArrivedAsOneRunOfBytes) {
    Control& control = Control::get();
    control.setLockstep(true);
    Ticker ticker(10);
    LinkedPair pair;
    std::string value;
    ASSERT_TRUE(pair.b.get("merge_messages", value));
    EXPECT_EQ(value, "false") << "messages are kept whole unless it is told otherwise";
    EXPECT_FALSE(pair.b.set("merge_messages", "yes"));
    EXPECT_FALSE(pair.b.set("read_size", "0"));
    ASSERT_TRUE(pair.b.set("read_size", "8") && pair.b.set("merge_messages", "true"));
    pair.a.start();
    pair.b.start();
    ASSERT_TRUE(eventually([&]() { return pair.a.up() && pair.b.up(); }));
    EXPECT_FALSE(pair.b.set("read_size", "16")) << "only before it starts";
    takeTicks(1);
    // Three sends before a tick: one run of 13 bytes, in reads of 8 at most, cut inside the second
    sendAcross(pair, text("first"));
    sendAcross(pair, text("second"));
    sendAcross(pair, text("3."));
    takeTicks(1);
    ASSERT_EQ(pair.sizeAtB(), 2u);
    EXPECT_EQ(pair.atB[0], text("firstsec"));
    EXPECT_EQ(pair.atB[1], text("ond3."));
    EXPECT_EQ(pair.b.received(), 3u) << "messages are counted as they were sent";
    // One in a tick is alone, and the other direction still keeps messages whole
    sendAcross(pair, text("alone"));
    takeTicks(1);
    ASSERT_EQ(pair.sizeAtB(), 3u);
    EXPECT_EQ(pair.atB[2], text("alone"));
    // Changed while it runs
    ASSERT_TRUE(pair.b.set("merge_messages", "false"));
    sendAcross(pair, text("one"));
    sendAcross(pair, text("two"));
    takeTicks(1);
    ASSERT_EQ(pair.sizeAtB(), 5u);
    EXPECT_EQ(pair.atB[4], text("two"));
}

TEST_F(CoreTest, InRealTimeALinkThatMergesLosesNoBytes) {
    LinkedPair pair;
    ASSERT_TRUE(pair.b.set("merge_messages", "true"));
    pair.a.start();
    pair.b.start();
    ASSERT_TRUE(eventually([&]() { return pair.a.up() && pair.b.up(); }));
    Bytes all;
    for (int i = 0; i < 2000; i++) {
        const Bytes message(static_cast<std::size_t>(1 + i % 90), static_cast<std::uint8_t>(i));
        all.insert(all.end(), message.begin(), message.end());
        EXPECT_EQ(Bus::get().byteStreamSend("linkA", message), 0);
    }
    Bytes got;
    ASSERT_TRUE(eventually([&]() {
        std::lock_guard<std::mutex> lock(pair.mutex);
        got.clear();
        for (const Bytes& read : pair.atB) {
            EXPECT_LE(read.size(), 1024u);
            got.insert(got.end(), read.begin(), read.end());
        }
        return got.size() >= all.size();
    }));
    EXPECT_EQ(got, all) << "in order";
}

TEST_F(CoreTest, ALinkWithABaudRateDeliversAMessageWhenItsLastByteHasArrived) {
    Control& control = Control::get();
    control.setLockstep(true);
    Ticker ticker(10);  // 100 ms ticks
    LinkedPair pair;
    ASSERT_TRUE(pair.a.set("baud", "9600") && pair.a.set("latency_ms", "60.5"));
    pair.a.start();
    pair.b.start();
    ASSERT_TRUE(eventually([&]() { return pair.a.up() && pair.b.up(); }));
    takeTicks(1);
    // At 100 ms: 48 bytes of 10 bits take 50 ms, and each message waits for the one before it
    sendAcross(pair, Bytes(48, 0x11));  // off the line at 150 ms, there at 210.5
    sendAcross(pair, Bytes(48, 0x22));  // 200, 260.5
    sendAcross(pair, Bytes(48, 0x33));  // 250, 310.5
    Wsts::LinkUse use;
    ASSERT_TRUE(pair.a.use(use));
    EXPECT_EQ(use.queueNs, 150000000u);
    EXPECT_EQ(use.busyNs, 0u);
    EXPECT_EQ(use.longestWaitNs, 100000000u);
    EXPECT_FALSE(pair.b.use(use)) << "timing is of what an end sends, and this one was given none";
    takeTicks(1);
    EXPECT_EQ(pair.sizeAtB(), 0u) << "200 ms";
    ASSERT_TRUE(pair.a.use(use));
    EXPECT_EQ(use.busyNs, 100000000u);
    takeTicks(1);
    EXPECT_EQ(pair.sizeAtB(), 2u) << "300 ms";
    takeTicks(1);
    ASSERT_EQ(pair.sizeAtB(), 3u) << "400 ms";
    EXPECT_EQ(pair.atB[2], Bytes(48, 0x33)) << "whole, and in order";
    JsonObj traffic;
    Wsts::LinkByteStream::traffic(traffic);
    EXPECT_EQ(traffic.num("link.x.busy_us", -1), 150000) << traffic.dump();
    EXPECT_EQ(traffic.num("link.x.longest_wait_us", -1), 100000) << traffic.dump();

    // Changed while it runs, from the next message on: none overtakes one sent before
    sendAcross(pair, Bytes(960, 0x44));  // 400 ms: a second
    ASSERT_TRUE(pair.a.set("baud", "0") && pair.a.set("latency_ms", "0"));
    sendAcross(pair, Bytes(1, 0x55));
    takeTicks(10);
    EXPECT_EQ(pair.sizeAtB(), 3u) << "1400 ms";
    takeTicks(1);
    ASSERT_EQ(pair.sizeAtB(), 5u);
    EXPECT_EQ(pair.atB[4], Bytes(1, 0x55));
    std::string value;
    EXPECT_TRUE(pair.a.get("baud", value) && value == "0");
    EXPECT_FALSE(pair.a.set("baud", "fast"));
    EXPECT_FALSE(pair.a.set("latency_ms", "-1"));
    EXPECT_FALSE(pair.a.set("bits_per_byte", "0"));
    EXPECT_FALSE(pair.a.set("address", "elsewhere")) << "the rest is configured before it starts";
}

TEST_F(CoreTest, ADatagramLinkAndAWireHaveTimingToo) {
    Control::get().setLockstep(true);
    Ticker ticker(10);
    DatagramPair pair;
    ASSERT_TRUE(pair.a.set("baud", "1000") && pair.a.set("bits_per_byte", "8") && pair.a.set("latency_ms", "10"));
    pair.a.start();
    pair.b.start();
    std::vector<std::uint64_t> levelAt;
    Bus::get().bindGpio("wireA", [](bool) {});
    Bus::get().bindGpio("wireB", [&](bool) { levelAt.push_back(Control::get().tick()); });
    Wsts::LinkGpio out;
    Wsts::LinkGpio in;
    const std::string path = tempFile("gpio-latency.sock");
    ASSERT_TRUE(out.set("endpoint", "wireA") && out.set("link", "wire") && out.set("role", "listen") && out.set("address", path));
    ASSERT_TRUE(in.set("endpoint", "wireB") && in.set("link", "wire") && in.set("role", "connect") && in.set("address", path));
    EXPECT_TRUE(out.set("latency_ms", "150"));
    EXPECT_FALSE(out.set("baud", "9600")) << "a wire has no rate";
    Bus::get().attachGpio("wireA", &out);
    Bus::get().attachGpio("wireB", &in);
    out.start();
    in.start();
    ASSERT_TRUE(eventually([&]() { return out.up() && in.up(); }));
    takeTicks(1);
    // Both at 100 ms. 12 bytes of 8 bits: 96 ms on the line, there at 206 ms. The level: at 250 ms
    EXPECT_EQ(Bus::get().byteStreamSend("linkA", Bytes(12, 7)), 0);
    EXPECT_EQ(Bus::get().gpioWrite("wireA", true), 0);
    ASSERT_TRUE(eventually([&]() { return pair.b.received() == 1 && in.received() == 1; }));
    takeTicks(1);
    EXPECT_EQ(pair.sizeAtB(), 0u);
    takeTicks(2);
    ASSERT_EQ(pair.sizeAtB(), 1u);
    EXPECT_EQ(pair.atBTick[0], 3u);
    EXPECT_EQ(levelAt, std::vector<std::uint64_t>{3u});
    Wsts::LinkUse use;
    ASSERT_TRUE(pair.a.use(use));
    EXPECT_EQ(use.busyNs, 96000000u);
    EXPECT_FALSE(out.use(use)) << "no line to load";
    out.stop();
    in.stop();
    Bus::get().detach("wireA");
    Bus::get().detach("wireB");
}

TEST_F(CoreTest, WhatDoesNotFitInALinksTransmitBufferIsLost) {
    Control::get().setLockstep(true);
    Ticker ticker(10);
    LinkedPair pair;
    ASSERT_TRUE(pair.a.set("baud", "1000") && pair.a.set("tx_buffer", "20"));
    pair.a.start();
    pair.b.start();
    ASSERT_TRUE(eventually([&]() { return pair.a.up() && pair.b.up(); }));
    takeTicks(1);
    sendAcross(pair, Bytes(30, 1));  // the line is idle: it goes, whatever its size
    sendAcross(pair, Bytes(10, 2));  // behind 30 bytes: lost
    EXPECT_EQ(pair.a.sent(), 1u);
    takeTicks(2);                    // 20 of the 30 are away
    sendAcross(pair, Bytes(10, 3));
    sendAcross(pair, Bytes(1, 4));   // 20 wait: no room
    Wsts::LinkUse use;
    ASSERT_TRUE(pair.a.use(use));
    EXPECT_EQ(use.lost, 2u);
    takeTicks(4);
    ASSERT_EQ(pair.sizeAtB(), 2u);
    EXPECT_EQ(pair.atB[1], Bytes(10, 3));
}

TEST_F(CoreTest, InRealTimeALinksTimingFollowsTheHostsClock) {
    LinkedPair pair;
    ASSERT_TRUE(pair.a.set("baud", "9600") && pair.a.set("latency_ms", "20"));
    pair.a.start();
    pair.b.start();
    ASSERT_TRUE(eventually([&]() { return pair.a.up() && pair.b.up(); }));
    const auto started = std::chrono::steady_clock::now();
    sendAcross(pair, Bytes(96, 1));  // 100 ms on the line
    sendAcross(pair, Bytes(96, 2));
    ASSERT_TRUE(eventually([&]() { return pair.sizeAtB() == 1; }));
    EXPECT_GE(std::chrono::steady_clock::now() - started, std::chrono::milliseconds(120));
    ASSERT_TRUE(eventually([&]() { return pair.sizeAtB() == 2; }));
    EXPECT_GE(std::chrono::steady_clock::now() - started, std::chrono::milliseconds(220));

    // Ten times faster than the wall clock: so is the line. Never slower than asked, whatever
    // the host does
    ASSERT_TRUE(run(R"({"op": "set_rate", "rate": 10})"));
    const auto faster = std::chrono::steady_clock::now();
    sendAcross(pair, Bytes(960, 3));  // a second of simulated time
    ASSERT_TRUE(eventually([&]() { return pair.sizeAtB() == 3; }));
    EXPECT_GE(std::chrono::steady_clock::now() - faster, std::chrono::milliseconds(102));
    EXPECT_LT(std::chrono::steady_clock::now() - faster, std::chrono::milliseconds(900));

    // What is on its way when lockstep begins is held for a tick, and not lost
    ASSERT_TRUE(run(R"({"op": "set_rate", "rate": 1})"));
    sendAcross(pair, Bytes(960, 4));
    Control::get().setLockstep(true);
    Ticker ticker(10);
    takeTicks(1);
    EXPECT_EQ(pair.sizeAtB(), 4u);
}

TEST_F(CoreTest, BoardsThatSendAtOnceGarbleEachOther) {
    std::vector<Bytes> heard[2];
    for (std::vector<Bytes>& run : heard) {
        TimedBus bus;
        // Both at 100 ms: A until 180 ms, B until 140 ms
        EXPECT_EQ(Bus::get().byteStreamSend("boardA", Bytes(8, 0xAA)), 0);
        EXPECT_EQ(Bus::get().byteStreamSend("boardB", Bytes(4, 0xBB)), 0);
        bus.arrive();
        takeTicks(1);
        // At 200 ms, alone
        EXPECT_EQ(Bus::get().byteStreamSend("boardC", Bytes(4, 0xCC)), 0);
        bus.arrive();
        takeTicks(1);
        run = bus.seen("master");
        ASSERT_EQ(run.size(), 3u) << "heard all the same";
        ASSERT_EQ(run[0].size(), 8u);
        ASSERT_EQ(run[1].size(), 4u);
        for (std::size_t i = 0; i < 4; i++) {
            EXPECT_NE(run[0][i], 0xAA) << i;
            EXPECT_NE(run[1][i], 0xBB) << i;
            EXPECT_EQ(run[0][4 + i], 0xAA) << "B had stopped by byte " << 4 + i;
        }
        EXPECT_EQ(run[2], Bytes(4, 0xCC));
        Wsts::LinkUse use;
        ASSERT_TRUE(bus.master.branch("A")->use(use));
        EXPECT_EQ(use.collisions, 1u);
        ASSERT_TRUE(bus.master.branch("C")->use(use));
        EXPECT_EQ(use.collisions, 0u);
        bus.master.stop();
        Control::get().reset();
    }
    EXPECT_EQ(heard[0], heard[1]) << "into the same bytes in every run";
}

TEST_F(CoreTest, OnAHalfDuplexBusTheMasterCollidesWithABoard) {
    TimedBus bus;
    EXPECT_EQ(Bus::get().byteStreamSend("master", Bytes(4, 0x11)), 0);
    EXPECT_EQ(Bus::get().byteStreamSend("boardA", Bytes(4, 0xAA)), 0);
    // Behind the first, from 140 ms: the line is free by then
    EXPECT_EQ(Bus::get().byteStreamSend("master", Bytes(4, 0x22)), 0);
    bus.arrive();
    takeTicks(1);
    for (const char* board : {"boardA", "boardB", "boardC"}) {
        const std::vector<Bytes> seen = bus.seen(board);
        ASSERT_EQ(seen.size(), 2u) << board;
        EXPECT_NE(seen[0], Bytes(4, 0x11)) << board;
        EXPECT_EQ(seen[1], Bytes(4, 0x22)) << board;
    }
    EXPECT_EQ(bus.seen("boardB")[0], bus.seen("boardC")[0]) << "one line: they hear the same";
    ASSERT_EQ(bus.count("master"), 1u);
    EXPECT_NE(bus.seen("master")[0], Bytes(4, 0xAA));
}

TEST_F(CoreTest, OnAFullDuplexBusOnlyBoardsCollide) {
    TimedBus bus("full");
    EXPECT_EQ(Bus::get().byteStreamSend("master", Bytes(4, 0x11)), 0);
    EXPECT_EQ(Bus::get().byteStreamSend("boardA", Bytes(4, 0xAA)), 0);
    bus.arrive();
    takeTicks(1);
    EXPECT_EQ(bus.seen("boardB").at(0), Bytes(4, 0x11));
    EXPECT_EQ(bus.seen("boardA").at(0), Bytes(4, 0x11));
    EXPECT_EQ(bus.seen("master").at(0), Bytes(4, 0xAA));
    EXPECT_EQ(Bus::get().byteStreamSend("boardA", Bytes(4, 0xAA)), 0);
    EXPECT_EQ(Bus::get().byteStreamSend("boardB", Bytes(4, 0xBB)), 0);
    bus.arrive();
    takeTicks(1);
    EXPECT_NE(bus.seen("master").at(1), Bytes(4, 0xAA));
}

TEST_F(CoreTest, ABusWithoutALineHasTimingAndNoCollisions) {
    TimedBus bus("half", false);
    EXPECT_EQ(Bus::get().byteStreamSend("boardA", Bytes(8, 0xAA)), 0);
    EXPECT_EQ(Bus::get().byteStreamSend("boardB", Bytes(12, 0xBB)), 0);
    bus.arrive();
    takeTicks(1);
    ASSERT_EQ(bus.count("master"), 1u) << "B's ends at 220 ms";
    takeTicks(1);
    EXPECT_EQ(bus.seen("master")[0], Bytes(8, 0xAA));
    EXPECT_EQ(bus.seen("master")[1], Bytes(12, 0xBB));
}

// A delay that ends between the grant of a tick and its start: the other elements may be taking
// the same instant already, so what is sent then is stamped with it (a receiver due at that
// instant does not take it, whichever process gets there first)
TEST_F(CoreTest, InLockstepWhatIsSentAsAGrantedTickBeginsIsStampedWithItsTime) {
    Control& control = Control::get();
    control.setLockstep(true);
    Ticker ticker(10);
    takeTicks(1);
    std::atomic<std::uint64_t> stamped{0};
    std::thread task([&]() {
        Wsts::Activity::get().setTaskThread();
        Wsts::Activity::get().enter(Wsts::Activity::TASK_RANK);
        if (control.delay(30000000)) {
            stamped = control.sendTimeNs();
        }
        Wsts::Activity::get().leave();
    });
    std::this_thread::sleep_for(std::chrono::milliseconds(50));  // asked for between two ticks
    takeTicks(1);
    task.join();
    EXPECT_EQ(stamped.load(), 200000000u) << "ended at 130 ms, as tick 2 was granted";
    EXPECT_EQ(control.sendTimeNs(), 200000000u);
}

// In lockstep what flight software sends while an action is applied, between two ticks, is
// stamped with the time of the next tick, the one the action is recorded in: a receiver due at
// that tick does not take it, its tick after does. Whichever process gets there first, the
// same (docs/darts.md, phase 0).
TEST_F(CoreTest, InLockstepWhatALinkSendsDuringAnActionArrivesAtTheTickAfterIt) {
    Control& control = Control::get();
    control.setLockstep(true);
    Ticker ticker(10);  // 100 ms ticks
    std::mutex mutex;
    std::vector<std::pair<std::uint64_t, bool>> atB;  // (tick, level)
    Bus::get().bindGpio("linkA", [](bool) {});
    Bus::get().bindGpio("linkB", [&](bool level) {
        std::lock_guard<std::mutex> lock(mutex);
        atB.emplace_back(Control::get().tick(), level);
    });
    const std::string path = tempFile("gpio-stamp.sock");
    Wsts::LinkGpio a;
    Wsts::LinkGpio b;
    ASSERT_TRUE(a.set("endpoint", "linkA") && a.set("link", "stamp") && a.set("role", "listen") && a.set("address", path));
    ASSERT_TRUE(b.set("endpoint", "linkB") && b.set("link", "stamp") && b.set("role", "connect") && b.set("address", path));
    Bus::get().attachGpio("linkA", &a);
    Bus::get().attachGpio("linkB", &b);
    a.start();
    b.start();
    ASSERT_TRUE(eventually([&]() { return a.up() && b.up(); }));
    ASSERT_TRUE(control.grant(1));
    ASSERT_TRUE(control.awaitGranted(std::chrono::milliseconds(2000)));
    EXPECT_EQ(control.sendTimeNs(), control.elapsedNs()) << "no action under way";

    {
        Control::ActionGate gate;  // as an action from outside: between ticks 1 and 2
        EXPECT_EQ(control.sendTimeNs(), 200000000u) << "the time of tick 2, which the action is recorded in";
        EXPECT_EQ(Bus::get().gpioWrite("linkA", true), 0);
    }
    EXPECT_EQ(control.sendTimeNs(), 100000000u);
    ASSERT_TRUE(eventually([&]() { return b.received() == 1; }));
    // The conductor read A's count before the action: tick 2 does not wait for it, and does
    // not take it although it is there
    b.expect(0);
    ASSERT_TRUE(control.grant(1));
    ASSERT_TRUE(control.awaitGranted(std::chrono::milliseconds(2000)));
    {
        std::lock_guard<std::mutex> lock(mutex);
        EXPECT_TRUE(atB.empty()) << "sent during the action: not before tick 2's time";
    }
    b.expect(1);
    ASSERT_TRUE(control.grant(1));
    ASSERT_TRUE(control.awaitGranted(std::chrono::milliseconds(2000)));
    {
        std::lock_guard<std::mutex> lock(mutex);
        ASSERT_EQ(atB.size(), 1u);
        EXPECT_EQ(atB[0], std::make_pair(std::uint64_t{3}, true)) << "at the tick after the action's";
    }
    // Sent in a tick, as before: at the receiver's next tick
    a.expect(0);
    EXPECT_EQ(Bus::get().gpioWrite("linkA", false), 0);  // stamped with tick 3's time
    ASSERT_TRUE(eventually([&]() { return b.received() == 2; }));
    b.expect(2);
    ASSERT_TRUE(control.grant(1));
    ASSERT_TRUE(control.awaitGranted(std::chrono::milliseconds(2000)));
    {
        std::lock_guard<std::mutex> lock(mutex);
        ASSERT_EQ(atB.size(), 2u);
        EXPECT_EQ(atB[1], std::make_pair(std::uint64_t{4}, false));
    }
    control.setLockstep(false);
    a.stop();
    b.stop();
    Bus::get().detach("linkA");
    Bus::get().detach("linkB");
}

// R1 (docs/darts.md): a plant's actions applied before the grant, as a batch, and its queries
// answered after the tick, in one round trip
TEST_F(CoreTest, TheBridgeCarriesAPlantsExchangeInAGrant) {
    Control& control = Control::get();
    Wsts::ScriptedByteStream sensor;
    Wsts::RegisterFile block;
    ASSERT_TRUE(block.set("reg.0x0C", "215"));
    Bus::get().attachRegister("regs", &block);
    Control::get().addModel("sensor", &sensor);
    Control::get().addModel("block", &block);
    Bus::get().bindGpio("pin", [](bool) {});
    Wsts::Bridge& bridge = Wsts::Bridge::get();
    ASSERT_TRUE(bridge.start("tcp:0"));
    std::vector<JsonObj> recorded;
    Control::get().setRecordTap([&recorded](const JsonObj& line) {
        if (line.has("op")) {
            recorded.push_back(line);
        }
    });
    const int fd = connectBridge(bridge.port());
    JsonObj answer = ask(fd, R"({"id": 0, "op": "status"})");
    EXPECT_TRUE(answer.flag("exchange_in_grant")) << "the conductor asks separately an element that does not say so";
    answer = ask(fd, R"({"id": 1, "op": "advance", "ticks": 1})");
    EXPECT_FALSE(answer.flag("ok", true)) << "not in lockstep";
    control.setLockstep(true);
    Ticker ticker(10);
    EXPECT_EQ(Bus::get().gpioWrite("pin", true), 0);  // what flight software drives

    JsonObj exchange;
    exchange.setNum("id", 2).set("op", "advance").setNum("ticks", 1)
        .set("actions",
             R"({"op": "model_set", "model": "sensor", "key": "text", "value": "$TEMP,30.00\n", "via": "thermal"})" "\n"
             R"({"op": "model_set", "model": "block", "key": "reg.0x0C", "value": "300", "via": "thermal"})" "\n")
        .set("queries",
             R"({"op": "model_get", "model": "block", "key": "reg.0x0C"})" "\n"
             R"({"op": "reg_get", "endpoint": "regs", "offset": "0xc"})" "\n"
             R"({"op": "gpio_get", "endpoint": "pin"})" "\n");
    answer = ask(fd, exchange.dump());
    ASSERT_TRUE(answer.flag("ok")) << answer.str("error");
    EXPECT_TRUE(answer.flag("done"));
    EXPECT_EQ(answer.num("tick"), 1);
    EXPECT_EQ(answer.num("applied"), 2);
    EXPECT_EQ(answer.str("query.0"), "300") << "read after the actions and the tick";
    EXPECT_EQ(answer.unum("query.1"), 300u);
    EXPECT_TRUE(answer.flag("query.2"));
    ASSERT_EQ(recorded.size(), 2u) << "each action recorded as if it had come alone; queries are not";
    EXPECT_EQ(recorded[0].str("via"), "thermal");
    EXPECT_EQ(recorded[0].num("tick"), 1) << "in the tick it was granted with";

    // A plain grant says it could have taken actions: the conductor knows the element can
    answer = ask(fd, R"({"id": 3, "op": "advance", "ticks": 1})");
    ASSERT_TRUE(answer.flag("ok")) << answer.str("error");
    EXPECT_EQ(answer.num("applied", -1), 0);
    EXPECT_EQ(control.tick(), 2u);

    // Checked before anything is applied or granted
    answer = ask(fd, R"({"id": 4, "op": "advance", "ticks": 1, "queries": "{\"op\": \"gpio_force\", \"endpoint\": \"pin\"}"})");
    EXPECT_FALSE(answer.flag("ok", true));
    EXPECT_NE(answer.str("error").find("not a query"), std::string::npos) << answer.str("error");
    answer = ask(fd, R"({"id": 5, "op": "advance", "ticks": 1, "actions": "{\"op\": \"step\", \"ticks\": 1}"})");
    EXPECT_FALSE(answer.flag("ok", true));
    EXPECT_NE(answer.str("error").find("cannot be batched"), std::string::npos) << answer.str("error");
    // An action that fails: those before it stay applied, and no tick is granted
    exchange.setNum("id", 6).set("actions",
                                 R"({"op": "model_set", "model": "block", "key": "reg.0x0C", "value": "301"})" "\n"
                                 R"({"op": "model_set", "model": "ghost", "key": "a", "value": "b"})" "\n");
    answer = ask(fd, exchange.dump());
    EXPECT_FALSE(answer.flag("ok", true));
    EXPECT_EQ(answer.num("applied"), 1);
    EXPECT_EQ(control.tick(), 2u) << "nothing granted";
    EXPECT_EQ(recorded.size(), 3u);
    // A query that fails is found after the tick: it is taken, and the error says so
    exchange.setNum("id", 7).set("actions", "").set("queries", R"({"op": "model_get", "model": "ghost", "key": "a"})");
    answer = ask(fd, exchange.dump());
    EXPECT_FALSE(answer.flag("ok", true));
    EXPECT_NE(answer.str("error").find("after the tick"), std::string::npos) << answer.str("error");
    EXPECT_EQ(control.tick(), 3u);

    control.setLockstep(false);
    ::close(fd);
    bridge.stop();
}

// The ground element of a system forwards actions for another element to that element's bridge
TEST_F(CoreTest, AnElementClientAppliesActionsThroughAnotherElementsBridge) {
    EXPECT_EQ(Wsts::ElementClient::addressIn("cdh=tcp:50100,sensor=unix:/tmp/s", "sensor"), "unix:/tmp/s");
    EXPECT_EQ(Wsts::ElementClient::addressIn("cdh=tcp:50100,sensor=unix:/tmp/s", "cdh"), "tcp:50100");
    EXPECT_EQ(Wsts::ElementClient::addressIn("cdh=tcp:50100", "sensor"), "");
    EXPECT_EQ(Wsts::ElementClient::addressIn("", "sensor"), "");

    Wsts::ScriptedByteStream sensor;
    Control::get().addModel("sensor", &sensor);
    JsonObj action;
    action.set("op", "model_set").set("model", "sensor").set("key", "period").set("value", "7");
    JsonObj answer;
    std::string error;
    {
        Wsts::ElementClient nowhere("other", "none");
        EXPECT_FALSE(nowhere.request(action, answer, error));
        EXPECT_NE(error.find("has no bridge"), std::string::npos) << error;
    }

    Wsts::Bridge& bridge = Wsts::Bridge::get();
    ASSERT_TRUE(bridge.start("tcp:0"));
    // After the bridge, which taps the records for its subscribers
    std::vector<JsonObj> recorded;
    Control::get().setRecordTap([&recorded](const JsonObj& line) {
        if (line.has("op")) {
            recorded.push_back(line);
        }
    });
    Wsts::ElementClient client("sensor", "tcp:127.0.0.1:" + std::to_string(bridge.port()));
    ASSERT_TRUE(client.request(action, answer, error)) << error;
    std::string value;
    ASSERT_TRUE(Control::get().modelGet("sensor", "period", value, error));
    EXPECT_EQ(value, "7");
    ASSERT_EQ(recorded.size(), 1u) << "recorded where it is applied, as any client's action";
    EXPECT_EQ(recorded[0].str("op"), "model_set");

    // The element's own refusal comes back as the error
    action.set("model", "ghost");
    EXPECT_FALSE(client.request(action, answer, error));
    EXPECT_NE(error.find("unknown model 'ghost'"), std::string::npos) << error;
    // Queries too, on the same connection
    JsonObj query;
    query.set("op", "model_get").set("model", "sensor").set("key", "period");
    ASSERT_TRUE(client.request(query, answer, error)) << error;
    EXPECT_EQ(answer.str("value"), "7");

    // A bridge that goes away is an error, and the next request connects again
    bridge.stop();
    EXPECT_FALSE(client.request(query, answer, error));
    ASSERT_TRUE(bridge.start("tcp:0"));
    Wsts::ElementClient again("sensor", "tcp:" + std::to_string(bridge.port()));
    ASSERT_TRUE(again.request(query, answer, error)) << error;
    bridge.stop();
}

// ----------------------------------------------------------------------
// Reboots (Boot.hpp). Two boots of one computer, one after the other, in this process: reset() is
// the power going, and what the next one takes over comes from the files alone
// ----------------------------------------------------------------------

namespace {
using Wsts::Boot;

struct BootFiles {
    BootFiles() : path(tempFile("boot.state")) { this->remove(); }
    ~BootFiles() { this->remove(); }
    void remove() {
        std::remove(path.c_str());
        std::remove((path + ".kept").c_str());
        std::remove((path + ".devices").c_str());
    }
    std::string path;
};

//! What Runtime::start does for a later boot
void bootAgain(const BootFiles& files, std::uint64_t number, std::uint64_t tick, bool clockEpoch = false) {
    Control::get().reset();
    ASSERT_TRUE(Boot::get().open(files.path, number, "test"));
    Control::get().resumeRun(tick, clockEpoch);
    Control::get().resumeWorld();
}

std::size_t keptLines(const BootFiles& files) {
    std::ifstream file(files.path + ".kept");
    std::string line;
    std::size_t count = 0;
    while (std::getline(file, line)) {
        count++;
    }
    return count;
}
}  // namespace

TEST_F(CoreTest, ALaterBootGoesOnWhereTheRunIs) {
    BootFiles files;
    Control& control = Control::get();
    ASSERT_TRUE(Boot::get().open(files.path, 1, ""));
    EXPECT_TRUE(Boot::get().supervised());
    ASSERT_TRUE(run(R"({"op": "set_rate", "rate": 2.5})"));
    control.setTickPeriod(50000000);
    for (int i = 0; i < 7; i++) {
        control.onTick();
    }
    ASSERT_TRUE(run(R"({"op": "reboot", "cause": "watchdog"})"));
    EXPECT_EQ(control.status().reboot, "watchdog");
    EXPECT_STREQ(Boot::get().page().rebootCause, "watchdog");
    EXPECT_EQ(Boot::get().page().tick.load(), 7u);

    bootAgain(files, 2, 27);
    EXPECT_EQ(control.tick(), 27u);
    EXPECT_EQ(control.status().boot, 2u);
    EXPECT_TRUE(control.status().reboot.empty()) << "it has been done";
    EXPECT_DOUBLE_EQ(control.status().rate, 2.5);
    EXPECT_FALSE(control.paused());
    control.onTick();
    EXPECT_EQ(control.tick(), 28u);

    // A pause outlives a reboot too
    ASSERT_TRUE(run(R"({"op": "pause"})"));
    bootAgain(files, 3, 40);
    EXPECT_TRUE(control.paused());
}

TEST_F(CoreTest, ALaterBootTakesTheRestOfAStep) {
    BootFiles files;
    Control& control = Control::get();
    ASSERT_TRUE(Boot::get().open(files.path, 1, ""));
    control.setStepped(true);
    ASSERT_TRUE(run(R"({"op": "pause"})"));
    ASSERT_TRUE(run(R"({"op": "step", "ticks": 100})"));
    bootAgain(files, 2, 60);
    EXPECT_TRUE(control.stepped());
    EXPECT_FALSE(control.paused()) << "forty more to take";
    bootAgain(files, 3, 130);
    EXPECT_TRUE(control.paused()) << "the step ended while the computer was down";
    control.setStepped(false);
}

TEST_F(CoreTest, FaultsAndValuesSetFromOutsideOutliveAReboot) {
    BootFiles files;
    Bus& bus = Bus::get();
    ASSERT_TRUE(Boot::get().open(files.path, 1, ""));
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "uart", "kind": "drop"})"));
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "i2c", "kind": "error", "arg": 3, "count": 5})"));
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "pin", "kind": "stuck", "ticks": 10})"));
    ASSERT_TRUE(run(R"({"op": "gpio_force", "endpoint": "pin", "level": false})"));
    ASSERT_TRUE(run(R"({"op": "gpio_force", "endpoint": "pin", "level": true})"));
    ASSERT_TRUE(run(R"({"op": "i2c_reg_set", "endpoint": "i2c", "addr": 104, "reg": 9, "value": 66})"));
    // What a plant gives comes again by itself
    ASSERT_TRUE(run(R"({"op": "i2c_reg_set", "endpoint": "i2c", "addr": 104, "reg": 10, "value": 7, "via": "plant"})"));
    std::uint8_t value = 0;
    EXPECT_EQ(readRegister(9, value), 3);  // one of the five
    ASSERT_TRUE(run(R"({"op": "fault_clear", "endpoint": "uart"})"));

    // The device registers are those of a device that has just been switched on
    Wsts::RegisterMapI2c fresh;
    Control::get().reset();
    bus.bindGpio("pin", [this](bool level) { edges.push_back(level); });
    bus.attachI2c("i2c", 0x68, &fresh);
    edges.clear();
    ASSERT_TRUE(Boot::get().open(files.path, 2, "test"));
    Control::get().resumeRun(20, false);
    Control::get().resumeWorld();
    std::vector<Wsts::Fault> faults = bus.faults();
    ASSERT_EQ(faults.size(), 1u) << "one was cleared, and one has worn off";
    EXPECT_EQ(faults[0].endpoint, "i2c");
    EXPECT_EQ(faults[0].arg, 3u);
    EXPECT_EQ(faults[0].count, 4u) << "as many as were left";
    EXPECT_EQ(edges, std::vector<bool>{true}) << "the last level, once";
    ASSERT_TRUE(run(R"({"op": "fault_clear", "endpoint": "*"})"));
    EXPECT_EQ(readRegister(9, value), 0);
    EXPECT_EQ(value, 66);
    EXPECT_EQ(readRegister(10, value), 0);
    EXPECT_EQ(value, 0);
    EXPECT_EQ(Boot::get().takeKept().size(), 2u) << "and they are kept for the next boot";
}

TEST_F(CoreTest, WhatIsKeptIsNotKeptTwice) {
    BootFiles files;
    ASSERT_TRUE(Boot::get().open(files.path, 1, ""));
    for (int i = 0; i < 3; i++) {
        ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "uart", "kind": "drop"})"));
    }
    ASSERT_TRUE(run(R"({"op": "fault_clear", "endpoint": "uart"})"));
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "i2c", "kind": "error", "arg": 1})"));  // the fourth
    for (std::uint64_t boot = 2; boot < 6; boot++) {
        // Its number starts again from 1 with each process: the old one must be gone
        bootAgain(files, boot, 10 * boot);
        EXPECT_EQ(Bus::get().faults().size(), 1u) << "boot " << boot;
        EXPECT_EQ(keptLines(files), 1u) << "boot " << boot;
    }
    // A line cut off as the computer went down is passed over
    {
        std::ofstream file(files.path + ".kept", std::ios::app);
        file << R"({"op": "gpio_force", "endpo)";
    }
    bootAgain(files, 6, 100);
    EXPECT_EQ(Bus::get().faults().size(), 1u);
}

TEST_F(CoreTest, AScenarioGoesOnAfterAReboot) {
    BootFiles files;
    const std::string path = tempFile("reboot-scenario.jsonl");
    {
        std::ofstream file(path);
        file << R"({"tick": 2, "op": "inject_bytes", "endpoint": "uart", "text": "before"})" << "\n"
             << R"({"tick": 5, "op": "inject_bytes", "endpoint": "uart", "text": "lost"})" << "\n"
             << R"({"tick": 6, "op": "gpio_force", "endpoint": "pin", "level": true})" << "\n"
             << R"({"tick": 7, "op": "fault_set", "endpoint": "i2c", "kind": "error", "arg": 2})" << "\n"
             << R"({"tick": 7, "op": "fault_set", "endpoint": "uart", "kind": "delay", "arg": 2, "ticks": 2})" << "\n"
             << R"({"tick": 7, "op": "fault_set", "endpoint": "task:late", "kind": "slow", "arg": 2, "ticks": 9})" << "\n"
             << R"({"tick": 12, "op": "inject_bytes", "endpoint": "uart", "text": "after"})" << "\n";
    }
    Control& control = Control::get();
    ASSERT_TRUE(Boot::get().open(files.path, 1, ""));
    ASSERT_TRUE(run(R"({"op": "scenario_load", "path": ")" + path + R"("})"));
    ASSERT_TRUE(run(R"({"op": "scenario_start"})"));
    for (int i = 0; i < 4; i++) {
        control.onTick();
    }
    EXPECT_EQ(received, std::vector<Bytes>{text("before")});

    received.clear();
    edges.clear();
    control.reset();
    Bus::get().bindByteStream("uart", [this](const Bytes& data) { received.push_back(data); });
    Bus::get().bindGpio("pin", [this](bool level) { edges.push_back(level); });
    Bus::get().attachI2c("i2c", 0x68, &imu);
    ASSERT_TRUE(Boot::get().open(files.path, 2, "test"));
    control.resumeRun(10, false);
    control.resumeWorld();
    EXPECT_EQ(edges, std::vector<bool>{true}) << "set while it was down";
    const std::vector<Wsts::Fault> faults = Bus::get().faults();
    ASSERT_EQ(faults.size(), 2u) << "one would have worn off by now";
    EXPECT_EQ(faults[1].endpoint, "task:late") << "a task that has not started yet";
    EXPECT_EQ(faults[1].expireTick, 16u);
    EXPECT_EQ(control.status().scenarioState, Wsts::ScenarioState::RUNNING);
    for (int i = 0; i < 4; i++) {
        control.onTick();
    }
    EXPECT_EQ(received, std::vector<Bytes>{text("after")}) << "what was sent to nobody is lost";
    EXPECT_EQ(control.status().scenarioState, Wsts::ScenarioState::COMPLETED);

    // One that has nothing left to do completes with the first tick
    ASSERT_TRUE(run(R"({"op": "scenario_start"})"));
    bootAgain(files, 3, 40);
    EXPECT_EQ(control.status().scenarioState, Wsts::ScenarioState::RUNNING);
    control.onTick();
    EXPECT_EQ(control.status().scenarioState, Wsts::ScenarioState::COMPLETED);
    std::remove(path.c_str());
}

TEST_F(CoreTest, OnlyAWatchdogThatIsOnWatches) {
    Wsts::Watchdog pin;
    EXPECT_TRUE(pin.watches()) << "a second unless it is told otherwise";
    ASSERT_TRUE(pin.set("timeout_ms", "0"));
    EXPECT_FALSE(pin.watches());
    ASSERT_TRUE(pin.set("timeout_ms", "500"));
    ASSERT_TRUE(pin.set("first_ms", "0"));
    EXPECT_FALSE(pin.watches()) << "it starts with the first service";
    pin.onWrite(true);
    EXPECT_TRUE(pin.watches());
    Wsts::RegisterFile fpga;
    EXPECT_FALSE(fpga.watches());
    ASSERT_TRUE(fpga.set("watchdog.timeout_ms", "500"));
    EXPECT_TRUE(fpga.watches());
    EXPECT_FALSE(Wsts::RegisterMapI2c().watches());

    Control::HungTask what = Control::HungTask::WATCHDOG;
    EXPECT_TRUE(Control::parseHungTask("go_on", what));
    EXPECT_EQ(what, Control::HungTask::GO_ON);
    EXPECT_FALSE(Control::parseHungTask("kill", what));
}

TEST_F(CoreTest, AJournalGivesEachBootWhatItWasGiven) {
    // The recordings of a run's boots, one after the other (docs/snapshots.md)
    BootFiles files;
    const std::string path = tempFile("journal-boots.jsonl");
    {
        std::ofstream file(path);
        file << R"({"tick": 2, "op": "inject_bytes", "endpoint": "uart", "text": "one"})" << "\n"
             << R"({"tick": 4, "op": "gpio_force", "endpoint": "pin", "level": true})" << "\n"
             << R"({"tick": 5, "op": "inject_bytes", "endpoint": "uart", "text": "too late"})" << "\n"
             << R"({"op": "boot", "boot": 2})" << "\n"
             << R"({"tick": 3, "op": "gpio_force", "endpoint": "pin", "level": true, "src": "kept"})" << "\n"
             << R"({"tick": 5, "op": "inject_bytes", "endpoint": "uart", "text": "two"})" << "\n";
    }
    Control& control = Control::get();
    control.setStepped(true);
    ASSERT_TRUE(Boot::get().open(files.path, 1, ""));
    ASSERT_TRUE(run(R"({"op": "scenario_load", "path": ")" + path + R"(", "mode": "journal"})"));
    EXPECT_EQ(control.status().scenarioSteps, 4u) << "what is kept for a boot comes from the boot before it";
    ASSERT_TRUE(run(R"({"op": "scenario_start"})"));
    {
        Ticker ticker(10);
        ASSERT_TRUE(eventually([&control]() { return control.tick() >= 4; }));
    }
    EXPECT_EQ(received.front(), text("one"));

    received.clear();
    edges.clear();
    control.reset();
    Bus::get().bindByteStream("uart", [this](const Bytes& data) { received.push_back(data); });
    Bus::get().bindGpio("pin", [this](bool level) { edges.push_back(level); });
    ASSERT_TRUE(Boot::get().open(files.path, 2, "test"));
    control.resumeRun(3, false);
    control.resumeWorld();
    EXPECT_EQ(edges, std::vector<bool>{true}) << "kept, and given once";
    EXPECT_TRUE(control.status().scenarioState == Wsts::ScenarioState::RUNNING);
    {
        Ticker ticker(10);
        ASSERT_TRUE(eventually([&control]() { return control.status().scenarioState == Wsts::ScenarioState::COMPLETED; }));
    }
    EXPECT_EQ(received, std::vector<Bytes>{text("two")}) << "not what the last boot did not get to";
    control.setStepped(false);
    std::remove(path.c_str());
}

TEST_F(CoreTest, AJournalWaitsForTheConductorToTellOfAPeer) {
    const std::string path = tempFile("journal-peer.jsonl");
    {
        std::ofstream file(path);
        file << R"({"tick": 2, "op": "inject_bytes", "endpoint": "uart", "text": "before"})" << "\n"
             << R"({"tick": 2, "op": "link_peer", "link": "hub", "state": "down"})" << "\n"
             << R"({"tick": 2, "op": "inject_bytes", "endpoint": "uart", "text": "after"})" << "\n";
    }
    Control& control = Control::get();
    ASSERT_TRUE(run(R"({"op": "set_stepped", "stepped": true, "lockstep": true})"));
    // In any other scenario nobody would tell
    ASSERT_TRUE(run(R"({"op": "scenario_load", "path": ")" + path + R"("})"));
    EXPECT_EQ(control.status().scenarioSteps, 2u);
    ASSERT_TRUE(run(R"({"op": "scenario_load", "path": ")" + path + R"(", "mode": "journal"})"));
    EXPECT_EQ(control.status().scenarioSteps, 3u);
    ASSERT_TRUE(run(R"({"op": "scenario_start"})"));
    Ticker ticker(10);
    ASSERT_TRUE(control.grant(1));
    ASSERT_TRUE(control.awaitGranted(std::chrono::milliseconds(2000)));
    ASSERT_TRUE(eventually([this]() { return received.size() == 1; }));
    std::this_thread::sleep_for(std::chrono::milliseconds(60));
    EXPECT_EQ(received, std::vector<Bytes>{text("before")});
    EXPECT_EQ(control.status().scenarioStep, 1u);
    EXPECT_FALSE(control.status().scenarioDue) << "it waits, and the conductor may go on";
    control.linkPeer("hub", "up");  // not what it waits for
    control.linkPeer("other", "down");
    EXPECT_EQ(control.status().scenarioStep, 1u);
    control.linkPeer("hub", "down");
    ASSERT_TRUE(eventually([&control]() { return control.status().scenarioState == Wsts::ScenarioState::COMPLETED; }));
    EXPECT_EQ(received, (std::vector<Bytes>{text("before"), text("after")}));
    EXPECT_EQ(control.tick(), 1u);
    ASSERT_TRUE(run(R"({"op": "set_stepped", "stepped": false})"));
    std::remove(path.c_str());
}

TEST_F(CoreTest, ActionsUnderOneGateAreRecordedTogether) {
    const std::string path = tempFile("together.jsonl");
    ASSERT_TRUE(run(R"({"op": "record_start", "path": ")" + path + R"("})"));
    Control::get().setStepped(true);
    for (int i = 0; i < 2; i++) {
        Control::ActionGate gate;
        ASSERT_TRUE(run(R"({"id": 7, "op": "gpio_force", "endpoint": "pin", "level": true})"));
        // One replayed from a recording says how it is applied now
        ASSERT_TRUE(run(R"({"op": "gpio_force", "endpoint": "pin", "level": false, "together": true})"));
    }
    ASSERT_TRUE(run(R"({"op": "record_stop"})"));
    Control::get().setStepped(false);
    std::vector<bool> together;
    std::ifstream file(path);
    for (std::string line; std::getline(file, line);) {
        if (line.find("gpio_force") != std::string::npos) {
            together.push_back(line.find(R"("together":true)") != std::string::npos);
            EXPECT_EQ(line.find(R"("id")"), std::string::npos) << "the number of a client's request: " << line;
        }
    }
    EXPECT_EQ(together, (std::vector<bool>{false, true, false, true}));
    std::remove(path.c_str());
}

TEST_F(CoreTest, ABootThatIsHeldTakesNoTickUntilItIsLetGo) {
    Control& control = Control::get();
    control.setStepped(true);
    control.hold();
    Ticker ticker(10);
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
    EXPECT_EQ(control.tick(), 0u);
    control.go();
    EXPECT_TRUE(eventually([&control]() { return control.tick() > 2; }));
    control.setStepped(false);
}

TEST_F(CoreTest, FlightClockKeepsGoingOverARebootOrStartsAgain) {
    BootFiles files;
    Control& control = Control::get();
    ASSERT_TRUE(Boot::get().open(files.path, 1, ""));
    control.setStepped(true);
    control.setEpoch(1000);
    control.setTickPeriod(100000000);
    control.onTick();
    control.setFlightTimeNs(5000ull * 1000000000ull);  // flight software sets its clock at 0.1 s
    control.reset();
    ASSERT_TRUE(Boot::get().open(files.path, 2, "test"));
    control.setEpoch(1000);
    control.resumeRun(21, false);
    EXPECT_EQ(control.flightTimeNs(), 5002ull * 1000000000ull) << "two seconds later";
    control.reset();
    ASSERT_TRUE(Boot::get().open(files.path, 3, "test"));
    control.setEpoch(1000);
    control.resumeRun(41, true);
    EXPECT_EQ(control.flightTimeNs(), 1000ull * 1000000000ull);
    control.setStepped(false);
}

TEST_F(CoreTest, WithoutASupervisorNothingIsKept) {
    ASSERT_TRUE(run(R"({"op": "gpio_force", "endpoint": "pin", "level": true})"));
    EXPECT_FALSE(Boot::get().supervised());
    EXPECT_TRUE(Boot::get().takeKept().empty());
    std::string error;
    EXPECT_FALSE(Boot::get().open("/nonexistent/boot.state", 1, ""));
    EXPECT_FALSE(Boot::get().supervised());
}

namespace {
//! A model of a project's own, which does not say what it holds
struct ForgetfulModel : public Wsts::Model {
    bool set(const std::string& key, const std::string& value) override {
        held = value;
        return key == "held";
    }
    std::string held;
};

struct BootLog : public Wsts::Model {
    void onBoot(Wsts::BootKind kind) override { kinds.push_back(kind); }
    bool save(JsonObj&) override { return true; }
    std::vector<Wsts::BootKind> kinds;
};
}  // namespace

TEST_F(CoreTest, DevicesKeepWhatTheyHoldOverAReset) {
    BootFiles files;
    Control& control = Control::get();
    control.setTickPeriod(100000000);
    Bus& bus = Bus::get();
    ASSERT_TRUE(Boot::get().open(files.path, 1, ""));
    const auto build = [&](Wsts::RegisterMapI2c& i2c, Wsts::RegisterFile& block, Wsts::RmapTarget& node,
                           Wsts::ScriptedByteStream& serial, ForgetfulModel& own, BootLog& log) {
        ASSERT_TRUE(i2c.set("0x10", "1 2 3"));
        ASSERT_TRUE(block.set("reg.0x00", "7") && block.set("mask.0x00", "0") && block.set("reg.0x04", "8") &&
                    block.set("boot.kind", "0x20"));
        ASSERT_TRUE(node.set("size", "64") && node.set("mem.0x02", "5"));
        ASSERT_TRUE(own.set("held", "at first"));
        bus.attachI2c("i2c", 0x68, &i2c);
        bus.attachRegister("fpga", &block);
        control.addModel("i2c", &i2c);
        control.addModel("block", &block);
        control.addModel("node", &node);
        control.addModel("serial", &serial);
        control.addModel("own", &own);
        control.addModel("log", &log);
    };
    Wsts::RegisterMapI2c i2c;
    Wsts::RegisterFile block;
    Wsts::RmapTarget node;
    Wsts::ScriptedByteStream serial;
    ForgetfulModel own;
    BootLog log;
    build(i2c, block, node, serial, own, log);
    control.bootModels();
    EXPECT_EQ(block.peek(0x20), 0u) << "power on";
    // Flight software writes to its devices, and a test sets a value from outside before it does
    ASSERT_TRUE(run(R"({"op": "reg_set", "endpoint": "fpga", "offset": 4, "value": 99})"));
    std::uint64_t word = 0x55;
    (void)bus.registerWrite("fpga", 0, 4, word);
    word = 0x66;
    (void)bus.registerWrite("fpga", 4, 4, word);
    Bytes none;
    (void)i2c.transact(0x68, {0x11, 0xAA}, none);
    struct : public Wsts::ByteSink {
        void send(const Bytes&) override {}
    } sink;
    serial.onBytes(text("$CFG"), sink);
    ASSERT_TRUE(run(R"({"op": "model_set", "model": "node", "key": "mem.0x03", "value": "6"})"));
    ASSERT_TRUE(run(R"({"op": "model_set", "model": "own", "key": "held", "value": "from outside"})"));
    own.held = "by flight software";

    const auto again = [&](std::uint64_t number, Wsts::BootKind kind) {
        Boot::get().page().rebootKind.store(static_cast<std::uint64_t>(kind));
        if (kind != Wsts::BootKind::POWER_CYCLE) {
            control.saveDevices();
        }
        control.reset();
        ASSERT_TRUE(Boot::get().open(files.path, number, "test"));
        control.resumeRun(10 * number, false);
    };
    again(2, Wsts::BootKind::WATCHDOG);
    Wsts::RegisterMapI2c i2c2;
    Wsts::RegisterFile block2;
    Wsts::RmapTarget node2;
    Wsts::ScriptedByteStream serial2;
    ForgetfulModel own2;
    BootLog log2;
    build(i2c2, block2, node2, serial2, own2, log2);
    control.resumeWorld();
    control.bootModels();
    EXPECT_EQ(control.status().bootKind, Wsts::BootKind::WATCHDOG);
    EXPECT_EQ(block2.peek(0), 7u) << "read only";
    EXPECT_EQ(block2.peek(4), 0x66u) << "what flight software wrote, over what was set before";
    EXPECT_EQ(block2.peek(0x20), 3u) << "the register that says why it booted";
    Bytes read(2);
    (void)i2c2.transact(0x68, {}, read);
    EXPECT_EQ(read[0], 3) << "the register pointer stays where it was";
    EXPECT_EQ(i2c2.peekRegister(0x10), 1);
    EXPECT_EQ(i2c2.peekRegister(0x11), 0xAA);
    EXPECT_EQ(node2.peek(2, 2), (Bytes{5, 6}));
    EXPECT_EQ(serial2.received(), text("$CFG"));
    EXPECT_EQ(own2.held, "from outside") << "a model without save() has its parameters, and what was set";
    EXPECT_EQ(log2.kinds, std::vector<Wsts::BootKind>{Wsts::BootKind::WATCHDOG});

    // A power cycle: the devices lose it, and what is set from outside is set again
    again(3, Wsts::BootKind::POWER_CYCLE);
    Wsts::RegisterMapI2c i2c3;
    Wsts::RegisterFile block3;
    Wsts::RmapTarget node3;
    Wsts::ScriptedByteStream serial3;
    ForgetfulModel own3;
    BootLog log3;
    build(i2c3, block3, node3, serial3, own3, log3);
    control.resumeWorld();
    control.bootModels();
    EXPECT_EQ(i2c3.peekRegister(0x11), 2);
    EXPECT_EQ(block3.peek(4), 99u);
    EXPECT_EQ(block3.peek(0x20), 1u);
    EXPECT_TRUE(serial3.received().empty());
}

TEST_F(CoreTest, WhatCannotBeSavedIsSaid) {
    BootFiles files;
    Control& control = Control::get();
    ASSERT_TRUE(Boot::get().open(files.path, 1, ""));
    // Killed from outside: nothing was saved
    control.reset();
    ASSERT_TRUE(Boot::get().open(files.path, 2, "SIGKILL"));
    EXPECT_EQ(Boot::get().kind(), Wsts::BootKind::CRASH);
    EXPECT_FALSE(Boot::get().devicesSaved());
    control.resumeRun(5, false);
    control.resumeWorld();
    Wsts::SimEvent event;
    bool said = false;
    while (control.popEvent(event)) {
        said = said || event.text.find("start afresh") != std::string::npos;
    }
    EXPECT_TRUE(said);
    // The process ended while it wrote the second device: the first is there
    control.saveDevices();
    {
        std::ofstream file(files.path + ".devices");
        file << R"({"@boot": 2})" << "\n" << R"({"@model": "a", "x": 1})" << "\n" << R"({"@model": "b", "x)";
    }
    control.reset();
    ASSERT_TRUE(Boot::get().open(files.path, 3, "test"));
    EXPECT_TRUE(Boot::get().devicesSaved());
    EXPECT_EQ(Boot::get().devices().size(), 1u);
    EXPECT_EQ(Boot::get().devices().at("a").num("x"), 1);
    // And it is not there for a boot after the next
    control.reset();
    ASSERT_TRUE(Boot::get().open(files.path, 4, "test"));
    EXPECT_FALSE(Boot::get().devicesSaved());
}

TEST_F(CoreTest, AWatchdogThatIsNotServicedResetsTheComputer) {
    Control& control = Control::get();
    control.setTickPeriod(100000000);
    Wsts::Watchdog watchdog;
    ASSERT_TRUE(watchdog.set("endpoint", "wdt") && watchdog.set("timeout_ms", "500"));
    EXPECT_FALSE(watchdog.set("timeout_ms", "soon"));
    EXPECT_FALSE(watchdog.set("edge", "both"));
    EXPECT_FALSE(watchdog.set("colour", "1"));
    Bus::get().attachGpio("wdt", &watchdog);
    control.addModel("watchdog", &watchdog);
    control.bootModels();
    std::string value;
    bool level = false;
    for (int i = 0; i < 20; i++) {
        control.onTick();
        if (i % 4 == 0) {
            level = !level;
            (void)Bus::get().gpioWrite("wdt", level);
        }
    }
    EXPECT_FALSE(control.rebootRequested());
    ASSERT_TRUE(watchdog.get("services", value));
    EXPECT_EQ(value, "5");
    ASSERT_TRUE(watchdog.get("left_ms", value));
    EXPECT_EQ(value, "200");
    // The same level again is no service
    for (int i = 0; i < 2; i++) {
        EXPECT_FALSE(control.rebootRequested());
        (void)Bus::get().gpioWrite("wdt", level);
        control.onTick();
    }
    EXPECT_TRUE(control.rebootRequested());
    EXPECT_EQ(control.status().reboot, "watchdog on wdt not serviced for 500 ms");
}

TEST_F(CoreTest, AWatchdogWaitsWhileNothingCanServiceIt) {
    Control& control = Control::get();
    control.setTickPeriod(100000000);
    Wsts::Watchdog watchdog;
    Wsts::RegisterFile block;
    ASSERT_TRUE(watchdog.set("endpoint", "wdt") && watchdog.set("timeout_ms", "300"));
    ASSERT_TRUE(block.set("endpoint", "soc") && block.set("watchdog.timeout_ms", "300"));
    Bus::get().attachGpio("wdt", &watchdog);
    Bus::get().attachRegister("soc", &block);
    control.addModel("watchdog", &watchdog);
    control.addModel("soc", &block);
    control.bootModels();
    // The models are bypassed while a recording's responses are replayed
    Bus::get().setReplay(true);
    for (int i = 0; i < 10; i++) {
        control.onTick();
    }
    Bus::get().setReplay(false);
    EXPECT_FALSE(control.rebootRequested());

    // And a register block while a model outside the process answers in its place
    struct Outside : public Wsts::RegisterDevice {
        int read(std::uint64_t, unsigned, std::uint64_t&) override { return 0; }
        int write(std::uint64_t, unsigned, std::uint64_t) override { return 0; }
        bool remote() const override { return true; }
    } outside;
    ASSERT_TRUE(watchdog.set("timeout_ms", "0"));
    (void)Bus::get().attachRegister("soc", &outside);
    for (int i = 0; i < 10; i++) {
        control.onTick();
    }
    EXPECT_FALSE(control.rebootRequested());
    Bus::get().replaceRegister("soc", &outside, &block);
    for (int i = 0; i < 3; i++) {
        EXPECT_FALSE(control.rebootRequested());
        control.onTick();
    }
    EXPECT_TRUE(control.rebootRequested()) << "it counts again";
}

TEST_F(CoreTest, AWatchdogHasATimeOfItsOwnForTheFirstService) {
    Wsts::WatchdogTimer timer;
    const std::uint64_t ms = 1000000;
    EXPECT_FALSE(timer.expired(1ull << 60)) << "off";
    timer.timeout(100, 0);
    timer.first(0, 0);
    timer.start(1000 * ms);
    EXPECT_FALSE(timer.expired(90000 * ms)) << "it starts with the first service";
    timer.service(90000 * ms);
    EXPECT_FALSE(timer.expired(90099 * ms));
    EXPECT_TRUE(timer.expired(90100 * ms));
    EXPECT_FALSE(timer.expired(99000 * ms)) << "once";
    timer.first(3000, 0);
    timer.start(1000 * ms);
    EXPECT_EQ(timer.left(2000 * ms), 2000u);
    EXPECT_FALSE(timer.expired(3999 * ms));
    EXPECT_TRUE(timer.expired(4000 * ms));
}

TEST_F(CoreTest, ARegisterBlockHasAWatchdog) {
    Control& control = Control::get();
    control.setTickPeriod(100000000);
    Wsts::RegisterFile block;
    ASSERT_TRUE(block.set("endpoint", "soc") && block.set("watchdog.timeout_ms", "300") &&
                block.set("watchdog.service", "0x40") && block.set("watchdog.key", "0xA5"));
    Bus::get().attachRegister("soc", &block);
    control.addModel("soc", &block);
    control.bootModels();
    for (int i = 0; i < 10; i++) {
        control.onTick();
        (void)Bus::get().registerWrite("soc", 0x40, 4, 0xA5);
    }
    EXPECT_FALSE(control.rebootRequested());
    for (int i = 0; i < 3; i++) {
        EXPECT_FALSE(control.rebootRequested());
        (void)Bus::get().registerWrite("soc", 0x40, 4, 0x11);  // not the key
        control.onTick();
    }
    EXPECT_TRUE(control.rebootRequested());
    EXPECT_EQ(control.status().reboot, "watchdog on soc not serviced for 300 ms");
}

namespace {
//! Runs `body` in a child, as a deployment that someone starts again; gives its exit status
int inAChild(const std::function<void()>& body) {
    const pid_t child = ::fork();
    if (child == 0) {
        const struct rlimit none = {0, 0};
        (void)::setrlimit(RLIMIT_CORE, &none);
        (void)std::signal(SIGSEGV, SIG_DFL);  // the address sanitizer's handler exits
        // Last of all in exit(): no leak check, whose threads are the parent's
        (void)::on_exit([](int code, void*) { ::_exit(code); }, nullptr);
        body();
        ::_exit(0);
    }
    int status = 0;
    (void)::waitpid(child, &status, 0);
    return status;
}
}  // namespace

// What a deployment that ends by itself leaves behind: the devices' state, and the exit status it
// would have had without all this
TEST_F(CoreTest, ACrashSavesWhatTheDevicesHold) {
    struct Case {
        const char* name;
        std::function<void()> end;
        int signal;
        int code;
        bool saved;
    };
    const std::vector<Case> cases = {
        {"abort", []() { std::abort(); }, SIGABRT, 0, true},
        {"raise", []() { (void)std::raise(SIGSEGV); }, SIGSEGV, 0, true},
        {"bad access", []() {
             void* page = ::mmap(nullptr, 4096, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
             *static_cast<volatile int*>(page) = 1;
         }, SIGSEGV, 0, true},
        {"exit", []() { std::exit(3); }, 0, 3, true},
        {"on another thread", []() { std::thread([]() { std::abort(); }).join(); }, SIGABRT, 0, true},
        {"killed", []() { (void)::kill(::getpid(), SIGKILL); }, SIGKILL, 0, false},
        {"reboot", []() { Control::get().rebootNow(Wsts::BootKind::SOFTWARE, "test"); }, 0, Boot::EXIT_CODE, true},
        {"off", []() { Control::get().switchOff("test"); }, 0, 0, true},
    };
    for (const Case& entry : cases) {
        BootFiles files;
        const int status = inAChild([&]() {
            Wsts::RegisterFile block;
            (void)block.set("reg.0", "77");
            Control::get().addModel("block", &block);
            (void)Boot::get().open(files.path, 1, "");
            Wsts::LastCall::install([]() { Control::get().saveDevices(); });
            entry.end();
        });
        if (entry.signal != 0) {
            EXPECT_TRUE(WIFSIGNALED(status) && WTERMSIG(status) == entry.signal) << entry.name << " " << status;
        } else {
            EXPECT_TRUE(WIFEXITED(status) && WEXITSTATUS(status) == entry.code) << entry.name << " " << status;
        }
        Control::get().reset();
        ASSERT_TRUE(Boot::get().open(files.path, 2, "test"));
        EXPECT_EQ(Boot::get().devicesSaved(), entry.saved) << entry.name;
        EXPECT_EQ(Boot::get().kind(),
                  std::string(entry.name) == "reboot" ? Wsts::BootKind::SOFTWARE : Wsts::BootKind::CRASH);
        if (entry.saved) {
            ASSERT_EQ(Boot::get().devices().count("block"), 1u) << entry.name;
            EXPECT_EQ(Boot::get().devices().at("block").num("0"), 77) << entry.name;
        }
        Control::get().reset();
    }
}

TEST_F(CoreTest, ACrashInsideADeviceDoesNotHoldTheProcessUp) {
    struct Stuck : public Wsts::Model {
        bool save(JsonObj&) override {
            std::lock_guard<std::mutex> lock(mutex);
            return true;
        }
        std::mutex mutex;
    };
    BootFiles files;
    const auto begin = std::chrono::steady_clock::now();
    const int status = inAChild([&]() {
        Wsts::RegisterFile block;
        Stuck stuck;
        (void)block.set("reg.0", "77");
        Control::get().addModel("block", &block);
        Control::get().addModel("stuck", &stuck);
        (void)Boot::get().open(files.path, 1, "");
        Wsts::LastCall::install([]() { Control::get().saveDevices(); });
        stuck.mutex.lock();
        std::abort();
    });
    EXPECT_TRUE(WIFSIGNALED(status) && WTERMSIG(status) == SIGABRT);
    EXPECT_LT(std::chrono::steady_clock::now() - begin, std::chrono::seconds(4));
    ASSERT_TRUE(Boot::get().open(files.path, 2, "test"));
    EXPECT_EQ(Boot::get().devices().count("block"), 1u) << "those before it are saved";
    EXPECT_EQ(Boot::get().devices().count("stuck"), 0u);
}

// The other computer of a link goes down, and comes back (LinkEnd::peerDown): both counts start
// again, and what is sent meanwhile is lost
TEST_F(CoreTest, AStreamLinkIsToldThatItsPeerWentDown) {
    Control::get().setLockstep(true);
    std::vector<Bytes> atA;
    Bus::get().bindByteStream("linkA", [&](const Bytes& data) { atA.push_back(data); });
    Bus::get().bindByteStream("linkB", [](const Bytes&) {});
    const std::string path = tempFile("peer.sock");
    Wsts::LinkByteStream a;
    auto b = std::make_unique<Wsts::LinkByteStream>();
    ASSERT_TRUE(a.set("endpoint", "linkA") && a.set("link", "x") && a.set("role", "listen") && a.set("address", path));
    const auto connect = [&]() {
        (void)(b->set("endpoint", "linkB") && b->set("link", "x") && b->set("role", "connect") && b->set("address", path));
        Bus::get().attachByteStream("linkB", b.get());
        b->start();
    };
    Bus::get().attachByteStream("linkA", &a);
    a.start();
    connect();
    ASSERT_TRUE(eventually([&]() { return a.up() && b->up(); }));
    EXPECT_FALSE(a.peerDown(true, std::chrono::milliseconds(20))) << "it is up";
    (void)Bus::get().byteStreamSend("linkA", text("1"));
    (void)Bus::get().byteStreamSend("linkB", text("2"));
    ASSERT_TRUE(eventually([&]() { return a.received() == 1 && b->received() == 1; }));

    b->stop();
    Bus::get().detach("linkB");
    ASSERT_TRUE(a.peerDown(true, std::chrono::seconds(5)));
    EXPECT_EQ(a.sent(), 0u);
    EXPECT_EQ(a.received(), 0u);
    const std::uint64_t dropped = a.dropped();
    (void)Bus::get().byteStreamSend("linkA", text("nobody there"));
    EXPECT_EQ(a.dropped(), dropped + 1) << "in lockstep too, where a peer that has not come up yet is waited for";
    EXPECT_FALSE(a.peerDown(false, std::chrono::milliseconds(20))) << "it is not back";

    b = std::make_unique<Wsts::LinkByteStream>();
    connect();
    ASSERT_TRUE(a.peerDown(false, std::chrono::seconds(5)));
    (void)Bus::get().byteStreamSend("linkA", text("3"));
    ASSERT_TRUE(eventually([&]() { return b->received() == 1; }));
    EXPECT_EQ(a.sent(), 1u);
    a.stop();
    b->stop();
    Bus::get().detach("linkA");
    Bus::get().detach("linkB");
}

TEST_F(CoreTest, AWireReadsLowWhileItsDriverIsDown) {
    std::mutex mutex;
    std::vector<bool> atB;
    Bus::get().bindGpio("linkA", [](bool) {});
    Bus::get().bindGpio("linkB", [&](bool level) {
        std::lock_guard<std::mutex> lock(mutex);
        atB.push_back(level);
    });
    const auto levels = [&]() {
        std::lock_guard<std::mutex> lock(mutex);
        return atB;
    };
    const std::string path = tempFile("peer-gpio.sock");
    const auto set = [&](Wsts::LinkGpio& end, const char* endpoint, const char* role) {
        return end.set("endpoint", endpoint) && end.set("link", "sep") && end.set("role", role) && end.set("address", path);
    };
    Wsts::LinkGpio a;
    Wsts::LinkGpio b;
    ASSERT_TRUE(set(a, "linkA", "listen") && set(b, "linkB", "connect"));
    Bus::get().attachGpio("linkA", &a);
    Bus::get().attachGpio("linkB", &b);
    a.start();
    b.start();
    ASSERT_TRUE(eventually([&]() { return a.up() && b.up(); }));
    EXPECT_EQ(Bus::get().gpioWrite("linkA", true), 0);
    ASSERT_TRUE(eventually([&]() { return levels().size() == 1; }));

    a.stop();  // the computer that drives it
    ASSERT_TRUE(b.peerDown(true, std::chrono::seconds(5)));
    EXPECT_EQ(levels(), (std::vector<bool>{true, false}));
    a.start();
    ASSERT_TRUE(b.peerDown(false, std::chrono::seconds(5)));
    EXPECT_EQ(levels().size(), 2u) << "low until flight software drives it again";

    // The other way round: the end that stayed up still drives the wire when the reader is back
    b.stop();
    ASSERT_TRUE(a.peerDown(true, std::chrono::seconds(5)));
    b.start();
    ASSERT_TRUE(a.peerDown(false, std::chrono::seconds(5)));
    ASSERT_TRUE(eventually([&]() { return levels().size() == 3; }));
    EXPECT_TRUE(levels()[2]);
    a.stop();
    b.stop();
    Bus::get().detach("linkA");
    Bus::get().detach("linkB");
}

TEST_F(CoreTest, ADatagramLinkIsToldThatItsPeerWentDown) {
    DatagramPair pair;
    pair.a.start();
    pair.b.start();
    (void)Bus::get().byteStreamSend("linkA", text("1"));
    (void)Bus::get().byteStreamSend("linkB", text("2"));
    ASSERT_TRUE(eventually([&]() { return pair.sizeAtA() == 1 && pair.sizeAtB() == 1; }));
    pair.b.stop();
    ASSERT_TRUE(pair.a.peerDown(true, std::chrono::seconds(5)));
    EXPECT_EQ(pair.a.sent(), 0u);
    EXPECT_EQ(pair.a.received(), 0u);
    (void)Bus::get().byteStreamSend("linkA", text("nobody there"));
    EXPECT_EQ(pair.a.sent(), 0u);
    pair.b.start();
    ASSERT_TRUE(pair.a.peerDown(false, std::chrono::seconds(5)));
    (void)Bus::get().byteStreamSend("linkA", text("3"));
    ASSERT_TRUE(eventually([&]() { return pair.sizeAtB() == 2; }));
    EXPECT_EQ(pair.atB[1], text("3"));
}

TEST_F(CoreTest, TheBridgeSaysWhetherSomeoneStartsTheComputerAgain) {
    Wsts::Bridge& bridge = Wsts::Bridge::get();
    ASSERT_TRUE(bridge.start("tcp:0"));
    Wsts::ElementClient client("element", "tcp:" + std::to_string(bridge.port()));
    JsonObj action;
    JsonObj answer;
    std::string error;
    action.set("op", "reboot").set("cause", "x");
    ASSERT_TRUE(client.request(action, answer, error)) << error;
    EXPECT_FALSE(answer.flag("supervised", true));
    action = JsonObj();
    action.set("op", "link_peer").set("link", "ghost").set("state", "down");
    EXPECT_FALSE(client.request(action, answer, error));
    EXPECT_NE(error.find("no link 'ghost'"), std::string::npos) << error;
    bridge.stop();
}

// ----------------------------------------------------------------------
// Power
// ----------------------------------------------------------------------

//! A model that counts its ticks, and is told of its power
class PoweredModel : public Wsts::Model, public Wsts::GpioDevice {
  public:
    void onTick(std::uint64_t) override { ticks++; }
    void onWrite(bool) override { writes++; }
    void onPower(bool on) override { told.push_back(on); }
    int ticks = 0;
    int writes = 0;
    std::vector<bool> told;
};

TEST_F(CoreTest, ADeviceWithoutPowerDoesNotAnswerAndLosesItsRegisters) {
    Control& control = Control::get();
    control.setTickPeriod(50000000);
    Bus& bus = Bus::get();
    Wsts::RegisterMapI2c monitor;
    bus.attachI2c("i2c", 0x40, &monitor);
    ASSERT_TRUE(imu.set("0x10", "7") && imu.set("0x20", "ramp(from=0, to=200, start=0, duration=10)"));
    control.addModel("imu", &imu);
    Wsts::Power& power = Wsts::Power::get();
    power.addSupply("sensors", "sensorPower", true, 100);
    power.addDevice("sensors", "i2c", 0x68);
    power.addModel("sensors", "imu");
    std::uint8_t value = 0;
    EXPECT_EQ(this->readRegister(0x10, value), 0) << "nothing is switched before the set-up is done";
    power.start();
    // The pin is low when the computer starts
    EXPECT_EQ(this->readRegister(0x10, value), 1);
    Bytes read(1);
    EXPECT_EQ(bus.i2cTransact("i2c", 0x40, Bytes{0}, read), 0) << "its neighbour has power";
    EXPECT_EQ(bus.traffic()["i2c"].unanswered, 0u) << "there is a model there";
    // On: it answers once it has settled, two ticks later
    (void)bus.gpioWrite("sensorPower", true);
    EXPECT_EQ(this->readRegister(0x10, value), 1);
    control.onTick();
    EXPECT_EQ(this->readRegister(0x10, value), 1);
    control.onTick();
    EXPECT_EQ(this->readRegister(0x10, value), 0);
    EXPECT_EQ(value, 7);
    // Flight software configures it, and a test sets a register
    (void)bus.i2cTransact("i2c", 0x68, Bytes{0x10, 9}, read);
    ASSERT_TRUE(run(R"({"op": "i2c_reg_set", "endpoint": "i2c", "addr": 104, "reg": 17, "value": 3})"));
    ASSERT_TRUE(run(R"({"op": "model_set", "model": "imu", "key": "0x12", "value": "4", "via": "plant"})"));
    // Off and on again, as fast as it goes: the registers are gone, what was set from outside is not
    for (int i = 0; i < 18; i++) {
        control.onTick();  // up to 1 s
    }
    (void)bus.gpioWrite("sensorPower", false);
    (void)bus.gpioWrite("sensorPower", true);
    EXPECT_EQ(this->readRegister(0x10, value), 1);
    control.onTick();
    control.onTick();
    EXPECT_EQ(this->readRegister(0x10, value), 0);
    EXPECT_EQ(value, 7);
    (void)this->readRegister(0x11, value);
    EXPECT_EQ(value, 3);
    (void)this->readRegister(0x12, value);
    EXPECT_EQ(value, 4);
    (void)this->readRegister(0x20, value);
    EXPECT_EQ(value, 22) << "a signal goes on with simulated time";
    // The same level again switches nothing
    (void)bus.i2cTransact("i2c", 0x68, Bytes{0x10, 9}, read);
    (void)bus.gpioWrite("sensorPower", true);
    (void)this->readRegister(0x10, value);
    EXPECT_EQ(value, 9);
    std::string said;
    Wsts::SimEvent event;
    while (control.popEvent(event)) {
        if (event.code == Wsts::SimEvent::POWER) {
            EXPECT_EQ(event.endpoint, "sensors");
            said += event.text + (event.a != 0 ? ": on; " : ": off; ");
        }
    }
    EXPECT_EQ(said, "sensorPower high: on; sensorPower low: off; sensorPower high: on; ");
}

TEST_F(CoreTest, EveryKindOfEndpointFallsSilentWithoutPower) {
    Control& control = Control::get();
    Bus& bus = Bus::get();
    Wsts::LoopbackSpi spi;
    Wsts::LoopbackByteStream serial;
    Wsts::RegisterFile block;
    Wsts::RmapTarget node;
    PoweredModel led;
    std::vector<std::uint32_t> interrupts;
    int packets = 0;
    ASSERT_TRUE(block.set("reg.0x00", "7") && node.set("size", "64"));
    bus.attachSpi("spi", &spi);
    bus.attachByteStream("uart", &serial);
    bus.attachRegister("fpga", &block);
    bus.attachPacket("spw", 0x50, &node);
    bus.attachGpio("led", &led);
    bus.bindRegister("fpga", [&](std::uint32_t number) { interrupts.push_back(number); });
    bus.bindPacket("spw", [&](const Bytes&) { packets++; });
    control.addModel("led", &led);
    control.addModel("block", &block);
    bus.gpioSetInput("pin", true);
    edges.clear();
    Wsts::Power& power = Wsts::Power::get();
    power.addSupply("rail", "", true, 0);
    for (const char* endpoint : {"spi", "uart", "fpga", "spw", "pin", "led"}) {
        power.addDevice("rail", endpoint);
    }
    power.addModel("rail", "led");
    power.addModel("rail", "block");
    power.start();
    const auto spiRead = [&]() {
        Bytes read(1);
        EXPECT_EQ(bus.spiTransfer("spi", Bytes{5}, read), 0);
        return read[0];
    };
    control.onTick();
    EXPECT_EQ(spiRead(), 5) << "a supply without a pin is on";
    EXPECT_EQ(led.ticks, 1);
    ASSERT_TRUE(run(R"({"op": "reg_set", "endpoint": "fpga", "offset": 8, "value": 2})"));

    ASSERT_TRUE(run(R"({"op": "power_set", "supply": "rail", "state": "off"})"));
    EXPECT_EQ(spiRead(), 0);
    (void)bus.byteStreamSend("uart", text("hello"));
    bus.byteStreamInject("uart", text("x"));
    bus.byteStreamInject("uart", text("x"), "link");
    EXPECT_TRUE(received.empty());
    bus.byteStreamInject("uart", text("x"), "inject");
    EXPECT_EQ(received.size(), 1u) << "what a test injects arrives";
    std::uint64_t value = 0;
    EXPECT_EQ(bus.registerRead("fpga", 0, 4, value), static_cast<int>(Wsts::RegisterStatus::NO_POWER));
    EXPECT_EQ(value, 0xFFFFFFFFu);
    (void)bus.registerWrite("fpga", 0, 4, 1);
    bus.registerInterrupt("fpga", 1);
    EXPECT_TRUE(interrupts.empty());
    (void)bus.packetSend("spw", Bytes{0x50, 1, 2});
    bus.packetInject("spw", Bytes{1});
    EXPECT_EQ(packets, 0);
    (void)bus.gpioWrite("led", true);
    EXPECT_EQ(led.writes, 0);
    bool level = true;
    (void)bus.gpioRead("pin", level);
    EXPECT_FALSE(level);
    EXPECT_TRUE(edges.empty()) << "the interrupt comes at the next tick";
    control.onTick();
    EXPECT_EQ(edges, std::vector<bool>{false});
    EXPECT_EQ(led.ticks, 1) << "no tick without power";
    EXPECT_EQ(led.told, std::vector<bool>{false});
    ASSERT_TRUE(run(R"({"op": "gpio_force", "endpoint": "pin", "level": false})"));
    ASSERT_TRUE(run(R"({"op": "gpio_force", "endpoint": "pin", "level": true})"));
    EXPECT_EQ(edges.size(), 1u) << "held until there is power";
    for (const auto& entry : bus.traffic()) {
        EXPECT_EQ(entry.second.unanswered, 0u) << entry.first;
    }

    ASSERT_TRUE(run(R"({"op": "power_set", "supply": "rail", "state": "auto"})"));
    EXPECT_EQ(spiRead(), 5);
    control.onTick();
    EXPECT_EQ(edges, (std::vector<bool>{false, true}));
    EXPECT_EQ(led.told, (std::vector<bool>{false, true}));
    EXPECT_EQ(led.ticks, 2);
    EXPECT_EQ(bus.registerRead("fpga", 0, 4, value), 0);
    EXPECT_EQ(value, 7u);
    EXPECT_EQ(block.peek(8), 2u) << "set from outside";
    bus.registerInterrupt("fpga", 1);
    EXPECT_EQ(interrupts.size(), 1u);
    (void)bus.byteStreamSend("uart", text("hello"));
    EXPECT_EQ(received.back(), text("hello"));
}

TEST_F(CoreTest, ADeviceWithoutPowerMayHoldItsBusDown) {
    Bus& bus = Bus::get();
    Wsts::RegisterMapI2c monitor;
    bus.attachI2c("i2c", 0x40, &monitor);
    Wsts::Power& power = Wsts::Power::get();
    power.addSupply("sensors", "notPower", false, 0);
    power.addDevice("sensors", "i2c", 0x68);
    power.addJam("sensors", "i2c");
    power.start();
    Bytes read(1);
    EXPECT_EQ(bus.i2cTransact("i2c", 0x40, Bytes{0}, read), 0) << "on while the pin is low";
    (void)bus.gpioWrite("notPower", true);
    EXPECT_EQ(bus.i2cTransact("i2c", 0x40, Bytes{0}, read), 5);
    EXPECT_EQ(bus.i2cTransact("i2c", 0x68, Bytes{0}, read), 5);
    (void)bus.gpioWrite("notPower", false);
    EXPECT_EQ(bus.i2cTransact("i2c", 0x40, Bytes{0}, read), 0);
    EXPECT_EQ(bus.i2cTransact("i2c", 0x68, Bytes{0}, read), 0);
}

TEST_F(CoreTest, ASupplyNeedsItsFeedAndAnActionGoesBeforeBoth) {
    Wsts::Power& power = Wsts::Power::get();
    std::string error;
    EXPECT_FALSE(run(R"({"op": "power_set", "supply": "bus", "state": "on"})", &error));
    EXPECT_NE(error.find("names none"), std::string::npos) << error;
    power.addSupply("bus", "enable", true, 0);
    power.start();
    const auto state = [&]() {
        JsonObj status;
        power.addTo(status);
        return status.str("power.bus");
    };
    EXPECT_EQ(state(), "off");
    (void)Bus::get().gpioWrite("enable", true);
    EXPECT_EQ(state(), "on");
    ASSERT_TRUE(run(R"({"op": "power_feed", "supply": "bus", "on": false, "via": "battery"})"));
    EXPECT_EQ(state(), "off");
    ASSERT_TRUE(run(R"({"op": "power_set", "supply": "bus", "state": "on"})"));
    EXPECT_EQ(state(), "on");
    ASSERT_TRUE(run(R"({"op": "power_set", "supply": "bus", "state": "auto"})"));
    EXPECT_EQ(state(), "off");
    ASSERT_TRUE(run(R"({"op": "power_feed", "supply": "bus", "on": true, "via": "battery"})"));
    EXPECT_EQ(state(), "on");
    // A switch that is stuck does not switch
    ASSERT_TRUE(run(R"({"op": "fault_set", "endpoint": "enable", "kind": "stuck", "arg": 1})"));
    (void)Bus::get().gpioWrite("enable", false);
    EXPECT_EQ(state(), "on");
    EXPECT_FALSE(run(R"({"op": "power_set", "supply": "bus", "state": "high"})", &error));
    EXPECT_FALSE(run(R"({"op": "power_set", "supply": "ghost", "state": "on"})", &error));
    EXPECT_NE(error.find("There are: bus"), std::string::npos) << error;
}

//! Simulator components behind a bus device: one that is told of its power, and one that is not
struct ToldComponent {
    void wstsPower(bool on) { told.push_back(on); }
    std::vector<bool> told;
};
struct OtherComponent {};

TEST_F(CoreTest, ASimulatorComponentIsToldOfItsPower) {
    ToldComponent component;
    OtherComponent other;
    Wsts::Power& power = Wsts::Power::get();
    power.addSupply("rail", "enable", true, 0);
    Wsts::powerComponent("rail", &component);
    Wsts::powerComponent("rail", &other);
    power.start();
    EXPECT_TRUE(component.told.empty()) << "it has not had power yet: there is nothing to lose";
    (void)Bus::get().gpioWrite("enable", true);
    EXPECT_TRUE(component.told.empty()) << "at the next tick";
    Control::get().onTick();
    (void)Bus::get().gpioWrite("enable", false);
    EXPECT_EQ(component.told, (std::vector<bool>{true, false}));
    (void)Bus::get().gpioWrite("enable", true);
    (void)Bus::get().gpioWrite("enable", false);
    Control::get().onTick();
    EXPECT_EQ(component.told, (std::vector<bool>{true, false, false})) << "gone before it was up";
}

TEST_F(CoreTest, TheStatusSaysWhetherAnotherComputerHasItsPower) {
    Wsts::Power& power = Wsts::Power::get();
    power.addSupply("computer", "off", false, 0);
    power.addSupply("late", "on", true, 0);
    power.addSupply("device", "x", true, 0);
    power.addDevice("device", "i2c", 0x68);
    power.start();
    const auto status = [&]() {
        JsonObj found;
        power.addTo(found);
        return found;
    };
    EXPECT_EQ(status().str("power.computer"), "on");
    EXPECT_TRUE(status().flag("power_down.computer", false)) << "on while the pins are low";
    EXPECT_FALSE(status().flag("power_down.late", true));
    EXPECT_FALSE(status().has("power_cuts.device")) << "nobody but this computer needs to know";
    (void)Bus::get().gpioWrite("off", true);
    (void)Bus::get().gpioWrite("off", false);
    EXPECT_EQ(status().str("power.computer"), "on");
    EXPECT_EQ(status().num("power_cuts.computer"), 1) << "off and on again before anybody looked";
    EXPECT_EQ(status().num("power_cuts.late"), 0);
    ASSERT_TRUE(run(R"({"op": "power_set", "supply": "computer", "state": "off"})"));
    EXPECT_FALSE(status().flag("power_down.computer", true)) << "held off over a reboot";
}

TEST_F(CoreTest, AResetOfTheComputerTurnsOffWhatItsPinsHeldOn) {
    BootFiles files;
    Control& control = Control::get();
    ASSERT_TRUE(Boot::get().open(files.path, 1, ""));
    const auto build = [&](Wsts::RegisterMapI2c& held, Wsts::RegisterMapI2c& always) {
        control.addModel("held", &held);
        control.addModel("always", &always);
        Wsts::Power::get().addSupply("held", "a", true, 0);
        Wsts::Power::get().addModel("held", "held");
        Wsts::Power::get().addSupply("always", "b", false, 0);
        Wsts::Power::get().addModel("always", "always");
        Wsts::Power::get().addSupply("tested", "c", false, 0);
    };
    Wsts::RegisterMapI2c held;
    Wsts::RegisterMapI2c always;
    build(held, always);
    Wsts::Power::get().start();
    (void)Bus::get().gpioWrite("a", true);
    Bytes none;
    (void)held.transact(0, {1, 5}, none);
    (void)always.transact(0, {1, 5}, none);
    ASSERT_TRUE(run(R"({"op": "power_set", "supply": "tested", "state": "off"})"));
    Boot::get().page().rebootKind.store(static_cast<std::uint64_t>(Wsts::BootKind::RESET));
    control.saveDevices();
    control.reset();
    ASSERT_TRUE(Boot::get().open(files.path, 2, "test"));
    control.resumeRun(5, false);
    Wsts::RegisterMapI2c held2;
    Wsts::RegisterMapI2c always2;
    build(held2, always2);
    Wsts::Power::get().start();
    control.resumeWorld();
    EXPECT_EQ(held2.peekRegister(1), 0);
    EXPECT_EQ(always2.peekRegister(1), 5);
    JsonObj status;
    Wsts::Power::get().addTo(status);
    EXPECT_EQ(status.str("power.held") + status.str("power.always") + status.str("power.tested"), "offonoff");
}

TEST_F(CoreTest, AWatchdogThatGetsItsPowerBackStartsAgain) {
    Control& control = Control::get();
    control.setTickPeriod(100000000);
    Wsts::Watchdog dog;
    ASSERT_TRUE(dog.set("timeout_ms", "300"));
    control.addModel("dog", &dog);
    Wsts::Power::get().addSupply("rail", "rail", false, 0);
    Wsts::Power::get().addModel("rail", "dog");
    Wsts::Power::get().start();
    (void)Bus::get().gpioWrite("rail", true);
    for (int i = 0; i < 10; i++) {
        control.onTick();
    }
    EXPECT_FALSE(control.rebootRequested()) << "it has no power to reset anything with";
    (void)Bus::get().gpioWrite("rail", false);
    control.onTick();
    control.onTick();
    control.onTick();
    EXPECT_FALSE(control.rebootRequested());
    control.onTick();
    EXPECT_TRUE(control.rebootRequested());
}

// ----------------------------------------------------------------------
// The memory of a microcontroller (Memory.hpp)
// ----------------------------------------------------------------------

extern "C" const char __ehdr_start __attribute__((visibility("hidden")));

namespace {

//! Addresses that stand for functions of flight software, a table of what they take, and calls between them
class ChipMemory : public ::testing::Test {
  protected:
    static constexpr int FUNCTIONS = 5;
    enum { MAIN, LOOP, DRIVER, HANDLER, INLINED };

    void load(const std::string& settings) {
        const std::string path = "wsts-memory-ut.table";
        {
            std::ofstream file(path);
            file << "# a comment\nstart 8\ninterrupts 100\nram 2048\nstatic 1000\n" << settings << "\n" << std::hex;
            const char* const lines[FUNCTIONS] = {
                " 16 0 5 main", " 24 0 1 Flight::Helper::run", " 40 10 18 Flight::Uart::send_handler",
                " 200 32 17 Flight::Thing::go_handler", " 0 0 0 Flight::Thing::small"};
            for (int at = 0; at < FUNCTIONS; at++) {
                file << "f " << (reinterpret_cast<std::uintptr_t>(&s_functions[at]) -
                                 reinterpret_cast<std::uintptr_t>(&__ehdr_start))
                     << lines[at] << "\n";
            }
        }
        std::error_code error;
        ASSERT_TRUE(memory().load(path, error)) << error.message();
        (void)std::remove(path.c_str());
        memory().setOverflowHandler([this](Wsts::Memory::Overflow what, const std::string& calls) {
            m_overflows++;
            m_what = what;
            m_calls = calls;
        });
    }
    void TearDown() override {
        memory().setOverflowHandler(nullptr);
        memory().reset();
    }
    static Wsts::Memory& memory() { return Wsts::Memory::get(); }
    static void enter(int function) { memory().enter(&s_functions[function]); }
    static void leave(int function) { memory().leave(&s_functions[function]); }

    static const char s_functions[FUNCTIONS];
    int m_overflows = 0;
    Wsts::Memory::Overflow m_what = Wsts::Memory::Overflow::REPORT;
    std::string m_calls;
};
const char ChipMemory::s_functions[FUNCTIONS] = {};
constexpr int ChipMemory::FUNCTIONS;

}  // namespace

TEST_F(ChipMemory, AddsUpTheFramesOfTheChip) {
    this->load("budget 1000\nwarn 0");
    enter(HANDLER);  // a constructor: main() has not begun
    leave(HANDLER);
    EXPECT_EQ(memory().use().stack, 0u);
    enter(MAIN);
    enter(LOOP);
    EXPECT_EQ(memory().use().stack, 8u + 16u + 24u);
    enter(DRIVER);
    enter(INLINED);  // the chip's compiler merged it into what calls it
    enter(HANDLER);
    const std::uint32_t most = 8 + 16 + 24 + 40 + 200 + 32;
    EXPECT_EQ(memory().use().stack, most);
    EXPECT_EQ(memory().use().leastFree, 1000 - 100 - static_cast<int>(most));
    EXPECT_EQ(memory().calls(), "main 40 > Uart 40 > Thing 232");
    EXPECT_EQ(memory().path(), "main (16) > Flight::Helper::run (24) > Flight::Uart::send_handler (40) > "
                               "Flight::Thing::go_handler (200 and 32 below)");
    leave(HANDLER);
    leave(INLINED);
    leave(DRIVER);
    enter(DRIVER);  // from here as from anywhere: what was left is gone
    EXPECT_EQ(memory().use().stack, most);
    leave(LOOP);  // DRIVER ended without saying so
    enter(LOOP);
    enter(HANDLER);
    EXPECT_EQ(memory().use().stack, most);
    Wsts::JsonObj status;
    memory().addTo(status);
    EXPECT_EQ(status.num("memory.least_free"), 1000 - 100 - static_cast<int>(most));
    EXPECT_EQ(status.num("memory.static"), 1000);
}

TEST_F(ChipMemory, FreeIsAskedForSinceTheLastTime) {
    this->load("budget 1000");
    enter(MAIN);
    enter(HANDLER);
    leave(HANDLER);
    EXPECT_EQ(memory().takeRecent().free, 1000 - 100 - 8 - 16 - 232);
    EXPECT_EQ(memory().takeRecent().free, 1000 - 100);  // nothing was entered
    enter(LOOP);
    const Wsts::Memory::Use use = memory().takeRecent();
    EXPECT_EQ(use.free, 1000 - 100 - 8 - 16 - 24);
    EXPECT_EQ(use.leastFree, 1000 - 100 - 8 - 16 - 232);
}

TEST_F(ChipMemory, WarnsOnceAndTellsOfAnOverflow) {
    this->load("budget 400\nwarn 100\noverflow report");
    Control& control = Control::get();
    Wsts::SimEvent event;
    while (control.popEvent(event)) {
    }
    enter(MAIN);
    enter(LOOP);
    memory().tell();
    EXPECT_FALSE(control.popEvent(event));
    enter(DRIVER);
    enter(HANDLER);  // 8 + 16 + 24 + 50 + 232 - 10, and 100 for interrupts
    leave(HANDLER);
    enter(HANDLER);
    EXPECT_EQ(m_overflows, 0) << "report: the run goes on";
    memory().tell();
    ASSERT_TRUE(control.popEvent(event));
    EXPECT_EQ(event.code, Wsts::SimEvent::MEMORY_LOW);
    ASSERT_TRUE(control.popEvent(event));
    EXPECT_EQ(event.code, Wsts::SimEvent::MEMORY_OVERFLOW);
    EXPECT_EQ(event.a, 20u);
    EXPECT_EQ(event.b, 400u);
    EXPECT_EQ(event.text, "main 40 > Uart 40 > Thing 232");
    memory().tell();
    EXPECT_FALSE(control.popEvent(event));
}

TEST_F(ChipMemory, AnOverflowEndsTheRunOrResetsTheComputer) {
    this->load("budget 300\noverflow stop");
    enter(MAIN);
    enter(HANDLER);
    enter(HANDLER);
    EXPECT_EQ(m_overflows, 1);
    EXPECT_EQ(m_what, Wsts::Memory::Overflow::STOP);
    this->TearDown();
    this->load("budget 300\noverflow reset");
    enter(MAIN);
    enter(HANDLER);
    EXPECT_EQ(m_overflows, 2);
    EXPECT_EQ(m_what, Wsts::Memory::Overflow::RESET);
    EXPECT_EQ(m_calls, "main 16 > Thing 232");
}

TEST_F(ChipMemory, FollowsTheMainThreadAlone) {
    this->load("budget 1000");
    enter(MAIN);
    std::thread([]() { enter(HANDLER); }).join();
    EXPECT_EQ(memory().use().stack, 24u);
}

TEST_F(ChipMemory, TellsOfQueuesButItsOwn) {
    this->load("budget 1000");
    static char flight[8];
    static char ours[8];
    memory().setQueues([]() {
        Wsts::Memory::QueueUse one;
        one.at = flight;
        one.name = "Comp";
        one.depth = 10;
        one.most = 4;
        Wsts::Memory::QueueUse two = one;
        two.most = 5;
        Wsts::Memory::QueueUse other = one;
        other.at = &ours[4];
        return std::vector<Wsts::Memory::QueueUse>{one, two, other};
    });
    memory().ignoreQueue(ours, sizeof(ours));
    Wsts::JsonObj status;
    memory().addTo(status);
    EXPECT_EQ(status.num("memory.queue.Comp.most"), 4);
    EXPECT_EQ(status.num("memory.queue.Comp#2.most"), 5);
    EXPECT_FALSE(status.has("memory.queue.Comp#3.most"));
    memory().setQueues(nullptr);
}

TEST_F(ChipMemory, ATableThatIsNoneMeasuresNothing) {
    std::error_code error;
    EXPECT_FALSE(memory().load("no-such-file", error));
    EXPECT_FALSE(memory().load("/dev/null", error));
    EXPECT_FALSE(Wsts::Memory::active());
    Wsts::JsonObj status;
    memory().addTo(status);
    EXPECT_FALSE(status.has("memory.left"));
}

int main(int argc, char** argv) {
    ::testing::InitGoogleTest(&argc, argv);
    return RUN_ALL_TESTS();
}
