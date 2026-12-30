// ======================================================================
// \title  HeapTests.cpp
// \brief  The allocator's calls reach Wsts::Memory, and only flight software's count
// ======================================================================
#include <gtest/gtest.h>

#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <new>
#include <string>
#include <system_error>

#include <Wsts/Core/Memory.hpp>

extern "C" const char __ehdr_start __attribute__((visibility("hidden")));

using Wsts::Memory;

namespace {

// Addresses that stand for functions
const char s_main = 0;
const char s_flight = 0;
const char s_driver = 0;

unsigned long offsetOf(const char& at) {
    return static_cast<unsigned long>(&at - &__ehdr_start);
}

}  // namespace

TEST(Heap, CountsWhatFlightSoftwareTakes) {
    const std::string path = "wsts-heap-ut.table";
    {
        std::ofstream file(path);
        file << "budget 1000\nheap 1\noverflow report\n" << std::hex;
        file << "f " << offsetOf(s_main) << " 8 0 5 main\n";
        file << "f " << offsetOf(s_flight) << " 16 0 1 Flight::run\n";
        file << "f " << offsetOf(s_driver) << " 32 0 2 Driver::run\n";
    }
    Memory& memory = Memory::get();
    std::error_code error;
    ASSERT_TRUE(memory.load(path, error)) << error.message();
    (void)std::remove(path.c_str());

    void* volatile early = std::malloc(100);  // main() has not begun
    EXPECT_EQ(memory.use().heap, 0u);
    memory.enter(&s_main);
    memory.enter(&s_flight);
    char* volatile first = new char[100];  // a header of four bytes, rounded up to eight
    EXPECT_EQ(memory.use().heap, 104u);
    void* volatile second = std::calloc(3, 4);
    EXPECT_EQ(memory.use().heap, 120u);
    delete[] first;
    int* volatile third = new (std::nothrow) int(1);
    EXPECT_EQ(memory.use().heap, 120u);  // the most there has been
    second = std::realloc(second, 200);
    EXPECT_GE(memory.use().heap, 16u + 208u);
    const std::uint32_t most = memory.use().heap;
    memory.enter(&s_driver);
    void* volatile simulations = std::malloc(5000);  // a surrogate's: not on the chip
    std::free(simulations);
    memory.leave(&s_driver);
    {
        const Memory::Outside outside;
        std::free(std::malloc(5000));
    }
    EXPECT_EQ(memory.use().heap, most);
    std::free(second);
    delete third;
    std::free(early);
    // The heap and the stack share what there is
    EXPECT_EQ(memory.use().leastFree, 1000 - (8 + 16 + 32) - static_cast<int>(most));
    memory.reset();
}

int main(int argc, char** argv) {
    ::testing::InitGoogleTest(&argc, argv);
    return RUN_ALL_TESTS();
}
