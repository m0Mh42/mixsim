cmake_minimum_required(VERSION 3.20)
project(mixsim LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

include(FetchContent)

FetchContent_Declare(
    Catch2
    GIT_REPOSITORY https://github.com/catchorg/Catch2.git
    GIT_TAG v3.7.1
    GIT_SHALLOW TRUE
)
FetchContent_Declare(
    nlohmann_json
    URL https://github.com/nlohmann/json/releases/download/v3.11.3/json.tar.xz
    DOWNLOAD_EXTRACT_TIMESTAMP TRUE
)
FetchContent_MakeAvailable(Catch2 nlohmann_json)

# Locate libngspice (sharedspice.h + libngspice)
set(NGSPICE_ROOT "" CACHE PATH "Root prefix containing include/ngspice/sharedspice.h and lib/libngspice")
find_path(NGSPICE_INCLUDE_DIR
    NAMES ngspice/sharedspice.h
    HINTS ${NGSPICE_ROOT}/include C:/tools/msys64/mingw64/include C:/msys64/mingw64/include
          /usr/include /usr/local/include
)
find_library(NGSPICE_LIBRARY
    NAMES ngspice libngspice libngspice.dll.a
    HINTS ${NGSPICE_ROOT}/lib C:/tools/msys64/mingw64/lib C:/msys64/mingw64/lib
          /usr/lib /usr/local/lib
)

if(NOT NGSPICE_INCLUDE_DIR OR NOT NGSPICE_LIBRARY)
    message(FATAL_ERROR "libngspice not found. Set -DNGSPICE_ROOT=<path> to a prefix with include/ngspice/sharedspice.h and lib/libngspice.")
endif()

get_filename_component(NGSPICE_PREFIX "${NGSPICE_INCLUDE_DIR}" DIRECTORY)
set(NGSPICE_BIN_DIR "${NGSPICE_PREFIX}/bin")
set(NGSPICE_SCRIPTS_DIR "${NGSPICE_PREFIX}/share/ngspice/scripts")

# Pure C++20 core model & netlist compiler library (zero GUI dependencies)
add_library(mixsim_core STATIC
    src/core/model/symbol_definition.cpp
    src/core/model/builtin_catalog.cpp
    src/core/workspace/workspace.cpp
    src/core/netlist/spice_model_parser.cpp
    src/core/netlist/connectivity.cpp
    src/core/netlist/netlist_compiler.cpp
    src/core/netlist/parameter_sweep.cpp
    src/core/math/waveform_math.cpp
)
target_include_directories(mixsim_core
    PUBLIC
        src
)
target_link_libraries(mixsim_core
    PUBLIC
        nlohmann_json::nlohmann_json
)

# Pure C++20 simulation engine library (zero GUI dependencies)
add_library(mixsim_sim STATIC
    src/sim/ngspice_driver/ngspice_driver.cpp
    src/sim/verilator_driver/verilator_driver.cpp
    src/sim/verilator_driver/verilog_inspector.cpp
    src/sim/verilator_driver/multi_block_wrapper.cpp
)
target_include_directories(mixsim_sim
    PUBLIC
        src
        "${NGSPICE_INCLUDE_DIR}"
)
target_link_libraries(mixsim_sim
    PUBLIC
        mixsim_core
        "${NGSPICE_LIBRARY}"
)
target_compile_definitions(mixsim_sim
    PUBLIC
        XSPICE
        MIXSIM_NGSPICE_SCRIPTS_DIR="${NGSPICE_SCRIPTS_DIR}"
        MIXSIM_NGSPICE_BIN_DIR="${NGSPICE_BIN_DIR}"
)

# Phase 1 headless CLI runner
add_executable(mixsim-cli
    src/cli/main.cpp
    src/cli/tool_dispatch.cpp
)
target_link_libraries(mixsim-cli PRIVATE mixsim_sim)

# Existing minimal CLI kept intact for gui/app.py compatibility
add_executable(mixsim src/main.cpp)
target_include_directories(mixsim PRIVATE src)

if(WIN32)
    target_sources(mixsim-cli PRIVATE packaging/mixsim.rc)
    target_sources(mixsim PRIVATE packaging/mixsim.rc)
endif()

# Tests
include(CTest)
enable_testing()

add_executable(core_test tests/core_test.cpp)
target_include_directories(core_test PRIVATE src)
add_test(NAME core_test COMMAND core_test)

add_executable(mixsim_unit_tests
    tests/unit/test_waveform_store.cpp
    tests/unit/test_verilator_driver.cpp
    tests/unit/test_model_and_netlist.cpp
    tests/unit/test_waveform_math.cpp
    tests/unit/test_convergence_manager.cpp
    tests/unit/test_workspace_and_symbols.cpp
    src/cli/tool_dispatch.cpp
)
target_link_libraries(mixsim_unit_tests PRIVATE mixsim_sim Catch2::Catch2WithMain)
target_compile_definitions(mixsim_unit_tests PRIVATE MIXSIM_SOURCE_DIR="${CMAKE_SOURCE_DIR}")

add_executable(mixsim_integration_tests
    tests/integration/test_analog_precision.cpp
    tests/integration/test_golden_waveforms.cpp
    tests/integration/test_extra_analyses.cpp
    tests/integration/test_mixed_signal.cpp
    tests/integration/test_compiled_schematic.cpp
    tests/integration/test_custom_mixed_signal.cpp
    tests/integration/test_phase5_hardening.cpp
)
target_link_libraries(mixsim_integration_tests PRIVATE mixsim_sim Catch2::Catch2WithMain)
target_compile_definitions(mixsim_integration_tests PRIVATE MIXSIM_SOURCE_DIR="${CMAKE_SOURCE_DIR}")

list(APPEND CMAKE_MODULE_PATH "${catch2_SOURCE_DIR}/extras")
include(Catch)

# Configure test runtime paths so libngspice-0.dll, XSPICE spinit, and verilator resolve cleanly on Windows
set(MIXSIM_TEST_ENV "")
if(WIN32)
    list(APPEND MIXSIM_TEST_ENV "PATH=path_list_prepend:${NGSPICE_BIN_DIR}")
    find_program(VERILATOR_TEST_EXE NAMES verilator_bin verilator
        HINTS "D:/Program-Files/verilator/oss-cad-suite/bin"
    )
    if(VERILATOR_TEST_EXE)
        get_filename_component(VERILATOR_TEST_BIN "${VERILATOR_TEST_EXE}" DIRECTORY)
        list(APPEND MIXSIM_TEST_ENV "PATH=path_list_prepend:${VERILATOR_TEST_BIN}")
    endif()
    if(EXISTS "${NGSPICE_SCRIPTS_DIR}")
        list(APPEND MIXSIM_TEST_ENV "SPICE_SCRIPTS=set:${NGSPICE_SCRIPTS_DIR}")
    endif()
endif()

add_test(NAME mixsim_unit_tests COMMAND mixsim_unit_tests)
add_test(NAME mixsim_integration_tests COMMAND mixsim_integration_tests)
if(MIXSIM_TEST_ENV)
    set_tests_properties(mixsim_unit_tests mixsim_integration_tests PROPERTIES
        ENVIRONMENT_MODIFICATION "${MIXSIM_TEST_ENV}"
    )
endif()

# Phase 5.3: Install / packaging layout
include(GNUInstallDirs)
install(TARGETS mixsim-cli mixsim RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR})
install(DIRECTORY gui/ DESTINATION gui
    PATTERN "__pycache__" EXCLUDE
    PATTERN "obj_dir" EXCLUDE
    PATTERN "*.pyc" EXCLUDE
)
install(DIRECTORY examples/ DESTINATION examples)
install(DIRECTORY schemas/ DESTINATION schemas)
install(DIRECTORY tools/ DESTINATION tools
    PATTERN "__pycache__" EXCLUDE
    PATTERN "*.pyc" EXCLUDE
)
install(FILES
    img/mixsim.png img/mixsim.ico
    img/schematic.png img/schematic.ico
    img/waveform.png img/waveform.ico
    img/workspace.png img/workspace.ico
    DESTINATION img
)
if(EXISTS "${CMAKE_SOURCE_DIR}/img/banner.png")
    install(FILES img/banner.png DESTINATION img)
endif()
if(WIN32 AND EXISTS "${NGSPICE_SCRIPTS_DIR}")
    install(DIRECTORY "${NGSPICE_SCRIPTS_DIR}/" DESTINATION share/ngspice/scripts)
endif()
if(WIN32 AND EXISTS "${NGSPICE_PREFIX}/lib/ngspice")
    install(DIRECTORY "${NGSPICE_PREFIX}/lib/ngspice/" DESTINATION lib/ngspice)
endif()
