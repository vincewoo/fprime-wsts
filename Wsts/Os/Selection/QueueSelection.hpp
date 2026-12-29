// ======================================================================
// \title  config/QueueSelection.hpp
// \brief  Makes Wsts::CountedQueue the Os::Queue of a build that chooses Wsts_Os_Queue
//
// For the F Prime after v4.4, which selects its Os implementations when it compiles: the framework
// puts this header at config/QueueSelection.hpp. Before, Default*.cpp beside it does the same.
// ======================================================================
#ifndef CONFIG_QUEUESELECTION_HPP
#define CONFIG_QUEUESELECTION_HPP

#include <Wsts/Os/CountedQueue.hpp>

namespace Os {
namespace Selected {
using Queue = Wsts::CountedQueue;
}  // namespace Selected
}  // namespace Os

#endif
