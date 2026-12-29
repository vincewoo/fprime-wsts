// ======================================================================
// \title  StorageTests.cpp
// \brief  Faults of storage, as flight software meets them through Os::File and Os::FileSystem
// ======================================================================
#include <gtest/gtest.h>

#include <sys/stat.h>
#include <unistd.h>

#include <cstdlib>
#include <fstream>
#include <sstream>
#include <string>

#include <Os/Directory.hpp>
#include <Os/File.hpp>
#include <Os/FileSystem.hpp>
#include <Wsts/Core/Boot.hpp>
#include <Wsts/Core/Control.hpp>
#include <Wsts/Core/Storage.hpp>
#include <Wsts/Os/SimPath.hpp>

using Wsts::Boot;
using Wsts::Bus;
using Wsts::Control;
using Wsts::JsonObj;
using Wsts::Storage;

int main(int argc, char** argv) {
    ::testing::InitGoogleTest(&argc, argv);
    return RUN_ALL_TESTS();
}

class StorageFaults : public ::testing::Test {
  protected:
    void SetUp() override {
        char pattern[] = "/tmp/wsts-storage-XXXXXX";
        ASSERT_NE(::mkdtemp(pattern), nullptr);
        this->base = pattern;
        ::setenv("WSTS_FILES_DIR", (this->base + "/files").c_str(), 1);
        ASSERT_EQ(::mkdir((this->base + "/files").c_str(), 0755), 0);
        Wsts::SimPath::setWorkingDirectory("/");
        Control::get().reset();
    }
    void TearDown() override {
        Control::get().reset();
        ::unsetenv("WSTS_FILES_DIR");
    }

    static std::string act(const std::string& line) {
        std::string error;
        return Control::get().execLine(line, error) ? "" : error;
    }
    static void fault(const std::string& target, const std::string& kind, unsigned arg = 0, const std::string& more = "") {
        ASSERT_EQ(act("{\"op\": \"fault_set\", \"endpoint\": \"" + target + "\", \"kind\": \"" + kind + "\", \"arg\": " +
                      std::to_string(arg) + more + "}"), "");
    }
    //! The computer reboots: what a new process of the deployment does first
    void boot(std::uint64_t number) {
        if (number > 1) {
            Control::get().reset();
        }
        ASSERT_TRUE(Boot::get().open(this->base + "/boot.state", number, "test"));
        if (number > 1) {
            Control::get().resumeWorld();
        } else {
            Storage::get().rollBack();
        }
    }

    static Os::File::Status write(Os::File& file, const std::string& text, FwSizeType& size,
                                  Os::File::WaitType wait = Os::File::WAIT) {
        size = text.size();
        return file.write(reinterpret_cast<const U8*>(text.data()), size, wait);
    }
    static Os::File::Status put(const std::string& path, const std::string& text,
                                Os::File::Mode mode = Os::File::OPEN_CREATE,
                                Os::File::WaitType wait = Os::File::WAIT) {
        Os::File file;
        Os::File::Status status = file.open(path.c_str(), mode, Os::File::OVERWRITE);
        FwSizeType size = 0;
        return status == Os::File::OP_OK ? write(file, text, size, wait) : status;
    }
    static Os::File::Status take(const std::string& path, std::string& text) {
        Os::File file;
        text.clear();
        const Os::File::Status status = file.open(path.c_str(), Os::File::OPEN_READ);
        U8 buffer[256];
        FwSizeType size = sizeof buffer;
        const Os::File::Status read = status == Os::File::OP_OK ? file.read(buffer, size, Os::File::WAIT) : status;
        if (read == Os::File::OP_OK) {
            text.assign(reinterpret_cast<const char*>(buffer), size);
        }
        return read;
    }
    //! What is stored, past any fault
    std::string stored(const std::string& path) const {
        std::ifstream file(this->base + "/files" + path, std::ios::binary);
        std::stringstream text;
        text << file.rdbuf();
        return file.is_open() ? text.str() : "(no file)";
    }

    std::string base;
};

TEST_F(StorageFaults, APatternNamesFiles) {
    EXPECT_TRUE(Storage::matches("/ram0/PrmDb.dat", "/ram0/PrmDb.dat"));
    EXPECT_FALSE(Storage::matches("/ram0/PrmDb.dat", "/ram0/PrmDb.dat2"));
    EXPECT_TRUE(Storage::matches("*", "/a/b"));
    EXPECT_TRUE(Storage::matches("/ram0/*", "/ram0/logs/a.log"));
    EXPECT_TRUE(Storage::matches("/ram0/*", "/ram0/"));
    EXPECT_FALSE(Storage::matches("/ram0/*", "/ram1/a.log"));
    EXPECT_TRUE(Storage::matches("*.dat", "/ram0/a.dat.dat"));
    EXPECT_TRUE(Storage::matches("/r*0/*.d*t", "/ram0/x/a.dat"));
    EXPECT_FALSE(Storage::matches("/r*0/*.dat", "/ram0/x/a.da"));
    EXPECT_FALSE(Storage::matches("", "/a"));
}

TEST_F(StorageFaults, AWriteFailsAsOftenAsAskedAndOpeningIsATargetOfItsOwn) {
    fault("file:/ram0/a.dat", "error", 3, R"(, "count": 1, "dir": "to_device")");
    EXPECT_EQ(put("/ram0/b.dat", "other"), Os::File::OP_OK);
    Os::File file;
    ASSERT_EQ(file.open("/ram0/a.dat", Os::File::OPEN_CREATE), Os::File::OP_OK);
    FwSizeType size = 0;
    EXPECT_EQ(write(file, "one", size), Os::File::NO_PERMISSION);
    EXPECT_EQ(size, 0u);
    EXPECT_EQ(write(file, "two", size), Os::File::OP_OK) << "the fault has worn off";
    file.close();
    EXPECT_EQ(this->stored("/ram0/a.dat"), "two");
    EXPECT_FALSE(Bus::get().filesFaulted());

    fault("file:/ram0/*:open", "error", 0, R"(, "dir": "to_device")");
    EXPECT_EQ(put("/ram0/a.dat", "three"), Os::File::OTHER_ERROR);
    EXPECT_EQ(this->stored("/ram0/a.dat"), "two") << "it is not even truncated";
    std::string text;
    EXPECT_EQ(take("/ram0/a.dat", text), Os::File::OP_OK);
    EXPECT_EQ(text, "two");
    EXPECT_EQ(Os::FileSystem::createDirectory("/ram0/new"), Os::FileSystem::OTHER_ERROR);
}

TEST_F(StorageFaults, ReadsFailOrComeBackDamaged) {
    ASSERT_EQ(put("/a.dat", "ABCD"), Os::File::OP_OK);
    std::string text;
    fault("file:/a.dat", "corrupt", 0x20, R"(, "dir": "to_flight", "count": 1)");
    EXPECT_EQ(take("/a.dat", text), Os::File::OP_OK);
    EXPECT_EQ(text, "abcd");
    fault("file:/a.dat", "stuck", 0x55, R"(, "dir": "to_flight", "count": 1)");
    EXPECT_EQ(take("/a.dat", text), Os::File::OP_OK);
    EXPECT_EQ(text, "UUUU");
    fault("file:/a.dat", "drop", 0, R"(, "dir": "to_flight", "count": 1)");
    EXPECT_EQ(take("/a.dat", text), Os::File::OP_OK);
    EXPECT_EQ(text, "");
    fault("file:/a.dat", "bit_errors", 8, R"(, "dir": "to_flight", "count": 1)");
    EXPECT_EQ(take("/a.dat", text), Os::File::OP_OK);

    // A read that failed can be tried again
    fault("file:/a.dat", "error", 0, R"(, "dir": "to_flight", "count": 1)");
    Os::File file;
    ASSERT_EQ(file.open("/a.dat", Os::File::OPEN_READ), Os::File::OP_OK);
    U8 buffer[4] = {0};
    FwSizeType size = 4;
    EXPECT_EQ(file.read(buffer, size, Os::File::WAIT), Os::File::OTHER_ERROR);
    EXPECT_EQ(size, 0u);
    size = 4;
    EXPECT_EQ(file.read(buffer, size, Os::File::WAIT), Os::File::OP_OK);
    EXPECT_EQ(std::string(reinterpret_cast<char*>(buffer), size), "ABCD");
    EXPECT_EQ(this->stored("/a.dat"), "ABCD");
}

TEST_F(StorageFaults, WritesArriveDamagedOrNotAtAll) {
    fault("file:*", "corrupt", 0x20, R"(, "count": 1)");
    EXPECT_EQ(put("/a.dat", "ABCD"), Os::File::OP_OK);
    EXPECT_EQ(this->stored("/a.dat"), "abcd");
    // A lost write: the file goes on after it, and has what was there
    fault("file:*", "drop", 0, R"(, "count": 1)");
    Os::File file;
    ASSERT_EQ(file.open("/a.dat", Os::File::OPEN_WRITE), Os::File::OP_OK);
    FwSizeType size = 0;
    EXPECT_EQ(write(file, "12", size), Os::File::OP_OK);
    EXPECT_EQ(size, 2u);
    EXPECT_EQ(write(file, "34", size), Os::File::OP_OK);
    EXPECT_EQ(this->stored("/a.dat"), "ab34");
}

TEST_F(StorageFaults, AFullStorageTakesWhatFitsAndDeletingMakesRoom) {
    ASSERT_EQ(put("/ram0/old.log", "0123456789"), Os::File::OP_OK);
    fault("file:/ram0/*", "full", 4);
    FwSizeType total = 0;
    FwSizeType left = 0;
    ASSERT_EQ(Os::FileSystem::getFreeSpace("/ram0", total, left), Os::FileSystem::OP_OK);
    EXPECT_EQ(left, 4u);

    Os::File file;
    FwSizeType size = 0;
    ASSERT_EQ(file.open("/ram0/new.log", Os::File::OPEN_CREATE), Os::File::OP_OK);
    EXPECT_EQ(write(file, "abc", size), Os::File::OP_OK);
    EXPECT_EQ(write(file, "def", size), Os::File::NO_SPACE);
    EXPECT_EQ(size, 1u);
    EXPECT_EQ(this->stored("/ram0/new.log"), "abcd");
    EXPECT_EQ(write(file, "e", size), Os::File::NO_SPACE);
    EXPECT_EQ(put("/tffs0/other", "elsewhere"), Os::File::OP_OK);
    EXPECT_EQ(put("/ram0/old.log", "9876543210", Os::File::OPEN_WRITE), Os::File::OP_OK) << "nothing new to store";
    EXPECT_EQ(file.preallocate(0, 100), Os::File::NO_SPACE);

    ASSERT_EQ(Os::FileSystem::removeFile("/ram0/old.log"), Os::FileSystem::OP_OK);
    ASSERT_EQ(Os::FileSystem::getFreeSpace("/ram0", total, left), Os::FileSystem::OP_OK);
    EXPECT_EQ(left, 10u);
    EXPECT_EQ(write(file, "efgh", size), Os::File::OP_OK);
    file.close();
    EXPECT_EQ(put("/ram0/new.log", "now 14 bytes..", Os::File::OPEN_CREATE), Os::File::OP_OK) << "truncating made room";
    EXPECT_EQ(put("/ram0/new.log", "!", Os::File::OPEN_APPEND), Os::File::NO_SPACE);
}

TEST_F(StorageFaults, WhatIsLeftOfAFullStorageOutlastsAReboot) {
    this->boot(1);
    fault("file:*", "full", 10);
    ASSERT_EQ(put("/a", "123456"), Os::File::OP_OK);
    this->boot(2);
    ASSERT_EQ(Bus::get().faults().size(), 1u);
    EXPECT_EQ(Bus::get().faults()[0].arg, 4u);
    EXPECT_EQ(put("/a", "78901", Os::File::OPEN_APPEND), Os::File::NO_SPACE);
    EXPECT_EQ(this->stored("/a"), "1234567890");
}

TEST_F(StorageFaults, RenamingAndRemovingFail) {
    ASSERT_EQ(put("/a", "new"), Os::File::OP_OK);
    ASSERT_EQ(put("/b", "old"), Os::File::OP_OK);
    fault("file:/b", "error", 3);
    EXPECT_EQ(Os::FileSystem::rename("/a", "/b"), Os::FileSystem::NO_PERMISSION);
    EXPECT_EQ(Os::FileSystem::removeFile("/b"), Os::FileSystem::NO_PERMISSION);
    EXPECT_EQ(this->stored("/b"), "old");
    Os::File file;
    ASSERT_EQ(file.open("/b", Os::File::OPEN_WRITE), Os::File::OP_OK);
    EXPECT_EQ(file.flush(), Os::File::NO_PERMISSION);
}

TEST_F(StorageFaults, TheComputerIsResetInTheMiddleOfAWrite) {
    ::testing::FLAGS_gtest_death_test_style = "fast";
    for (const unsigned at : {0u, 3u, 5u, 8u}) {
        (void)::unlink((this->base + "/files/a").c_str());
        EXPECT_EXIT(
            {
                fault("file:/a", "cut_off", at);
                Os::File file;
                FwSizeType size = 0;
                (void)file.open("/a", Os::File::OPEN_CREATE);
                (void)write(file, "12345", size);
                (void)write(file, "67890", size);
                ::_exit(0);
            },
            ::testing::ExitedWithCode(Boot::EXIT_CODE), "cut off while it wrote /a");
    }
}

TEST_F(StorageFaults, AWriteThatIsCutOffIsStoredUpToThere) {
    ::testing::FLAGS_gtest_death_test_style = "fast";  // the child has this test's files
    EXPECT_EXIT(
        {
            this->boot(1);
            fault("file:/a", "cut_off", 7);
            (void)put("/a", "1234567890");
            ::_exit(0);
        },
        ::testing::ExitedWithCode(Boot::EXIT_CODE), "");
    EXPECT_EQ(this->stored("/a"), "1234567");
    this->boot(2);
    EXPECT_EQ(Boot::get().kind(), Wsts::BootKind::RESET);
    EXPECT_TRUE(Bus::get().faults().empty()) << "once only";
    EXPECT_EQ(put("/a", "1234567890"), Os::File::OP_OK);
}

TEST_F(StorageFaults, AResetLosesWhatWasNotSynced) {
    this->boot(1);
    fault("file:/ram0/*", "unsynced");
    // Appended, overwritten, new, truncated and written again, synced after all, and another storage
    ASSERT_EQ(put("/ram0/appended", "kept"), Os::File::OP_OK);
    ASSERT_EQ(put("/ram0/appended", " lost", Os::File::OPEN_APPEND, Os::File::NO_WAIT), Os::File::OP_OK);
    ASSERT_EQ(put("/ram0/appended", " too", Os::File::OPEN_APPEND, Os::File::NO_WAIT), Os::File::OP_OK);
    ASSERT_EQ(put("/ram0/over", "original"), Os::File::OP_OK);
    ASSERT_EQ(put("/ram0/over", "CHANGED and longer", Os::File::OPEN_WRITE, Os::File::NO_WAIT), Os::File::OP_OK);
    ASSERT_EQ(put("/ram0/new", "lost", Os::File::OPEN_CREATE, Os::File::NO_WAIT), Os::File::OP_OK);
    ASSERT_EQ(put("/ram0/again", "first"), Os::File::OP_OK);
    ASSERT_EQ(put("/ram0/again", "second", Os::File::OPEN_CREATE, Os::File::NO_WAIT), Os::File::OP_OK);
    {
        Os::File file;
        FwSizeType size = 0;
        ASSERT_EQ(file.open("/ram0/flushed", Os::File::OPEN_CREATE), Os::File::OP_OK);
        ASSERT_EQ(write(file, "kept", size, Os::File::NO_WAIT), Os::File::OP_OK);
        ASSERT_EQ(file.flush(), Os::File::OP_OK);
    }
    ASSERT_EQ(put("/ram0/sync", "kept", Os::File::OPEN_SYNC_WRITE, Os::File::NO_WAIT), Os::File::OP_OK);
    ASSERT_EQ(put("/tffs0/other", "kept", Os::File::OPEN_CREATE, Os::File::NO_WAIT), Os::File::OP_OK);
    EXPECT_EQ(this->stored("/ram0/appended"), "kept lost too") << "flight software sees what it wrote until then";

    this->boot(2);
    EXPECT_EQ(this->stored("/ram0/appended"), "kept");
    EXPECT_EQ(this->stored("/ram0/over"), "original");
    EXPECT_EQ(this->stored("/ram0/new"), "");
    EXPECT_EQ(this->stored("/ram0/again"), "");
    EXPECT_EQ(this->stored("/ram0/flushed"), "kept");
    EXPECT_EQ(this->stored("/ram0/sync"), "kept");
    EXPECT_EQ(this->stored("/tffs0/other"), "kept");
    ASSERT_EQ(Bus::get().faults().size(), 1u);
    EXPECT_EQ(Bus::get().faults()[0].hits, 4u);
    EXPECT_NE(::access((this->base + "/boot.state.unsynced").c_str(), F_OK), 0);
    // It goes on in this boot
    ASSERT_EQ(put("/ram0/appended", " lost", Os::File::OPEN_APPEND, Os::File::NO_WAIT), Os::File::OP_OK);
    this->boot(3);
    EXPECT_EQ(this->stored("/ram0/appended"), "kept");
}

TEST_F(StorageFaults, AFileRenamedOverAGoodOneWithoutASyncIsEmpty) {
    this->boot(1);
    fault("file:*", "unsynced");
    fault("file:*", "full", 100);
    ASSERT_EQ(put("/PrmDb.dat", "good"), Os::File::OP_OK);
    ASSERT_EQ(put("/PrmDb.tmp", "better", Os::File::OPEN_CREATE, Os::File::NO_WAIT), Os::File::OP_OK);
    ASSERT_EQ(Os::FileSystem::rename("/PrmDb.tmp", "/PrmDb.dat"), Os::FileSystem::OP_OK);
    ASSERT_EQ(put("/gone", "x", Os::File::OPEN_CREATE, Os::File::NO_WAIT), Os::File::OP_OK);
    ASSERT_EQ(Os::FileSystem::removeFile("/gone"), Os::FileSystem::OP_OK);
    this->boot(2);
    EXPECT_EQ(this->stored("/PrmDb.dat"), "");
    EXPECT_EQ(this->stored("/gone"), "(no file)");
    for (const Wsts::Fault& fault : Bus::get().faults()) {
        EXPECT_TRUE(fault.kind != Wsts::FaultKind::FULL || fault.arg == 100u) << "what was lost takes no room";
    }
}

TEST_F(StorageFaults, WithoutTheFaultNothingIsLost) {
    this->boot(1);
    fault("file:*", "unsynced");
    ASSERT_EQ(put("/a", "written", Os::File::OPEN_CREATE, Os::File::NO_WAIT), Os::File::OP_OK);
    ASSERT_EQ(act(R"({"op": "fault_clear", "endpoint": "file:*"})"), "");
    this->boot(2);
    EXPECT_EQ(this->stored("/a"), "written");
}

TEST_F(StorageFaults, AFileIsDamagedFromOutside) {
    ASSERT_EQ(put("/ram0/a", "ABCDEF"), Os::File::OP_OK);
    EXPECT_EQ(act(R"({"op": "file_corrupt", "path": "/ram0/a", "offset": 1, "count": 2, "mask": 32})"), "");
    EXPECT_EQ(this->stored("/ram0/a"), "AbcDEF");
    EXPECT_EQ(act(R"({"op": "file_corrupt", "path": "ram0/a", "offset": -1, "mask": 32})"), "");
    EXPECT_EQ(this->stored("/ram0/a"), "AbcDEf");
    EXPECT_EQ(act(R"({"op": "file_truncate", "path": "/ram0/a", "size": 3})"), "");
    EXPECT_EQ(this->stored("/ram0/a"), "Abc");
    EXPECT_NE(act(R"({"op": "file_corrupt", "path": "/ram0/a", "offset": 2, "count": 2})").find("has 3 bytes"), std::string::npos);
    EXPECT_NE(act(R"({"op": "file_corrupt", "path": "/ram0/a", "offset": -4})"), "");
    EXPECT_NE(act(R"({"op": "file_corrupt", "path": "/ram0/a", "count": 0})"), "");
    EXPECT_NE(act(R"({"op": "file_truncate", "path": "/ram0/a", "size": 4})"), "");
    EXPECT_NE(act(R"({"op": "file_truncate", "path": "/none"})").find("no file"), std::string::npos);
    EXPECT_NE(act(R"({"op": "file_truncate", "path": "/ram0"})"), "");
    EXPECT_NE(act(R"({"op": "file_corrupt"})"), "");
}

TEST_F(StorageFaults, AFaultThatCannotBeIsRefused) {
    const auto refused = [](const std::string& target, const std::string& kind, const std::string& more = "") {
        return act("{\"op\": \"fault_set\", \"endpoint\": \"" + target + "\", \"kind\": \"" + kind + "\"" + more + "}");
    };
    EXPECT_NE(refused("file:PrmDb.dat", "error").find("starts with /"), std::string::npos);
    EXPECT_NE(refused("file:", "error"), "");
    EXPECT_NE(refused("file:/a", "duplicate"), "");
    EXPECT_NE(refused("file:/a", "slow"), "");
    EXPECT_NE(refused("file:/a:open", "full"), "");
    EXPECT_NE(refused("file:/a", "error", R"(, "arg": 12)"), "");
    EXPECT_NE(refused("uart", "full").find("fault of files"), std::string::npos);
    EXPECT_NE(refused("task:x", "unsynced"), "");
    EXPECT_NE(refused("file:/a", "bit_errors"), "");
    EXPECT_FALSE(Bus::get().filesFaulted());
}

TEST_F(StorageFaults, ACopyOfAnOpenFileIsTheSameFile) {
    Os::File file;
    ASSERT_EQ(file.open("/a", Os::File::OPEN_CREATE), Os::File::OP_OK);
    Os::File copy(file);
    fault("file:/a", "error");
    FwSizeType size = 0;
    EXPECT_EQ(write(copy, "x", size), Os::File::OTHER_ERROR);
}
