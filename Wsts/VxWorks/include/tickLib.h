/*
 * tickLib.h: the VxWorks API shim of fprime-wsts. System clock ticks counted so far.
 *
 * tickSet() sets the count that tickGet() reports from then on, as on the target. Delays,
 * time-outs and watchdogs are counted in ticks from when they start, so it does not move them.
 */
#ifndef WSTS_VXWORKS_TICKLIB_H
#define WSTS_VXWORKS_TICKLIB_H

#include <vxWorks.h>

#ifdef __cplusplus
extern "C" {
#endif

_Vx_ticks_t tickGet(void);
_Vx_ticks64_t tick64Get(void);
void tickSet(_Vx_ticks_t ticks);
void tick64Set(_Vx_ticks64_t ticks);

#ifdef __cplusplus
}
#endif

#endif
