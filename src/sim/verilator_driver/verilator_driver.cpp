#include "core/model/symbol_definition.hpp"
#include "sim/verilator_driver/verilator_driver.hpp"

#include <algorithm>
#include <array>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <regex>
#include <sstream>
#include <stdexcept>

#ifdef _WIN32
#include <stdlib.h>
#endif

namespace mixsim::sim {

namespace {

namespace fs = std::filesystem;

void assert_safe_path_arg(const std::string& arg) {
    for (unsigned char c : arg) {
        if (c < 32 || c == '"' || c == '\'' || c == '`' || c == '$' || c == ';' ||
            c == '%' || c == '|' || c == '&' || c == '<' || c == '>' || c == '^') {
            throw std::runtime_error("PATH_TRAVERSAL: Unsafe character in command path: " + arg);
        }
    }
}

std::string find_on_path(const char* name) {
#ifdef _WIN32
    auto [rc, out] = detail::exec_capture(std::string("where ") + name);
#else
    auto [rc, out] = detail::exec_capture(std::string("command -v ") + name);
#endif
    if (rc != 0) return {};
    auto nl = out.find_first_of("\r\n");
    return (nl == std::string::npos) ? out : out.substr(0, nl);
}

std::string find_cxx_compiler() {
    if (auto p = find_on_path("g++"); !p.empty()) return p;
    if (auto p = find_on_path("clang++"); !p.empty()) return p;
    return {};
}

struct MkInfo {
    bool has_timing = false;
    std::vector<std::string> model_sources;
    std::vector<std::string> global_sources;
};

MkInfo parse_classes_mk(const std::string& mk_text) {
    MkInfo info;
    std::istringstream iss(mk_text);
    std::string line;
    enum class Section { None, Model, Global };
    Section sec = Section::None;

    while (std::getline(iss, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.find("VM_TIMING = 1") != std::string::npos) {
            info.has_timing = true;
            continue;
        }
        if (line.rfind("VM_CLASSES_FAST", 0) == 0 ||
            line.rfind("VM_CLASSES_SLOW", 0) == 0 ||
            line.rfind("VM_SUPPORT_FAST", 0) == 0 ||
            line.rfind("VM_SUPPORT_SLOW", 0) == 0) {
            sec = Section::Model;
            continue;
        }
        if (line.rfind("VM_GLOBAL_FAST", 0) == 0 ||
            line.rfind("VM_GLOBAL_SLOW", 0) == 0) {
            sec = Section::Global;
            continue;
        }
        auto first = line.find_first_not_of(" \t");
        if (first == std::string::npos || line[first] == '#') {
            sec = Section::None;
            continue;
        }
        if (line.find('=') != std::string::npos) {
            sec = Section::None;
            continue;
        }
        std::string item = line.substr(first);
        if (!item.empty() && item.back() == '\\') item.pop_back();
        auto last = item.find_last_not_of(" \t");
        if (last == std::string::npos) continue;
        item = item.substr(0, last + 1);
        if (sec == Section::Model) info.model_sources.push_back(item);
        else if (sec == Section::Global) info.global_sources.push_back(item);
    }
    return info;
}

std::string read_file(const fs::path& p) {
    std::ifstream in(p);
    if (!in) throw std::runtime_error("Cannot open file: " + p.string());
    std::ostringstream ss;
    ss << in.rdbuf();
    return ss.str();
}

std::string write_shim_source(const fs::path& obj_dir,
                              const std::vector<VerilogPort>& ports,
                              bool has_timing) {
    std::ostringstream out;
    out << R"(// Auto-generated per-instance ngspice d_cosim shim for Verilator.
#include "verilated.h"
#include "Vlng.h"

#include <cmath>
#include <cstdint>
#include <memory>
#include <type_traits>
#include <vector>

extern "C" {

typedef enum { ZERO = 0, ONE = 1, UNKNOWN = 2 } Digital_State_t;
typedef enum { STRONG = 0, RESISTIVE = 1, HI_IMPEDANCE = 2, UNDETERMINED = 3 } Digital_Strength_t;
typedef struct {
    Digital_State_t state;
    Digital_Strength_t strength;
} Digital_t;

typedef enum { Normal = 0, After_input = 1, Both = 2 } Cosim_method;

struct co_info {
    unsigned int in_count;
    unsigned int out_count;
    unsigned int inout_count;
    void (*cleanup)(struct co_info*);
    void (*step)(struct co_info*);
    void (*in_fn)(struct co_info*, unsigned int, Digital_t*);
    void (*out_fn)(struct co_info*, unsigned int, Digital_t*);
    void* handle;
    volatile double vtime;
    Cosim_method method;
    unsigned int lib_argc;
    unsigned int sim_argc;
    const char* const* const lib_argv;
    const char* const* const sim_argv;
    void* (*dlopen_fn)(const char*);
};

} // extern "C"

namespace {

struct ShimState {
    std::unique_ptr<VerilatedContext> ctx;
    std::unique_ptr<Vlng> top;
    std::vector<uint8_t> prev_out;
};

void accept_input(struct co_info* pinfo, unsigned int index, Digital_t* vp) {
    if (!pinfo || !pinfo->handle || !vp) return;
    auto* st = static_cast<ShimState*>(pinfo->handle);
    if (vp->state == UNKNOWN) return;
    const uint64_t val = (vp->state == ONE) ? 1ULL : 0ULL;
    auto* top = st->top.get();
    (void)top;
    (void)val;
    (void)index;
)";

    // Emit input handling (MSB-first matching ngspice d_cosim convention).
    for (const auto& p : ports) {
        const int bits = p.bit_count();
        if (bits > 64) {
            throw std::runtime_error("INVALID_SCHEMA: Verilog port '" + p.name + "' exceeds 64-bit d_cosim shim limit (" + std::to_string(bits) + " bits).");
        }
    }
    for (const auto& p : ports) {
        if (p.direction != VerilogPort::Direction::Input) continue;
        const int bits = p.bit_count();
        out << "    if (index < " << bits << "u) {\n";
        if (bits == 1 && p.msb == 0 && p.lsb == 0) {
            out << "        top->" << p.name << " = static_cast<std::decay_t<decltype(top->" << p.name << ")>>(val);\n";
        } else {
            const char* op = (p.msb >= p.lsb) ? "-" : "+";
            out << "        const uint64_t mask = 1ULL << (" << p.msb << " " << op << " static_cast<int>(index));\n"
                << "        if (val) top->" << p.name << " |= mask; else top->" << p.name << " &= ~mask;\n";
        }
        out << "        return;\n"
            << "    }\n"
            << "    index -= " << bits << "u;\n";
    }

    // Emit inout handling.
    std::size_t out_count = 0;
    std::size_t inout_count = 0;
    std::size_t in_count = 0;
    for (const auto& p : ports) {
        if (p.direction == VerilogPort::Direction::Input) in_count += p.bit_count();
        else if (p.direction == VerilogPort::Direction::Output) out_count += p.bit_count();
        else inout_count += p.bit_count();
    }

    out << "    unsigned int offset = " << out_count << "u;\n";
    for (const auto& p : ports) {
        if (p.direction != VerilogPort::Direction::Inout) continue;
        const int bits = p.bit_count();
        out << "    if (index < " << bits << "u) {\n";
        if (bits == 1 && p.msb == 0 && p.lsb == 0) {
            out << "        top->" << p.name << " = static_cast<std::decay_t<decltype(top->" << p.name << ")>>(val);\n";
        } else {
            const char* op = (p.msb >= p.lsb) ? "-" : "+";
            out << "        const uint64_t mask = 1ULL << (" << p.msb << " " << op << " static_cast<int>(index));\n"
                << "        if (val) top->" << p.name << " |= mask; else top->" << p.name << " &= ~mask;\n";
        }
        out << "        st->prev_out[offset + index] = static_cast<uint8_t>(val);\n"
            << "        return;\n"
            << "    }\n"
            << "    index -= " << bits << "u;\n"
            << "    offset += " << bits << "u;\n";
    }

    out << R"(}

void scan_outputs(struct co_info* pinfo, ShimState* st, bool& changed) {
    Digital_t oval{ZERO, STRONG};
    auto* top = st->top.get();
    unsigned int idx = 0;
    (void)top;
    (void)oval;
    (void)idx;
    (void)changed;
)";

    auto emit_scan = [&](VerilogPort::Direction dir) {
        for (const auto& p : ports) {
            if (p.direction != dir) continue;
            const bool desc = (p.msb >= p.lsb);
            out << "    for (int i = " << p.msb << "; "
                << (desc ? "i >= " : "i <= ") << p.lsb << "; "
                << (desc ? "--i" : "++i") << ") {\n"
                << "        const uint8_t bit = ((static_cast<uint64_t>(top->" << p.name
                << ") >> i) & 1ULL) ? 1u : 0u;\n"
                << "        if (bit != st->prev_out[idx]) {\n"
                << "            changed = true;\n"
                << "            st->prev_out[idx] = bit;\n"
                << "            oval.state = static_cast<Digital_State_t>(bit);\n"
                << "            if (pinfo->out_fn) pinfo->out_fn(pinfo, idx, &oval);\n"
                << "        }\n"
                << "        ++idx;\n"
                << "    }\n";
        }
    };
    emit_scan(VerilogPort::Direction::Output);
    emit_scan(VerilogPort::Direction::Inout);
    out << "}\n\n";

    if (has_timing) {
        out << R"(void step_model(struct co_info* pinfo) {
    if (!pinfo || !pinfo->handle) return;
    auto* st = static_cast<ShimState*>(pinfo->handle);
    VerilatedContext* ctx = st->ctx.get();
    Vlng* top = st->top.get();
    const double tick = std::pow(10.0, ctx->timeprecision());
    const uint64_t target = static_cast<uint64_t>(pinfo->vtime / tick);
    bool stop = false;
    uint64_t next = target;
    do {
        next = top->eventsPending() ? top->nextTimeSlot() : target;
        if (next >= target) {
            stop = true;
            next = target;
        }
        ctx->time(next);
        top->eval();
        bool changed = false;
        scan_outputs(pinfo, st, changed);
        if (changed) stop = true;
    } while (!stop);
    if (next < target) {
        pinfo->vtime = static_cast<double>(next) * tick;
    }
}
)";
    } else {
        out << R"(void step_model(struct co_info* pinfo) {
    if (!pinfo || !pinfo->handle) return;
    auto* st = static_cast<ShimState*>(pinfo->handle);
    st->top->eval();
    bool changed = false;
    scan_outputs(pinfo, st, changed);
}
)";
    }

    out << R"(
void cleanup_model(struct co_info* pinfo) {
    if (!pinfo || !pinfo->handle) return;
    auto* st = static_cast<ShimState*>(pinfo->handle);
    delete st;
    pinfo->handle = nullptr;
}

} // namespace

double sc_time_stamp() { return 0.0; }

extern "C" void Cosim_setup(struct co_info* pinfo) {
    if (!pinfo) return;
    auto* st = new ShimState();
    st->ctx = std::make_unique<VerilatedContext>();
    st->ctx->debug(0);
    st->top = std::make_unique<Vlng>(st->ctx.get());
    st->prev_out.assign()"
        << (out_count + inout_count) << R"(u, 0xFFu);

    pinfo->handle = st;
    pinfo->cleanup = &cleanup_model;
    pinfo->step = &step_model;
    pinfo->in_fn = &accept_input;
    pinfo->in_count = )"
        << in_count << R"(u;
    pinfo->out_count = )"
        << out_count << R"(u;
    pinfo->inout_count = )"
        << inout_count << R"(u;
    pinfo->method = )"
        << (has_timing ? "Both" : "After_input") << R"(;
}
)";

    fs::path shim_path = obj_dir / "cosim_shim.cpp";
    std::ofstream f(shim_path);
    if (!f) throw std::runtime_error("Cannot write shim source: " + shim_path.string());
    f << out.str();
    return shim_path.string();
}

} // namespace

namespace detail {

std::string quote_arg(const std::string& arg) {
    assert_safe_path_arg(arg);
#ifdef _WIN32
    return "\"" + arg + "\"";
#else
    std::string escaped;
    escaped.reserve(arg.size() + 2);
    escaped.push_back('"');
    for (char c : arg) {
        if (c == '\\') escaped.push_back('\\');
        escaped.push_back(c);
    }
    escaped.push_back('"');
    return escaped;
#endif
}

std::pair<int, std::string> exec_capture(const std::string& cmd) {
    std::string full = cmd + " 2>&1";
#ifdef _WIN32
    // cmd.exe strips outer quotes when a command starts and ends with quotes.
    std::string shell_cmd = "\"" + full + "\"";
    FILE* pipe = _popen(shell_cmd.c_str(), "r");
#else
    FILE* pipe = popen(full.c_str(), "r");
#endif
    if (!pipe) return {-1, "Failed to spawn process: " + cmd};
    std::string out;
    std::array<char, 4096> buf{};
    while (std::fgets(buf.data(), static_cast<int>(buf.size()), pipe)) {
        out += buf.data();
    }
#ifdef _WIN32
    int rc = _pclose(pipe);
#else
    int rc = pclose(pipe);
#endif
    return {rc, out};
}

std::string find_verilator_exe() {
#ifdef _WIN32
    if (auto p = find_on_path("verilator_bin"); !p.empty()) return p;
    if (auto p = find_on_path("verilator_bin.exe"); !p.empty()) return p;
#endif
    if (auto p = find_on_path("verilator"); !p.empty()) return p;
    return {};
}

std::string find_verilator_root(const std::string& verilator_exe) {
    if (const char* env = std::getenv("VERILATOR_ROOT"); env && *env && fs::exists(env)) {
        return env;
    }
    if (!verilator_exe.empty()) {
        fs::path p(verilator_exe);
        auto cand = p.parent_path().parent_path() / "share" / "verilator";
        if (fs::exists(cand / "include" / "verilated.cpp")) return cand.string();
    }
#ifndef _WIN32
    for (const char* cand : {"/usr/share/verilator", "/usr/local/share/verilator"}) {
        if (fs::exists(fs::path(cand) / "include" / "verilated.cpp")) return cand;
    }
#endif
    return {};
}

} // namespace detail

bool VerilatorDriver::is_available() {
    return !detail::find_verilator_exe().empty() && !find_cxx_compiler().empty();
}

std::vector<VerilogPort> VerilatorDriver::parse_ports(const std::string& header_text) {
    // Matches e.g. VL_IN8(&clk,0,0);  VL_OUT16(&bus,15,0);  VL_INOUT(&io,3,0);
    static const std::regex kPortRe(
        R"(\bVL_(INOUT|IN|OUT)(\d*)\s*\(\s*&\s*([A-Za-z_][A-Za-z0-9_]*)\s*,\s*(\d+)\s*,\s*(\d+)\s*\))");
    std::vector<VerilogPort> ports;
    auto begin = std::sregex_iterator(header_text.begin(), header_text.end(), kPortRe);
    auto end = std::sregex_iterator();
    for (auto it = begin; it != end; ++it) {
        VerilogPort p;
        const std::string dir = (*it)[1].str();
        if (dir == "IN") p.direction = VerilogPort::Direction::Input;
        else if (dir == "OUT") p.direction = VerilogPort::Direction::Output;
        else p.direction = VerilogPort::Direction::Inout;

        const std::string w = (*it)[2].str();
        p.width_bits = w.empty() ? 32 : std::stoi(w);
        p.name = (*it)[3].str();
        p.msb = std::stoi((*it)[4].str());
        p.lsb = std::stoi((*it)[5].str());
        ports.push_back(std::move(p));
    }
    return ports;
}

std::string VerilatorDriver::bind_d_cosim_path(const std::string& netlist_text,
                                               const CompiledVerilogModule& mod) {
    std::string result = netlist_text;
    const std::string replacement = "simulation=\"" + mod.d_cosim_path + "\"";
    auto replace_all = [&](const std::string& needle) {
        std::size_t pos = 0;
        while ((pos = result.find(needle, pos)) != std::string::npos) {
            result.replace(pos, needle.size(), replacement);
            pos += replacement.size();
        }
    };
    replace_all("simulation=\"__VERILOG__\"");
    replace_all("simulation=\"./" + mod.module_name + "\"");
    replace_all("simulation=\"" + mod.module_name + "\"");
    return result;
}

CompiledVerilogModule VerilatorDriver::compile(const std::string& verilog_path,
                                               const VerilatorCompileOptions& opts) const {
    if (!fs::exists(verilog_path)) {
        throw std::runtime_error("Verilog source not found: " + verilog_path);
    }
    const std::string verilator_exe = detail::find_verilator_exe();
    if (verilator_exe.empty()) {
        throw std::runtime_error("verilator executable not found on PATH.");
    }
    const std::string vroot = detail::find_verilator_root(verilator_exe);
    if (vroot.empty()) {
        throw std::runtime_error("VERILATOR_ROOT could not be located.");
    }
    const std::string cxx = find_cxx_compiler();
    if (cxx.empty()) {
        throw std::runtime_error("C++ compiler (g++/clang++) not found on PATH.");
    }

#ifdef _WIN32
    _putenv_s("VERILATOR_ROOT", vroot.c_str());
#else
    setenv("VERILATOR_ROOT", vroot.c_str(), 1);
#endif

    const fs::path src_path = fs::absolute(verilog_path);
    const std::string mod_name = opts.module_name.empty() ? src_path.stem().string() : opts.module_name;
    if (!mixsim::core::is_safe_identifier(mod_name)) {
        throw std::runtime_error("INVALID_SCHEMA: Unsafe Verilog module name identifier: " + mod_name);
    }
    const fs::path out_dir = opts.out_dir.empty()
        ? (fs::temp_directory_path() / ("mixsim_vl_" + mod_name))
        : fs::absolute(opts.out_dir);
    fs::create_directories(out_dir);

    // 1. Run Verilator to translate Verilog -> C++ (no make/perl required).
    std::ostringstream vcmd;
    vcmd << detail::quote_arg(verilator_exe)
         << " --cc -Mdir " << detail::quote_arg(out_dir.string())
         << " --prefix Vlng";
    if (opts.enable_timing) vcmd << " --timing";
    else vcmd << " --no-timing";
    for (const auto& inc : opts.include_dirs) {
        vcmd << " -I" << detail::quote_arg(inc);
    }
    vcmd << " " << detail::quote_arg(src_path.string());
    for (const auto& extra : opts.extra_verilog_files) {
        vcmd << " " << detail::quote_arg(fs::absolute(extra).string());
    }

    auto [vrc, vout] = detail::exec_capture(vcmd.str());
    if (vrc != 0) {
        throw std::runtime_error("Verilator failed:\n" + vcmd.str() + "\n" + vout);
    }

    // 2. Parse ports and generated source list.
    const std::string header_text = read_file(out_dir / "Vlng.h");
    const std::vector<VerilogPort> ports = parse_ports(header_text);
    for (const auto& p : ports) {
        if (!mixsim::core::is_safe_identifier(p.name)) {
            throw std::runtime_error("INVALID_SCHEMA: Unsafe Verilog port name: " + p.name);
        }
    }
    const MkInfo mk = parse_classes_mk(read_file(out_dir / "Vlng_classes.mk"));

    // 3. Generate safe per-instance d_cosim shim.
    const std::string shim_cpp = write_shim_source(out_dir, ports, mk.has_timing);

    // 4. Compile shared library directly with g++ / clang++.
#ifdef _WIN32
    const fs::path lib_path = out_dir / (mod_name + ".dll");
#else
    const fs::path lib_path = out_dir / (mod_name + ".so");
#endif
    const fs::path v_inc = fs::path(vroot) / "include";
    const fs::path v_vltstd = v_inc / "vltstd";

    std::ostringstream ccmd;
    ccmd << detail::quote_arg(cxx) << " -std=c++20 -O2 -shared";
#ifndef _WIN32
    ccmd << " -fPIC";
#endif
    if (mk.has_timing) ccmd << " -fcoroutines";
    ccmd << " -I" << detail::quote_arg(out_dir.string())
         << " -I" << detail::quote_arg(v_inc.string())
         << " -I" << detail::quote_arg(v_vltstd.string())
         << " " << detail::quote_arg(shim_cpp);

    for (const auto& name : mk.model_sources) {
        ccmd << " " << detail::quote_arg((out_dir / (name + ".cpp")).string());
    }
    for (const auto& name : mk.global_sources) {
        ccmd << " " << detail::quote_arg((v_inc / (name + ".cpp")).string());
    }
    ccmd << " -o " << detail::quote_arg(lib_path.string());
#ifndef _WIN32
    ccmd << " -pthread";
#endif

    auto [crc, cout] = detail::exec_capture(ccmd.str());
    if (crc != 0) {
        throw std::runtime_error("Verilator C++ build failed:\n" + ccmd.str() + "\n" + cout);
    }

    CompiledVerilogModule result;
    result.module_name = mod_name;
    result.library_path = lib_path.generic_string();
    // Forward slashes avoid SPICE escaping issues; d_cosim accepts full path with extension.
    result.d_cosim_path = lib_path.generic_string();
    result.obj_dir = out_dir.generic_string();
    result.has_timing = mk.has_timing;
    result.build_log = vout + cout;
    for (const auto& p : ports) {
        if (p.direction == VerilogPort::Direction::Input) result.inputs.push_back(p);
        else if (p.direction == VerilogPort::Direction::Output) result.outputs.push_back(p);
        else result.inouts.push_back(p);
    }
    return result;
}

} // namespace mixsim::sim
