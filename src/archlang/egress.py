"""Path-based egress & barrier-free accessibility analyzer (`arch egress`).

Replaces straight-line Euclidean room-to-exit approximations with a true planar
navigation graph:
  - Solid wall segments (minus door opening intervals) act as impassable barriers.
  - Navigation waypoints include room centroids, door portals (gated by clear
    leaf width), corridor/circulation waypoints, stair entry/landing nodes, and
    ground-level exterior exit doors (or open-stilt perimeter exits).
  - Edges are added between waypoints whose connecting line segment does NOT
    cross any solid wall obstacle, and Dijkstra shortest paths compute actual
    walking travel distance, trapped habitable rooms, dead-end corridors, and
    1500 mm wheelchair turning-circle accessibility compliance.
"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field
from typing import Any

from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.ops import unary_union

from .geom2d import LevelGeom, ProjectGeom

HABITABLE_OR_OCCUPIED = {
    "living",
    "bedroom",
    "study",
    "dining",
    "kitchen",
    "office",
    "retail",
}

NBC_TRAVEL_LIMIT_M = 22.5
NBC_DEAD_END_LIMIT_M = 6.0
MIN_EGRESS_DOOR_MM = 750.0
ACCESSIBLE_DOOR_MM = 900.0
WHEELCHAIR_TURN_DIAMETER_MM = 1500.0


@dataclass
class RoomEgressPath:
    level: str
    room: str
    use: str
    reachable: bool
    walking_distance_m: float | None
    straight_line_m: float | None
    min_door_width_mm: float | None
    accessible_route: bool
    exit_target: str | None
    waypoints_mm: list[tuple[float, float]] = field(default_factory=list)


def _solid_wall_obstacles(lvl: LevelGeom) -> Polygon | MultiPolygon:
    """Build solid wall obstacle union with door portals punched clean through."""
    if not lvl.walls:
        return Polygon()
    wall_polys = [w.footprint for w in lvl.walls if not w.footprint.is_empty]
    if not wall_polys:
        return Polygon()
    solid = unary_union(wall_polys)
    door_voids: list[Polygon] = []
    for w in lvl.walls:
        # Punch a slightly buffered clear portal across the wall thickness for every door
        for op in w.openings:
            if op.kind == "door" and op.width_mm >= 500.0:
                # Trim 30 mm off door ends so corner jambs remain distinct, expand normal across wall face
                nx, ny = op.normal
                cx = (op.p1_mm[0] + op.p2_mm[0]) * 0.5
                cy = (op.p1_mm[1] + op.p2_mm[1]) * 0.5
                dx = op.p2_mm[0] - op.p1_mm[0]
                dy = op.p2_mm[1] - op.p1_mm[1]
                dlen = max(1.0, math.hypot(dx, dy))
                ux, uy = dx / dlen, dy / dlen
                hw = max(100.0, op.width_mm * 0.5 - 20.0)
                hn = w.thickness_mm + 80.0
                pts = [
                    (cx - ux * hw - nx * hn, cy - uy * hw - ny * hn),
                    (cx + ux * hw - nx * hn, cy + uy * hw - ny * hn),
                    (cx + ux * hw + nx * hn, cy + uy * hw + ny * hn),
                    (cx - ux * hw + nx * hn, cy - uy * hw + ny * hn),
                ]
                door_voids.append(Polygon(pts))
    if door_voids:
        solid = solid.difference(unary_union(door_voids))
    return solid


def _segment_clear(a: tuple[float, float], b: tuple[float, float], obstacles: Polygon | MultiPolygon) -> bool:
    if obstacles.is_empty:
        return True
    if math.hypot(b[0] - a[0], b[1] - a[1]) <= 1.0:
        return True
    seg = LineString([a, b])
    inter = seg.intersection(obstacles)
    if inter.is_empty:
        return True
    # Allow tiny graze tolerance (< 5 mm)
    return getattr(inter, "length", 0.0) <= 5.0


def _room_accepts_wheelchair_circle(poly: Polygon) -> bool:
    """True if a 1500 mm diameter circle fits wholly inside the polygon (inward buffer >= 750 mm)."""
    if poly.is_empty or poly.area < math.pi * (WHEELCHAIR_TURN_DIAMETER_MM * 0.5) ** 2:
        return False
    eroded = poly.buffer(-WHEELCHAIR_TURN_DIAMETER_MM * 0.5)
    return not eroded.is_empty and eroded.area > 1.0


def evaluate_level_egress(
    lvl: LevelGeom,
    *,
    is_ground_level: bool = False,
    travel_limit_m: float = NBC_TRAVEL_LIMIT_M,
) -> dict[str, Any]:
    obstacles = _solid_wall_obstacles(lvl)

    # Waypoints: id -> (x, y, gate_width_mm_or_inf)
    nodes: dict[str, tuple[float, float, float]] = {}
    exit_ids: list[str] = []

    # 1. Stair exits (upper floors discharge to stairs; ground floor also counts stairs/exterior doors)
    for st in lvl.stairs:
        ox, oy = st.origin_mm
        ang = math.radians(st.rotation_deg)
        c, s = math.cos(ang), math.sin(ang)
        # Foot and head of stair flight (just outside stair ends too)
        foot = (ox + (-150.0) * c - (st.width_mm * 0.5) * s, oy + (-150.0) * s + (st.width_mm * 0.5) * c)
        mid = (ox + (st.run_mm * 0.5) * c - (st.width_mm * 0.5) * s, oy + (st.run_mm * 0.5) * s + (st.width_mm * 0.5) * c)
        head = (ox + (st.run_mm + 150.0) * c - (st.width_mm * 0.5) * s, oy + (st.run_mm + 150.0) * s + (st.width_mm * 0.5) * c)
        for suffix, pt in (("foot", foot), ("mid", mid), ("head", head)):
            if not obstacles.contains(Point(pt)):
                nid = f"exit:stair:{st.name}:{suffix}"
                nodes[nid] = (pt[0], pt[1], st.width_mm)
                exit_ids.append(nid)

    # 2. Door portals (+ approach points on both sides of the wall) & exterior exit detection
    all_x = [c for w in lvl.walls for c in (w.start_mm[0], w.end_mm[0])]
    all_y = [c for w in lvl.walls for c in (w.start_mm[1], w.end_mm[1])]
    for sl in lvl.slabs:
        bx0, by0, bx1, by1 = sl.polygon.bounds
        all_x.extend((bx0, bx1))
        all_y.extend((by0, by1))
    minx = min(all_x) if all_x else 0.0
    maxx = max(all_x) if all_x else 0.0
    miny = min(all_y) if all_y else 0.0
    maxy = max(all_y) if all_y else 0.0

    # Excluded balcony doors on upper levels from counting as fire exits!
    balcony_polys = [r.polygon.buffer(300.0) for r in lvl.rooms if (r.use or "").lower() in ("balcony", "verandah")]

    door_approach_edges: list[tuple[str, str, float, float]] = []
    for w in lvl.walls:
        sx, sy = w.start_mm
        ex, ey = w.end_mm
        exterior_wall = bool(all_x) and (
            (abs(sx - minx) < 10.0 and abs(ex - minx) < 10.0)
            or (abs(sx - maxx) < 10.0 and abs(ex - maxx) < 10.0)
            or (abs(sy - miny) < 10.0 and abs(ey - miny) < 10.0)
            or (abs(sy - maxy) < 10.0 and abs(ey - maxy) < 10.0)
        )
        step = w.thickness_mm * 0.5 + 200.0
        for op in w.openings:
            if op.kind != "door":
                continue
            cx = (op.p1_mm[0] + op.p2_mm[0]) * 0.5
            cy = (op.p1_mm[1] + op.p2_mm[1]) * 0.5
            nx, ny = op.normal
            did = f"door:{w.name}.{op.name}"
            p_plus = (cx + nx * step, cy + ny * step)
            p_minus = (cx - nx * step, cy - ny * step)
            nodes[did] = (cx, cy, op.width_mm)
            nodes[f"{did}:+"] = (p_plus[0], p_plus[1], op.width_mm)
            nodes[f"{did}:-"] = (p_minus[0], p_minus[1], op.width_mm)
            door_approach_edges.append((did, f"{did}:+", step, op.width_mm))
            door_approach_edges.append((did, f"{did}:-", step, op.width_mm))

            # Ground-floor exterior door (or single-storey exterior door not leading solely to an upper balcony)
            is_balc_door = (not is_ground_level) and any(bp.contains(Point(cx, cy)) for bp in balcony_polys)
            if exterior_wall and (is_ground_level or not lvl.stairs) and not is_balc_door:
                exit_ids.append(did)

    # Open stilt garage on ground level: open perimeter acts as direct grade discharge
    if is_ground_level:
        for r in lvl.rooms:
            if (r.use or "").lower() == "garage":
                gx, gy = r.centroid_mm
                if not obstacles.contains(Point(gx, gy)):
                    gid = f"exit:open_stilt:{r.name}"
                    nodes[gid] = (gx, gy, 3000.0)
                    exit_ids.append(gid)

    # 3. Room centroids + interior circulation grid points (every ~2.0 m in corridors/living/open areas)
    for r in lvl.rooms:
        rx, ry = r.centroid_mm
        if obstacles.contains(Point(rx, ry)):
            rp = r.polygon.difference(obstacles).representative_point()
            rx, ry = rp.x, rp.y
        nodes[f"room:{r.name}"] = (rx, ry, float("inf"))
        # Add extra interior waypoints for large rooms / corridors so paths turn corners around partition walls
        bx0, by0, bx1, by1 = r.polygon.bounds
        if (bx1 - bx0) > 3500.0 or (by1 - by0) > 3500.0 or (r.use or "").lower() == "corridor":
            for fx in (0.25, 0.5, 0.75):
                for fy in (0.25, 0.5, 0.75):
                    px = bx0 + (bx1 - bx0) * fx
                    py = by0 + (by1 - by0) * fy
                    pt_obj = Point(px, py)
                    if r.polygon.contains(pt_obj) and not obstacles.buffer(60.0).contains(pt_obj):
                        nodes[f"wp:{r.name}:{fx}:{fy}"] = (px, py, float("inf"))

    # Also sample open circulation space inside slabs (outside declared rooms)
    for sl in lvl.slabs:
        bx0, by0, bx1, by1 = sl.polygon.bounds
        nx_steps = max(2, min(8, int((bx1 - bx0) // 2000)))
        ny_steps = max(2, min(8, int((by1 - by0) // 2000)))
        for ix in range(1, nx_steps):
            for iy in range(1, ny_steps):
                px = bx0 + (bx1 - bx0) * (ix / nx_steps)
                py = by0 + (by1 - by0) * (iy / ny_steps)
                pt_obj = Point(px, py)
                if sl.polygon.contains(pt_obj) and not obstacles.buffer(80.0).contains(pt_obj):
                    nodes[f"slabwp:{sl.name}:{ix}:{iy}"] = (px, py, float("inf"))

    # Build visibility adjacency graph across clear segments
    node_keys = list(nodes.keys())
    adj_all: dict[str, list[tuple[str, float, float]]] = {k: [] for k in node_keys}
    for u, v, d_mm, w_mm in door_approach_edges:
        if _segment_clear((nodes[u][0], nodes[u][1]), (nodes[v][0], nodes[v][1]), obstacles):
            adj_all[u].append((v, d_mm, w_mm))
            adj_all[v].append((u, d_mm, w_mm))

    for i in range(len(node_keys)):
        ka = node_keys[i]
        # Door center nodes only connect through their approach nodes `:+` / `:-` so paths actually pass through the portal!
        if ka.startswith("door:") and not (ka.endswith(":+") or ka.endswith(":-")):
            continue
        ax, ay, aw = nodes[ka]
        for j in range(i + 1, len(node_keys)):
            kb = node_keys[j]
            if kb.startswith("door:") and not (kb.endswith(":+") or kb.endswith(":-")):
                continue
            bx, by, bw = nodes[kb]
            dist = math.hypot(bx - ax, by - ay)
            if dist > 18000.0:  # prune long visibility checks > 18 m unless no intermediate nodes
                if len(node_keys) > 40:
                    continue
            if _segment_clear((ax, ay), (bx, by), obstacles):
                gate = min(aw, bw)
                adj_all[ka].append((kb, dist, gate))
                adj_all[kb].append((ka, dist, gate))

    # Multi-source Dijkstra from all exit_ids (first with min_width >= MIN_EGRESS_DOOR_MM, second with >= ACCESSIBLE_DOOR_MM)
    def dijkstra(min_clear_mm: float) -> tuple[dict[str, float], dict[str, str | None], dict[str, float]]:
        dist_map: dict[str, float] = {}
        parent_map: dict[str, str | None] = {}
        bottleneck_map: dict[str, float] = {}
        pq: list[tuple[float, str]] = []
        for eid in exit_ids:
            if eid in nodes and nodes[eid][2] >= min_clear_mm:
                dist_map[eid] = 0.0
                parent_map[eid] = None
                bottleneck_map[eid] = nodes[eid][2]
                heapq.heappush(pq, (0.0, eid))
        while pq:
            d_cur, u = heapq.heappop(pq)
            if d_cur > dist_map.get(u, float("inf")) + 1e-6:
                continue
            for v, w_len, gate_mm in adj_all.get(u, ()):
                if gate_mm < min_clear_mm:
                    continue
                nd = d_cur + w_len
                if nd + 1e-6 < dist_map.get(v, float("inf")):
                    dist_map[v] = nd
                    parent_map[v] = u
                    bottleneck_map[v] = min(bottleneck_map[u], gate_mm)
                    heapq.heappush(pq, (nd, v))
        return dist_map, parent_map, bottleneck_map

    dist_std, parent_std, bottle_std = dijkstra(MIN_EGRESS_DOOR_MM)
    dist_acc, _, _ = dijkstra(ACCESSIBLE_DOOR_MM)

    room_paths: list[RoomEgressPath] = []
    trapped_rooms: list[str] = []
    over_limit_rooms: list[str] = []
    dead_end_corridors: list[dict[str, Any]] = []
    accessibility_issues: list[str] = []

    exit_pts = [(nodes[eid][0], nodes[eid][1]) for eid in exit_ids if eid in nodes]

    for r in lvl.rooms:
        use = (r.use or "other").lower()
        rk = f"room:{r.name}"
        rx, ry = r.centroid_mm
        euclid_m = (
            min(math.hypot(rx - ex, ry - ey) for ex, ey in exit_pts) / 1000.0
            if exit_pts
            else None
        )
        # Accessibility turning circle check for corridors & bathrooms
        if use in ("corridor",) and not _room_accepts_wheelchair_circle(r.polygon):
            accessibility_issues.append(
                f"{lvl.name}.{r.name}: corridor cannot fit a 1500 mm wheelchair turning circle"
            )

        if rk in dist_std:
            walk_m = dist_std[rk] / 1000.0
            wps: list[tuple[float, float]] = []
            cur: str | None = rk
            target_exit: str | None = None
            while cur is not None:
                wps.append((round(nodes[cur][0], 1), round(nodes[cur][1], 1)))
                if parent_std.get(cur) is None:
                    target_exit = cur
                cur = parent_std.get(cur)
            b_mm = bottle_std.get(rk, float("inf"))
            acc_ok = rk in dist_acc
            if use in HABITABLE_OR_OCCUPIED and walk_m > travel_limit_m:
                over_limit_rooms.append(f"{lvl.name}.{r.name} ({walk_m:.1f}m)")
            room_paths.append(
                RoomEgressPath(
                    level=lvl.name,
                    room=r.name,
                    use=use,
                    reachable=True,
                    walking_distance_m=round(walk_m, 2),
                    straight_line_m=round(euclid_m, 2) if euclid_m is not None else None,
                    min_door_width_mm=None if math.isinf(b_mm) else round(b_mm, 1),
                    accessible_route=acc_ok,
                    exit_target=target_exit,
                    waypoints_mm=wps,
                )
            )
        else:
            # If no walls exist at all on the level, room isn't trapped by walls (only lacks exits if exit_pts is empty)
            is_trapped = bool(lvl.walls) and use in HABITABLE_OR_OCCUPIED
            if is_trapped:
                trapped_rooms.append(f"{lvl.name}.{r.name}")
            room_paths.append(
                RoomEgressPath(
                    level=lvl.name,
                    room=r.name,
                    use=use,
                    reachable=False,
                    walking_distance_m=None,
                    straight_line_m=round(euclid_m, 2) if euclid_m is not None else None,
                    min_door_width_mm=None,
                    accessible_route=False,
                    exit_target=None,
                    waypoints_mm=[],
                )
            )

        # Dead-end corridor check: corridor with single exit direction whose far end exceeds 6.0 m from nearest exit/junction
        if use == "corridor" and exit_pts:
            bx0, by0, bx1, by1 = r.polygon.bounds
            span_m = max(bx1 - bx0, by1 - by0) / 1000.0
            # Count distinct exits directly reachable from the corridor within 1.5x corridor length
            reachable_exits = [
                eid
                for eid in exit_ids
                if _segment_clear((rx, ry), (nodes[eid][0], nodes[eid][1]), obstacles)
            ]
            if len(reachable_exits) <= 1 and span_m > NBC_DEAD_END_LIMIT_M:
                # Measure farthest corner of corridor to the single exit
                corners = [(bx0, by0), (bx1, by0), (bx1, by1), (bx0, by1)]
                far_m = max(
                    min(math.hypot(cx - ex, cy - ey) for ex, ey in exit_pts) for cx, cy in corners
                ) / 1000.0
                if far_m > NBC_DEAD_END_LIMIT_M:
                    dead_end_corridors.append(
                        {
                            "corridor": f"{lvl.name}.{r.name}",
                            "dead_end_length_m": round(far_m, 2),
                            "limit_m": NBC_DEAD_END_LIMIT_M,
                        }
                    )

    # Check narrow doors (< 900 mm) on main entry / habitable paths
    for w in lvl.walls:
        for op in w.openings:
            if op.kind == "door" and op.width_mm < ACCESSIBLE_DOOR_MM:
                accessibility_issues.append(
                    f"{lvl.name}.{w.name}.{op.name}: door clear width {op.width_mm:.0f} mm < 900 mm wheelchair guideline"
                )

    hab_walks = [
        rp.walking_distance_m
        for rp in room_paths
        if rp.use in HABITABLE_OR_OCCUPIED and rp.walking_distance_m is not None
    ]
    return {
        "level": lvl.name,
        "exits_found": len(exit_ids),
        "max_walking_distance_m": round(max(hab_walks), 2) if hab_walks else 0.0,
        "trapped_rooms": trapped_rooms,
        "over_limit_rooms": over_limit_rooms,
        "dead_end_corridors": dead_end_corridors,
        "accessibility_issues": accessibility_issues,
        "room_paths": [
            {
                "room": rp.room,
                "use": rp.use,
                "reachable": rp.reachable,
                "walking_distance_m": rp.walking_distance_m,
                "straight_line_m": rp.straight_line_m,
                "min_door_width_mm": rp.min_door_width_mm,
                "accessible_route": rp.accessible_route,
                "exit_target": rp.exit_target,
                "waypoints_mm": rp.waypoints_mm,
            }
            for rp in room_paths
        ],
    }


def evaluate_project_egress(
    pgeom: ProjectGeom,
    *,
    travel_limit_m: float = NBC_TRAVEL_LIMIT_M,
) -> dict[str, Any]:
    base_z = min((l.elevation_mm for l in pgeom.levels), default=0.0)
    level_reports = [
        evaluate_level_egress(
            lvl,
            is_ground_level=(abs(lvl.elevation_mm - base_z) <= 1.0),
            travel_limit_m=travel_limit_m,
        )
        for lvl in pgeom.levels
    ]
    max_walk = max((lr["max_walking_distance_m"] for lr in level_reports), default=0.0)
    trapped = [r for lr in level_reports for r in lr["trapped_rooms"]]
    over = [r for lr in level_reports for r in lr["over_limit_rooms"]]
    dead_ends = [d for lr in level_reports for d in lr["dead_end_corridors"]]
    acc_issues = [a for lr in level_reports for a in lr["accessibility_issues"]]
    return {
        "schema": "archegress/0.1",
        "project": pgeom.project_name,
        "method": "dijkstra_portal_visibility_graph",
        "travel_limit_m": travel_limit_m,
        "summary": {
            "max_walking_distance_m": round(max_walk, 2),
            "trapped_room_count": len(trapped),
            "trapped_rooms": trapped,
            "over_limit_count": len(over),
            "over_limit_rooms": over,
            "dead_end_corridor_count": len(dead_ends),
            "accessibility_issue_count": len(acc_issues),
        },
        "levels": level_reports,
    }
