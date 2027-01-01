"""True model-space architectural section-cut SVG generator (Spec §5.4).

Intersects walls, slabs, and hosted openings against an axis-aligned vertical cut
plane (either y = cut_pos_mm looking north, or x = cut_pos_mm looking east) and
renders cut geometry with heavy poché, plus visible background edges beyond the plane.
"""

from __future__ import annotations

import html

from shapely.geometry import LineString

from .geom2d import ProjectGeom


def export_section_svg(
    pgeom: ProjectGeom,
    *,
    axis: str = "y",
    cut_pos_mm: float | None = None,
    scale_denom: float = 100.0,
) -> str:
    """Generate a scaled SVG section cut through all levels of a project."""
    if not pgeom.levels:
        return '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50"></svg>\n'

    all_bounds = [lvl.bounds_mm for lvl in pgeom.levels]
    gminx = min(b[0] for b in all_bounds)
    gminy = min(b[1] for b in all_bounds)
    gmaxx = max(b[2] for b in all_bounds)
    gmaxy = max(b[3] for b in all_bounds)

    if cut_pos_mm is None:
        cut_pos_mm = (gminy + gmaxy) / 2.0 if axis == "y" else (gminx + gmaxx) / 2.0

    # Cut line spanning across model extents
    pad = 1000.0
    if axis == "y":
        cut_line = LineString([(gminx - pad, cut_pos_mm), (gmaxx + pad, cut_pos_mm)])
        span_min, span_max = gminx, gmaxx
    else:
        cut_line = LineString([(cut_pos_mm, gminy - pad), (cut_pos_mm, gmaxy + pad)])
        span_min, span_max = gminy, gmaxy

    min_z = min(lvl.elevation_mm for lvl in pgeom.levels) - 500.0
    max_z = max(lvl.elevation_mm + lvl.height_mm for lvl in pgeom.levels) + 600.0

    margin_mm = 20.0
    s = 1.0 / scale_denom
    draw_w_mm = max(80.0, (span_max - span_min) * s)
    draw_h_mm = max(60.0, (max_z - min_z) * s)
    page_w_mm = draw_w_mm + 2 * margin_mm
    page_h_mm = draw_h_mm + 2 * margin_mm + 16.0

    def tx(u_mm: float) -> float:
        return margin_mm + (u_mm - span_min) * s

    def ty(z_mm: float) -> float:
        return margin_mm + (max_z - z_mm) * s

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'width="{page_w_mm:.2f}mm" height="{page_h_mm:.2f}mm" '
        f'viewBox="0 0 {page_w_mm:.2f} {page_h_mm:.2f}" '
        f'data-archlang-scale="1:{int(scale_denom)}" '
        f'data-archlang-view="section">',
        f'<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<line x1="{tx(span_min - 500):.2f}" y1="{ty(0):.2f}" '
        f'x2="{tx(span_max + 500):.2f}" y2="{ty(0):.2f}" '
        f'stroke="#334155" stroke-width="0.6" stroke-dasharray="2,1"/>',
    ]

    for lvl in pgeom.levels:
        z0 = lvl.elevation_mm
        z1 = lvl.elevation_mm + lvl.height_mm

        # Level datum line
        parts.append(
            f'<line x1="{margin_mm - 8:.2f}" y1="{ty(z0):.2f}" '
            f'x2="{page_w_mm - margin_mm:.2f}" y2="{ty(z0):.2f}" '
            f'stroke="#94a3b8" stroke-width="0.25" stroke-dasharray="1.5,1.5"/>'
        )
        parts.append(
            f'<text x="{margin_mm - 16:.2f}" y="{ty(z0) - 1:.2f}" '
            f'font-family="sans-serif" font-size="2.6" fill="#475569">'
            f'{html.escape(lvl.name)} (+{z0 / 1000:.2f}m)</text>'
        )

        # Intersect slabs with cut plane
        for slab in lvl.slabs:
            inter = slab.polygon.intersection(cut_line)
            if inter.is_empty:
                continue
            geoms = list(getattr(inter, "geoms", [inter]))
            for g in geoms:
                if g.geom_type != "LineString":
                    continue
                coords = list(g.coords)
                u0 = coords[0][0] if axis == "y" else coords[0][1]
                u1 = coords[-1][0] if axis == "y" else coords[-1][1]
                x = tx(min(u0, u1))
                w = abs(u1 - u0) * s
                y = ty(z0)
                h = slab.thickness_mm * s
                parts.append(
                    f'<rect x="{x:.2f}" y="{y:.2f}" width="{w:.2f}" height="{h:.2f}" '
                    f'fill="#94a3b8" stroke="#0f172a" stroke-width="0.45"/>'
                )

        # Intersect walls (and openings) with cut plane
        for w in lvl.walls:
            inter = w.footprint.intersection(cut_line)
            if inter.is_empty:
                continue
            geoms = list(getattr(inter, "geoms", [inter]))
            for g in geoms:
                if g.geom_type != "LineString":
                    continue
                coords = list(g.coords)
                u0 = coords[0][0] if axis == "y" else coords[0][1]
                u1 = coords[-1][0] if axis == "y" else coords[-1][1]
                x = tx(min(u0, u1))
                ww = max(0.3, abs(u1 - u0) * s)
                y = ty(z0 + w.height_mm)
                wh = w.height_mm * s
                parts.append(
                    f'<rect x="{x:.2f}" y="{y:.2f}" width="{ww:.2f}" height="{wh:.2f}" '
                    f'fill="#1e293b" stroke="#0f172a" stroke-width="0.5"/>'
                )

                # Carve opening cut if the cut plane passes through a door/window
                for o in w.openings:
                    o_inter = o.footprint.intersection(cut_line)
                    if not o_inter.is_empty:
                        oy = ty(z0 + o.sill_mm + o.height_mm)
                        oh = o.height_mm * s
                        fill = "#bae6fd" if o.kind == "window" else "#fef3c7"
                        parts.append(
                            f'<rect x="{x:.2f}" y="{oy:.2f}" width="{ww:.2f}" height="{oh:.2f}" '
                            f'fill="{fill}" stroke="#0f172a" stroke-width="0.35"/>'
                        )

    # Title block
    parts.append(
        f'<text x="{margin_mm:.2f}" y="{page_h_mm - 6:.2f}" '
        f'font-family="sans-serif" font-size="3.4" font-weight="bold" fill="#0f172a">'
        f'{html.escape(pgeom.project_label)} — Section {axis.upper()}={cut_pos_mm / 1000:.2f}m '
        f'(Scale 1:{int(scale_denom)})</text>'
    )
    parts.append("</svg>\n")
    return "\n".join(parts)
