// ======================================================================
// \title  config/RawTimeSelection.hpp
// \brief  Makes Wsts::SimRawTime the Os::RawTime of a build that chooses Wsts_Os_RawTime
//
// For the F Prime after v4.4, which selects its Os implementations when it compiles: the framework
// puts this header at config/RawTimeSelection.hpp. Before, Default*.cpp beside it does the same.
// ======================================================================
#ifndef CONFIG_RAWTIMESELECTION_HPP
#define CONFIG_RAWTIMESELECTION_HPP

#include <Wsts/Os/SimRawTime.hpp>

namespace Os {
namespace Selected {
using RawTime = Wsts::SimRawTime;
}  // namespace Selected
}  // namespace Os

#endif
