####
# Wsts/Heap: the heap of flight software, counted for the memory of the chip it is built for
# (Wsts/Core/Memory.hpp, docs/user-guide/memory.md)
#
# Linked whole into a deployment whose manifest has `memory`, by the overlay. Its link options send every
# call of the allocator from code in the executable to HeapCount.cpp first.
####
register_fprime_module(
        Wsts_Heap
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/HeapCount.cpp"
    DEPENDS
        Wsts_Core
)
set(WSTS_HEAP_WRAPPED malloc calloc realloc free _ZdlPv _ZdaPv)
if (CMAKE_SIZEOF_VOID_P EQUAL 8 AND NOT CMAKE_CXX_FLAGS MATCHES "-m32")
    list(APPEND WSTS_HEAP_WRAPPED _Znwm _Znam _ZnwmRKSt9nothrow_t _ZnamRKSt9nothrow_t _ZdlPvm _ZdaPvm)
else()
    list(APPEND WSTS_HEAP_WRAPPED _Znwj _Znaj _ZnwjRKSt9nothrow_t _ZnajRKSt9nothrow_t _ZdlPvj _ZdaPvj)
endif()
list(TRANSFORM WSTS_HEAP_WRAPPED PREPEND "--wrap=")
list(JOIN WSTS_HEAP_WRAPPED "," WSTS_HEAP_WRAP_OPTIONS)
target_link_options(Wsts_Heap INTERFACE "LINKER:${WSTS_HEAP_WRAP_OPTIONS}")

# In a test of its own, linked as a deployment is
register_fprime_ut(
        Wsts_Heap_ut
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/test/ut/HeapTests.cpp"
    DEPENDS
        Wsts_Core
        Wsts_Heap
)
