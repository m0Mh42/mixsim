# MixSim

Mixed-signal (analog/digital) circuit simulator that wraps **ngspice** (`libngspice` + XSPICE `d_cosim`) and **Verilator** behind a C++20 simulation core/CLI and a PyQt6 schematic editor and waveform analyzer.

## Architecture

- **`src/core/` (`mixsim_core`)** — Pure C++20 schematic model (`SchematicDocument`), union-find connectivity extraction, SPICE netlist compiler with automatic A2D/D2A bridge injection, and waveform math (FFT, THD, RMS, interpolation). Zero GUI dependencies.
- **`src/sim/` (`mixsim_sim`)** — Simulation engine wrappers around `libngspice` (with convergence fallback presets) and `Verilator` (compiling Verilog/SystemVerilog modules into `d_cosim` shared libraries), plus chunked binary waveform storage (`WaveformStore`).
- **`src/cli/` (`mixsim-cli`)** — Headless CLI for compiling schematics, compiling Verilog modules, running co-simulation, and writing binary waveform files (`.bin` / `.mxsw`).
- **`gui/`** — PyQt6 desktop tools:
  - `schematic_editor.py` — Schematic capture (`QGraphicsView`), grid snapping, Manhattan orthogonal wiring, undo/redo (`QUndoStack`), property inspector, symbol library, `F7` simulate workflow, and inline error highlighting.
  - `waveform_viewer.py` — OpenGL-accelerated waveform analyzer with min-max decimation, synchronized analog and digital (`0/1/X/Z` and bus) tracks, dual measurement cursors, FFT/THD/math expressions, and AC Bode plots.
  - `app.py` — Minimal launcher window for quick netlist/Verilog runs and opening the editor or analyzer.
- **`examples/`** — Sample SPICE netlist (`rc_clk.cir`) and Verilog module (`clk_div.v`).
- **`packaging/`** — Windows (`build_windows.ps1`, `mixsim.iss`) and Linux (`build_linux.sh`, `org.mixsim.MixSim.yml`) packaging scripts.
- **`docs/`** — Project proposal and phased development roadmap.

## Prerequisites

- **CMake** >= 3.20 and a **C++20** compiler (GCC/MinGW-w64 or Clang)
- **libngspice** (development headers including `ngspice/sharedspice.h`, library, and XSPICE scripts/codemodels)
- **Verilator** (required for Verilog co-simulation)
- **Python 3** with `PyQt6` and `numpy` (for the GUI and Python checks)
- Internet access during initial CMake configure to fetch `Catch2` v3.7.1 and `nlohmann/json` v3.11.3

## Build

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
# Optional if libngspice is in a custom prefix:
# cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DNGSPICE_ROOT=/path/to/prefix
cmake --build build
```

## Run Tests

C++ unit and integration tests via CTest:

```bash
ctest --test-dir build --output-on-failure
```

Python GUI/pipeline checks:

```bash
pip install -r requirements.txt
python tests/test_waveform_viewer.py
python tests/test_schematic_editor.py
```

## Usage

### Headless CLI

```bash
# Run a SPICE netlist
./build/mixsim-cli --netlist examples/rc_clk.cir --out result.bin

# Run mixed-signal co-simulation with a Verilog module
./build/mixsim-cli --netlist circuit.cir --verilog examples/clk_div.v --out result.bin

# Compile and simulate a schematic JSON file
./build/mixsim-cli --schematic design.json --work-dir work --out result.bin

# Parameter sweep (re-runs the netlist per value, saves one store per value + sweep_summary.csv)
./build/mixsim-cli --netlist circuit.cir --sweep "Rload=1k:10k:1k" --sweep-dir sweep_out --out result.bin

# Export a waveform store to CSV
./build/mixsim-cli --netlist circuit.cir --out result.bin --export-csv result.csv
```

Run `./build/mixsim-cli --help` for all options (`--timing`, `--max-dt`, `--clk-hz`, `--preset`, `--no-fallback`, `--dump-netlist`, `--compile-only`, `--sweep`, `--sweep-dir`, `--export-csv`).

Available JSON tools (`mixsim-cli tool --name <cmd>` / MCP) include `sim.run`, `sim.sweep`, `sim.compile`, `schematic.*`, `symbol.*`, `workspace.*`, `model.*`, `waveform.list_signals`, `waveform.query`, `waveform.measure`, `waveform.export_csv`, `diagnostics.explain_error`, and `ui.*`. Run `./build/mixsim-cli tools-list` for the full manifest.

### Desktop GUI

```bash
pip install -r requirements.txt
python gui/schematic_editor.py   # Schematic editor (F7 simulates and opens Waveform Analyzer)
python gui/waveform_viewer.py    # Standalone Waveform Analyzer
python gui/app.py                # Minimal launcher
```

## Packaging

- **Windows:** `.\packaging\build_windows.ps1` (supports `-BundleVerilator`, `-BundleMinGW`, and `-SkipBuild`; invokes Inno Setup via `packaging/mixsim.iss` if `iscc` is on `PATH`).
- **Linux:** `./packaging/build_linux.sh` (creates an AppImage via `appimagetool`, or a tarball if unavailable). A Flatpak manifest is provided at `packaging/org.mixsim.MixSim.yml`.

## License

Licensed under the [MIT License](LICENSE).
