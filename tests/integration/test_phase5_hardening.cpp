#include "core/model/schematic_document.hpp"
#include "core/model/symbol_definition.hpp"
#include "core/netlist/netlist_compiler.hpp"
#include "core/netlist/spice_model_parser.hpp"
#include "core/workspace/workspace.hpp"
#include "sim/data_store/waveform_store.hpp"
#include "sim/ngspice_driver/ngspice_driver.hpp"
#include "sim/verilator_driver/multi_block_wrapper.hpp"
#include "sim/verilator_driver/verilator_driver.hpp"
#include "sim/verilator_driver/verilog_inspector.hpp"

#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>

#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <string>
#include <vector>

using namespace mixsim::core;
using namespace mixsim::sim;
using Catch::Approx;

namespace {

namespace fs = std::filesystem;

struct TempDir {
    fs::path path;
    explicit TempDir(const std::string& tag) {
        static std::atomic<uint64_t> counter{0};
        const auto now = std::chrono::steady_clock::now().time_since_epoch().count();
        path = fs::temp_directory_path() /
            ("mixsim_p5_" + tag + "_" + std::to_string(now) + "_" + std::to_string(++counter));
        fs::create_directories(path);
    }
    ~TempDir() {
        std::error_code ec;
        fs::remove_all(path, ec);
    }
};

void write_bytes(const fs::path& p, const std::string& data) {
    fs::create_directories(p.parent_path());
    std::ofstream out(p, std::ios::binary | std::ios::trunc);
    out.write(data.data(), static_cast<std::streamsize>(data.size()));
}

template <typename T>
void append_pod(std::string& buf, const T& v) {
    buf.append(reinterpret_cast<const char*>(&v), sizeof(v));
}

fs::path demo_ws_path() {
    return fs::path(MIXSIM_SOURCE_DIR) / "examples" / "workspaces" / "mixed_demo";
}

int count_rising_edges(const mixsim::sim::DigitalTrack& track) {
    int edges = 0;
    bool prev_high = false;
    bool have_prev = false;
    for (std::size_t i = 0; i < track.size(); ++i) {
        const auto st = track.events[i].state;
        if (st != mixsim::sim::LogicState::Low && st != mixsim::sim::LogicState::High) continue;
        const bool is_high = (st == mixsim::sim::LogicState::High);
        if (have_prev && !prev_high && is_high) ++edges;
        prev_high = is_high;
        have_prev = true;
    }
    return edges;
}

} // namespace

TEST_CASE("Phase 5: Stress soak — repeated back-to-back ngspice runs with zero state bleed", "[integration][phase5][stress]") {
    NgspiceDriver drv;
    const std::string rc_net = R"(
* Simple RC step
V1 in 0 PULSE(0 5 0 1n 1n 1m 2m)
R1 in out 1k
C1 out 0 100n
.tran 10u 500u
.end
)";
    const std::string div_net = R"(
* Voltage divider
V1 in 0 DC 10
R1 in out 1k
R2 out 0 1k
.op
.end
)";

    double ref_rc_end = 0.0;
    for (int iter = 0; iter < 12; ++iter) {
        WaveformStore store;
        if (iter % 2 == 0) {
            auto res = drv.run_netlist_text(rc_net, store);
            INFO("iter=" << iter << " err=" << res.error_message);
            REQUIRE(res.ok);
            CHECK(store.digital_tracks().empty());
            double v_end = store.interpolate_real("v(out)", 500e-6);
            if (iter == 0) ref_rc_end = v_end;
            else CHECK(v_end == Approx(ref_rc_end).epsilon(1e-4));
        } else {
            auto res = drv.run_netlist_text(div_net, store);
            INFO("iter=" << iter << " err=" << res.error_message);
            REQUIRE(res.ok);
            const auto* vout = store.find_analog("v(out)");
            REQUIRE(vout != nullptr);
            REQUIRE(vout->size() == 1);
            CHECK(vout->real[0] == Approx(5.0).epsilon(1e-4));
        }
    }
}

TEST_CASE("Phase 5: Multi-block Verilator cache hit, source invalidation, and identifier collision safety", "[integration][phase5][stress]") {
    REQUIRE(VerilatorDriver::is_available());
    TempDir tmp("mb_cache_inv");
    const fs::path sv = tmp.path / "inv_a.sv";
    write_bytes(sv, "module inv_a(input logic a, output logic y); assign y = ~a; endmodule\n");

    auto make_specs = [&]() {
        DigitalInstanceSpec s1;
        s1.instance_id = "u-1";
        s1.top_module = "inv_a";
        s1.source_files = {sv.string()};
        s1.ports = {
            {"a", "a", PinDirection::Input, 0, 0, "n-1", "n-1", false},
            {"y", "y", PinDirection::Output, 0, 0, "n_1", "n_1", false},
        };
        DigitalInstanceSpec s2;
        s2.instance_id = "u_1"; // collides with "u-1" after naive sanitization!
        s2.top_module = "inv_a";
        s2.source_files = {sv.string()};
        s2.ports = {
            {"a", "a", PinDirection::Input, 0, 0, "n_1", "n_1", false},
            {"y", "y", PinDirection::Output, 0, 0, "out_final", "out_final", false},
        };
        return std::vector<DigitalInstanceSpec>{s1, s2};
    };

    MultiBlockCompileOptions opts;
    opts.cache_dir = (tmp.path / "cache").string();

    auto r1 = compile_multi_block_digital(make_specs(), opts);
    INFO("wrapper:\n" << r1.wrapper_sv_text << "\nerr: " << r1.error_message);
    REQUIRE(r1.ok);
    CHECK_FALSE(r1.cache_hit);

    auto r2 = compile_multi_block_digital(make_specs(), opts);
    REQUIRE(r2.ok);
    CHECK(r2.cache_hit);
    CHECK(r2.content_hash == r1.content_hash);

    // Mutating source file bytes MUST invalidate cache and change content hash.
    write_bytes(sv, "module inv_a(input logic a, output logic y); assign y = a; endmodule\n");
    auto r3 = compile_multi_block_digital(make_specs(), opts);
    REQUIRE(r3.ok);
    CHECK_FALSE(r3.cache_hit);
    CHECK(r3.content_hash != r1.content_hash);
}

TEST_CASE("Phase 5: Large waveform MXSW round-trip across many chunks", "[unit][phase5][stress]") {
    TempDir tmp("large_wf");
    const fs::path bin = tmp.path / "large.bin";

    WaveformStore src;
    src.set_plot_name("transient");
    auto& t = src.ensure_analog("time", true, false);
    auto& v = src.ensure_analog("vout", false, false);
    auto& d = src.ensure_digital("clk");
    constexpr std::size_t kAnalogN = 100'000;
    constexpr std::size_t kDigitalN = 50'000;
    for (std::size_t i = 0; i < kAnalogN; ++i) {
        const double x = static_cast<double>(i) * 1e-9;
        t.append(x);
        v.append(std::sin(x * 1e6));
    }
    for (std::size_t i = 0; i < kDigitalN; ++i) {
        d.append(static_cast<double>(i) * 2e-9, (i % 2 == 0) ? LogicState::Low : LogicState::High);
    }
    src.set_alias("vout", "U1.out");
    src.save_binary(bin.string());

    WaveformStore dst;
    dst.load_binary(bin.string());
    REQUIRE(dst.analog_point_count() == kAnalogN);
    REQUIRE(dst.digital_event_count() == kDigitalN);
    CHECK(dst.find_analog("U1.out")->real[12345] == Approx(v.real[12345]));
    CHECK(dst.find_digital("clk")->events[49999].state == LogicState::High);
}

TEST_CASE("Phase 5: Watchdog timeout, cancel flag, and recovery after non-convergence", "[integration][phase5][recovery]") {
    NgspiceDriver drv;
    const std::string ok_net = R"(
V1 in 0 PULSE(0 5 0 1n 1n 10u 20u)
R1 in out 1k
C1 out 0 1n
.tran 1u 50u
.end
)";

    SECTION("Normal run succeeds under bg_run watchdog timeout") {
        WaveformStore store;
        SimOptions opts;
        opts.timeout_seconds = 10.0;
        auto res = drv.run_netlist_text(ok_net, store, opts);
        INFO("err: " << res.error_message);
        REQUIRE(res.ok);
        CHECK(res.analog_points > 10);
    }

    SECTION("Pre-set cancel flag aborts immediately without hanging") {
        WaveformStore store;
        std::atomic<bool> cancel{true};
        SimOptions opts;
        opts.cancel_flag = &cancel;
        auto res = drv.run_netlist_text(ok_net, store, opts);
        CHECK_FALSE(res.ok);
        CHECK(res.error_message.find("cancelled") != std::string::npos);
    }

    SECTION("Long transient aborts cleanly on timeout and next run recovers") {
        const std::string long_net = R"(
V1 in 0 SIN(0 5 1Meg)
R1 in out 1k
C1 out 0 100p
.tran 1n 100m
.end
)";
        WaveformStore t_store;
        SimOptions opts;
        opts.timeout_seconds = 0.05;
        auto t_res = drv.run_netlist_text(long_net, t_store, opts);
        CHECK_FALSE(t_res.ok);
        CHECK(t_res.error_message.find("timed out") != std::string::npos);

        WaveformStore good_store;
        auto good_res = drv.run_netlist_text(ok_net, good_store);
        INFO("post-timeout recovery err: " << good_res.error_message);
        REQUIRE(good_res.ok);
        CHECK(good_store.analog_point_count() > 10);
    }

    SECTION("Singular matrix fails cleanly with hint and next valid sim recovers") {
        const std::string bad_net = R"(
* Shorted voltage sources / singular matrix
V1 a 0 DC 5
V2 a 0 DC 3
.op
.end
)";
        WaveformStore bad_store;
        auto bad_res = drv.run_netlist_text(bad_net, bad_store);
        CHECK_FALSE(bad_res.ok);
        CHECK_FALSE(bad_res.error_message.empty());

        WaveformStore good_store;
        auto good_res = drv.run_netlist_text(ok_net, good_store);
        INFO("recovery err: " << good_res.error_message);
        REQUIRE(good_res.ok);
        CHECK(good_store.analog_point_count() > 10);
    }
}

TEST_CASE("Phase 5: d_cosim reload soak — repeated in-process ngspice reloads with zero state bleed",
          "[integration][phase5][soak][dcosim]") {
    REQUIRE(VerilatorDriver::is_available());
    TempDir tmp("dcosim_reload");

    // Compile clk_div once; reuse the same d_cosim library across repeated ngspice reloads.
    const auto verilog = std::filesystem::path(MIXSIM_SOURCE_DIR) / "examples" / "clk_div.v";
    VerilatorDriver vdrv;
    VerilatorCompileOptions vopts;
    vopts.out_dir = (tmp.path / "verilator").string();
    auto mod = vdrv.compile(verilog.string(), vopts);
    REQUIRE_FALSE(mod.library_path.empty());

    std::string netlist = R"(
* d_cosim reload soak (single Verilator instance)
aclk 0 clk clock
.model clock d_osc cntl_array=[-1 1] freq_array=[1Meg 1Meg]
adut [clk] [q] dut
.model dut d_cosim simulation="__VERILOG__"
Rload q 0 10k
.tran 50n 20u 0 50n
.end
)";
    netlist = VerilatorDriver::bind_d_cosim_path(netlist, mod);

    // Reload the same d_cosim netlist N times in one process; each run must succeed
    // with identical digital behavior (no state bleed, no crash, no access violation).
    double ref_q_edges = -1.0;
    for (int iter = 0; iter < 6; ++iter) {
        NgspiceDriver drv;
        WaveformStore store;
        auto res = drv.run_netlist_text(netlist, store);
        INFO("iter=" << iter << " err=" << res.error_message);
        REQUIRE(res.ok);
        const auto* q = store.find_digital("q");
        REQUIRE(q != nullptr);
        const int edges = count_rising_edges(*q);
        if (ref_q_edges < 0.0) ref_q_edges = static_cast<double>(edges);
        CHECK(edges == Approx(ref_q_edges).epsilon(0.01));
    }
}

TEST_CASE("Phase 5: Fault injection — corrupt MXSW, malformed JSON, traversal, and NaN/Inf", "[unit][phase5][fault]") {
    TempDir tmp("fault");

    SECTION("Corrupt/fuzzed MXSW binary files reject without huge allocation") {
        auto write_and_expect_throw = [&](const std::string& name, const std::string& bytes) {
            const fs::path p = tmp.path / name;
            write_bytes(p, bytes);
            WaveformStore s;
            REQUIRE_THROWS(s.load_binary(p.string()));
        };

        write_and_expect_throw("empty.bin", "");
        write_and_expect_throw("bad_magic.bin", "NOPE\x01\x00\x00\x00");

        std::string huge_str = "MXSW";
        append_pod(huge_str, uint32_t{1});
        append_pod(huge_str, uint32_t{0xFFFFFFFFu}); // 4GB string length!
        write_and_expect_throw("huge_str.bin", huge_str);

        std::string huge_traces = "MXSW";
        append_pod(huge_traces, uint32_t{1});
        append_pod(huge_traces, uint32_t{0}); // plot name len
        append_pod(huge_traces, uint32_t{0x7FFFFFFFu}); // n_analog
        append_pod(huge_traces, uint32_t{0});
        write_and_expect_throw("huge_traces.bin", huge_traces);

        std::string huge_samples = "MXSW";
        append_pod(huge_samples, uint32_t{1});
        append_pod(huge_samples, uint32_t{0}); // plot name len
        append_pod(huge_samples, uint32_t{1}); // n_analog
        append_pod(huge_samples, uint32_t{0}); // n_digital
        append_pod(huge_samples, uint32_t{1}); // trace name len
        huge_samples.push_back('v');
        huge_samples.push_back(uint8_t{0}); // real non-scale
        append_pod(huge_samples, uint64_t{0x0FFFFFFFFFFFFFFFULL}); // exabytes!
        write_and_expect_throw("huge_samples.bin", huge_samples);

        std::string huge_events = "MXSW";
        append_pod(huge_events, uint32_t{1});
        append_pod(huge_events, uint32_t{0}); // plot name len
        append_pod(huge_events, uint32_t{0}); // n_analog
        append_pod(huge_events, uint32_t{1}); // n_digital
        append_pod(huge_events, uint32_t{1}); // track name len
        huge_events.push_back('d');
        append_pod(huge_events, uint64_t{0x0FFFFFFFFFFFFFFFULL});
        write_and_expect_throw("huge_events.bin", huge_events);

        // Corrupt sidecar .meta.json must NOT prevent loading valid MXSW data.
        const fs::path ok_bin = tmp.path / "good_bad_meta.bin";
        WaveformStore valid;
        valid.ensure_analog("time", true).append(0.0);
        valid.ensure_analog("v").append(1.23);
        valid.save_binary(ok_bin.string());
        write_bytes(ok_bin.string() + ".meta.json", "{corrupt json!!!");
        WaveformStore reloaded;
        REQUIRE_NOTHROW(reloaded.load_binary(ok_bin.string()));
        CHECK(reloaded.find_analog("v")->real[0] == Approx(1.23));
    }

    SECTION("Malformed JSON roots fail cleanly without crashing") {
        for (const char* bad : {"", "{broken", "[]", "\"str\"", "null", "42"}) {
            REQUIRE_THROWS(SchematicDocument::from_json_string(bad));
            REQUIRE_THROWS(SymbolDefinition::from_json_string(bad));
            auto vres = parse_verilator_tree_json(bad);
            CHECK_FALSE(vres.ok);
        }
        const fs::path ws_bad = tmp.path / "bad_ws";
        write_bytes(ws_bad / "workspace.json", "[1, 2, 3]");
        REQUIRE_THROWS(Workspace::open(ws_bad));
    }

    SECTION("Corrupted SPICE subckt warnings and missing Verilog handling") {
        auto lib = parse_spice_library(".ends ORPHAN\n.subckt OPEN a b\nR1 a b 1k\n");
        CHECK(lib.warnings.size() >= 2);

        auto miss_v = inspect_verilog_module({(tmp.path / "nonexistent.sv").string()});
        CHECK_FALSE(miss_v.ok);
        CHECK(miss_v.error_message.find("MISSING_MODEL_FILE") != std::string::npos);

        const fs::path bad_sv = tmp.path / "syntax_err.sv";
        write_bytes(bad_sv, "module broken(input logic clk $$$ garbage");
        auto err_v = inspect_verilog_module({bad_sv.string()});
        CHECK_FALSE(err_v.ok);
    }

    SECTION("Shell metacharacters, path traversal, embedded NUL, and symbol ID collision guard") {
        CHECK_THROWS_WITH(mixsim::sim::detail::quote_arg("bad;cmd"), Catch::Matchers::ContainsSubstring("PATH_TRAVERSAL"));
        CHECK_THROWS_WITH(mixsim::sim::detail::quote_arg("bad%VAR%"), Catch::Matchers::ContainsSubstring("PATH_TRAVERSAL"));
        CHECK_THROWS_WITH(mixsim::sim::detail::quote_arg("bad`id`"), Catch::Matchers::ContainsSubstring("PATH_TRAVERSAL"));
        CHECK_THROWS_WITH(mixsim::sim::detail::quote_arg("bad$HOME"), Catch::Matchers::ContainsSubstring("PATH_TRAVERSAL"));
        CHECK_THROWS_WITH(mixsim::sim::detail::quote_arg("bad|cat"), Catch::Matchers::ContainsSubstring("PATH_TRAVERSAL"));

        auto ws = Workspace::create(tmp.path / "sec_ws", "sec_ws");
        std::string with_nul = "models/spice/a";
        with_nul.push_back('\0');
        with_nul += ".lib";
        REQUIRE_THROWS_WITH(ws.resolve_confined_path(with_nul), Catch::Matchers::ContainsSubstring("PATH_TRAVERSAL"));

        // Ensure two symbol IDs that sanitize to the same filename do not alias each other.
        SymbolDefinition s1;
        s1.id = "ws:a:b";
        s1.name = "A:B";
        s1.ref_prefix = "U";
        s1.domain = "analog";
        s1.backend = "ngspice_primitive";
        s1.binding.kind = "ngspice_primitive";
        (void)ws.save_symbol(s1);
        CHECK(ws.get_symbol("ws:a:b").has_value());
        CHECK_FALSE(ws.get_symbol("ws_a_b").has_value());
    }

    SECTION("NaN and Inf rejected by validate_bridge_params; ascending bus bit_count positive") {
        BridgeParams bp_nan;
        bp_nan.t_rise = std::numeric_limits<double>::quiet_NaN();
        CHECK_FALSE(validate_bridge_params(bp_nan).empty());

        BridgeParams bp_inf;
        bp_inf.r_out = std::numeric_limits<double>::infinity();
        CHECK_FALSE(validate_bridge_params(bp_inf).empty());

        VerilogPort asc;
        asc.msb = 0;
        asc.lsb = 3;
        CHECK(asc.bit_count() == 4);
    }

    SECTION("Demo workspace validates cleanly") {
        auto ws = Workspace::open(demo_ws_path());
        CHECK(ws.validate().empty());
    }
}
