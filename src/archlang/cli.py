"""Command-line interface for ArchLang (`arch`, Spec §10)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .cost import compute_quantities
from .diagnostics import DiagnosticBag, ExitCode
from .export_dxf import export_level_dxf
from .export_elevation import export_elevation_svg
from .export_glb import export_project_glb
from .export_ifc import export_project_ifc
from .export_pdf import export_level_pdf
from .export_section import export_section_svg
from .export_svg import export_level_svg
from .formatter import format_document
from .geom2d import build_geometry
from .ir import build_ir, ir_to_canonical_json
from .library import ComponentLibrary, validate_library_and_clearances
from .lsp import ArchLanguageServer
from .parser import parse_source
from .patch import preview_patch
from .pkg import PackageSecurityError, pack_project, validate_and_unpack_pkg
from .rules import evaluate_rule_pack
from .sema import SemanticAnalyzer
from .spatial import solve_layout
from .studio import export_studio_html
from .units import Ratio, RefValue

INIT_TEMPLATE = """@version 0.1;

project {name} {{
  label: "{label}";
  units: mm;

  material brick_wall {{
    name: "Clay Brick Masonry";
    unit_rate: 6500 INR;
    rate_unit: m3;
  }}

  level ground {{
    elevation: 0mm;
    height: 3000mm;

    room living {{
      label: "Living Room";
      origin: (0mm, 0mm);
      size: (6000mm, 4000mm);
      use: living;
      finish: "oak";
    }}

    wall W_south {{
      start: (0mm, 0mm);
      end: (6000mm, 0mm);
      thickness: 230mm;
      height: 3000mm;
      material: "brick_wall";
      door D01 {{
        offset: 1200mm;
        width: 900mm;
        height: 2100mm;
        swing: in_left;
      }}
      window X01 {{
        offset: 3400mm;
        width: 1500mm;
        height: 1200mm;
        sill: 900mm;
      }}
    }}
    wall W_east {{
      start: (6000mm, 0mm);
      end: (6000mm, 4000mm);
      thickness: 230mm;
      height: 3000mm;
      material: "brick_wall";
    }}
    wall W_north {{
      start: (6000mm, 4000mm);
      end: (0mm, 4000mm);
      thickness: 230mm;
      height: 3000mm;
      material: "brick_wall";
    }}
    wall W_west {{
      start: (0mm, 4000mm);
      end: (0mm, 0mm);
      thickness: 230mm;
      height: 3000mm;
      material: "brick_wall";
    }}
  }}

  view ground_plan {{
    kind: plan;
    level: @ground;
    scale: ratio(1, 100);
  }}

  export plan_svg {{
    view: @ground_plan;
    format: svg;
    path: "out/ground.svg";
  }}
}}
"""


def _compile_file(path: Path):
    diags = DiagnosticBag()
    try:
        src = path.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"I/O error reading {path}: {exc}", file=sys.stderr)
        sys.exit(ExitCode.IO_ERROR)
    doc = parse_source(src, str(path), diags)
    model = SemanticAnalyzer(doc, diags).analyze()
    pgeoms = build_geometry(model, diags)
    ir = build_ir(model)
    return src, doc, model, pgeoms, ir, diags


def _print_diags(diags: DiagnosticBag, as_json: bool) -> None:
    if as_json:
        print(json.dumps({"diagnostics": diags.to_list()}, indent=2))
    else:
        for d in diags.items:
            print(d.format_human(), file=sys.stderr)


def _cmd_init(args: argparse.Namespace) -> int:
    import re

    proj_dir = Path(args.name)
    try:
        proj_dir.mkdir(parents=True, exist_ok=True)
        main_file = proj_dir / "main.arch"
        if not main_file.exists():
            base = proj_dir.name or "project"
            label = base.replace("_", " ").replace("-", " ").title()
            ident = re.sub(r"[^A-Za-z0-9_]", "_", base)
            if not ident or ident[0].isdigit():
                ident = f"proj_{ident}"
            main_file.write_text(
                INIT_TEMPLATE.format(name=ident, label=label), encoding="utf-8"
            )
    except OSError as exc:
        print(f"I/O error: {exc}", file=sys.stderr)
        return ExitCode.IO_ERROR
    print(f"Initialized ArchLang project at {proj_dir / 'main.arch'}")
    return ExitCode.SUCCESS


def _cmd_check(args: argparse.Namespace) -> int:
    _, _, _, pgeoms, ir, diags = _compile_file(Path(args.file))
    if pgeoms:
        lib = ComponentLibrary.load()
        validate_library_and_clearances(pgeoms[0], lib, diags)
    if args.json:
        out = {
            "ok": not diags.has_errors(),
            "revision_id": ir["revision_id"],
            "semantic_hash": ir["semantic_hash"],
            "diagnostics": diags.to_list(),
        }
        print(json.dumps(out, indent=2))
    else:
        _print_diags(diags, as_json=False)
        if not diags.has_errors():
            print(f"OK ({ir['revision_id']}, sha256={ir['semantic_hash'][:16]}...)")
    return diags.exit_code()


def _cmd_compile(args: argparse.Namespace) -> int:
    src, _, model, pgeoms, ir, diags = _compile_file(Path(args.file))
    if diags.blocks_export():
        _print_diags(diags, as_json=args.json)
        return diags.exit_code()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    ir_path = out_dir / "model.archir"
    ir_path.write_text(ir_to_canonical_json(ir), encoding="utf-8")
    outputs: list[str] = [str(ir_path)]

    if pgeoms:
        pgeom = pgeoms[0]
        lib = ComponentLibrary.load()
        validate_library_and_clearances(pgeom, lib, diags)

        qrep = compute_quantities(model, pgeom, diags)
        boq_csv = out_dir / "boq.csv"
        boq_csv.write_text(qrep.to_csv(), encoding="utf-8")
        boq_json = out_dir / "quantities.json"
        boq_json.write_text(json.dumps(qrep.to_dict(), indent=2) + "\n", encoding="utf-8")
        outputs.extend([str(boq_csv), str(boq_json)])

        rrep = evaluate_rule_pack(pgeom)
        rules_json = out_dir / "rules_report.json"
        rules_json.write_text(json.dumps(rrep.to_dict(), indent=2) + "\n", encoding="utf-8")
        outputs.append(str(rules_json))

        for lvl in pgeom.levels:
            svg_path = out_dir / f"{lvl.name}_plan.svg"
            svg_path.write_text(export_level_svg(pgeom, lvl), encoding="utf-8")
            dxf_path = out_dir / f"{lvl.name}_plan.dxf"
            dxf_path.write_text(export_level_dxf(pgeom, lvl), encoding="utf-8")
            pdf_path = out_dir / f"{lvl.name}_plan.pdf"
            pdf_path.write_bytes(export_level_pdf(pgeom, lvl))
            outputs.extend([str(svg_path), str(dxf_path), str(pdf_path)])

        elev_path = out_dir / "south_elevation.svg"
        elev_path.write_text(export_elevation_svg(pgeom, direction="south"), encoding="utf-8")
        sec_path = out_dir / "section.svg"
        sec_path.write_text(export_section_svg(pgeom, axis="y"), encoding="utf-8")
        outputs.extend([str(elev_path), str(sec_path)])

        glb_path = out_dir / f"{pgeom.project_name}.glb"
        glb_path.write_bytes(export_project_glb(pgeom))
        outputs.append(str(glb_path))

        ifc_path = out_dir / f"{pgeom.project_name}.ifc"
        ifc_path.write_text(export_project_ifc(pgeom, model=model), encoding="utf-8")
        outputs.append(str(ifc_path))

        studio_path = out_dir / "studio.html"
        studio_path.write_text(
            export_studio_html(pgeom, ir, qrep, rrep, diags, src, model=model), encoding="utf-8"
        )
        outputs.append(str(studio_path))

    if args.json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "revision_id": ir["revision_id"],
                    "semantic_hash": ir["semantic_hash"],
                    "outputs": outputs,
                    "diagnostics": diags.to_list(),
                },
                indent=2,
            )
        )
    else:
        _print_diags(diags, as_json=False)
        print(f"Compiled {args.file} -> {out_dir} ({len(outputs)} artifacts, {ir['revision_id']})")
    return ExitCode.SUCCESS


def _cmd_solve(args: argparse.Namespace) -> int:
    from .spatial import solve_pareto_front

    _, _, model, _, _, diags = _compile_file(Path(args.file))
    if diags.has_errors():
        _print_diags(diags, as_json=args.json)
        return diags.exit_code()

    if getattr(args, "pareto", False):
        front = solve_pareto_front(
            model,
            base_seed=args.seed or 42,
            timeout_ms=args.timeout_ms or 1200,
            grid_step_mm=args.grid_mm,
            synthesize_corridor=getattr(args, "corridor", False),
            synthesize_structure=getattr(args, "structure", True),
        )
        if not front:
            return ExitCode.INVALID_MODEL
        if args.out and front[0].materialized_source is not None:
            out_p = Path(args.out)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(front[0].materialized_source, encoding="utf-8")
        if args.json:
            print(json.dumps({"pareto_front": [r.to_dict() for r in front], "diagnostics": diags.to_list()}, indent=2))
        else:
            print(f"Pareto front: {len(front)} non-dominated layout candidate(s)")
            for idx, r in enumerate(front, start=1):
                print(f"  [{idx}] seed={r.seed} metrics={r.pareto_metrics}")
        return ExitCode.SUCCESS

    res = solve_layout(
        model,
        diags,
        seed_override=args.seed,
        timeout_ms_override=args.timeout_ms,
        grid_step_mm=args.grid_mm,
        synthesize_corridor=getattr(args, "corridor", False),
        synthesize_structure=getattr(args, "structure", False),
        auto_openings=not getattr(args, "no_auto_openings", False),
    )
    if args.out and res.materialized_source is not None:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(res.materialized_source, encoding="utf-8")

    if args.json:
        print(json.dumps({"solve": res.to_dict(), "diagnostics": diags.to_list()}, indent=2))
    else:
        _print_diags(diags, as_json=False)
        print(f"Solve status: {res.status} (seed={res.seed}, grid={res.grid_step_mm}mm)")
        for r in res.rooms:
            print(
                f"  - {r.name} ({r.usage}): origin=({r.x_mm}mm, {r.y_mm}mm), "
                f"size=({r.w_mm}mm, {r.h_mm}mm), area={r.actual_area_m2:.2f} m2"
            )
        if args.out and res.materialized_source is not None:
            print(f"Materialized explicit source -> {args.out}")

    if res.status == "UNKNOWN":
        return ExitCode.CANCELLED_OR_TIMEOUT
    if res.status not in ("OPTIMAL", "FEASIBLE"):
        return ExitCode.INVALID_MODEL
    return ExitCode.SUCCESS


def _cmd_rules(args: argparse.Namespace) -> int:
    _, _, _, pgeoms, _, diags = _compile_file(Path(args.file))
    if diags.blocks_export() or not pgeoms:
        _print_diags(diags, as_json=args.json)
        return diags.exit_code() if diags.has_errors() else ExitCode.INVALID_MODEL

    pack_path = Path(args.pack) if args.pack else None
    rrep = evaluate_rule_pack(pgeoms[0], pack_path)
    if args.json:
        print(json.dumps(rrep.to_dict(), indent=2))
    else:
        print(f"Rule Pack: {rrep.pack_id} ({rrep.jurisdiction})")
        print(f"Summary: {rrep.summary()}")
        for o in rrep.outcomes:
            print(f"  [{o.status:13s}] {o.rule_id} ({o.target}): {o.detail}")
    return ExitCode.SUCCESS


def _cmd_pack(args: argparse.Namespace) -> int:
    entry = Path(args.file)
    _, _, _, _, ir, diags = _compile_file(entry)
    if diags.blocks_export():
        _print_diags(diags, as_json=False)
        return diags.exit_code()
    out_pkg = Path(args.out or f"{entry.stem}.archpkg")
    manifest = pack_project(entry, out_pkg, semantic_hash=ir["semantic_hash"])
    print(f"Packed {out_pkg} ({len(manifest['files'])} files, {ir['revision_id']})")
    return ExitCode.SUCCESS


def _cmd_unpack(args: argparse.Namespace) -> int:
    try:
        manifest = validate_and_unpack_pkg(Path(args.pkg), Path(args.out))
    except PackageSecurityError as exc:
        print(f"SECURITY REJECTION: {exc}", file=sys.stderr)
        return ExitCode.INVALID_MODEL
    except OSError as exc:
        print(f"I/O error: {exc}", file=sys.stderr)
        return ExitCode.IO_ERROR
    print(f"Verified & unpacked {args.pkg} -> {args.out} (entry: {manifest['entry']})")
    return ExitCode.SUCCESS


def _cmd_studio(args: argparse.Namespace) -> int:
    src, _, model, pgeoms, ir, diags = _compile_file(Path(args.file))
    if diags.blocks_export() or not pgeoms:
        _print_diags(diags, as_json=False)
        return diags.exit_code() if diags.has_errors() else ExitCode.INVALID_MODEL
    pgeom = pgeoms[0]
    qrep = compute_quantities(model, pgeom, diags)
    rrep = evaluate_rule_pack(pgeom)
    html_out = export_studio_html(pgeom, ir, qrep, rrep, diags, src, model=model)
    out_path = Path(args.out or f"{pgeom.project_name}_studio.html")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html_out, encoding="utf-8")
    print(f"Exported ArchStudio workspace -> {out_path}")
    return ExitCode.SUCCESS


def _cmd_export(args: argparse.Namespace) -> int:
    _, _, model, pgeoms, _, diags = _compile_file(Path(args.file))
    if diags.blocks_export() or not pgeoms:
        _print_diags(diags, as_json=False)
        return diags.exit_code() if diags.has_errors() else ExitCode.INVALID_MODEL

    pgeom = pgeoms[0]
    fmt = args.format.lower()
    scale_denom = 100.0
    target_level = pgeom.levels[0] if pgeom.levels else None
    view_kind = "plan"
    direction = "south"

    if args.view:
        view_ent = next(
            (e for e in model.by_uid.values() if e.kind == "view" and e.name == args.view),
            None,
        )
        if view_ent is None:
            print(f"View '{args.view}' not found", file=sys.stderr)
            return ExitCode.INVALID_MODEL
        view_kind = view_ent.properties.get("kind", "plan")
        direction = view_ent.properties.get("direction", "south")
        sc = view_ent.properties.get("scale")
        if isinstance(sc, Ratio):
            scale_denom = float(sc.denominator / sc.numerator)
        lref = view_ent.properties.get("level")
        if isinstance(lref, RefValue):
            for lvl in pgeom.levels:
                if lvl.uid == lref.resolved_id:
                    target_level = lvl
                    break

    if fmt == "svg":
        if view_kind == "elevation":
            data = export_elevation_svg(pgeom, direction=direction, scale_denom=scale_denom)
            out_path = Path(args.out or f"{direction}_elevation.svg")
        else:
            if target_level is None:
                return ExitCode.INVALID_MODEL
            data = export_level_svg(pgeom, target_level, scale_denom=scale_denom)
            out_path = Path(args.out or f"{target_level.name}.svg")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(data, encoding="utf-8")
    elif fmt == "dxf":
        if target_level is None:
            return ExitCode.INVALID_MODEL
        data = export_level_dxf(pgeom, target_level)
        out_path = Path(args.out or f"{target_level.name}.dxf")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(data, encoding="utf-8")
    elif fmt == "glb":
        glb_bytes = export_project_glb(pgeom)
        out_path = Path(args.out or f"{pgeom.project_name}.glb")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(glb_bytes)
    elif fmt == "ifc":
        ifc_schema = getattr(args, "ifc_schema", "IFC4") or "IFC4"
        ifc_text = export_project_ifc(pgeom, model=model, schema=ifc_schema)
        out_path = Path(args.out or f"{pgeom.project_name}.ifc")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(ifc_text, encoding="utf-8")
    else:
        print(f"Unsupported export format '{fmt}'", file=sys.stderr)
        return ExitCode.UNSUPPORTED_EXPORT

    print(f"Exported {fmt.upper()} -> {out_path}")
    return ExitCode.SUCCESS


def _cmd_quantities(args: argparse.Namespace) -> int:
    _, _, model, pgeoms, _, diags = _compile_file(Path(args.file))
    if diags.blocks_export() or not pgeoms:
        _print_diags(diags, as_json=args.json)
        return diags.exit_code() if diags.has_errors() else ExitCode.INVALID_MODEL

    qrep = compute_quantities(model, pgeoms[0], diags)
    if args.csv:
        p = Path(args.csv)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(qrep.to_csv(), encoding="utf-8")
    if args.json:
        print(
            json.dumps(
                {"quantities": qrep.to_dict(), "diagnostics": diags.to_list()},
                indent=2,
            )
        )
    else:
        _print_diags(diags, as_json=False)
        s = qrep.to_dict()["summary"]
        print(
            f"Project: {qrep.project_name} | Rooms: {s['total_room_net_area_m2']:.2f} m2 | "
            f"Walls gross: {s['total_wall_gross_m3']:.4f} m3 | "
            f"Openings: -{s['total_opening_deduction_m3']:.4f} m3 | "
            f"Join overlap: -{s['total_join_overlap_deduction_m3']:.4f} m3 | "
            f"Walls net: {s['total_wall_net_m3']:.4f} m3"
        )
    return ExitCode.SUCCESS


def _cmd_patch(args: argparse.Namespace) -> int:
    from .patch import auto_fix_clashes

    src_path = Path(args.file)
    try:
        src = src_path.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"Error reading {src_path}: {exc}", file=sys.stderr)
        return ExitCode.IO_ERROR

    if args.patch_cmd == "autofix":
        rep = auto_fix_clashes(src, str(src_path))
        if getattr(args, "write", False) and rep.applied_patches and rep.updated_source:
            src_path.write_text(rep.updated_source, encoding="utf-8")
        d_out = {k: v for k, v in rep.to_dict().items() if k not in ("updated_source", "patched_source")}
        print(json.dumps(d_out, indent=2))
        return ExitCode.SUCCESS

    raw_arg = args.patch_file
    patch_path = Path(raw_arg)
    try:
        raw_patch = patch_path.read_text(encoding="utf-8") if patch_path.is_file() else raw_arg
    except OSError as exc:
        print(f"Error reading patch file: {exc}", file=sys.stderr)
        return ExitCode.IO_ERROR

    stripped = raw_patch.strip()
    if stripped.startswith("{"):
        try:
            patch_in: dict | str = json.loads(stripped)
        except json.JSONDecodeError as exc:
            print(f"Invalid JSON patch: {exc}", file=sys.stderr)
            return ExitCode.IO_ERROR
    else:
        patch_in = stripped

    res = preview_patch(src, str(src_path), patch_in)
    if not res.ok:
        _print_diags(res.diagnostics, as_json=False)
        return res.diagnostics.exit_code()

    if args.patch_cmd == "preview":
        print(res.diff, end="")
        print(f"Revision: {res.base_revision} -> {res.new_revision}")
    elif args.patch_cmd == "apply":
        assert res.updated_source is not None
        src_path.write_text(res.updated_source, encoding="utf-8")
        print(f"Applied patch to {src_path} ({res.base_revision} -> {res.new_revision})")
    return ExitCode.SUCCESS


def _cmd_fmt(args: argparse.Namespace) -> int:
    src_path = Path(args.file)
    diags = DiagnosticBag()
    src = src_path.read_text(encoding="utf-8")
    doc = parse_source(src, str(src_path), diags)
    if diags.has_errors():
        _print_diags(diags, as_json=False)
        return diags.exit_code()
    formatted = format_document(doc)
    if args.write:
        src_path.write_text(formatted, encoding="utf-8")
    else:
        print(formatted, end="")
    return ExitCode.SUCCESS


def _cmd_lsp(_args: argparse.Namespace) -> int:
    ArchLanguageServer().serve_stdio()
    return ExitCode.SUCCESS


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="arch", description=f"ArchLang v{__version__} deterministic compiler CLI"
    )
    parser.add_argument("--version", action="version", version=f"arch {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Initialize a new ArchLang project")
    p_init.add_argument("name")
    p_init.set_defaults(func=_cmd_init)

    p_check = sub.add_parser("check", help="Parse, type-check, and validate a .arch file")
    p_check.add_argument("file")
    p_check.add_argument("--json", action="store_true")
    p_check.set_defaults(func=_cmd_check)

    p_comp = sub.add_parser("compile", help="Compile .arch into ArchIR, SVG, Elevation, DXF, GLB, IFC, BOQ, Rules & Studio")
    p_comp.add_argument("file")
    p_comp.add_argument("--out", default="build")
    p_comp.add_argument("--json", action="store_true")
    p_comp.set_defaults(func=_cmd_compile)

    p_solve = sub.add_parser("solve", help="Solve orthogonal layout constraints with CP-SAT v2")
    p_solve.add_argument("file")
    p_solve.add_argument("--seed", type=int, default=None)
    p_solve.add_argument("--timeout-ms", type=int, default=None)
    p_solve.add_argument("--grid-mm", type=int, default=200)
    p_solve.add_argument("--pareto", action="store_true", help="Compute multi-objective Pareto front")
    p_solve.add_argument("--corridor", action="store_true", help="Synthesize corridor spine")
    p_solve.add_argument("--structure", action="store_true", help="Synthesize structural column grid")
    p_solve.add_argument("--no-auto-openings", action="store_true")
    p_solve.add_argument("--out", default=None)
    p_solve.add_argument("--json", action="store_true")
    p_solve.set_defaults(func=_cmd_solve)

    p_rules = sub.add_parser("rules", help="Evaluate versioned .archrule jurisdiction checks")
    p_rules.add_argument("file")
    p_rules.add_argument("--pack", default=None)
    p_rules.add_argument("--json", action="store_true")
    p_rules.set_defaults(func=_cmd_rules)

    p_pack = sub.add_parser("pack", help="Package project into a SHA-256 verified .archpkg archive")
    p_pack.add_argument("file")
    p_pack.add_argument("--out", default=None)
    p_pack.set_defaults(func=_cmd_pack)

    p_unpack = sub.add_parser("unpack", help="Validate and safely unpack a .archpkg archive")
    p_unpack.add_argument("pkg")
    p_unpack.add_argument("--out", required=True)
    p_unpack.set_defaults(func=_cmd_unpack)

    p_studio = sub.add_parser("studio", help="Generate offline ArchStudio interactive HTML workspace (WASM + Drag-to-Patch)")
    p_studio.add_argument("file")
    p_studio.add_argument("--out", default=None)
    p_studio.set_defaults(func=_cmd_studio)

    p_exp = sub.add_parser("export", help="Export a specific format (svg, dxf, glb, ifc)")
    p_exp.add_argument("file")
    p_exp.add_argument("--format", required=True)
    p_exp.add_argument("--view", default=None)
    p_exp.add_argument("--ifc-schema", default="IFC4", choices=["IFC4", "IFC4X3_ADD2"])
    p_exp.add_argument("--out", default=None)
    p_exp.set_defaults(func=_cmd_export)

    p_qty = sub.add_parser("quantities", help="Compute geometric quantities and BOQ")
    p_qty.add_argument("file")
    p_qty.add_argument("--csv", default=None)
    p_qty.add_argument("--json", action="store_true")
    p_qty.set_defaults(func=_cmd_quantities)

    p_patch = sub.add_parser("patch", help="Preview, apply, or autofix via Compact Patch DSL or .archpatch.json")
    psub = p_patch.add_subparsers(dest="patch_cmd", required=True)
    for pc in ("preview", "apply"):
        pp = psub.add_parser(pc)
        pp.add_argument("file")
        pp.add_argument("patch_file")
        pp.set_defaults(func=_cmd_patch)
    paf = psub.add_parser("autofix")
    paf.add_argument("file")
    paf.add_argument("--write", action="store_true")
    paf.set_defaults(func=_cmd_patch)

    p_fmt = sub.add_parser("fmt", help="Format a .arch file canonically while preserving comments")
    p_fmt.add_argument("file")
    p_fmt.add_argument("--write", action="store_true")
    p_fmt.set_defaults(func=_cmd_fmt)

    p_lsp = sub.add_parser("lsp", help="Start the ArchLang JSON-RPC 2.0 Language Server")
    p_lsp.set_defaults(func=_cmd_lsp)

    p_serve = sub.add_parser("serve", help="Start live-editable local ArchStudio HTTP server")
    p_serve.add_argument("file")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.set_defaults(func=_cmd_serve)

    p_mcp = sub.add_parser("mcp", help="Start MCP-compatible JSON-RPC 2.0 AI tool server over stdio")
    p_mcp.set_defaults(func=_cmd_mcp)

    p_scen = sub.add_parser("scenarios", help="Compare IS-1200 / CPWD wall-material BOQ scenarios (INR)")
    p_scen.add_argument("file")
    p_scen.add_argument("--json", action="store_true")
    p_scen.set_defaults(func=_cmd_scenarios)

    p_eng = sub.add_parser("engineer", help="Run conceptual structure, plumbing, electrical, and fire/emergency pre-checks")
    p_eng.add_argument("file")
    p_eng.add_argument("--json", action="store_true")
    p_eng.set_defaults(func=_cmd_engineer)

    p_clash = sub.add_parser("clash", help="Run 2.5D/3D swept clash detection with actionable fix_hints")
    p_clash.add_argument("file")
    p_clash.add_argument("--json", action="store_true")
    p_clash.add_argument("--strict", action="store_true", help="Exit 3 if any clash ERROR is found (for CI)")
    p_clash.set_defaults(func=_cmd_clash)

    p_ana = sub.add_parser("analytical", help="Export ETABS/OpenSees-ready centerline structural stick model JSON")
    p_ana.add_argument("file")
    p_ana.add_argument("-o", "--out")
    p_ana.set_defaults(func=_cmd_analytical)

    p_idxf = sub.add_parser("import-dxf", help="Import ASCII DXF (BLOCKS/ARC/AIA layers) into structured .arch source")
    p_idxf.add_argument("dxf_file")
    p_idxf.add_argument("-o", "--out")
    p_idxf.add_argument("--name")
    p_idxf.set_defaults(func=_cmd_import_dxf)

    p_iifc = sub.add_parser("import-ifc", help="Import IFC4 / IFC4X3_ADD2 STEP file into structured .arch source")
    p_iifc.add_argument("ifc_file")
    p_iifc.add_argument("-o", "--out")
    p_iifc.add_argument("--name")
    p_iifc.set_defaults(func=_cmd_import_ifc)

    p_vifc = sub.add_parser("validate-ifc", help="Validate IFC4 / IFC4X3_ADD2 EXPRESS arity, GlobalIds, voids, and spatial tree")
    p_vifc.add_argument("ifc_file")
    p_vifc.add_argument("--json", action="store_true")
    p_vifc.set_defaults(func=_cmd_validate_ifc)

    p_sheets = sub.add_parser("sheets", help="Export multi-sheet vector PDF drawing set (A4/A3/A2/A1, grid bubbles, views)")
    p_sheets.add_argument("file")
    p_sheets.add_argument("-o", "--out", required=True)
    p_sheets.add_argument("--scale", type=float, default=100.0)
    p_sheets.add_argument("--paper", default="A4", choices=["A4", "A3", "A2", "A1"])
    p_sheets.add_argument("--include-views", action="store_true", help="Append A-ELV elevation and A-SEC section sheets")
    p_sheets.set_defaults(func=_cmd_sheets)

    p_csv = sub.add_parser("boq-csv", help="Export per-line BOQ takeoff (with category) as CSV")
    p_csv.add_argument("file")
    p_csv.add_argument("-o", "--out")
    p_csv.set_defaults(func=_cmd_boq_csv)

    p_xlsx = sub.add_parser("boq-xlsx", help="Export detailed IS-1200 / CPWD DSR multi-tab Excel (.xlsx) BOQ with live formulas")
    p_xlsx.add_argument("file")
    p_xlsx.add_argument("-o", "--out", required=True)
    p_xlsx.add_argument("--json", action="store_true")
    p_xlsx.set_defaults(func=_cmd_boq_xlsx)

    p_egr = sub.add_parser("egress", help="Run obstacle-avoiding Dijkstra walking-path egress & accessibility checks")
    p_egr.add_argument("file")
    p_egr.add_argument("--json", action="store_true")
    p_egr.set_defaults(func=_cmd_egress)

    p_topo = sub.add_parser("topology", help="Analyze planar wall-network enclosed cells & shared-wall duplicates")
    p_topo.add_argument("file")
    p_topo.add_argument("--json", action="store_true")
    p_topo.set_defaults(func=_cmd_topology)

    p_fea = sub.add_parser("fea", help="Run 3D 12-DOF space-frame FEA + IS 1893 soft-storey check or export OpenSeesPy/ETABS")
    p_fea.add_argument("file")
    p_fea.add_argument("--zone", default="V", choices=["II", "III", "IV", "V"])
    p_fea.add_argument("--format", default="json", choices=["json", "opensees", "e2k"])
    p_fea.add_argument("-o", "--out")
    p_fea.set_defaults(func=_cmd_fea)

    p_clim = sub.add_parser("climate", help="Run Eco-Niwas Samhita / ECBC solar WWR & RETV envelope solver")
    p_clim.add_argument("file")
    p_clim.add_argument("--zone", default="composite")
    p_clim.add_argument("--chajja-mm", type=float, default=600.0)
    p_clim.add_argument("--json", action="store_true")
    p_clim.set_defaults(func=_cmd_climate)

    p_watch = sub.add_parser("watch", help="Watch an .arch file and re-run check/clash/engineer on save")
    p_watch.add_argument("file")
    p_watch.add_argument("--once", action="store_true")
    p_watch.add_argument("--interval", type=float, default=0.8)
    p_watch.set_defaults(func=_cmd_watch)

    args = parser.parse_args(argv)
    return int(args.func(args))


def _cmd_engineer(args: argparse.Namespace) -> int:
    from .engineering import evaluate_engineering

    _, _, model, _, _, diags = _compile_file(Path(args.file))
    if diags.has_errors():
        _print_diags(diags, as_json=args.json)
        return diags.exit_code()
    rep = evaluate_engineering(model)
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        s = rep["summary"]
        print(
            f"Engineering Pre-Check (Conceptual Only): footings={s['footings']} | cols={s['columns']} | "
            f"water={s['water_storage_litres']:.0f}L (demand ~{s['estimated_daily_demand_litres']:.0f}L/day) | "
            f"load={s['connected_load_kw']:.2f}kW (~{s['estimated_demand_kw_65pct']:.2f}kW @ 0.65) | "
            f"fire_devices={s['fire_devices']}"
        )
        for f in rep["findings"]:
            print(f"  [{f['status']:13s}] {f['code']} ({f['discipline']}): {f['message']}")
    return ExitCode.SUCCESS


def _cmd_serve(args: argparse.Namespace) -> int:
    from .studio_server import create_studio_server

    arch_path = Path(args.file)
    if not arch_path.is_file():
        print(f"File not found: {arch_path}", file=sys.stderr)
        return ExitCode.IO_ERROR
    srv = create_studio_server(arch_path, host=args.host, port=args.port)
    print(f"ArchStudio live server running at http://{args.host}:{args.port} (editing {arch_path})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return ExitCode.SUCCESS


def _cmd_mcp(args: argparse.Namespace) -> int:
    from .mcp_server import run_stdio_mcp_server

    return run_stdio_mcp_server()


def _cmd_scenarios(args: argparse.Namespace) -> int:
    from .cost_scenarios import compare_cost_scenarios

    _, _, model, pgeoms, _, diags = _compile_file(Path(args.file))
    if diags.blocks_export() or not pgeoms:
        _print_diags(diags, as_json=args.json)
        return diags.exit_code()
    qrep = compute_quantities(model, pgeoms[0], diags)
    out = compare_cost_scenarios(qrep)
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print(f"BOQ Scenarios ({out['region']}):")
        for sc in out["scenarios"]:
            print(
                f"  - {sc['label']}: INR {sc['grand_total_inr']:,.2f} "
                f"(base={sc['base_material_inr']:,.2f}, waste={sc['wastage_inr']:,.2f}, "
                f"labour={sc['labour_inr']:,.2f}, GST={sc['gst_inr']:,.2f}, cont={sc['contingency_inr']:,.2f})"
            )
    return ExitCode.SUCCESS


def _cmd_clash(args: argparse.Namespace) -> int:
    from .clash import detect_clashes

    _, _, model, pgeoms, _, diags = _compile_file(Path(args.file))
    if diags.blocks_export() or not pgeoms:
        _print_diags(diags, as_json=args.json)
        return diags.exit_code()
    rep = detect_clashes(pgeoms[0], model)
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        s = rep["summary"]
        print(
            f"Clash Detection ({rep['project']}): {s['total']} findings "
            f"({s['errors']} errors, {s['warnings']} warnings, {s.get('info', 0)} info "
            f"across {s['levels_checked']} levels)"
        )
        for f in rep["findings"]:
            print(f"  [{f['severity']:7s}] {f['code']} ({f['level']}): {f['message']}")
    if getattr(args, "strict", False) and rep["summary"]["errors"]:
        return ExitCode.INVALID_MODEL
    return ExitCode.SUCCESS


def _cmd_analytical(args: argparse.Namespace) -> int:
    from .export_analytical import export_analytical_json

    _, _, model, pgeoms, _, diags = _compile_file(Path(args.file))
    if diags.blocks_export() or not pgeoms:
        _print_diags(diags, as_json=False)
        return diags.exit_code()
    out_json = export_analytical_json(pgeoms[0], model)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(out_json, encoding="utf-8")
        print(f"Wrote analytical model to {out_path}")
    else:
        print(out_json, end="")
    return ExitCode.SUCCESS


def _cmd_import_dxf(args: argparse.Namespace) -> int:
    from .import_dxf import import_dxf_file

    src_path = Path(args.dxf_file)
    if not src_path.is_file():
        print(f"File not found: {src_path}", file=sys.stderr)
        return ExitCode.IO_ERROR
    arch_src = import_dxf_file(src_path, args.name)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(arch_src, encoding="utf-8")
        print(f"Wrote starter ArchLang file to {out_path}")
    else:
        print(arch_src, end="")
    return ExitCode.SUCCESS


def _cmd_sheets(args: argparse.Namespace) -> int:
    from .export_sheets import export_drawing_set_pdf

    _, _, _, pgeoms, _, diags = _compile_file(Path(args.file))
    if diags.blocks_export() or not pgeoms:
        _print_diags(diags, as_json=False)
        return diags.exit_code()
    pdf_bytes = export_drawing_set_pdf(
        pgeoms[0],
        scale_denom=args.scale,
        paper=getattr(args, "paper", "A4") or "A4",
        include_views=bool(getattr(args, "include_views", False)),
    )
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(pdf_bytes)
    print(f"Wrote multi-sheet drawing set PDF ({len(pdf_bytes)} bytes) to {out_path}")
    return ExitCode.SUCCESS


def _cmd_import_ifc(args: argparse.Namespace) -> int:
    from .import_ifc import import_ifc_file

    src_path = Path(args.ifc_file)
    if not src_path.is_file():
        print(f"File not found: {src_path}", file=sys.stderr)
        return ExitCode.IO_ERROR
    arch_src = import_ifc_file(src_path, args.name)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(arch_src, encoding="utf-8")
        print(f"Imported IFC -> {out_path}")
    else:
        print(arch_src, end="")
    return ExitCode.SUCCESS


def _cmd_validate_ifc(args: argparse.Namespace) -> int:
    from .validate_ifc import validate_ifc_step

    src_path = Path(args.ifc_file)
    if not src_path.is_file():
        print(f"File not found: {src_path}", file=sys.stderr)
        return ExitCode.IO_ERROR
    rep = validate_ifc_step(src_path.read_text(encoding="utf-8", errors="replace"))
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        status = "VALID" if rep["ok"] else "INVALID"
        print(
            f"IFC Validation [{status}]: schema={rep['schema']} entities={rep['entity_count']} "
            f"unique_guids={rep['unique_guids']} errors={len(rep['errors'])}"
        )
        for err in rep["errors"]:
            print(f"  [ERROR] {err}", file=sys.stderr)
    return ExitCode.SUCCESS if rep["ok"] else ExitCode.INVALID_MODEL


def _cmd_boq_csv(args: argparse.Namespace) -> int:
    from .cost_csv import export_boq_csv

    _, _, model, pgeoms, _, diags = _compile_file(Path(args.file))
    if diags.blocks_export() or not pgeoms:
        _print_diags(diags, as_json=False)
        return diags.exit_code()
    qrep = compute_quantities(model, pgeoms[0], diags)
    csv_text = export_boq_csv(qrep)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(csv_text, encoding="utf-8")
        print(f"Wrote BOQ CSV to {out_path}")
    else:
        print(csv_text, end="")
    return ExitCode.SUCCESS


def _cmd_boq_xlsx(args: argparse.Namespace) -> int:
    from .cost_is1200 import compute_is1200_boq
    from .export_xlsx import export_boq_xlsx

    _, _, model, pgeoms, _, diags = _compile_file(Path(args.file))
    if diags.blocks_export() or not pgeoms:
        _print_diags(diags, as_json=args.json)
        return diags.exit_code()
    boq = compute_is1200_boq(model, pgeoms[0], diags)
    xlsx_bytes = export_boq_xlsx(boq)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(xlsx_bytes)
    if args.json:
        print(json.dumps(boq.to_dict(), indent=2))
    else:
        print(
            f"Wrote IS-1200 / CPWD DSR Excel BOQ ({len(boq.lines)} items, "
            f"Grand Total INR {boq.grand_total_inr:,.2f}) -> {out_path}"
        )
    return ExitCode.SUCCESS


def _cmd_egress(args: argparse.Namespace) -> int:
    from .egress import evaluate_project_egress

    _, _, _, pgeoms, _, diags = _compile_file(Path(args.file))
    if diags.blocks_export() or not pgeoms:
        _print_diags(diags, as_json=args.json)
        return diags.exit_code()
    rep = evaluate_project_egress(pgeoms[0])
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        s = rep["summary"]
        print(
            f"Walking Egress ({rep['project']}): max_walk={s['max_walking_distance_m']:.2f} m | "
            f"trapped_rooms={s['trapped_room_count']} | dead_end_corridors={s['dead_end_corridor_count']} | "
            f"accessibility_warnings={s['accessibility_issue_count']}"
        )
    return ExitCode.SUCCESS


def _cmd_topology(args: argparse.Namespace) -> int:
    from .topology import analyze_project_topology

    _, _, _, pgeoms, _, diags = _compile_file(Path(args.file))
    if diags.blocks_export() or not pgeoms:
        _print_diags(diags, as_json=args.json)
        return diags.exit_code()
    rep = analyze_project_topology(pgeoms[0])
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        s = rep["summary"]
        print(
            f"Planar Wall Topology ({rep['project']}): enclosed_cells={s['total_enclosed_cells']} | "
            f"duplicate_partitions={s['duplicate_partitions']} | door_portals={s['door_portals']}"
        )
    return ExitCode.SUCCESS


def _cmd_fea(args: argparse.Namespace) -> int:
    from .fea import export_etabs_e2k, export_opensees_script, run_space_frame_fea

    _, _, model, pgeoms, _, diags = _compile_file(Path(args.file))
    if diags.blocks_export() or not pgeoms:
        _print_diags(diags, as_json=False)
        return diags.exit_code()
    pg = pgeoms[0]
    fmt = args.format.lower()
    if fmt == "opensees":
        text = export_opensees_script(pg, model=model)
    elif fmt == "e2k":
        text = export_etabs_e2k(pg, model=model)
    else:
        text = json.dumps(run_space_frame_fea(pg, model=model, seismic_zone=args.zone), indent=2) + "\n"
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8")
        print(f"Wrote FEA ({fmt}) -> {out_path}")
    else:
        print(text, end="")
    return ExitCode.SUCCESS


def _cmd_climate(args: argparse.Namespace) -> int:
    from .climate import evaluate_climate_envelope

    _, _, _, pgeoms, _, diags = _compile_file(Path(args.file))
    if diags.blocks_export() or not pgeoms:
        _print_diags(diags, as_json=args.json)
        return diags.exit_code()
    rep = evaluate_climate_envelope(
        pgeoms[0],
        climate_zone=args.zone,
        default_chajja_mm=args.chajja_mm,
    )
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        s = rep["summary"]
        print(
            f"Climate & Solar Envelope ({rep['climate_zone_label']}): WWR={s['wwr_pct']:.1f}% | "
            f"RETV={s['retv_w_m2']:.2f} W/m2 (limit {s['retv_limit_w_m2']:.1f} W/m2, "
            f"{'PASS' if s['retv_compliant'] else 'EXCEEDS'})"
        )
    return ExitCode.SUCCESS


def _cmd_watch(args: argparse.Namespace) -> int:
    import time

    from .clash import detect_clashes
    from .engineering import evaluate_engineering

    target = Path(args.file)
    if not target.is_file():
        print(f"File not found: {target}", file=sys.stderr)
        return ExitCode.IO_ERROR

    def run_pass() -> None:
        _, _, model, pgeoms, _, diags = _compile_file(target)
        errs = sum(1 for d in diags.items if d.severity.value == "error")
        warns = sum(1 for d in diags.items if d.severity.value == "warning")
        if pgeoms and not diags.blocks_export():
            cs = detect_clashes(pgeoms[0], model)["summary"]
            clash_txt = f"clash_errors={cs['errors']} clash_warnings={cs['warnings']}"
        else:
            clash_txt = "clash=skipped"
        eng_n = len(evaluate_engineering(model)["findings"]) if not diags.has_errors() else 0
        print(f"[watch] {target.name}: errors={errs} warnings={warns} {clash_txt} eng_findings={eng_n}", flush=True)

    run_pass()
    if args.once:
        return ExitCode.SUCCESS
    last_mtime = target.stat().st_mtime
    try:
        while True:
            time.sleep(max(0.2, args.interval))
            if target.exists():
                cur = target.stat().st_mtime
                if cur != last_mtime:
                    last_mtime = cur
                    run_pass()
    except KeyboardInterrupt:
        pass
    return ExitCode.SUCCESS


if __name__ == "__main__":
    sys.exit(main())
