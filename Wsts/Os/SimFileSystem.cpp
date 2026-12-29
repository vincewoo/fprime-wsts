// ======================================================================
// \title  SimFileSystem.cpp
// ======================================================================
#include <Wsts/Os/SimFileSystem.hpp>

#include <sys/stat.h>

#include <algorithm>
#include <cstring>

#include <Fw/Types/Assert.hpp>
#include <Os/File.hpp>
#include <Wsts/Core/Bus.hpp>
#include <Wsts/Core/Storage.hpp>
#include <Wsts/Os/SimFile.hpp>
#include <Wsts/Os/SimPath.hpp>

namespace Wsts {

namespace {
//! \brief the status of a mapped path, in the terms of Os::FileSystem
//!
//! Its status has no outside-the-sandbox: a path flight software may not use is a path
//! it may not name at all
Os::FileSystemInterface::Status fileSystemStatus(Os::FilePathUtils::Status status) {
    switch (status) {
        case Os::FilePathUtils::VALID:
            return Os::FileSystemInterface::OP_OK;
        case Os::FilePathUtils::TOO_LONG:
            return Os::FileSystemInterface::BUFFER_TOO_SMALL;
        default:
            return Os::FileSystemInterface::INVALID_PATH;
    }
}

//! \brief the canonical path of one that has been mapped
std::string canonical(const char* path) {
    std::string resolved;
    (void)SimPath::resolve(path, resolved);
    return resolved;
}

//! \brief whether a fault makes a change of the file system fail, and with which status
//!
//! The faults are armed with a status of Os::File
bool fails(const std::string& path, const std::string& also, Os::FileSystemInterface::Status& status) {
    if (!Bus::get().filesFaulted()) {
        return false;
    }
    const Bus::FileOutcome outcome =
        Bus::get().fileAccess(Storage::target(path), FaultDir::TO_DEVICE, also.empty() ? also : Storage::target(also));
    switch (SimFile::faultStatus(outcome.status)) {
        case Os::File::DOESNT_EXIST:
            status = Os::FileSystemInterface::DOESNT_EXIST;
            break;
        case Os::File::NO_SPACE:
            status = Os::FileSystemInterface::NO_SPACE;
            break;
        case Os::File::NO_PERMISSION:
            status = Os::FileSystemInterface::NO_PERMISSION;
            break;
        case Os::File::FILE_EXISTS:
            status = Os::FileSystemInterface::ALREADY_EXISTS;
            break;
        case Os::File::NOT_SUPPORTED:
            status = Os::FileSystemInterface::NOT_SUPPORTED;
            break;
        case Os::File::NO_MORE_RESOURCES:
            status = Os::FileSystemInterface::FILE_LIMIT;
            break;
        default:
            status = Os::FileSystemInterface::OTHER_ERROR;
            break;
    }
    return outcome.error;
}

std::uint64_t fileSize(const std::string& host) {
    struct stat status = {};
    return (::stat(host.c_str(), &status) == 0 && S_ISREG(status.st_mode)) ? static_cast<std::uint64_t>(status.st_size) : 0;
}
}  // namespace

Os::FileSystemInterface::Status SimFileSystem::_removeDirectory(const char* path) {
    std::string mapped;
    const Os::FilePathUtils::Status mappedStatus = SimPath::map(path, mapped);
    if (mappedStatus != Os::FilePathUtils::VALID) {
        return fileSystemStatus(mappedStatus);
    }
    Status status = OP_OK;
    if (fails(canonical(path), "", status)) {
        return status;
    }
    return Os::Posix::FileSystem::PosixFileSystem::_removeDirectory(mapped.c_str());
}

Os::FileSystemInterface::Status SimFileSystem::_removeFile(const char* path) {
    std::string mapped;
    const Os::FilePathUtils::Status mappedStatus = SimPath::map(path, mapped);
    if (mappedStatus != Os::FilePathUtils::VALID) {
        return fileSystemStatus(mappedStatus);
    }
    const std::string file = canonical(path);
    Status status = OP_OK;
    if (fails(file, "", status)) {
        return status;
    }
    const std::uint64_t size = fileSize(mapped);
    status = Os::Posix::FileSystem::PosixFileSystem::_removeFile(mapped.c_str());
    if (status == OP_OK) {
        Bus::get().fileFreed(file, size);
        Storage::get().removed(mapped);
    }
    return status;
}

Os::FileSystemInterface::Status SimFileSystem::_rename(const char* sourcePath, const char* destPath) {
    std::string mappedSource;
    const Os::FilePathUtils::Status sourceStatus = SimPath::map(sourcePath, mappedSource);
    if (sourceStatus != Os::FilePathUtils::VALID) {
        return fileSystemStatus(sourceStatus);
    }
    std::string mappedDest;
    const Os::FilePathUtils::Status destStatus = SimPath::map(destPath, mappedDest);
    if (destStatus != Os::FilePathUtils::VALID) {
        return fileSystemStatus(destStatus);
    }
    const std::string dest = canonical(destPath);
    Status status = OP_OK;
    if (fails(dest, canonical(sourcePath), status)) {
        return status;
    }
    const std::uint64_t replaced = (mappedSource == mappedDest) ? 0 : fileSize(mappedDest);
    status = Os::Posix::FileSystem::PosixFileSystem::_rename(mappedSource.c_str(), mappedDest.c_str());
    if (status == OP_OK) {
        Bus::get().fileFreed(dest, replaced);
        Storage::get().renamed(mappedSource, dest, mappedDest);
    }
    return status;
}

Os::FileSystemInterface::Status SimFileSystem::_getFreeSpace(const char* path, FwSizeType& totalBytes,
                                                             FwSizeType& freeBytes) {
    std::string mapped;
    const Os::FilePathUtils::Status mappedStatus = SimPath::map(path, mapped);
    if (mappedStatus != Os::FilePathUtils::VALID) {
        return fileSystemStatus(mappedStatus);
    }
    const Status status = Os::Posix::FileSystem::PosixFileSystem::_getFreeSpace(mapped.c_str(), totalBytes, freeBytes);
    std::uint64_t room = 0;
    if (status == OP_OK && Bus::get().filesFaulted() && Bus::get().fileRoom(canonical(path), room)) {
        freeBytes = std::min<FwSizeType>(freeBytes, static_cast<FwSizeType>(room));
    }
    return status;
}

Os::FileSystemInterface::Status SimFileSystem::_getPathType(const char* path, PathType& pathType) {
    std::string mapped;
    const Os::FilePathUtils::Status mappedStatus = SimPath::map(path, mapped);
    if (mappedStatus != Os::FilePathUtils::VALID) {
        return fileSystemStatus(mappedStatus);
    }
    return Os::Posix::FileSystem::PosixFileSystem::_getPathType(mapped.c_str(), pathType);
}

Os::FileSystemInterface::Status SimFileSystem::_getWorkingDirectory(char* path, FwSizeType bufferSize) {
    FW_ASSERT(path != nullptr);
    const std::string workingDirectory = SimPath::workingDirectory();
    if (bufferSize < workingDirectory.size() + 1) {
        return BUFFER_TOO_SMALL;
    }
    (void)std::memcpy(path, workingDirectory.c_str(), workingDirectory.size() + 1);
    return OP_OK;
}

Os::FileSystemInterface::Status SimFileSystem::_changeWorkingDirectory(const char* path) {
    std::string canonical;
    const Os::FilePathUtils::Status resolve = SimPath::resolve(path, canonical);
    if (resolve != Os::FilePathUtils::VALID) {
        return fileSystemStatus(resolve);
    }
    // The canonical path is absolute, so this puts the sandbox in front of it
    std::string mapped;
    const Os::FilePathUtils::Status mappedStatus = SimPath::map(canonical.c_str(), mapped);
    if (mappedStatus != Os::FilePathUtils::VALID) {
        return fileSystemStatus(mappedStatus);
    }
    // Like the POSIX implementation, a working directory that is not there is an error,
    // not a directory that will be made by the next write
    PathType pathType = PathType::NOT_EXIST;
    const Status typeStatus = Os::Posix::FileSystem::PosixFileSystem::_getPathType(mapped.c_str(), pathType);
    if (typeStatus != OP_OK) {
        return typeStatus;
    }
    if (pathType != PathType::DIRECTORY) {
        return NOT_DIR;
    }
    SimPath::setWorkingDirectory(canonical);
    return OP_OK;
}

}  // namespace Wsts
