cmake_minimum_required(VERSION 3.19)
project(orca_test_bridge LANGUAGES CXX)

add_library(orca_test_bridge STATIC
    include/orca_test_bridge/BridgeLifecycle.hpp
    include/orca_test_bridge/PerfTrace.hpp
    src/PerfTrace.cpp
    src/MainThreadDispatcher.hpp
    src/MainThreadDispatcher.cpp
    src/BridgeServer.cpp
)

target_compile_features(orca_test_bridge PUBLIC cxx_std_17)

target_compile_definitions(orca_test_bridge
    PRIVATE
        ORCA_TEST_BRIDGE=1
        CPPHTTPLIB_NO_EXCEPTIONS=0
)

if(WIN32)
    target_compile_definitions(orca_test_bridge
        PRIVATE
            WIN32_LEAN_AND_MEAN
            NOMINMAX
            _WIN32_WINNT=0x0A00
    )
endif()

# Reuse the upstream OrcaSlicer include dirs and libraries (wxWidgets,
# libslic3r, libslic3r_gui, nlohmann_json, boost_headeronly).
target_include_directories(orca_test_bridge
    PUBLIC
        "${CMAKE_CURRENT_SOURCE_DIR}/include"
    PRIVATE
        "${CMAKE_CURRENT_SOURCE_DIR}/src"
        "${CMAKE_CURRENT_SOURCE_DIR}/third_party"
        "${CMAKE_SOURCE_DIR}/src"
        "${CMAKE_SOURCE_DIR}/src/slic3r"
        "${CMAKE_BINARY_DIR}/src/slic3r"
        "${CMAKE_BINARY_DIR}/src/libslic3r"
)

# Pull wxWidgets & GUI include directories from libslic3r_gui without creating
# a circular CMake target link loop (libslic3r_gui links orca_test_bridge).
target_include_directories(orca_test_bridge PRIVATE
    $<TARGET_PROPERTY:libslic3r_gui,INCLUDE_DIRECTORIES>
    $<TARGET_PROPERTY:libslic3r,INCLUDE_DIRECTORIES>
)

target_compile_definitions(orca_test_bridge PRIVATE
    $<TARGET_PROPERTY:libslic3r_gui,COMPILE_DEFINITIONS>
)

target_link_libraries(orca_test_bridge PRIVATE
    nlohmann_json
    boost_headeronly
)

if(WIN32)
    target_link_libraries(orca_test_bridge PRIVATE ws2_32)
endif()
