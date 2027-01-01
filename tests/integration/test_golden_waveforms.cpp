#include "sim/data_store/waveform_store.hpp"
#include "sim/ngspice_driver/ngspice_driver.hpp"

#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>

#include <cmath>
#include <fstream>
#include <iostream>

using namespace mixsim::sim;

// Golden-waveform regression: re-run examples/rc_clk.cir and compare the v(out)
// transient trace against the committed golden reference (tests/golden_waveforms/rc_clk_tran.bin).
// Pass criteria: same scale length, and every recomputed sample within 0.5% relative
// tolerance of the golden sample (absolute tolerance 1 mV near zero).
TEST_CASE("Golden waveform: rc_clk.cir transient matches committed reference within 0.5%",
          "[integration][golden]") {
    const char* netlist = R"(
* Golden reference: RC step response (matches examples/rc_clk.cir)
V1 in 0 PULSE(0 3.3 0 1n 1n 500n 1u)
R1 in out 1k
C1 out 0 100p
.tran 10n 5u
.end
)";

    // Locate the golden file next to the source tree (MIXSIM_SOURCE_DIR defined by CMake).
    const std::string golden_path =
        std::string(MIXSIM_SOURCE_DIR) + "/tests/golden_waveforms/rc_clk_tran.bin";

    NgspiceDriver drv;
    WaveformStore store;
    auto res = drv.run_netlist_text(netlist, store);
    REQUIRE(res.ok);
    REQUIRE(res.analog_points > 100);

    WaveformStore golden;
    REQUIRE_NOTHROW(golden.load_binary(golden_path));

    const auto* t = store.scale_trace();
    const auto* gt = golden.scale_trace();
    const auto* vout = store.find_analog("v(out)");
    const auto* gvout = golden.find_analog("v(out)");
    REQUIRE(t != nullptr);
    REQUIRE(gt != nullptr);
    REQUIRE(vout != nullptr);
    REQUIRE(gvout != nullptr);

    // Same number of samples (deterministic re-run).
    REQUIRE(t->size() == gt->size());
    REQUIRE(vout->size() == gvout->size());

    const std::size_t n = t->size();
    std::size_t mismatches = 0;
    double max_rel_err = 0.0;
    for (std::size_t i = 0; i < n; ++i) {
        const double g = gvout->real[i];
        const double a = vout->real[i];
        const double abs_tol = 1e-3; // 1 mV absolute floor near zero
        const double rel_err = (std::fabs(g) > abs_tol)
            ? std::fabs(a - g) / std::fabs(g)
            : std::fabs(a - g);
        max_rel_err = std::max(max_rel_err, rel_err);
        if (rel_err > 0.005) { // 0.5%
            ++mismatches;
            if (mismatches <= 5) {
                std::cout << "[mismatch] i=" << i << " t=" << t->real[i]
                          << " golden=" << g << " actual=" << a << "\n";
            }
        }
    }

    INFO("max_rel_err=" << max_rel_err << " mismatches=" << mismatches << " / " << n);
    CHECK(mismatches == 0);
    CHECK(max_rel_err < 0.005);
}
