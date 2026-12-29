// ======================================================================
// \title  config/TaskSelection.hpp
// \brief  Makes Wsts::SimTask the Os::Task of a build that chooses Wsts_Os_Task
//
// For the F Prime after v4.4, which selects its Os implementations when it compiles: the framework
// puts this header at config/TaskSelection.hpp. Before, Default*.cpp beside it does the same.
// ======================================================================
#ifndef CONFIG_TASKSELECTION_HPP
#define CONFIG_TASKSELECTION_HPP

#include <Wsts/Os/SimTask.hpp>

namespace Os {
namespace Selected {
using Task = Wsts::SimTask;
}  // namespace Selected
}  // namespace Os

#endif
