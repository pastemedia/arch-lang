"""Orthogonal floor-plan layout solver using OR-Tools CP-SAT (Spec §3.5, §6).

Discretizes orthogonal floor space onto a deterministic integer grid, enforces
hard constraints (containment, non-overlap, min_width, adjacency contact length),
optimizes soft preferences (target_area, heuristic daylight_score, compactness),
accurately reports OPTIMAL/FEASIBLE/INFEASIBLE/UNKNOWN, and materializes accepted
candidates into explicit canonical ArchLang source with provenance.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Optional

from ortools.sat.python import cp_model

from .diagnostics import DiagnosticBag
from .sema import ResolvedEntity, SemanticModel
from .units import Quantity, RefValue


@dataclass
class SolvedRoom:
    name: str
    usage: str
    x_mm: int
    y_mm: int
    w_mm: int
    h_mm: int
    target_area_m2: Optional[float]
    actual_area_m2: float


@dataclass
class SolveResult:
    status: str  # "OPTIMAL" | "FEASIBLE" | "INFEASIBLE" | "UNKNOWN"
    seed: int
    grid_step_mm: int
    max_time_ms: int
    objective_score: Optional[float]
    rooms: list[SolvedRoom] = field(default_factory=list)
    adjacencies_satisfied: list[tuple[str, str, int]] = field(default_factory=list)
    unmet_preferences: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    is_connected: bool = True
    materialized_source: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "seed": self.seed,
            "grid_step_mm": self.grid_step_mm,
            "max_time_ms": self.max_time_ms,
            "objective_score": self.objective_score,
            "is_connected": self.is_connected,
            "rooms": [
                {
                    "name": r.name,
                    "usage": r.usage,
                    "origin_mm": [r.x_mm, r.y_mm],
                    "size_mm": [r.w_mm, r.h_mm],
                    "target_area_m2": r.target_area_m2,
                    "actual_area_m2": round(r.actual_area_m2, 4),
                }
                for r in self.rooms
            ],
            "adjacencies_satisfied": [
                {"a": a, "b": b, "contact_mm": c} for a, b, c in self.adjacencies_satisfied
            ],
            "unmet_preferences": self.unmet_preferences,
            "assumptions": self.assumptions,
            "conflicts": self.conflicts,
        }


def _extract_bounds_mm(boundary: list[tuple[Quantity, Quantity]]) -> tuple[int, int, int, int]:
    xs = [int(round(pt[0].to_mm())) for pt in boundary]
    ys = [int(round(pt[1].to_mm())) for pt in boundary]
    return min(xs), min(ys), max(xs), max(ys)


def _add_adjacency_constraint(
    model: cp_model.CpModel,
    ax, ay, aw, ah,
    bx, by, bw, bh,
    min_contact_cells: int,
    prefix: str,
) -> None:
    """Enforce that rectangles A and B share an edge segment of length >= min_contact_cells."""
    # Four mutually compatible ways A and B can touch along an edge:
    # 0: A right touches B left  (ax + aw == bx) and y-overlap >= min_contact
    # 1: B right touches A left  (bx + bw == ax) and y-overlap >= min_contact
    # 2: A top touches B bottom  (ay + ah == by) and x-overlap >= min_contact
    # 3: B top touches A bottom  (by + bh == ay) and x-overlap >= min_contact
    sides = [model.NewBoolVar(f"{prefix}_side_{i}") for i in range(4)]
    model.AddBoolOr(sides)

    # Side 0: ax + aw == bx
    model.Add(ax + aw == bx).OnlyEnforceIf(sides[0])
    model.Add(ay + ah - by >= min_contact_cells).OnlyEnforceIf(sides[0])
    model.Add(by + bh - ay >= min_contact_cells).OnlyEnforceIf(sides[0])

    # Side 1: bx + bw == ax
    model.Add(bx + bw == ax).OnlyEnforceIf(sides[1])
    model.Add(ay + ah - by >= min_contact_cells).OnlyEnforceIf(sides[1])
    model.Add(by + bh - ay >= min_contact_cells).OnlyEnforceIf(sides[1])

    # Side 2: ay + ah == by
    model.Add(ay + ah == by).OnlyEnforceIf(sides[2])
    model.Add(ax + aw - bx >= min_contact_cells).OnlyEnforceIf(sides[2])
    model.Add(bx + bw - ax >= min_contact_cells).OnlyEnforceIf(sides[2])

    # Side 3: by + bh == ay
    model.Add(by + bh == ay).OnlyEnforceIf(sides[3])
    model.Add(ax + aw - bx >= min_contact_cells).OnlyEnforceIf(sides[3])
    model.Add(bx + bw - ax >= min_contact_cells).OnlyEnforceIf(sides[3])


def solve_layout(
    sem_model: SemanticModel,
    diags: DiagnosticBag,
    *,
    seed_override: Optional[int] = None,
    timeout_ms_override: Optional[int] = None,
    grid_step_mm: int = 200,
) -> SolveResult:
    """Solve the first `layout` block found in the semantic model using OR-Tools CP-SAT."""
    layout_ent: Optional[ResolvedEntity] = None
    level_ent: Optional[ResolvedEntity] = None
    project_ent: Optional[ResolvedEntity] = None

    for root in sem_model.root_entities:
        if root.kind == "project":
            project_ent = root
            for ch in root.children:
                if ch.kind == "level":
                    for sub in ch.children:
                        if sub.kind == "layout":
                            layout_ent = sub
                            level_ent = ch
                            break

    if layout_ent is None or level_ent is None or project_ent is None:
        diags.error("E4201", "No 'layout' block found in document to solve")
        return SolveResult(
            status="INFEASIBLE",
            seed=seed_override or 42,
            grid_step_mm=grid_step_mm,
            max_time_ms=timeout_ms_override or 2000,
            objective_score=None,
            conflicts=["No layout entity defined"],
        )

    spaces = [c for c in level_ent.children if c.kind == "space"]
    if not spaces:
        diags.error("E4201", f"Level '{level_ent.name}' defines no 'space' entities for layout '{layout_ent.name}'")
        return SolveResult(
            status="INFEASIBLE",
            seed=seed_override or 42,
            grid_step_mm=grid_step_mm,
            max_time_ms=timeout_ms_override or 2000,
            objective_score=None,
            conflicts=["No spaces defined in level"],
        )

    seed = seed_override if seed_override is not None else int(layout_ent.properties.get("seed", 42))
    max_time_ms = (
        timeout_ms_override
        if timeout_ms_override is not None
        else int(layout_ent.properties.get("max_time_ms", 2000))
    )
    gs_prop = layout_ent.properties.get("grid_step")
    if isinstance(gs_prop, Quantity):
        grid_step_mm = max(50, int(round(gs_prop.to_mm())))

    boundary = layout_ent.properties.get("boundary")
    bx0, by0, bx1, by1 = _extract_bounds_mm(boundary)
    W_cells = (bx1 - bx0) // grid_step_mm
    H_cells = (by1 - by0) // grid_step_mm

    cp = cp_model.CpModel()
    vars_by_uid: dict[str, tuple[Any, Any, Any, Any, Any, Any, ResolvedEntity]] = {}
    x_intervals: list[Any] = []
    y_intervals: list[Any] = []
    conflicts: list[str] = []

    cell_area_m2 = (grid_step_mm / 1000.0) ** 2

    # Decision variables per space
    for sp in spaces:
        min_w_q = sp.properties.get("min_width")
        min_w_mm = int(round(min_w_q.to_mm())) if isinstance(min_w_q, Quantity) else 2000
        min_cells = max(1, math.ceil(min_w_mm / grid_step_mm))

        max_w_q = sp.properties.get("max_width")
        max_cells_w = min(
            W_cells,
            int(math.floor(max_w_q.to_mm() / grid_step_mm)) if isinstance(max_w_q, Quantity) else W_cells,
        )
        max_cells_h = min(
            H_cells,
            int(math.floor(max_w_q.to_mm() / grid_step_mm)) if isinstance(max_w_q, Quantity) else H_cells,
        )

        if min_cells > max_cells_w or min_cells > max_cells_h:
            conflicts.append(
                f"Space '{sp.name}' min_width ({min_w_mm}mm) exceeds available site bounds ({bx1-bx0}mm x {by1-by0}mm)"
            )
            continue

        x = cp.NewIntVar(0, W_cells - min_cells, f"{sp.name}_x")
        y = cp.NewIntVar(0, H_cells - min_cells, f"{sp.name}_y")
        w = cp.NewIntVar(min_cells, max_cells_w, f"{sp.name}_w")
        h = cp.NewIntVar(min_cells, max_cells_h, f"{sp.name}_h")
        x_end = cp.NewIntVar(min_cells, W_cells, f"{sp.name}_xend")
        y_end = cp.NewIntVar(min_cells, H_cells, f"{sp.name}_yend")

        cp.Add(x + w == x_end)
        cp.Add(y + h == y_end)
        # Aspect ratio sanity (avoid razor-thin slivers: max 2.5:1)
        cp.Add(w * 2 <= h * 5)
        cp.Add(h * 2 <= w * 5)

        x_iv = cp.NewIntervalVar(x, w, x_end, f"{sp.name}_xiv")
        y_iv = cp.NewIntervalVar(y, h, y_end, f"{sp.name}_yiv")
        x_intervals.append(x_iv)
        y_intervals.append(y_iv)

        # Target area soft/bounded window (within ±15% hard tolerance, minimize exact deviation)
        ta_q = sp.properties.get("target_area")
        if isinstance(ta_q, Quantity):
            ta_cells = max(1, int(round(ta_q.to_m2() / cell_area_m2)))
            area_var = cp.NewIntVar(min_cells * min_cells, W_cells * H_cells, f"{sp.name}_area")
            cp.AddMultiplicationEquality(area_var, [w, h])
            lo = max(min_cells * min_cells, int(math.floor(ta_cells * 0.85)))
            hi = int(math.ceil(ta_cells * 1.15))
            if lo > W_cells * H_cells:
                conflicts.append(
                    f"Space '{sp.name}' target_area ({ta_q.to_m2():.1f}m2) exceeds total site area ({(bx1-bx0)*(by1-by0)/1e6:.1f}m2)"
                )
            else:
                cp.Add(area_var >= lo)
                cp.Add(area_var <= hi)
        else:
            area_var = None

        vars_by_uid[sp.uid] = (x, y, w, h, x_end, y_end, sp, area_var)

    if conflicts:
        diags.error("E4201", "; ".join(conflicts), layout_ent.span, object_id=layout_ent.uid)
        return SolveResult(
            status="INFEASIBLE",
            seed=seed,
            grid_step_mm=grid_step_mm,
            max_time_ms=max_time_ms,
            objective_score=None,
            conflicts=conflicts,
        )

    # Enforce exact polygonal containment when boundary is non-rectangular (e.g., L-shaped plots)
    from shapely.geometry import Polygon as _ShapelyPolygon, box as _shapely_box

    site_poly = _ShapelyPolygon([(pt[0].to_mm(), pt[1].to_mm()) for pt in boundary])
    bbox_poly = _shapely_box(bx0, by0, bx1, by1)
    if site_poly.is_valid and abs(bbox_poly.area - site_poly.area) > 1.0:
        blocked_cells: list[tuple[int, int]] = []
        for gx in range(W_cells):
            for gy in range(H_cells):
                cbox = _shapely_box(
                    bx0 + gx * grid_step_mm,
                    by0 + gy * grid_step_mm,
                    bx0 + (gx + 1) * grid_step_mm,
                    by0 + (gy + 1) * grid_step_mm,
                )
                if not site_poly.covers(cbox):
                    blocked_cells.append((gx, gy))
        for uid, (x, y, w, h, x_end, y_end, sp, _) in vars_by_uid.items():
            for gx, gy in blocked_cells:
                left = cp.NewBoolVar(f"{sp.name}_outL_{gx}_{gy}")
                right = cp.NewBoolVar(f"{sp.name}_outR_{gx}_{gy}")
                below = cp.NewBoolVar(f"{sp.name}_outB_{gx}_{gy}")
                above = cp.NewBoolVar(f"{sp.name}_outA_{gx}_{gy}")
                cp.Add(x_end <= gx).OnlyEnforceIf(left)
                cp.Add(x_end > gx).OnlyEnforceIf(left.Not())
                cp.Add(x >= gx + 1).OnlyEnforceIf(right)
                cp.Add(x < gx + 1).OnlyEnforceIf(right.Not())
                cp.Add(y_end <= gy).OnlyEnforceIf(below)
                cp.Add(y_end > gy).OnlyEnforceIf(below.Not())
                cp.Add(y >= gy + 1).OnlyEnforceIf(above)
                cp.Add(y < gy + 1).OnlyEnforceIf(above.Not())
                cp.AddBoolOr([left, right, below, above])

    # Hard & soft constraints from layout block
    adjacencies_req: list[tuple[str, str, int]] = []
    obj_terms: list[Any] = []
    assumptions = [
        f"Orthogonal floor space discretized to {grid_step_mm}mm integer grid (Spec §6)",
        "Daylight score is a heuristic perimeter-exposure proxy, not an annual daylight simulation",
        "Deterministic single-worker CP-SAT solve with fixed seed",
    ]

    # Always add area-deviation penalties for target_area
    for uid, (x, y, w, h, x_end, y_end, sp, area_var) in vars_by_uid.items():
        ta_q = sp.properties.get("target_area")
        if isinstance(ta_q, Quantity) and area_var is not None:
            ta_cells = max(1, int(round(ta_q.to_m2() / cell_area_m2)))
            dev = cp.NewIntVar(0, W_cells * H_cells, f"{sp.name}_adev")
            cp.AddAbsEquality(dev, area_var - ta_cells)
            obj_terms.append(dev * 10)

    nonoverlap_added = False
    for idx, c in enumerate(layout_ent.constraints):
        pred = c.get("predicate")
        args = c.get("args", [])
        kind = c.get("kind")
        weight = int(round(c.get("weight", 1.0)))

        if pred == "nonoverlap" and kind == "require":
            cp.AddNoOverlap2D(x_intervals, y_intervals)
            nonoverlap_added = True

        elif pred == "inside" and kind == "require":
            # Containment enforced via domain [0..W_cells, 0..H_cells] and non-rect blocked cell constraints above
            pass

        elif pred == "adjacent" and kind == "require" and len(args) >= 2:
            r_a, r_b = args[0], args[1]
            min_c_mm = int(round(args[2].to_mm())) if len(args) >= 3 and isinstance(args[2], Quantity) else 900
            min_c_cells = max(1, math.ceil(min_c_mm / grid_step_mm))
            if isinstance(r_a, RefValue) and isinstance(r_b, RefValue):
                va = vars_by_uid.get(r_a.resolved_id or "")
                vb = vars_by_uid.get(r_b.resolved_id or "")
                if va and vb:
                    _add_adjacency_constraint(
                        cp,
                        va[0], va[1], va[2], va[3],
                        vb[0], vb[1], vb[2], vb[3],
                        min_c_cells,
                        f"adj_{idx}",
                    )
                    adjacencies_req.append((va[6].name, vb[6].name, min_c_mm))

        elif pred == "daylight_score" and kind == "prefer" and len(args) >= 1:
            r_a = args[0]
            if isinstance(r_a, RefValue) and r_a.resolved_id in vars_by_uid:
                x, y, w, h, x_end, y_end, sp, _ = vars_by_uid[r_a.resolved_id]
                # Heuristic daylight proxy: reward touching south (y==0) or east (x_end==W_cells) perimeter
                on_south = cp.NewBoolVar(f"{sp.name}_south")
                cp.Add(y == 0).OnlyEnforceIf(on_south)
                cp.Add(y > 0).OnlyEnforceIf(on_south.Not())
                on_east = cp.NewBoolVar(f"{sp.name}_east")
                cp.Add(x_end == W_cells).OnlyEnforceIf(on_east)
                cp.Add(x_end < W_cells).OnlyEnforceIf(on_east.Not())
                # Minimize negative reward
                obj_terms.append((1 - on_south) * (weight * 50))
                obj_terms.append((1 - on_east) * (weight * 25))

        elif pred == "compactness" and kind == "prefer":
            bb_x = cp.NewIntVar(0, W_cells, "bb_maxx")
            bb_y = cp.NewIntVar(0, H_cells, "bb_maxy")
            for _, (_, _, _, _, x_end, y_end, _, _) in vars_by_uid.items():
                cp.Add(bb_x >= x_end)
                cp.Add(bb_y >= y_end)
            obj_terms.append((bb_x + bb_y) * (weight * 5))

    if not nonoverlap_added:
        cp.AddNoOverlap2D(x_intervals, y_intervals)

    # Hard no-island connectivity constraint inside CP-SAT (every space shares >= 1 cell edge with another)
    space_uids = [sp.uid for sp in spaces if sp.uid in vars_by_uid]
    if len(space_uids) >= 2:
        for i, ua in enumerate(space_uids):
            va = vars_by_uid[ua]
            touch_vars: list[Any] = []
            for j, ub in enumerate(space_uids):
                if i == j:
                    continue
                vb = vars_by_uid[ub]
                tv = cp.NewBoolVar(f"touch_{i}_{j}")
                sides = [cp.NewBoolVar(f"ts_{i}_{j}_{k}") for k in range(4)]
                cp.AddBoolOr(sides).OnlyEnforceIf(tv)
                cp.Add(va[0] + va[2] == vb[0]).OnlyEnforceIf(sides[0])
                cp.Add(va[1] + va[3] - vb[1] >= 1).OnlyEnforceIf(sides[0])
                cp.Add(vb[1] + vb[3] - va[1] >= 1).OnlyEnforceIf(sides[0])
                cp.Add(vb[0] + vb[2] == va[0]).OnlyEnforceIf(sides[1])
                cp.Add(va[1] + va[3] - vb[1] >= 1).OnlyEnforceIf(sides[1])
                cp.Add(vb[1] + vb[3] - va[1] >= 1).OnlyEnforceIf(sides[1])
                cp.Add(va[1] + va[3] == vb[1]).OnlyEnforceIf(sides[2])
                cp.Add(va[0] + va[2] - vb[0] >= 1).OnlyEnforceIf(sides[2])
                cp.Add(vb[0] + vb[2] - va[0] >= 1).OnlyEnforceIf(sides[2])
                cp.Add(vb[1] + vb[3] == va[1]).OnlyEnforceIf(sides[3])
                cp.Add(va[0] + va[2] - vb[0] >= 1).OnlyEnforceIf(sides[3])
                cp.Add(vb[0] + vb[2] - va[0] >= 1).OnlyEnforceIf(sides[3])
                touch_vars.append(tv)
            cp.AddBoolOr(touch_vars)

    if obj_terms:
        cp.Minimize(sum(obj_terms))

    solver = cp_model.CpSolver()
    solver.parameters.random_seed = seed
    solver.parameters.num_search_workers = 1  # Strict determinism across runs
    solver.parameters.max_time_in_seconds = max(0.05, max_time_ms / 1000.0)

    status_code = solver.Solve(cp)
    status_map = {
        cp_model.OPTIMAL: "OPTIMAL",
        cp_model.FEASIBLE: "FEASIBLE",
        cp_model.INFEASIBLE: "INFEASIBLE",
        cp_model.MODEL_INVALID: "INFEASIBLE",
        cp_model.UNKNOWN: "UNKNOWN",
    }
    status_str = status_map.get(status_code, "UNKNOWN")

    if status_str not in ("OPTIMAL", "FEASIBLE"):
        code = "E4202" if status_str == "UNKNOWN" else "E4201"
        msg = (
            f"Layout '{layout_ent.name}' timed out after {max_time_ms}ms without proving feasibility or infeasibility"
            if status_str == "UNKNOWN"
            else f"Layout '{layout_ent.name}' is infeasible under current hard constraints"
        )
        diags.error(code, msg, layout_ent.span, object_id=layout_ent.uid)
        return SolveResult(
            status=status_str,
            seed=seed,
            grid_step_mm=grid_step_mm,
            max_time_ms=max_time_ms,
            objective_score=None,
            assumptions=assumptions,
            conflicts=[msg],
        )

    solved_rooms: list[SolvedRoom] = []
    for sp in spaces:
        x, y, w, h, _, _, _, _ = vars_by_uid[sp.uid]
        rx = bx0 + solver.Value(x) * grid_step_mm
        ry = by0 + solver.Value(y) * grid_step_mm
        rw = solver.Value(w) * grid_step_mm
        rh = solver.Value(h) * grid_step_mm
        ta_q = sp.properties.get("target_area")
        solved_rooms.append(
            SolvedRoom(
                name=sp.name,
                usage=sp.properties.get("usage", "other"),
                x_mm=rx,
                y_mm=ry,
                w_mm=rw,
                h_mm=rh,
                target_area_m2=ta_q.to_m2() if isinstance(ta_q, Quantity) else None,
                actual_area_m2=(rw * rh) / 1_000_000.0,
            )
        )

    is_conn = _rooms_connected(solved_rooms, min_contact_mm=750)
    materialized = _materialize_solved_arch(
        project_ent, level_ent, solved_rooms, adjacencies_req, seed, status_str
    )
    return SolveResult(
        status=status_str,
        seed=seed,
        grid_step_mm=grid_step_mm,
        max_time_ms=max_time_ms,
        objective_score=float(solver.ObjectiveValue()) if obj_terms else 0.0,
        rooms=solved_rooms,
        adjacencies_satisfied=adjacencies_req,
        assumptions=assumptions,
        is_connected=is_conn,
        materialized_source=materialized,
    )


def _rooms_connected(rooms: list[SolvedRoom], min_contact_mm: int = 750) -> bool:
    """BFS check verifying all rooms form one reachable component via shared edges >= min_contact_mm."""
    if len(rooms) <= 1:
        return True

    def shares_edge(a: SolvedRoom, b: SolvedRoom) -> bool:
        ax0, ay0, ax1, ay1 = a.x_mm, a.y_mm, a.x_mm + a.w_mm, a.y_mm + a.h_mm
        bx0, by0, bx1, by1 = b.x_mm, b.y_mm, b.x_mm + b.w_mm, b.y_mm + b.h_mm
        if ax1 == bx0 or bx1 == ax0:
            return min(ay1, by1) - max(ay0, by0) >= min_contact_mm
        if ay1 == by0 or by1 == ay0:
            return min(ax1, bx1) - max(ax0, bx0) >= min_contact_mm
        return False

    visited = {0}
    queue = [0]
    while queue:
        cur = queue.pop(0)
        for nxt in range(len(rooms)):
            if nxt not in visited and shares_edge(rooms[cur], rooms[nxt]):
                visited.add(nxt)
                queue.append(nxt)
    return len(visited) == len(rooms)


def solve_layout_alternatives(
    sem_model: SemanticModel,
    *,
    count: int = 3,
    base_seed: int = 42,
    timeout_ms: int = 1500,
    grid_step_mm: int = 200,
) -> list[SolveResult]:
    """Generate up to `count` diverse, ranked layout candidates using varied deterministic seeds."""
    results: list[SolveResult] = []
    seen_sigs: set[tuple[tuple[str, int, int, int, int], ...]] = set()
    max_attempts = max(count * 3, 6)
    for offset in range(max_attempts):
        if len(results) >= count:
            break
        res = solve_layout(
            sem_model,
            DiagnosticBag(),
            seed_override=base_seed + offset * 17,
            timeout_ms_override=timeout_ms,
            grid_step_mm=grid_step_mm,
        )
        if res.status not in ("OPTIMAL", "FEASIBLE") or not res.rooms:
            if not results and offset == 0:
                results.append(res)
            continue
        sig = tuple(sorted((r.name, r.x_mm, r.y_mm, r.w_mm, r.h_mm) for r in res.rooms))
        if sig in seen_sigs:
            continue
        seen_sigs.add(sig)
        results.append(res)
    results.sort(key=lambda r: (0 if r.is_connected else 1, r.objective_score if r.objective_score is not None else 1e18))
    return results


def _materialize_solved_arch(
    project_ent: ResolvedEntity,
    level_ent: ResolvedEntity,
    rooms: list[SolvedRoom],
    adjacencies: list[tuple[str, str, int]],
    seed: int,
    status: str,
) -> str:
    """Materialize an accepted solved layout into explicit canonical ArchLang v0.1 source with provenance."""
    elev_q = level_ent.properties.get("elevation")
    h_q = level_ent.properties.get("height")
    elev_mm = int(round(elev_q.to_mm())) if isinstance(elev_q, Quantity) else 0
    h_mm = int(round(h_q.to_mm())) if isinstance(h_q, Quantity) else 3000

    lines: list[str] = [
        "@version 0.1;",
        f"// Materialized by ArchSpatial CP-SAT solver (status={status}, seed={seed})",
        "// Explicit geometry with provenance; review with architect before construction.",
        f"project {project_ent.name}_solved {{",
        f'  label: "{project_ent.name.replace("_", " ").title()} (Solved)";',
        "  units: mm;",
        "",
        f"  level {level_ent.name} {{",
        f"    elevation: {elev_mm}mm;",
        f"    height: {h_mm}mm;",
    ]

    # Emit explicit rooms
    for r in rooms:
        lines.extend(
            [
                f"    room {r.name} {{",
                f'      label: "{r.name.replace("_", " ").title()}";',
                f"      origin: ({r.x_mm}mm, {r.y_mm}mm);",
                f"      size: ({r.w_mm}mm, {r.h_mm}mm);",
                f"      use: {r.usage};",
                "    }",
            ]
        )

    # Deduplicate wall segments across room perimeters
    edges: dict[tuple[tuple[int, int], tuple[int, int]], list[str]] = {}
    for r in rooms:
        segs = [
            ((r.x_mm, r.y_mm), (r.x_mm + r.w_mm, r.y_mm)),
            ((r.x_mm + r.w_mm, r.y_mm), (r.x_mm + r.w_mm, r.y_mm + r.h_mm)),
            ((r.x_mm, r.y_mm + r.h_mm), (r.x_mm + r.w_mm, r.y_mm + r.h_mm)),
            ((r.x_mm, r.y_mm), (r.x_mm, r.y_mm + r.h_mm)),
        ]
        for a, b in segs:
            key = (a, b) if a < b else (b, a)
            edges.setdefault(key, []).append(r.name)

    wall_idx = 1
    for (p1, p2), owners in sorted(edges.items()):
        thick = 115 if len(owners) > 1 else 230
        lines.extend(
            [
                f"    wall W{wall_idx:02d} {{",
                f"      start: ({p1[0]}mm, {p1[1]}mm);",
                f"      end: ({p2[0]}mm, {p2[1]}mm);",
                f"      thickness: {thick}mm;",
                f"      height: {h_mm}mm;",
                "    }",
            ]
        )
        wall_idx += 1

    lines.extend(
        [
            "  }",
            "",
            "  view ground_plan {",
            "    kind: plan;",
            f"    level: @{level_ent.name};",
            "    scale: ratio(1, 100);",
            "  }",
            "}",
            "",
        ]
    )
    return "\n".join(lines)
