// ======================================================================
// \title  Storage.hpp
// \brief  Faults of the storage flight software keeps its files on
//
// Flight software's files are files of the host, in the sandbox of the run (Wsts/Os/SimPath.hpp),
// where nothing ever goes wrong. Faults make it go wrong (docs/user-guide/storage.md): they are
// armed as every fault is, on a target that names files as flight software does, "file:<path>",
// in which `*` stands for any characters: "file:/ram0/PrmDb.dat", "file:/ram0/*", "file:*".
// Opening is a target of its own, "file:<path>:open", as the interrupts of a register block are.
//
// The file implementation (Wsts/Os/SimFile.cpp, SimFileSystem.cpp) asks the Bus, which holds the
// faults, what an operation meets, and this class for the rest: which path an open file has, the
// damage a test does to a file, and what a reset costs of the data that was never synced.
//
// Unsynced data (FaultKind::UNSYNCED). The host has everything flight software wrote at once. What a
// real computer would still have had in memory is known here: for each file with unsynced writes, how
// it was when it was last synced, kept beside the boot file (Boot.hpp), so that it is there however
// the process ends. The next boot puts such files back (rollBack). The names of files are
// taken to be safe at once: creating, truncating, renaming and removing outlast a reset, data only once
// synced. So a file written without a sync and renamed over a good one is empty after a reset.
// ======================================================================
#ifndef WSTS_CORE_STORAGE_HPP
#define WSTS_CORE_STORAGE_HPP

#include <cstdint>
#include <map>
#include <mutex>
#include <string>

namespace Wsts {

class Storage {
  public:
    //! From a path as flight software names it to its canonical form and to the host's file. False
    //! if it cannot name a file
    using Mapper = bool (*)(const std::string& path, std::string& canonical, std::string& host);

    //! A file that flight software has open
    struct Open {
        std::string path;  //!< canonical, as flight software names it
        std::string host;
        bool append = false;
        bool sync = false;  //!< every write is synced
    };

    static Storage& get();

    //! Name of the fault target for files, and for opening them
    static std::string target(const std::string& pattern) { return "file:" + pattern; }
    static std::string openTarget(const std::string& pattern) { return target(pattern) + ":open"; }
    //! Whether a fault's target is of files. `pattern`: their names, without the prefix and the suffix
    static bool isTarget(const std::string& target, std::string& pattern, bool& opening);
    //! `*` in the pattern stands for any characters, `/` too
    static bool matches(const std::string& pattern, const std::string& path);

    //! The file implementation is linked, and this is how it finds a file
    void setMapper(Mapper mapper) { m_mapper = mapper; }
    bool available() const { return m_mapper != nullptr; }

    // ---- Open files, by the host's descriptor ----

    void opened(int descriptor, const Open& file);
    void duplicated(int from, int to);
    void closed(int descriptor);
    bool find(int descriptor, Open& file);

    // ---- Damage from outside (the file_corrupt and file_truncate actions) ----

    //! XOR `count` bytes from `offset` (negative: from the end) with `mask`, as they are stored
    bool corrupt(const std::string& path, std::int64_t offset, std::uint64_t count, std::uint8_t mask,
                 std::string& error);
    //! Cut a file off after `size` bytes
    bool truncate(const std::string& path, std::uint64_t size, std::string& error);

    // ---- Unsynced data ----

    //! Flight software is about to write at `offset` of a file of `size` bytes, without a sync
    void willWrite(const Open& file, std::uint64_t offset, std::uint64_t size);
    void truncated(const Open& file);
    void synced(const std::string& host);
    void removed(const std::string& host);
    //! A file, or a directory with files in it
    void renamed(const std::string& fromHost, const std::string& toPath, const std::string& toHost);
    //! The faults that are armed have changed: a file no longer under one is as the host has it
    void faultsChanged();
    //! A later boot, with the faults armed again: put back what the last one had not synced
    void rollBack();

    //! Forget everything (unit tests)
    void reset();

  private:
    struct Unsynced {
        std::string path;
        std::uint64_t size = 0;  //!< bytes of the file that were synced
        std::string copy;        //!< the name of a copy of these; empty while they still are in the file
    };
    Storage() = default;
    bool tracked(const std::string& path);
    //! Where the next boot finds them. Empty when there is none (nothing starts it again)
    static std::string directory();
    void drop(std::map<std::string, Unsynced>::iterator entry);
    void writeIndex();
    void readIndex(std::map<std::string, Unsynced>& entries);

    Mapper m_mapper = nullptr;
    std::mutex m_mutex;
    std::map<int, Open> m_open;
    std::map<std::string, Unsynced> m_unsynced;  //!< by the host's path
    std::uint64_t m_copies = 0;
};

}  // namespace Wsts

#endif
