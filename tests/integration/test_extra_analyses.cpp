#include "sim/data_store/waveform_store.hpp"
#include "sim/ngspice_driver/ngspice_driver.hpp"

#include <catch2/catch_test_macros.hpp>

#include <string>

using namespace mixsim::sim;

// Extra analysis: .temp (temperature sweep). Verify the .temp directive passes
// through the netlist compiler, ngspice accepts it, and the WaveformStore captures
// the swept operating-point data without crashing.
TEST_CASE("Extra analysis: .temp temperature sweep runs cleanly and captures data",
          "[integration][extra][temp]") {
    const char* netlist = R"(
* Temperature sweep operating point (0 C, 27 C, 100 C)
V1 in 0 DC 5
R1 in out 1k
C1 out 0 1u
.temp 0 27 100
.op
.end
)";

    NgspiceDriver drv;
    WaveformStore store;
    auto res = drv.run_netlist_text(netlist, store);
    INFO("error: " << res.error_message);
    REQUIRE(res.ok);
    REQUIRE(store.analog_traces().size() >= 1);
    REQUIRE(store.find_analog("v(out)") != nullptr);
}
