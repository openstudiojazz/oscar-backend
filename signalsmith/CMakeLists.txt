# Builds the Signalsmith Stretch command-line tool as `oscar-stretch`.
#
# We compile our own streaming CLI (stretch_stream.cpp) instead of the library's
# bundled cmd/main.cpp: the bundled tool loads the whole song into RAM (OOM-kills
# small instances on full-length songs), whereas ours drives the engine block by
# block with libsndfile I/O so memory stays bounded. The seek/process/flush latency
# handling mirrors the reference exactly. The root project provides the
# `signalsmith-stretch` INTERFACE target and FetchContent-pulls signalsmith-linear.
cmake_minimum_required(VERSION 3.24)
project(oscar_stretch CXX)

set(CMAKE_CXX_STANDARD 11)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()

# The signalsmith-stretch repo is cloned next to this file (see Dockerfile).
add_subdirectory(signalsmith-stretch ss-build)

find_package(PkgConfig REQUIRED)
pkg_check_modules(SNDFILE REQUIRED sndfile)

add_executable(oscar-stretch stretch_stream.cpp)
target_link_libraries(oscar-stretch PRIVATE signalsmith-stretch ${SNDFILE_LIBRARIES})
target_include_directories(oscar-stretch PRIVATE ${SNDFILE_INCLUDE_DIRS})

# signalsmith-linear 0.3.1 uses std::memcpy without including <cstring>, which
# fails on newer libstdc++ (Debian g++). Force-include the header it relies on.
target_compile_options(oscar-stretch PRIVATE -include cstring ${SNDFILE_CFLAGS_OTHER})
