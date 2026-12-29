// ======================================================================
// \title  config/FileSystemSelection.hpp
// \brief  Makes Wsts::SimFileSystem the Os::FileSystem of a build that chooses Wsts_Os_File
//
// For the F Prime after v4.4, which selects its Os implementations when it compiles: the framework
// puts this header at config/FileSystemSelection.hpp. Before, Default*.cpp beside it does the same.
// ======================================================================
#ifndef CONFIG_FILESYSTEMSELECTION_HPP
#define CONFIG_FILESYSTEMSELECTION_HPP

#include <Wsts/Os/SimFileSystem.hpp>

namespace Os {
namespace Selected {
using FileSystem = Wsts::SimFileSystem;
}  // namespace Selected
}  // namespace Os

#endif
