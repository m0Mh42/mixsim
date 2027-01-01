#include "cli/tool_dispatch.hpp"
#include "core/model/schematic_document.hpp"
#include "core/netlist/netlist_compiler.hpp"
#include "core/netlist/parameter_sweep.hpp"
#include "core/workspace/workspace.hpp"
#include "sim/data_store/waveform_store.hpp"
#include "sim/ngspice_driver/ngspice_driver.hpp"
#include "sim/verilator_driver/multi_block_wrapper.hpp"
#include "sim/verilator_driver/verilator_driver.hpp"

#include <algorithm>
#include <cctype>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <set>
#include <sstream>
#include <string>

namespace {

void print_usage(const char* argv0) {
    std::cerr << "Usage: " << argv0
              << " (--netlist <file.cir> | --schematic <file.json>) [--verilog <ctrl.v>] [--timing]"
              << " [--max-dt <sec>] [--clk-hz <hz>] [--work-dir <dir>] [--workspace <dir>]"
              << " [--preset <name>] [--no-fallback] [--json]"
              << " [--dump-netlist <out.cir>] [--compile-only] [--out <result.bin>]"
              << " [--sweep <name=start:stop:step | name=v1,v2,v3>] [--sweep-dir <dir>]"
              << " [--export-csv <result.csv>]\n"
              << "       " << argv0 << " tools-list\n"
              << "       " << argv0 << " tool --name <cmd> [--workspace <dir>] [--args <json> | --args-file <path>] [--dry-run]\n"
              << "       " << argv0 << " serve-stdio [--workspace <dir>]\n";
}

std::string to_lower_ascii(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(),
                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    return s;
}

void emit_sim_error_diagnostics(const std::string& error_text,
                                const mixsim::core::SchematicDocument* doc,
                                const mixsim::core::CompiledNetlist* net) {
    if (!doc && !net) return;
    const auto targets = mixsim::sim::NgspiceDriver::extract_error_targets(error_text);
    std::set<std::pair<std::string, std::string>> emitted;
    for (const auto& tok : targets) {
        const std::string low = to_lower_ascii(tok);
        if (doc) {
            for (const auto& comp : doc->components) {
                if (to_lower_ascii(comp.id) == low ||
                    (!comp.model_name.empty() && to_lower_ascii(comp.model_name) == low)) {
                    if (emitted.insert({comp.id, ""}).second) {
                        std::cerr << "[ERROR] [SIM_ERROR] comp=" << comp.id
                                  << " msg=" << error_text << "\n";
                    }
                }
            }
        }
        if (net) {
            for (const auto& n : net->nets) {
                if (to_lower_ascii(n.name) != low) continue;
                for (const auto& p : n.pins) {
                    if (emitted.insert({p.component_id, n.name}).second) {
                        std::cerr << "[ERROR] [SIM_ERROR] comp=" << p.component_id
                                  << " net=" << n.name
                                  << " msg=" << error_text << "\n";
                    }
                }
            }
        }
    }
}

std::string read_text(const std::string& path) {
    std::ifstream in(path);
    if (!in) throw std::runtime_error("Cannot open file: " + path);
    std::ostringstream ss;
    ss << in.rdbuf();
    return ss.str();
}

void write_text(const std::string& path, const std::string& text) {
    std::ofstream out(path, std::ios::binary);
    if (!out) throw std::runtime_error("Cannot write file: " + path);
    out << text;
}

const char* diag_severity_str(mixsim::core::DiagnosticSeverity s) {
    switch (s) {
        case mixsim::core::DiagnosticSeverity::Info: return "INFO";
        case mixsim::core::DiagnosticSeverity::Warning: return "WARN";
        case mixsim::core::DiagnosticSeverity::Error: return "ERROR";
    }
    return "ERROR";
}

const char* diag_code_str(mixsim::core::DiagnosticCode c) {
    switch (c) {
        case mixsim::core::DiagnosticCode::FloatingPin: return "FLOATING_PIN";
        case mixsim::core::DiagnosticCode::MissingGround: return "MISSING_GROUND";
        case mixsim::core::DiagnosticCode::ShortCircuit: return "SHORT_CIRCUIT";
        case mixsim::core::DiagnosticCode::DuplicateComponentId: return "DUPLICATE_COMPONENT_ID";
        case mixsim::core::DiagnosticCode::UnknownSymbol: return "UNKNOWN_SYMBOL";
        case mixsim::core::DiagnosticCode::InvalidDirective: return "INVALID_DIRECTIVE";
        case mixsim::core::DiagnosticCode::InvalidBridgeConfig: return "INVALID_BRIDGE_CONFIG";
        case mixsim::core::DiagnosticCode::MissingVerilogPath: return "MISSING_VERILOG_PATH";
        case mixsim::core::DiagnosticCode::MissingModel: return "MISSING_MODEL";
    }
    return "UNKNOWN";
}

} // namespace

int main(int argc, char** argv) {
    if (argc >= 2 && std::string(argv[1]) == "tools-list") {
        std::cout << mixsim::cli::dispatch_tool("tools.list").dump(2) << "\n";
        return 0;
    }
    if (argc >= 2 && std::string(argv[1]) == "serve-stdio") {
        std::string ws_dir;
        for (int i = 2; i < argc; ++i) {
            std::string arg = argv[i];
            if (arg == "--workspace" && i + 1 < argc) ws_dir = argv[++i];
            else if (arg == "--help" || arg == "-h") {
                print_usage(argv[0]);
                return 0;
            } else {
                std::cerr << "Unknown serve-stdio argument: " << arg << "\n";
                return 2;
            }
        }
        return mixsim::cli::run_stdio_server(ws_dir);
    }
    if (argc >= 2 && std::string(argv[1]) == "tool") {
        std::string tool_name;
        std::string ws_dir;
        std::string args_json = "{}";
        bool dry_run = false;
        try {
            for (int i = 2; i < argc; ++i) {
                std::string arg = argv[i];
                auto need_val = [&](const char* flag) -> std::string {
                    if (i + 1 >= argc) throw std::runtime_error(std::string("Missing value for ") + flag);
                    return argv[++i];
                };
                if (arg == "--name") tool_name = need_val("--name");
                else if (arg == "--workspace") ws_dir = need_val("--workspace");
                else if (arg == "--args") args_json = need_val("--args");
                else if (arg == "--args-file") args_json = read_text(need_val("--args-file"));
                else if (arg == "--dry-run") dry_run = true;
                else if (arg == "--help" || arg == "-h") {
                    print_usage(argv[0]);
                    return 0;
                } else {
                    throw std::runtime_error("Unknown tool argument: " + arg);
                }
            }
            if (tool_name.empty()) {
                throw std::runtime_error("Missing required --name <cmd> for 'tool' subcommand.");
            }
            auto args = nlohmann::ordered_json::parse(args_json);
            auto envelope = mixsim::cli::dispatch_tool(tool_name, args, ws_dir, dry_run);
            std::cout << envelope.dump(2) << "\n";
            return envelope.value("ok", false) ? 0 : 1;
        } catch (const std::exception& ex) {
            nlohmann::ordered_json err = {
                {"ok", false},
                {"command", tool_name.empty() ? "tool" : tool_name},
                {"data", nlohmann::ordered_json::object()},
                {"warnings", nlohmann::ordered_json::array()},
                {"errors", nlohmann::ordered_json::array({{{"code", "INVALID_SCHEMA"}, {"message", ex.what()}}})},
            };
            std::cout << err.dump(2) << "\n";
            return 1;
        }
    }

    std::string netlist_path;
    std::string schematic_path;
    std::string verilog_path;
    std::string out_path;
    std::string dump_netlist_path;
    std::string export_csv_path;
    std::string work_dir;
    std::string workspace_dir;
    std::string preset_name;
    std::string sweep_spec;
    std::string sweep_dir;
    bool enable_timing = false;
    bool compile_only = false;
    bool no_fallback = false;
    bool json_output = false;
    double max_dt = 0.0;
    double clk_hz = 0.0;

    for (int i = 1; i < argc; ++i) {
        std::string arg = argv[i];
        auto need_val = [&](const char* flag) -> std::string {
            if (i + 1 >= argc) throw std::runtime_error(std::string("Missing value for ") + flag);
            return argv[++i];
        };
        if (arg == "--netlist") netlist_path = need_val("--netlist");
        else if (arg == "--schematic") schematic_path = need_val("--schematic");
        else if (arg == "--verilog") verilog_path = need_val("--verilog");
        else if (arg == "--out") out_path = need_val("--out");
        else if (arg == "--dump-netlist") dump_netlist_path = need_val("--dump-netlist");
        else if (arg == "--export-csv") export_csv_path = need_val("--export-csv");
        else if (arg == "--work-dir") work_dir = need_val("--work-dir");
        else if (arg == "--workspace") workspace_dir = need_val("--workspace");
        else if (arg == "--preset") preset_name = need_val("--preset");
        else if (arg == "--no-fallback") no_fallback = true;
        else if (arg == "--json") json_output = true;
        else if (arg == "--timing") enable_timing = true;
        else if (arg == "--compile-only") compile_only = true;
        else if (arg == "--max-dt") max_dt = std::stod(need_val("--max-dt"));
        else if (arg == "--clk-hz") clk_hz = std::stod(need_val("--clk-hz"));
        else if (arg == "--sweep") sweep_spec = need_val("--sweep");
        else if (arg == "--sweep-dir") sweep_dir = need_val("--sweep-dir");
        else if (arg == "--help" || arg == "-h") {
            print_usage(argv[0]);
            return 0;
        } else {
            std::cerr << "Unknown argument: " << arg << "\n";
            print_usage(argv[0]);
            return 2;
        }
    }

    if (netlist_path.empty() == schematic_path.empty()) {
        std::cerr << "Specify exactly one of --netlist or --schematic.\n";
        print_usage(argv[0]);
        return 2;
    }

    try {
        const std::string input_path = !schematic_path.empty() ? schematic_path : netlist_path;
        const std::filesystem::path input_dir = std::filesystem::path(input_path).parent_path();
        const std::string effective_work_dir = work_dir.empty()
            ? (workspace_dir.empty() ? input_dir.string() : workspace_dir)
            : work_dir;

        mixsim::sim::SimOptions opts;
        opts.max_timestep = max_dt;
        opts.digital_clock_hz = clk_hz;
        opts.working_dir = effective_work_dir;

        std::string netlist_text;
        mixsim::core::SchematicDocument loaded_doc;
        mixsim::core::CompiledNetlist compiled_net;
        bool have_schematic = false;

        if (!schematic_path.empty()) {
            loaded_doc = mixsim::core::SchematicDocument::from_json_string(read_text(schematic_path));
            auto& doc = loaded_doc;
            mixsim::core::CompileOptions copts;
            copts.base_dir = input_dir.string();

            mixsim::core::Workspace ws;
            if (!workspace_dir.empty()) {
                ws = mixsim::core::Workspace::open(workspace_dir);
                copts.workspace = &ws;
                if (!no_fallback && preset_name.empty()) {
                    preset_name = ws.config().default_sim.preset == "default" ? "" : ws.config().default_sim.preset;
                }
            }

            compiled_net = mixsim::core::compile_netlist(doc, copts);
            auto& net = compiled_net;
            have_schematic = true;
            for (const auto& d : net.diagnostics) {
                std::cerr << "[" << diag_severity_str(d.severity) << "] [" << d.code_string() << "]";
                if (!d.component_id.empty()) std::cerr << " comp=" << d.component_id;
                if (!d.pin_id.empty()) std::cerr << " pin=" << d.pin_id;
                if (!d.net_name.empty()) std::cerr << " net=" << d.net_name;
                std::cerr << " msg=" << d.message;
                if (!d.suggestion.empty()) std::cerr << " sug=" << d.suggestion;
                std::cerr << "\n";
            }
            if (!net.ok) {
                std::cerr << "Netlist compilation failed.\n";
                return 1;
            }
            netlist_text = net.spice_text;

            if (net.uses_merged_verilog) {
                mixsim::sim::MultiBlockCompileOptions mbopts;
                mbopts.enable_timing = enable_timing;
                mbopts.cache_dir = (std::filesystem::path(effective_work_dir) / "dcosim_cache").string();
                auto mb = mixsim::sim::compile_multi_block_digital(net.digital_instances, mbopts);
                if (!mb.ok) {
                    std::cerr << "[ERROR] [SIM_ERROR] msg=" << mb.error_message << "\n";
                    return 1;
                }
                netlist_text = mixsim::sim::bind_multi_block_d_cosim(netlist_text, mb);
                for (const auto& [k, v] : mb.signal_aliases) net.waveform_aliases[k] = v;
                for (const auto& [k, v] : mb.bus_metadata) net.bus_metadata[k] = v;
                std::cout << "Compiled multi-block Verilog (" << net.digital_instances.size()
                          << " instance(s), cache=" << (mb.cache_hit ? "hit" : "miss")
                          << ") -> " << mb.library_path << "\n";
            } else {
                // Legacy single-component Verilog pre-compilation.
                mixsim::sim::VerilatorDriver vdrv;
                for (const auto& comp : doc.components) {
                    if (comp.verilog_path.empty()) continue;
                    std::filesystem::path vp(comp.verilog_path);
                    if (vp.is_relative() && !input_dir.empty()) vp = input_dir / vp;
                    if (!std::filesystem::exists(vp)) {
                        std::cerr << "[ERROR] [MISSING_MODEL_FILE] comp=" << comp.id
                                  << " msg=Verilog file not found: " << vp.string() << "\n";
                        return 1;
                    }
                    mixsim::sim::VerilatorCompileOptions vopts;
                    vopts.enable_timing = enable_timing;
                    vopts.out_dir = (std::filesystem::path(effective_work_dir) / ("verilator_" + comp.id)).string();
                    auto compiled = vdrv.compile(vp.string(), vopts);
                    netlist_text = mixsim::sim::VerilatorDriver::bind_d_cosim_path(netlist_text, compiled);
                    std::cout << "Compiled Verilog [" << comp.id << "]: " << compiled.module_name
                              << " -> " << compiled.library_path << "\n";
                }
            }

            std::cout << "Compiled schematic: " << net.nets.size() << " nets, "
                      << net.bridges.size() << " bridges";
            if (net.computed_tmax > 0.0) std::cout << ", tmax=" << net.computed_tmax;
            std::cout << "\n";
            if (opts.max_timestep <= 0.0 && net.computed_tmax > 0.0) {
                opts.max_timestep = net.computed_tmax;
            }
        } else {
            netlist_text = read_text(netlist_path);
        }

        if (!verilog_path.empty()) {
            mixsim::sim::VerilatorDriver vdrv;
            mixsim::sim::VerilatorCompileOptions vopts;
            vopts.enable_timing = enable_timing;
            if (!work_dir.empty()) {
                vopts.out_dir = (std::filesystem::path(work_dir) / "verilator_build").string();
            }
            auto compiled = vdrv.compile(verilog_path, vopts);
            std::cout << "Compiled Verilog: " << compiled.module_name
                      << " (" << compiled.inputs.size() << " in, "
                      << compiled.outputs.size() << " out, "
                      << compiled.inouts.size() << " inout, "
                      << (compiled.has_timing ? "timing" : "no-timing") << ")\n"
                      << "  library: " << compiled.library_path << "\n";
            netlist_text = mixsim::sim::VerilatorDriver::bind_d_cosim_path(netlist_text, compiled);
        }

        if (!dump_netlist_path.empty()) {
            write_text(dump_netlist_path, netlist_text);
            std::cout << "Dumped netlist: " << dump_netlist_path << "\n";
        }
        if (compile_only) {
            return 0;
        }

        if (!sweep_spec.empty()) {
            // Parameter sweep mode: run the netlist once per sweep value/combination.
            const std::string effective_sweep_dir = sweep_dir.empty()
                ? (workspace_dir.empty() ? std::filesystem::path(input_path).parent_path().string() : workspace_dir)
                : sweep_dir;
            const std::string sweep_out_dir = effective_sweep_dir + "/sweep_" + std::filesystem::path(input_path).stem().string();

            mixsim::sim::SimOptions sopts = opts;
            sopts.on_log = [](const std::string& line) {
                if (line.rfind("[convergence]", 0) == 0) std::cout << line << "\n";
            };

            auto summary = mixsim::core::run_sweep(netlist_text,
                                                   {mixsim::core::parse_sweep_spec(sweep_spec)},
                                                   sweep_out_dir, sopts);

            std::cout << "Parameter sweep '" << sweep_spec << "': "
                      << summary.runs.size() << " run(s), "
                      << (summary.all_ok ? "all OK" : "some FAILED")
                      << " | elapsed=" << summary.elapsed_seconds << "s\n";
            std::cout << "Summary CSV: " << sweep_out_dir << "/sweep_summary.csv\n";
            for (const auto& r : summary.runs) {
                std::cout << "  " << r.spec << "=" << r.value
                          << " -> " << (r.ok ? "OK" : "FAILED")
                          << " | " << r.out_path
                          << " | " << r.elapsed_seconds << "s";
                if (!r.ok) std::cout << " | " << r.error_message;
                std::cout << "\n";
            }
            return summary.all_ok ? 0 : 1;
        }

        mixsim::sim::WaveformStore store;
        mixsim::sim::NgspiceDriver ndrv;
        ndrv.set_auto_converge(!no_fallback);
        if (!preset_name.empty()) ndrv.set_preset(preset_name);
        opts.on_log = [](const std::string& line) {
            if (line.rfind("[convergence]", 0) == 0) std::cout << line << "\n";
        };
        auto res = ndrv.run_netlist_text(netlist_text, store, opts);

        if (json_output) {
            nlohmann::ordered_json j = {
                {"ok", res.ok},
                {"plot", res.plot_name},
                {"preset", ndrv.last_preset_used()},
                {"attempts", ndrv.convergence_attempts()},
                {"analog_pts", res.analog_points},
                {"traces", store.analog_traces().size()},
                {"digital_tracks", store.digital_tracks().size()},
                {"digital_events", res.digital_events},
                {"elapsed_seconds", res.elapsed_seconds},
                {"error_message", res.error_message},
            };
            std::cout << j.dump(2) << "\n";
        } else {
            std::cout << "Simulation " << (res.ok ? "OK" : "FAILED")
                      << " | plot=" << (res.plot_name.empty() ? "-" : res.plot_name)
                      << " | preset=" << (ndrv.last_preset_used().empty() ? "-" : ndrv.last_preset_used())
                      << " | attempts=" << ndrv.convergence_attempts()
                      << " | analog_pts=" << res.analog_points
                      << " | traces=" << store.analog_traces().size()
                      << " | digital_tracks=" << store.digital_tracks().size()
                      << " | digital_events=" << res.digital_events
                      << " | elapsed=" << res.elapsed_seconds << "s\n";
        }

        if (!res.ok) {
            if (have_schematic) {
                std::string combined = res.error_message;
                for (const auto& l : res.logs) combined += "\n" + l;
                emit_sim_error_diagnostics(combined, &loaded_doc, &compiled_net);
            }
            std::cerr << "Error: " << res.error_message << "\n";
            return res.exit_code != 0 ? res.exit_code : 1;
        }

        if (!out_path.empty()) {
            if (have_schematic) {
                for (const auto& [raw, alias] : compiled_net.waveform_aliases) {
                    store.set_alias(raw, alias);
                }
                for (const auto& [bus, bits] : compiled_net.bus_metadata) {
                    store.set_bus(bus, bits);
                }
                for (const auto& w : loaded_doc.wires) {
                    if (!w.label.empty()) {
                        store.add_user_label(w.label);
                    }
                }
                for (const auto& d : loaded_doc.directives) {
                    if (d.type == mixsim::core::SimulationDirective::Type::Tran) {
                        store.set_analysis_mode("tran"); break;
                    } else if (d.type == mixsim::core::SimulationDirective::Type::Ac) {
                        store.set_analysis_mode("ac"); break;
                    } else if (d.type == mixsim::core::SimulationDirective::Type::Dc) {
                        store.set_analysis_mode("dc"); break;
                    } else if (d.type == mixsim::core::SimulationDirective::Type::Op) {
                        store.set_analysis_mode("op"); break;
                    }
                }
            }
            store.save_binary(out_path);
            std::cout << "Saved waveform store: " << out_path << "\n";
        }

        if (!export_csv_path.empty()) {
            store.save_csv(export_csv_path);
            std::cout << "Exported waveform CSV: " << export_csv_path << "\n";
        }
        return 0;
    } catch (const std::exception& ex) {
        std::cerr << "Fatal: " << ex.what() << "\n";
        return 1;
    }
}
