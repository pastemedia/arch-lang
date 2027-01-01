"""Multi-storey 2D architectural elevation SVG exporter (Spec §5.4).

Projects model-space walls, doors, windows (at exact sill and lintel heights),
and storey datum lines onto an orthographic south/north/east/west elevation plane
at exact paper scale with a 100 mm calibration bar.
"""

from __future__ import annotations

import html
from typing import Optional

from .geom2d import ProjectGeom, WallGeom


def _project_point_horizontal(x: float, y: float, direction: str) -> tuple[float, float]:
    """Return (u_horizontal, depth_toward_viewer) for a given viewing direction."""
    # Looking NORTH at the SOUTH facade: u = x, depth = -y (smaller y is closer)
    if direction == "south":
        return (x, -y)
    # Looking SOUTH at the NORTH facade: u = -x, depth = y
    if direction == "north":
        return (-x, y)
    # Looking WEST at the EAST facade: u = y, depth = x
    if direction == "east":
        return (y, x)
    # Looking EAST at the WEST facade: u = -y, depth = -x
    return (-y, -x)


def export_elevation_svg(
    pgeom: ProjectGeom,
    *,
    direction: str = "south",
    scale_denom: float = 100.0,
    title: Optional[str] = None,
) -> str:
    """Render an orthographic elevation SVG across all levels of a project."""
    scale = 1.0 / scale_denom
    if not pgeom.levels:
        return '<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="100mm"/>\n'

    # Gather all horizontal extents and vertical extents
    us: list[float] = []
    zs: list[float] = [0.0]
    for lvl in pgeom.levels:
        zs.append(lvl.elevation_mm)
        zs.append(lvl.elevation_mm + lvl.height_mm)
        for w in lvl.walls:
            u1, _ = _project_point_horizontal(w.start_mm[0], w.start_mm[1], direction)
            u2, _ = _project_point_horizontal(w.end_mm[0], w.end_mm[1], direction)
            us.extend([u1, u2])

    min_u = min(us) if us else 0.0
    max_u = max(us) if us else 10000.0
    min_z = min(zs)
    max_z = max(zs)

    model_w = max(max_u - min_u, 1000.0)
    model_h = max(max_z - min_z, 3000.0)

    margin_x = 24.0
    margin_top = 18.0
    titleblock_h = 26.0

    elev_w_mm = model_w * scale
    elev_h_mm = model_h * scale
    page_w_mm = max(elev_w_mm + 66.0, 166.0)
    page_h_mm = max(elev_h_mm + margin_top + 16.0 + titleblock_h, 110.0)

    off_x = 18.0
    off_y = margin_top

    def tu(u_mm: float) -> float:
        return off_x + (u_mm - min_u) * scale

    def tz(z_mm: float) -> float:
        return off_y + (max_z - z_mm) * scale

    lines: list[str] = []
    lines.append('<?xml version="1.0" encoding="UTF-8"?>')
    lines.append(
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'width="{page_w_mm:.2f}mm" height="{page_h_mm:.2f}mm" '
        f'viewBox="0 0 {page_w_mm:.2f} {page_h_mm:.2f}" '
        f'data-archlang-view="elevation" data-direction="{direction}" '
        f'data-archlang-scale="1:{int(scale_denom)}">'
    )
    lines.append("  <defs>")
    lines.append(
        '    <style>'
        'text { font-family: "DejaVu Sans", Arial, Helvetica, sans-serif; }'
        ".datum { font-size: 2.1px; fill: #334155; }"
        ".tb-title { font-size: 4.0px; font-weight: 700; fill: #0f172a; }"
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

    # Painter's algorithm: sort walls from farthest to closest to viewer
    wall_items: list[tuple[float, float, WallGeom]] = []
    for lvl in pgeom.levels:
        for w in lvl.walls:
            u1, d1 = _project_point_horizontal(w.start_mm[0], w.start_mm[1], direction)
            u2, d2 = _project_point_horizontal(w.end_mm[0], w.end_mm[1], direction)
            if abs(u2 - u1) < 10.0:
                continue  # Perpendicular edge-on wall
            avg_depth = (d1 + d2) / 2.0
            wall_items.append((avg_depth, lvl.elevation_mm, w))

    # Draw farthest first, closest last
    wall_items.sort(key=lambda item: item[0])

    lines.append('  <g id="layer-elevation-walls">')
    for _, base_z, w in wall_items:
        u1, _ = _project_point_horizontal(w.start_mm[0], w.start_mm[1], direction)
        u2, _ = _project_point_horizontal(w.end_mm[0], w.end_mm[1], direction)
        x_l = tu(min(u1, u2))
        x_r = tu(max(u1, u2))
        y_top = tz(base_z + w.height_mm)
        y_bot = tz(base_z)
        lines.append(
            f'    <rect x="{x_l:.2f}" y="{y_top:.2f}" width="{x_r - x_l:.2f}" height="{y_bot - y_top:.2f}" '
            f'fill="#f8fafc" stroke="#1e293b" stroke-width="0.35" data-uid="{w.uid}"/>'
        )

        # Draw openings on this wall
        for o in w.openings:
            ou1, _ = _project_point_horizontal(o.p1_mm[0], o.p1_mm[1], direction)
            ou2, _ = _project_point_horizontal(o.p2_mm[0], o.p2_mm[1], direction)
            ox_l = tu(min(ou1, ou2))
            ox_r = tu(max(ou1, ou2))
            oy_top = tz(base_z + o.sill_mm + o.height_mm)
            oy_bot = tz(base_z + o.sill_mm)
            if o.kind == "door":
                lines.append(
                    f'    <rect x="{ox_l:.2f}" y="{oy_top:.2f}" width="{ox_r - ox_l:.2f}" height="{oy_bot - oy_top:.2f}" '
                    f'fill="#cbd5e1" stroke="#0f172a" stroke-width="0.3"/>'
                )
            else:
                lines.append(
                    f'    <rect x="{ox_l:.2f}" y="{oy_top:.2f}" width="{ox_r - ox_l:.2f}" height="{oy_bot - oy_top:.2f}" '
                    f'fill="#e0f2fe" stroke="#0284c7" stroke-width="0.32"/>'
                )
                # Center mullion
                mx = (ox_l + ox_r) / 2.0
                lines.append(
                    f'    <line x1="{mx:.2f}" y1="{oy_top:.2f}" x2="{mx:.2f}" y2="{oy_bot:.2f}" '
                    f'stroke="#0284c7" stroke-width="0.2"/>'
                )
    lines.append("  </g>")

    # Ground line & Storey datum markers
    lines.append('  <g id="layer-datums">')
    gl_y = tz(0.0)
    lines.append(
        f'    <line x1="{off_x - 8:.2f}" y1="{gl_y:.2f}" x2="{off_x + elev_w_mm + 8:.2f}" y2="{gl_y:.2f}" '
        f'stroke="#0f172a" stroke-width="0.6"/>'
    )
    datum_levels: list[tuple[str, float]] = []
    for lvl in pgeom.levels:
        datum_levels.append((lvl.label.title(), lvl.elevation_mm))
    top_lvl = max(pgeom.levels, key=lambda l: l.elevation_mm + l.height_mm)
    datum_levels.append(("Roof / Parapet", top_lvl.elevation_mm + top_lvl.height_mm))

    for dlabel, z_mm in datum_levels:
        zy = tz(z_mm)
        lines.append(
            f'    <line x1="{off_x + elev_w_mm + 2:.2f}" y1="{zy:.2f}" x2="{off_x + elev_w_mm + 10:.2f}" y2="{zy:.2f}" '
            f'stroke="#64748b" stroke-width="0.2" stroke-dasharray="1.2,0.8"/>'
        )
        lines.append(
            f'    <text x="{off_x + elev_w_mm + 11:.2f}" y="{zy + 0.7:.2f}" class="datum">'
            f"{html.escape(dlabel)} (+{z_mm/1000.0:.2f}m)</text>"
        )
    lines.append("  </g>")

    # Title block & 100 mm calibration bar
    tb_y = page_h_mm - titleblock_h - 4.0
    lines.append('  <g id="layer-titleblock">')
    lines.append(
        f'    <line x1="4" y1="{tb_y:.2f}" x2="{page_w_mm - 4:.2f}" y2="{tb_y:.2f}" '
        f'stroke="#1e293b" stroke-width="0.35"/>'
    )
    heading = title or f"{pgeom.project_label} — {direction.title()} Elevation"
    lines.append(
        f'    <text x="8" y="{tb_y + 7.0:.2f}" class="tb-title">{html.escape(heading)}</text>'
    )
    lines.append(
        f'    <text x="8" y="{tb_y + 12.0:.2f}" class="tb-meta">'
        f"Scale 1:{int(scale_denom)}  |  Storeys: {len(pgeom.levels)}  |  "
        f"Overall Height: {(max_z - min_z)/1000.0:.2f} m</text>"
    )
    lines.append(
        f'    <text x="8" y="{tb_y + 16.5:.2f}" class="tb-meta">'
        f"ArchLang v0.2 Deterministic Elevation Export — Conceptual geometry only.</text>"
    )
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
    lines.append("  </g>")
    lines.append("</svg>\n")
    return "\n".join(lines)
