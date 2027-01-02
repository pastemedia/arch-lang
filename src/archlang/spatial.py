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
    pareto_metrics: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "seed": self.seed,
            "grid_step_mm": self.grid_step_mm,
            "max_time_ms": self.max_time_ms,
            "objective_score": self.objective_score,
            "is_connected": self.is_connected,
            "pareto_metrics": self.pareto_metrics,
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
    synthesize_corridor: bool = False,
    synthesize_structure: bool = False,
    auto_openings: bool = True,
    wet_stack_weight: int = 10,
    daylight_mult: int = 1,
    compactness_mult: int = 1,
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

    spaces = list(c for c in level_ent.children if c.kind == "space")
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

    if synthesize_corridor and not any(sp.properties.get("usage") == "corridor" for sp in spaces):
        total_ta = sum(
            sp.properties["target_area"].to_m2()
            for sp in spaces
            if isinstance(sp.properties.get("target_area"), Quantity)
        )
        corr_area = max(3.6, round(total_ta * 0.10, 2))
        synth_corr = ResolvedEntity(
            uid=f"{level_ent.uid}::synth_corridor",
            kind="space",
            name="corridor_spine",
            qualified_path=f"{level_ent.qualified_path}.corridor_spine",
            parent_uid=level_ent.uid,
            span=layout_ent.span,
            properties={
                "usage": "corridor",
                "min_width": Quantity.from_literal("1200", "mm"),
                "target_area": Quantity.from_literal(f"{corr_area:.2f}", "m2"),
            },
        )
        spaces.append(synth_corr)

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
                obj_terms.append((1 - on_south) * (int(weight * 50) * daylight_mult))
                obj_terms.append((1 - on_east) * (int(weight * 25) * daylight_mult))

        elif pred == "compactness" and kind == "prefer":
            bb_x = cp.NewIntVar(0, W_cells, "bb_maxx")
            bb_y = cp.NewIntVar(0, H_cells, "bb_maxy")
            for _, (_, _, _, _, x_end, y_end, _, _) in vars_by_uid.items():
                cp.Add(bb_x >= x_end)
                cp.Add(bb_y >= y_end)
            obj_terms.append((bb_x + bb_y) * (int(weight * 5) * compactness_mult))

    # Wet-room plumbing stack compactness (cluster bathroom/toilet/kitchen/utility spaces)
    wet_usages = {"bathroom", "toilet", "kitchen", "utility"}
    wet_vars = [v for v in vars_by_uid.values() if str(v[6].properties.get("usage", "")).lower() in wet_usages]
    if len(wet_vars) >= 2 and wet_stack_weight > 0:
        wet_min_x = cp.NewIntVar(0, W_cells, "wet_minx")
        wet_max_x = cp.NewIntVar(0, W_cells, "wet_maxx")
        wet_min_y = cp.NewIntVar(0, H_cells, "wet_miny")
        wet_max_y = cp.NewIntVar(0, H_cells, "wet_maxy")
        for wx, wy, _, _, wx_end, wy_end, _, _ in wet_vars:
            cp.Add(wet_min_x <= wx)
            cp.Add(wet_max_x >= wx_end)
            cp.Add(wet_min_y <= wy)
            cp.Add(wet_max_y >= wy_end)
        obj_terms.append(((wet_max_x - wet_min_x) + (wet_max_y - wet_min_y)) * wet_stack_weight)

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
    metrics = _compute_pareto_metrics(solved_rooms, bx0, by0, bx1, by1)
    materialized = _materialize_solved_arch(
        project_ent,
        level_ent,
        solved_rooms,
        adjacencies_req,
        seed,
        status_str,
        auto_openings=auto_openings,
        synthesize_structure=synthesize_structure,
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
        pareto_metrics=metrics,
    )


def _compute_pareto_metrics(
    rooms: list[SolvedRoom],
    bx0: int,
    by0: int,
    bx1: int,
    by1: int,
) -> dict[str, float]:
    if not rooms:
        return {"carpet_efficiency": 0.0, "daylight_ratio": 0.0, "wet_stack_spread_m": 0.0}
    min_rx = min(r.x_mm for r in rooms)
    max_rx = max(r.x_mm + r.w_mm for r in rooms)
    min_ry = min(r.y_mm for r in rooms)
    max_ry = max(r.y_mm + r.h_mm for r in rooms)
    bbox_area = max(1.0, (max_rx - min_rx) * (max_ry - min_ry) / 1_000_000.0)
    hab_area = sum(r.actual_area_m2 for r in rooms if r.usage != "corridor")
    total_area = sum(r.actual_area_m2 for r in rooms)
    carpet_eff = round(hab_area / max(1e-6, bbox_area), 4)

    hab_uses = {"living", "bedroom", "study", "dining", "kitchen"}
    hab_rooms = [r for r in rooms if r.usage in hab_uses]
    lit_count = 0
    for r in hab_rooms:
        if r.x_mm <= min_rx + 50 or (r.x_mm + r.w_mm) >= max_rx - 50 or r.y_mm <= min_ry + 50 or (r.y_mm + r.h_mm) >= max_ry - 50:
            lit_count += 1
    daylight_ratio = round(lit_count / max(1, len(hab_rooms)), 4) if hab_rooms else 1.0

    wet_rooms = [r for r in rooms if r.usage in ("bathroom", "toilet", "kitchen", "utility")]
    if len(wet_rooms) >= 2:
        cx_list = [r.x_mm + r.w_mm * 0.5 for r in wet_rooms]
        cy_list = [r.y_mm + r.h_mm * 0.5 for r in wet_rooms]
        spread_m = round(math.hypot(max(cx_list) - min(cx_list), max(cy_list) - min(cy_list)) / 1000.0, 3)
    else:
        spread_m = 0.0
    return {
        "carpet_efficiency": carpet_eff,
        "footprint_fill_ratio": round(total_area / max(1e-6, (bx1 - bx0) * (by1 - by0) / 1_000_000.0), 4),
        "daylight_ratio": daylight_ratio,
        "wet_stack_spread_m": spread_m,
    }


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


def solve_pareto_front(
    sem_model: SemanticModel,
    *,
    max_candidates: int = 6,
    base_seed: int = 42,
    timeout_ms: int = 1200,
    grid_step_mm: int = 200,
    synthesize_corridor: bool = False,
    synthesize_structure: bool = True,
) -> list[SolveResult]:
    """Compute a non-dominated Pareto front trading off carpet efficiency, daylight, and wet-stack compactness."""
    weight_sweeps = [
        (1, 1, 10),
        (4, 1, 2),
        (1, 4, 2),
        (1, 1, 40),
        (3, 3, 20),
        (2, 4, 30),
    ]
    pool: list[SolveResult] = []
    seen_sigs: set[tuple[tuple[str, int, int, int, int], ...]] = set()
    for idx, (dm, cm, ww) in enumerate(weight_sweeps):
        res = solve_layout(
            sem_model,
            DiagnosticBag(),
            seed_override=base_seed + idx * 13,
            timeout_ms_override=timeout_ms,
            grid_step_mm=grid_step_mm,
            synthesize_corridor=synthesize_corridor,
            synthesize_structure=synthesize_structure,
            wet_stack_weight=ww,
            daylight_mult=dm,
            compactness_mult=cm,
        )
        if res.status not in ("OPTIMAL", "FEASIBLE") or not res.rooms:
            continue
        sig = tuple(sorted((r.name, r.x_mm, r.y_mm, r.w_mm, r.h_mm) for r in res.rooms))
        if sig in seen_sigs:
            continue
        seen_sigs.add(sig)
        pool.append(res)

    def dominates(a: SolveResult, b: SolveResult) -> bool:
        ma, mb = a.pareto_metrics, b.pareto_metrics
        # Higher carpet_efficiency, higher daylight_ratio, lower wet_stack_spread_m
        ge_all = (
            ma.get("carpet_efficiency", 0.0) >= mb.get("carpet_efficiency", 0.0)
            and ma.get("daylight_ratio", 0.0) >= mb.get("daylight_ratio", 0.0)
            and ma.get("wet_stack_spread_m", 1e9) <= mb.get("wet_stack_spread_m", 1e9)
        )
        gt_any = (
            ma.get("carpet_efficiency", 0.0) > mb.get("carpet_efficiency", 0.0)
            or ma.get("daylight_ratio", 0.0) > mb.get("daylight_ratio", 0.0)
            or ma.get("wet_stack_spread_m", 1e9) < mb.get("wet_stack_spread_m", 1e9)
        )
        return ge_all and gt_any

    front = [cand for cand in pool if not any(dominates(other, cand) for other in pool if other is not cand)]
    front.sort(
        key=lambda r: (
            -r.pareto_metrics.get("carpet_efficiency", 0.0),
            -r.pareto_metrics.get("daylight_ratio", 0.0),
            r.pareto_metrics.get("wet_stack_spread_m", 0.0),
        )
    )
    return front[:max_candidates] if front else pool[:max_candidates]


def _split_collinear_wall_edges(
    rooms: list[SolvedRoom],
) -> list[tuple[tuple[int, int], tuple[int, int], list[str]]]:
    """Split all room edges at vertex intersections so collinear partitions never overlap."""
    xs = sorted({x for r in rooms for x in (r.x_mm, r.x_mm + r.w_mm)})
    ys = sorted({y for r in rooms for y in (r.y_mm, r.y_mm + r.h_mm)})
    seg_owners: dict[tuple[tuple[int, int], tuple[int, int]], list[str]] = {}

    for r in rooms:
        rx0, ry0, rx1, ry1 = r.x_mm, r.y_mm, r.x_mm + r.w_mm, r.y_mm + r.h_mm
        # Horizontal edges y = ry0 and y = ry1
        r_xs = [x for x in xs if rx0 <= x <= rx1]
        for x_a, x_b in zip(r_xs, r_xs[1:]):
            if x_b > x_a:
                seg_owners.setdefault(((x_a, ry0), (x_b, ry0)), []).append(r.name)
                seg_owners.setdefault(((x_a, ry1), (x_b, ry1)), []).append(r.name)
        # Vertical edges x = rx0 and x = rx1
        r_ys = [y for y in ys if ry0 <= y <= ry1]
        for y_a, y_b in zip(r_ys, r_ys[1:]):
            if y_b > y_a:
                seg_owners.setdefault(((rx0, y_a), (rx0, y_b)), []).append(r.name)
                seg_owners.setdefault(((rx1, y_a), (rx1, y_b)), []).append(r.name)

    # Merge contiguous atomic segments that share the exact same owner set along the same line
    merged: list[tuple[tuple[int, int], tuple[int, int], list[str]]] = []
    # Horizontal lines
    for y_val in ys:
        h_segs = sorted(
            ((p1[0], p2[0], sorted(set(own))) for (p1, p2), own in seg_owners.items() if p1[1] == y_val and p2[1] == y_val)
        )
        cur = None
        for xa, xb, own in h_segs:
            if cur is not None and cur[1] == xa and cur[2] == own:
                cur = (cur[0], xb, own)
            else:
                if cur is not None:
                    merged.append(((cur[0], y_val), (cur[1], y_val), cur[2]))
                cur = (xa, xb, own)
        if cur is not None:
            merged.append(((cur[0], y_val), (cur[1], y_val), cur[2]))

    # Vertical lines
    for x_val in xs:
        v_segs = sorted(
            ((p1[1], p2[1], sorted(set(own))) for (p1, p2), own in seg_owners.items() if p1[0] == x_val and p2[0] == x_val)
        )
        cur = None
        for ya, yb, own in v_segs:
            if cur is not None and cur[1] == ya and cur[2] == own:
                cur = (cur[0], yb, own)
            else:
                if cur is not None:
                    merged.append(((x_val, cur[0]), (x_val, cur[1]), cur[2]))
                cur = (ya, yb, own)
        if cur is not None:
            merged.append(((x_val, cur[0]), (x_val, cur[1]), cur[2]))

    merged.sort(key=lambda item: (item[0], item[1]))
    return merged


def _materialize_solved_arch(
    project_ent: ResolvedEntity,
    level_ent: ResolvedEntity,
    rooms: list[SolvedRoom],
    adjacencies: list[tuple[str, str, int]],
    seed: int,
    status: str,
    *,
    auto_openings: bool = True,
    synthesize_structure: bool = False,
) -> str:
    """Materialize an accepted solved layout into explicit canonical ArchLang source with provenance."""
    elev_q = level_ent.properties.get("elevation")
    h_q = level_ent.properties.get("height")
    elev_mm = int(round(elev_q.to_mm())) if isinstance(elev_q, Quantity) else 0
    h_mm = int(round(h_q.to_mm())) if isinstance(h_q, Quantity) else 3000

    ver = "0.3" if synthesize_structure else "0.1"
    lines: list[str] = [
        f"@version {ver};",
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

    room_by_name = {r.name: r for r in rooms}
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

    split_walls = _split_collinear_wall_edges(rooms)

    # Pick longest shared segment per adjacent room pair for automatic door placement
    best_pair_wall: dict[tuple[str, str], tuple[int, int]] = {}
    for idx, (p1, p2, owners) in enumerate(split_walls):
        if len(owners) == 2:
            pair = (owners[0], owners[1])
            slen = int(round(math.hypot(p2[0] - p1[0], p2[1] - p1[1])))
            if slen >= 1050:
                prev = best_pair_wall.get(pair)
                if prev is None or slen > prev[1]:
                    best_pair_wall[pair] = (idx, slen)

    # Pick one primary exterior door on living / corridor / largest exterior wall
    entry_wall_idx: int | None = None
    best_entry_score = (-1, 0)
    for idx, (p1, p2, owners) in enumerate(split_walls):
        if len(owners) == 1:
            slen = int(round(math.hypot(p2[0] - p1[0], p2[1] - p1[1])))
            if slen < 1400:
                continue
            r_use = room_by_name[owners[0]].usage
            prio = 3 if r_use == "living" else (2 if r_use == "corridor" else 1)
            if (prio, slen) > best_entry_score:
                best_entry_score = (prio, slen)
                entry_wall_idx = idx

    door_idx = 1
    win_idx = 1
    lit_rooms: set[str] = set()
    hab_uses = {"living", "bedroom", "kitchen", "study", "dining"}

    for idx, (p1, p2, owners) in enumerate(split_walls):
        thick = 115 if len(owners) > 1 else 230
        slen = int(round(math.hypot(p2[0] - p1[0], p2[1] - p1[1])))
        openings_lines: list[str] = []

        if auto_openings:
            if len(owners) == 2:
                pair = (owners[0], owners[1])
                picked = best_pair_wall.get(pair)
                if picked is not None and picked[0] == idx:
                    uses = {room_by_name[owners[0]].usage, room_by_name[owners[1]].usage}
                    dw = 750 if uses & {"bathroom", "toilet"} else 900
                    dh = min(2100, max(1800, h_mm - 300))
                    if slen >= dw + 200 and dh <= h_mm:
                        off = max(100, (slen - dw) // 2)
                        openings_lines.append(
                            f"      door D{door_idx:02d} {{ offset: {off}mm; width: {dw}mm; height: {dh}mm; swing: in_left; }}"
                        )
                        door_idx += 1
            elif len(owners) == 1:
                owner_name = owners[0]
                r_use = room_by_name[owner_name].usage
                if idx == entry_wall_idx:
                    dw = 1050 if slen >= 1450 else 900
                    dh = min(2100, max(1800, h_mm - 300))
                    off = 250 if slen >= dw + 500 else max(100, (slen - dw) // 2)
                    openings_lines.append(
                        f"      door D_entry {{ offset: {off}mm; width: {dw}mm; height: {dh}mm; swing: in_left; }}"
                    )
                    # If entry wall is wide enough, also add a window clear of the door and corner columns
                    rem_start = off + dw + 350
                    rem_len = slen - rem_start - 350
                    if rem_len >= 1000 and r_use in hab_uses and (900 + 1200) <= h_mm:
                        ww = min(1600, rem_len)
                        openings_lines.append(
                            f"      window X{win_idx:02d} {{ offset: {rem_start}mm; width: {ww}mm; height: 1200mm; sill: 900mm; }}"
                        )
                        win_idx += 1
                        lit_rooms.add(owner_name)
                elif r_use in hab_uses and owner_name not in lit_rooms and slen >= 1400 and (900 + 1200) <= h_mm:
                    ww = min(1600, slen - 700)
                    if ww >= 600:
                        off = (slen - ww) // 2
                        openings_lines.append(
                            f"      window X{win_idx:02d} {{ offset: {off}mm; width: {ww}mm; height: 1200mm; sill: 900mm; }}"
                        )
                        win_idx += 1
                        lit_rooms.add(owner_name)

        lines.extend(
            [
                f"    wall W{idx + 1:02d} {{",
                f"      start: ({p1[0]}mm, {p1[1]}mm);",
                f"      end: ({p2[0]}mm, {p2[1]}mm);",
                f"      thickness: {thick}mm;",
                f"      height: {h_mm}mm;",
                *openings_lines,
                "    }",
            ]
        )

    if synthesize_structure and rooms:
        corners = sorted({(x, y) for r in rooms for x in (r.x_mm, r.x_mm + r.w_mm) for y in (r.y_mm, r.y_mm + r.h_mm)})
        min_x = min(x for x, _ in corners)
        max_x = max(x for x, _ in corners)
        min_y = min(y for _, y in corners)
        max_y = max(y for _, y in corners)
        for c_idx, (cx, cy) in enumerate(corners, start=1):
            ox = cx - 300 if cx == max_x and cx > min_x else cx
            oy = cy - 300 if cy == max_y and cy > min_y else cy
            lines.append(
                f"    column C{c_idx:02d} {{ origin: ({ox}mm, {oy}mm); size: (300mm, 300mm); height: {h_mm}mm; }}"
            )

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

