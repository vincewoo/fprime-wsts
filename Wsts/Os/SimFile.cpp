// ======================================================================
// \title  SimFile.cpp
// ======================================================================
#include <Wsts/Os/SimFile.hpp>

#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>

#include <Wsts/Core/Bus.hpp>
#include <Wsts/Core/Control.hpp>
#include <Wsts/Core/Storage.hpp>
#include <Wsts/Os/SimPath.hpp>

namespace Wsts {

namespace {

//! How the actions of the simulation find a file of flight software
bool findFile(const std::string& path, std::string& canonical, std::string& host) {
    return SimPath::resolve(path.c_str(), canonical) == Os::FilePathUtils::VALID &&
           SimPath::map(path.c_str(), host) == Os::FilePathUtils::VALID;
}

const bool s_found = []() {
    Storage::get().setMapper(findFile);
    return true;
}();

std::uint64_t sizeOf(int descriptor) {
    struct stat status = {};
    return (::fstat(descriptor, &status) == 0 && status.st_size > 0) ? static_cast<std::uint64_t>(status.st_size) : 0;
}

}  // namespace

SimFile::SimFile(const SimFile& other) : Os::Posix::File::PosixFile(other) {
    Storage::get().duplicated(const_cast<SimFile&>(other).descriptor(), this->descriptor());
}

int SimFile::descriptor() {
    return static_cast<Os::Posix::File::PosixFileHandle*>(this->getHandle())->m_file_descriptor;
}

Os::FileInterface::Status SimFile::faultStatus(int status) {
    return (status > OP_OK && status < OTHER_ERROR) ? static_cast<Status>(status) : OTHER_ERROR;
}

Os::FileInterface::Status SimFile::open(const char* path, Mode mode, OverwriteType overwrite) {
    std::string mapped;
    const Os::FilePathUtils::Status mappedStatus = SimPath::map(path, mapped);
    if (mappedStatus == Os::FilePathUtils::OUTSIDE_SANDBOX) {
#if WSTS_HAS_FILE_OUTSIDE_SANDBOX
        return OUTSIDE_SANDBOX;
#else
        return NO_PERMISSION;  // this framework's Os::File has no status for it
#endif
    } else if (mappedStatus != Os::FilePathUtils::VALID) {
        // INVALID_PATH or TOO_LONG: the path of flight software cannot name a file
        return INVALID_ARGUMENT;
    }
    Storage::Open file;
    (void)SimPath::resolve(path, file.path);
    file.host = mapped;
    file.append = (mode == OPEN_APPEND);
    file.sync = (mode == OPEN_SYNC_WRITE);
    const bool writes = mode != OPEN_NO_MODE && mode != OPEN_READ;
    const bool faulted = Bus::get().filesFaulted();
    if (faulted) {
        const Bus::FileOutcome outcome =
            Bus::get().fileAccess(Storage::openTarget(file.path), writes ? FaultDir::TO_DEVICE : FaultDir::TO_FLIGHT);
        if (outcome.error) {
            return faultStatus(outcome.status);
        }
    }
    if (writes && !SimPath::makeDirectories(mapped, false)) {
        return NO_PERMISSION;
    }
    struct stat before = {};
    const bool there = faulted && mode == OPEN_CREATE && ::stat(mapped.c_str(), &before) == 0;
    const Status status = Os::Posix::File::PosixFile::open(mapped.c_str(), mode, overwrite);
    if (status == OP_OK) {
        Storage::get().opened(this->descriptor(), file);
        if (faulted && mode == OPEN_CREATE) {
            Bus::get().fileFreed(file.path, there ? static_cast<std::uint64_t>(before.st_size) : 0);
            Storage::get().truncated(file);
        }
    }
    return status;
}

void SimFile::close() {
    // Forgotten first: another task may be given the descriptor as soon as it is closed
    Storage::get().closed(this->descriptor());
    Os::Posix::File::PosixFile::close();
}

Os::FileInterface::Status SimFile::preallocate(FwSizeType offset, FwSizeType length) {
    Storage::Open file;
    if (!Bus::get().filesFaulted() || !Storage::get().find(this->descriptor(), file)) {
        return Os::Posix::File::PosixFile::preallocate(offset, length);
    }
    const Bus::FileOutcome outcome = Bus::get().fileAccess(Storage::target(file.path), FaultDir::TO_DEVICE);
    if (outcome.error) {
        return faultStatus(outcome.status);
    }
    const std::uint64_t size = sizeOf(this->descriptor());
    const std::uint64_t end = static_cast<std::uint64_t>(offset) + length;
    const std::uint64_t growth = (end > size) ? end - size : 0;
    if (Bus::get().fileGrow(file.path, growth, true) < growth) {
        return NO_SPACE;
    }
    Storage::get().willWrite(file, size, size);
    const Status status = Os::Posix::File::PosixFile::preallocate(offset, length);
    if (status != OP_OK) {
        Bus::get().fileFreed(file.path, growth);
    }
    return status;
}

Os::FileInterface::Status SimFile::flush() {
    Storage::Open file;
    if (!Bus::get().filesFaulted() || !Storage::get().find(this->descriptor(), file)) {
        return Os::Posix::File::PosixFile::flush();
    }
    const Bus::FileOutcome outcome = Bus::get().fileAccess(Storage::target(file.path), FaultDir::TO_DEVICE);
    if (outcome.error) {
        return faultStatus(outcome.status);
    }
    const Status status = Os::Posix::File::PosixFile::flush();
    if (status == OP_OK) {
        Storage::get().synced(file.host);
    }
    return status;
}

Os::FileInterface::Status SimFile::read(U8* buffer, FwSizeType& size, WaitType wait) {
    const Status status = Os::Posix::File::PosixFile::read(buffer, size, wait);
    Storage::Open file;
    if (status != OP_OK || !Bus::get().filesFaulted() || !Storage::get().find(this->descriptor(), file)) {
        return status;
    }
    Bytes data(buffer, buffer + size);
    const Bus::FileOutcome outcome = Bus::get().fileData(file.path, FaultDir::TO_FLIGHT, data);
    if (outcome.error || outcome.lost) {
        // Nothing was read: the file is where it was
        (void)::lseek(this->descriptor(), -static_cast<off_t>(size), SEEK_CUR);
        size = 0;
        return outcome.error ? faultStatus(outcome.status) : OP_OK;
    }
    (void)std::copy(data.begin(), data.end(), buffer);
    return OP_OK;
}

Os::FileInterface::Status SimFile::write(const U8* buffer, FwSizeType& size, WaitType wait) {
    Storage::Open file;
    if (!Bus::get().filesFaulted() || !Storage::get().find(this->descriptor(), file)) {
        return Os::Posix::File::PosixFile::write(buffer, size, wait);
    }
    Bytes data(buffer, buffer + size);
    const Bus::FileOutcome outcome = Bus::get().fileData(file.path, FaultDir::TO_DEVICE, data);
    if (outcome.error) {
        size = 0;
        return faultStatus(outcome.status);
    }
    if (outcome.lost) {
        if (!file.append) {
            (void)::lseek(this->descriptor(), static_cast<off_t>(size), SEEK_CUR);
        }
        return OP_OK;
    }
    // Where it goes, how much of that is new, and how much of the new fits
    const std::uint64_t length = sizeOf(this->descriptor());
    const off_t position = ::lseek(this->descriptor(), 0, SEEK_CUR);
    const std::uint64_t begin = (file.append || position < 0) ? length : static_cast<std::uint64_t>(position);
    const std::uint64_t end = begin + data.size();
    const std::uint64_t growth = (end > length && !data.empty()) ? end - length : 0;
    const std::uint64_t room = Bus::get().fileGrow(file.path, growth);
    const std::uint64_t reached = end - (growth - room);
    const std::uint64_t fits = (reached > begin) ? reached - begin : 0;
    bool cut = false;
    const std::uint64_t until = Bus::get().fileCut(file.path, fits, cut);
    const bool syncs = (wait == WaitType::WAIT || file.sync) && !cut;
    if (!syncs && until > 0) {
        Storage::get().willWrite(file, begin, length);
    }
    FwSizeType written = static_cast<FwSizeType>(until);
    Status status = OP_OK;
    if (written > 0 || data.empty()) {
        status = Os::Posix::File::PosixFile::write(data.empty() ? buffer : data.data(), written,
                                                   syncs ? WaitType::WAIT : WaitType::NO_WAIT);
    }
    if (cut) {
        Control::get().rebootNow(BootKind::RESET, "cut off while it wrote " + file.path);
    }
    if (syncs && status == OP_OK) {
        Storage::get().synced(file.host);
    }
    size = written;
    return (status == OP_OK && room < growth) ? NO_SPACE : status;
}

}  // namespace Wsts
