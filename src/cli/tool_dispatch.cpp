#include "cli/tool_dispatch.hpp"

#include "core/math/waveform_math.hpp"
#include "core/model/schematic_document.hpp"
#include "core/model/symbol_definition.hpp"
#include "core/netlist/netlist_compiler.hpp"
#include "core/netlist/parameter_sweep.hpp"
#include "core/netlist/spice_model_parser.hpp"
#include "core/workspace/workspace.hpp"
#include "sim/data_store/waveform_store.hpp"
#include "sim/ngspice_driver/ngspice_driver.hpp"
#include "sim/verilator_driver/multi_block_wrapper.hpp"
#include "sim/verilator_driver/verilator_driver.hpp"
#include "sim/verilator_driver/verilog_inspector.hpp"

#include <algorithm>
#include <atomic>
#include <cctype>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <mutex>
#include <set>
#include <sstream>
#include <stdexcept>
#include <vector>

namespace mixsim::cli {

namespace {

namespace fs = std::filesystem;
using mixsim::core::Component;
using mixsim::core::Pin;
using mixsim::core::Point;
using mixsim::core::SchematicDocument;
using mixsim::core::SimulationDirective;
using mixsim::core::Symbol;
using mixsim::core::SymbolDefinition;
using mixsim::core::ToolDiagnostic;
using mixsim::core::Wire;
using mixsim::core::Workspace;
using mixsim::sim::LogicState;
using mixsim::sim::WaveformStore;
using nlohmann::ordered_json;

struct SimRuntimeState {
    std::mutex mu;
    std::atomic<bool> active{false};
    std::atomic<bool> cancel_requested{false};
    std::string state = "idle"; // idle|running|completed|failed|cancelled
    bool last_ok = false;
    std::string last_plot;
    std::string last_preset;
    std::string last_out_path;
    std::string last_error;
    double last_elapsed_seconds = 0.0;
};

SimRuntimeState& sim_state() {
    static SimRuntimeState s;
    return s;
}

std::string to_lower_ascii(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(),
                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    return s;
}

ordered_json make_envelope(const std::string& cmd, bool ok,
                           ordered_json data = ordered_json::object(),
                           ordered_json warnings = ordered_json::array(),
                           ordered_json errors = ordered_json::array()) {
    return {
        {"ok", ok},
        {"command", cmd},
        {"data", std::move(data)},
        {"warnings", std::move(warnings)},
        {"errors", std::move(errors)},
    };
}

ordered_json make_error_obj(const std::string& code, const std::string& message,
                            const std::string& suggestion = {},
                            const std::string& instance_id = {},
                            const std::string& pin_id = {},
                            const std::string& net_name = {}) {
    ordered_json e = {{"code", code}, {"message", message}};
    ordered_json loc = ordered_json::object();
    if (!instance_id.empty()) loc["instance_id"] = instance_id;
    if (!pin_id.empty()) loc["pin_id"] = pin_id;
    if (!net_name.empty()) loc["net_name"] = net_name;
    if (!loc.empty()) e["location"] = std::move(loc);
    if (!suggestion.empty()) e["suggestion"] = suggestion;
    return e;
}

ordered_json compile_diag_to_json(const mixsim::core::CompileDiagnostic& d) {
    return make_error_obj(d.code_string(), d.message, d.suggestion,
                          d.component_id, d.pin_id, d.net_name);
}

void split_diagnostics(const std::vector<ToolDiagnostic>& diags,
                       ordered_json& warnings, ordered_json& errors,
                       bool& has_error) {
    has_error = false;
    for (const auto& d : diags) {
        if (d.severity == "error") {
            has_error = true;
            errors.push_back(d.to_json());
        } else if (d.severity == "warning") {
            warnings.push_back(d.to_json());
        }
    }
}

void split_compile_diagnostics(const std::vector<mixsim::core::CompileDiagnostic>& diags,
                               ordered_json& warnings, ordered_json& errors,
                               bool& has_error) {
    has_error = false;
    for (const auto& d : diags) {
        if (d.severity == mixsim::core::DiagnosticSeverity::Error) {
            has_error = true;
            errors.push_back(compile_diag_to_json(d));
        } else if (d.severity == mixsim::core::DiagnosticSeverity::Warning) {
            warnings.push_back(compile_diag_to_json(d));
        }
    }
}

std::string classify_exception_code(const std::string& msg) {
    for (const char* prefix : {"PATH_TRAVERSAL:", "MISSING_MODEL_FILE:", "INVALID_SCHEMA:",
                               "MISSING_SYMBOL:", "SUBCKT_PIN_MISMATCH:", "VERILOG_PORT_MISMATCH:",
                               "INVALID_BRIDGE_CONFIG:", "DUPLICATE_REF:", "SIM_ERROR:"}) {
        const std::string p(prefix);
        if (msg.rfind(p, 0) == 0) return p.substr(0, p.size() - 1);
    }
    return "TOOL_ERROR";
}

std::string read_file_text(const fs::path& p) {
    std::ifstream in(p, std::ios::binary);
    if (!in) throw std::runtime_error("MISSING_MODEL_FILE: Cannot open file: " + p.string());
    std::ostringstream ss;
    ss << in.rdbuf();
    return ss.str();
}

std::string resolve_ws_dir(const ordered_json& args, const std::string& workspace_dir) {
    if (!workspace_dir.empty()) return workspace_dir;
    if (args.contains("workspace") && args.at("workspace").is_string()) {
        return args.at("workspace").get<std::string>();
    }
    return {};
}

std::string resolve_ws_dir_or_path(const ordered_json& args, const std::string& workspace_dir) {
    std::string d = resolve_ws_dir(args, workspace_dir);
    if (!d.empty()) return d;
    if (args.contains("path") && args.at("path").is_string()) {
        return args.at("path").get<std::string>();
    }
    return {};
}

Workspace open_ws(const ordered_json& args, const std::string& workspace_dir) {
    const std::string dir = resolve_ws_dir_or_path(args, workspace_dir);
    if (dir.empty()) {
        throw std::runtime_error("INVALID_SCHEMA: Workspace path is required (--workspace or args.workspace).");
    }
    return Workspace::open(dir);
}

std::optional<Workspace> try_open_ws(const ordered_json& args, const std::string& workspace_dir) {
    const std::string dir = resolve_ws_dir(args, workspace_dir);
    if (dir.empty()) return std::nullopt;
    return Workspace::open(dir);
}

fs::path resolve_target_path(const std::optional<Workspace>& ws,
                             const std::string& raw_path,
                             bool default_to_schematics = false) {
    if (raw_path.empty()) throw std::runtime_error("INVALID_SCHEMA: 'path' is required.");
    if (ws) {
        std::string p = raw_path;
        if (default_to_schematics && p.find('/') == std::string::npos && p.find('\\') == std::string::npos) {
            if (p.size() < 5 || to_lower_ascii(p.substr(p.size() - 5)) != ".json") p += ".json";
            p = "schematics/" + p;
        }
        return ws->resolve_confined_path(p);
    }
    return fs::path(raw_path);
}

SymbolDefinition parse_symbol_arg(const ordered_json& args) {
    if (args.contains("symbol") && args.at("symbol").is_object()) {
        return SymbolDefinition::from_json(args.at("symbol"));
    }
    return SymbolDefinition::from_json(args);
}

// ---------------------------------------------------------------------------
// Workspace IPC queue helpers for live GUI synchronization
// ---------------------------------------------------------------------------

fs::path ipc_dir_for(const Workspace& ws) { return ws.root() / ".mixsim_ipc"; }
fs::path ipc_state_path(const Workspace& ws) { return ipc_dir_for(ws) / "state.json"; }
fs::path ipc_queue_path(const Workspace& ws) { return ipc_dir_for(ws) / "queue.jsonl"; }

bool append_ipc_command(const Workspace& ws, const ordered_json& payload, bool require_attached) {
    const fs::path state_file = ipc_state_path(ws);
    if (require_attached && !fs::exists(state_file)) return false;
    std::error_code ec;
    fs::create_directories(ipc_dir_for(ws), ec);
    std::ofstream out(ipc_queue_path(ws), std::ios::binary | std::ios::app);
    if (!out) return false;
    out << payload.dump() << "\n";
    out.flush();
    return static_cast<bool>(out);
}

void maybe_notify_gui(const std::optional<Workspace>& ws, const ordered_json& payload) {
    if (!ws) return;
    append_ipc_command(*ws, payload, /*require_attached=*/true);
}

// ---------------------------------------------------------------------------
// Schematic resolution, mutation & Manhattan auto-router helpers
// ---------------------------------------------------------------------------

SchematicDocument load_schematic_file(const fs::path& fp) {
    if (!fs::is_regular_file(fp)) {
        throw std::runtime_error("MISSING_MODEL_FILE: Schematic file not found: " + fp.string());
    }
    return SchematicDocument::from_json_string(read_file_text(fp));
}

void save_schematic_file(const fs::path& fp, const SchematicDocument& doc, bool dry_run) {
    if (dry_run) return;
    mixsim::core::atomic_write_text(fp, doc.to_json_string(2) + "\n");
}

std::optional<Symbol> resolve_symbol_for_doc(const SchematicDocument& doc,
                                             const std::optional<Workspace>& ws,
                                             const std::string& symbol_id) {
    if (const auto* s = doc.find_symbol(symbol_id)) return *s;
    if (ws) {
        if (auto wsym = ws->get_symbol(symbol_id)) return wsym->to_legacy_symbol();
    }
    if (const auto* b = mixsim::core::find_builtin_symbol(symbol_id)) {
        return b->to_legacy_symbol();
    }
    return std::nullopt;
}

std::string resolve_ref_prefix(const SchematicDocument& doc,
                               const std::optional<Workspace>& ws,
                               const std::string& symbol_id) {
    if (ws) {
        if (auto wsym = ws->get_symbol(symbol_id); wsym && !wsym->ref_prefix.empty()) {
            return wsym->ref_prefix;
        }
    }
    if (const auto* b = mixsim::core::find_builtin_symbol(symbol_id)) {
        if (!b->ref_prefix.empty()) return b->ref_prefix;
    }
    if (const auto* s = doc.find_symbol(symbol_id); s && !s->spice_prefix.empty()) {
        if (s->spice_prefix == "VERILOG") return "U";
        if (s->spice_prefix == "GND") return "G";
        return s->spice_prefix;
    }
    if (symbol_id == "VERILOG") return "U";
    if (symbol_id == "GND") return "G";
    return symbol_id.empty() ? "U" : symbol_id.substr(0, 1);
}

std::string next_component_id(const SchematicDocument& doc, const std::string& prefix) {
    std::set<std::string> used;
    for (const auto& c : doc.components) used.insert(c.id);
    int n = 1;
    while (used.count(prefix + std::to_string(n)) > 0) ++n;
    return prefix + std::to_string(n);
}

std::string next_wire_id(const SchematicDocument& doc) {
    std::set<std::string> used;
    for (const auto& w : doc.wires) used.insert(w.id);
    int n = 1;
    while (used.count("w" + std::to_string(n)) > 0) ++n;
    return "w" + std::to_string(n);
}

Component* find_component_mut(SchematicDocument& doc, const std::string& id) {
    for (auto& c : doc.components) {
        if (c.id == id) return &c;
    }
    return nullptr;
}

const Component* find_component_const(const SchematicDocument& doc, const std::string& id) {
    for (const auto& c : doc.components) {
        if (c.id == id) return &c;
    }
    return nullptr;
}

Point resolve_pin_world_pos(const SchematicDocument& doc,
                            const std::optional<Workspace>& ws,
                            const std::string& comp_id,
                            const std::string& pin_id) {
    const Component* comp = find_component_const(doc, comp_id);
    if (!comp) {
        throw std::runtime_error("INVALID_SCHEMA: Component not found: " + comp_id);
    }
    std::vector<Pin> pins;
    if (!comp->pins.empty()) {
        pins = comp->pins;
    } else if (auto sym = resolve_symbol_for_doc(doc, ws, comp->symbol_id)) {
        pins = sym->pins;
    }
    const std::string low = to_lower_ascii(pin_id);
    for (const auto& p : pins) {
        if (p.id == pin_id || to_lower_ascii(p.id) == low || to_lower_ascii(p.name) == low) {
            return comp->pin_world_pos(p);
        }
    }
    throw std::runtime_error("INVALID_SCHEMA: Pin '" + pin_id + "' not found on component '" + comp_id + "'.");
}

std::vector<std::pair<Point, Point>> manhattan_segments(const Point& a, const Point& b,
                                                        const std::string& style) {
    if (a == b) return {};
    if (a.x == b.x || a.y == b.y) return {{a, b}};
    if (to_lower_ascii(style) == "vh") {
        Point corner{a.x, b.y};
        return {{a, corner}, {corner, b}};
    }
    Point corner{b.x, a.y};
    return {{a, corner}, {corner, b}};
}

bool same_segment(const Wire& w, const Point& a, const Point& b) {
    return (w.start == a && w.end == b) || (w.start == b && w.end == a);
}

SimulationDirective directive_from_json(const ordered_json& jd) {
    SimulationDirective d;
    d.type = mixsim::core::detail::directive_type_from_string(jd.value("type", "raw"));
    d.tstep = jd.value("tstep", 0.0);
    d.tstop = jd.value("tstop", 0.0);
    d.tstart = jd.value("tstart", 0.0);
    d.tmax = jd.value("tmax", 0.0);
    d.sweep_type = jd.value("sweep_type", "");
    d.points = jd.value("points", 0);
    d.fstart = jd.value("fstart", 0.0);
    d.fstop = jd.value("fstop", 0.0);
    d.dc_source = jd.value("dc_source", "");
    d.dc_start = jd.value("dc_start", 0.0);
    d.dc_stop = jd.value("dc_stop", 0.0);
    d.dc_step = jd.value("dc_step", 0.0);
    d.var_name = jd.value("var_name", "");
    d.var_value = jd.value("var_value", 0.0);
    d.var_expr = jd.value("var_expr", "");
    d.raw_text = jd.value("raw_text", "");
    return d;
}

ordered_json apply_schematic_op(SchematicDocument& doc,
                                const std::optional<Workspace>& ws,
                                const std::string& op,
                                const ordered_json& args) {
    if (op == "place_instance" || op == "schematic.place_instance") {
        const std::string sym_id = args.value("symbol_id", "");
        if (sym_id.empty()) {
            throw std::runtime_error("INVALID_SCHEMA: place_instance requires 'symbol_id'.");
        }
        auto sym = resolve_symbol_for_doc(doc, ws, sym_id);
        if (!sym) {
            throw std::runtime_error("MISSING_SYMBOL: Symbol not found: " + sym_id);
        }
        std::string id = args.value("id", "");
        if (id.empty()) id = next_component_id(doc, resolve_ref_prefix(doc, ws, sym_id));
        if (find_component_const(doc, id)) {
            throw std::runtime_error("DUPLICATE_REF: Component ID already exists: " + id);
        }
        Component c;
        c.id = id;
        c.symbol_id = sym_id;
        c.value = args.value("value", "");
        if (args.contains("position") && args.at("position").is_object()) {
            c.position = mixsim::core::detail::point_from_json(args.at("position"));
        }
        c.rotation_deg = args.value("rotation_deg", 0);
        c.mirrored = args.value("mirrored", false);
        c.model_name = args.value("model_name", "");
        c.model_card = args.value("model_card", "");
        c.verilog_path = args.value("verilog_path", "");
        if (args.contains("params") && args.at("params").is_object()) {
            for (auto it = args.at("params").begin(); it != args.at("params").end(); ++it) {
                c.params[it.key()] = it.value().is_string() ? it.value().get<std::string>() : it.value().dump();
            }
        }
        if (args.contains("pins") && args.at("pins").is_array()) {
            for (const auto& jp : args.at("pins")) c.pins.push_back(mixsim::core::detail::pin_from_json(jp));
        }
        if (args.contains("bridge") && args.at("bridge").is_object()) {
            c.bridge = mixsim::core::detail::bridge_from_json(args.at("bridge"));
        }
        doc.components.push_back(std::move(c));
        return {{"op", "place_instance"}, {"id", id}, {"symbol_id", sym_id}};
    }

    if (op == "move_instance" || op == "schematic.move_instance") {
        const std::string id = args.value("id", "");
        auto* c = find_component_mut(doc, id);
        if (!c) throw std::runtime_error("INVALID_SCHEMA: Component not found: " + id);
        if (args.contains("position") && args.at("position").is_object()) {
            c->position = mixsim::core::detail::point_from_json(args.at("position"));
        }
        if (args.contains("rotation_deg")) c->rotation_deg = args.at("rotation_deg").get<int>();
        if (args.contains("mirrored")) c->mirrored = args.at("mirrored").get<bool>();
        return {{"op", "move_instance"}, {"id", id}, {"position", mixsim::core::detail::point_to_json(c->position)}};
    }

    if (op == "delete_instance" || op == "schematic.delete_instance") {
        const std::string id = args.value("id", "");
        auto it = std::find_if(doc.components.begin(), doc.components.end(),
                               [&](const Component& c) { return c.id == id; });
        if (it == doc.components.end()) {
            throw std::runtime_error("INVALID_SCHEMA: Component not found: " + id);
        }
        doc.components.erase(it);
        return {{"op", "delete_instance"}, {"id", id}, {"deleted", true}};
    }

    if (op == "update_properties" || op == "schematic.update_properties") {
        const std::string id = args.value("id", "");
        auto* c = find_component_mut(doc, id);
        if (!c) throw std::runtime_error("INVALID_SCHEMA: Component not found: " + id);
        if (args.contains("value") && args.at("value").is_string()) c->value = args.at("value").get<std::string>();
        if (args.contains("model_name") && args.at("model_name").is_string()) c->model_name = args.at("model_name").get<std::string>();
        if (args.contains("model_card") && args.at("model_card").is_string()) c->model_card = args.at("model_card").get<std::string>();
        if (args.contains("verilog_path") && args.at("verilog_path").is_string()) c->verilog_path = args.at("verilog_path").get<std::string>();
        if (args.contains("position") && args.at("position").is_object()) {
            c->position = mixsim::core::detail::point_from_json(args.at("position"));
        }
        if (args.contains("rotation_deg")) c->rotation_deg = args.at("rotation_deg").get<int>();
        if (args.contains("mirrored")) c->mirrored = args.at("mirrored").get<bool>();
        if (args.contains("params") && args.at("params").is_object()) {
            if (args.value("replace_params", false)) c->params.clear();
            for (auto it = args.at("params").begin(); it != args.at("params").end(); ++it) {
                if (it.value().is_null()) c->params.erase(it.key());
                else c->params[it.key()] = it.value().is_string() ? it.value().get<std::string>() : it.value().dump();
            }
        }
        if (args.value("clear_bridge", false)) c->bridge.reset();
        else if (args.contains("bridge") && args.at("bridge").is_object()) {
            c->bridge = mixsim::core::detail::bridge_from_json(args.at("bridge"));
        }
        return {{"op", "update_properties"}, {"id", id}};
    }

    if (op == "add_wire" || op == "schematic.add_wire") {
        if (!args.contains("start") || !args.contains("end")) {
            throw std::runtime_error("INVALID_SCHEMA: add_wire requires 'start' and 'end'.");
        }
        const Point s = mixsim::core::detail::point_from_json(args.at("start"));
        const Point e = mixsim::core::detail::point_from_json(args.at("end"));
        const std::string label = args.value("label", "");
        const bool ortho = args.value("orthogonal", false);
        const std::string style = args.value("route_style", "hv");
        std::vector<std::pair<Point, Point>> segs = ortho ? manhattan_segments(s, e, style) : std::vector<std::pair<Point, Point>>{{s, e}};
        ordered_json created_ids = ordered_json::array();
        bool labeled = false;
        for (const auto& [pa, pb] : segs) {
            if (pa == pb) continue;
            Wire w;
            w.id = (segs.size() == 1 && args.contains("id") && args.at("id").is_string() && !args.at("id").get<std::string>().empty())
                ? args.at("id").get<std::string>()
                : next_wire_id(doc);
            w.start = pa;
            w.end = pb;
            if (!labeled && !label.empty()) {
                w.label = label;
                labeled = true;
            }
            created_ids.push_back(w.id);
            doc.wires.push_back(std::move(w));
        }
        return {{"op", "add_wire"}, {"wire_ids", std::move(created_ids)}};
    }

    if (op == "connect_pins" || op == "schematic.connect_pins") {
        const std::string from_id = args.value("from_id", "");
        const std::string from_pin = args.value("from_pin", "");
        const std::string to_id = args.value("to_id", "");
        const std::string to_pin = args.value("to_pin", "");
        if (from_id.empty() || from_pin.empty() || to_id.empty() || to_pin.empty()) {
            throw std::runtime_error("INVALID_SCHEMA: connect_pins requires from_id, from_pin, to_id, to_pin.");
        }
        const Point p1 = resolve_pin_world_pos(doc, ws, from_id, from_pin);
        const Point p2 = resolve_pin_world_pos(doc, ws, to_id, to_pin);
        const std::string style = args.value("route_style", "hv");
        const std::string label = args.value("label", "");
        const auto segs = manhattan_segments(p1, p2, style);
        ordered_json created_ids = ordered_json::array();
        ordered_json seg_json = ordered_json::array();
        bool labeled = false;
        for (const auto& [pa, pb] : segs) {
            seg_json.push_back({{"start", mixsim::core::detail::point_to_json(pa)},
                                {"end", mixsim::core::detail::point_to_json(pb)}});
            auto existing = std::find_if(doc.wires.begin(), doc.wires.end(),
                                         [&](const Wire& w) { return same_segment(w, pa, pb); });
            if (existing != doc.wires.end()) {
                if (!labeled && !label.empty()) {
                    existing->label = label;
                    labeled = true;
                }
                created_ids.push_back(existing->id);
                continue;
            }
            Wire w;
            w.id = next_wire_id(doc);
            w.start = pa;
            w.end = pb;
            if (!labeled && !label.empty()) {
                w.label = label;
                labeled = true;
            }
            created_ids.push_back(w.id);
            doc.wires.push_back(std::move(w));
        }
        return {
            {"op", "connect_pins"},
            {"from", mixsim::core::detail::point_to_json(p1)},
            {"to", mixsim::core::detail::point_to_json(p2)},
            {"wire_ids", std::move(created_ids)},
            {"segments", std::move(seg_json)},
        };
    }

    if (op == "delete_wire" || op == "schematic.delete_wire") {
        const std::string id = args.value("id", "");
        auto it = std::find_if(doc.wires.begin(), doc.wires.end(),
                               [&](const Wire& w) { return w.id == id; });
        if (it == doc.wires.end()) {
            throw std::runtime_error("INVALID_SCHEMA: Wire not found: " + id);
        }
        doc.wires.erase(it);
        return {{"op", "delete_wire"}, {"id", id}, {"deleted", true}};
    }

    if (op == "label_net" || op == "schematic.label_net") {
        const std::string label = args.value("label", "");
        if (args.contains("wire_id") && args.at("wire_id").is_string()) {
            const std::string wid = args.at("wire_id").get<std::string>();
            auto it = std::find_if(doc.wires.begin(), doc.wires.end(),
                                   [&](const Wire& w) { return w.id == wid; });
            if (it == doc.wires.end()) {
                throw std::runtime_error("INVALID_SCHEMA: Wire not found: " + wid);
            }
            it->label = label;
            return {{"op", "label_net"}, {"wire_id", wid}, {"label", label}};
        }
        if (args.contains("component_id") && args.contains("pin_id")) {
            const Point p = resolve_pin_world_pos(doc, ws,
                args.at("component_id").get<std::string>(),
                args.at("pin_id").get<std::string>());
            for (auto& w : doc.wires) {
                if (w.start == p || w.end == p) {
                    w.label = label;
                    return {{"op", "label_net"}, {"wire_id", w.id}, {"label", label}};
                }
            }
            // No wire attached yet: create a zero-length stub? Better: 10-grid stub labeled cleanly.
            Wire w;
            w.id = next_wire_id(doc);
            w.start = p;
            w.end = {p.x, p.y};
            w.label = label;
            const std::string wid = w.id;
            doc.wires.push_back(std::move(w));
            return {{"op", "label_net"}, {"wire_id", wid}, {"label", label}};
        }
        throw std::runtime_error("INVALID_SCHEMA: label_net requires 'wire_id' or ('component_id' and 'pin_id').");
    }

    if (op == "set_title") {
        doc.title = args.value("title", doc.title);
        return {{"op", "set_title"}, {"title", doc.title}};
    }
    if (op == "add_directive") {
        doc.directives.push_back(directive_from_json(args.contains("directive") ? args.at("directive") : args));
        return {{"op", "add_directive"}, {"count", doc.directives.size()}};
    }
    if (op == "set_directives") {
        doc.directives.clear();
        if (args.contains("directives") && args.at("directives").is_array()) {
            for (const auto& jd : args.at("directives")) doc.directives.push_back(directive_from_json(jd));
        }
        return {{"op", "set_directives"}, {"count", doc.directives.size()}};
    }
    if (op == "set_bridge" && args.contains("bridge") && args.at("bridge").is_object()) {
        doc.default_bridge = mixsim::core::detail::bridge_from_json(args.at("bridge"));
        return {{"op", "set_bridge"}};
    }
    if (op == "set_clock_hz") {
        doc.digital_clock_hz = args.value("digital_clock_hz", args.value("clk_hz", 0.0));
        return {{"op", "set_clock_hz"}, {"digital_clock_hz", doc.digital_clock_hz}};
    }
    throw std::runtime_error("INVALID_SCHEMA: Unknown schematic op: " + op);
}

// Shared schematic + Verilog compilation helper used by schematic.export_netlist, sim.compile, sim.run.
struct BuildArtifacts {
    bool ok = false;
    mixsim::core::CompiledNetlist net;
    std::string netlist_text;
    std::string verilog_library_path;
    bool verilog_cache_hit = false;
    ordered_json warnings = ordered_json::array();
    ordered_json errors = ordered_json::array();
};

BuildArtifacts compile_schematic_pipeline(const SchematicDocument& doc,
                                          const fs::path& schematic_path,
                                          const std::optional<Workspace>& ws,
                                          const std::string& work_dir_arg,
                                          bool enable_timing,
                                          bool compile_verilog) {
    BuildArtifacts art;
    const fs::path input_dir = schematic_path.parent_path();
    const fs::path effective_work_dir = !work_dir_arg.empty()
        ? fs::path(work_dir_arg)
        : (ws ? ws->root() : input_dir);

    mixsim::core::CompileOptions copts;
    copts.base_dir = input_dir.string();
    if (ws) copts.workspace = &(*ws);

    art.net = mixsim::core::compile_netlist(doc, copts);
    bool has_err = false;
    split_compile_diagnostics(art.net.diagnostics, art.warnings, art.errors, has_err);
    if (!art.net.ok || has_err) {
        art.ok = false;
        return art;
    }
    art.netlist_text = art.net.spice_text;

    if (compile_verilog) {
        if (art.net.uses_merged_verilog) {
            mixsim::sim::MultiBlockCompileOptions mbopts;
            mbopts.enable_timing = enable_timing;
            mbopts.cache_dir = (effective_work_dir / "dcosim_cache").string();
            auto mb = mixsim::sim::compile_multi_block_digital(art.net.digital_instances, mbopts);
            if (!mb.ok) {
                art.errors.push_back(make_error_obj("SIM_ERROR", mb.error_message));
                art.ok = false;
                return art;
            }
            art.netlist_text = mixsim::sim::bind_multi_block_d_cosim(art.netlist_text, mb);
            art.verilog_library_path = mb.library_path;
            art.verilog_cache_hit = mb.cache_hit;
            for (const auto& [k, v] : mb.signal_aliases) art.net.waveform_aliases[k] = v;
            for (const auto& [k, v] : mb.bus_metadata) art.net.bus_metadata[k] = v;
        } else {
            mixsim::sim::VerilatorDriver vdrv;
            for (const auto& comp : doc.components) {
                if (comp.verilog_path.empty()) continue;
                fs::path vp(comp.verilog_path);
                if (vp.is_relative() && !input_dir.empty()) vp = input_dir / vp;
                if (!fs::exists(vp)) {
                    art.errors.push_back(make_error_obj("MISSING_MODEL_FILE",
                        "Verilog file not found: " + vp.string(), {}, comp.id));
                    art.ok = false;
                    return art;
                }
                mixsim::sim::VerilatorCompileOptions vopts;
                vopts.enable_timing = enable_timing;
                vopts.out_dir = (effective_work_dir / ("verilator_" + comp.id)).string();
                auto compiled = vdrv.compile(vp.string(), vopts);
                art.netlist_text = mixsim::sim::VerilatorDriver::bind_d_cosim_path(art.netlist_text, compiled);
                art.verilog_library_path = compiled.library_path;
            }
        }
    }
    art.ok = true;
    return art;
}

// ---------------------------------------------------------------------------
// Waveform measurement helpers
// ---------------------------------------------------------------------------

std::vector<double> extract_column(const mixsim::sim::ChunkedColumn<double>& col,
                                   std::size_t i0, std::size_t i1) {
    std::vector<double> out;
    out.reserve(i1 > i0 ? i1 - i0 : 0);
    for (std::size_t i = i0; i < i1; ++i) out.push_back(col[i]);
    return out;
}

std::pair<std::size_t, std::size_t> slice_indices(const mixsim::sim::AnalogTrace& scale,
                                                  std::optional<double> t_start,
                                                  std::optional<double> t_end) {
    const std::size_t n = scale.size();
    std::size_t i0 = 0, i1 = n;
    if (t_start) {
        while (i0 < n && scale.real[i0] < *t_start) ++i0;
    }
    if (t_end) {
        while (i1 > i0 && scale.real[i1 - 1] > *t_end) --i1;
    }
    return {i0, i1};
}

std::vector<double> find_analog_crossings(const std::vector<double>& x,
                                          const std::vector<double>& y,
                                          double thresh,
                                          bool rising) {
    std::vector<double> ts;
    for (std::size_t i = 1; i < std::min(x.size(), y.size()); ++i) {
        const bool cond = rising ? (y[i - 1] < thresh && y[i] >= thresh)
                                 : (y[i - 1] > thresh && y[i] <= thresh);
        if (!cond) continue;
        const double dy = y[i] - y[i - 1];
        const double frac = (std::fabs(dy) > 1e-30) ? (thresh - y[i - 1]) / dy : 0.5;
        ts.push_back(x[i - 1] + frac * (x[i] - x[i - 1]));
    }
    return ts;
}

std::optional<double> avg_edge_time(const std::vector<double>& x,
                                    const std::vector<double>& y,
                                    double lo_th, double hi_th, bool rising) {
    auto t1 = find_analog_crossings(x, y, rising ? lo_th : hi_th, rising);
    auto t2 = find_analog_crossings(x, y, rising ? hi_th : lo_th, rising);
    double sum = 0.0;
    int count = 0;
    std::size_t j = 0;
    for (double a : t1) {
        while (j < t2.size() && t2[j] <= a) ++j;
        if (j < t2.size()) {
            sum += (t2[j] - a);
            ++count;
        }
    }
    if (count == 0) return std::nullopt;
    return sum / static_cast<double>(count);
}

std::optional<double> first_digital_rising(const mixsim::sim::DigitalTrack& tr,
                                           std::optional<double> t_start,
                                           std::optional<double> t_end) {
    for (std::size_t i = 1; i < tr.size(); ++i) {
        const double t = tr.events[i].time;
        if (t_start && t < *t_start) continue;
        if (t_end && t > *t_end) break;
        if (tr.events[i - 1].state == LogicState::Low && tr.events[i].state == LogicState::High) {
            return t;
        }
    }
    return std::nullopt;
}

std::string explain_code_suggestion(const std::string& code) {
    if (code == "MISSING_SYMBOL") return "Create or import the symbol in workspace symbols/ or verify symbol_id spelling.";
    if (code == "MISSING_MODEL_FILE") return "Import the SPICE/Verilog model into the workspace and check relative paths.";
    if (code == "SUBCKT_PIN_MISMATCH") return "Run model.inspect_spice_subckt and update binding.pin_order to match the .subckt header order.";
    if (code == "VERILOG_PORT_MISMATCH") return "Run model.inspect_verilog_ports and align symbol pins and port_map widths/directions.";
    if (code == "FLOATING_PIN") return "Connect the pin to a wire/net or add a ground/power reference.";
    if (code == "DUPLICATE_REF") return "Rename one of the colliding component reference designators.";
    if (code == "MISSING_GROUND") return "Place a GND symbol or label the reference node '0'.";
    if (code == "BUS_WIDTH_MISMATCH") return "Ensure connected digital bus pins share the same bit width.";
    if (code == "DIGITAL_DRIVER_CONFLICT") return "Remove duplicate digital outputs driving the same net.";
    if (code == "SHORT_CIRCUIT") return "Insert series resistance or remove parallel/shorted ideal voltage sources.";
    if (code == "INVALID_BRIDGE_CONFIG") return "Ensure vil < vih, vol < voh, positive delays/rise/fall times, and r_out >= 0.";
    if (code == "UNPOWERED_SUBCKT") return "Connect the subcircuit power pins (VCC+/VCC-/VDD/VSS) to valid supply rails.";
    if (code == "PATH_TRAVERSAL") return "Keep all model, schematic, and output paths inside the active workspace directory.";
    if (code == "INVALID_SCHEMA") return "Check the payload against schemas/*.schema.json and tools.list input_schema.";
    return "Inspect simulation logs and run schematic.run_erc to isolate the failing node or component.";
}

ordered_json obj_schema(ordered_json props, std::vector<const char*> req = {}) {
    ordered_json s = {
        {"type", "object"},
        {"properties", std::move(props)},
    };
    if (!req.empty()) {
        ordered_json r = ordered_json::array();
        for (const char* k : req) r.push_back(k);
        s["required"] = std::move(r);
    }
    return s;
}

ordered_json prop_str(const char* desc) { return {{"type", "string"}, {"description", desc}}; }
ordered_json prop_bool(const char* desc) { return {{"type", "boolean"}, {"description", desc}}; }
ordered_json prop_num(const char* desc) { return {{"type", "number"}, {"description", desc}}; }
ordered_json prop_int(const char* desc) { return {{"type", "integer"}, {"description", desc}}; }
ordered_json prop_obj(const char* desc) { return {{"type", "object"}, {"description", desc}}; }
ordered_json prop_arr(const char* desc) { return {{"type", "array"}, {"description", desc}}; }

ordered_json tool_entry(const char* name, const char* description,
                        const std::vector<const char*>& required = {},
                        ordered_json input_schema = ordered_json::object()) {
    ordered_json req = ordered_json::array();
    for (const char* r : required) req.push_back(r);
    if (input_schema.empty()) input_schema = obj_schema(ordered_json::object(), required);
    return {
        {"name", name},
        {"description", description},
        {"required_args", std::move(req)},
        {"input_schema", std::move(input_schema)},
    };
}

} // namespace

ordered_json list_tools_manifest() {
    ordered_json tools = ordered_json::array({
        tool_entry("tools.list", "List available MixSim headless tools and JSON schemas."),
        // Workspace
        tool_entry("workspace.create", "Create a v2 MixSim workspace.", {"path", "name"},
                   obj_schema({{"path", prop_str("Directory path")}, {"name", prop_str("Workspace name")}}, {"path", "name"})),
        tool_entry("workspace.open", "Open a v2 or legacy v1 MixSim workspace.", {"path"},
                   obj_schema({{"path", prop_str("Workspace directory or manifest path")}}, {"path"})),
        tool_entry("workspace.inspect", "Inspect workspace configuration and paths.", {},
                   obj_schema({{"workspace", prop_str("Workspace directory")}})),
        tool_entry("workspace.list_assets", "List workspace symbols, models, schematics, and runs.", {},
                   obj_schema({{"workspace", prop_str("Workspace directory")}})),
        tool_entry("workspace.update_settings", "Update workspace simulation/bridge settings.", {},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"name", prop_str("Name")},
                               {"active_schematic", prop_str("Active schematic relative path")},
                               {"default_sim", prop_obj("Sim defaults")}, {"default_bridge", prop_obj("Bridge defaults")}})),
        tool_entry("workspace.validate", "Validate workspace manifest, symbols, and model paths.", {},
                   obj_schema({{"workspace", prop_str("Workspace directory")}})),
        // Symbols & Models
        tool_entry("symbol.list", "List built-in and workspace symbols.", {},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"include_builtins", prop_bool("Include built-in symbols")}})),
        tool_entry("symbol.get", "Fetch a symbol definition by ID.", {"id"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"id", prop_str("Symbol ID")}}, {"id"})),
        tool_entry("symbol.create", "Validate and create a workspace symbol.", {"symbol"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"symbol", prop_obj("SymbolDefinition JSON")},
                               {"overwrite", prop_bool("Overwrite if exists")}}, {"symbol"})),
        tool_entry("symbol.update", "Validate and update an existing workspace symbol.", {"symbol"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"symbol", prop_obj("SymbolDefinition JSON")}}, {"symbol"})),
        tool_entry("symbol.delete", "Delete a workspace symbol by ID.", {"id"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"id", prop_str("Symbol ID")}}, {"id"})),
        tool_entry("symbol.validate", "Validate a symbol definition without saving.", {"symbol"},
                   obj_schema({{"symbol", prop_obj("SymbolDefinition JSON")}}, {"symbol"})),
        tool_entry("model.import_spice", "Copy a SPICE model/subckt file into workspace models/spice/.", {"src"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"src", prop_str("Source file path")},
                               {"name", prop_str("Optional target filename")}}, {"src"})),
        tool_entry("model.import_verilog", "Copy a Verilog/SV file into workspace models/verilog/.", {"src"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"src", prop_str("Source file path")},
                               {"name", prop_str("Optional target filename")}}, {"src"})),
        tool_entry("model.inspect_spice_subckt", "Parse SPICE .subckt/.model definitions and ports.", {},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"file", prop_str("SPICE file")},
                               {"text", prop_str("Inline SPICE text")}})),
        tool_entry("model.inspect_verilog_ports", "Inspect Verilog module ports and parameters via Verilator.", {},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"file", prop_str("Verilog/SV file")},
                               {"files", prop_arr("List of Verilog/SV files")}, {"top_module", prop_str("Top module")},
                               {"include_dirs", prop_arr("Include directories")}})),
        // Schematics
        tool_entry("schematic.create", "Create a schematic JSON file.", {"path"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"path", prop_str("Schematic path")},
                               {"title", prop_str("Title")}, {"directives", prop_arr("Simulation directives")},
                               {"default_bridge", prop_obj("Default A2D/D2A bridge")}, {"digital_clock_hz", prop_num("Digital clock Hz")},
                               {"overwrite", prop_bool("Overwrite existing")}, {"dry_run", prop_bool("Validate without writing")}}, {"path"})),
        tool_entry("schematic.get", "Load and return a schematic document JSON.", {"path"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"path", prop_str("Schematic path")}}, {"path"})),
        tool_entry("schematic.place_instance", "Place a component instance on a schematic.", {"path", "symbol_id"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"path", prop_str("Schematic path")},
                               {"symbol_id", prop_str("Symbol ID")}, {"id", prop_str("Optional ref designator")},
                               {"value", prop_str("Component value")}, {"position", prop_obj("{x, y}")},
                               {"rotation_deg", prop_int("0, 90, 180, 270")}, {"mirrored", prop_bool("Mirror X")},
                               {"model_name", prop_str("SPICE model name")}, {"model_card", prop_str("Inline .model card")},
                               {"verilog_path", prop_str("Legacy Verilog path")}, {"params", prop_obj("Instance params")},
                               {"bridge", prop_obj("Bridge override")}, {"dry_run", prop_bool("Dry run")}}, {"path", "symbol_id"})),
        tool_entry("schematic.move_instance", "Move/rotate/mirror a component instance.", {"path", "id", "position"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"path", prop_str("Schematic path")},
                               {"id", prop_str("Instance ID")}, {"position", prop_obj("{x, y}")},
                               {"rotation_deg", prop_int("Rotation degrees")}, {"mirrored", prop_bool("Mirrored")},
                               {"dry_run", prop_bool("Dry run")}}, {"path", "id", "position"})),
        tool_entry("schematic.delete_instance", "Delete a component instance.", {"path", "id"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"path", prop_str("Schematic path")},
                               {"id", prop_str("Instance ID")}, {"dry_run", prop_bool("Dry run")}}, {"path", "id"})),
        tool_entry("schematic.update_properties", "Update component value, model, params, or bridge override.", {"path", "id"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"path", prop_str("Schematic path")},
                               {"id", prop_str("Instance ID")}, {"value", prop_str("Value")},
                               {"model_name", prop_str("Model name")}, {"model_card", prop_str("Inline model card")},
                               {"verilog_path", prop_str("Verilog path")}, {"params", prop_obj("Parameter updates")},
                               {"replace_params", prop_bool("Replace all params")}, {"bridge", prop_obj("Bridge override")},
                               {"clear_bridge", prop_bool("Clear bridge override")}, {"dry_run", prop_bool("Dry run")}}, {"path", "id"})),
        tool_entry("schematic.connect_pins", "Auto-route orthogonal Manhattan wire(s) between two pins.",
                   {"path", "from_id", "from_pin", "to_id", "to_pin"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"path", prop_str("Schematic path")},
                               {"from_id", prop_str("Source instance ID")}, {"from_pin", prop_str("Source pin ID/name")},
                               {"to_id", prop_str("Target instance ID")}, {"to_pin", prop_str("Target pin ID/name")},
                               {"label", prop_str("Optional net label")}, {"route_style", prop_str("hv or vh")},
                               {"dry_run", prop_bool("Dry run")}}, {"path", "from_id", "from_pin", "to_id", "to_pin"})),
        tool_entry("schematic.add_wire", "Add a wire segment between grid points.", {"path", "start", "end"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"path", prop_str("Schematic path")},
                               {"start", prop_obj("{x, y}")}, {"end", prop_obj("{x, y}")},
                               {"id", prop_str("Optional wire ID")}, {"label", prop_str("Optional net label")},
                               {"orthogonal", prop_bool("Split diagonal into Manhattan segments")},
                               {"route_style", prop_str("hv or vh")}, {"dry_run", prop_bool("Dry run")}}, {"path", "start", "end"})),
        tool_entry("schematic.delete_wire", "Delete a wire segment by ID.", {"path", "id"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"path", prop_str("Schematic path")},
                               {"id", prop_str("Wire ID")}, {"dry_run", prop_bool("Dry run")}}, {"path", "id"})),
        tool_entry("schematic.label_net", "Set or clear a net label on a wire or attached pin.", {"path", "label"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"path", prop_str("Schematic path")},
                               {"wire_id", prop_str("Wire ID")}, {"component_id", prop_str("Component ID")},
                               {"pin_id", prop_str("Pin ID")}, {"label", prop_str("Net label")},
                               {"dry_run", prop_bool("Dry run")}}, {"path", "label"})),
        tool_entry("schematic.run_erc", "Run electrical rules check (ERC) on a schematic.", {"path"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"path", prop_str("Schematic path")}}, {"path"})),
        tool_entry("schematic.export_netlist", "Compile schematic to SPICE/XSPICE netlist.", {"path"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"path", prop_str("Schematic path")},
                               {"out_path", prop_str("Optional output .cir path")},
                               {"compile_verilog", prop_bool("Compile Verilator d_cosim library")},
                               {"timing", prop_bool("Enable Verilator --timing")}}, {"path"})),
        tool_entry("schematic.apply_batch", "Atomically apply multiple schematic operations in one transaction.",
                   {"path", "ops"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"path", prop_str("Schematic path")},
                               {"ops", prop_arr("List of {op, ...} operations")},
                               {"run_erc", prop_bool("Run ERC on final document")},
                               {"dry_run", prop_bool("Validate without writing")}}, {"path", "ops"})),
        // Simulation & Analysis
        tool_entry("sim.compile", "Compile schematic and Verilator d_cosim blocks without running ngspice.", {"schematic"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"schematic", prop_str("Schematic path")},
                               {"work_dir", prop_str("Build cache dir")}, {"timing", prop_bool("Enable --timing")},
                               {"out_netlist", prop_str("Optional output netlist path")}}, {"schematic"})),
        tool_entry("sim.run", "Compile and simulate a schematic or netlist and save MXSW waveform store.", {},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"schematic", prop_str("Schematic path")},
                               {"netlist", prop_str("SPICE netlist path")}, {"verilog", prop_str("Standalone Verilog path")},
                               {"out", prop_str("Output MXSW .bin/.mxsw path")}, {"work_dir", prop_str("Build cache dir")},
                               {"preset", prop_str("Convergence preset name")}, {"no_fallback", prop_bool("Disable auto fallback")},
                               {"timing", prop_bool("Enable --timing")}, {"max_dt", prop_num("Max timestep seconds")},
                               {"clk_hz", prop_num("Digital clock Hz")},
                               {"sweep", prop_str("Sweep spec: 'name=start:stop:step' or 'name=v1,v2,v3'")},
                               {"sweep_dir", prop_str("Directory for per-run waveform stores + summary CSV")}})),
        tool_entry("sim.sweep", "Run a parameter sweep over a netlist/schematic, saving one waveform store per value.",
                   {"schematic", "sweep"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"schematic", prop_str("Schematic path")},
                               {"netlist", prop_str("SPICE netlist path")}, {"sweep", prop_str("Sweep spec")},
                               {"sweep_dir", prop_str("Output directory")}, {"work_dir", prop_str("Build cache dir")},
                               {"preset", prop_str("Convergence preset name")}, {"no_fallback", prop_bool("Disable auto fallback")},
                               {"timing", prop_bool("Enable --timing")}, {"max_dt", prop_num("Max timestep seconds")},
                               {"clk_hz", prop_num("Digital clock Hz")}, {"out", prop_str("Optional summary CSV path")}},
                               {"schematic", "sweep"})),
        tool_entry("sim.status", "Return active/latest simulation status and metrics."),
        tool_entry("sim.cancel", "Request cancellation of an active simulation."),
        tool_entry("waveform.list_signals", "List analog traces, digital tracks, aliases, and buses in an MXSW file.", {"file"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"file", prop_str("MXSW .bin/.mxsw path")}}, {"file"})),
        tool_entry("waveform.query", "Query time-windowed decimated analog traces and digital events.", {"file"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"file", prop_str("MXSW file path")},
                               {"signals", prop_arr("Signal names or aliases")}, {"t_start", prop_num("Window start")},
                               {"t_end", prop_num("Window end")}, {"max_points", prop_int("Max decimation buckets")}}, {"file"})),
        tool_entry("waveform.export_csv", "Export an MXSW waveform store to CSV (scale + interpolated analog traces + digital states).", {"file"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"file", prop_str("MXSW .bin/.mxsw path")},
                               {"out", prop_str("Output CSV path")}}, {"file"})),
        tool_entry("waveform.measure", "Measure RMS, mean, min/max, rise/fall, freq, duty, delay, THD, FFT, Bode, or math expression.", {"file"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"file", prop_str("MXSW file path")},
                               {"signal", prop_str("Signal name or alias")}, {"expression", prop_str("Math expression")},
                               {"t_start", prop_num("Window start")}, {"t_end", prop_num("Window end")},
                               {"threshold", prop_num("Logic/edge threshold")}, {"delay_to", prop_str("Second signal for delay")},
                               {"delay_threshold", prop_num("Threshold for second signal")},
                               {"n_fft", prop_int("FFT length")}, {"max_harmonic", prop_int("Max THD harmonic")}}, {"file"})),
        tool_entry("diagnostics.explain_error", "Explain a MixSim/ngspice error code or log with suggested fixes.", {},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"code", prop_str("ERC error code")},
                               {"error", prop_str("Error message")}, {"log", prop_str("Simulation log")},
                               {"schematic", prop_str("Optional schematic path for target matching")}})),
        // GUI Bridge
        tool_entry("ui.get_state", "Read live attached GUI state snapshot from workspace IPC.", {},
                   obj_schema({{"workspace", prop_str("Workspace directory")}})),
        tool_entry("ui.open_view", "Request the attached GUI to open a view (workspace/schematic/symbol/waveform/verilog).", {"view"},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"view", prop_str("View kind")},
                               {"path", prop_str("Asset path")}}, {"view"})),
        tool_entry("ui.highlight_items", "Highlight components/nets in the attached GUI schematic editor.", {},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"components", prop_arr("Component IDs")},
                               {"nets", prop_arr("Net names")}, {"clear", prop_bool("Clear highlights")}})),
        tool_entry("ui.plot_signals", "Open/plot specified signals in the attached GUI waveform viewer.", {},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"file", prop_str("Waveform file")},
                               {"signals", prop_arr("Signal names/aliases")}, {"replace", prop_bool("Replace visible traces")}})),
        tool_entry("ui.zoom_time_range", "Zoom the attached GUI waveform viewer to a time range or fit all.", {},
                   obj_schema({{"workspace", prop_str("Workspace directory")}, {"t_start", prop_num("Start time")},
                               {"t_end", prop_num("End time")}, {"fit_all", prop_bool("Fit full range")}})),
    });
    return {{"schema_version", 2}, {"tools", std::move(tools)}};
}

ordered_json dispatch_tool(const std::string& command,
                           const ordered_json& raw_args,
                           const std::string& workspace_dir,
                           bool dry_run_flag) {
    const ordered_json empty_obj = ordered_json::object();
    const ordered_json& args = raw_args.is_object() ? raw_args : empty_obj;
    const bool dry_run = dry_run_flag || args.value("dry_run", false);
    try {
        if (command == "tools.list") {
            return make_envelope(command, true, list_tools_manifest());
        }

        // ---- Workspace ----
        if (command == "workspace.create") {
            const std::string path = (args.contains("path") && args.at("path").is_string())
                ? args.at("path").get<std::string>()
                : workspace_dir;
            const std::string name = args.value("name", "");
            if (path.empty() || name.empty()) {
                return make_envelope(command, false, {}, {},
                    ordered_json::array({make_error_obj("INVALID_SCHEMA", "workspace.create requires 'path' and 'name'.") }));
            }
            auto ws = Workspace::create(path, name);
            ordered_json data = ws.config().to_json();
            data["root"] = ws.root().generic_string();
            return make_envelope(command, true, std::move(data));
        }

        if (command == "workspace.open" || command == "workspace.inspect") {
            auto ws = open_ws(args, workspace_dir);
            ordered_json data = ws.config().to_json();
            data["root"] = ws.root().generic_string();
            data["is_legacy"] = ws.is_legacy();
            data["manifest_path"] = ws.manifest_path().generic_string();
            return make_envelope(command, true, std::move(data));
        }

        if (command == "workspace.list_assets") {
            auto ws = open_ws(args, workspace_dir);
            return make_envelope(command, true, ws.list_assets().to_json());
        }

        if (command == "workspace.update_settings") {
            auto ws = open_ws(args, workspace_dir);
            auto& cfg = ws.config_mut();
            if (args.contains("name") && args.at("name").is_string()) cfg.name = args.at("name").get<std::string>();
            if (args.contains("active_schematic") && args.at("active_schematic").is_string()) {
                cfg.active_schematic = args.at("active_schematic").get<std::string>();
            }
            if (args.contains("default_sim") && args.at("default_sim").is_object()) {
                const auto& ds = args.at("default_sim");
                if (ds.contains("preset")) cfg.default_sim.preset = ds.at("preset").get<std::string>();
                if (ds.contains("auto_fallback")) cfg.default_sim.auto_fallback = ds.at("auto_fallback").get<bool>();
                if (ds.contains("clk_hz")) cfg.default_sim.clk_hz = ds.at("clk_hz").get<double>();
                if (ds.contains("max_dt")) cfg.default_sim.max_dt = ds.at("max_dt").get<double>();
            }
            if (args.contains("default_bridge") && args.at("default_bridge").is_object()) {
                cfg.default_bridge = mixsim::core::detail::bridge_from_json(args.at("default_bridge"));
            }
            auto diags = mixsim::core::validate_bridge_params(cfg.default_bridge);
            ordered_json warnings = ordered_json::array(), errors = ordered_json::array();
            bool has_err = false;
            split_diagnostics(diags, warnings, errors, has_err);
            if (has_err) return make_envelope(command, false, {}, std::move(warnings), std::move(errors));
            if (!dry_run) ws.save();
            return make_envelope(command, true, ws.config().to_json(), std::move(warnings), std::move(errors));
        }

        if (command == "workspace.validate") {
            auto ws = open_ws(args, workspace_dir);
            auto diags = ws.validate();
            ordered_json warnings = ordered_json::array(), errors = ordered_json::array();
            bool has_err = false;
            split_diagnostics(diags, warnings, errors, has_err);
            return make_envelope(command, !has_err, {{"valid", !has_err}}, std::move(warnings), std::move(errors));
        }

        // ---- Symbols & Models ----
        if (command == "symbol.list") {
            const bool include_builtins = args.value("include_builtins", true);
            ordered_json items = ordered_json::array();
            const std::string ws_dir = resolve_ws_dir_or_path(args, workspace_dir);
            if (!ws_dir.empty()) {
                auto ws = Workspace::open(ws_dir);
                for (const auto& s : ws.list_symbols(include_builtins)) items.push_back(s.to_json());
            } else if (include_builtins) {
                for (const auto& s : mixsim::core::builtin_symbols()) items.push_back(s.to_json());
            }
            return make_envelope(command, true, {{"symbols", std::move(items)}});
        }

        if (command == "symbol.get") {
            const std::string id = args.value("id", "");
            if (id.empty()) {
                return make_envelope(command, false, {}, {},
                    ordered_json::array({make_error_obj("INVALID_SCHEMA", "symbol.get requires 'id'.") }));
            }
            const std::string ws_dir = resolve_ws_dir_or_path(args, workspace_dir);
            std::optional<SymbolDefinition> found;
            if (!ws_dir.empty()) found = Workspace::open(ws_dir).get_symbol(id);
            else if (const auto* b = mixsim::core::find_builtin_symbol(id)) found = *b;
            if (!found) {
                return make_envelope(command, false, {}, {},
                    ordered_json::array({make_error_obj("MISSING_SYMBOL", "Symbol not found: " + id)}));
            }
            return make_envelope(command, true, {{"symbol", found->to_json()}});
        }

        if (command == "symbol.validate") {
            auto sym = parse_symbol_arg(args);
            auto diags = mixsim::core::validate_symbol(sym);
            ordered_json warnings = ordered_json::array(), errors = ordered_json::array();
            bool has_err = false;
            split_diagnostics(diags, warnings, errors, has_err);
            return make_envelope(command, !has_err, {{"valid", !has_err}, {"id", sym.id}},
                                 std::move(warnings), std::move(errors));
        }

        if (command == "symbol.create" || command == "symbol.update") {
            auto ws = open_ws(args, workspace_dir);
            auto sym = parse_symbol_arg(args);
            auto diags = mixsim::core::validate_symbol(sym);
            ordered_json warnings = ordered_json::array(), errors = ordered_json::array();
            bool has_err = false;
            split_diagnostics(diags, warnings, errors, has_err);
            if (has_err) return make_envelope(command, false, {}, std::move(warnings), std::move(errors));
            if (dry_run) {
                return make_envelope(command, true, {{"id", sym.id}, {"dry_run", true}},
                                     std::move(warnings), std::move(errors));
            }
            const bool overwrite = (command == "symbol.update") || args.value("overwrite", false);
            auto saved = ws.save_symbol(sym, overwrite);
            maybe_notify_gui(ws, {{"cmd", "workspace.refresh_symbols"}, {"id", sym.id}});
            return make_envelope(command, true, {
                {"id", sym.id},
                {"path", ws.to_relative_posix(saved)},
            }, std::move(warnings), std::move(errors));
        }

        if (command == "symbol.delete") {
            auto ws = open_ws(args, workspace_dir);
            const std::string id = args.value("id", "");
            if (id.empty()) {
                return make_envelope(command, false, {}, {},
                    ordered_json::array({make_error_obj("INVALID_SCHEMA", "symbol.delete requires 'id'.") }));
            }
            if (dry_run) return make_envelope(command, true, {{"id", id}, {"dry_run", true}});
            bool removed = ws.delete_symbol(id);
            if (!removed) {
                return make_envelope(command, false, {}, {},
                    ordered_json::array({make_error_obj("MISSING_SYMBOL", "Workspace symbol not found: " + id)}));
            }
            maybe_notify_gui(ws, {{"cmd", "workspace.refresh_symbols"}, {"id", id}});
            return make_envelope(command, true, {{"id", id}, {"deleted", true}});
        }

        if (command == "model.import_spice" || command == "model.import_verilog") {
            auto ws = open_ws(args, workspace_dir);
            const std::string src = args.value("src", "");
            const std::string dest_name = args.value("name", "");
            if (src.empty()) {
                return make_envelope(command, false, {}, {},
                    ordered_json::array({make_error_obj("INVALID_SCHEMA", "Model import requires 'src'.") }));
            }
            const std::string kind = (command == "model.import_spice") ? "spice" : "verilog";
            if (dry_run) return make_envelope(command, true, {{"kind", kind}, {"src", src}, {"dry_run", true}});
            auto dst = ws.import_model_file(src, kind, dest_name);
            maybe_notify_gui(ws, {{"cmd", "workspace.refresh"}});
            return make_envelope(command, true, {
                {"kind", kind},
                {"path", ws.to_relative_posix(dst)},
                {"abs_path", dst.generic_string()},
            });
        }

        if (command == "model.inspect_spice_subckt") {
            std::string text;
            if (args.contains("text") && args.at("text").is_string()) {
                text = args.at("text").get<std::string>();
            } else if (args.contains("file") && args.at("file").is_string()) {
                const std::string file_arg = args.at("file").get<std::string>();
                const std::string ws_dir = resolve_ws_dir_or_path(args, workspace_dir);
                fs::path fp = ws_dir.empty() ? fs::path(file_arg) : Workspace::open(ws_dir).resolve_confined_path(file_arg);
                text = read_file_text(fp);
            } else {
                return make_envelope(command, false, {}, {},
                    ordered_json::array({make_error_obj("INVALID_SCHEMA", "Provide 'file' or 'text'.") }));
            }
            auto lib = mixsim::core::parse_spice_library(text);
            ordered_json subckts = ordered_json::array();
            for (const auto& sc : lib.subckts) {
                ordered_json dp = ordered_json::object();
                for (const auto& [k, v] : sc.default_params) dp[k] = v;
                subckts.push_back({
                    {"name", sc.name},
                    {"ports", sc.ports},
                    {"default_params", std::move(dp)},
                    {"line_number", sc.line_number},
                    {"has_nested_subckt", sc.has_nested_subckt},
                    {"includes", sc.includes},
                    {"libs", sc.libs},
                });
            }
            ordered_json models = ordered_json::array();
            for (const auto& m : lib.models) {
                models.push_back({{"name", m.name}, {"type", m.type}, {"line_number", m.line_number}});
            }
            ordered_json warnings = ordered_json::array();
            for (const auto& w : lib.warnings) {
                warnings.push_back({{"code", "SPICE_PARSE_WARNING"}, {"message", w}});
            }
            return make_envelope(command, true, {
                {"subckts", std::move(subckts)},
                {"models", std::move(models)},
                {"includes", lib.includes},
                {"libs", lib.libs},
            }, std::move(warnings));
        }

        if (command == "model.inspect_verilog_ports") {
            std::vector<std::string> files;
            const std::string ws_dir = resolve_ws_dir_or_path(args, workspace_dir);
            auto resolve_file = [&](const std::string& f) -> std::string {
                if (!ws_dir.empty()) return Workspace::open(ws_dir).resolve_confined_path(f).string();
                return f;
            };
            if (args.contains("file") && args.at("file").is_string()) {
                files.push_back(resolve_file(args.at("file").get<std::string>()));
            }
            if (args.contains("files") && args.at("files").is_array()) {
                for (const auto& f : args.at("files")) {
                    if (!f.is_string()) throw std::runtime_error("INVALID_SCHEMA: 'files' entries must be strings.");
                    files.push_back(resolve_file(f.get<std::string>()));
                }
            }
            const std::string top = args.value("top_module", "");
            std::vector<std::string> inc;
            if (args.contains("include_dirs") && args.at("include_dirs").is_array()) {
                for (const auto& d : args.at("include_dirs")) {
                    if (!d.is_string()) throw std::runtime_error("INVALID_SCHEMA: 'include_dirs' entries must be strings.");
                    inc.push_back(d.get<std::string>());
                }
            }
            auto res = mixsim::sim::inspect_verilog_module(files, top, inc);
            if (!res.ok) {
                return make_envelope(command, false, res.to_json(), {},
                    ordered_json::array({make_error_obj(classify_exception_code(res.error_message), res.error_message)}));
            }
            return make_envelope(command, true, res.to_json());
        }

        // ---- Schematics ----
        if (command == "schematic.create") {
            auto ws = try_open_ws(args, workspace_dir);
            const fs::path fp = resolve_target_path(ws, args.value("path", ""), /*default_to_schematics=*/true);
            if (fs::exists(fp) && !args.value("overwrite", false)) {
                return make_envelope(command, false, {}, {},
                    ordered_json::array({make_error_obj("INVALID_SCHEMA", "Schematic already exists: " + fp.string(),
                                                        "Pass overwrite=true to replace it.")}));
            }
            SchematicDocument doc;
            doc.schema_version = 2;
            doc.title = args.value("title", fp.stem().string());
            doc.digital_clock_hz = args.value("digital_clock_hz", 0.0);
            if (args.contains("default_bridge") && args.at("default_bridge").is_object()) {
                doc.default_bridge = mixsim::core::detail::bridge_from_json(args.at("default_bridge"));
            }
            if (args.contains("directives") && args.at("directives").is_array()) {
                for (const auto& jd : args.at("directives")) doc.directives.push_back(directive_from_json(jd));
            }
            save_schematic_file(fp, doc, dry_run);
            if (!dry_run) maybe_notify_gui(ws, {{"cmd", "workspace.refresh"}});
            return make_envelope(command, true, {
                {"path", ws ? ws->to_relative_posix(fp) : fp.generic_string()},
                {"title", doc.title},
                {"dry_run", dry_run},
            });
        }

        if (command == "schematic.get") {
            auto ws = try_open_ws(args, workspace_dir);
            const fs::path fp = resolve_target_path(ws, args.value("path", ""), true);
            auto doc = load_schematic_file(fp);
            return make_envelope(command, true, {
                {"path", ws ? ws->to_relative_posix(fp) : fp.generic_string()},
                {"schematic", doc.to_json()},
            });
        }

        if (command == "schematic.place_instance" || command == "schematic.move_instance" ||
            command == "schematic.delete_instance" || command == "schematic.update_properties" ||
            command == "schematic.connect_pins" || command == "schematic.add_wire" ||
            command == "schematic.delete_wire" || command == "schematic.label_net") {
            auto ws = try_open_ws(args, workspace_dir);
            const fs::path fp = resolve_target_path(ws, args.value("path", ""), true);
            auto doc = load_schematic_file(fp);
            ordered_json result = apply_schematic_op(doc, ws, command, args);
            doc.revision += 1;
            save_schematic_file(fp, doc, dry_run);
            result["path"] = ws ? ws->to_relative_posix(fp) : fp.generic_string();
            result["revision"] = doc.revision;
            result["dry_run"] = dry_run;
            if (!dry_run) {
                maybe_notify_gui(ws, {
                    {"cmd", "schematic.sync"},
                    {"path", fp.generic_string()},
                    {"op", command},
                    {"args", args},
                });
            }
            return make_envelope(command, true, std::move(result));
        }

        if (command == "schematic.apply_batch") {
            auto ws = try_open_ws(args, workspace_dir);
            const fs::path fp = resolve_target_path(ws, args.value("path", ""), true);
            if (!args.contains("ops") || !args.at("ops").is_array()) {
                return make_envelope(command, false, {}, {},
                    ordered_json::array({make_error_obj("INVALID_SCHEMA", "apply_batch requires an 'ops' array.")}));
            }
            auto doc = load_schematic_file(fp);
            ordered_json applied = ordered_json::array();
            std::size_t idx = 0;
            try {
                for (const auto& item : args.at("ops")) {
                    if (!item.is_object() || !item.contains("op") || !item.at("op").is_string()) {
                        throw std::runtime_error("INVALID_SCHEMA: Each batch item must be an object with string 'op'.");
                    }
                    applied.push_back(apply_schematic_op(doc, ws, item.at("op").get<std::string>(), item));
                    ++idx;
                }
            } catch (const std::exception& ex) {
                const std::string msg = ex.what();
                return make_envelope(command, false,
                    {{"failed_op_index", idx}, {"rolled_back", true}, {"applied_before_error", idx}},
                    {},
                    ordered_json::array({make_error_obj(classify_exception_code(msg), msg)}));
            }
            ordered_json warnings = ordered_json::array(), errors = ordered_json::array();
            bool erc_ok = true;
            if (args.value("run_erc", false)) {
                mixsim::core::CompileOptions copts;
                copts.base_dir = fp.parent_path().string();
                if (ws) copts.workspace = &(*ws);
                auto net = mixsim::core::compile_netlist(doc, copts);
                bool has_err = false;
                split_compile_diagnostics(net.diagnostics, warnings, errors, has_err);
                erc_ok = net.ok && !has_err;
            }
            doc.revision += 1;
            save_schematic_file(fp, doc, dry_run);
            if (!dry_run) {
                maybe_notify_gui(ws, {
                    {"cmd", "schematic.apply_batch"},
                    {"path", fp.generic_string()},
                    {"ops", args.at("ops")},
                });
            }
            return make_envelope(command, erc_ok, {
                {"path", ws ? ws->to_relative_posix(fp) : fp.generic_string()},
                {"revision", doc.revision},
                {"applied_count", applied.size()},
                {"results", std::move(applied)},
                {"erc_ok", erc_ok},
                {"dry_run", dry_run},
            }, std::move(warnings), std::move(errors));
        }

        if (command == "schematic.run_erc") {
            auto ws = try_open_ws(args, workspace_dir);
            const fs::path fp = resolve_target_path(ws, args.value("path", ""), true);
            auto doc = load_schematic_file(fp);
            mixsim::core::CompileOptions copts;
            copts.base_dir = fp.parent_path().string();
            if (ws) copts.workspace = &(*ws);
            auto net = mixsim::core::compile_netlist(doc, copts);
            ordered_json warnings = ordered_json::array(), errors = ordered_json::array();
            bool has_err = false;
            split_compile_diagnostics(net.diagnostics, warnings, errors, has_err);
            ordered_json nets = ordered_json::array();
            for (const auto& n : net.nets) {
                ordered_json pins = ordered_json::array();
                for (const auto& pr : n.pins) pins.push_back({{"component_id", pr.component_id}, {"pin_id", pr.pin_id}});
                nets.push_back({
                    {"name", n.name},
                    {"is_ground", n.is_ground},
                    {"is_analog", n.is_analog},
                    {"is_digital", n.is_digital},
                    {"pins", std::move(pins)},
                });
            }
            return make_envelope(command, net.ok && !has_err, {
                {"ok", net.ok && !has_err},
                {"net_count", net.nets.size()},
                {"bridge_count", net.bridges.size()},
                {"computed_tmax", net.computed_tmax},
                {"nets", std::move(nets)},
            }, std::move(warnings), std::move(errors));
        }

        if (command == "schematic.export_netlist") {
            auto ws = try_open_ws(args, workspace_dir);
            const fs::path fp = resolve_target_path(ws, args.value("path", ""), true);
            auto doc = load_schematic_file(fp);
            auto art = compile_schematic_pipeline(
                doc, fp, ws, args.value("work_dir", ""),
                args.value("timing", false),
                args.value("compile_verilog", false));
            if (!art.ok) {
                return make_envelope(command, false, {}, std::move(art.warnings), std::move(art.errors));
            }
            std::string saved_path;
            if (args.contains("out_path") && args.at("out_path").is_string() && !args.at("out_path").get<std::string>().empty()) {
                fs::path outp = resolve_target_path(ws, args.at("out_path").get<std::string>(), false);
                if (!dry_run) mixsim::core::atomic_write_text(outp, art.netlist_text);
                saved_path = ws ? ws->to_relative_posix(outp) : outp.generic_string();
            }
            ordered_json aliases = ordered_json::object();
            for (const auto& [k, v] : art.net.waveform_aliases) aliases[k] = v;
            ordered_json buses = ordered_json::object();
            for (const auto& [k, v] : art.net.bus_metadata) buses[k] = v;
            return make_envelope(command, true, {
                {"spice_text", art.netlist_text},
                {"net_count", art.net.nets.size()},
                {"bridge_count", art.net.bridges.size()},
                {"computed_tmax", art.net.computed_tmax},
                {"uses_merged_verilog", art.net.uses_merged_verilog},
                {"waveform_aliases", std::move(aliases)},
                {"bus_metadata", std::move(buses)},
                {"out_path", saved_path},
            }, std::move(art.warnings), std::move(art.errors));
        }

        // ---- Simulation & Diagnostics ----
        if (command == "sim.compile") {
            auto ws = try_open_ws(args, workspace_dir);
            const std::string sch_arg = args.value("schematic", args.value("path", ""));
            const fs::path fp = resolve_target_path(ws, sch_arg, true);
            auto doc = load_schematic_file(fp);
            auto art = compile_schematic_pipeline(
                doc, fp, ws, args.value("work_dir", ""),
                args.value("timing", false), /*compile_verilog=*/true);
            if (!art.ok) {
                return make_envelope(command, false, {}, std::move(art.warnings), std::move(art.errors));
            }
            std::string saved_netlist;
            if (args.contains("out_netlist") && args.at("out_netlist").is_string() && !args.at("out_netlist").get<std::string>().empty()) {
                fs::path outp = resolve_target_path(ws, args.at("out_netlist").get<std::string>(), false);
                if (!dry_run) mixsim::core::atomic_write_text(outp, art.netlist_text);
                saved_netlist = ws ? ws->to_relative_posix(outp) : outp.generic_string();
            }
            return make_envelope(command, true, {
                {"net_count", art.net.nets.size()},
                {"bridge_count", art.net.bridges.size()},
                {"computed_tmax", art.net.computed_tmax},
                {"uses_merged_verilog", art.net.uses_merged_verilog},
                {"verilog_library_path", art.verilog_library_path},
                {"verilog_cache_hit", art.verilog_cache_hit},
                {"spice_text", art.netlist_text},
                {"out_netlist", saved_netlist},
            }, std::move(art.warnings), std::move(art.errors));
        }

        if (command == "sim.status") {
            auto& st = sim_state();
            std::lock_guard<std::mutex> lk(st.mu);
            return make_envelope(command, true, {
                {"active", st.active.load()},
                {"state", st.state},
                {"last_ok", st.last_ok},
                {"last_plot", st.last_plot},
                {"last_preset", st.last_preset},
                {"last_out_path", st.last_out_path},
                {"last_error", st.last_error},
                {"last_elapsed_seconds", st.last_elapsed_seconds},
            });
        }

        if (command == "sim.cancel") {
            auto& st = sim_state();
            st.cancel_requested.store(true);
            bool was_active = st.active.load();
            if (was_active) {
                std::lock_guard<std::mutex> lk(st.mu);
                st.state = "cancelled";
            }
            return make_envelope(command, true, {{"cancelled", was_active}, {"state", was_active ? "cancelled" : "idle"}});
        }

        if (command == "sim.run") {
            auto ws = try_open_ws(args, workspace_dir);
            const std::string sch_arg = args.value("schematic", "");
            const std::string net_arg = args.value("netlist", "");
            if (sch_arg.empty() == net_arg.empty()) {
                return make_envelope(command, false, {}, {},
                    ordered_json::array({make_error_obj("INVALID_SCHEMA", "sim.run requires exactly one of 'schematic' or 'netlist'.") }));
            }

            std::string netlist_text;
            std::string preset_name = args.value("preset", "");
            bool no_fallback = args.value("no_fallback", false);
            bool enable_timing = args.value("timing", false);
            double max_dt = args.value("max_dt", 0.0);
            double clk_hz = args.value("clk_hz", 0.0);
            ordered_json warnings = ordered_json::array();
            mixsim::core::CompiledNetlist compiled_net;
            bool have_schematic = false;
            fs::path input_path;
            fs::path effective_work_dir;

            if (!sch_arg.empty()) {
                input_path = resolve_target_path(ws, sch_arg, true);
                auto doc = load_schematic_file(input_path);
                const std::string wd = (args.contains("work_dir") && args.at("work_dir").is_string())
                    ? args.at("work_dir").get<std::string>() : std::string{};
                effective_work_dir = !wd.empty()
                    ? fs::path(wd)
                    : (ws ? ws->root() : input_path.parent_path());
                if (ws && !no_fallback && preset_name.empty()) {
                    preset_name = ws->config().default_sim.preset == "default" ? "" : ws->config().default_sim.preset;
                }
                auto art = compile_schematic_pipeline(doc, input_path, ws, effective_work_dir.string(), enable_timing, true);
                warnings = std::move(art.warnings);
                if (!art.ok) {
                    return make_envelope(command, false, {}, std::move(warnings), std::move(art.errors));
                }
                compiled_net = std::move(art.net);
                netlist_text = std::move(art.netlist_text);
                have_schematic = true;
                if (max_dt <= 0.0 && compiled_net.computed_tmax > 0.0) max_dt = compiled_net.computed_tmax;
            } else {
                input_path = resolve_target_path(ws, net_arg, false);
                netlist_text = read_file_text(input_path);
                const std::string wd = (args.contains("work_dir") && args.at("work_dir").is_string())
                    ? args.at("work_dir").get<std::string>() : std::string{};
                effective_work_dir = !wd.empty()
                    ? fs::path(wd)
                    : (ws ? ws->root() : input_path.parent_path());
            }

            if (args.contains("verilog") && args.at("verilog").is_string() && !args.at("verilog").get<std::string>().empty()) {
                fs::path vp = resolve_target_path(ws, args.at("verilog").get<std::string>(), false);
                mixsim::sim::VerilatorDriver vdrv;
                mixsim::sim::VerilatorCompileOptions vopts;
                vopts.enable_timing = enable_timing;
                vopts.out_dir = (effective_work_dir / "verilator_build").string();
                auto compiled = vdrv.compile(vp.string(), vopts);
                netlist_text = mixsim::sim::VerilatorDriver::bind_d_cosim_path(netlist_text, compiled);
            }

            auto& st = sim_state();
            st.cancel_requested.store(false);
            st.active.store(true);
            {
                std::lock_guard<std::mutex> lk(st.mu);
                st.state = "running";
                st.last_error.clear();
            }

            WaveformStore store;
            mixsim::sim::NgspiceDriver ndrv;
            ndrv.set_auto_converge(!no_fallback);
            if (!preset_name.empty()) ndrv.set_preset(preset_name);
            mixsim::sim::SimOptions opts;
            opts.max_timestep = max_dt;
            opts.digital_clock_hz = clk_hz;
            opts.timeout_seconds = args.value("timeout_s", 0.0);
            opts.cancel_flag = &st.cancel_requested;
            opts.working_dir = effective_work_dir.string();

            auto res = ndrv.run_netlist_text(netlist_text, store, opts);

            std::string saved_out;
            if (res.ok) {
                if (have_schematic) {
                    for (const auto& [raw, alias] : compiled_net.waveform_aliases) store.set_alias(raw, alias);
                    for (const auto& [bus, bits] : compiled_net.bus_metadata) store.set_bus(bus, bits);
                }
                std::string out_arg = args.value("out", "");
                fs::path outp;
                if (!out_arg.empty()) {
                    outp = resolve_target_path(ws, out_arg, false);
                } else if (ws) {
                    std::error_code ec;
                    fs::create_directories(ws->root() / ws->config().runs_dir, ec);
                    outp = ws->root() / ws->config().runs_dir / (input_path.stem().string() + ".bin");
                }
                if (!outp.empty() && !dry_run) {
                    fs::create_directories(outp.parent_path());
                    store.save_binary(outp.string());
                    saved_out = outp.generic_string();
                }
            }

            st.active.store(false);
            {
                std::lock_guard<std::mutex> lk(st.mu);
                st.state = res.ok ? "completed" : (st.cancel_requested.load() ? "cancelled" : "failed");
                st.last_ok = res.ok;
                st.last_plot = res.plot_name;
                st.last_preset = ndrv.last_preset_used();
                st.last_out_path = saved_out;
                st.last_error = res.error_message;
                st.last_elapsed_seconds = res.elapsed_seconds;
            }

            ordered_json aliases = ordered_json::object();
            for (const auto& [k, v] : store.aliases()) aliases[k] = v;
            ordered_json buses = ordered_json::object();
            for (const auto& [k, v] : store.buses()) buses[k] = v.bits_msb_first;

            ordered_json data = {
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
                {"out_path", saved_out},
                {"aliases", std::move(aliases)},
                {"buses", std::move(buses)},
            };

            if (!res.ok) {
                // Auto-highlight offending components on the schematic from the sim error text.
                ordered_json matched_components = ordered_json::array();
                if (have_schematic && ws) {
                    try {
                        auto err_doc = load_schematic_file(input_path);
                        std::string combined = res.error_message;
                        for (const auto& l : res.logs) combined += "\n" + l;
                        std::set<std::string> seen;
                        for (const auto& tok :
                             mixsim::sim::NgspiceDriver::extract_error_targets(combined)) {
                            const std::string low = to_lower_ascii(tok);
                            for (const auto& comp : err_doc.components) {
                                if (to_lower_ascii(comp.id) == low ||
                                    (!comp.model_name.empty() &&
                                     to_lower_ascii(comp.model_name) == low)) {
                                    if (seen.insert(comp.id).second) {
                                        matched_components.push_back(comp.id);
                                    }
                                }
                            }
                        }
                    } catch (...) {
                        // Best-effort highlighting; never fail the sim error report because of it.
                    }
                    if (!matched_components.empty() && !dry_run) {
                        maybe_notify_gui(ws, {
                            {"cmd", "ui.highlight_items"},
                            {"components", std::move(matched_components)},
                        });
                    }
                }
                return make_envelope(command, false, std::move(data), std::move(warnings),
                    ordered_json::array({make_error_obj("SIM_ERROR", res.error_message,
                                                        mixsim::sim::NgspiceDriver::translate_error(res.error_message))}));
            }
            if (!saved_out.empty()) {
                maybe_notify_gui(ws, {{"cmd", "workspace.refresh"}});
            }
            return make_envelope(command, true, std::move(data), std::move(warnings));
        }

        if (command == "sim.sweep") {
            auto ws = try_open_ws(args, workspace_dir);
            const std::string sch_arg = args.value("schematic", "");
            const std::string net_arg = args.value("netlist", "");
            const std::string sweep_spec = args.value("sweep", "");
            const std::string sweep_dir_arg = args.value("sweep_dir", "");
            if (sweep_spec.empty()) {
                return make_envelope(command, false, {}, {},
                    ordered_json::array({make_error_obj("INVALID_SCHEMA", "sim.sweep requires 'sweep'.")}));
            }
            if (sch_arg.empty() == net_arg.empty()) {
                return make_envelope(command, false, {}, {},
                    ordered_json::array({make_error_obj("INVALID_SCHEMA", "sim.sweep requires exactly one of 'schematic' or 'netlist'.")}));
            }

            std::string netlist_text;
            mixsim::core::CompiledNetlist compiled_net;
            bool have_schematic = false;
            fs::path input_path;
            fs::path effective_work_dir;

            if (!sch_arg.empty()) {
                input_path = resolve_target_path(ws, sch_arg, true);
                auto doc = load_schematic_file(input_path);
                const std::string wd = (args.contains("work_dir") && args.at("work_dir").is_string())
                    ? args.at("work_dir").get<std::string>() : std::string{};
                effective_work_dir = !wd.empty()
                    ? fs::path(wd) : (ws ? ws->root() : input_path.parent_path());
                auto art = compile_schematic_pipeline(doc, input_path, ws, effective_work_dir.string(),
                                                      args.value("timing", false), true);
                if (!art.ok) {
                    return make_envelope(command, false, {}, std::move(art.warnings), std::move(art.errors));
                }
                compiled_net = std::move(art.net);
                netlist_text = std::move(art.netlist_text);
                have_schematic = true;
            } else {
                input_path = resolve_target_path(ws, net_arg, false);
                netlist_text = read_file_text(input_path);
                const std::string wd = (args.contains("work_dir") && args.at("work_dir").is_string())
                    ? args.at("work_dir").get<std::string>() : std::string{};
                effective_work_dir = !wd.empty()
                    ? fs::path(wd) : (ws ? ws->root() : input_path.parent_path());
            }

            const std::string effective_sweep_dir = sweep_dir_arg.empty()
                ? (effective_work_dir / ("sweep_" + input_path.stem().string())).string()
                : sweep_dir_arg;

            mixsim::sim::SimOptions sopts;
            sopts.max_timestep = args.value("max_dt", 0.0);
            sopts.digital_clock_hz = args.value("clk_hz", 0.0);
            sopts.timeout_seconds = args.value("timeout_s", 0.0);
            sopts.cancel_flag = nullptr;
            sopts.working_dir = effective_work_dir.string();
            sopts.on_log = [](const std::string& line) {
                if (line.rfind("[convergence]", 0) == 0) std::cout << line << "\n";
            };

            auto summary = mixsim::core::run_sweep(netlist_text,
                                                   {mixsim::core::parse_sweep_spec(sweep_spec)},
                                                   effective_sweep_dir, sopts);

            ordered_json runs_json = ordered_json::array();
            for (const auto& r : summary.runs) {
                ordered_json rj = ordered_json::object();
                rj["spec"] = r.spec;
                rj["value"] = r.value;
                rj["ok"] = r.ok;
                rj["out_path"] = r.out_path;
                rj["elapsed_seconds"] = r.elapsed_seconds;
                rj["analog_points"] = r.analog_points;
                rj["digital_events"] = r.digital_events;
                rj["plot"] = r.plot_name;
                rj["error_message"] = r.error_message;
                runs_json.push_back(std::move(rj));
            }

            std::string saved_csv;
            if (args.contains("out") && args.at("out").is_string() && !args.at("out").get<std::string>().empty()) {
                fs::path outp = resolve_target_path(ws, args.at("out").get<std::string>(), false);
                if (!dry_run) {
                    fs::create_directories(outp.parent_path());
                    std::ofstream csv(outp, std::ios::binary | std::ios::trunc);
                    csv << "spec,value,ok,out_path,elapsed_seconds,analog_points,digital_events,plot,error\n";
                    for (const auto& r : summary.runs) {
                        std::string err = r.error_message;
                        std::replace(err.begin(), err.end(), ',', ';');
                        csv << r.spec << "," << r.value << "," << (r.ok ? "1" : "0") << ","
                            << r.out_path << "," << r.elapsed_seconds << "," << r.analog_points << ","
                            << r.digital_events << "," << r.plot_name << "," << err << "\n";
                    }
                }
                saved_csv = ws ? ws->to_relative_posix(outp) : outp.generic_string();
            } else {
                saved_csv = effective_sweep_dir + "/sweep_summary.csv";
            }

            return make_envelope(command, summary.all_ok, {
                {"sweep", sweep_spec},
                {"runs", std::move(runs_json)},
                {"run_count", summary.runs.size()},
                {"all_ok", summary.all_ok},
                {"elapsed_seconds", summary.elapsed_seconds},
                {"sweep_dir", effective_sweep_dir},
                {"summary_csv", saved_csv},
            });
        }

        if (command == "waveform.list_signals") {
            auto ws = try_open_ws(args, workspace_dir);
            const fs::path fp = resolve_target_path(ws, args.value("file", args.value("path", "")), false);
            WaveformStore store;
            store.load_binary(fp.string());

            ordered_json analog = ordered_json::array();
            for (const auto& t : store.analog_traces()) {
                auto ait = store.aliases().find(t.name);
                analog.push_back({
                    {"name", t.name},
                    {"alias", ait != store.aliases().end() ? ait->second : ""},
                    {"is_scale", t.is_scale},
                    {"is_complex", t.is_complex},
                    {"count", t.size()},
                });
            }
            ordered_json digital = ordered_json::array();
            for (const auto& d : store.digital_tracks()) {
                auto ait = store.aliases().find(d.name);
                digital.push_back({
                    {"name", d.name},
                    {"alias", ait != store.aliases().end() ? ait->second : ""},
                    {"event_count", d.size()},
                });
            }
            ordered_json buses = ordered_json::object();
            for (const auto& [k, v] : store.buses()) buses[k] = v.bits_msb_first;
            return make_envelope(command, true, {
                {"plot_name", store.plot_name()},
                {"analog_pts", store.analog_point_count()},
                {"analog", std::move(analog)},
                {"digital", std::move(digital)},
                {"buses", std::move(buses)},
            });
        }

        if (command == "waveform.query") {
            auto ws = try_open_ws(args, workspace_dir);
            const fs::path fp = resolve_target_path(ws, args.value("file", args.value("path", "")), false);
            WaveformStore store;
            store.load_binary(fp.string());
            const auto* scale = store.scale_trace();
            std::optional<double> t_start = args.contains("t_start") ? std::optional<double>(args.at("t_start").get<double>()) : std::nullopt;
            std::optional<double> t_end = args.contains("t_end") ? std::optional<double>(args.at("t_end").get<double>()) : std::nullopt;
            const std::size_t max_points = static_cast<std::size_t>(std::max(1, args.value("max_points", 512)));

            std::vector<std::string> requested;
            if (args.contains("signals") && args.at("signals").is_array()) {
                for (const auto& s : args.at("signals")) requested.push_back(s.get<std::string>());
            } else {
                for (const auto& t : store.analog_traces()) {
                    if (!t.is_scale) requested.push_back(t.name);
                }
                for (const auto& d : store.digital_tracks()) requested.push_back(d.name);
            }

            ordered_json analog_out = ordered_json::object();
            ordered_json digital_out = ordered_json::object();
            double x0 = (scale && !scale->empty()) ? (t_start ? *t_start : scale->real[0]) : 0.0;
            double x1 = (scale && !scale->empty()) ? (t_end ? *t_end : scale->real.back()) : 0.0;

            for (const auto& name : requested) {
                if (const auto* at = store.find_analog(name); at && scale) {
                    ordered_json xs = ordered_json::array(), ys = ordered_json::array();
                    if (at->is_complex) {
                        auto [i0, i1] = slice_indices(*scale, t_start, t_end);
                        std::size_t step = (i1 - i0 > max_points) ? ((i1 - i0 + max_points - 1) / max_points) : 1;
                        ordered_json ph = ordered_json::array();
                        for (std::size_t i = i0; i < i1; i += step) {
                            xs.push_back(scale->real[i]);
                            ys.push_back(at->magnitude(i));
                            ph.push_back(at->phase_deg(i));
                        }
                        analog_out[name] = {{"x", std::move(xs)}, {"mag", std::move(ys)}, {"phase_deg", std::move(ph)}, {"is_complex", true}};
                    } else {
                        auto dec = mixsim::core::decimate_minmax(scale->real, at->real, x0, x1, max_points);
                        for (const auto& pt : dec) {
                            xs.push_back(pt.x);
                            ys.push_back(pt.y);
                        }
                        analog_out[name] = {{"x", std::move(xs)}, {"y", std::move(ys)}, {"is_complex", false}};
                    }
                } else if (const auto* dt = store.find_digital(name)) {
                    ordered_json evs = ordered_json::array();
                    auto state_char = [](LogicState s) {
                        switch (s) {
                            case LogicState::Low: return "0";
                            case LogicState::High: return "1";
                            case LogicState::Z: return "Z";
                            default: return "X";
                        }
                    };
                    if (t_start && dt->size() > 0) {
                        evs.push_back({{"t", *t_start}, {"state", state_char(dt->state_at(*t_start))}});
                    }
                    for (std::size_t i = 0; i < dt->size(); ++i) {
                        const double t = dt->events[i].time;
                        if (t_start && t <= *t_start) continue;
                        if (t_end && t > *t_end) break;
                        evs.push_back({{"t", t}, {"state", state_char(dt->events[i].state)}});
                        if (evs.size() >= max_points * 2) break;
                    }
                    digital_out[name] = std::move(evs);
                }
            }
            return make_envelope(command, true, {
                {"plot_name", store.plot_name()},
                {"analog", std::move(analog_out)},
                {"digital", std::move(digital_out)},
            });
        }

        if (command == "waveform.export_csv") {
            auto ws = try_open_ws(args, workspace_dir);
            const fs::path fp = resolve_target_path(ws, args.value("file", args.value("path", "")), false);
            WaveformStore store;
            store.load_binary(fp.string());
            const std::string out_arg = args.value("out", "");
            fs::path outp;
            if (!out_arg.empty()) {
                outp = resolve_target_path(ws, out_arg, false);
            } else {
                outp = fp;
                outp.replace_extension(".csv");
            }
            if (!dry_run) {
                fs::create_directories(outp.parent_path());
                store.save_csv(outp.string());
            }
            return make_envelope(command, true, {
                {"file", ws ? ws->to_relative_posix(fp) : fp.generic_string()},
                {"out", ws ? ws->to_relative_posix(outp) : outp.generic_string()},
                {"dry_run", dry_run},
            });
        }

        if (command == "waveform.measure") {
            auto ws = try_open_ws(args, workspace_dir);
            const fs::path fp = resolve_target_path(ws, args.value("file", args.value("path", "")), false);
            WaveformStore store;
            store.load_binary(fp.string());
            const auto* scale = store.scale_trace();
            std::optional<double> t_start = args.contains("t_start") ? std::optional<double>(args.at("t_start").get<double>()) : std::nullopt;
            std::optional<double> t_end = args.contains("t_end") ? std::optional<double>(args.at("t_end").get<double>()) : std::nullopt;

            if (args.contains("expression") && args.at("expression").is_string() && !args.at("expression").get<std::string>().empty()) {
                if (!scale) {
                    return make_envelope(command, false, {}, {},
                        ordered_json::array({make_error_obj("INVALID_SCHEMA", "Waveform has no scale vector for expression evaluation.")}));
                }
                auto [i0, i1] = slice_indices(*scale, t_start, t_end);
                auto xvec = extract_column(scale->real, i0, i1);
                auto lookup = [&](const std::string& nm) -> std::optional<std::vector<double>> {
                    const auto* tr = store.find_analog(nm);
                    if (!tr || tr->is_complex) return std::nullopt;
                    return extract_column(tr->real, i0, i1);
                };
                auto ev = mixsim::core::evaluate_expression(args.at("expression").get<std::string>(), xvec, lookup);
                if (ev.is_scalar) {
                    return make_envelope(command, true, {{"expression", args.at("expression")}, {"is_scalar", true}, {"value", ev.scalar}});
                }
                double mn = ev.samples.empty() ? 0.0 : *std::min_element(ev.samples.begin(), ev.samples.end());
                double mx = ev.samples.empty() ? 0.0 : *std::max_element(ev.samples.begin(), ev.samples.end());
                return make_envelope(command, true, {
                    {"expression", args.at("expression")},
                    {"is_scalar", false},
                    {"count", ev.samples.size()},
                    {"min", mn}, {"max", mx}, {"pp", mx - mn},
                    {"mean", mixsim::core::compute_avg(xvec, ev.samples)},
                    {"rms", mixsim::core::compute_rms(xvec, ev.samples)},
                });
            }

            const std::string sig = args.value("signal", "");
            if (sig.empty()) {
                return make_envelope(command, false, {}, {},
                    ordered_json::array({make_error_obj("INVALID_SCHEMA", "waveform.measure requires 'signal' or 'expression'.") }));
            }

            if (const auto* at = store.find_analog(sig); at && scale) {
                auto [i0, i1] = slice_indices(*scale, t_start, t_end);
                if (i1 <= i0) {
                    return make_envelope(command, false, {}, {},
                        ordered_json::array({make_error_obj("INVALID_SCHEMA", "Empty time window for signal: " + sig)}));
                }
                if (at->is_complex) {
                    double min_db = std::numeric_limits<double>::infinity();
                    double max_db = -std::numeric_limits<double>::infinity();
                    double dc_db = mixsim::core::compute_db20(at->magnitude(i0));
                    const double cutoff_target = dc_db - 3.0;
                    double cutoff_hz = 0.0;
                    double phase_at_cutoff = 0.0;
                    for (std::size_t i = i0; i < i1; ++i) {
                        double db = mixsim::core::compute_db20(at->magnitude(i));
                        min_db = std::min(min_db, db);
                        max_db = std::max(max_db, db);
                        if (cutoff_hz == 0.0 && i > i0) {
                            double prev_db = mixsim::core::compute_db20(at->magnitude(i - 1));
                            if (prev_db >= cutoff_target && db <= cutoff_target) {
                                double frac = (std::fabs(db - prev_db) > 1e-18) ? (cutoff_target - prev_db) / (db - prev_db) : 0.5;
                                cutoff_hz = scale->real[i - 1] + frac * (scale->real[i] - scale->real[i - 1]);
                                phase_at_cutoff = at->phase_deg(i - 1) + frac * (at->phase_deg(i) - at->phase_deg(i - 1));
                            }
                        }
                    }
                    return make_envelope(command, true, {
                        {"signal", sig}, {"domain", "ac"},
                        {"bode_dc_gain_db", dc_db},
                        {"bode_gain_db_min", min_db},
                        {"bode_gain_db_max", max_db},
                        {"bode_cutoff_3db_hz", cutoff_hz},
                        {"bode_phase_deg_at_cutoff", phase_at_cutoff},
                    });
                }

                auto xvec = extract_column(scale->real, i0, i1);
                auto yvec = extract_column(at->real, i0, i1);
                auto [mn_it, mx_it] = std::minmax_element(yvec.begin(), yvec.end());
                const double mn = *mn_it, mx = *mx_it, pp = mx - mn;
                const double thresh = args.contains("threshold") ? args.at("threshold").get<double>() : 0.5 * (mn + mx);
                auto rises = find_analog_crossings(xvec, yvec, thresh, true);
                auto falls = find_analog_crossings(xvec, yvec, thresh, false);
                double period_s = 0.0, freq_hz = 0.0, duty_pct = 0.0;
                if (rises.size() >= 2) {
                    period_s = (rises.back() - rises.front()) / static_cast<double>(rises.size() - 1);
                    if (period_s > 0.0) freq_hz = 1.0 / period_s;
                    if (!falls.empty()) {
                        auto f_it = std::upper_bound(falls.begin(), falls.end(), rises.front());
                        if (f_it != falls.end() && period_s > 0.0) {
                            duty_pct = 100.0 * (*f_it - rises.front()) / period_s;
                        }
                    }
                }
                ordered_json out = {
                    {"signal", sig}, {"domain", "analog"},
                    {"count", yvec.size()},
                    {"min", mn}, {"max", mx}, {"pp", pp},
                    {"mean", mixsim::core::compute_avg(xvec, yvec)},
                    {"avg", mixsim::core::compute_avg(xvec, yvec)},
                    {"rms", mixsim::core::compute_rms(xvec, yvec)},
                    {"freq_hz", freq_hz}, {"period_s", period_s}, {"duty_percent", duty_pct},
                };
                if (auto rt = avg_edge_time(xvec, yvec, mn + 0.1 * pp, mn + 0.9 * pp, true)) out["rise_time"] = *rt;
                if (auto ft = avg_edge_time(xvec, yvec, mn + 0.1 * pp, mn + 0.9 * pp, false)) out["fall_time"] = *ft;
                if (yvec.size() >= 8) {
                    auto spec = mixsim::core::compute_fft(xvec, yvec,
                        static_cast<std::size_t>(std::max(0, args.value("n_fft", 0))),
                        true, std::max(2, args.value("max_harmonic", 10)));
                    out["fundamental_hz"] = spec.fundamental_hz;
                    out["fundamental_mag"] = spec.fundamental_mag;
                    out["thd_percent"] = spec.thd_percent;
                    std::vector<std::size_t> order;
                    for (std::size_t k = 1; k + 1 < spec.magnitude.size(); ++k) order.push_back(k);
                    std::partial_sort(order.begin(), order.begin() + std::min<std::size_t>(5, order.size()), order.end(),
                                      [&](std::size_t a, std::size_t b) { return spec.magnitude[a] > spec.magnitude[b]; });
                    ordered_json peaks = ordered_json::array();
                    for (std::size_t idx = 0; idx < std::min<std::size_t>(5, order.size()); ++idx) {
                        std::size_t k = order[idx];
                        peaks.push_back({{"freq_hz", spec.freq_hz[k]}, {"magnitude", spec.magnitude[k]}});
                    }
                    out["fft_peaks"] = std::move(peaks);
                }
                if (args.contains("delay_to") && args.at("delay_to").is_string() && !rises.empty()) {
                    const std::string dname = args.at("delay_to").get<std::string>();
                    std::optional<double> t2;
                    if (const auto* at2 = store.find_analog(dname); at2 && !at2->is_complex) {
                        auto y2 = extract_column(at2->real, i0, i1);
                        auto [mn2, mx2] = std::minmax_element(y2.begin(), y2.end());
                        double th2 = args.contains("delay_threshold") ? args.at("delay_threshold").get<double>() : 0.5 * (*mn2 + *mx2);
                        auto r2 = find_analog_crossings(xvec, y2, th2, true);
                        auto it2 = std::lower_bound(r2.begin(), r2.end(), rises.front());
                        if (it2 != r2.end()) t2 = *it2;
                    } else if (const auto* dt2 = store.find_digital(dname)) {
                        t2 = first_digital_rising(*dt2, rises.front(), t_end);
                    }
                    if (t2) out["delay_s"] = *t2 - rises.front();
                }
                return make_envelope(command, true, std::move(out));
            }

            if (const auto* dt = store.find_digital(sig)) {
                std::vector<double> rises, falls;
                std::size_t ev_count = 0;
                for (std::size_t i = 0; i < dt->size(); ++i) {
                    const double t = dt->events[i].time;
                    if (t_start && t < *t_start) continue;
                    if (t_end && t > *t_end) break;
                    ++ev_count;
                    if (i > 0) {
                        if (dt->events[i - 1].state == LogicState::Low && dt->events[i].state == LogicState::High) rises.push_back(t);
                        if (dt->events[i - 1].state == LogicState::High && dt->events[i].state == LogicState::Low) falls.push_back(t);
                    }
                }
                double period_s = 0.0, freq_hz = 0.0, duty_pct = 0.0;
                if (rises.size() >= 2) {
                    period_s = (rises.back() - rises.front()) / static_cast<double>(rises.size() - 1);
                    if (period_s > 0.0) freq_hz = 1.0 / period_s;
                    if (!falls.empty()) {
                        auto f_it = std::upper_bound(falls.begin(), falls.end(), rises.front());
                        if (f_it != falls.end() && period_s > 0.0) duty_pct = 100.0 * (*f_it - rises.front()) / period_s;
                    }
                }
                ordered_json out = {
                    {"signal", sig}, {"domain", "digital"},
                    {"event_count", ev_count},
                    {"rise_count", rises.size()}, {"fall_count", falls.size()},
                    {"freq_hz", freq_hz}, {"period_s", period_s}, {"duty_percent", duty_pct},
                };
                if (args.contains("delay_to") && args.at("delay_to").is_string() && !rises.empty()) {
                    const std::string dname = args.at("delay_to").get<std::string>();
                    if (const auto* dt2 = store.find_digital(dname)) {
                        if (auto t2 = first_digital_rising(*dt2, rises.front(), t_end)) out["delay_s"] = *t2 - rises.front();
                    }
                }
                return make_envelope(command, true, std::move(out));
            }

            return make_envelope(command, false, {}, {},
                ordered_json::array({make_error_obj("INVALID_SCHEMA", "Signal not found in waveform: " + sig)}));
        }

        if (command == "diagnostics.explain_error") {
            const std::string code = args.value("code", "");
            const std::string combined = args.value("error", "") + "\n" + args.value("log", "");
            ordered_json targets = ordered_json::array();
            for (const auto& t : mixsim::sim::NgspiceDriver::extract_error_targets(combined)) targets.push_back(t);
            ordered_json matched_components = ordered_json::array();
            if (args.contains("schematic") && args.at("schematic").is_string() && !args.at("schematic").get<std::string>().empty()) {
                auto ws = try_open_ws(args, workspace_dir);
                auto doc = load_schematic_file(resolve_target_path(ws, args.at("schematic").get<std::string>(), true));
                auto raw_targets = mixsim::sim::NgspiceDriver::extract_error_targets(combined);
                std::set<std::string> seen;
                for (const auto& tok : raw_targets) {
                    const std::string low = to_lower_ascii(tok);
                    for (const auto& comp : doc.components) {
                        if (to_lower_ascii(comp.id) == low || (!comp.model_name.empty() && to_lower_ascii(comp.model_name) == low)) {
                            if (seen.insert(comp.id).second) matched_components.push_back(comp.id);
                        }
                    }
                }
            }
            const std::string spice_hint = mixsim::sim::NgspiceDriver::translate_error(combined);
            return make_envelope(command, true, {
                {"code", code},
                {"explanation", !code.empty() ? explain_code_suggestion(code) : spice_hint},
                {"spice_hint", spice_hint},
                {"targets", std::move(targets)},
                {"matched_components", std::move(matched_components)},
                {"is_convergence_error", mixsim::sim::NgspiceDriver::is_convergence_error(combined)},
            });
        }

        // ---- GUI Bridge ----
        if (command == "ui.get_state") {
            auto ws = open_ws(args, workspace_dir);
            const fs::path sf = ipc_state_path(ws);
            if (!fs::is_regular_file(sf)) {
                return make_envelope(command, true, {{"attached", false}, {"workspace", ws.root().generic_string()}});
            }
            ordered_json state;
            try {
                state = ordered_json::parse(read_file_text(sf));
                if (!state.is_object()) throw std::runtime_error("state.json root must be an object");
            } catch (const std::exception& ex) {
                return make_envelope(command, false, {}, {},
                    ordered_json::array({make_error_obj("INVALID_SCHEMA", std::string("Corrupt GUI state.json: ") + ex.what())}));
            }
            state["attached"] = true;
            return make_envelope(command, true, std::move(state));
        }

        if (command == "ui.open_view" || command == "ui.highlight_items" ||
            command == "ui.plot_signals" || command == "ui.zoom_time_range") {
            auto ws = open_ws(args, workspace_dir);
            ordered_json payload = args;
            payload["cmd"] = command;
            if (!dry_run) {
                if (!append_ipc_command(ws, payload, /*require_attached=*/false)) {
                    return make_envelope(command, false, {}, {},
                        ordered_json::array({make_error_obj("TOOL_ERROR", "Failed to enqueue GUI IPC command.")}));
                }
            }
            return make_envelope(command, true, {
                {"queued", !dry_run},
                {"attached", fs::exists(ipc_state_path(ws))},
                {"command", command},
            });
        }

        return make_envelope(command, false, {}, {},
            ordered_json::array({make_error_obj("UNKNOWN_COMMAND", "Unknown tool command: " + command,
                                                "Run 'mixsim-cli tools-list' to discover supported tools.") }));
    } catch (const std::exception& ex) {
        const std::string msg = ex.what();
        return make_envelope(command, false, {}, {},
            ordered_json::array({make_error_obj(classify_exception_code(msg), msg,
                                                explain_code_suggestion(classify_exception_code(msg)))}));
    }
}

int run_stdio_server(const std::string& default_workspace_dir) {
    std::string line;
    while (std::getline(std::cin, line)) {
        auto b = line.find_first_not_of(" \t\r\n");
        if (b == std::string::npos) continue;
        ordered_json resp;
        ordered_json req_id = nullptr;
        try {
            auto req = ordered_json::parse(line);
            if (req.contains("id")) req_id = req.at("id");
            const std::string cmd = req.value("method", req.value("name", req.value("command", "")));
            ordered_json params = ordered_json::object();
            if (req.contains("params") && req.at("params").is_object()) params = req.at("params");
            else if (req.contains("args") && req.at("args").is_object()) params = req.at("args");
            const std::string ws = req.value("workspace", default_workspace_dir);
            const bool dry = req.value("dry_run", false);
            auto env = dispatch_tool(cmd, params, ws, dry);
            if (req.contains("jsonrpc")) {
                resp = {{"jsonrpc", "2.0"}, {"id", req_id}, {"result", std::move(env)}};
            } else {
                resp = std::move(env);
                if (!req_id.is_null()) resp["id"] = req_id;
            }
        } catch (const std::exception& ex) {
            resp = {
                {"jsonrpc", "2.0"},
                {"id", req_id},
                {"result", make_envelope("parse", false, {}, {},
                    ordered_json::array({make_error_obj("INVALID_SCHEMA", ex.what())}))},
            };
        }
        std::cout << resp.dump() << "\n" << std::flush;
    }
    return 0;
}

} // namespace mixsim::cli
