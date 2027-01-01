# ArchLang v0.3.0 + ArchStudio

Deterministic, typed architectural domain-specific language, compiler, OR-Tools CP-SAT layout solver, BIM/IFC4 & CAD exporters, `.archlib` component library & clearance validator, `.archrule` jurisdiction rule engine, secure `.archpkg` packager, and offline **ArchStudio v0.3** interactive visual workspace.

## Quick Start

```bash
pip install -e .

# Check syntax, dimensional types, references, geometry, and furniture clearances
PYTHONPATH=src python3 -m archlang check examples/imphal_residence.arch --json

# Compile full pipeline (ArchIR, SVG plan, Elevation, DXF, 3D GLB, IFC4, BOQ, Rule Report & ArchStudio HTML)
PYTHONPATH=src python3 -m archlang compile examples/imphal_residence.arch --out build/imphal_residence

# Solve v0.2 orthogonal layout constraints with OR-Tools CP-SAT
PYTHONPATH=src python3 -m archlang solve examples/compact_home_v02.arch --seed 42 --out build/compact_home_solved.arch

# Evaluate versioned .archrule jurisdiction checks
PYTHONPATH=src python3 -m archlang rules examples/imphal_residence.arch

# Generate standalone offline ArchStudio v0.3 workspace
PYTHONPATH=src python3 -m archlang studio examples/imphal_residence.arch --out build/studio.html

# Package & verify portable .archpkg bundle (with SHA-256 manifest & traversal/bomb guards)
PYTHONPATH=src python3 -m archlang pack examples/imphal_residence.arch --out build/imphal.archpkg
PYTHONPATH=src python3 -m archlang unpack build/imphal.archpkg --out build/unpacked
```

## Run Conformance & Acceptance Tests (24 suites)

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```
