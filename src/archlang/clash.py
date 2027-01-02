"""Multi-discipline 2.5D / 3D swept-envelope clash detection & spatial fix hints (`arch clash`).

Performs plan-footprint and 3D vertical / inclined-plane clash checks across
structure, architecture, circulation, furniture, plumbing, and electrical, and
attaches deterministic `fix_hints` (conflict-free intervals + ready-to-apply
compact patch commands) so AI agents and ArchStudio users can repair clashes in
one step:

  CLASH-STR-01  column footprint vs wall opening (door/window)         ERROR
  CLASH-ARC-01  column footprint vs furniture                           WARNING
  CLASH-STR-02  column footprint vs stair footprint                     WARNING
  CLASH-STR-03  3D inclined stair flight vs upper slab (<2100mm headrm) ERROR
  CLASH-STR-04  3D inclined stair flight vs beam (<2100mm headroom)     ERROR / WARNING
  CLASH-STR-05  beam soffit intruding into door/window clear height     WARNING
  CLASH-ARC-02  wall cutting across open stair flight                   WARNING
  CLASH-ARC-03  duplicate collinear overlapping partition walls         WARNING
  CLASH-ELC-01  electrical panel located inside a wet room              ERROR
  CLASH-PLB-01  plumbing run vs beam (Z-checked when `elevation` set)   WARNING / INFO
  CLASH-PLB-02  plumbing run vs footing (Z-checked)                     WARNING / INFO
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

from shapely.affinity import rotate, translate
from shapely.geometry import LineString, Point, Polygon, box

from .geom2d import LevelGeom, ProjectGeom, StairGeom, WallGeom
from .sema import SemanticModel
from .topology import detect_duplicate_shared_walls
from .units import DimKind, Quantity

DEFAULT_FOOTING_TOP_MM = -1500.0
MIN_STAIR_HEADROOM_MM = 2100.0


@dataclass
class ClashFinding:
    code: str
    severity: str  # "ERROR" | "WARNING" | "INFO"
    disciplines: tuple[str, str]
    level: str
    elements: tuple[str, str]
    message: str
    overlap_mm: float = 0.0
    fix_hints: list[dict[str, Any]] = field(default_factory=list)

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


def _subtract_intervals(
    total_start: float,
    total_end: float,
    blocked: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    segs = sorted((max(total_start, a), min(total_end, b)) for a, b in blocked if b > a)
    free: list[tuple[float, float]] = []
    cur = total_start
    for a, b in segs:
        if a > cur + 1e-3:
            free.append((cur, a))
        cur = max(cur, b)
    if total_end > cur + 1e-3:
        free.append((cur, total_end))
    return free


def _compute_opening_fix_hint(
    lvl: LevelGeom,
    w: WallGeom,
    op: Any,
    margin_mm: float = 50.0,
) -> list[dict[str, Any]]:
    """Compute exact clash-free `offset` ranges on wall `w` for opening `op`."""
    dx = w.end_mm[0] - w.start_mm[0]
    dy = w.end_mm[1] - w.start_mm[1]
    wlen = math.hypot(dx, dy)
    if wlen <= op.width_mm:
        return []
    ux, uy = dx / wlen, dy / wlen
    blocked: list[tuple[float, float]] = []
    wall_buf = w.footprint.buffer(6.0)
    for col in lvl.columns:
        if not col.polygon.intersects(wall_buf):
            continue
        ts = [
            (vx - w.start_mm[0]) * ux + (vy - w.start_mm[1]) * uy
            for vx, vy in col.polygon.exterior.coords
        ]
        blocked.append((min(ts) - margin_mm, max(ts) + margin_mm))
    for sib in w.openings:
        if sib.uid == op.uid:
            continue
        blocked.append((sib.offset_mm - margin_mm, sib.offset_mm + sib.width_mm + margin_mm))

    free_segments = _subtract_intervals(margin_mm, wlen - margin_mm, blocked)
    feasible_offsets: list[list[float]] = []
    best_offset: float | None = None
    best_delta = float("inf")
    for a, b in free_segments:
        max_off = b - op.width_mm
        if max_off >= a - 1e-3:
            lo = round(a, 1)
            hi = round(max(a, max_off), 1)
            feasible_offsets.append([lo, hi])
            cand = min(max(op.offset_mm, lo), hi)
            if abs(cand - op.offset_mm) < best_delta:
                best_delta = abs(cand - op.offset_mm)
                best_offset = round(cand)
    if not feasible_offsets or best_offset is None:
        return []
    target = f"{lvl.name}.{w.name}.{op.name}"
    return [
        {
            "kind": "opening_offset_intervals",
            "target": target,
            "property": "offset",
            "opening_width_mm": round(op.width_mm, 1),
            "feasible_offset_ranges_mm": feasible_offsets,
            "recommended_offset_mm": best_offset,
            "suggested_patch": f"set {target}.offset = {best_offset}mm;",
        }
    ]


def _stair_slice_polygons(st: StairGeom, n_slices: int = 20) -> list[tuple[Polygon, float, float]]:
    """Discretize inclined 3D stair flight into (plan_slice_poly, z_tread_low, z_tread_high) in level-local Z."""
    slices: list[tuple[Polygon, float, float]] = []
    if st.run_mm <= 1.0 or st.width_mm <= 1.0:
        return slices
    step_dx = st.run_mm / n_slices
    for i in range(n_slices):
        x0 = i * step_dx
        x1 = (i + 1) * step_dx
        local = Polygon([(x0, 0.0), (x1, 0.0), (x1, st.width_mm), (x0, st.width_mm)])
        if abs(st.rotation_deg) > 1e-9:
            local = rotate(local, st.rotation_deg, origin=(0.0, 0.0), use_radians=False)
        poly = translate(local, xoff=st.origin_mm[0], yoff=st.origin_mm[1])
        z0 = (i / n_slices) * st.rise_mm
        z1 = ((i + 1) / n_slices) * st.rise_mm
        slices.append((poly, z0, z1))
    return slices


def _check_level_clashes(
    lvl: LevelGeom,
    upper_lvl: LevelGeom | None,
    model_lvl: Any | None,
    findings: list[ClashFinding],
) -> None:
    col_boxes = [(c.name, c.polygon.bounds) for c in lvl.columns]

    # 1. Column vs wall opening (+ conflict-free offset interval hints)
    for w in lvl.walls:
        for op in w.openings:
            obox = _wall_opening_box(w, op)
            for cname, cbox in col_boxes:
                ov = _box_overlap(cbox, obox, tol_mm=5.0)
                if ov > 0:
                    hints = _compute_opening_fix_hint(lvl, w, op)
                    findings.append(
                        ClashFinding(
                            "CLASH-STR-01",
                            "ERROR",
                            ("structure", "architecture"),
                            lvl.name,
                            (cname, f"{w.name}.{op.name}"),
                            f"Column '{cname}' clashes with {op.kind} '{w.name}.{op.name}' ({ov:.0f} mm overlap).",
                            ov,
                            hints,
                        )
                    )

    # 2. Column vs furniture
    for f in lvl.furniture:
        for cname, cbox in col_boxes:
            ov = _box_overlap(cbox, f.polygon.bounds, tol_mm=15.0)
            if ov > 0 and box(*cbox).intersects(f.polygon):
                dx = (cbox[2] - f.polygon.bounds[0]) + 50.0
                nx = round(f.origin_mm[0] + dx)
                ny = round(f.origin_mm[1])
                findings.append(
                    ClashFinding(
                        "CLASH-ARC-01",
                        "WARNING",
                        ("structure", "furniture"),
                        lvl.name,
                        (cname, f.name),
                        f"Column '{cname}' overlaps furniture '{f.name}' ({ov:.0f} mm).",
                        ov,
                        [
                            {
                                "kind": "move_furniture",
                                "target": f"{lvl.name}.{f.name}",
                                "property": "origin",
                                "suggested_patch": f"set {lvl.name}.{f.name}.origin = ({nx}mm, {ny}mm);",
                            }
                        ],
                    )
                )

    # 3. Column vs stair
    for st in lvl.stairs:
        for cname, cbox in col_boxes:
            inter = box(*cbox).intersection(st.polygon)
            if inter.area > 20.0 * 20.0:
                ov = min(inter.bounds[2] - inter.bounds[0], inter.bounds[3] - inter.bounds[1])
                ny = round(cbox[3] + 50.0)
                nx = round(st.origin_mm[0])
                findings.append(
                    ClashFinding(
                        "CLASH-STR-02",
                        "WARNING",
                        ("structure", "circulation"),
                        lvl.name,
                        (cname, st.name),
                        f"Column '{cname}' intrudes into stair '{st.name}' ({ov:.0f} mm).",
                        ov,
                        [
                            {
                                "kind": "shift_stair_origin",
                                "target": f"{lvl.name}.{st.name}",
                                "property": "origin",
                                "suggested_patch": f"set {lvl.name}.{st.name}.origin = ({nx}mm, {ny}mm);",
                            }
                        ],
                    )
                )

    # 4. 3D Swept Stair Flight vs Upper Level Slab Headroom (CLASH-STR-03), Beams (CLASH-STR-04), and Walls (CLASH-ARC-02)
    for st in lvl.stairs:
        slices = _stair_slice_polygons(st, n_slices=20)
        # 4a. Stair vs Upper Slab (checks actual slab polygon WITH holes deducted!)
        if upper_lvl is not None and upper_lvl.slabs:
            rel_upper_floor = upper_lvl.elevation_mm - lvl.elevation_mm
            for usl in upper_lvl.slabs:
                # Slab sits at upper_lvl.elevation_mm (top = rel_upper_floor, soffit = rel_upper_floor - thickness)
                slab_soffit = rel_upper_floor - usl.thickness_mm
                min_headroom = float("inf")
                worst_ov = 0.0
                for spoly, _z0, z1 in slices:
                    # Exclude very last landing transition slice (top 5% where stair meets upper slab edge)
                    if z1 >= rel_upper_floor - 80.0:
                        continue
                    inter = spoly.intersection(usl.polygon)
                    if inter.area > 150.0 * 150.0:
                        headroom = slab_soffit - z1
                        if headroom < MIN_STAIR_HEADROOM_MM:
                            min_headroom = min(min_headroom, headroom)
                            worst_ov = max(worst_ov, MIN_STAIR_HEADROOM_MM - headroom)
                if min_headroom < MIN_STAIR_HEADROOM_MM:
                    bx0, by0, bx1, by1 = st.polygon.bounds
                    hole_str = (
                        f"[({round(bx0)}mm, {round(by0)}mm), ({round(bx1)}mm, {round(by0)}mm), "
                        f"({round(bx1)}mm, {round(by1)}mm), ({round(bx0)}mm, {round(by1)}mm)]"
                    )
                    findings.append(
                        ClashFinding(
                            "CLASH-STR-03",
                            "ERROR",
                            ("circulation", "structure"),
                            lvl.name,
                            (st.name, f"{upper_lvl.name}.{usl.name}"),
                            f"Stair '{st.name}' 3D flight has only {min_headroom:.0f} mm clear headroom below upper slab "
                            f"'{upper_lvl.name}.{usl.name}' (< {MIN_STAIR_HEADROOM_MM:.0f} mm minimum; stairwell cutout missing).",
                            worst_ov,
                            [
                                {
                                    "kind": "add_slab_stairwell_hole",
                                    "target": f"{upper_lvl.name}.{usl.name}",
                                    "property": "holes",
                                    "required_cutout_bounds_mm": [round(bx0, 1), round(by0, 1), round(bx1, 1), round(by1, 1)],
                                    "suggested_hole_polygon": hole_str,
                                }
                            ],
                        )
                    )

        # 4b. Stair vs Same-Level Overhead Beams
        for bm in lvl.beams:
            if not bm.footprint.intersects(st.polygon):
                continue
            bm_soffit = bm.elevation_mm
            bm_top = bm.elevation_mm + bm.depth_mm
            min_hr = float("inf")
            direct_hit = False
            for spoly, z0, z1 in slices:
                # Ignore landing beam supporting the top edge of the stair within last 250 mm of run
                if z1 >= st.rise_mm - 180.0:
                    continue
                inter = spoly.intersection(bm.footprint)
                if inter.area > 100.0 * 100.0:
                    if _z_overlap(z0 - 150.0, z1 + 50.0, bm_soffit, bm_top):
                        direct_hit = True
                        min_hr = min(min_hr, bm_soffit - z1)
                    elif bm_soffit >= z1 and (bm_soffit - z1) < MIN_STAIR_HEADROOM_MM:
                        min_hr = min(min_hr, bm_soffit - z1)
            if direct_hit or min_hr < MIN_STAIR_HEADROOM_MM:
                sev = "ERROR" if direct_hit or min_hr < 1500.0 else "WARNING"
                findings.append(
                    ClashFinding(
                        "CLASH-STR-04",
                        sev,
                        ("circulation", "structure"),
                        lvl.name,
                        (st.name, bm.name),
                        f"Stair '{st.name}' 3D flight clashes with beam '{bm.name}' (clear headroom {min_hr:.0f} mm < 2100 mm).",
                        max(0.0, MIN_STAIR_HEADROOM_MM - min_hr),
                    )
                )

        # 4c. Stair vs Interior Walls cutting across open stair flight
        stair_core = st.polygon.buffer(-130.0)
        if not stair_core.is_empty:
            for w in lvl.walls:
                inter = stair_core.intersection(w.footprint)
                if inter.area > 150.0 * 100.0:
                    ov = min(inter.bounds[2] - inter.bounds[0], inter.bounds[3] - inter.bounds[1])
                    findings.append(
                        ClashFinding(
                            "CLASH-ARC-02",
                            "WARNING",
                            ("circulation", "architecture"),
                            lvl.name,
                            (st.name, w.name),
                            f"Wall '{w.name}' cuts across stair flight '{st.name}' ({ov:.0f} mm intrusion).",
                            ov,
                        )
                    )

    # 5. Beam soffit vs Wall Opening clear height (CLASH-STR-05)
    for bm in lvl.beams:
        for w in lvl.walls:
            if not bm.footprint.intersects(w.footprint):
                continue
            for op in w.openings:
                op_top = op.sill_mm + op.height_mm
                if op_top <= bm.elevation_mm + 10.0:
                    continue
                obox = box(*_wall_opening_box(w, op))
                inter = bm.footprint.intersection(obox)
                # Only flag transverse/deep drop beams whose soffit drops into opening clear height (ignore standard flush perimeter lintel beams unless drop > 0 into opening)
                # Wait: only flag if beam elevation was explicitly lowered below opening top AND beam crosses opening significantly, OR if op_top > bm.elevation_mm when beam is NOT collinear perimeter framing?
                # No: even a perimeter beam at soffit 2550mm is ABOVE a 2100mm door (2100 <= 2550) and ABOVE a window (900+1500=2400 <= 2550)!
                # If a window reaches 2700mm while a 450mm beam soffit sits at 2550mm, that IS a real 150mm lintel/beam clash!
                if inter.area > 100.0 * 100.0:
                    drop_ov = op_top - bm.elevation_mm
                    new_h = max(600, round(bm.elevation_mm - op.sill_mm))
                    target = f"{lvl.name}.{w.name}.{op.name}"
                    findings.append(
                        ClashFinding(
                            "CLASH-STR-05",
                            "WARNING",
                            ("structure", "architecture"),
                            lvl.name,
                            (bm.name, f"{w.name}.{op.name}"),
                            f"Beam '{bm.name}' soffit ({bm.elevation_mm:.0f} mm) drops {drop_ov:.0f} mm into {op.kind} "
                            f"'{w.name}.{op.name}' top ({op_top:.0f} mm).",
                            drop_ov,
                            [
                                {
                                    "kind": "reduce_opening_height",
                                    "target": target,
                                    "property": "height",
                                    "recommended_height_mm": new_h,
                                    "suggested_patch": f"set {target}.height = {new_h}mm;",
                                }
                            ],
                        )
                    )

    # 6. Duplicate collinear shared walls (CLASH-ARC-03)
    for dup in detect_duplicate_shared_walls(lvl):
        findings.append(
            ClashFinding(
                "CLASH-ARC-03",
                "WARNING",
                ("architecture", "cost"),
                lvl.name,
                (dup.wall_a, dup.wall_b),
                f"Collinear overlapping walls '{dup.wall_a}' and '{dup.wall_b}' overlap over {dup.overlap_length_mm:.0f} mm "
                f"({dup.overlap_area_m2:.2f} m2); deduplicate shared partition.",
                dup.overlap_length_mm,
                [
                    {
                        "kind": "delete_duplicate_wall",
                        "target": f"{lvl.name}.{dup.wall_b}",
                        "suggested_patch": f"delete {lvl.name}.{dup.wall_b};",
                    }
                ],
            )
        )

    if model_lvl is None:
        return

    # 7. Electrical panel inside a wet room
    wet_uses = {"bathroom", "toilet", "kitchen", "utility"}
    dry_utility_tokens = ("elec", "panel", "meter")
    wet_rooms = [
        r
        for r in lvl.rooms
        if str(r.use).lower() in wet_uses
        and not (str(r.use).lower() == "utility" and any(tok in r.name.lower() for tok in dry_utility_tokens))
    ]
    dry_rooms = [r for r in lvl.rooms if r not in wet_rooms]
    footings = [c for c in model_lvl.children if c.kind == "footing"]

    for child in model_lvl.children:
        if child.kind == "elec_panel":
            pt = _point2(child.properties.get("origin"))
            if pt is None:
                continue
            p = Point(pt)
            for r in wet_rooms:
                if r.polygon.contains(p):
                    hints: list[dict[str, Any]] = []
                    if dry_rooms:
                        nearest_dry = min(
                            dry_rooms,
                            key=lambda dr: math.hypot(dr.centroid_mm[0] - pt[0], dr.centroid_mm[1] - pt[1]),
                        )
                        dx, dy = round(nearest_dry.centroid_mm[0]), round(nearest_dry.centroid_mm[1])
                        hints.append(
                            {
                                "kind": "relocate_panel_to_dry_room",
                                "target": f"{lvl.name}.{child.name}",
                                "property": "origin",
                                "recommended_room": nearest_dry.name,
                                "recommended_origin_mm": [dx, dy],
                                "suggested_patch": f"set {lvl.name}.{child.name}.origin = ({dx}mm, {dy}mm);",
                            }
                        )
                    findings.append(
                        ClashFinding(
                            "CLASH-ELC-01",
                            "ERROR",
                            ("electrical", "architecture"),
                            lvl.name,
                            (child.name, r.name),
                            f"Electrical panel '{child.name}' is located inside wet room '{r.name}' ({r.use}).",
                            0.0,
                            hints,
                        )
                    )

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
                safe_below_z = round(bm.elevation_mm - dia / 2.0 - 50.0)
                hint_bm = [
                    {
                        "kind": "set_pipe_elevation_below_beam",
                        "target": f"{lvl.name}.{child.name}",
                        "property": "elevation",
                        "feasible_z_below_mm": [-1200.0, round(bm.elevation_mm - dia / 2.0 - 10.0, 1)],
                        "recommended_elevation_mm": safe_below_z,
                        "suggested_patch": f"set {lvl.name}.{child.name}.elevation = {safe_below_z}mm;",
                    }
                ]
                if pipe_z is None:
                    findings.append(
                        ClashFinding(
                            "CLASH-PLB-01",
                            "INFO",
                            ("plumbing", "structure"),
                            lvl.name,
                            (child.name, bm.name),
                            f"Plumbing run '{child.name}' crosses beam '{bm.name}' in plan; vertical separation unknown (set `elevation`).",
                            0.0,
                            hint_bm,
                        )
                    )
                elif _z_overlap(pipe_z - dia / 2, pipe_z + dia / 2, bm.elevation_mm, bm.elevation_mm + bm.depth_mm):
                    ov_z = min(pipe_z + dia / 2, bm.elevation_mm + bm.depth_mm) - max(pipe_z - dia / 2, bm.elevation_mm)
                    findings.append(
                        ClashFinding(
                            "CLASH-PLB-01",
                            "WARNING",
                            ("plumbing", "structure"),
                            lvl.name,
                            (child.name, bm.name),
                            f"Plumbing run '{child.name}' (z={pipe_z:.0f} mm) passes through beam '{bm.name}' "
                            f"(z={bm.elevation_mm:.0f}-{bm.elevation_mm + bm.depth_mm:.0f} mm); sleeve or re-route required.",
                            ov_z,
                            hint_bm,
                        )
                    )

            for ftn in footings:
                forig = _point2(ftn.properties.get("origin"))
                fsize = ftn.properties.get("size")
                if not forig or not (isinstance(fsize, tuple) and len(fsize) >= 2):
                    continue
                fw, fd = _qty_mm(fsize[0]) or 0.0, _qty_mm(fsize[1]) or 0.0
                if not pipe_plan.intersects(box(forig[0], forig[1], forig[0] + fw, forig[1] + fd)):
                    continue
                f_top = _qty_mm(ftn.properties.get("elevation"), DEFAULT_FOOTING_TOP_MM) or DEFAULT_FOOTING_TOP_MM
                f_bot = f_top - (_qty_mm(ftn.properties.get("depth"), 450.0) or 450.0)
                safe_above_ftn = round(f_top + dia / 2.0 + 150.0)
                hint_ftn = [
                    {
                        "kind": "set_pipe_elevation_above_footing",
                        "target": f"{lvl.name}.{child.name}",
                        "property": "elevation",
                        "feasible_z_above_mm": [round(f_top + dia / 2.0 + 25.0, 1), -150.0],
                        "recommended_elevation_mm": safe_above_ftn,
                        "suggested_patch": f"set {lvl.name}.{child.name}.elevation = {safe_above_ftn}mm;",
                    }
                ]
                if pipe_z is None:
                    findings.append(
                        ClashFinding(
                            "CLASH-PLB-02",
                            "INFO",
                            ("plumbing", "structure"),
                            lvl.name,
                            (child.name, ftn.name),
                            f"Plumbing run '{child.name}' crosses footing '{ftn.name}' in plan; vertical separation unknown (set `elevation`).",
                            0.0,
                            hint_ftn,
                        )
                    )
                elif _z_overlap(pipe_z - dia / 2, pipe_z + dia / 2, f_bot, f_top):
                    ov_z = min(pipe_z + dia / 2, f_top) - max(pipe_z - dia / 2, f_bot)
                    findings.append(
                        ClashFinding(
                            "CLASH-PLB-02",
                            "WARNING",
                            ("plumbing", "structure"),
                            lvl.name,
                            (child.name, ftn.name),
                            f"Plumbing run '{child.name}' (z={pipe_z:.0f} mm) passes through footing '{ftn.name}' "
                            f"(z={f_bot:.0f} to {f_top:.0f} mm).",
                            ov_z,
                            hint_ftn,
                        )
                    )


def detect_clashes(pgeom: ProjectGeom, model: SemanticModel | None = None) -> dict[str, Any]:
    """Run multi-discipline 2.5D/3D swept clash detection across all levels of a project."""
    findings: list[ClashFinding] = []
    model_levels: dict[str, Any] = {}
    if model is not None:
        for e in model.by_uid.values():
            if e.kind == "level":
                model_levels[e.name] = e

    sorted_levels = sorted(pgeom.levels, key=lambda l: l.elevation_mm)
    upper_by_uid: dict[str, LevelGeom | None] = {}
    for idx, lv in enumerate(sorted_levels):
        nxt = sorted_levels[idx + 1] if idx + 1 < len(sorted_levels) else None
        upper_by_uid[lv.uid] = nxt

    for lvl in pgeom.levels:
        _check_level_clashes(lvl, upper_by_uid.get(lvl.uid), model_levels.get(lvl.name), findings)

    return {
        "schema": "archclash/0.2",
        "project": pgeom.project_name,
        "method": "2.5d_plan_and_3d_swept_stair_headroom_with_fix_intervals",
        "summary": {
            "total": len(findings),
            "errors": sum(1 for f in findings if f.severity == "ERROR"),
            "warnings": sum(1 for f in findings if f.severity == "WARNING"),
            "info": sum(1 for f in findings if f.severity == "INFO"),
            "fixable": sum(1 for f in findings if f.fix_hints),
            "levels_checked": len(pgeom.levels),
        },
        "findings": [f.to_dict() for f in findings],
    }
