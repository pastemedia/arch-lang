# ArchLang v0.4.0 + ArchStudio

Deterministic, typed architectural domain-specific language (`.arch`), compiler (Python reference engine + zero-dependency native Rust `arch-rs` workspace), OR-Tools CP-SAT layout solver, conceptual structure/plumbing/electrical/fire pre-checks, BIM/IFC4 & CAD exporters, MCP AI tool server, and offline/live **ArchStudio** workspace.

> **Safety & Scope Notice:** ArchLang is a **conceptual design, coordination, and quantity-takeoff tool**. Structural sizing, Seismic Zone V ductile detailing (`IS 1893` / `IS 13920`), hydraulic/plumbing sizing, electrical single-line diagrams, fire/egress NOC, and municipal bylaw approvals **must** be designed and certified by licensed professionals before construction.

---

## Highlights in v0.4.0

* **Multi-discipline modeling:** `project`, `site`, `level`, `room`, `wall`, `door`, `window`, `slab` (with interior `holes`), `column`, `beam`, `roof` (`flat`/`gable`/`hip`/`shed`, overhangs, parapet), `stair` (NBC comfort warnings), `furniture`, plus conceptual **`footing`**, **`water_tank`** (`sump`/`oht`/`rwh`/`septic`), **`plumbing_run`**, **`elec_panel`**, **`elec_circuit`** (incl. `ev_charger`), and **`fire_device`**.
* **Engineering pre-checks (`arch engineer`):** Footing-to-column coverage, vertical column load-path alignment across floors, potable water demand (`135 LPCD`) + RWH/septic reporting, drainage slope checks, electrical connected load/diversity/earthing/breaker checks, and per-floor fire/emergency device coverage.
* **AI-native editing & MCP server (`arch mcp`):** Revisioned, comment-preserving `archpatch/0.1` transactions (`base_revision` compare-and-swap + overlap guard), live local HTTP server (`arch serve`), and stdio JSON-RPC 2.0 MCP tool server (`arch_schema_slice`, `arch_check`, `arch_preview_patch`, `arch_quantities`, `arch_solve_alternatives`).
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

# Compile the flagship 5-level G+3 residential apartment (241 entities -> 24 artifacts)
arch compile examples/g3_residential_tower.arch --out build/g3

# Run conceptual structure, plumbing, electrical & fire pre-checks
arch engineer examples/g3_residential_tower.arch

# Evaluate NBC 2016 / Manipur conceptual rule pack
arch rules examples/g3_residential_tower.arch --pack rules/india_nbc2016_manipur.archrule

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
| `examples/g3_residential_tower.arch` | 5-level G+3 apartment (stilt parking, 12 footings, 48 continuous cols, 3× 3BHK + balconies, terrace mumty/overrun/solar, sump/OHT/RWH/septic, 3-phase electrical + EV, 16 fire devices) |

---

## Tests, Export Validation & Benchmarks

```bash
# Run all 54 Python tests (conformance, regressions, validators, differential Py↔Rs, MEP/safety)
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
