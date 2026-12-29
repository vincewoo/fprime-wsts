// ======================================================================
// \title  config/DirectorySelection.hpp
// \brief  Makes Wsts::SimDirectory the Os::Directory of a build that chooses Wsts_Os_File
//
// For the F Prime after v4.4, which selects its Os implementations when it compiles: the framework
// puts this header at config/DirectorySelection.hpp. Before, Default*.cpp beside it does the same.
// ======================================================================
#ifndef CONFIG_DIRECTORYSELECTION_HPP
#define CONFIG_DIRECTORYSELECTION_HPP

#include <Wsts/Os/SimDirectory.hpp>

namespace Os {
namespace Selected {
using Directory = Wsts::SimDirectory;
}  // namespace Selected
}  // namespace Os

#endif
