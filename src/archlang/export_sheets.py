"""Practice-grade multi-sheet vector PDF 1.4 drawing set exporter (`arch sheets`).

Generates a paginated pure-Python PDF containing:
  - Sheet A00: Cover / Project Index, Area Summary & Disclaimer
  - Sheets A01..A0N: Exact-scale Architectural Floor Plans with:
      * Structural gridlines & labeled grid bubbles (explicit `grid` or column-inferred)
      * Chained grid/bay dimensions & overall exterior dimensions with 45-deg tick marks
      * Cut walls subtracted at openings with diagonal masonry/concrete cut hatch
      * Door leaves, quarter-circle swing arcs, and door tags (`D1`, `D2`, ...)
      * Double-line window glazing, stepped stairs with UP directional arrow, dashed beams
      * Furniture outlines, North arrow, title block & 100 mm physical calibration bar
  - Optional Sheets A-ELV & A-SEC (`include_views=True`):
      * South & East Orthographic Elevations with storey FFL datums and glazing mullions
      * Building Cross-Section A-A cutting slabs, beams, walls, openings & stairs
  - Sheet(s) A-SCH (or A-SCH1..N): Room Area Schedule & Door/Window Opening
    Schedule, paginated so no rows are dropped.
"""

from __future__ import annotations

import math

from shapely.geometry import LineString, MultiPolygon, Polygon

from .export_elevation import _project_point_horizontal
from .export_pdf import MM_TO_PT, _pdf_escape
from .geom2d import GridGeom, LevelGeom, ProjectGeom

PAPER_SIZES_MM: dict[str, tuple[float, float]] = {
    "A4": (297.0, 210.0),
    "A3": (420.0, 297.0),
    "A2": (594.0, 420.0),
    "A1": (841.0, 594.0),
}


def _paper_dims_mm(paper: str) -> tuple[float, float]:
    key = (paper or "A4").strip().upper()
    if key not in PAPER_SIZES_MM:
        raise ValueError(f"Unsupported paper size {paper!r}; choose from {sorted(PAPER_SIZES_MM)}")
    return PAPER_SIZES_MM[key]


def _assemble_multipage_pdf(pages: list[tuple[float, float, list[str]]]) -> bytes:
    """Assemble a valid multi-page PDF 1.4 document using Type1 Helvetica."""
    objs: list[bytes] = []
    page_ids: list[int] = []
    next_id = 4
    page_objs: list[bytes] = []
    for w_pt, h_pt, ops in pages:
        stream_data = ("\n".join(ops) + "\n").encode("latin-1", errors="replace")
        pid = next_id
        cid = next_id + 1
        next_id += 2
        page_ids.append(pid)
        page_objs.append(
            (
                f"{pid} 0 obj\n<< /Type /Page /Parent 2 0 R "
                f"/MediaBox [0 0 {w_pt:.2f} {h_pt:.2f}] "
                f"/Resources << /Font << /F1 3 0 R >> >> "
                f"/Contents {cid} 0 R >>\nendobj\n"
            ).encode("ascii")
        )
        page_objs.append(
            f"{cid} 0 obj\n<< /Length {len(stream_data)} >>\nstream\n".encode("ascii")
            + stream_data
            + b"endstream\nendobj\n"
        )

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objs.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objs.append(f"2 0 obj\n<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>\nendobj\n".encode("ascii"))
    objs.append(b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n")
    objs.extend(page_objs)

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    out.extend(
        (
            f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(out)


def _text(ops: list[str], x_mm: float, y_mm: float, size: float, msg: str, gray: float = 0.1) -> None:
    ops.append(
        f"BT {gray:.2f} g /F1 {size:.1f} Tf {x_mm * MM_TO_PT:.2f} {y_mm * MM_TO_PT:.2f} Td "
        f"({_pdf_escape(msg)}) Tj ET"
    )


def _text_pt(ops: list[str], x_pt: float, y_pt: float, size: float, msg: str, gray: float = 0.1) -> None:
    ops.append(
        f"BT {gray:.2f} g /F1 {size:.1f} Tf {x_pt:.2f} {y_pt:.2f} Td ({_pdf_escape(msg)}) Tj ET"
    )


def _pdf_circle_pt(ops: list[str], cx: float, cy: float, r: float, op: str = "B") -> None:
    k = 0.5522847498 * r
    ops.append(f"{cx + r:.2f} {cy:.2f} m")
    ops.append(f"{cx + r:.2f} {cy + k:.2f} {cx + k:.2f} {cy + r:.2f} {cx:.2f} {cy + r:.2f} c")
    ops.append(f"{cx - k:.2f} {cy + r:.2f} {cx - r:.2f} {cy + k:.2f} {cx - r:.2f} {cy:.2f} c")
    ops.append(f"{cx - r:.2f} {cy - k:.2f} {cx - k:.2f} {cy - r:.2f} {cx:.2f} {cy - r:.2f} c")
    ops.append(f"{cx + k:.2f} {cy - r:.2f} {cx + r:.2f} {cy - k:.2f} {cx + r:.2f} {cy:.2f} c")
    ops.append(op)


def _pdf_arc_polyline_pt(
    ops: list[str], cx: float, cy: float, r: float, ang0: float, ang1: float, steps: int = 12
) -> None:
    # Normalize shortest sweep <= pi
    diff = ang1 - ang0
    while diff > math.pi:
        diff -= 2.0 * math.pi
    while diff < -math.pi:
        diff += 2.0 * math.pi
    x0 = cx + r * math.cos(ang0)
    y0 = cy + r * math.sin(ang0)
    ops.append(f"{x0:.2f} {y0:.2f} m")
    for i in range(1, steps + 1):
        a = ang0 + diff * (i / steps)
        ops.append(f"{cx + r * math.cos(a):.2f} {cy + r * math.sin(a):.2f} l")
    ops.append("S")


def _extract_grid_axes(pgeom: ProjectGeom, lvl: LevelGeom) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
    """Return axis-aligned X and Y gridlines in world mm from explicit grids or column centroids."""
    grids: list[GridGeom] = list(pgeom.grids) + list(lvl.grids)
    for g in grids:
        if abs(g.rotation_deg % 360.0) < 1e-3 and (g.x_axes or g.y_axes):
            ox, oy = g.origin_mm
            xs = sorted([(lbl, ox + val) for lbl, val in g.x_axes], key=lambda t: t[1])
            ys = sorted([(lbl, oy + val) for lbl, val in g.y_axes], key=lambda t: t[1])
            return xs, ys

    # Infer gridlines from column centroids (deduplicated within 80 mm)
    if not lvl.columns:
        return [], []
    raw_x = sorted(c.polygon.centroid.x for c in lvl.columns)
    raw_y = sorted(c.polygon.centroid.y for c in lvl.columns)

    def _cluster(vals: list[float]) -> list[float]:
        out: list[float] = []
        for v in vals:
            if not out or abs(v - out[-1]) > 80.0:
                out.append(v)
        return out

    cx = _cluster(raw_x)
    cy = _cluster(raw_y)
    letters = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    xs = [(letters[i] if i < len(letters) else f"X{i+1}", v) for i, v in enumerate(cx)]
    ys = [(str(i + 1), v) for i, v in enumerate(cy)]
    return xs, ys


def _draw_titleblock_and_cal_bar(
    ops: list[str],
    w_mm: float,
    sheet_no: str,
    title: str,
    subtitle: str,
) -> None:
    ops.append("[] 0 d 0.2 0.2 0.2 RG 0.6 w")
    ops.append(f"{8 * MM_TO_PT:.2f} {22 * MM_TO_PT:.2f} m {(w_mm - 8) * MM_TO_PT:.2f} {22 * MM_TO_PT:.2f} l S")
    _text(ops, 12, 14, 10, f"{sheet_no} | {title}", 0.1)
    _text(ops, 12, 10, 7, subtitle, 0.35)
    cal_x0 = w_mm - 117.0
    cal_x1 = cal_x0 + 100.0
    ops.append(
        f"0.1 0.1 0.1 RG 1.2 w {cal_x0 * MM_TO_PT:.2f} {13 * MM_TO_PT:.2f} m "
        f"{cal_x1 * MM_TO_PT:.2f} {13 * MM_TO_PT:.2f} l S"
    )
    for k in range(0, 101, 20):
        xk = (cal_x0 + k) * MM_TO_PT
        ops.append(f"0.1 0.1 0.1 RG 0.6 w {xk:.2f} {11.8 * MM_TO_PT:.2f} m {xk:.2f} {14.2 * MM_TO_PT:.2f} l S")
    _text(ops, cal_x0, 9.5, 6.5, "100 mm PAPER CALIBRATION BAR", 0.3)


def _cover_page(
    pgeom: ProjectGeom, index: list[tuple[str, str]], paper: str = "A4"
) -> tuple[float, float, list[str]]:
    w_mm, h_mm = _paper_dims_mm(paper)
    ops = [
        "q",
        "1 1 1 rg",
        f"0 0 {w_mm * MM_TO_PT:.2f} {h_mm * MM_TO_PT:.2f} re f",
        "0.12 0.18 0.28 RG 1.2 w",
        f"{10 * MM_TO_PT:.2f} {10 * MM_TO_PT:.2f} {(w_mm - 20) * MM_TO_PT:.2f} {(h_mm - 20) * MM_TO_PT:.2f} re S",
    ]
    total_slab = sum(s.area_m2 for l in pgeom.levels for s in l.slabs)
    total_net = sum(r.area_m2 for l in pgeom.levels for r in l.rooms)
    _text(ops, 22, h_mm - 35, 20, f"{pgeom.project_label} - Drawing Set", 0.08)
    _text(
        ops,
        22,
        h_mm - 45,
        9.5,
        f"Project ID: {pgeom.project_name}   |   Paper: {paper.upper()}   |   Levels: {len(pgeom.levels)}   |   "
        f"Built-up Slab: {total_slab:.1f} m2   |   Net Room Area: {total_net:.1f} m2   |   Sheets: {len(index)}",
        0.28,
    )

    top_y = h_mm - 65.0
    _text(ops, 22, top_y + 10.0, 12, "Sheet Index", 0.1)
    row_h = 5.5 if len(index) > 18 else 7.0
    per_col = max(1, int((top_y - 32.0) / row_h) + 1)
    col_w = 130.0
    for i, (no, title) in enumerate(index):
        col, row = divmod(i, per_col)
        _text(ops, 25 + col * col_w, top_y - row * row_h, 8.5 if row_h < 7 else 9, f"{no:<7} {title}", 0.2)

    _text(
        ops,
        22,
        20,
        7.5,
        "DISCLAIMER: Conceptual coordination drawings only. Structural, seismic (IS 1893/13920), MEP, fire NOC, and municipal submissions require licensed engineer certification.",
        0.4,
    )
    ops.append("Q")
    return w_mm * MM_TO_PT, h_mm * MM_TO_PT, ops


def _draw_poly_pt(ops: list[str], poly: Polygon, to_pt, paint_op: str = "B") -> None:
    coords = list(poly.exterior.coords)
    if len(coords) < 3:
        return
    x0, y0 = to_pt(*coords[0])
    ops.append(f"{x0:.2f} {y0:.2f} m")
    for pt in coords[1:]:
        px, py = to_pt(*pt)
        ops.append(f"{px:.2f} {py:.2f} l")
    ops.append("h")
    for hole in poly.interiors:
        hc = list(hole.coords)
        if len(hc) >= 3:
            hx0, hy0 = to_pt(*hc[0])
            ops.append(f"{hx0:.2f} {hy0:.2f} m")
            for pt in hc[1:]:
                px, py = to_pt(*pt)
                ops.append(f"{px:.2f} {py:.2f} l")
            ops.append("h")
    ops.append(paint_op)


def _draw_wall_hatch_pt(ops: list[str], geom, to_pt, pitch_mm: float = 350.0) -> None:
    """Draw 45-degree masonry/concrete cut hatch lines clipped inside cut wall polygons."""
    if geom is None or geom.is_empty:
        return
    minx, miny, maxx, maxy = geom.bounds
    c_min = (minx - maxy) - pitch_mm
    c_max = (maxx - miny) + pitch_mm
    c = c_min
    ops.append("[] 0 d 0.42 0.47 0.54 RG 0.22 w")
    guard = 0
    while c <= c_max and guard < 240:
        guard += 1
        line = LineString([(minx - 100.0, (minx - 100.0) - c), (maxx + 100.0, (maxx + 100.0) - c)])
        inter = geom.intersection(line)
        if not inter.is_empty:
            segs = list(getattr(inter, "geoms", [inter]))
            for seg in segs:
                if seg.geom_type == "LineString":
                    pts = list(seg.coords)
                    if len(pts) >= 2:
                        x0, y0 = to_pt(*pts[0])
                        x1, y1 = to_pt(*pts[-1])
                        ops.append(f"{x0:.2f} {y0:.2f} m {x1:.2f} {y1:.2f} l S")
        c += pitch_mm


def _draw_dim_line_h_pt(ops: list[str], x0: float, x1: float, y: float, label: str) -> None:
    if abs(x1 - x0) < 6.0:
        return
    ops.append(f"[] 0 d 0.25 0.30 0.38 RG 0.35 w {x0:.2f} {y:.2f} m {x1:.2f} {y:.2f} l S")
    for xm in (x0, x1):
        ops.append(f"{xm - 2.2:.2f} {y - 2.2:.2f} m {xm + 2.2:.2f} {y + 2.2:.2f} l S")
    mid = (x0 + x1) * 0.5
    _text_pt(ops, mid - len(label) * 1.4, y + 2.4, 5.2, label, 0.2)


def _draw_dim_line_v_pt(ops: list[str], x: float, y0: float, y1: float, label: str) -> None:
    if abs(y1 - y0) < 6.0:
        return
    ops.append(f"[] 0 d 0.25 0.30 0.38 RG 0.35 w {x:.2f} {y0:.2f} m {x:.2f} {y1:.2f} l S")
    for ym in (y0, y1):
        ops.append(f"{x - 2.2:.2f} {ym - 2.2:.2f} m {x + 2.2:.2f} {ym + 2.2:.2f} l S")
    mid = (y0 + y1) * 0.5
    _text_pt(ops, x - len(label) * 2.7 - 3.0, mid - 1.8, 5.2, label, 0.2)


def _level_plan_page(
    pgeom: ProjectGeom,
    lvl: LevelGeom,
    sheet_no: str,
    scale_denom: float = 100.0,
    paper: str = "A4",
    include_views: bool = False,
) -> tuple[float, float, list[str]]:
    minx, miny, maxx, maxy = lvl.bounds_mm
    w_mm, h_mm = _paper_dims_mm(paper)
    avail_w = w_mm - 56.0
    avail_h = h_mm - 66.0
    span_x = max(1000.0, maxx - minx)
    span_y = max(1000.0, maxy - miny)
    fit_scale = min(1.0 / scale_denom, avail_w / span_x, avail_h / span_y)
    actual_denom = 1.0 / fit_scale

    ox = 28.0 + (avail_w - span_x * fit_scale) * 0.5
    oy = 34.0 + (avail_h - span_y * fit_scale) * 0.5

    def to_pt(x_mm: float, y_mm: float) -> tuple[float, float]:
        return (ox + (x_mm - minx) * fit_scale) * MM_TO_PT, (oy + (y_mm - miny) * fit_scale) * MM_TO_PT

    ops = [
        "q",
        "1 1 1 rg",
        f"0 0 {w_mm * MM_TO_PT:.2f} {h_mm * MM_TO_PT:.2f} re f",
        "0.15 0.2 0.3 RG 0.8 w",
        f"{8 * MM_TO_PT:.2f} {8 * MM_TO_PT:.2f} {(w_mm - 16) * MM_TO_PT:.2f} {(h_mm - 16) * MM_TO_PT:.2f} re S",
    ]

    # 1. Structural gridlines & bubbles
    x_axes, y_axes = _extract_grid_axes(pgeom, lvl)
    bubble_r = 5.4
    if x_axes or y_axes:
        for lbl, gx in x_axes:
            x_pt, y_bot = to_pt(gx, miny)
            _, y_top = to_pt(gx, maxy)
            ops.append(f"[4 2] 0 d 0.58 0.64 0.72 RG 0.30 w {x_pt:.2f} {y_bot - 8:.2f} m {x_pt:.2f} {y_top + 16:.2f} l S")
            ops.append("[] 0 d 0.97 0.98 1.0 rg 0.25 0.32 0.42 RG 0.45 w")
            _pdf_circle_pt(ops, x_pt, y_top + 16.0 + bubble_r, bubble_r, "B")
            _text_pt(ops, x_pt - len(lbl) * 1.6, y_top + 14.3 + bubble_r, 5.5, lbl, 0.12)
        for lbl, gy in y_axes:
            x_l, y_pt = to_pt(minx, gy)
            x_r, _ = to_pt(maxx, gy)
            ops.append(f"[4 2] 0 d 0.58 0.64 0.72 RG 0.30 w {x_l - 8:.2f} {y_pt:.2f} m {x_r + 16:.2f} {y_pt:.2f} l S")
            ops.append("[] 0 d 0.97 0.98 1.0 rg 0.25 0.32 0.42 RG 0.45 w")
            _pdf_circle_pt(ops, x_r + 16.0 + bubble_r, y_pt, bubble_r, "B")
            _text_pt(ops, x_r + 16.0 + bubble_r - len(lbl) * 1.6, y_pt - 1.9, 5.5, lbl, 0.12)

    # 2. Rooms & area annotations
    ops.append("[] 0 d")
    for r in lvl.rooms:
        ops.append("0.95 0.97 0.99 rg 0.62 0.68 0.76 RG 0.3 w")
        _draw_poly_pt(ops, r.polygon, to_pt, "B*")
        cx, cy = to_pt(r.polygon.centroid.x, r.polygon.centroid.y)
        _text_pt(ops, cx - len(r.label) * 1.4, cy + 1.5, 5.4, r.label, 0.12)
        area_lbl = f"{r.area_m2:.1f} m2"
        _text_pt(ops, cx - len(area_lbl) * 1.2, cy - 4.2, 4.6, area_lbl, 0.35)

    # 3. Furniture outlines
    for f in lvl.furniture:
        ops.append("[] 0 d 0.90 0.92 0.95 rg 0.48 0.54 0.62 RG 0.28 w")
        _draw_poly_pt(ops, f.polygon, to_pt, "B")

    # 4. Dashed overhead beams & roof overhangs
    for b in lvl.beams:
        ops.append("[2.5 1.5] 0 d 0.40 0.46 0.55 RG 0.35 w")
        _draw_poly_pt(ops, b.footprint, to_pt, "S")
    for rf in lvl.roofs:
        ops.append("[4 2] 0 d 0.65 0.35 0.10 RG 0.40 w")
        _draw_poly_pt(ops, rf.polygon, to_pt, "S")

    # 5. Stepped stairs with UP directional arrow
    ops.append("[] 0 d")
    for st in lvl.stairs:
        ops.append("0.93 0.95 0.97 rg 0.22 0.28 0.36 RG 0.45 w")
        _draw_poly_pt(ops, st.polygon, to_pt, "B")
        rad = math.radians(st.rotation_deg)
        ux, uy = math.cos(rad), math.sin(rad)
        nx, ny = -uy, ux
        sx0, sy0 = st.origin_mm
        ops.append("0.35 0.40 0.48 RG 0.28 w")
        for k in range(1, st.steps):
            d = (st.run_mm * k) / max(1, st.steps)
            p1 = to_pt(sx0 + ux * d, sy0 + uy * d)
            p2 = to_pt(sx0 + ux * d + nx * st.width_mm, sy0 + uy * d + ny * st.width_mm)
            ops.append(f"{p1[0]:.2f} {p1[1]:.2f} m {p2[0]:.2f} {p2[1]:.2f} l S")
        a0 = to_pt(sx0 + ux * (st.run_mm * 0.15) + nx * (st.width_mm * 0.5), sy0 + uy * (st.run_mm * 0.15) + ny * (st.width_mm * 0.5))
        a1 = to_pt(sx0 + ux * (st.run_mm * 0.85) + nx * (st.width_mm * 0.5), sy0 + uy * (st.run_mm * 0.85) + ny * (st.width_mm * 0.5))
        ops.append(f"0.15 0.20 0.28 RG 0.45 w {a0[0]:.2f} {a0[1]:.2f} m {a1[0]:.2f} {a1[1]:.2f} l S")
        _text_pt(ops, a1[0] - 4.0, a1[1] + 1.5, 4.5, "UP", 0.15)

    # 6. Cut walls (subtracting door/window openings) + diagonal hatch
    cut_geom = lvl.wall_union_footprint
    if cut_geom is not None and not cut_geom.is_empty:
        for w in lvl.walls:
            for o in w.openings:
                cut_geom = cut_geom.difference(o.footprint)
        polys: list[Polygon] = []
        if isinstance(cut_geom, Polygon):
            polys = [cut_geom]
        elif isinstance(cut_geom, MultiPolygon):
            polys = list(cut_geom.geoms)
        for poly in polys:
            ops.append("[] 0 d 0.84 0.87 0.91 rg 0.06 0.09 0.14 RG 0.65 w")
            _draw_poly_pt(ops, poly, to_pt, "B*")
        _draw_wall_hatch_pt(ops, cut_geom, to_pt, pitch_mm=max(250.0, 2.2 / fit_scale))
        for poly in polys:
            ops.append("[] 0 d 0.06 0.09 0.14 RG 0.65 w")
            _draw_poly_pt(ops, poly, to_pt, "S")

    # 7. Doors (leaf + swing arc + tag) & Windows (double glazing lines)
    for w in lvl.walls:
        for o in w.openings:
            p1x, p1y = to_pt(*o.p1_mm)
            p2x, p2y = to_pt(*o.p2_mm)
            nx, ny = o.normal
            if o.kind == "door":
                sign = -1.0 if "out" in o.swing else 1.0
                r_pt = o.width_mm * fit_scale * MM_TO_PT
                lx, ly = to_pt(o.p1_mm[0] + nx * sign * o.width_mm, o.p1_mm[1] + ny * sign * o.width_mm)
                ops.append(f"[] 0 d 0.08 0.12 0.18 RG 0.65 w {p1x:.2f} {p1y:.2f} m {lx:.2f} {ly:.2f} l S")
                ang_closed = math.atan2(p2y - p1y, p2x - p1x)
                ang_open = math.atan2(ly - p1y, lx - p1x)
                ops.append("[1.8 1.2] 0 d 0.38 0.44 0.52 RG 0.32 w")
                _pdf_arc_polyline_pt(ops, p1x, p1y, r_pt, ang_closed, ang_open)
                ops.append("[] 0 d")
                _text_pt(ops, (p1x + p2x) * 0.5 - 3.0, (p1y + p2y) * 0.5 + 1.5, 4.3, o.name, 0.20)
            else:
                # Window frame + double glass centerlines
                ops.append("[] 0 d 1.0 1.0 1.0 rg 0.15 0.22 0.30 RG 0.35 w")
                _draw_poly_pt(ops, o.footprint, to_pt, "B")
                off_mm = max(25.0, w.thickness_mm * 0.18)
                for sgn in (-1.0, 1.0):
                    g1 = to_pt(o.p1_mm[0] + nx * sgn * off_mm, o.p1_mm[1] + ny * sgn * off_mm)
                    g2 = to_pt(o.p2_mm[0] + nx * sgn * off_mm, o.p2_mm[1] + ny * sgn * off_mm)
                    ops.append(f"0.02 0.45 0.72 RG 0.45 w {g1[0]:.2f} {g1[1]:.2f} m {g2[0]:.2f} {g2[1]:.2f} l S")

    # 8. Structural columns (solid dark fill on top of walls)
    for col in lvl.columns:
        bx0, by0, bx1, by1 = col.polygon.bounds
        x0, y0 = to_pt(bx0, by0)
        x1, y1 = to_pt(bx1, by1)
        ops.append(f"[] 0 d 0.06 0.08 0.12 rg {x0:.2f} {y0:.2f} {x1 - x0:.2f} {y1 - y0:.2f} re f")

    # 9. Chained grid dimensions & overall exterior dimensions
    x_min_pt, y_min_pt = to_pt(minx, miny)
    x_max_pt, y_max_pt = to_pt(maxx, maxy)
    if len(x_axes) >= 2:
        for (_, gx0), (_, gx1) in zip(x_axes, x_axes[1:]):
            if gx1 - gx0 > 100.0:
                px0, _ = to_pt(gx0, miny)
                px1, _ = to_pt(gx1, miny)
                _draw_dim_line_h_pt(ops, px0, px1, y_min_pt - 12.0, f"{gx1 - gx0:.0f}")
    _draw_dim_line_h_pt(ops, x_min_pt, x_max_pt, y_min_pt - 21.0, f"{maxx - minx:.0f} mm")

    if len(y_axes) >= 2:
        for (_, gy0), (_, gy1) in zip(y_axes, y_axes[1:]):
            if gy1 - gy0 > 100.0:
                _, py0 = to_pt(minx, gy0)
                _, py1 = to_pt(minx, gy1)
                _draw_dim_line_v_pt(ops, x_min_pt - 10.0, py0, py1, f"{gy1 - gy0:.0f}")
    _draw_dim_line_v_pt(ops, x_min_pt - 24.0, y_min_pt, y_max_pt, f"{maxy - miny:.0f}")

    # Section cut marker A-A when views are bundled
    if include_views:
        ymid = (miny + maxy) * 0.5
        sx0, sy = to_pt(minx - 350.0, ymid)
        sx1, _ = to_pt(maxx + 350.0, ymid)
        ops.append(f"[6 2 1.5 2] 0 d 0.72 0.16 0.16 RG 0.55 w {sx0:.2f} {sy:.2f} m {sx1:.2f} {sy:.2f} l S")
        ops.append("[] 0 d")
        _text_pt(ops, sx0 - 11.0, sy - 2.0, 6.0, "A", 0.15)
        _text_pt(ops, sx1 + 4.0, sy - 2.0, 6.0, "A", 0.15)

    # North arrow (top-right corner)
    na_x = (w_mm - 18.0) * MM_TO_PT
    na_y = (h_mm - 18.0) * MM_TO_PT
    ops.append("[] 0 d 0.98 0.99 1.0 rg 0.15 0.20 0.28 RG 0.55 w")
    _pdf_circle_pt(ops, na_x, na_y, 9.5, "B")
    ang = math.radians(90.0 - pgeom.north_angle_deg)
    tip_x = na_x + 7.5 * math.cos(ang)
    tip_y = na_y + 7.5 * math.sin(ang)
    ops.append(f"0.10 0.14 0.22 RG 1.1 w {na_x:.2f} {na_y:.2f} m {tip_x:.2f} {tip_y:.2f} l S")
    _text_pt(ops, na_x - 2.4, na_y + 11.2, 6.5, "N", 0.1)

    # Title block & 100mm calibration bar
    _draw_titleblock_and_cal_bar(
        ops,
        w_mm,
        sheet_no,
        f"{pgeom.project_label} - {lvl.label}",
        f"Scale 1:{actual_denom:.0f} (nominal 1:{scale_denom:.0f}) | Elev {lvl.elevation_mm:.0f} mm | "
        f"Height {lvl.height_mm:.0f} mm | Paper {paper.upper()}",
    )
    ops.append("Q")
    return w_mm * MM_TO_PT, h_mm * MM_TO_PT, ops


def _elevations_page(
    pgeom: ProjectGeom, sheet_no: str, scale_denom: float = 100.0, paper: str = "A4"
) -> tuple[float, float, list[str]]:
    """Render South and East orthographic elevations side-by-side on one drawing sheet."""
    w_mm, h_mm = _paper_dims_mm(paper)
    ops = [
        "q",
        "1 1 1 rg",
        f"0 0 {w_mm * MM_TO_PT:.2f} {h_mm * MM_TO_PT:.2f} re f",
        "0.15 0.2 0.3 RG 0.8 w",
        f"{8 * MM_TO_PT:.2f} {8 * MM_TO_PT:.2f} {(w_mm - 16) * MM_TO_PT:.2f} {(h_mm - 16) * MM_TO_PT:.2f} re S",
    ]
    if pgeom.levels:
        zs = [0.0] + [l.elevation_mm for l in pgeom.levels] + [l.elevation_mm + l.height_mm for l in pgeom.levels]
        min_z, max_z = min(zs), max(zs)
        span_z = max(3000.0, max_z - min_z)
        panel_w = (w_mm - 48.0) * 0.5
        avail_h = h_mm - 62.0

        for idx, direction in enumerate(("south", "east")):
            us: list[float] = []
            wall_items = []
            for lvl in pgeom.levels:
                for w in lvl.walls:
                    u1, d1 = _project_point_horizontal(w.start_mm[0], w.start_mm[1], direction)
                    u2, d2 = _project_point_horizontal(w.end_mm[0], w.end_mm[1], direction)
                    us.extend([u1, u2])
                    if abs(u2 - u1) >= 10.0:
                        wall_items.append(((d1 + d2) * 0.5, lvl.elevation_mm, w))
            min_u = min(us) if us else 0.0
            max_u = max(us) if us else 10000.0
            span_u = max(1000.0, max_u - min_u)
            fit = min(1.0 / scale_denom, (panel_w - 22.0) / span_u, avail_h / span_z)
            ox_mm = 16.0 + idx * (panel_w + 10.0) + ((panel_w - 22.0) - span_u * fit) * 0.5
            oy_mm = 32.0

            def tu(u_mm: float) -> float:
                return (ox_mm + (u_mm - min_u) * fit) * MM_TO_PT

            def tz(z_mm: float) -> float:
                return (oy_mm + (z_mm - min_z) * fit) * MM_TO_PT

            wall_items.sort(key=lambda it: it[0])
            for _, base_z, w in wall_items:
                u1, _ = _project_point_horizontal(w.start_mm[0], w.start_mm[1], direction)
                u2, _ = _project_point_horizontal(w.end_mm[0], w.end_mm[1], direction)
                xl, xr = tu(min(u1, u2)), tu(max(u1, u2))
                yb, yt = tz(base_z), tz(base_z + w.height_mm)
                ops.append(f"[] 0 d 0.96 0.97 0.99 rg 0.14 0.18 0.25 RG 0.45 w {xl:.2f} {yb:.2f} {xr - xl:.2f} {yt - yb:.2f} re B")
                for o in w.openings:
                    ou1, _ = _project_point_horizontal(o.p1_mm[0], o.p1_mm[1], direction)
                    ou2, _ = _project_point_horizontal(o.p2_mm[0], o.p2_mm[1], direction)
                    oxl, oxr = tu(min(ou1, ou2)), tu(max(ou1, ou2))
                    oyb, oyt = tz(base_z + o.sill_mm), tz(base_z + o.sill_mm + o.height_mm)
                    if o.kind == "door":
                        ops.append(f"0.80 0.84 0.89 rg 0.10 0.14 0.20 RG 0.35 w {oxl:.2f} {oyb:.2f} {oxr - oxl:.2f} {oyt - oyb:.2f} re B")
                    else:
                        ops.append(f"0.86 0.94 0.99 rg 0.04 0.45 0.72 RG 0.35 w {oxl:.2f} {oyb:.2f} {oxr - oxl:.2f} {oyt - oyb:.2f} re B")
                        mx = (oxl + oxr) * 0.5
                        ops.append(f"0.04 0.45 0.72 RG 0.25 w {mx:.2f} {oyb:.2f} m {mx:.2f} {oyt:.2f} l S")

            # Ground line & FFL datums
            gl = tz(0.0)
            ops.append(f"[] 0 d 0.08 0.10 0.14 RG 0.9 w {tu(min_u) - 8:.2f} {gl:.2f} m {tu(max_u) + 8:.2f} {gl:.2f} l S")
            for lvl in pgeom.levels:
                zy = tz(lvl.elevation_mm)
                ops.append(f"[2.5 1.5] 0 d 0.50 0.56 0.64 RG 0.25 w {tu(max_u) + 2:.2f} {zy:.2f} m {tu(max_u) + 12:.2f} {zy:.2f} l S")
                _text_pt(ops, tu(max_u) + 13.5, zy - 1.5, 4.8, f"+{lvl.elevation_mm/1000.0:.2f}m", 0.25)
            _text(ops, ox_mm, 26.0, 8.0, f"{direction.upper()} ELEVATION", 0.12)

    _draw_titleblock_and_cal_bar(
        ops,
        w_mm,
        sheet_no,
        f"{pgeom.project_label} - South & East Orthographic Elevations",
        f"Nominal Scale 1:{scale_denom:.0f} | Storeys: {len(pgeom.levels)} | Paper {paper.upper()}",
    )
    ops.append("Q")
    return w_mm * MM_TO_PT, h_mm * MM_TO_PT, ops


def _section_page(
    pgeom: ProjectGeom, sheet_no: str, scale_denom: float = 100.0, paper: str = "A4"
) -> tuple[float, float, list[str]]:
    """Render Building Cross-Section A-A cutting through the building mid-depth."""
    w_mm, h_mm = _paper_dims_mm(paper)
    ops = [
        "q",
        "1 1 1 rg",
        f"0 0 {w_mm * MM_TO_PT:.2f} {h_mm * MM_TO_PT:.2f} re f",
        "0.15 0.2 0.3 RG 0.8 w",
        f"{8 * MM_TO_PT:.2f} {8 * MM_TO_PT:.2f} {(w_mm - 16) * MM_TO_PT:.2f} {(h_mm - 16) * MM_TO_PT:.2f} re S",
    ]
    if pgeom.levels:
        all_b = [l.bounds_mm for l in pgeom.levels]
        gminx = min(b[0] for b in all_b)
        gminy = min(b[1] for b in all_b)
        gmaxx = max(b[2] for b in all_b)
        gmaxy = max(b[3] for b in all_b)
        cut_y = (gminy + gmaxy) * 0.5
        cut_line = LineString([(gminx - 1000.0, cut_y), (gmaxx + 1000.0, cut_y)])

        min_z = min(0.0, min(l.elevation_mm for l in pgeom.levels))
        max_z = max(l.elevation_mm + l.height_mm for l in pgeom.levels) + 400.0
        span_x = max(1000.0, gmaxx - gminx)
        span_z = max(3000.0, max_z - min_z)
        avail_w = w_mm - 64.0
        avail_h = h_mm - 58.0
        fit = min(1.0 / scale_denom, avail_w / span_x, avail_h / span_z)
        ox_mm = 26.0 + (avail_w - span_x * fit) * 0.5
        oy_mm = 30.0

        def tx(x_mm: float) -> float:
            return (ox_mm + (x_mm - gminx) * fit) * MM_TO_PT

        def tz(z_mm: float) -> float:
            return (oy_mm + (z_mm - min_z) * fit) * MM_TO_PT

        # Ground line
        ops.append(f"[] 0 d 0.10 0.12 0.16 RG 1.0 w {tx(gminx) - 12:.2f} {tz(0.0):.2f} m {tx(gmaxx) + 12:.2f} {tz(0.0):.2f} l S")

        for lvl in pgeom.levels:
            z0 = lvl.elevation_mm
            ops.append(f"[3 2] 0 d 0.55 0.62 0.70 RG 0.28 w {tx(gminx) - 10:.2f} {tz(z0):.2f} m {tx(gmaxx) + 20:.2f} {tz(z0):.2f} l S")
            _text_pt(ops, tx(gmaxx) + 22.0, tz(z0) - 1.8, 5.2, f"{lvl.name} (+{z0/1000.0:.2f}m)", 0.22)

            # Cut slabs
            for slab in lvl.slabs:
                inter = slab.polygon.intersection(cut_line)
                if not inter.is_empty:
                    for g in getattr(inter, "geoms", [inter]):
                        if g.geom_type == "LineString":
                            cs = list(g.coords)
                            x0, x1 = tx(min(cs[0][0], cs[-1][0])), tx(max(cs[0][0], cs[-1][0]))
                            yb, yt = tz(z0 - slab.thickness_mm), tz(z0)
                            ops.append(f"[] 0 d 0.52 0.58 0.66 rg 0.08 0.10 0.14 RG 0.50 w {x0:.2f} {yb:.2f} {x1 - x0:.2f} {yt - yb:.2f} re B")

            # Cut beams
            for bm in lvl.beams:
                inter = bm.footprint.intersection(cut_line)
                if not inter.is_empty:
                    for g in getattr(inter, "geoms", [inter]):
                        if g.geom_type == "LineString":
                            cs = list(g.coords)
                            x0, x1 = tx(min(cs[0][0], cs[-1][0])), tx(max(cs[0][0], cs[-1][0]))
                            top_z = z0 + bm.elevation_mm
                            yb, yt = tz(top_z - bm.depth_mm), tz(top_z)
                            ops.append(f"[] 0 d 0.42 0.48 0.56 rg 0.08 0.10 0.14 RG 0.45 w {x0:.2f} {yb:.2f} {max(1.2, x1 - x0):.2f} {yt - yb:.2f} re B")

            # Cut walls & openings
            for w in lvl.walls:
                inter = w.footprint.intersection(cut_line)
                if not inter.is_empty:
                    for g in getattr(inter, "geoms", [inter]):
                        if g.geom_type == "LineString":
                            cs = list(g.coords)
                            x0, x1 = tx(min(cs[0][0], cs[-1][0])), tx(max(cs[0][0], cs[-1][0]))
                            ww = max(1.2, x1 - x0)
                            yb, yt = tz(z0), tz(z0 + w.height_mm)
                            ops.append(f"[] 0 d 0.16 0.20 0.28 rg 0.05 0.08 0.12 RG 0.50 w {x0:.2f} {yb:.2f} {ww:.2f} {yt - yb:.2f} re B")
                            for o in w.openings:
                                if not o.footprint.intersection(cut_line).is_empty:
                                    oyb, oyt = tz(z0 + o.sill_mm), tz(z0 + o.sill_mm + o.height_mm)
                                    ops.append(f"0.84 0.93 0.99 rg 0.06 0.35 0.60 RG 0.35 w {x0:.2f} {oyb:.2f} {ww:.2f} {oyt - oyb:.2f} re B")

            # Stairs projected in background/section
            for st in lvl.stairs:
                sb = st.polygon.bounds
                sx0, sx1 = tx(sb[0]), tx(sb[2])
                ops.append("[] 0 d 0.40 0.46 0.55 RG 0.35 w")
                for k in range(st.steps):
                    f0 = k / max(1, st.steps)
                    f1 = (k + 1) / max(1, st.steps)
                    px0 = sx0 + (sx1 - sx0) * f0
                    px1 = sx0 + (sx1 - sx0) * f1
                    pz0 = tz(z0 + st.rise_mm * f0)
                    pz1 = tz(z0 + st.rise_mm * f1)
                    ops.append(f"{px0:.2f} {pz0:.2f} m {px0:.2f} {pz1:.2f} l {px1:.2f} {pz1:.2f} l S")

        _draw_titleblock_and_cal_bar(
            ops,
            w_mm,
            sheet_no,
            f"{pgeom.project_label} - Cross-Section A-A (Y = {cut_y/1000.0:.2f} m)",
            f"Scale 1:{1.0/fit:.0f} (nominal 1:{scale_denom:.0f}) | Storeys: {len(pgeom.levels)} | Paper {paper.upper()}",
        )
    ops.append("Q")
    return w_mm * MM_TO_PT, h_mm * MM_TO_PT, ops


_SCHED_TOP = 175.0
_SCHED_BOTTOM = 22.0
_SCHED_ROW = 4.8
SCHEDULE_ROWS_PER_PAGE = int((_SCHED_TOP - _SCHED_BOTTOM) / _SCHED_ROW) + 1


def _schedule_rows(pgeom: ProjectGeom) -> tuple[list[str], list[str]]:
    rooms = [
        f"{lvl.name:<10}  {r.name:<18}  {(r.use or '-'):<12}  {r.area_m2:6.2f} m2"
        for lvl in pgeom.levels
        for r in lvl.rooms
    ]
    openings = [
        f"{lvl.name:<10}  {op.name:<10}  {op.kind:<6}  {op.width_mm:.0f} x {op.height_mm:.0f}"
        for lvl in pgeom.levels
        for w in lvl.walls
        for op in w.openings
    ]
    return rooms, openings


def _schedule_page(
    pgeom: ProjectGeom,
    sheet_no: str,
    page: int,
    n_pages: int,
    rooms: list[str],
    openings: list[str],
    paper: str = "A4",
) -> tuple[float, float, list[str]]:
    w_mm, h_mm = _paper_dims_mm(paper)
    top_mm = h_mm - 35.0
    ops = [
        "q",
        "1 1 1 rg",
        f"0 0 {w_mm * MM_TO_PT:.2f} {h_mm * MM_TO_PT:.2f} re f",
        "0.15 0.2 0.3 RG 0.8 w",
        f"{8 * MM_TO_PT:.2f} {8 * MM_TO_PT:.2f} {(w_mm - 16) * MM_TO_PT:.2f} {(h_mm - 16) * MM_TO_PT:.2f} re S",
    ]
    _text(ops, 14, h_mm - 18, 13, f"{sheet_no} | Room & Opening Schedule ({page}/{n_pages}) - {pgeom.project_label}", 0.1)
    _text(ops, 14, h_mm - 28, 8.5, "Room Schedule (Level / Name / Use / Area m2)", 0.15)
    for i, line in enumerate(rooms):
        _text(ops, 16, top_mm - i * _SCHED_ROW, 7, line, 0.25)
    mid_col = w_mm * 0.52
    _text(ops, mid_col, h_mm - 28, 8.5, "Opening Schedule (Level / ID / Kind / W x H mm)", 0.15)
    for i, line in enumerate(openings):
        _text(ops, mid_col + 2.0, top_mm - i * _SCHED_ROW, 7, line, 0.25)
    ops.append("Q")
    return w_mm * MM_TO_PT, h_mm * MM_TO_PT, ops


def export_drawing_set_pdf(
    pgeom: ProjectGeom,
    scale_denom: float = 100.0,
    *,
    paper: str = "A4",
    include_views: bool = False,
) -> bytes:
    """Export a multi-page vector PDF drawing set (cover, floor plans, optional views, schedules).

    The schedule is paginated over as many A-SCH sheets as needed; no rows are dropped.
    """
    w_mm, h_mm = _paper_dims_mm(paper)
    _ = w_mm
    rooms, openings = _schedule_rows(pgeom)
    per = SCHEDULE_ROWS_PER_PAGE if paper.strip().upper() == "A4" else max(
        SCHEDULE_ROWS_PER_PAGE, int(((h_mm - 35.0) - _SCHED_BOTTOM) / _SCHED_ROW) + 1
    )
    n_sched = max(1, math.ceil(len(rooms) / per), math.ceil(len(openings) / per))
    sched_nos = ["A-SCH"] if n_sched == 1 else [f"A-SCH{i}" for i in range(1, n_sched + 1)]

    index: list[tuple[str, str]] = [("A00", "Cover Sheet & Drawing Index")]
    for idx, lvl in enumerate(pgeom.levels, start=1):
        index.append((f"A{idx:02d}", f"Floor Plan - {lvl.label} (Elev {lvl.elevation_mm:.0f} mm)"))
    if include_views:
        index.append(("A-ELV", "South & East Orthographic Elevations"))
        index.append(("A-SEC", "Building Cross-Section A-A"))
    for i, no in enumerate(sched_nos, start=1):
        index.append((no, f"Room Area & Opening Schedule ({i}/{n_sched})"))

    pages: list[tuple[float, float, list[str]]] = [_cover_page(pgeom, index, paper=paper)]
    for idx, lvl in enumerate(pgeom.levels, start=1):
        pages.append(
            _level_plan_page(
                pgeom,
                lvl,
                f"A{idx:02d}",
                scale_denom=scale_denom,
                paper=paper,
                include_views=include_views,
            )
        )
    if include_views:
        pages.append(_elevations_page(pgeom, "A-ELV", scale_denom=scale_denom, paper=paper))
        pages.append(_section_page(pgeom, "A-SEC", scale_denom=scale_denom, paper=paper))
    for i, no in enumerate(sched_nos):
        pages.append(
            _schedule_page(
                pgeom,
                no,
                i + 1,
                n_sched,
                rooms[i * per:(i + 1) * per],
                openings[i * per:(i + 1) * per],
                paper=paper,
            )
        )
    return _assemble_multipage_pdf(pages)
