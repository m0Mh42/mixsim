#pragma once

#include "sim/data_store/waveform_store.hpp"
#include "sim/ngspice_driver/ngspice_driver.hpp"

#include <map>
#include <optional>
#include <string>
#include <vector>

namespace mixsim::core {

// A single parameter sweep specification: either an explicit list of values or a
// start:stop[:step] range (inclusive of start, exclusive-ish of stop via floating
// point; step defaults to (stop-start)/10 when omitted).
struct SweepSpec {
    std::string name;
    std::vector<double> values;   // explicit values (overrides range when non-empty)
    double start = 0.0;
    double stop = 0.0;
    double step = 0.0;            // 0 -> auto (10 points)
    bool is_range = false;

    [[nodiscard]] std::size_t count() const noexcept {
        return values.empty() ? static_cast<std::size_t>(
            step > 0.0 ? (std::size_t)std::ceil((stop - start) / step) : 10)
                          : values.size();
    }
};

// Parse "name=start:stop:step", "name=v1,v2,v3", or "name=start:stop".
// Throws std::runtime_error on malformed input.
[[nodiscard]] SweepSpec parse_sweep_spec(const std::string& text);

// Substitute a ".param NAME=VAL" (or "NAME value") line in a SPICE netlist with a
// new numeric value, emitting locale-independent compact notation. If no matching
// .param line exists, appends ".param NAME=VAL" before ".end".
// Throws std::runtime_error if the netlist has no ".end".
[[nodiscard]] std::string substitute_param(const std::string& netlist_text,
                                           const std::string& name,
                                           double value);

// Result of running one sweep value.
struct SweepRunResult {
    std::string spec;        // sweep spec name (or "name1=v1,name2=v2" for multi-spec combos)
    double value = 0.0;
    bool ok = false;
    std::string out_path;
    std::string error_message;
    std::string plot_name;
    double elapsed_seconds = 0.0;
    std::size_t analog_points = 0;
    std::size_t digital_events = 0;
};

// Aggregate sweep summary.
struct SweepSummary {
    std::vector<SweepSpec> specs;
    std::vector<SweepRunResult> runs;
    bool all_ok = false;
    double elapsed_seconds = 0.0;
};

// Run every combination of the given sweep specs over the same netlist text, saving
// one WaveformStore binary per combination to out_dir/<spec>_<value>.bin and a
// sweep_summary.csv. `opts` is passed straight to NgspiceDriver. The scale (time)
// trace of the first successful run is reused as the sweep's independent variable.
SweepSummary run_sweep(const std::string& netlist_text,
                       const std::vector<SweepSpec>& specs,
                       const std::string& out_dir,
                       const mixsim::sim::SimOptions& opts = {});

// Convenience: single-spec sweep.
[[nodiscard]] inline SweepSummary run_sweep(const std::string& netlist_text,
                                            const SweepSpec& spec,
                                            const std::string& out_dir,
                                            const mixsim::sim::SimOptions& opts = {}) {
    return run_sweep(netlist_text, std::vector<SweepSpec>{spec}, out_dir, opts);
}

} // namespace mixsim::core
