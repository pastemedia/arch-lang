"""Standards-compliant ASCII R12 (AC1009) DXF exporter (Spec §5.4, §10)."""

from __future__ import annotations

import math

from shapely.geometry import MultiPolygon, Polygon

from .geom2d import LevelGeom, ProjectGeom


def _dxf_poly(out: list[str], poly: Polygon, layer: str) -> None:
    coords = list(poly.exterior.coords)
    if len(coords) < 3:
        return
    # Drop closing duplicate vertex since flag 1 closes polyline
    if coords[0] == coords[-1]:
        coords = coords[:-1]
    out.extend(["0", "POLYLINE", "8", layer, "66", "1", "70", "1"])
    for x, y in coords:
        out.extend(["0", "VERTEX", "8", layer, "10", f"{x:.4f}", "20", f"{y:.4f}", "30", "0.0"])
    out.extend(["0", "SEQEND", "8", layer])


def _dxf_line(
    out: list[str],
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    layer: str,
) -> None:
    out.extend(
        [
            "0",
            "LINE",
            "8",
            layer,
            "10",
            f"{x1:.4f}",
            "20",
            f"{y1:.4f}",
            "30",
            "0.0",
            "11",
            f"{x2:.4f}",
            "21",
            f"{y2:.4f}",
            "31",
            "0.0",
        ]
    )


def _dxf_arc(
    out: list[str],
    cx: float,
    cy: float,
    radius: float,
    start_deg: float,
    end_deg: float,
    layer: str,
) -> None:
    out.extend(
        [
            "0",
            "ARC",
            "8",
            layer,
            "10",
            f"{cx:.4f}",
            "20",
            f"{cy:.4f}",
            "30",
            "0.0",
            "40",
            f"{radius:.4f}",
            "50",
            f"{start_deg:.4f}",
            "51",
            f"{end_deg:.4f}",
        ]
    )


def _dxf_text(
    out: list[str], x: float, y: float, text: str, height: float, layer: str
) -> None:
    out.extend(
        [
            "0",
            "TEXT",
            "8",
            layer,
            "10",
            f"{x:.4f}",
            "20",
            f"{y:.4f}",
            "30",
            "0.0",
            "40",
            f"{height:.2f}",
            "1",
            text,
        ]
    )


def export_level_dxf(pgeom: ProjectGeom, level: LevelGeom) -> str:
    """Export level geometry to ASCII DXF R12 in millimetres."""
    out: list[str] = []

    # HEADER section
    out.extend(
        [
            "0",
            "SECTION",
            "2",
            "HEADER",
            "9",
            "$ACADVER",
            "1",
            "AC1009",
            "9",
            "$INSUNITS",
            "70",
            "4",  # millimetres
            "0",
            "ENDSEC",
        ]
    )

    # TABLES section (LAYER table)
    layers = [
        ("A-WALL", "7"),
        ("A-DOOR", "3"),
        ("A-GLAZ", "4"),
        ("A-ROOM", "8"),
        ("A-FURN", "9"),
        ("A-ANNO-TEXT", "7"),
    ]
    out.extend(
        [
            "0",
            "SECTION",
            "2",
            "TABLES",
            "0",
            "TABLE",
            "2",
            "LAYER",
            "70",
            str(len(layers)),
        ]
    )
    for lname, color in layers:
        out.extend(
            [
                "0",
                "LAYER",
                "2",
                lname,
                "70",
                "0",
                "62",
                color,
                "6",
                "CONTINUOUS",
            ]
        )
    out.extend(["0", "ENDTAB", "0", "ENDSEC"])

    # ENTITIES section
    out.extend(["0", "SECTION", "2", "ENTITIES"])

    # Rooms
    for r in level.rooms:
        _dxf_poly(out, r.polygon, "A-ROOM")
        _dxf_text(
            out,
            r.centroid_mm[0],
            r.centroid_mm[1],
            f"{r.label} ({r.area_m2:.2f} m2)",
            180.0,
            "A-ANNO-TEXT",
        )

    # Cut walls
    cut_geom = level.wall_union_footprint
    if cut_geom is not None:
        for w in level.walls:
            for o in w.openings:
                cut_geom = cut_geom.difference(o.footprint)
        if isinstance(cut_geom, Polygon):
            _dxf_poly(out, cut_geom, "A-WALL")
        elif isinstance(cut_geom, MultiPolygon):
            for p in cut_geom.geoms:
                _dxf_poly(out, p, "A-WALL")

    # Doors & Windows
    for w in level.walls:
        for o in w.openings:
            if o.kind == "door":
                x1, y1 = o.p1_mm
                x2, y2 = o.p2_mm
                nx, ny = o.normal
                sign = -1.0 if "out" in o.swing else 1.0
                lx = x1 + nx * sign * o.width_mm
                ly = y1 + ny * sign * o.width_mm
                _dxf_line(out, x1, y1, lx, ly, "A-DOOR")
                a1 = math.degrees(math.atan2(y2 - y1, x2 - x1)) % 360.0
                a2 = math.degrees(math.atan2(ly - y1, lx - x1)) % 360.0
                # Ensure shortest 90-degree CCW arc
                diff = (a2 - a1) % 360.0
                if diff <= 180.0:
                    _dxf_arc(out, x1, y1, o.width_mm, a1, a2, "A-DOOR")
                else:
                    _dxf_arc(out, x1, y1, o.width_mm, a2, a1, "A-DOOR")
            else:
                _dxf_poly(out, o.footprint, "A-GLAZ")
                _dxf_line(out, o.p1_mm[0], o.p1_mm[1], o.p2_mm[0], o.p2_mm[1], "A-GLAZ")

    # Furniture
    for f in level.furniture:
        _dxf_poly(out, f.polygon, "A-FURN")

    out.extend(["0", "ENDSEC", "0", "EOF"])
    return "\n".join(out) + "\n"
