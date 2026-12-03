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
        "${ORCA_TEST_BRIDGE_DIR}/cpp/include/orca_test_bridge/PerfTrace.hpp"
        "${ORCA_TEST_BRIDGE_DIR}/cpp/src/PerfTrace.cpp"
        "${ORCA_TEST_BRIDGE_DIR}/cpp/src/MainThreadDispatcher.hpp"
        "${ORCA_TEST_BRIDGE_DIR}/cpp/src/MainThreadDispatcher.cpp"
        "${ORCA_TEST_BRIDGE_DIR}/cpp/src/BridgeServer.cpp"
    )

    target_compile_features(orca_test_bridge PUBLIC cxx_std_17)

    # Compile exactly like libslic3r_gui (the code we call into), derived from the TARGET rather
    # than hard-coded upstream directories, so upstream CMake reshuffles do not silently break us:
    #  - its INCLUDE_DIRECTORIES target property already contains the directory-scoped include
    #    dirs it inherited at creation (wxWidgets, deps, ...);
    #  - directory-scoped COMPILE_DEFINITIONS are not copied into the target property, so read
    #    them from the directory that actually defines libslic3r_gui (its SOURCE_DIR).
    get_target_property(_otb_gui_src_dir libslic3r_gui SOURCE_DIR)
    get_directory_property(_otb_gui_dir_defs DIRECTORY "${_otb_gui_src_dir}" COMPILE_DEFINITIONS)
    get_target_property(_otb_gui_inc_check libslic3r_gui INCLUDE_DIRECTORIES)
    if(NOT _otb_gui_inc_check)
        message(FATAL_ERROR "[orca-test-bridge] libslic3r_gui has no INCLUDE_DIRECTORIES; upstream CMake layout changed - update cmake/inject.cmake.")
    endif()

    target_include_directories(orca_test_bridge
        PUBLIC
            "${ORCA_TEST_BRIDGE_DIR}/cpp/include"
        PRIVATE
            "${ORCA_TEST_BRIDGE_DIR}/cpp/src"
            "${ORCA_TEST_BRIDGE_DIR}/cpp/third_party"
            # repository include roots for "slic3r/GUI/..." / "libslic3r/..." style includes
            "${CMAKE_SOURCE_DIR}/src"
            "${CMAKE_SOURCE_DIR}/src/slic3r"
            # generated headers (version headers etc.); harmless if absent
            "${CMAKE_BINARY_DIR}/src"
            "${CMAKE_BINARY_DIR}/src/slic3r"
            "${CMAKE_BINARY_DIR}/src/libslic3r"
            $<TARGET_PROPERTY:libslic3r_gui,INCLUDE_DIRECTORIES>
    )

    target_compile_definitions(orca_test_bridge
        PRIVATE
            ORCA_TEST_BRIDGE=1
            CPPHTTPLIB_NO_EXCEPTIONS=0
            ${_otb_gui_dir_defs}
            $<TARGET_PROPERTY:libslic3r_gui,COMPILE_DEFINITIONS>
    )

    # Build identity reported by GET /health ("instrumented" marker, see README).
    set(_otb_git "git")
    if(GIT_EXECUTABLE)
        set(_otb_git "${GIT_EXECUTABLE}")
    endif()
    if(NOT ORCA_TEST_BRIDGE_ORCA_REF)
        execute_process(COMMAND "${_otb_git}" -C "${CMAKE_SOURCE_DIR}" rev-parse --short=10 HEAD
            OUTPUT_VARIABLE ORCA_TEST_BRIDGE_ORCA_REF OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET)
    endif()
    execute_process(COMMAND "${_otb_git}" -C "${ORCA_TEST_BRIDGE_DIR}" rev-parse --short=10 HEAD
        OUTPUT_VARIABLE _otb_self_ref OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET)
    execute_process(COMMAND "${_otb_git}" -C "${ORCA_TEST_BRIDGE_DIR}" status --porcelain -- cpp cmake patches
        OUTPUT_VARIABLE _otb_self_dirty OUTPUT_STRIP_TRAILING_WHITESPACE ERROR_QUIET)
    if(_otb_self_dirty)
        set(_otb_self_ref "${_otb_self_ref}-dirty")
    endif()
    if(NOT ORCA_TEST_BRIDGE_ORCA_REF)
        set(ORCA_TEST_BRIDGE_ORCA_REF "unknown")
    endif()
    if(NOT _otb_self_ref)
        set(_otb_self_ref "unknown")
    endif()
    message(STATUS "[orca-test-bridge] Build identity: orca=${ORCA_TEST_BRIDGE_ORCA_REF} bridge=${_otb_self_ref}")
    target_compile_definitions(orca_test_bridge
        PRIVATE
            "ORCA_TEST_BRIDGE_ORCA_REF=\"${ORCA_TEST_BRIDGE_ORCA_REF}\""
            "ORCA_TEST_BRIDGE_SELF_REF=\"${_otb_self_ref}\""
            "ORCA_TEST_BRIDGE_BUILD_TYPE=\"$<CONFIG>\""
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

# Optional: orca-gcode-diff's gcode_dump (semantic G-code diff for A/B regressions), built against
# the same libslic3r as the pack. Opt-in so regular pack builds are unchanged:
#   -DORCA_TEST_BRIDGE_WITH_GCODE_DIFF=ON [-DORCA_GCODE_DIFF_DIR=<orca-gcode-diff checkout>]
# (default checkout: ../orca-gcode-diff next to this repository). Target: gcode_dump.
option(ORCA_TEST_BRIDGE_WITH_GCODE_DIFF "Also build orca-gcode-diff's gcode_dump" OFF)
if(ORCA_TEST_BRIDGE_WITH_GCODE_DIFF)
    if(NOT DEFINED ORCA_GCODE_DIFF_DIR)
        get_filename_component(ORCA_GCODE_DIFF_DIR "${ORCA_TEST_BRIDGE_DIR}/../orca-gcode-diff" ABSOLUTE)
    endif()
    if(EXISTS "${ORCA_GCODE_DIFF_DIR}/cmake/inject.cmake")
        include("${ORCA_GCODE_DIFF_DIR}/cmake/inject.cmake")
    else()
        message(FATAL_ERROR "[orca-test-bridge] ORCA_TEST_BRIDGE_WITH_GCODE_DIFF=ON but no orca-gcode-diff at ${ORCA_GCODE_DIFF_DIR}")
    endif()
endif()
