"""Conceptual multi-discipline clash detection for ArchLang (`arch clash`).

Checks are plan-based (2D footprint overlap) with vertical (Z) filtering wherever
the model carries height information:

  CLASH-STR-01  column footprint vs wall opening (door/window)       ERROR
  CLASH-ARC-01  column footprint vs furniture                         WARNING
  CLASH-STR-02  column footprint vs stair footprint                   WARNING
  CLASH-ELC-01  electrical panel located inside a wet room            ERROR
  CLASH-PLB-01  plumbing run vs beam (Z-checked when `elevation` set) WARNING / INFO
  CLASH-PLB-02  plumbing run vs footing (Z-checked)                   WARNING / INFO

Geometry conventions (same as geom2d): column/room/footing `origin` is the
rectangle's min corner; beam `elevation` is the beam soffit relative to its level;
plumbing `elevation` is the pipe centreline relative to its level; footing
`elevation` is the top of footing relative to its level (default -1500 mm).

When a plumbing run has no `elevation`, a plan crossing cannot be confirmed as a
clash and is reported as INFO ("vertical separation unknown").
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

from shapely.geometry import LineString, Point, box

from .geom2d import LevelGeom, ProjectGeom
from .sema import SemanticModel
from .units import DimKind, Quantity

DEFAULT_FOOTING_TOP_MM = -1500.0


@dataclass
class ClashFinding:
    code: str
    severity: str  # "ERROR" | "WARNING" | "INFO"
    disciplines: tuple[str, str]
    level: str
    elements: tuple[str, str]
    message: str
    overlap_mm: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["disciplines"] = list(self.disciplines)
        d["elements"] = list(self.elements)
        d["overlap_mm"] = round(self.overlap_mm, 1)
        return d


def _qty_mm(val: Any, default: float | None = 0.0) -> float | None:
    if isinstance(val, Quantity) and val.kind == DimKind.LENGTH:
        return val.to_mm()
    return default


def _point2(val: Any) -> tuple[float, float] | None:
    if isinstance(val, tuple) and len(val) >= 2:
        x = _qty_mm(val[0], None)
        y = _qty_mm(val[1], None)
        if x is not None and y is not None:
            return (x, y)
    return None


def _box_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float], tol_mm: float) -> float:
    ox = min(a[2], b[2]) - max(a[0], b[0])
    oy = min(a[3], b[3]) - max(a[1], b[1])
    if ox > tol_mm and oy > tol_mm:
        return min(ox, oy)
    return 0.0


def _wall_opening_box(w: Any, op: Any) -> tuple[float, float, float, float]:
    dx = w.end_mm[0] - w.start_mm[0]
    dy = w.end_mm[1] - w.start_mm[1]
    length = math.hypot(dx, dy) or 1.0
    ux, uy = dx / length, dy / length
    nx, ny = -uy, ux
    if w.alignment == "left":
        c_off = w.thickness_mm / 2.0
    elif w.alignment == "right":
        c_off = -w.thickness_mm / 2.0
    else:
        c_off = 0.0
    half_t = w.thickness_mm / 2.0
    xs: list[float] = []
    ys: list[float] = []
    for along in (op.offset_mm, op.offset_mm + op.width_mm):
        bx = w.start_mm[0] + ux * along + nx * c_off
        by = w.start_mm[1] + uy * along + ny * c_off
        for s in (half_t, -half_t):
            xs.append(bx + nx * s)
            ys.append(by + ny * s)
    return (min(xs), min(ys), max(xs), max(ys))


def _z_overlap(a0: float, a1: float, b0: float, b1: float) -> bool:
    return min(a1, b1) - max(a0, b0) > 1.0


def _check_level_clashes(lvl: LevelGeom, model_lvl: Any | None, findings: list[ClashFinding]) -> None:
    col_boxes = [(c.name, c.polygon.bounds) for c in lvl.columns]

    # 1. Column vs wall opening
    for w in lvl.walls:
        for op in w.openings:
            obox = _wall_opening_box(w, op)
            for cname, cbox in col_boxes:
                ov = _box_overlap(cbox, obox, tol_mm=5.0)
                if ov > 0:
                    findings.append(ClashFinding(
                        "CLASH-STR-01", "ERROR", ("structure", "architecture"), lvl.name,
                        (cname, f"{w.name}.{op.name}"),
                        f"Column '{cname}' clashes with {op.kind} '{w.name}.{op.name}' ({ov:.0f} mm overlap).",
                        ov,
                    ))

    # 2. Column vs furniture
    for f in lvl.furniture:
        for cname, cbox in col_boxes:
            ov = _box_overlap(cbox, f.polygon.bounds, tol_mm=15.0)
            if ov > 0 and box(*cbox).intersects(f.polygon):
                findings.append(ClashFinding(
                    "CLASH-ARC-01", "WARNING", ("structure", "furniture"), lvl.name, (cname, f.name),
                    f"Column '{cname}' overlaps furniture '{f.name}' ({ov:.0f} mm).", ov,
                ))

    # 3. Column vs stair
    for st in lvl.stairs:
        for cname, cbox in col_boxes:
            inter = box(*cbox).intersection(st.polygon)
            if inter.area > 20.0 * 20.0:
                ov = min(inter.bounds[2] - inter.bounds[0], inter.bounds[3] - inter.bounds[1])
                findings.append(ClashFinding(
                    "CLASH-STR-02", "WARNING", ("structure", "circulation"), lvl.name, (cname, st.name),
                    f"Column '{cname}' intrudes into stair '{st.name}' ({ov:.0f} mm).", ov,
                ))

    if model_lvl is None:
        return

    # 4. Electrical panel inside a wet room
    wet_uses = {"bathroom", "toilet", "kitchen", "utility"}
    dry_utility_tokens = ("elec", "panel", "meter")
    wet_rooms = [
        r for r in lvl.rooms
        if str(r.use).lower() in wet_uses
        and not (str(r.use).lower() == "utility" and any(tok in r.name.lower() for tok in dry_utility_tokens))
    ]
    footings = [c for c in model_lvl.children if c.kind == "footing"]

    for child in model_lvl.children:
        if child.kind == "elec_panel":
            pt = _point2(child.properties.get("origin"))
            if pt is None:
                continue
            p = Point(pt)
            for r in wet_rooms:
                if r.polygon.contains(p):
                    findings.append(ClashFinding(
                        "CLASH-ELC-01", "ERROR", ("electrical", "architecture"), lvl.name, (child.name, r.name),
                        f"Electrical panel '{child.name}' is located inside wet room '{r.name}' ({r.use}).",
                    ))

        elif child.kind == "plumbing_run":
            p1 = _point2(child.properties.get("start"))
            p2 = _point2(child.properties.get("end"))
            if not (p1 and p2):
                continue
            dia = _qty_mm(child.properties.get("diameter"), 75.0) or 75.0
            pipe_z = _qty_mm(child.properties.get("elevation"), None)
            pipe_plan = LineString([p1, p2]).buffer(dia / 2.0) if p1 != p2 else Point(p1).buffer(dia / 2.0)

            for bm in lvl.beams:
                if not pipe_plan.intersects(bm.footprint):
                    continue
                if pipe_z is None:
                    findings.append(ClashFinding(
                        "CLASH-PLB-01", "INFO", ("plumbing", "structure"), lvl.name, (child.name, bm.name),
                        f"Plumbing run '{child.name}' crosses beam '{bm.name}' in plan; vertical separation unknown (set `elevation`).",
                    ))
                elif _z_overlap(pipe_z - dia / 2, pipe_z + dia / 2, bm.elevation_mm, bm.elevation_mm + bm.depth_mm):
                    findings.append(ClashFinding(
                        "CLASH-PLB-01", "WARNING", ("plumbing", "structure"), lvl.name, (child.name, bm.name),
                        f"Plumbing run '{child.name}' (z={pipe_z:.0f} mm) passes through beam '{bm.name}' "
                        f"(z={bm.elevation_mm:.0f}-{bm.elevation_mm + bm.depth_mm:.0f} mm); sleeve or re-route required.",
                    ))

            for ftn in footings:
                forig = _point2(ftn.properties.get("origin"))
                fsize = ftn.properties.get("size")
                if not forig or not (isinstance(fsize, tuple) and len(fsize) >= 2):
                    continue
                fw, fd = _qty_mm(fsize[0]) or 0.0, _qty_mm(fsize[1]) or 0.0
                if not pipe_plan.intersects(box(forig[0], forig[1], forig[0] + fw, forig[1] + fd)):
                    continue
                f_top = _qty_mm(ftn.properties.get("elevation"), DEFAULT_FOOTING_TOP_MM)
                f_bot = f_top - (_qty_mm(ftn.properties.get("depth"), 450.0) or 450.0)
                if pipe_z is None:
                    findings.append(ClashFinding(
                        "CLASH-PLB-02", "INFO", ("plumbing", "structure"), lvl.name, (child.name, ftn.name),
                        f"Plumbing run '{child.name}' crosses footing '{ftn.name}' in plan; vertical separation unknown (set `elevation`).",
                    ))
                elif _z_overlap(pipe_z - dia / 2, pipe_z + dia / 2, f_bot, f_top):
                    findings.append(ClashFinding(
                        "CLASH-PLB-02", "WARNING", ("plumbing", "structure"), lvl.name, (child.name, ftn.name),
                        f"Plumbing run '{child.name}' (z={pipe_z:.0f} mm) passes through footing '{ftn.name}' "
                        f"(z={f_bot:.0f} to {f_top:.0f} mm).",
                    ))


def detect_clashes(pgeom: ProjectGeom, model: SemanticModel | None = None) -> dict[str, Any]:
    """Run conceptual multi-discipline clash detection across all levels of a project."""
    findings: list[ClashFinding] = []
    model_levels: dict[str, Any] = {}
    if model is not None:
        for e in model.by_uid.values():
            if e.kind == "level":
                model_levels[e.name] = e

    for lvl in pgeom.levels:
        _check_level_clashes(lvl, model_levels.get(lvl.name), findings)

    return {
        "schema": "archclash/0.2",
        "project": pgeom.project_name,
        "method": "2D plan footprint overlap with Z filtering where heights are modelled",
        "summary": {
            "total": len(findings),
            "errors": sum(1 for f in findings if f.severity == "ERROR"),
            "warnings": sum(1 for f in findings if f.severity == "WARNING"),
            "info": sum(1 for f in findings if f.severity == "INFO"),
            "levels_checked": len(pgeom.levels),
        },
        "findings": [f.to_dict() for f in findings],
    }
