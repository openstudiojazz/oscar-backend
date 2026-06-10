# Builds the Signalsmith Stretch command-line tool as `oscar-stretch`.
#
# We compile the library author's own bundled CLI (signalsmith-stretch/cmd/main.cpp),
# which uses their correct latency/seek/flush handling, rather than a hand-rolled
# wrapper. The root project provides the `signalsmith-stretch` INTERFACE target and
# FetchContent-pulls its `signalsmith-linear` dependency during configure.
cmake_minimum_required(VERSION 3.24)
project(oscar_stretch CXX)

set(CMAKE_CXX_STANDARD 11)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()

# The signalsmith-stretch repo is cloned next to this file (see Dockerfile).
add_subdirectory(signalsmith-stretch ss-build)

# main.cpp includes "./util/..." relative to its own directory, so no extra
# include dirs are needed; the interface target supplies the library headers.
add_executable(oscar-stretch signalsmith-stretch/cmd/main.cpp)
target_link_libraries(oscar-stretch PRIVATE signalsmith-stretch)

# signalsmith-linear 0.3.1 uses std::memcpy without including <cstring>, which
# fails on newer libstdc++ (Debian g++). Force-include the headers it relies on.
target_compile_options(oscar-stretch PRIVATE -include cstring)
