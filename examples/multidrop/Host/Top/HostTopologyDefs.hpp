#ifndef HOST_HOSTTOPOLOGYDEFS_HPP
#define HOST_HOSTTOPOLOGYDEFS_HPP

#include <cstring>  // the autocoded topology uses memset

#include "Host/Top/FppConstantsAc.hpp"

#include "Svc/Subtopologies/CdhCore/PingEntries.hpp"
#include "Svc/Subtopologies/ComCcsds/PingEntries.hpp"

#include "Svc/Subtopologies/CdhCore/SubtopologyTopologyDefs.hpp"
#include "Svc/Subtopologies/ComCcsds/SubtopologyTopologyDefs.hpp"

namespace PingEntries {
namespace Host_rateGroup {
enum { WARN = 3, FATAL = 5 };
}
}  // namespace PingEntries

namespace Host {

struct TopologyState {
    const char* hostname;                 //!< The ground station
    U16 port;                             //!< Its port
    CdhCore::SubtopologyState cdhCore;
    ComCcsds::SubtopologyState comCcsds;
};

namespace PingEntries = ::PingEntries;

}  // namespace Host

#endif
