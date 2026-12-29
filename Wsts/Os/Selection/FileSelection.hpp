// ======================================================================
// \title  config/FileSelection.hpp
// \brief  Makes Wsts::SimFile the Os::File of a build that chooses Wsts_Os_File
//
// For the F Prime after v4.4, which selects its Os implementations when it compiles: the framework
// puts this header at config/FileSelection.hpp. Before, Default*.cpp beside it does the same.
// ======================================================================
#ifndef CONFIG_FILESELECTION_HPP
#define CONFIG_FILESELECTION_HPP

#include <Wsts/Os/SimFile.hpp>

namespace Os {
namespace Selected {
using File = Wsts::SimFile;
}  // namespace Selected
}  // namespace Os

#endif
