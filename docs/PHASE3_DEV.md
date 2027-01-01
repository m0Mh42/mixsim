# MixSim Phase 3 Development Specification

**Scope:** Post-v0.2.0 Hardening Summary (v0.2.1 Baseline), Unified Mixed-Signal **Subcircuits** (merging SPICE Models & Verilator Models with Symbol Authoring), and **Microcontroller Simulation Foundations** (AVR, STM32, GD32).

---

## 1. v0.2.1 Baseline (Completed Work from Session `ses_d3467d34cffeu3iS4gPfmfAuss`)

The following items were implemented and verified on top of v0.2.0 as the baseline leading into Phase 3:

### 1.1 Implemented Features
| Area | Files | Summary |
|------|-------|---------|
| **Parameter Sweep / Tuning** | `src/core/netlist/parameter_sweep.{hpp,cpp}`, `src/cli/main.cpp`, `src/cli/tool_dispatch.cpp` | Added `parse_sweep_spec` (`name=start:stop:step` or `name=v1,v2,v3`), `substitute_param` (swaps `.param NAME=VAL`), and `run_sweep` (executes per-value runs, writes per-run `.bin` files + `sweep_summary.csv`). Exposed via `--sweep` / `--sweep-dir` CLI flags and `sim.sweep` JSON/MCP tool. |
| **Golden-Waveform Regression Suite** | `tests/golden_waveforms/rc_clk_tran.bin`, `tests/integration/test_golden_waveforms.cpp` | Committed reference waveform for `examples/rc_clk.cir` and deterministic regression test checking all samples within 0.5% tolerance. |
| **Extra Analyses (`.temp`, `.noise`, `.sens`)** | `tests/integration/test_extra_analyses.cpp` | Confirmed raw SPICE card passthrough for extra analyses; added `.temp` sweep integration test. |
| **`d_cosim` Reload Soak Test** | `tests/integration/test_phase5_hardening.cpp` | Reloads a Verilator `d_cosim` netlist 6x in-process with fresh drivers, asserting identical digital edges (no state bleed or crash). |
| **CI/CD Workflow** | `.github/workflows/ci.yml` | GitHub Actions Ubuntu CI installing `cmake`, `g++`, `libngspice-dev`, and `verilator`, configuring, building, and running `ctest`. |
| **Waveform CSV Export** | `src/sim/data_store/waveform_store.hpp`, `src/cli/main.cpp`, `src/cli/tool_dispatch.cpp` | Added `WaveformStore::save_csv` (time scale + interpolated analog traces + digital states). Exposed via `--export-csv` CLI flag and `waveform.export_csv` JSON/MCP tool. |
| **Auto-Highlight Sim Errors** | `src/cli/tool_dispatch.cpp` | On `sim.run` failure with an active schematic, extracts error targets, matches component IDs, and enqueues `ui.highlight_items` via the GUI IPC queue. |

### 1.2 Known Pre-Existing Issues & Follow-Ups
- **Multi-block Verilator source-path issue:** `mb.ok` failure affects multi-block mixed-signal tests on unmodified v0.2.0 and needs root-cause fix before full Subcircuit multi-block workflows.
- **`.noise` flakiness in ngspice-45.2:** `.noise` reports `doAnalyses: not found` in the local ngspice-45.2 toolchain build (`.temp` works cleanly).
- **GUI parity:** Wire CSV export (`waveform.export_csv`), parameter sweep UI, and sim-error highlighting cleanly into `gui/waveform_viewer.py` and `gui/schematic_editor.py`.
- **Integration test baseline:** 4 pre-existing integration failures (TL072 ngspice convergence, multi-block Verilator `MODMISSING`, ERC `ok=true`) remain to be triaged and resolved.

---

## 2. Phase 3 Requirements

### 2.1 Unified `Subcircuits` Library & Authoring Workflow

#### Goal
Turn custom symbols created in the **New Symbol** editor into first-class, reusable **mixed-signal Subcircuits** that can be placed inside any schematic to model real ICs and complex blocks.

#### Core Requirements
1. **Symbol-to-Subcircuit Definition:**
   - Extend the existing **New Symbol** workflow so a symbol can be backed by a user-defined subcircuit definition.
   - Once defined, the subcircuit behaves as a reusable component that can be instantiated in any schematic, including nested subcircuits.
2. **Mixed-Signal Internal Design:**
   - A subcircuit's internal implementation may combine any mix of:
     - **Built-in schematic components** (resistors, capacitors, inductors, diodes, transistors, sources, switches, etc.)
     - **Raw ngspice code blocks** (inline SPICE netlist / `.subckt` / behavioral sources / model cards)
     - **Raw Verilator code blocks** (inline Verilog / SystemVerilog RTL modules)
   - All subcircuits must simulate as true **mixed-signal** circuits (like real hardware):
     - Automatic `adc_bridge` / `dac_bridge` insertion at analog/digital boundaries.
     - Digital blocks inside subcircuits participate in the merged single-wrapper `d_cosim` compilation path to remain immune to ngspice-45.2 multi-instance crashes.
     - Port pin directions and electrical domains (analog vs. digital vs. power/ground) map cleanly between the symbol pins and the internal subcircuit nets.
3. **Workspace & UI Consolidation (`Subcircuits`):**
   - Merge the existing **SPICE Models** and **Verilator Models** sections in the workspace tree, UI, and model management layer into a single unified section named **`Subcircuits`**.
   - Keep backward compatibility when loading existing `workspace.json` (v2) projects containing `models/spice/` and `models/verilog/`.

#### Suggested Architecture Direction
- Extend workspace/symbol schemas so a subcircuit asset references:
  - Its symbol definition (pins, geometry, electrical domains, default parameters)
  - Its internal backing schematic (built-in components + raw `ngspice` code blocks + raw `verilator` code blocks) or direct model binding
- Add raw code-block component types (`ngspice_block`, `verilator_block`) in `src/core/model/` and compile them seamlessly in `src/core/netlist/netlist_compiler.cpp`.
- Flatten/instantiate subcircuit netlists deterministically with unique prefixed node/instance names and scoped `.param` overrides.

---

### 2.2 Microcontroller Simulation Foundations (`AVR`, `STM32`, `GD32`)

#### Goal
Lay the architectural and runtime foundation for simulating real microcontroller firmware inside MixSim's mixed-signal environment.

#### Target MCU Families
- **AVR** (e.g., ATmega / ATtiny families)
- **STM32** (ARM Cortex-M series)
- **GD32** (GigaDevice ARM Cortex-M / RISC-V compatible families)

#### Foundation Requirements
1. **Pluggable MCU Simulation Engine Interface:**
   - Define a clean, engine-agnostic MCU backend interface in `src/sim/` alongside `ngspice_driver` and `verilator_driver`.
   - Keep `src/core/` completely decoupled from any specific MCU emulator library or Qt/GUI dependencies.
2. **Firmware Loading & Configuration:**
   - Support attaching firmware artifacts (`.elf`, `.hex`, `.bin`) and basic clock/fuse/device configuration to an MCU component instance.
3. **Mixed-Signal Pin & Timebase Synchronization:**
   - Synchronize MCU execution cycles with the mixed-signal simulation timebase.
   - Define pin-level bridge contracts for digital GPIO, reset/clock lines, and future analog peripheral hooks (ADC, DAC, comparators, PWM/timers).
4. **Symbol & Subcircuit Integration:**
   - Represent MCUs as reusable symbols/assets inside the **`Subcircuits`** ecosystem with explicit pin definitions so users can wire them directly to analog circuits, sensors, drivers, and digital RTL blocks.

---

## 3. Recommended Phase 3 Implementation Order

1. **Fix pre-existing blockers:** Resolve the multi-block Verilator source-path issue and triage the 4 pre-existing integration failures.
2. **Merge UI & Workspace into `Subcircuits`:** Consolidate SPICE Models and Verilator Models into the unified `Subcircuits` section with backward-compatible loading.
3. **Raw code blocks & Subcircuit compilation:** Add `ngspice_block` and `verilator_block` support plus deterministic subcircuit flattening in `netlist_compiler`.
4. **Symbol-to-Subcircuit authoring UI:** Connect the New Symbol editor to internal subcircuit schematic/code editing.
5. **MCU backend interface & first target:** Implement the pluggable MCU co-simulation interface in `src/sim/`, then bring up **AVR** first, followed by **STM32** and **GD32** backends.
6. **Tests & verification:** Add unit and integration tests for mixed-signal subcircuits, raw code blocks, nested instantiation, and MCU pin-toggle co-simulation.
