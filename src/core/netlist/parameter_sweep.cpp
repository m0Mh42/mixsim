#include "core/netlist/parameter_sweep.hpp"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <stdexcept>

namespace mixsim::core {

namespace fs = std::filesystem;
using mixsim::sim::NgspiceDriver;
using mixsim::sim::SimOptions;
using mixsim::sim::WaveformStore;

static std::string trim(const std::string& s) {
    const auto a = s.find_first_not_of(" \t\r\n");
    if (a == std::string::npos) return {};
    const auto b = s.find_last_not_of(" \t\r\n");
    return s.substr(a, b - a + 1);
}

static std::string to_lower(std::string s) {
    std::transform(s.begin(), s.end(), s.begin(),
                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    return s;
}

// Format a double compactly, trimming trailing zeros but keeping at least one
// decimal digit so SPICE parses it as a float.
static std::string fmt_value(double v) {
    std::ostringstream os;
    os.imbue(std::locale::classic());
    os.precision(12);
    os << std::scientific << v;
    std::string s = os.str();
    // Normalize exponent: "1.23456789012e+03" -> "1.23456789012e3"
    auto e = s.find('e');
    if (e != std::string::npos) {
        std::string exp = s.substr(e + 1);
        bool neg = false;
        std::size_t ei = 0;
        if (!exp.empty() && (exp[0] == '+' || exp[0] == '-')) {
            neg = (exp[0] == '-');
            ei = 1;
        }
        while (ei < exp.size() && exp[ei] == '0') ++ei;
        if (ei == exp.size()) ei = exp.size() - 1;
        if (ei > 0) exp = exp.substr(ei);
        if (neg) exp = "-" + exp;
        s = s.substr(0, e + 1) + exp;
    }
    return s;
}

SweepSpec parse_sweep_spec(const std::string& text) {
    const auto eq = text.find('=');
    if (eq == std::string::npos || eq == 0 || eq + 1 >= text.size()) {
        throw std::runtime_error("INVALID_SCHEMA: sweep spec must be 'name=start:stop:step' or 'name=v1,v2,v3': " + text);
    }
    SweepSpec spec;
    spec.name = trim(text.substr(0, eq));
    if (spec.name.empty()) {
        throw std::runtime_error("INVALID_SCHEMA: sweep spec has empty parameter name: " + text);
    }
    const std::string rhs = trim(text.substr(eq + 1));

    // Explicit list: comma separated.
    if (rhs.find(',') != std::string::npos) {
        std::istringstream iss(rhs);
        std::string token;
        while (std::getline(iss, token, ',')) {
            token = trim(token);
            if (token.empty()) continue;
            try {
                spec.values.push_back(std::stod(token));
            } catch (...) {
                throw std::runtime_error("INVALID_SCHEMA: invalid sweep value '" + token + "' in: " + text);
            }
        }
        if (spec.values.empty()) {
            throw std::runtime_error("INVALID_SCHEMA: sweep spec has no values: " + text);
        }
        return spec;
    }

    // Range: start:stop[:step]
    std::vector<std::string> parts;
    {
        std::istringstream iss(rhs);
        std::string token;
        while (std::getline(iss, token, ':')) parts.push_back(trim(token));
    }
    if (parts.size() < 2 || parts.size() > 3) {
        throw std::runtime_error("INVALID_SCHEMA: sweep range must be 'start:stop[:step]': " + text);
    }
    try {
        spec.start = std::stod(parts[0]);
        spec.stop = std::stod(parts[1]);
        if (parts.size() == 3) spec.step = std::stod(parts[2]);
    } catch (...) {
        throw std::runtime_error("INVALID_SCHEMA: invalid sweep range numbers in: " + text);
    }
    if (spec.stop <= spec.start) {
        throw std::runtime_error("INVALID_SCHEMA: sweep stop must be > start: " + text);
    }
    spec.is_range = true;
    if (spec.step <= 0.0) spec.step = (spec.stop - spec.start) / 10.0;
    return spec;
}

static bool is_param_line(const std::string& line, const std::string& name) {
    std::istringstream iss(line);
    std::string first;
    iss >> first;
    if (to_lower(first) != ".param") return false;
    std::string tok;
    while (iss >> tok) {
        const auto eq = tok.find('=');
        const std::string key = (eq == std::string::npos) ? tok : tok.substr(0, eq);
        if (to_lower(trim(key)) == to_lower(name)) return true;
    }
    return false;
}

static std::string replace_param_value(const std::string& line, const std::string& name,
                                       double value) {
    std::ostringstream out;
    std::istringstream iss(line);
    std::string first;
    iss >> first;
    out << first << " ";
    bool found = false;
    std::string tok;
    while (iss >> tok) {
        const auto eq = tok.find('=');
        const std::string key = (eq == std::string::npos) ? tok : tok.substr(0, eq);
        if (to_lower(trim(key)) == to_lower(name) && !found) {
            out << key << "=" << fmt_value(value);
            found = true;
        } else {
            out << tok;
        }
        out << " ";
    }
    if (!found) {
        out << name << "=" << fmt_value(value) << " ";
    }
    std::string result = out.str();
    while (!result.empty() && result.back() == ' ') result.pop_back();
    return result;
}

std::string substitute_param(const std::string& netlist_text, const std::string& name,
                             double value) {
    // split_lines is private to ngspice_driver; re-implement here.
    struct Lines {
        static std::vector<std::string> split(const std::string& text) {
            std::vector<std::string> out;
            std::istringstream iss(text);
            std::string line;
            while (std::getline(iss, line)) {
                if (!line.empty() && line.back() == '\r') line.pop_back();
                out.push_back(line);
            }
            return out;
        }
    };
    auto lines = Lines::split(netlist_text);

    bool replaced = false;
    for (auto& l : lines) {
        const std::string t = trim(l);
        if (t.empty() || t[0] == '*') continue;
        if (is_param_line(t, name)) {
            l = replace_param_value(l, name, value);
            replaced = true;
            break;
        }
    }

    if (!replaced) {
        // Insert .param before .end.
        std::ptrdiff_t insert_at = -1;
        for (std::ptrdiff_t i = (std::ptrdiff_t)lines.size() - 1; i >= 0; --i) {
            const std::string t = trim(lines[i]);
            if (t.empty()) continue;
            if (to_lower(t) == ".end" || to_lower(t).rfind(".end ", 0) == 0 ||
                to_lower(t).rfind(".end\t", 0) == 0) {
                insert_at = i;
                break;
            }
        }
        if (insert_at < 0) {
            throw std::runtime_error("INVALID_SCHEMA: netlist has no .end card for param substitution: " + name);
        }
        lines.insert(lines.begin() + insert_at, ".param " + name + "=" + fmt_value(value));
    }

    std::ostringstream os;
    for (std::size_t i = 0; i < lines.size(); ++i) {
        os << lines[i];
        if (i + 1 < lines.size() || !netlist_text.empty() && netlist_text.back() == '\n') os << "\n";
    }
    return os.str();
}

static std::string spec_key(const SweepSpec& s, double v) {
    std::ostringstream os;
    os.imbue(std::locale::classic());
    os.precision(6);
    os << std::scientific << v;
    return s.name + "=" + os.str();
}

static bool append_csv(std::ofstream& csv, bool& header_written,
                       const SweepRunResult& r, const WaveformStore& store) {
    if (!header_written) {
        csv << "spec,value,ok,out_path,elapsed_seconds,analog_points,digital_events,plot,error\n";
        header_written = true;
    }
    csv << r.spec << "," << r.value << "," << (r.ok ? "1" : "0") << ","
        << r.out_path << "," << r.elapsed_seconds << "," << r.analog_points << ","
        << r.digital_events << "," << r.plot_name << ",";
    std::string err = r.error_message;
    std::replace(err.begin(), err.end(), ',', ';');
    csv << err << "\n";
    return true;
}

SweepSummary run_sweep(const std::string& netlist_text, const std::vector<SweepSpec>& specs,
                       const std::string& out_dir, const SimOptions& opts) {
    SweepSummary summary;
    summary.specs = specs;

    std::error_code ec;
    fs::create_directories(out_dir, ec);

    // Build the combination grid: product of all spec values.
    std::vector<std::vector<double>> grids;
    for (const auto& s : specs) grids.push_back(s.values.empty()
        ? std::vector<double>{s.start}  // placeholder; filled below
        : s.values);
    // Fill range grids properly.
    for (std::size_t i = 0; i < specs.size(); ++i) {
        if (specs[i].is_range && specs[i].values.empty()) {
            std::vector<double>& g = grids[i];
            g.clear();
            for (double v = specs[i].start; v < specs[i].stop - 1e-12; v += specs[i].step) {
                g.push_back(v);
            }
            if (g.empty()) g.push_back(specs[i].start);
        }
    }

    std::size_t total = 1;
    for (const auto& g : grids) total *= std::max<std::size_t>(1, g.size());

    std::vector<std::size_t> idx(specs.size(), 0);
    std::ofstream csv;
    bool header_written = false;
    const fs::path csv_path = fs::path(out_dir) / "sweep_summary.csv";
    csv.open(csv_path, std::ios::binary | std::ios::trunc);

    auto current_combo = [&]() -> std::vector<std::pair<std::string, double>> {
        std::vector<std::pair<std::string, double>> combo;
        for (std::size_t i = 0; i < specs.size(); ++i) {
            combo.emplace_back(specs[i].name, grids[i][idx[i]]);
        }
        return combo;
    };

    double total_elapsed = 0.0;
    bool all_ok = true;

    for (std::size_t run = 0; run < total; ++run) {
        auto combo = current_combo();
        std::string text = netlist_text;
        for (const auto& [name, value] : combo) {
            text = substitute_param(text, name, value);
        }

        // Build output path name from all combo values.
        std::ostringstream tag_os;
        for (std::size_t i = 0; i < combo.size(); ++i) {
            if (i) tag_os << "__";
            tag_os << combo[i].first << "=" << fmt_value(combo[i].second);
        }
        const std::string tag = tag_os.str();
        const fs::path out_path = fs::path(out_dir) / (tag + ".bin");

        SweepRunResult r;
        r.spec = tag;
        r.value = combo.back().second;  // primary value (last spec)
        r.out_path = out_path.string();

        NgspiceDriver drv;
        WaveformStore store;
        SimOptions o = opts;
        o.working_dir = out_dir;  // run each combo in the sweep output dir
        auto t0 = std::chrono::steady_clock::now();
        auto res = drv.run_netlist_text(text, store, o);
        double elapsed = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
        total_elapsed += elapsed;

        r.ok = res.ok;
        r.elapsed_seconds = elapsed;
        r.error_message = res.error_message;
        r.plot_name = res.plot_name;
        r.analog_points = res.analog_points;
        r.digital_events = res.digital_events;

        if (res.ok) {
            fs::create_directories(out_path.parent_path(), ec);
            store.save_binary(out_path.string());
        } else {
            all_ok = false;
        }

        summary.runs.push_back(std::move(r));
        append_csv(csv, header_written, summary.runs.back(), store);

        // Advance index (odometer).
        for (std::size_t i = specs.size(); i-- > 0;) {
            ++idx[i];
            if (idx[i] < grids[i].size()) break;
            idx[i] = 0;
        }
    }

    if (csv) csv.close();
    summary.all_ok = all_ok;
    summary.elapsed_seconds = total_elapsed;
    return summary;
}

} // namespace mixsim::core
