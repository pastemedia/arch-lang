# ArchLang v0.5.0 + ArchStudio

Deterministic, typed architectural domain-specific language (`.arch`), compiler (Python reference engine + zero-dependency native Rust `arch-rs` workspace), OR-Tools CP-SAT layout solver, conceptual structure/plumbing/electrical/fire pre-checks, BIM/IFC4 & CAD exporters, MCP AI tool server, and offline/live **ArchStudio** workspace.

> **Safety & Scope Notice:** ArchLang is a **conceptual design, coordination, and quantity-takeoff tool**. Structural sizing, Seismic Zone V ductile detailing (`IS 1893` / `IS 13920`), hydraulic/plumbing sizing, electrical single-line diagrams, fire/egress NOC, and municipal bylaw approvals **must** be designed and certified by licensed professionals before construction.

---

## New in v0.5.0

* **Clash detection (`arch clash [--json] [--strict]`, `archclash/0.2`):** column vs door/window openings, column vs furniture, column vs stair, electrical panel inside wet rooms (bathroom/toilet/kitchen/utility, excluding utility rooms named *elec/panel/meter*), and pipe vs beam / pipe vs footing. **Method: 2D plan overlap + Z-range filtering** — pipes need an `elevation` (centreline relative to level) for a vertical check; without it an `INFO` finding is emitted instead of a guess. Beams use their soffit `elevation` (default level height − depth); footings use `elevation` (top, default −1500 mm). `--strict` exits `3` on any clash error (CI).
* **Analytical model (`arch analytical`, `archanalytical/0.2`):** ETABS/OpenSees-oriented stick model — nodes at column centroids, fixed supports at the base level only, beams on the framing plane snapped to column nodes and split at intermediate columns, slabs with holes and conceptual DL/LL. The summary reports `connected_components`, `unsnapped_beam_ends`, and `base_columns_without_footing` so disconnected frames are visible, not hidden.
* **Engineering v0.3 (`archeng/0.3`):** Voronoi tributary-area column loads (`ENG-STR-04`) and undersized-footing warnings (`ENG-STR-05`, 150 kPa assumed SBC); voltage drop from circuit `length` with single-/three-phase mV/A/m tables (`ENG-ELC-03`, assumed 15 m flagged by `ENG-ELC-04`); per-room daylight ratio (`ENG-DAY-01`); straight-line room-to-exit distance using stairs + exterior doors only (`ENG-FIR-04/05/06`).
* **Drawing set (`arch sheets -o set.pdf`):** cover + index, one plan per level, and a room/opening schedule paginated over `A-SCH1..N` (no silent truncation).
* **Import & data:** `arch import-dxf plan.dxf -o plan.arch` (ASCII `LINE`/`LWPOLYLINE`, honours `$INSUNITS`), `arch boq-csv` per-line takeoff CSV (level, category, material, gross/net qty, rate, total, rate status), `arch watch file.arch [--once]` re-runs check/clash/engineer on save.
* **Tooling:** MCP tools `arch_clash`, `arch_engineer`, `arch_scenarios`, `arch_analytical`; LSP hover on entity keywords (required/optional keys, children) and key/unit completion; studio endpoints `/api/clash` and `/api/engineer`; IFC4 `Pset_WallCommon` / `Pset_SlabCommon`.
* **Rule pack:** `rules/india_nbc2016_general.archrule` — conceptual NBC 2016 Part 3 screening values (room areas, door width, clear height, glazing) plus manual-review gates; not a statutory pack.
* **Schema additions (optional keys):** `footing.elevation`, `plumbing_run.elevation`, `elec_circuit.length`.

### Known limitations / v0.6 roadmap

These are **not** implemented yet:

* Rust `arch-rs` parity for clash, analytical, engineering v0.3, sheets, and DXF import (Rust currently covers parse/sema/IR/geometry checks).
* Path-based (walking-route) egress analysis; current egress is straight-line.
* True 3D clash (swept solids) — current method is 2D + Z ranges; stairs are not checked against walls/slabs/beams.
* Automatic elevations/sections with datum lines inside `arch sheets`.
* XLSX BOQ and full CPWD trade breakdown; IFC import; IFC MEP entities (`IFCFLOWSEGMENT`, `IFCDISTRIBUTIONBOARD`, …).
* Parameterised modules/macros; studio inspector/layers/diff view; packaged VS Code extension.
* Binary DXF, blocks/`INSERT`, arcs, and layer-to-entity mapping in the DXF importer.

## Highlights in v0.4.0

* **Multi-discipline modeling:** `project`, `site`, `level`, `room`, `wall`, `door`, `window`, `slab` (with interior `holes`), `column`, `beam`, `roof` (`flat`/`gable`/`hip`/`shed`, overhangs, parapet), `stair` (NBC comfort warnings), `furniture`, plus conceptual **`footing`**, **`water_tank`** (`sump`/`oht`/`rwh`/`septic`), **`plumbing_run`**, **`elec_panel`**, **`elec_circuit`** (incl. `ev_charger`), and **`fire_device`**.
* **Engineering pre-checks (`arch engineer`):** Footing-to-column coverage, vertical column load-path alignment across floors, potable water demand (`135 LPCD`) + RWH/septic reporting, drainage slope checks, electrical connected load/diversity/earthing/breaker checks, and per-floor fire/emergency device coverage.
* **AI-native editing & MCP server (`arch mcp`):** Revisioned, comment-preserving `archpatch/0.1` transactions (`base_revision` compare-and-swap + overlap guard), live local HTTP server (`arch serve`), and stdio JSON-RPC 2.0 MCP tool server (`arch_schema_slice`, `arch_check`, `arch_preview_patch`, `arch_quantities`, `arch_solve_alternatives`; v0.5 adds `arch_clash`, `arch_engineer`, `arch_scenarios`, `arch_analytical`).
* **Drawings, 3D & BIM exports:**
  * Floor-plan **SVG** (columns, beams, roofs, stairs, exterior overall dimensions, opening schedule, north arrow, `100 mm` calibration bar), **DXF**, exact-scale vector **PDF** (with `100 mm` bar & Unicode transliteration), **South Elevation**, and cut-plane **Section SVG**.
  * 3D **glTF 2.0 (`.glb`)** with extruded walls, window/door cutouts, columns, beams, roofs (flat/sloped), and stepped stair flights.
  * **IFC4 STEP (`.ifc`)** with deterministic GlobalIds, `IFCSPACE`, `IFCSLAB`, `IFCCOLUMN`, `IFCBEAM`, `IFCROOF`, `IFCSTAIR`, `IFCMATERIAL`, and `Qto_WallBaseQuantities`.
* **India-first costing & rules:** `rules/india_nbc2016_manipur.archrule` conceptual pack with mandatory `MANUAL_REVIEW` gates (Zone V & bylaws) and `libraries/india_cpwd_rates.json` IS-1200/CPWD wall-material BOQ scenarios (`Red Clay Brick` vs. `Fly-Ash Brick` vs. `AAC Lightweight Block`).
* **Native Rust compiler workspace (`rust/`):** Pure-`std` Cargo workspace (`arch-types`, `arch-syntax`, `arch-geom2`, `arch-sema`, `arch-ir`, `arch-cli` → `arch-rs`) with exact `i128` micrometre units, FIPS 180-4 SHA-256, polygon/opening overlap validation, and differential Python ↔ Rust conformance tests.

---

## Quick Start

```bash
pip install -e .

# Initialize a new project (safe path sanitization)
arch init my-home
arch check my-home/main.arch

# Compile the flagship 5-level G+3 residential apartment (259 entities -> 24 artifacts)
arch compile examples/g3_residential_tower.arch --out build/g3

# Run conceptual structure, plumbing, electrical & fire pre-checks
arch engineer examples/g3_residential_tower.arch

# Evaluate NBC 2016 / Manipur conceptual rule pack (or the general NBC screening pack)
arch rules examples/g3_residential_tower.arch --pack rules/india_nbc2016_manipur.archrule
arch rules examples/g3_residential_tower.arch --pack rules/india_nbc2016_general.archrule

# v0.5: clash detection, analytical model, drawing set, BOQ CSV, DXF import, watch mode
arch clash examples/g3_residential_tower.arch --strict
arch analytical examples/g3_residential_tower.arch -o build/g3_analytical.json
arch sheets examples/g3_residential_tower.arch -o build/g3_sheets.pdf
arch boq-csv examples/g3_residential_tower.arch -o build/g3_boq.csv
arch import-dxf plan.dxf -o plan.arch
arch watch examples/g3_residential_tower.arch

# Compare IS-1200 / CPWD wall-material BOQ scenarios (INR)
arch scenarios examples/g3_residential_tower.arch

# Solve v0.2 orthogonal layout constraints with OR-Tools CP-SAT
arch solve examples/compact_home_v02.arch --seed 42 --out build/solved.arch

# Launch live-editable local ArchStudio server (preview/apply/undo patches)
arch serve examples/g3_residential_tower.arch --port 8765

# Start MCP-compatible AI tool server over stdio
arch mcp

# Package & verify portable .archpkg bundle (SHA-256 + traversal/bomb guards)
arch pack examples/g3_residential_tower.arch --out build/g3.archpkg
arch unpack build/g3.archpkg --out build/unpacked
```

### Native Rust Compiler (`arch-rs`)

```bash
cargo test --manifest-path rust/Cargo.toml --workspace
cargo run --manifest-path rust/Cargo.toml --bin arch-rs -- check examples/g3_residential_tower.arch
cargo run --manifest-path rust/Cargo.toml --bin arch-rs -- ir examples/imphal_residence.arch
```

---

## Bundled Examples

| File | Description |
|---|---|
| `examples/minimal_wall.arch` | Analytical wall + door verification fixture |
| `examples/imphal_residence.arch` | Single-storey 2BHK enclosed residence with materials & furniture |
| `examples/two_storey_villa.arch` | Multi-storey residential villa (elevation/IFC4 fixture) |
| `examples/compact_home_v02.arch` | Intent-driven v0.2 CP-SAT layout solver fixture |
| `examples/indian_3bhk_courtyard.arch` | 3BHK courtyard home with slab holes, roof overhang, columns, beams & stair |
| `examples/g3_residential_tower.arch` | 5-level G+3 apartment (stilt parking, 12 footings sized from tributary loads, 48 continuous cols + connected beam grid (1 analytical component, 0 clashes), 3× 3BHK + balconies, terrace mumty/overrun/solar, sump/OHT/RWH/septic, 3-phase electrical + EV, 16 fire devices) |

---

## Tests, Export Validation & Benchmarks

```bash
# Run all 77 Python tests (conformance, regressions, validators, differential Py↔Rs, MEP/safety, v0.5 suite)
python3 -m unittest discover -s tests -v

# Validate GLB, IFC4, SVG, PDF, DXF & section outputs across bundled examples
python3 scripts/validate_exports.py

# Performance & AI token-efficiency benchmarks
python3 benchmarks/run_benchmarks.py
python3 benchmarks/ai_benchmark.py
```

See [`docs/PILOT_CHECKLIST.md`](docs/PILOT_CHECKLIST.md) before piloting any project with a licensed architect, structural engineer, or contractor.

## License

MIT — see [`LICENSE`](LICENSE). (Note: the `rust/` workspace crates are tagged `Apache-2.0`.)
