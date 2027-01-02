"""Scaled 2D architectural floor plan SVG exporter (Spec §5.4).

Outputs true paper-millimetre SVG with architectural layers, cut walls,
door swing arcs, window glazing, room labels with net area, exterior
dimensions, north arrow, title block, and a 100 mm physical calibration bar.
"""

from __future__ import annotations

import html
import math
from typing import Optional

from shapely.geometry import MultiPolygon, Polygon

from .geom2d import LevelGeom, ProjectGeom


def _poly_to_svg_path(poly: Polygon, tx, ty) -> str:
    parts: list[str] = []
    coords = list(poly.exterior.coords)
    if coords:
        p0 = f"M {tx(coords[0][0]):.3f} {ty(coords[0][1]):.3f}"
        rest = " ".join(f"L {tx(x):.3f} {ty(y):.3f}" for x, y in coords[1:])
        parts.append(f"{p0} {rest} Z")
    for interior in poly.interiors:
        ic = list(interior.coords)
        if ic:
            p0 = f"M {tx(ic[0][0]):.3f} {ty(ic[0][1]):.3f}"
            rest = " ".join(f"L {tx(x):.3f} {ty(y):.3f}" for x, y in ic[1:])
            parts.append(f"{p0} {rest} Z")
    return " ".join(parts)


def _geom_to_paths(geom, tx, ty) -> list[str]:
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [_poly_to_svg_path(geom, tx, ty)]
    if isinstance(geom, MultiPolygon):
        return [_poly_to_svg_path(p, tx, ty) for p in geom.geoms]
    return []


def export_level_svg(
    pgeom: ProjectGeom,
    level: LevelGeom,
    *,
    scale_denom: float = 100.0,
    title: Optional[str] = None,
) -> str:
    """Render a level plan to a true-scale mm SVG."""
    scale = 1.0 / scale_denom  # paper_mm = model_mm * scale

    minx, miny, maxx, maxy = level.bounds_mm
    model_w = max(maxx - minx, 1000.0)
    model_h = max(maxy - miny, 1000.0)

    margin_mm = 22.0
    titleblock_h = 26.0
    plan_w_mm = model_w * scale
    plan_h_mm = model_h * scale

    page_w_mm = max(plan_w_mm + 2 * margin_mm, 150.0)
    page_h_mm = max(plan_h_mm + 2 * margin_mm + titleblock_h, 120.0)

    offset_x = (page_w_mm - plan_w_mm) / 2.0
    offset_y = margin_mm

    def tx(x_mm: float) -> float:
        return offset_x + (x_mm - minx) * scale

    def ty(y_mm: float) -> float:
        return offset_y + (maxy - y_mm) * scale

    lines: list[str] = []
    lines.append('<?xml version="1.0" encoding="UTF-8"?>')
    lines.append(
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'width="{page_w_mm:.2f}mm" height="{page_h_mm:.2f}mm" '
        f'viewBox="0 0 {page_w_mm:.2f} {page_h_mm:.2f}" '
        f'data-archlang-scale="1:{int(scale_denom)}" data-units="mm">'
    )
    lines.append("  <defs>")
    lines.append(
        '    <style>'
        'text { font-family: "DejaVu Sans", Arial, Helvetica, sans-serif; }'
        ".room-title { font-size: 2.5px; font-weight: 700; fill: #0f172a; text-anchor: middle; }"
        ".room-area { font-size: 2.1px; fill: #475569; text-anchor: middle; }"
        ".dim-text { font-size: 2.2px; fill: #334155; text-anchor: middle; }"
        ".tb-title { font-size: 4.1px; font-weight: 700; fill: #0f172a; }"
        ".tb-meta { font-size: 2.2px; fill: #475569; }"
        ".cal-label { font-size: 2.0px; fill: #0f172a; }"
        "</style>"
    )
    lines.append("  </defs>")

    lines.append(
        f'  <rect x="0" y="0" width="{page_w_mm:.2f}" height="{page_h_mm:.2f}" fill="#ffffff"/>'
    )
    lines.append(
        f'  <rect x="4" y="4" width="{page_w_mm - 8:.2f}" height="{page_h_mm - 8:.2f}" '
        f'fill="none" stroke="#1e293b" stroke-width="0.45"/>'
    )

    # Layer 1: Rooms fill
    lines.append('  <g id="layer-rooms">')
    room_fills = {
        "living": "#f8fafc",
        "dining": "#f8fafc",
        "kitchen": "#fefce8",
        "bedroom": "#f0f9ff",
        "bathroom": "#ecfeff",
        "toilet": "#ecfeff",
        "verandah": "#f0fdf4",
        "corridor": "#f1f5f9",
    }
    for r in level.rooms:
        fill = room_fills.get(r.use or "", "#f8fafc")
        d = _poly_to_svg_path(r.polygon, tx, ty)
        lines.append(
            f'    <path d="{d}" fill="{fill}" stroke="#cbd5e1" stroke-width="0.2" '
            f'data-uid="{r.uid}" data-name="{html.escape(r.name)}"/>'
        )
    lines.append("  </g>")

    # Layer 2: Furniture footprints
    lines.append('  <g id="layer-furniture">')
    for f in level.furniture:
        d = _poly_to_svg_path(f.polygon, tx, ty)
        lines.append(
            f'    <path d="{d}" fill="#e2e8f0" fill-opacity="0.55" stroke="#64748b" '
            f'stroke-width="0.22" data-uid="{f.uid}"/>'
        )
    lines.append("  </g>")

    # Layer 3: Cut walls
    lines.append('  <g id="layer-walls-cut">')
    cut_geom = level.wall_union_footprint
    if cut_geom is not None:
        for w in level.walls:
            for o in w.openings:
                cut_geom = cut_geom.difference(o.footprint)
        for pth in _geom_to_paths(cut_geom, tx, ty):
            lines.append(
                f'    <path d="{pth}" fill="#1e293b" stroke="#0f172a" stroke-width="0.32" fill-rule="evenodd"/>'
            )
    lines.append("  </g>")

    # Layer 4: Doors
    lines.append('  <g id="layer-doors">')
    for w in level.walls:
        for o in w.openings:
            if o.kind != "door":
                continue
            x1, y1 = tx(o.p1_mm[0]), ty(o.p1_mm[1])
            x2, y2 = tx(o.p2_mm[0]), ty(o.p2_mm[1])
            r_mm = o.width_mm * scale
            nx, ny = o.normal
            sign = -1.0 if "out" in o.swing else 1.0
            lx = x1 + (nx * sign) * r_mm
            ly = y1 - (ny * sign) * r_mm
            lines.append(
                f'    <line x1="{x1:.3f}" y1="{y1:.3f}" x2="{x2:.3f}" y2="{y2:.3f}" '
                f'stroke="#ffffff" stroke-width="{max(w.thickness_mm * scale * 0.9, 0.8):.2f}"/>'
            )
            lines.append(
                f'    <line x1="{x1:.3f}" y1="{y1:.3f}" x2="{lx:.3f}" y2="{ly:.3f}" '
                f'stroke="#0f172a" stroke-width="0.35"/>'
            )
            v1x, v1y = x2 - x1, y2 - y1
            v2x, v2y = lx - x1, ly - y1
            cross = v1x * v2y - v1y * v2x
            sweep = 1 if cross > 0 else 0
            lines.append(
                f'    <path d="M {x2:.3f} {y2:.3f} A {r_mm:.3f} {r_mm:.3f} 0 0 {sweep} {lx:.3f} {ly:.3f}" '
                f'fill="none" stroke="#64748b" stroke-width="0.22" stroke-dasharray="1.0,0.8"/>'
            )
    lines.append("  </g>")

    # Layer 5: Windows
    lines.append('  <g id="layer-windows">')
    for w in level.walls:
        for o in w.openings:
            if o.kind != "window":
                continue
            d = _poly_to_svg_path(o.footprint, tx, ty)
            lines.append(
                f'    <path d="{d}" fill="#ffffff" stroke="#0f172a" stroke-width="0.25"/>'
            )
            x1, y1 = tx(o.p1_mm[0]), ty(o.p1_mm[1])
            x2, y2 = tx(o.p2_mm[0]), ty(o.p2_mm[1])
            lines.append(
                f'    <line x1="{x1:.3f}" y1="{y1:.3f}" x2="{x2:.3f}" y2="{y2:.3f}" '
                f'stroke="#0284c7" stroke-width="0.45"/>'
            )
    lines.append("  </g>")

    # Layer 6: Dimensions
    lines.append('  <g id="layer-dimensions">')
    dim_y = offset_y - 7.0
    x_left, x_right = tx(minx), tx(maxx)
    lines.append(
        f'    <line x1="{x_left:.2f}" y1="{dim_y:.2f}" x2="{x_right:.2f}" y2="{dim_y:.2f}" '
        f'stroke="#475569" stroke-width="0.22"/>'
    )
    for xm in (x_left, x_right):
        lines.append(
            f'    <line x1="{xm:.2f}" y1="{dim_y - 1.5:.2f}" x2="{xm:.2f}" y2="{dim_y + 1.5:.2f}" '
            f'stroke="#475569" stroke-width="0.25"/>'
        )
    lines.append(
        f'    <text x="{(x_left + x_right)/2:.2f}" y="{dim_y - 1.6:.2f}" class="dim-text">'
        f"{model_w:.0f} mm ({model_w/1000.0:.2f} m)</text>"
    )
    dim_x = offset_x - 7.0
    y_top, y_bot = ty(maxy), ty(miny)
    lines.append(
        f'    <line x1="{dim_x:.2f}" y1="{y_top:.2f}" x2="{dim_x:.2f}" y2="{y_bot:.2f}" '
        f'stroke="#475569" stroke-width="0.22"/>'
    )
    for ym in (y_top, y_bot):
        lines.append(
            f'    <line x1="{dim_x - 1.5:.2f}" y1="{ym:.2f}" x2="{dim_x + 1.5:.2f}" y2="{ym:.2f}" '
            f'stroke="#475569" stroke-width="0.25"/>'
        )
    mid_y = (y_top + y_bot) / 2.0
    lines.append(
        f'    <text x="{dim_x - 1.8:.2f}" y="{mid_y:.2f}" class="dim-text" '
        f'transform="rotate(-90 {dim_x - 1.8:.2f} {mid_y:.2f})">'
        f"{model_h:.0f} mm ({model_h/1000.0:.2f} m)</text>"
    )
    lines.append("  </g>")

    # Layer 7: Room labels & net areas
    lines.append('  <g id="layer-annotations">')
    for r in level.rooms:
        cx, cy = tx(r.centroid_mm[0]), ty(r.centroid_mm[1])
        lines.append(
            f'    <text x="{cx:.2f}" y="{cy - 0.8:.2f}" class="room-title">{html.escape(r.label)}</text>'
        )
        lines.append(
            f'    <text x="{cx:.2f}" y="{cy + 2.0:.2f}" class="room-area">{r.area_m2:.2f} m²</text>'
        )
    lines.append("  </g>")

    # Layer 8: Title block, North arrow & 100 mm physical calibration bar
    tb_y = page_h_mm - titleblock_h - 4.0
    lines.append('  <g id="layer-titleblock">')
    lines.append(
        f'    <line x1="4" y1="{tb_y:.2f}" x2="{page_w_mm - 4:.2f}" y2="{tb_y:.2f}" '
        f'stroke="#1e293b" stroke-width="0.35"/>'
    )
    lvl_title = level.label.title()
    suffix = "Plan" if "floor" in lvl_title.lower() else "Floor Plan"
    # Structural columns and beams
    for c in level.columns:
        coords = list(c.polygon.exterior.coords)
        if len(coords) >= 3:
            pts = " ".join(f"{tx(x):.2f},{ty(y):.2f}" for x, y in coords[:-1])
            lines.append(
                f'    <polygon points="{pts}" fill="#334155" stroke="#0f172a" stroke-width="0.35"/>'
            )
    for b in level.beams:
        coords = list(b.footprint.exterior.coords)
        if len(coords) >= 3:
            pts = " ".join(f"{tx(x):.2f},{ty(y):.2f}" for x, y in coords[:-1])
            lines.append(
                f'    <polygon points="{pts}" fill="none" stroke="#64748b" stroke-width="0.25" stroke-dasharray="1.5,1"/>'
            )

    # Roof dashed overhang outlines
    for rf in level.roofs:
        coords = list(rf.polygon.exterior.coords)
        if len(coords) >= 3:
            pts = " ".join(f"{tx(x):.2f},{ty(y):.2f}" for x, y in coords[:-1])
            lines.append(
                f'    <polygon points="{pts}" fill="none" stroke="#b45309" stroke-width="0.3" stroke-dasharray="2.5,1.5"/>'
            )

    # Stairs with tread lines
    for st in level.stairs:
        coords = list(st.polygon.exterior.coords)
        if len(coords) >= 3:
            pts = " ".join(f"{tx(x):.2f},{ty(y):.2f}" for x, y in coords[:-1])
            lines.append(
                f'    <polygon points="{pts}" fill="#f1f5f9" stroke="#334155" stroke-width="0.35"/>'
            )
            ox, oy = st.origin_mm
            rad = math.radians(st.rotation_deg)
            ux, uy = math.cos(rad), math.sin(rad)
            nx, ny = -uy, ux
            for k in range(1, st.steps):
                d = (st.run_mm * k) / st.steps
                x1, y1 = ox + ux * d, oy + uy * d
                x2, y2 = x1 + nx * st.width_mm, y1 + ny * st.width_mm
                lines.append(
                    f'    <line x1="{tx(x1):.2f}" y1="{ty(y1):.2f}" x2="{tx(x2):.2f}" y2="{ty(y2):.2f}" '
                    f'stroke="#475569" stroke-width="0.2"/>'
                )

    # Overall exterior dimension chains (width & depth)
    if level.walls:
        dim_y = ty(miny) + 6.5
        lines.append(
            f'    <line x1="{tx(minx):.2f}" y1="{dim_y:.2f}" x2="{tx(maxx):.2f}" y2="{dim_y:.2f}" '
            f'stroke="#475569" stroke-width="0.25"/>'
        )
        lines.append(
            f'    <text x="{(tx(minx) + tx(maxx)) / 2:.2f}" y="{dim_y - 1.0:.2f}" '
            f'class="cal-label" text-anchor="middle">{(maxx - minx):.0f} mm</text>'
        )
        dim_x = tx(minx) - 6.5
        lines.append(
            f'    <line x1="{dim_x:.2f}" y1="{ty(miny):.2f}" x2="{dim_x:.2f}" y2="{ty(maxy):.2f}" '
            f'stroke="#475569" stroke-width="0.25"/>'
        )
        lines.append(
            f'    <text x="{dim_x - 1.2:.2f}" y="{(ty(miny) + ty(maxy)) / 2:.2f}" '
            f'class="cal-label" text-anchor="middle" transform="rotate(-90 {dim_x - 1.2:.2f} {(ty(miny) + ty(maxy)) / 2:.2f})">{(maxy - miny):.0f} mm</text>'
        )

    heading = title or f"{pgeom.project_label} — {lvl_title} {suffix}"
    lines.append(
        f'    <text x="8" y="{tb_y + 7.0:.2f}" class="tb-title">{html.escape(heading)}</text>'
    )
    total_area = sum(r.area_m2 for r in level.rooms)
    n_doors = sum(1 for w in level.walls for o in w.openings if o.kind == "door")
    n_windows = sum(1 for w in level.walls for o in w.openings if o.kind == "window")
    lines.append(
        f'    <text x="8" y="{tb_y + 12.0:.2f}" class="tb-meta">'
        f"Scale 1:{int(scale_denom)}  |  Elev: {level.elevation_mm:.0f} mm  |  "
        f"H: {level.height_mm:.0f} mm  |  Net Area: {total_area:.2f} m²  |  "
        f"Schedule: {n_doors}D, {n_windows}W</text>"
    )
    from . import __version__

    lines.append(
        f'    <text x="8" y="{tb_y + 16.5:.2f}" class="tb-meta">'
        f"ArchLang v{__version__} Deterministic Plan Export — Conceptual geometry only; verify with licensed architect/engineer.</text>"
    )

    # 100 mm calibration bar
    cal_x = 8.0
    cal_y = tb_y + 20.5
    lines.append(
        f'    <rect x="{cal_x:.2f}" y="{cal_y:.2f}" width="100.00" height="2.00" '
        f'fill="none" stroke="#0f172a" stroke-width="0.25"/>'
    )
    for i in range(0, 100, 20):
        lines.append(
            f'    <rect x="{cal_x + i:.2f}" y="{cal_y:.2f}" width="10.00" height="2.00" fill="#0f172a"/>'
        )
    lines.append(
        f'    <text x="{cal_x + 102.0:.2f}" y="{cal_y + 1.8:.2f}" class="cal-label">100 mm calibration bar</text>'
    )

    # North arrow
    na_x = page_w_mm - 13.0
    na_y = 14.0
    lines.append(
        f'    <g transform="translate({na_x:.2f},{na_y:.2f}) rotate({pgeom.north_angle_deg:.1f})">'
    )
    lines.append('      <circle cx="0" cy="0" r="4.5" fill="none" stroke="#1e293b" stroke-width="0.3"/>')
    lines.append('      <polygon points="0,-4.2 1.6,2.2 0,0.8 -1.6,2.2" fill="#0f172a"/>')
    lines.append('      <text x="0" y="-5.2" class="cal-label" text-anchor="middle" font-weight="700">N</text>')
    lines.append("    </g>")
    lines.append("  </g>")

    lines.append("</svg>\n")
    return "\n".join(lines)
