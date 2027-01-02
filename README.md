# ArchLang v1.0.0 + ArchStudio

Deterministic, typed **Architecture-as-Code** language (`.arch`), unified Python + pure-`std` Rust / WebAssembly kernel (`arch` + `arch-rs` + `ctypes` FFI + `286 KB` `arch_core.wasm`), OR-Tools CP-SAT v2 multi-objective Pareto layout solver, obstacle-avoiding Dijkstra walking-path egress, 2.5D/3D swept clash detection with `< 40`-token Compact Patch auto-fix, executable 3D 12-DOF space-frame FEA & Eco-Niwas Samhita RETV screening, verified `IFC4` / `IFC4X3_ADD2` & DXF bidirectional interoperability, IS-1200 / CPWD `.xlsx` BOQ, practice-grade A4–A1 PDF drawing sets, MCP AI server, LSP + VS Code extension, and bidirectional **ArchStudio**.

> **Safety & Scope Notice:** ArchLang is a **conceptual architectural design, multi-discipline coordination, preliminary structural/climate screening, and quantity-takeoff tool**. Elastic 3D frame forces, seismic soft-storey checks (`IS 1893` / `IS 13920`), hydraulic/plumbing sizing, electrical single-line diagrams, walking egress / fire NOC, and municipal bylaw submissions **must** be designed, verified, and certified by licensed architects and engineers before construction.

---

## Six Pillars of ArchLang v1.0.0

### 1. Parametric Abstraction & Spec-Synced Grammar (`spec/grammar.ebnf`)
* **First-class Structural Grids (`grid`):** Declare named axes (`x: [("A", 0mm), ("B", 4850mm)]`, `y: [...]`, optional `origin` & `rotation`) and place columns, beams, walls, or rooms at exact intersections via `@G.B2` + 2D vector arithmetic (`(@G.B2 + (150mm, 150mm))`, `offset(@G.A1, 150mm, 0mm)`).
* **Parameterized `module` & `use`:** Encapsulate reusable structural frames, wet cores, or apartment bays (`module frame(col_h: 3000mm) { ... }`) and instantiate them across storeys (`use frame(col_h: flr_h) as frm;`).
* **Typical-Floor `clone(...)` & Bounded `repeat`:** Express multi-storey towers without copy-paste (`level second = clone(first, elevation: 6000mm, label: "Second Floor");`) and generate regular bays via `repeat i in 0..2 { ... }`.
* **CI-Verified Grammar Sync:** `spec/grammar.ebnf` is tested in CI against all 19 dimensional units (`UNIT_TABLE`), all 25 entity types (`ENTITY_SCHEMA`), and parametric keywords.

### 2. Planar Wall Topology, Walking Egress, 3D Swept Clash & CP-SAT Solver v2
* **Planar Wall-Network Topology (`arch topology`):** Polygonizes wall centerlines (`shapely.ops.polygonize`) into enclosed spatial cells, verifies room-cell containment, maps door portals, and flags duplicate overlapping shared partitions (`CLASH-ARC-03`).
* **Obstacle-Avoiding Walking Egress (`arch egress`):** Punches clear door openings through solid wall footprints and runs multi-source Dijkstra shortest walking paths to ground exits and stairs—catching trapped doorless rooms (`ENG-FIR-07`), actual travel distances (`ENG-FIR-08`), `> 6 m` dead-end corridors (`ENG-FIR-09`), and `< 1500 mm` wheelchair turning-circle deficits (`ENG-ACC-01`).
* **2.5D/3D Swept Clash & Feasible `fix_hints` (`arch clash`):** Adds 3D inclined stair-flight vs. upper-level slab headroom (`< 2100 mm`, respecting stairwell `holes`, `CLASH-STR-03`), 3D stair vs. overhead beam (`CLASH-STR-04`), beam soffit vs. opening head (`CLASH-STR-05`), and wall-across-stair (`CLASH-ARC-02`), alongside exact feasible offset intervals (`fix_hints`) on wall openings.
* **CP-SAT Layout Solver v2 (`arch solve [--pareto] [--corridor] [--structure]`):** Multi-objective Pareto front (`solve_pareto_front`) trading off carpet efficiency, exterior daylight perimeter, and wet-wall plumbing stack compactness, with automatic deduplicated shared interior walls, doors, daylight windows, corridor spines, and structural column grids.

### 3. Sub-40-Token AI-Native Patch DSL & Closed-Loop Auto-Fix
* **17-Token Compact Patch (`archpatch/0.2`):** Single-line compare-and-swap mutations (`@r-a1b2c3d4e5f6 set ground.W01.D01.offset = 1400mm;`, `move`, `add`, `delete`, `rename`) preserve user comments and reduce single-property edit cost from `78` tokens to **`17` tokens (`4.59x` reduction, passing the `<= 40`-token gate)**.
* **Closed-Loop Auto-Fix (`arch patch autofix` / `ArchSession.auto_fix()`):** Iteratively applies deterministic clash `fix_hints` with automatic rollback on any diagnostic error.

### 4. Verified OpenBIM (`IFC4` & `IFC4X3_ADD2`), Bidirectional Imports, 3D FEA & Climate
* **EXPRESS-Validated IFC4 & IFC4.3 (`arch export --format ifc --ifc-schema IFC4X3_ADD2`, `arch validate-ifc`):** Exports slab stairwell/shaft openings via `IFCARBITRARYPROFILEDEFWITHVOIDS` plus `IFCFOOTING`, `IFCPIPESEGMENT`, `IFCFLOWSTORAGEDEVICE`, `IFCELECTRICDISTRIBUTIONBOARD`, and `IFCALARM`. Verified against EXPRESS attribute arities, 128-bit GlobalId bounds, boolean void/fill pairing, and spatial containment (delegating to `ifcopenshell.validate` when installed).
* **Bidirectional IFC & AIA DXF Importers (`arch import-ifc`, `arch import-dxf`):** Reconstructs `.arch` storeys, slabs with voids, columns, footings, beams, rooms, and walls with hosted doors/windows from IFC STEP files, and expands DXF `BLOCKS`/`INSERT` transforms, `ARC` door swings, `CIRCLE` columns, `TEXT`/`MTEXT` room labels, and AIA layers (`A-WALL`, `A-DOOR`, `A-WIND`, `A-ROOM`, `S-COLS`, `S-BEAM`).
* **Executable 3D 12-DOF Space-Frame FEA (`arch fea`):** Direct Stiffness Matrix Euler-Bernoulli 3D frame solver verifying global force equilibrium (`||R + F|| < 1e-3 kN`), Rayleigh fundamental period `T1`, inter-storey drift (`<= 0.004`), and bidirectional (`EQ_X` & `EQ_Y`) IS 1893 Cl. 7.10 soft-storey stiffness screening (`Ki / Ki+1 < 0.70`), plus OpenSeesPy (`.py`) and ETABS (`.e2k`) exporters.
* **Climate & Solar Envelope (`arch climate`):** BEE Eco-Niwas Samhita / ECBC cardinal Window-to-Wall Ratio (WWR), overhang/chajja projection-factor shading credit, and Residential Envelope Transmittance Value (`RETV <= 15.0 W/m2`).

### 5. Practice-Grade A4–A1 PDF Drawing Sets, IS-1200 `.xlsx` BOQ & Site Rules
* **Practice-Grade Drawing Sets (`arch sheets --paper A3 --include-views`):** Supports `A4`, `A3`, `A2`, and `A1` sheets with structural gridlines and circular grid bubbles, chained bay + overall dimensions with 45-degree tick marks, cut walls with 45-degree diagonal hatching, door leaves/swing arcs/tags, double-line windows, stepped stairs with `UP` arrows, bundled `A-ELV` (South & East Elevations) and `A-SEC` (Cross-Section `A-A` with FFL datums), paginated schedules, and `100 mm` physical paper calibration bars.
* **IS-1200 / CPWD Multi-Tab Excel BOQ (`arch boq-xlsx -o boq.xlsx`):** Zero-dependency OpenXML `.xlsx` workbook with live `=G*H` and `=SUM(...)` Excel formulas across Executive Summary, Detailed IS-1200 Takeoff (earthwork, PCC/RCC, shuttering/formwork, masonry `0.10 m2` threshold, 1-face/2-face/jamb plastering `0.50 m2` / `3.00 m2` rules, lintel deductions, flooring, joinery), Preliminary Rebar Schedule (`kg` & metric tonnes), and CPWD Material Scenarios.
* **Automated Site & Bylaw Checks (`rules/india_nbc2016_general.archrule`):** Automated `min_room_width`, `max_ground_coverage`, `max_far` (stilt parking exempt), `min_setbacks`, `stair_geometry` (width/riser/tread), and `min_parking_bays` (ECS).

### 6. Unified Rust Kernel (CLI + Python FFI + WebAssembly), Bidirectional ArchStudio & VS Code Extension
* **Single Rust Kernel Across CLI, Python & Browser (`rust/crates/*`):** Pure-`std` workspace (`arch-types`, `arch-geom2`, `arch-syntax`, `arch-sema`, `arch-ir`, `arch-analysis`, `arch-wasm`, `arch-cli`) compiled to native `arch-rs`, native shared library `libarch_wasm.so`/`.dll` (loaded via Python `ctypes` in `archlang.rust_bridge`), and `286 KB` `wasm32-unknown-unknown` `arch_core.wasm`—achieving 100% check & strict-clash parity across all 7 bundled examples.
* **Bidirectional ArchStudio (`arch studio`, `arch serve`):** Embeds `arch_core.wasm` for sub-10ms in-browser validation/formatting/patching, pointer-captured **2D SVG Drag-to-Patch** (50 mm snap) for rooms, columns, furniture, stairs, doors, and windows, red/amber clash highlights + **1-Click Auto-Fix Clashes**, architectural layer toggles, and a shaded solid **3D `#iso3d` viewport with interactive X / Y / Z Section-Box sliders**.
* **Full LSP & Packaged VS Code Extension (`arch lsp`, `editors/vscode-archlang/`):** Live clash squiggles, 1-click Quick Fix code actions, `@grid.B2` coordinate hover, Go-to-Definition, Document Symbols, and zero-dependency `.vsix` packaging (`python3 scripts/package_vsix.py`).

---

## Quick Start

```bash
pip install -e .

# Compile flagship parametric G+3 residential building (grid + module + repeat + clone)
arch check examples/g3_parametric_tower.arch
arch clash examples/g3_parametric_tower.arch --strict
arch rules examples/g3_parametric_tower.arch --pack rules/india_nbc2016_general.archrule

# Run walking-path egress, planar wall topology, 3D space-frame FEA & Eco-Niwas RETV climate checks
arch egress examples/g3_parametric_tower.arch
arch topology examples/g3_parametric_tower.arch
arch fea examples/g3_residential_tower.arch --zone V
arch fea examples/g3_residential_tower.arch --format opensees -o build/g3_opensees.py
arch fea examples/g3_residential_tower.arch --format e2k -o build/g3.e2k
arch climate examples/g3_parametric_tower.arch --zone composite

# Export A3 practice-grade PDF drawing set (with elevations & section) and IS-1200 Excel BOQ
arch sheets examples/g3_parametric_tower.arch -o build/g3_a3_set.pdf --paper A3 --include-views
arch boq-xlsx examples/g3_parametric_tower.arch -o build/g3_boq.xlsx

# Export, validate & round-trip import IFC4 / IFC4X3_ADD2 OpenBIM
arch export examples/g3_residential_tower.arch --format ifc --ifc-schema IFC4X3_ADD2 --out build/g3.ifc
arch validate-ifc build/g3.ifc
arch import-ifc build/g3.ifc -o build/g3_roundtrip.arch

# Solve multi-objective Pareto floor plans with CP-SAT v2
arch solve examples/compact_home_v02.arch --pareto --structure --out build/solved_pareto.arch

# Apply <= 40-token Compact Patch or auto-fix clashes
arch patch preview examples/minimal_wall.arch "@* set ground.W01.thickness = 250mm;"
arch patch autofix examples/g3_parametric_tower.arch

# Launch live bidirectional ArchStudio server or package VS Code extension
arch serve examples/g3_parametric_tower.arch --port 8765
python3 scripts/package_vsix.py
```

### Native Rust & WebAssembly Kernel (`rust/`)

```bash
cargo test --manifest-path rust/Cargo.toml --workspace
cargo build --manifest-path rust/Cargo.toml --release
cargo build --manifest-path rust/Cargo.toml --target wasm32-unknown-unknown --release -p arch-wasm
./rust/target/release/arch-rs check examples/g3_parametric_tower.arch
./rust/target/release/arch-rs clash examples/g3_parametric_tower.arch --strict
```

---

## Bundled Examples

| File | Description |
|---|---|
| `examples/minimal_wall.arch` | Analytical wall + door verification fixture |
| `examples/imphal_residence.arch` | Single-storey 2BHK enclosed residence with materials & furniture |
| `examples/two_storey_villa.arch` | Multi-storey residential villa (elevation/IFC4 fixture) |
| `examples/compact_home_v02.arch` | Intent-driven CP-SAT layout solver & Pareto front fixture |
| `examples/indian_3bhk_courtyard.arch` | 3BHK courtyard home with slab holes, roof overhang, columns, beams & 3D stair clearance |
| `examples/g3_residential_tower.arch` | Explicit 5-level G+3 apartment (259 entities: stilt parking, 12 footings, 48 cols + beams, stairwell slab cutouts, sump/OHT/RWH/septic, 3-phase electrical + EV, 16 fire devices) |
| `examples/g3_parametric_tower.arch` | **v1.0 Flagship Parametric G+3 Building** (`grid G`, `@G.B2` vector offsets, `module frame_columns_and_beams`, `repeat` parking bays, and zero-boilerplate `clone(first, ...)` typical floors) |

---

## Verification, Export Validators & Benchmarks

```bash
python3 -m unittest discover -s tests -v
python3 scripts/validate_exports.py
python3 benchmarks/ai_benchmark.py
python3 benchmarks/run_benchmarks.py
```

See [`docs/PILOT_CHECKLIST.md`](docs/PILOT_CHECKLIST.md) before piloting any project with a licensed architect, structural engineer, or contractor.

## License

MIT — see [`LICENSE`](LICENSE). (Note: the `rust/` workspace crates are tagged `Apache-2.0`.)
