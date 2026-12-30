// ======================================================================
// \title  HeapCount.cpp
// \brief  What flight software takes from the heap, told to Wsts::Memory
//
// The linker sends every call of the allocator from code linked into the deployment here first
// (--wrap, in CMakeLists.txt). Shared libraries of the host keep the C library's own.
// ======================================================================
#include <cstddef>

#include <Wsts/Core/Memory.hpp>

using std::size_t;

namespace {

inline void taken(const void* memory, size_t size) {
    if (Wsts::Memory::active()) {
        Wsts::Memory::get().taken(memory, size);
    }
}

inline void released(const void* memory) {
    if (Wsts::Memory::active()) {
        Wsts::Memory::get().released(memory);
    }
}

}  // namespace

extern "C" {

void* __real_malloc(size_t size);
void* __real_calloc(size_t count, size_t size);
void* __real_realloc(void* memory, size_t size);
void __real_free(void* memory);

void* __wrap_malloc(size_t size) {
    void* memory = __real_malloc(size);
    taken(memory, size);
    return memory;
}

void* __wrap_calloc(size_t count, size_t size) {
    void* memory = __real_calloc(count, size);
    taken(memory, count * size);
    return memory;
}

void* __wrap_realloc(void* memory, size_t size) {
    void* moved = __real_realloc(memory, size);
    if (moved != nullptr || size == 0) {
        // Both are there while it is copied, as in newlib where a block cannot grow in place
        taken(moved, size);
        if (memory != moved) {
            released(memory);
        }
    }
    return moved;
}

void __wrap_free(void* memory) {
    released(memory);
    __real_free(memory);
}

// operator new and delete by their linker names, whose size_t is `m` or, 32 bits wide, `j`
#define WSTS_NEW(name)                                            \
    void* __real_##name(size_t size);                             \
    void* __wrap_##name(size_t size) {                            \
        void* memory = __real_##name(size);                       \
        taken(memory, size);                                      \
        return memory;                                            \
    }
#define WSTS_NEW_NOTHROW(name)                                    \
    void* __real_##name(size_t size, const void* nothrow);        \
    void* __wrap_##name(size_t size, const void* nothrow) {       \
        void* memory = __real_##name(size, nothrow);              \
        taken(memory, size);                                      \
        return memory;                                            \
    }
#define WSTS_DELETE(name)                                         \
    void __real_##name(void* memory);                             \
    void __wrap_##name(void* memory) {                            \
        released(memory);                                         \
        __real_##name(memory);                                    \
    }
#define WSTS_DELETE_SIZED(name)                                   \
    void __real_##name(void* memory, size_t size);                \
    void __wrap_##name(void* memory, size_t size) {               \
        released(memory);                                         \
        __real_##name(memory, size);                              \
    }
#if __SIZEOF_SIZE_T__ == 8
WSTS_NEW(_Znwm)
WSTS_NEW(_Znam)
WSTS_NEW_NOTHROW(_ZnwmRKSt9nothrow_t)
WSTS_NEW_NOTHROW(_ZnamRKSt9nothrow_t)
WSTS_DELETE_SIZED(_ZdlPvm)
WSTS_DELETE_SIZED(_ZdaPvm)
#else
WSTS_NEW(_Znwj)
WSTS_NEW(_Znaj)
WSTS_NEW_NOTHROW(_ZnwjRKSt9nothrow_t)
WSTS_NEW_NOTHROW(_ZnajRKSt9nothrow_t)
WSTS_DELETE_SIZED(_ZdlPvj)
WSTS_DELETE_SIZED(_ZdaPvj)
#endif
WSTS_DELETE(_ZdlPv)
WSTS_DELETE(_ZdaPv)

}  // extern "C"
