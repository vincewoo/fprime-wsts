/* ======================================================================
 * \title  wsts-cortex-m.h
 * \brief  Cortex-M instructions in flight software's inline assembly, on the host
 *
 * In front of every source of a deployment with `shims: [cortex-m]`. The compiler hands inline
 * assembly on as text: macros of the assembler, defined here at the top of each translation unit, take
 * the place of instructions the host does not have.
 *
 *   wfi, wfe   sleep until the next interrupt: the next tick (Wsts/Core/MainLoop.hpp)
 *   cpsid i, cpsie i, sev, dsb, dmb, isb   nothing: there is one thread, and no interrupt breaks into it
 *   bkpt       a trap: the process ends with a signal, as an unattended target stops
 *
 * Any other instruction of the target is still an error of the assembler, at its line.
 * ====================================================================== */
#ifndef WSTS_CORTEX_M_H
#define WSTS_CORTEX_M_H
#ifndef __ASSEMBLER__

#if defined(__x86_64__)
/* The call must not touch the red zone below the stack pointer. wstsWfiEntry keeps every register */
__asm__(
    ".macro wfi\n"
    "    leaq -128(%rsp), %rsp\n"
    "    call wstsWfiEntry\n"
    "    leaq 128(%rsp), %rsp\n"
    ".endm\n");
#elif defined(__i386__)
__asm__(
    ".macro wfi\n"
    "    call wstsWfiEntry\n"
    ".endm\n");
#elif defined(__aarch64__)
__asm__(
    ".macro wfi\n"
    "    stp x29, x30, [sp, #-16]!\n"
    "    bl wstsWfiEntry\n"
    "    ldp x29, x30, [sp], #16\n"
    ".endm\n");
#else
#error "the cortex-m shim of fprime-wsts runs on x86 and 64-bit ARM hosts"
#endif

__asm__(
    ".macro wfe\n"
    "    wfi\n"
    ".endm\n"
    ".macro cpsid flags\n"
    ".endm\n"
    ".macro cpsie flags\n"
    ".endm\n");

#if defined(__aarch64__)
/* The barriers and sev are instructions of the host too */
__asm__(
    ".macro bkpt code\n"
    "    brk #0\n"
    ".endm\n");
#else
__asm__(
    ".macro sev\n"
    ".endm\n"
    ".macro dsb option\n"
    ".endm\n"
    ".macro dmb option\n"
    ".endm\n"
    ".macro isb option\n"
    ".endm\n"
    ".macro bkpt code\n"
    "    int3\n"
    ".endm\n");
#endif

#endif /* __ASSEMBLER__ */
#endif
