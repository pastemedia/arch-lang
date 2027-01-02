"""Analytical structural stick-model exporter (ETABS / OpenSees-ready JSON).

Emits a deterministic `archanalytical/0.2` centreline model:
  - nodes at column centroids (ArchLang column `origin` is the min-corner, so the
    centroid is origin + size/2) with fixed restraints at the base / footings
  - column frames spanning each level's floor to its top (z0 -> z0 + height)
  - beam frames on the framing plane at the top of their level, with endpoints
    snapped to column centroids and split at every intermediate column, so the
    frame graph is connected (beams share nodes with column tops)
  - slab areas on their level's floor plane (which is the framing plane of the
    level below), with conceptual dead/live loads

Conceptual only — NOT stamped engineering design.
"""

from __future__ import annotations

import json
import math
from typing import Any

from .geom2d import ProjectGeom
from .sema import SemanticModel
from .units import DimKind, Quantity


def _qty_mm(val: Any, default: float = 0.0) -> float:
    if isinstance(val, Quantity) and val.kind == DimKind.LENGTH:
        return val.to_mm()
    return default


def _footing_rects(model: SemanticModel | None) -> list[tuple[float, float, float, float]]:
    """Footing plan rectangles (min-corner origin convention, same as columns/rooms)."""
    rects: list[tuple[float, float, float, float]] = []
    if model is None:
        return rects
    for e in model.by_uid.values():
        if e.kind != "footing":
            continue
        orig = e.properties.get("origin")
        size = e.properties.get("size")
        if isinstance(orig, tuple) and isinstance(size, tuple) and len(orig) >= 2 and len(size) >= 2:
            x0, y0 = _qty_mm(orig[0]), _qty_mm(orig[1])
            rects.append((x0, y0, x0 + _qty_mm(size[0]), y0 + _qty_mm(size[1])))
    return rects


def export_analytical_model(
    pgeom: ProjectGeom,
    model: SemanticModel | None = None,
) -> dict[str, Any]:
    """Build a connected centreline structural analytical stick model dictionary."""
    node_map: dict[tuple[int, int, int], int] = {}
    nodes: list[dict[str, Any]] = []
    frames: list[dict[str, Any]] = []
    areas: list[dict[str, Any]] = []

    def get_node(x: float, y: float, z: float, restraint: str | None = None) -> str:
        key = (round(x), round(y), round(z))
        idx = node_map.get(key)
        if idx is None:
            idx = len(nodes)
            node_map[key] = idx
            nodes.append({
                "id": f"N{idx + 1:04d}",
                "x_mm": round(x, 1),
                "y_mm": round(y, 1),
                "z_mm": round(z, 1),
                "restraint": "free",
            })
        if restraint is not None:
            nodes[idx]["restraint"] = restraint
        return nodes[idx]["id"]

    footings = _footing_rects(model)
    base_z = min((lvl.elevation_mm for lvl in pgeom.levels), default=0.0)

    col_idx = 0
    beam_idx = 0
    area_idx = 0
    unsnapped_beam_ends = 0
    base_without_footing: list[str] = []
    for lvl in pgeom.levels:
        z0 = lvl.elevation_mm
        z_top = z0 + lvl.height_mm
        centres: list[tuple[str, float, float, float, float]] = []  # name, cx, cy, half_w, half_d
        for col in lvl.columns:
            cx = col.origin_mm[0] + col.size_mm[0] / 2.0
            cy = col.origin_mm[1] + col.size_mm[1] / 2.0
            centres.append((col.name, cx, cy, col.size_mm[0] / 2.0, col.size_mm[1] / 2.0))
            restraint = None
            if abs(z0 - base_z) <= 1.0:
                # Base-level column: fixed support (isolated footing assumed).
                restraint = "fixed"
                if footings and not any(
                    fx0 <= cx <= fx1 and fy0 <= cy <= fy1 for fx0, fy0, fx1, fy1 in footings
                ):
                    base_without_footing.append(f"{lvl.name}.{col.name}")
            n_bot = get_node(cx, cy, z0, restraint)
            n_top = get_node(cx, cy, z0 + col.height_mm)
            col_idx += 1
            frames.append({
                "id": f"C{col_idx:04d}",
                "name": f"{lvl.name}.{col.name}",
                "kind": "column",
                "level": lvl.name,
                "i_node": n_bot,
                "j_node": n_top,
                "width_mm": round(col.size_mm[0], 1),
                "depth_mm": round(col.size_mm[1], 1),
                "length_mm": round(col.height_mm, 1),
                "material_hint": col.material or "M25_concrete",
            })

        for bm in lvl.beams:
            sx, sy = bm.start_mm
            ex, ey = bm.end_mm
            dx, dy = ex - sx, ey - sy
            blen = math.hypot(dx, dy)
            if blen <= 1e-6:
                continue
            ux, uy = dx / blen, dy / blen
            # Columns whose section the beam centreline passes through (or ends inside)
            stations: list[tuple[float, float, float]] = []
            for _, cx, cy, hw, hd in centres:
                t = (cx - sx) * ux + (cy - sy) * uy
                perp = abs(-(cx - sx) * uy + (cy - sy) * ux)
                reach = max(hw, hd) + bm.width_mm / 2.0
                if perp <= reach and -reach <= t <= blen + reach:
                    stations.append((t, cx, cy))
            stations.sort()
            pts: list[tuple[float, float]] = []
            if not stations or stations[0][0] > max(300.0, bm.width_mm):
                pts.append((sx, sy))
                unsnapped_beam_ends += 1
            pts.extend((cx, cy) for _, cx, cy in stations)
            if not stations or stations[-1][0] < blen - max(300.0, bm.width_mm):
                pts.append((ex, ey))
                unsnapped_beam_ends += 1
            for (ax, ay), (bx, by) in zip(pts, pts[1:]):
                seg = math.hypot(bx - ax, by - ay)
                if seg <= 1.0:
                    continue
                beam_idx += 1
                frames.append({
                    "id": f"B{beam_idx:04d}",
                    "name": f"{lvl.name}.{bm.name}",
                    "kind": "beam",
                    "level": lvl.name,
                    "i_node": get_node(ax, ay, z_top),
                    "j_node": get_node(bx, by, z_top),
                    "width_mm": round(bm.width_mm, 1),
                    "depth_mm": round(bm.depth_mm, 1),
                    "length_mm": round(seg, 1),
                    "material_hint": bm.material or "M25_concrete",
                })

        for sl in lvl.slabs:
            coords = list(sl.polygon.exterior.coords)
            if len(coords) >= 4 and coords[0] == coords[-1]:
                coords = coords[:-1]
            holes = [
                [[round(x, 1), round(y, 1)] for x, y in list(ring.coords)[:-1]]
                for ring in sl.polygon.interiors
            ]
            area_idx += 1
            areas.append({
                "id": f"S{area_idx:04d}",
                "name": f"{lvl.name}.{sl.name}",
                "kind": "slab",
                "level": lvl.name,
                "elevation_mm": round(z0, 1),
                "thickness_mm": round(sl.thickness_mm, 1),
                "area_m2": round(sl.polygon.area / 1e6, 3),
                "polygon_mm": [[round(x, 1), round(y, 1)] for x, y in coords],
                "holes_mm": holes,
                "conceptual_dead_kn_m2": round((sl.thickness_mm / 1000.0) * 25.0 + 1.5, 2),
                "conceptual_live_kn_m2": 2.0,
            })

    # Connectivity report (union-find over frames)
    parent: dict[str, str] = {}

    def find(a: str) -> str:
        while parent.setdefault(a, a) != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for f in frames:
        ra, rb = find(f["i_node"]), find(f["j_node"])
        if ra != rb:
            parent[ra] = rb
    components = len({find(n) for f in frames for n in (f["i_node"], f["j_node"])})

    return {
        "schema": "archanalytical/0.2",
        "project": pgeom.project_name,
        "units": {"length": "mm", "force": "kN", "pressure": "kN/m2"},
        "disclaimer": "Conceptual analytical stick model for ETABS/OpenSees import — verify section properties, soil SBC, and seismic loads (IS 1893 / IS 13920).",
        "summary": {
            "nodes": len(nodes),
            "supports": sum(1 for n in nodes if n["restraint"] != "free"),
            "columns": sum(1 for f in frames if f["kind"] == "column"),
            "beams": sum(1 for f in frames if f["kind"] == "beam"),
            "slabs": len(areas),
            "connected_components": components,
            "unsnapped_beam_ends": unsnapped_beam_ends,
            "base_columns_without_footing": base_without_footing,
        },
        "nodes": nodes,
        "frames": frames,
        "areas": areas,
    }


def export_analytical_json(pgeom: ProjectGeom, model: SemanticModel | None = None) -> str:
    return json.dumps(export_analytical_model(pgeom, model), indent=2) + "\n"
