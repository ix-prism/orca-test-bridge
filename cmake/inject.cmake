# Out-of-tree CMake injection hook for orca-test-bridge.
#
# Usage when configuring OrcaSlicer:
#   cmake ... \
#     -DCMAKE_PROJECT_Snapmaker_Orca_INCLUDE=".../orca-test-bridge/cmake/inject.cmake" \
#     -DORCA_TEST_BRIDGE_DIR=".../orca-test-bridge"
#
# Uses cmake_language(DEFER) to attach the standalone test bridge target after
# all upstream targets (libslic3r, libslic3r_gui, Snapmaker_Orca) are created,
# keeping OrcaSlicer's CMakeLists.txt 100% untouched.

if(NOT DEFINED ORCA_TEST_BRIDGE_DIR)
    get_filename_component(_otb_cmake_dir "${CMAKE_CURRENT_LIST_FILE}" DIRECTORY)
    get_filename_component(ORCA_TEST_BRIDGE_DIR "${_otb_cmake_dir}" DIRECTORY)
endif()

if(CMAKE_VERSION VERSION_LESS "3.19")
    message(FATAL_ERROR "[orca-test-bridge] CMake >= 3.19 is required for cmake_language(DEFER). Detected: ${CMAKE_VERSION}")
endif()

function(_orca_test_bridge_inject)
    if(NOT TARGET libslic3r_gui)
        message(STATUS "[orca-test-bridge] Target libslic3r_gui not found (SLIC3R_GUI=OFF?); skipping GUI bridge injection.")
        return()
    endif()

    if(NOT TARGET Snapmaker_Orca)
        message(FATAL_ERROR "[orca-test-bridge] Target Snapmaker_Orca not found; cannot link test bridge.")
    endif()

    message(STATUS "[orca-test-bridge] Injecting standalone test bridge from: ${ORCA_TEST_BRIDGE_DIR}")

    # NOTE: CMake forbids add_subdirectory() inside DEFER, so define the static
    # library target directly here.
    add_library(orca_test_bridge STATIC
        "${ORCA_TEST_BRIDGE_DIR}/cpp/include/orca_test_bridge/BridgeLifecycle.hpp"
        "${ORCA_TEST_BRIDGE_DIR}/cpp/src/MainThreadDispatcher.hpp"
        "${ORCA_TEST_BRIDGE_DIR}/cpp/src/MainThreadDispatcher.cpp"
        "${ORCA_TEST_BRIDGE_DIR}/cpp/src/BridgeServer.cpp"
    )

    target_compile_features(orca_test_bridge PUBLIC cxx_std_17)

    # Inherit directory-scoped include dirs & defs (wxWidgets, etc.) from src/ and src/slic3r/
    get_directory_property(_otb_src_inc  DIRECTORY "${CMAKE_SOURCE_DIR}/src"        INCLUDE_DIRECTORIES)
    get_directory_property(_otb_src_defs DIRECTORY "${CMAKE_SOURCE_DIR}/src"        COMPILE_DEFINITIONS)
    get_directory_property(_otb_gui_inc  DIRECTORY "${CMAKE_SOURCE_DIR}/src/slic3r" INCLUDE_DIRECTORIES)
    get_directory_property(_otb_gui_defs DIRECTORY "${CMAKE_SOURCE_DIR}/src/slic3r" COMPILE_DEFINITIONS)

    target_include_directories(orca_test_bridge
        PUBLIC
            "${ORCA_TEST_BRIDGE_DIR}/cpp/include"
        PRIVATE
            "${ORCA_TEST_BRIDGE_DIR}/cpp/src"
            "${ORCA_TEST_BRIDGE_DIR}/cpp/third_party"
            "${CMAKE_SOURCE_DIR}/src"
            "${CMAKE_SOURCE_DIR}/src/slic3r"
            "${CMAKE_BINARY_DIR}/src/slic3r"
            "${CMAKE_BINARY_DIR}/src/libslic3r"
            ${_otb_src_inc}
            ${_otb_gui_inc}
    )

    target_compile_definitions(orca_test_bridge
        PRIVATE
            ORCA_TEST_BRIDGE=1
            CPPHTTPLIB_NO_EXCEPTIONS=0
            ${_otb_src_defs}
            ${_otb_gui_defs}
    )

    if(WIN32)
        target_compile_definitions(orca_test_bridge
            PRIVATE
                WIN32_LEAN_AND_MEAN
                NOMINMAX
                _WIN32_WINNT=0x0A00
        )
    endif()

    # Link against libslic3r_gui (non-circular because libslic3r_gui is a static
    # archive and only Snapmaker_Orca links both libslic3r_gui and orca_test_bridge).
    target_link_libraries(orca_test_bridge PRIVATE
        libslic3r_gui
        libslic3r
        nlohmann_json
        boost_headeronly
    )

    if(WIN32)
        target_link_libraries(orca_test_bridge PRIVATE ws2_32)
    endif()

    # Expose BridgeLifecycle.hpp and compile-time macro to libslic3r_gui.
    target_compile_definitions(libslic3r_gui PRIVATE ORCA_TEST_BRIDGE=1)
    target_include_directories(libslic3r_gui PRIVATE "${ORCA_TEST_BRIDGE_DIR}/cpp/include")

    # Link into Snapmaker_Orca so Slic3r::TestBridge::start()/stop() resolve.
    # NOTE: Snapmaker_Orca uses the plain target_link_libraries signature.
    target_link_libraries(Snapmaker_Orca orca_test_bridge)

    message(STATUS "[orca-test-bridge] Injection configured successfully.")
endfunction()

cmake_language(DEFER DIRECTORY "${CMAKE_SOURCE_DIR}" CALL _orca_test_bridge_inject)
