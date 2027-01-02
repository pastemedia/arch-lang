"""Planar half-edge / cell-complex wall-network topology for ArchLang.

Bridges independent `WallGeom` and `RoomGeom` primitives by:
  1. Noding and polygonizing wall centerlines into enclosed planar cells
     (detecting unclosed room leaks and deriving implicit room boundaries).
  2. Identifying collinear / overlapping duplicate shared partition walls so
     quantity takeoffs and coordination audits catch double-counted walls.
  3. Building a room-door-corridor-stair-exterior portal connectivity graph for
     path-based egress and accessibility checks.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from shapely.geometry import LineString, MultiLineString, Point, Polygon
from shapely.ops import polygonize, unary_union

from .geom2d import LevelGeom, OpeningGeom, ProjectGeom, RoomGeom, WallGeom


@dataclass
class DerivedCell:
    index: int
    polygon: Polygon
    area_m2: float
    matched_room: str | None


@dataclass
class SharedWallDuplicate:
    wall_a: str
    wall_b: str
    overlap_length_mm: float
    overlap_area_m2: float


@dataclass
class PortalEdge:
    portal_id: str
    door_name: str
    wall_name: str
    clear_width_mm: float
    point_mm: tuple[float, float]
    space_a: str  # room name, "EXTERIOR", or "CIRCULATION"
    space_b: str


@dataclass
class LevelTopology:
    level: str
    enclosed_cells: list[DerivedCell] = field(default_factory=list)
    unclosed_rooms: list[str] = field(default_factory=list)
    duplicate_partitions: list[SharedWallDuplicate] = field(default_factory=list)
    portals: list[PortalEdge] = field(default_factory=list)
    adjacency: dict[str, list[tuple[str, float, float, str]]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "enclosed_cell_count": len(self.enclosed_cells),
            "enclosed_cells": [
                {
                    "index": c.index,
                    "area_m2": round(c.area_m2, 3),
                    "matched_room": c.matched_room,
                }
                for c in self.enclosed_cells
            ],
            "unclosed_rooms": self.unclosed_rooms,
            "duplicate_partitions": [
                {
                    "wall_a": d.wall_a,
                    "wall_b": d.wall_b,
                    "overlap_length_mm": round(d.overlap_length_mm, 1),
                    "overlap_area_m2": round(d.overlap_area_m2, 3),
                }
                for d in self.duplicate_partitions
            ],
            "portals": [
                {
                    "portal_id": p.portal_id,
                    "door": f"{p.wall_name}.{p.door_name}",
                    "clear_width_mm": round(p.clear_width_mm, 1),
                    "point_mm": [round(p.point_mm[0], 1), round(p.point_mm[1], 1)],
                    "connects": [p.space_a, p.space_b],
                }
                for p in self.portals
            ],
        }


def derive_enclosed_cells(lvl: LevelGeom) -> tuple[list[DerivedCell], list[str]]:
    """Node wall centerlines (planar half-edge arrangement) and extract enclosed face polygons."""
    lines = [
        LineString([w.start_mm, w.end_mm])
        for w in lvl.walls
        if math.hypot(w.end_mm[0] - w.start_mm[0], w.end_mm[1] - w.start_mm[1]) > 1.0
    ]
    if not lines:
        return [], [r.name for r in lvl.rooms]

    # unary_union nodes all T/X/L intersections into a planar arrangement
    noded = unary_union(MultiLineString(lines))
    polys = list(polygonize(noded))
    cells: list[DerivedCell] = []
    matched_rooms: set[str] = set()

    for idx, poly in enumerate(polys, start=1):
        if poly.area < 1e4:  # < 0.01 m2 sliver
            continue
        best_room: str | None = None
        best_iou = 0.0
        for r in lvl.rooms:
            inter = poly.intersection(r.polygon).area
            if inter <= 0:
                continue
            union_a = poly.area + r.polygon.area - inter
            iou = inter / max(1.0, union_a)
            if iou > best_iou and iou >= 0.35:
                best_iou = iou
                best_room = r.name
        if best_room:
            matched_rooms.add(best_room)
        cells.append(
            DerivedCell(
                index=idx,
                polygon=poly,
                area_m2=poly.area / 1e6,
                matched_room=best_room,
            )
        )

    # A declared room is considered enclosed if either matched to a planar cell or >=85% covered by union of cells+walls
    cell_union = unary_union([c.polygon for c in cells] + [w.footprint for w in lvl.walls]) if cells else None
    unclosed: list[str] = []
    for r in lvl.rooms:
        if r.name in matched_rooms:
            continue
        if cell_union is not None and r.polygon.area > 0:
            cov = cell_union.intersection(r.polygon).area / r.polygon.area
            if cov >= 0.85:
                continue
        unclosed.append(r.name)
    return cells, unclosed


def detect_duplicate_shared_walls(lvl: LevelGeom) -> list[SharedWallDuplicate]:
    """Detect parallel/collinear overlapping walls (e.g. shared room partitions declared twice)."""
    dups: list[SharedWallDuplicate] = []
    walls = lvl.walls
    for i in range(len(walls)):
        wa = walls[i]
        va = (wa.end_mm[0] - wa.start_mm[0], wa.end_mm[1] - wa.start_mm[1])
        la = math.hypot(va[0], va[1])
        if la < 1.0:
            continue
        for j in range(i + 1, len(walls)):
            wb = walls[j]
            vb = (wb.end_mm[0] - wb.start_mm[0], wb.end_mm[1] - wb.start_mm[1])
            lb = math.hypot(vb[0], vb[1])
            if lb < 1.0:
                continue
            # Check nearly parallel: |cross| / (la * lb) < sin(5 deg)
            cross = abs(va[0] * vb[1] - va[1] * vb[0]) / (la * lb)
            if cross > 0.087:
                continue
            inter = wa.footprint.intersection(wb.footprint)
            if inter.is_empty:
                continue
            min_thk = max(1.0, min(wa.thickness_mm, wb.thickness_mm))
            est_len = inter.area / min_thk
            # Corner T-junction overlap length is ~thickness; collinear duplicate is >> max thickness
            if est_len > max(wa.thickness_mm, wb.thickness_mm) * 1.5:
                dups.append(
                    SharedWallDuplicate(
                        wall_a=wa.name,
                        wall_b=wb.name,
                        overlap_length_mm=est_len,
                        overlap_area_m2=inter.area / 1e6,
                    )
                )
    return dups


def _space_at_point(
    pt: tuple[float, float],
    rooms: list[RoomGeom],
    envelope: Polygon | None,
) -> str:
    p = Point(pt)
    for r in rooms:
        if r.polygon.buffer(35.0).contains(p):
            return r.name
    if envelope is not None and not envelope.buffer(80.0).contains(p):
        return "EXTERIOR"
    return "CIRCULATION"


def _level_envelope(lvl: LevelGeom) -> Polygon | None:
    polys: list[Polygon] = [s.polygon for s in lvl.slabs] + [r.polygon for r in lvl.rooms] + [w.footprint for w in lvl.walls]
    if not polys:
        return None
    u = unary_union(polys)
    return u.convex_hull if not u.is_empty else None


def _door_centre_and_normal(w: WallGeom, op: OpeningGeom) -> tuple[tuple[float, float], tuple[float, float]]:
    cx = (op.p1_mm[0] + op.p2_mm[0]) * 0.5
    cy = (op.p1_mm[1] + op.p2_mm[1]) * 0.5
    return (cx, cy), op.normal


def build_level_topology(lvl: LevelGeom, *, is_ground_level: bool = False) -> LevelTopology:
    cells, unclosed = derive_enclosed_cells(lvl)
    dups = detect_duplicate_shared_walls(lvl)
    env = _level_envelope(lvl)

    # Determine exterior boundary box of walls/slabs
    all_x: list[float] = []
    all_y: list[float] = []
    for w in lvl.walls:
        all_x.extend((w.start_mm[0], w.end_mm[0]))
        all_y.extend((w.start_mm[1], w.end_mm[1]))
    for s in lvl.slabs:
        bx0, by0, bx1, by1 = s.polygon.bounds
        all_x.extend((bx0, bx1))
        all_y.extend((by0, by1))

    portals: list[PortalEdge] = []
    for w in lvl.walls:
        probe_d = w.thickness_mm * 0.5 + 180.0
        on_perim = False
        if all_x and all_y:
            minx, maxx = min(all_x), max(all_x)
            miny, maxy = min(all_y), max(all_y)
            sx, sy = w.start_mm
            ex, ey = w.end_mm
            on_perim = (
                (abs(sx - minx) < 250 and abs(ex - minx) < 250)
                or (abs(sx - maxx) < 250 and abs(ex - maxx) < 250)
                or (abs(sy - miny) < 250 and abs(ey - miny) < 250)
                or (abs(sy - maxy) < 250 and abs(ey - maxy) < 250)
            )
        for op in w.openings:
            if op.kind != "door":
                continue
            (cx, cy), (nx, ny) = _door_centre_and_normal(w, op)
            side_plus = (cx + nx * probe_d, cy + ny * probe_d)
            side_minus = (cx - nx * probe_d, cy - ny * probe_d)
            sa = _space_at_point(side_plus, lvl.rooms, env)
            sb = _space_at_point(side_minus, lvl.rooms, env)
            if on_perim and sa == sb and is_ground_level:
                sb = "EXTERIOR"
            elif on_perim and "CIRCULATION" in (sa, sb) and is_ground_level:
                if sa == "CIRCULATION":
                    sa = "EXTERIOR"
                else:
                    sb = "EXTERIOR"
            portals.append(
                PortalEdge(
                    portal_id=f"{lvl.name}.{w.name}.{op.name}",
                    door_name=op.name,
                    wall_name=w.name,
                    clear_width_mm=op.width_mm,
                    point_mm=(cx, cy),
                    space_a=sa,
                    space_b=sb,
                )
            )

    adj: dict[str, list[tuple[str, float, float, str]]] = {}
    room_centroids = {r.name: r.centroid_mm for r in lvl.rooms}
    for p in portals:
        ca = room_centroids.get(p.space_a, p.point_mm)
        cb = room_centroids.get(p.space_b, p.point_mm)
        dist = math.hypot(ca[0] - p.point_mm[0], ca[1] - p.point_mm[1]) + math.hypot(
            cb[0] - p.point_mm[0], cb[1] - p.point_mm[1]
        )
        adj.setdefault(p.space_a, []).append((p.space_b, dist, p.clear_width_mm, p.portal_id))
        adj.setdefault(p.space_b, []).append((p.space_a, dist, p.clear_width_mm, p.portal_id))

    return LevelTopology(
        level=lvl.name,
        enclosed_cells=cells,
        unclosed_rooms=unclosed,
        duplicate_partitions=dups,
        portals=portals,
        adjacency=adj,
    )


def analyze_project_topology(pgeom: ProjectGeom) -> dict[str, Any]:
    base_z = min((l.elevation_mm for l in pgeom.levels), default=0.0)
    levels = [
        build_level_topology(lvl, is_ground_level=(abs(lvl.elevation_mm - base_z) <= 1.0))
        for lvl in pgeom.levels
    ]
    return {
        "schema": "archtopo/0.1",
        "project": pgeom.project_name,
        "levels": [lt.to_dict() for lt in levels],
        "summary": {
            "total_enclosed_cells": sum(len(l.enclosed_cells) for l in levels),
            "unclosed_rooms": sum(len(l.unclosed_rooms) for l in levels),
            "duplicate_partitions": sum(len(l.duplicate_partitions) for l in levels),
            "door_portals": sum(len(l.portals) for l in levels),
        },
    }
