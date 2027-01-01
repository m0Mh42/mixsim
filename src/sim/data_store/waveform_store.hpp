#pragma once

#include "sim/engine_interface.hpp"

#include <nlohmann/json.hpp>

#include <array>
#include <cmath>
#include <cstdint>
#include <deque>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <map>
#include <memory>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <utility>
#include <vector>

namespace mixsim::sim {

// Column-oriented chunked storage: O(1) append with zero large realloc copies
// and stable element pointers for streaming writers.
template <typename T, std::size_t ChunkSize = 4096>
class ChunkedColumn {
public:
    void push_back(const T& value) {
        if (size_ == chunks_.size() * ChunkSize) {
            chunks_.push_back(std::make_unique<std::array<T, ChunkSize>>());
        }
        (*chunks_.back())[size_ % ChunkSize] = value;
        ++size_;
    }

    [[nodiscard]] const T& operator[](std::size_t idx) const noexcept {
        return (*chunks_[idx / ChunkSize])[idx % ChunkSize];
    }

    [[nodiscard]] T& operator[](std::size_t idx) noexcept {
        return (*chunks_[idx / ChunkSize])[idx % ChunkSize];
    }

    [[nodiscard]] const T& back() const noexcept { return (*this)[size_ - 1]; }
    [[nodiscard]] std::size_t size() const noexcept { return size_; }
    [[nodiscard]] bool empty() const noexcept { return size_ == 0; }

    void clear() noexcept {
        chunks_.clear();
        size_ = 0;
    }

    [[nodiscard]] std::size_t chunk_count() const noexcept { return chunks_.size(); }
    [[nodiscard]] const T* chunk_data(std::size_t c) const noexcept { return chunks_[c]->data(); }
    [[nodiscard]] std::size_t chunk_used(std::size_t c) const noexcept {
        if (c + 1 < chunks_.size()) return ChunkSize;
        return size_ - c * ChunkSize;
    }

private:
    std::vector<std::unique_ptr<std::array<T, ChunkSize>>> chunks_;
    std::size_t size_ = 0;
};

struct AnalogTrace {
    std::string name;
    bool is_scale = false;
    bool is_complex = false;
    ChunkedColumn<double> real;
    ChunkedColumn<double> imag;

    [[nodiscard]] std::size_t size() const noexcept { return real.size(); }
    [[nodiscard]] bool empty() const noexcept { return real.empty(); }

    void append(double re, double im = 0.0) {
        real.push_back(re);
        if (is_complex) imag.push_back(im);
    }

    [[nodiscard]] double magnitude(std::size_t i) const noexcept {
        if (!is_complex) return std::fabs(real[i]);
        return std::hypot(real[i], imag[i]);
    }

    [[nodiscard]] double phase_deg(std::size_t i) const noexcept {
        if (!is_complex) return real[i] >= 0.0 ? 0.0 : 180.0;
        constexpr double kRadToDeg = 57.2957795130823208768;
        return std::atan2(imag[i], real[i]) * kRadToDeg;
    }
};

struct DigitalEvent {
    double time = 0.0;
    LogicState state = LogicState::X;
    std::array<uint8_t, 7> _pad{};
};
static_assert(sizeof(DigitalEvent) == 16, "MXSW v1 DigitalEvent must be 16 bytes");

struct DigitalTrack {
    std::string name;
    ChunkedColumn<DigitalEvent> events;

    [[nodiscard]] std::size_t size() const noexcept { return events.size(); }

    void append(double time, LogicState state) {
        if (!events.empty() && events.back().time == time && events.back().state == state) {
            return;
        }
        events.push_back({time, state});
    }

    [[nodiscard]] LogicState state_at(double time) const noexcept {
        if (events.empty() || time < events[0].time) return LogicState::X;
        std::size_t lo = 0, hi = events.size();
        while (lo + 1 < hi) {
            std::size_t mid = lo + (hi - lo) / 2;
            if (events[mid].time <= time) lo = mid;
            else hi = mid;
        }
        return events[lo].state;
    }
};

struct BusInfo {
    std::string name;
    std::vector<std::string> bits_msb_first;
};

class WaveformStore {
public:
    static constexpr std::array<char, 4> kMagic{'M', 'X', 'S', 'W'};
    static constexpr uint32_t kFormatVersion = 1;

    void clear() {
        analog_.clear();
        analog_index_.clear();
        digital_.clear();
        digital_index_.clear();
        aliases_.clear();
        alias_to_raw_.clear();
        buses_.clear();
        user_labels_.clear();
        analysis_mode_.clear();
        scale_index_ = kNoScale;
        plot_name_.clear();
    }

    void add_user_label(std::string label) {
        if (label.empty()) return;
        for (const auto& existing : user_labels_) {
            if (existing == label) return;
        }
        user_labels_.push_back(std::move(label));
    }
    [[nodiscard]] const std::vector<std::string>& user_labels() const noexcept { return user_labels_; }

    void set_analysis_mode(std::string mode) { analysis_mode_ = std::move(mode); }
    [[nodiscard]] const std::string& analysis_mode() const noexcept { return analysis_mode_; }

    void set_alias(const std::string& raw_name, const std::string& alias) {
        if (raw_name.empty() || alias.empty()) return;
        aliases_[raw_name] = alias;
        alias_to_raw_[alias] = raw_name;
    }

    [[nodiscard]] const std::map<std::string, std::string>& aliases() const noexcept { return aliases_; }

    void set_bus(const std::string& bus_name, std::vector<std::string> bits_msb_first) {
        if (bus_name.empty() || bits_msb_first.empty()) return;
        buses_[bus_name] = BusInfo{bus_name, std::move(bits_msb_first)};
    }

    [[nodiscard]] const std::map<std::string, BusInfo>& buses() const noexcept { return buses_; }

    [[nodiscard]] std::string resolve_alias(const std::string& name_or_alias) const {
        if (auto it = alias_to_raw_.find(name_or_alias); it != alias_to_raw_.end()) return it->second;
        return name_or_alias;
    }

    void set_plot_name(std::string name) { plot_name_ = std::move(name); }
    [[nodiscard]] const std::string& plot_name() const noexcept { return plot_name_; }

    AnalogTrace& ensure_analog(const std::string& name, bool is_scale = false, bool is_complex = false) {
        if (auto it = analog_index_.find(name); it != analog_index_.end()) {
            auto& t = analog_[it->second];
            if (is_complex && !t.is_complex) t.is_complex = true;
            if (is_scale) {
                t.is_scale = true;
                scale_index_ = it->second;
            }
            return t;
        }
        std::size_t idx = analog_.size();
        analog_.emplace_back();
        auto& t = analog_.back();
        t.name = name;
        t.is_scale = is_scale;
        t.is_complex = is_complex;
        analog_index_.emplace(name, idx);
        if (is_scale) scale_index_ = idx;
        return t;
    }

    DigitalTrack& ensure_digital(const std::string& name) {
        if (auto it = digital_index_.find(name); it != digital_index_.end()) {
            return digital_[it->second];
        }
        std::size_t idx = digital_.size();
        digital_.emplace_back();
        digital_.back().name = name;
        digital_index_.emplace(name, idx);
        return digital_.back();
    }

    void promote_analog_to_complex(std::size_t trace_idx) {
        auto& t = analog_[trace_idx];
        if (t.is_complex) return;
        t.is_complex = true;
        while (t.imag.size() < t.real.size()) {
            t.imag.push_back(0.0);
        }
    }

    void add_analog_sample(std::size_t trace_idx, double re, double im = 0.0) {
        analog_[trace_idx].append(re, im);
    }

    // Remove the first sample from every analog trace (cleans ngspice-45.2's uninitialized
    // leading v-sweep/i-sweep=0.0 point emitted before the first .dc sweep step).
    void drop_first_analog_sample() {
        for (auto& t : analog_) {
            if (t.empty()) continue;
            ChunkedColumn<double> new_re, new_im;
            for (std::size_t i = 1; i < t.real.size(); ++i) new_re.push_back(t.real[i]);
            t.real = std::move(new_re);
            if (t.is_complex) {
                for (std::size_t i = 1; i < t.imag.size(); ++i) new_im.push_back(t.imag[i]);
                t.imag = std::move(new_im);
            }
        }
    }

    void add_digital_event(std::size_t track_idx, double time, LogicState state) {
        digital_[track_idx].append(time, state);
    }

    [[nodiscard]] const std::deque<AnalogTrace>& analog_traces() const noexcept { return analog_; }
    [[nodiscard]] const std::deque<DigitalTrack>& digital_tracks() const noexcept { return digital_; }

    [[nodiscard]] const AnalogTrace* find_analog(const std::string& name) const noexcept {
        if (auto it = analog_index_.find(name); it != analog_index_.end()) {
            return &analog_[it->second];
        }
        const std::string resolved = resolve_alias(name);
        if (resolved != name) {
            if (auto it = analog_index_.find(resolved); it != analog_index_.end()) {
                return &analog_[it->second];
            }
        }
        // Accept both "v(node)" and bare "node" (ngspice reports bare node names in SendInitData).
        if (name.size() > 3 && (name[0] == 'v' || name[0] == 'V') && name[1] == '(' && name.back() == ')') {
            std::string bare = name.substr(2, name.size() - 3);
            if (auto it = analog_index_.find(bare); it != analog_index_.end()) {
                return &analog_[it->second];
            }
        }
        return nullptr;
    }

    [[nodiscard]] const DigitalTrack* find_digital(const std::string& name) const noexcept {
        if (auto it = digital_index_.find(name); it != digital_index_.end()) {
            return &digital_[it->second];
        }
        const std::string resolved = resolve_alias(name);
        if (resolved != name) {
            if (auto it = digital_index_.find(resolved); it != digital_index_.end()) {
                return &digital_[it->second];
            }
        }
        return nullptr;
    }

    [[nodiscard]] const AnalogTrace* scale_trace() const noexcept {
        if (scale_index_ == kNoScale || scale_index_ >= analog_.size()) return nullptr;
        return &analog_[scale_index_];
    }

    [[nodiscard]] std::size_t analog_point_count() const noexcept {
        return scale_trace() ? scale_trace()->size() : (analog_.empty() ? 0 : analog_[0].size());
    }

    [[nodiscard]] std::size_t digital_event_count() const noexcept {
        std::size_t total = 0;
        for (const auto& t : digital_) total += t.size();
        return total;
    }

    // Linear interpolation of a real analog trace against the scale vector.
    [[nodiscard]] double interpolate_real(const std::string& trace_name, double x) const {
        const auto* s = scale_trace();
        const auto* y = find_analog(trace_name);
        if (!s || !y || s->empty() || y->size() != s->size()) {
            throw std::runtime_error("Cannot interpolate missing or mismatched trace: " + trace_name);
        }
        const std::size_t n = s->size();
        if (x <= s->real[0]) return y->real[0];
        if (x >= s->real[n - 1]) return y->real[n - 1];
        std::size_t lo = 0, hi = n - 1;
        while (lo + 1 < hi) {
            std::size_t mid = lo + (hi - lo) / 2;
            if (s->real[mid] <= x) lo = mid;
            else hi = mid;
        }
        const double dx = s->real[hi] - s->real[lo];
        if (dx == 0.0) return y->real[lo];
        const double t = (x - s->real[lo]) / dx;
        return y->real[lo] + t * (y->real[hi] - y->real[lo]);
    }

    void save_binary(const std::string& path) const {
        std::ofstream out(path, std::ios::binary);
        if (!out) throw std::runtime_error("Failed to open waveform output: " + path);

        auto write_pod = [&](const auto& v) {
            out.write(reinterpret_cast<const char*>(&v), sizeof(v));
        };
        auto write_str = [&](const std::string& s) {
            uint32_t len = static_cast<uint32_t>(s.size());
            write_pod(len);
            if (len) out.write(s.data(), len);
        };

        out.write(kMagic.data(), kMagic.size());
        write_pod(kFormatVersion);
        write_str(plot_name_);

        uint32_t n_analog = static_cast<uint32_t>(analog_.size());
        uint32_t n_digital = static_cast<uint32_t>(digital_.size());
        write_pod(n_analog);
        write_pod(n_digital);

        for (const auto& t : analog_) {
            write_str(t.name);
            uint8_t flags = (t.is_scale ? 1u : 0u) | (t.is_complex ? 2u : 0u);
            write_pod(flags);
            uint64_t count = static_cast<uint64_t>(t.size());
            write_pod(count);
            for (std::size_t c = 0; c < t.real.chunk_count(); ++c) {
                out.write(reinterpret_cast<const char*>(t.real.chunk_data(c)),
                          static_cast<std::streamsize>(t.real.chunk_used(c) * sizeof(double)));
            }
            if (t.is_complex) {
                for (std::size_t c = 0; c < t.imag.chunk_count(); ++c) {
                    out.write(reinterpret_cast<const char*>(t.imag.chunk_data(c)),
                              static_cast<std::streamsize>(t.imag.chunk_used(c) * sizeof(double)));
                }
            }
        }

        for (const auto& t : digital_) {
            write_str(t.name);
            uint64_t count = static_cast<uint64_t>(t.size());
            write_pod(count);
            for (std::size_t c = 0; c < t.events.chunk_count(); ++c) {
                out.write(reinterpret_cast<const char*>(t.events.chunk_data(c)),
                          static_cast<std::streamsize>(t.events.chunk_used(c) * sizeof(DigitalEvent)));
            }
        }

        if (!out) throw std::runtime_error("Write error on waveform output: " + path);

        // Optional backward-compatible sidecar metadata for signal/bus aliases, labels, and mode.
        if (!aliases_.empty() || !buses_.empty() || !user_labels_.empty() || !analysis_mode_.empty()) {
            nlohmann::ordered_json meta;
            meta["version"] = 1;
            nlohmann::ordered_json ja = nlohmann::ordered_json::object();
            for (const auto& [k, v] : aliases_) ja[k] = v;
            meta["aliases"] = std::move(ja);
            nlohmann::ordered_json jb = nlohmann::ordered_json::object();
            for (const auto& [k, v] : buses_) jb[k] = v.bits_msb_first;
            meta["buses"] = std::move(jb);
            if (!user_labels_.empty()) meta["user_labels"] = user_labels_;
            if (!analysis_mode_.empty()) meta["analysis_mode"] = analysis_mode_;
            std::ofstream mout(path + ".meta.json", std::ios::binary | std::ios::trunc);
            if (mout) mout << meta.dump(2) << "\n";
        }
    }

    // Export analog traces as CSV: one row per scale sample, with every analog
    // trace linearly interpolated onto the scale timebase. Digital tracks are
    // appended as <name>_state columns holding the logic state at each sample.
    void save_csv(const std::string& path) const {
        const auto* s = scale_trace();
        if (!s || s->empty()) throw std::runtime_error("Cannot export CSV: no scale trace.");
        std::ofstream out(path);
        if (!out) throw std::runtime_error("Failed to open CSV output: " + path);
        out << std::scientific << std::setprecision(10);

        out << s->name;
        std::vector<const AnalogTrace*> traces;
        for (const auto& t : analog_) {
            if (&t == s) continue;
            traces.push_back(&t);
            out << "," << t.name;
        }
        for (const auto& t : digital_) out << "," << t.name << "_state";
        out << "\n";

        for (std::size_t i = 0; i < s->size(); ++i) {
            const double x = s->real[i];
            out << x;
            for (const auto* t : traces) out << "," << interpolate_real(t->name, x);
            for (const auto& t : digital_) out << "," << (int)t.state_at(x);
            out << "\n";
        }
    }

    void load_binary(const std::string& path) {
        std::ifstream in(path, std::ios::binary | std::ios::ate);
        if (!in) throw std::runtime_error("Failed to open waveform input: " + path);
        const std::streampos end_pos = in.tellg();
        if (end_pos < 0) throw std::runtime_error("Cannot determine waveform file size: " + path);
        const uint64_t file_size = static_cast<uint64_t>(end_pos);
        in.seekg(0, std::ios::beg);

        auto remaining = [&]() -> uint64_t {
            const std::streampos cur = in.tellg();
            if (cur < 0 || static_cast<uint64_t>(cur) > file_size) return 0;
            return file_size - static_cast<uint64_t>(cur);
        };
        auto read_pod = [&](auto& v) {
            if (remaining() < sizeof(v) || !in.read(reinterpret_cast<char*>(&v), sizeof(v))) {
                throw std::runtime_error("Truncated waveform file: " + path);
            }
        };
        auto read_str = [&]() {
            uint32_t len = 0;
            read_pod(len);
            if (len > remaining()) {
                throw std::runtime_error("Corrupt waveform string length: " + path);
            }
            std::string s(len, '\0');
            if (len && !in.read(s.data(), len)) {
                throw std::runtime_error("Truncated waveform string: " + path);
            }
            return s;
        };

        std::array<char, 4> magic{};
        read_pod(magic);
        if (magic != kMagic) throw std::runtime_error("Invalid waveform file magic: " + path);
        uint32_t version = 0;
        read_pod(version);
        if (version != kFormatVersion) {
            throw std::runtime_error("Unsupported waveform format version: " + std::to_string(version));
        }

        clear();
        plot_name_ = read_str();
        uint32_t n_analog = 0, n_digital = 0;
        read_pod(n_analog);
        read_pod(n_digital);
        // Each trace requires at least 4 (name len) + 1 (flags) + 8 (count) bytes.
        if (static_cast<uint64_t>(n_analog) > remaining() / 13 ||
            static_cast<uint64_t>(n_digital) > remaining() / 12) {
            throw std::runtime_error("Corrupt waveform trace count: " + path);
        }

        for (uint32_t i = 0; i < n_analog; ++i) {
            std::string name = read_str();
            uint8_t flags = 0;
            read_pod(flags);
            uint64_t count = 0;
            read_pod(count);
            const bool is_complex = (flags & 2u) != 0;
            const uint64_t bytes_per_sample = is_complex ? (2 * sizeof(double)) : sizeof(double);
            if (count > remaining() / bytes_per_sample) {
                throw std::runtime_error("Corrupt analog sample count: " + path);
            }
            auto& t = ensure_analog(name, (flags & 1u) != 0, is_complex);
            std::vector<double> tmp(static_cast<std::size_t>(count));
            if (count && !in.read(reinterpret_cast<char*>(tmp.data()),
                                  static_cast<std::streamsize>(count * sizeof(double)))) {
                throw std::runtime_error("Truncated analog real data: " + path);
            }
            for (double v : tmp) t.real.push_back(v);
            if (t.is_complex) {
                if (count && !in.read(reinterpret_cast<char*>(tmp.data()),
                                      static_cast<std::streamsize>(count * sizeof(double)))) {
                    throw std::runtime_error("Truncated analog imag data: " + path);
                }
                for (double v : tmp) t.imag.push_back(v);
            }
        }

        for (uint32_t i = 0; i < n_digital; ++i) {
            std::string name = read_str();
            uint64_t count = 0;
            read_pod(count);
            if (count > remaining() / sizeof(DigitalEvent)) {
                throw std::runtime_error("Corrupt digital event count: " + path);
            }
            auto& t = ensure_digital(name);
            for (uint64_t k = 0; k < count; ++k) {
                DigitalEvent ev{};
                read_pod(ev);
                t.events.push_back(ev);
            }
        }

        // Load optional sidecar alias/bus metadata when present.
        const std::string meta_path = path + ".meta.json";
        if (std::filesystem::is_regular_file(meta_path)) {
            std::ifstream min(meta_path, std::ios::binary);
            if (min) {
                try {
                    auto meta = nlohmann::ordered_json::parse(min);
                    if (meta.contains("aliases") && meta.at("aliases").is_object()) {
                        for (auto it = meta.at("aliases").begin(); it != meta.at("aliases").end(); ++it) {
                            set_alias(it.key(), it.value().get<std::string>());
                        }
                    }
                    if (meta.contains("buses") && meta.at("buses").is_object()) {
                        for (auto it = meta.at("buses").begin(); it != meta.at("buses").end(); ++it) {
                            set_bus(it.key(), it.value().get<std::vector<std::string>>());
                        }
                    }
                } catch (...) {
                    // Ignore malformed optional sidecar metadata so MXSW v1 data still loads.
                }
            }
        }
    }

    static LogicState parse_xspice_state(const char* s) noexcept {
        if (!s || !s[0]) return LogicState::X;
        if (s[0] == '0') return (s[1] == 'z' || s[1] == 'Z') ? LogicState::Z : LogicState::Low;
        if (s[0] == '1') return (s[1] == 'z' || s[1] == 'Z') ? LogicState::Z : LogicState::High;
        if (s[1] == 'z' || s[1] == 'Z') return LogicState::Z;
        return LogicState::X;
    }

private:
    static constexpr std::size_t kNoScale = static_cast<std::size_t>(-1);
    std::string plot_name_;
    std::string analysis_mode_;
    std::vector<std::string> user_labels_;
    std::deque<AnalogTrace> analog_;
    std::unordered_map<std::string, std::size_t> analog_index_;
    std::deque<DigitalTrack> digital_;
    std::unordered_map<std::string, std::size_t> digital_index_;
    std::map<std::string, std::string> aliases_;
    std::unordered_map<std::string, std::string> alias_to_raw_;
    std::map<std::string, BusInfo> buses_;
    std::size_t scale_index_ = kNoScale;
};

} // namespace mixsim::sim
