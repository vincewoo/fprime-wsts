// ======================================================================
// \title  SimDirectory.cpp
// ======================================================================
#include <Wsts/Os/SimDirectory.hpp>

#include <Os/File.hpp>
#include <Wsts/Core/Bus.hpp>
#include <Wsts/Core/Storage.hpp>
#include <Wsts/Os/SimFile.hpp>
#include <Wsts/Os/SimPath.hpp>

namespace Wsts {

Os::DirectoryInterface::Status SimDirectory::open(const char* path, OpenMode mode) {
    std::string mapped;
    const Os::FilePathUtils::Status mappedStatus = SimPath::map(path, mapped);
    if (mappedStatus != Os::FilePathUtils::VALID) {
        // The directory status has neither outside-the-sandbox nor a too-long path
        return OTHER_ERROR;
    }
    if (Bus::get().filesFaulted()) {
        std::string canonical;
        (void)SimPath::resolve(path, canonical);
        const Bus::FileOutcome outcome = Bus::get().fileAccess(
            Storage::openTarget(canonical), mode == OpenMode::READ ? FaultDir::TO_FLIGHT : FaultDir::TO_DEVICE);
        if (outcome.error) {
            switch (SimFile::faultStatus(outcome.status)) {
                case Os::File::DOESNT_EXIST:
                    return DOESNT_EXIST;
                case Os::File::NO_PERMISSION:
                    return NO_PERMISSION;
                case Os::File::FILE_EXISTS:
                    return ALREADY_EXISTS;
                case Os::File::NOT_SUPPORTED:
                    return NOT_SUPPORTED;
                default:
                    return OTHER_ERROR;
            }
        }
    }
    if (mode != OpenMode::READ && !SimPath::makeDirectories(mapped, mode == OpenMode::CREATE_IF_MISSING)) {
        return NO_PERMISSION;
    }
    return Os::Posix::Directory::PosixDirectory::open(mapped.c_str(), mode);
}

}  // namespace Wsts
