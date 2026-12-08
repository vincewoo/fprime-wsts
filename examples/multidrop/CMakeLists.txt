####
# fprime-wsts example project: MultiDrop, a flight computer and the boards it talks to over
# one shared serial line.
#
# An ordinary F Prime project that knows nothing about simulation. Its simulation lives in
# examples/multidrop-sim, which only reads this one.
####
cmake_minimum_required(VERSION 3.26)
project(MultiDropProject VERSION 1.0.0 LANGUAGES C CXX)

find_package(FPrime REQUIRED PATHS "${CMAKE_CURRENT_LIST_DIR}/../../lib/fprime/cmake")

add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Components")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Host")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Board")
