####
# Wsts/Os: implementations of F Prime's operating system interfaces for simulated deployments
#
# Wsts_Os_Queue is F Prime's generic priority queue with a count of the messages that are
# outstanding (Wsts/Core/Activity). A simulated deployment chooses it with
# CHOOSES_IMPLEMENTATIONS, which the generated overlay does.
####

####
# Registers the implementation NAME of the package IMPLEMENTS, whose code is in the module CODE.
#
# Up to F Prime v4.4 an implementation is linked: SOURCE defines the framework's getDelegate(). After it,
# the implementation is selected when the framework is compiled, by a header for each service
# (Selection/<service>Selection.hpp), and chosen for the whole build (Selection/CMakeLists.txt).
####
if (EXISTS "${FPRIME_FRAMEWORK_PATH}/Os/Delegate.hpp")
    set(WSTS_OS_SELECTED_BY_HEADER OFF)
else()
    set(WSTS_OS_SELECTED_BY_HEADER ON)
endif()
# What a unit test adds to its registration to choose implementations: nothing where they are chosen
# for the whole build, which a target may not do (the CMakeLists.txt of the toolkit adds Selection/)
if (NOT WSTS_OS_SELECTED_BY_HEADER)
    set(WSTS_CHOOSES_QUEUE CHOOSES_IMPLEMENTATIONS Wsts_Os_Queue)
    set(WSTS_CHOOSES_QUEUE_TASK CHOOSES_IMPLEMENTATIONS Wsts_Os_Queue Wsts_Os_Task)
    set(WSTS_CHOOSES_TASK CHOOSES_IMPLEMENTATIONS Wsts_Os_Task)
    set(WSTS_CHOOSES_RAWTIME CHOOSES_IMPLEMENTATIONS Wsts_Os_RawTime)
    set(WSTS_CHOOSES_FILE CHOOSES_IMPLEMENTATIONS Wsts_Os_File)
endif()
function(wsts_register_os_implementation NAME IMPLEMENTS CODE SOURCE)
    if (WSTS_OS_SELECTED_BY_HEADER)
        set(SELECTION_HEADERS)
        foreach (SERVICE IN LISTS ARGN)
            list(APPEND SELECTION_HEADERS "${CMAKE_CURRENT_LIST_DIR}/Selection/${SERVICE}Selection.hpp")
        endforeach()
        register_fprime_implementation(
                "${NAME}"
            IMPLEMENTS
                "${IMPLEMENTS}"
            INTERFACE
            CONFIGURATION_HEADERS
                ${SELECTION_HEADERS}
        )
        # As the framework does for its own: choosing the implementation links its code, which a
        # deployment finds through FPRIME_DEPENDENCIES
        target_link_libraries("${NAME}" INTERFACE "${CODE}")
        append_list_property("${CODE}" TARGET "${NAME}" PROPERTY FPRIME_DEPENDENCIES)
    else()
        register_fprime_implementation(
                "${NAME}"
            SOURCES
                "${CMAKE_CURRENT_LIST_DIR}/${SOURCE}"
            IMPLEMENTS
                "${IMPLEMENTS}"
            DEPENDS
                Fw_Types
                "${CODE}"
        )
    endif()
endfunction()

register_fprime_module(
        Wsts_Os_CountedQueue
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/CountedQueue.cpp"
    HEADERS
        "${CMAKE_CURRENT_LIST_DIR}/CountedQueue.hpp"
    DEPENDS
        Fw_Types
        Os_Generic_PriorityQueue_Implementation
        Wsts_Core
)
wsts_register_os_implementation(Wsts_Os_Queue Os_Queue Wsts_Os_CountedQueue DefaultCountedQueue.cpp Queue)

# Wsts_Os_RawTime is the POSIX raw time, giving simulated time in stepped time
register_fprime_module(
        Wsts_Os_SimRawTime
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/SimRawTime.cpp"
    HEADERS
        "${CMAKE_CURRENT_LIST_DIR}/SimRawTime.hpp"
    DEPENDS
        Fw_Types
        Os_RawTime_Posix_Implementation
        Wsts_Core
)
wsts_register_os_implementation(Wsts_Os_RawTime Os_RawTime Wsts_Os_SimRawTime DefaultSimRawTime.cpp RawTime)

# Wsts_Os_Task is the POSIX task, taking its turn in stepped time before its routine runs
register_fprime_module(
        Wsts_Os_SimTask
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/SimTask.cpp"
    HEADERS
        "${CMAKE_CURRENT_LIST_DIR}/SimTask.hpp"
    DEPENDS
        Drv_Ip
        Fw_Types
        Os_Task_Posix_Implementation
        Wsts_Core
)
wsts_register_os_implementation(Wsts_Os_Task Os_Task Wsts_Os_SimTask DefaultSimTask.cpp Task)

# Wsts_Os_File is the POSIX file system of the framework, with every path of flight
# software mapped into the sandbox of the run (SimPath). One implementation covers
# Os::File, Os::FileSystem and Os::Directory, as the framework's own DefaultFile.cpp does
register_fprime_module(
        Wsts_Os_SimFile
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/SimPath.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/SimFile.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/SimFileSystem.cpp"
        "${CMAKE_CURRENT_LIST_DIR}/SimDirectory.cpp"
    HEADERS
        "${CMAKE_CURRENT_LIST_DIR}/FilePathUtilsCompat.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/SimPath.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/SimFile.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/SimFileSystem.hpp"
        "${CMAKE_CURRENT_LIST_DIR}/SimDirectory.hpp"
    DEPENDS
        Fw_Types
        Os
        Os_File_Posix_Implementation
        Wsts_Core
)
if (WSTS_OS_SELECTED_BY_HEADER)
    # Os_File, this module and Os need one another: once more round their static libraries when linking
    set_target_properties(Wsts_Os_SimFile PROPERTIES LINK_INTERFACE_MULTIPLICITY 3)
endif()
wsts_register_os_implementation(Wsts_Os_File Os_File Wsts_Os_SimFile DefaultSimFile.cpp File FileSystem Directory)

# The framework's own tests of an Os::Queue, and the counting, against this implementation
register_fprime_ut(
        Wsts_Os_CountedQueue_ut
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/test/ut/CountedQueueTests.cpp"
        "${FPRIME_FRAMEWORK_PATH}/Os/test/ut/queue/CommonTests.cpp"
        "${FPRIME_FRAMEWORK_PATH}/Os/test/ut/queue/QueueRules.cpp"
    DEPENDS
        Fw_Types
        Fw_Time
        Os
        STest
        Wsts_Core
        Wsts_Os_CountedQueue
    ${WSTS_CHOOSES_QUEUE}
)
if (TARGET Wsts_Os_CountedQueue_ut)
    target_compile_options(Wsts_Os_CountedQueue_ut PRIVATE -Wno-conversion)
    target_include_directories(Wsts_Os_CountedQueue_ut PRIVATE "${FPRIME_FRAMEWORK_PATH}/Os/Generic/test/ut")
endif()

# The framework's own tests of an Os::Task (with its POSIX tests, which bring main()), and the turn
register_fprime_ut(
        Wsts_Os_SimTaskTurn_ut
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/test/ut/SimTaskTests.cpp"
    DEPENDS
        Fw_Types
        Wsts_Core
        Wsts_Os_CountedQueue
        Wsts_Os_SimTask
    ${WSTS_CHOOSES_QUEUE_TASK}
)
register_fprime_ut(
        Wsts_Os_SimTask_ut
    SOURCES
        "${FPRIME_FRAMEWORK_PATH}/Os/test/ut/task/CommonTests.cpp"
        "${FPRIME_FRAMEWORK_PATH}/Os/test/ut/task/TaskRules.cpp"
        "${FPRIME_FRAMEWORK_PATH}/Os/Posix/test/ut/PosixTaskTests.cpp"
    DEPENDS
        Fw_Types
        STest
        Wsts_Core
        Wsts_Os_SimTask
    ${WSTS_CHOOSES_TASK}
)
if (TARGET Wsts_Os_SimTask_ut)
    target_compile_options(Wsts_Os_SimTask_ut PRIVATE -Wno-conversion)
endif()

# The framework's own tests of an Os::RawTime (with its POSIX tests, which bring main()), and simulated time
register_fprime_ut(
        Wsts_Os_SimRawTime_ut
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/test/ut/SimRawTimeTests.cpp"
        "${FPRIME_FRAMEWORK_PATH}/Os/test/ut/rawtime/CommonTests.cpp"
        "${FPRIME_FRAMEWORK_PATH}/Os/test/ut/rawtime/RawTimeRules.cpp"
        "${FPRIME_FRAMEWORK_PATH}/Os/Posix/test/ut/PosixRawTimeTests.cpp"
    DEPENDS
        Fw_Types
        Fw_Time
        STest
        Wsts_Core
        Wsts_Os_SimRawTime
    ${WSTS_CHOOSES_RAWTIME}
)
if (TARGET Wsts_Os_SimRawTime_ut)
    target_compile_options(Wsts_Os_SimRawTime_ut PRIVATE -Wno-conversion)
endif()

# The framework's own tests of an Os::File (with its POSIX tests, which bring main()), against this
# implementation. The suite names files of the host directly: SuiteSandboxRoot.cpp pins the sandbox
# to the root, where the mapping is one-to-one
register_fprime_ut(
        Wsts_Os_SimFile_ut
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/test/ut/SuiteSandboxRoot.cpp"
        "${FPRIME_FRAMEWORK_PATH}/Os/test/ut/file/CommonTests.cpp"
        "${FPRIME_FRAMEWORK_PATH}/Os/test/ut/file/FileRules.cpp"
        "${FPRIME_FRAMEWORK_PATH}/Os/Posix/test/ut/PosixFileTests.cpp"
    DEPENDS
        Fw_Types
        Os_Test_File_SyntheticFileSystem
        STest
        Utils
        Wsts_Os_SimFile
    ${WSTS_CHOOSES_FILE}
)
if (TARGET Wsts_Os_SimFile_ut)
    target_compile_options(Wsts_Os_SimFile_ut PRIVATE -Wno-conversion)
endif()

# The framework's own tests of an Os::Directory, in a sandbox at the working directory, where its
# files relative to it are the same place to the calls of the host it makes them with. The
# framework's tests of an Os::FileSystem are not run against this implementation: their rule of
# the working directory expects the strings of the host, which a sandbox at the root cannot give
register_fprime_ut(
        Wsts_Os_SimDirectory_ut
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/test/ut/SuiteSandboxCwd.cpp"
        "${FPRIME_FRAMEWORK_PATH}/Os/test/ut/directory/CommonTests.cpp"
        "${FPRIME_FRAMEWORK_PATH}/Os/test/ut/directory/DirectoryRules.cpp"
        "${FPRIME_FRAMEWORK_PATH}/Os/Posix/test/ut/PosixDirectoryTests.cpp"
    DEPENDS
        Fw_Types
        STest
        Wsts_Os_SimFile
    ${WSTS_CHOOSES_FILE}
)
if (TARGET Wsts_Os_SimDirectory_ut)
    target_compile_options(Wsts_Os_SimDirectory_ut PRIVATE -Wno-conversion)
endif()

# The sandbox itself: where the paths of flight software land, and what is refused
register_fprime_ut(
        Wsts_Os_SimFileTests_ut
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/test/ut/SimFileTests.cpp"
    DEPENDS
        Fw_Types
        STest
        Wsts_Os_SimFile
    ${WSTS_CHOOSES_FILE}
)

# The faults of storage, as flight software meets them (Wsts/Core/Storage.hpp)
register_fprime_ut(
        Wsts_Os_Storage_ut
    SOURCES
        "${CMAKE_CURRENT_LIST_DIR}/test/ut/StorageTests.cpp"
    DEPENDS
        Fw_Types
        STest
        Wsts_Core
        Wsts_Os_SimFile
    ${WSTS_CHOOSES_FILE}
)

# Wsts_Os_HostClock: flight software's wall clock, never the host's (HostClock.cpp). Linked
# whole into a simulated deployment by the overlay; its link options wrap the C library's
# clock calls (and libstdc++'s std::chrono::system_clock::now), and its reboot()
# (HostReboot.cpp), for everything linked
# statically into the executable. Linux with glibc 2.30 or later, and GNU ld, gold, lld or mold
if (CMAKE_SYSTEM_NAME STREQUAL "Linux")
    register_fprime_module(
            Wsts_Os_HostClock
        SOURCES
            "${CMAKE_CURRENT_LIST_DIR}/HostClock.cpp"
            "${CMAKE_CURRENT_LIST_DIR}/HostReboot.cpp"
        DEPENDS
            Wsts_Core
    )
    set(WSTS_HOST_CLOCK_WRAPPED
        clock_gettime gettimeofday time timespec_get _ZNSt6chrono3_V212system_clock3nowEv
        clock_settime settimeofday adjtime adjtimex ntp_adjtime clock_adjtime
        sem_timedwait sem_clockwait pthread_cond_timedwait pthread_cond_clockwait
        pthread_mutex_timedlock pthread_mutex_clocklock pthread_rwlock_timedrdlock
        pthread_rwlock_timedwrlock clock_nanosleep
        nanosleep usleep sleep _ZNSt6chrono3_V212steady_clock3nowEv
        reboot
    )
    list(TRANSFORM WSTS_HOST_CLOCK_WRAPPED PREPEND "--wrap=")
    list(JOIN WSTS_HOST_CLOCK_WRAPPED "," WSTS_HOST_CLOCK_WRAP_OPTIONS)
    target_link_options(Wsts_Os_HostClock INTERFACE "LINKER:${WSTS_HOST_CLOCK_WRAP_OPTIONS}")

    # The wrappers in a test of their own, linked as a deployment is
    register_fprime_ut(
            Wsts_Os_HostClock_ut
        SOURCES
            "${CMAKE_CURRENT_LIST_DIR}/test/ut/HostClockTests.cpp"
        DEPENDS
            STest
            Wsts_Core
            Wsts_Os_HostClock
    )
endif()
