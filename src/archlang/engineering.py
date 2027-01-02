"""Conceptual engineering pre-checks & schedules for Structure, Plumbing, Electrical, and Emergency/Fire.

IMPORTANT:
  Every calculation here is a **conceptual pre-check** only. Structural sizing,
  seismic ductile detailing (IS 1893 / IS 13920), hydraulic pipe/tank sizing,
  electrical single-line diagrams, and fire/egress approvals MUST be designed
  and signed off by licensed specialist engineers.
"""

from __future__ import annotations

import math
from typing import Any

from shapely import voronoi_polygons
from shapely.geometry import MultiPoint, Point, Polygon, box
from shapely.ops import unary_union

from .sema import SemanticModel
from .units import DimKind, Quantity


def _qty_value(val: Any, target: str) -> float:
    if not isinstance(val, Quantity):
        return 0.0
    if target == "L" and val.kind == DimKind.VOLUME:
        return float(val.canonical) * 1000.0  # canonical is m3
    if target == "W" and val.kind == DimKind.POWER:
        return float(val.canonical)
    if target == "A" and val.kind == DimKind.CURRENT:
        return float(val.canonical)
    if target == "mm" and val.kind == DimKind.LENGTH:
        return val.to_mm()
    return 0.0


def evaluate_engineering(model: SemanticModel) -> dict[str, Any]:
    """Produce structured conceptual pre-check findings for structure, plumbing, electrical, and fire/emergency."""
    findings: list[dict[str, Any]] = []

    levels = [e for e in model.by_uid.values() if e.kind == "level"]
    levels.sort(key=lambda l: _qty_value(l.properties.get("elevation"), "mm"))

    # --- 1. STRUCTURE: column vertical load-path continuity & footing coverage ---
    lower_cols: list[tuple[str, float, float]] = []
    total_footings = 0
    total_columns = 0
    misaligned_cols: list[str] = []

    for idx, lvl in enumerate(levels):
        footings = [c for c in lvl.children if c.kind == "footing"]
        cols = [c for c in lvl.children if c.kind == "column"]
        total_footings += len(footings)
        total_columns += len(cols)
        cur_cols: list[tuple[str, float, float]] = []
        for col in cols:
            orig = col.properties.get("origin")
            if isinstance(orig, tuple) and len(orig) >= 2:
                cx, cy = orig[0].to_mm(), orig[1].to_mm()
                cur_cols.append((f"{lvl.name}.{col.name}", cx, cy))
                if idx > 0 and lower_cols:
                    matched = any(math.hypot(cx - lx, cy - ly) <= 150.0 for _, lx, ly in lower_cols)
                    if not matched:
                        misaligned_cols.append(f"{lvl.name}.{col.name}")
        if cur_cols:
            lower_cols = cur_cols

    ground_cols = len([c for c in levels[0].children if c.kind == "column"]) if levels else 0
    if ground_cols > 0 and total_footings < ground_cols:
        findings.append({
            "discipline": "structure",
            "status": "WARNING",
            "code": "ENG-STR-01",
            "message": f"{ground_cols} base column(s) defined with only {total_footings} footing(s) (foundation design required for every column).",
        })
    if misaligned_cols:
        findings.append({
            "discipline": "structure",
            "status": "WARNING",
            "code": "ENG-STR-02",
            "message": f"Upper-floor columns misaligned with lower load path (>150mm): {', '.join(misaligned_cols)}.",
        })
    findings.append({
        "discipline": "structure",
        "status": "MANUAL_REVIEW",
        "code": "ENG-STR-03",
        "message": "Conceptual framing only; rebar, footing bearing, soft-storey shear walls, and Seismic Zone V ductile detailing (IS 1893 / IS 13920) require structural engineer sign-off.",
    })

    # --- 2. PLUMBING: sump/OHT capacity vs 135 LPCD residential heuristic ---
    bedrooms = sum(
        1 for e in model.by_uid.values() if e.kind == "room" and e.properties.get("use") == "bedroom"
    )
    est_occupants = max(4, bedrooms * 2)
    daily_demand_l = est_occupants * 135.0
    sump_l = 0.0
    oht_l = 0.0
    rwh_l = 0.0
    septic_l = 0.0
    pipe_count = 0
    for e in model.by_uid.values():
        if e.kind == "water_tank":
            cap = _qty_value(e.properties.get("capacity"), "L")
            tt = e.properties.get("tank_type")
            if tt == "sump":
                sump_l += cap
            elif tt == "oht":
                oht_l += cap
            elif tt == "rwh":
                rwh_l += cap
            elif tt == "septic":
                septic_l += cap
        elif e.kind == "plumbing_run":
            pipe_count += 1
            slope = e.properties.get("slope_pct")
            sys_name = e.properties.get("system")
            if sys_name in ("waste", "soil") and slope is None:
                findings.append({
                    "discipline": "plumbing",
                    "status": "WARNING",
                    "code": "ENG-PLB-02",
                    "message": f"Drainage run '{e.qualified_path}' ({sys_name}) has no explicit slope_pct declared.",
                })

    if sump_l + oht_l < daily_demand_l:
        findings.append({
            "discipline": "plumbing",
            "status": "WARNING",
            "code": "ENG-PLB-01",
            "message": f"Total water storage ({sump_l + oht_l:.0f} L) is below 1-day conceptual demand ({daily_demand_l:.0f} L for ~{est_occupants} occupants @ 135 LPCD).",
        })
    else:
        findings.append({
            "discipline": "plumbing",
            "status": "PASS",
            "code": "ENG-PLB-01",
            "message": (
                f"Water storage ({sump_l:.0f} L sump + {oht_l:.0f} L OHT = {sump_l + oht_l:.0f} L) "
                f"meets 1-day conceptual demand ({daily_demand_l:.0f} L @ 135 LPCD); "
                f"RWH={rwh_l:.0f} L, septic={septic_l:.0f} L."
            ),
        })

    # --- 3. ELECTRICAL: connected load, demand kW, phase balance, breaker check, earthing ---
    panels = [e for e in model.by_uid.values() if e.kind == "elec_panel"]
    circuits = [e for e in model.by_uid.values() if e.kind == "elec_circuit"]
    phase_w: dict[str, float] = {"R": 0.0, "Y": 0.0, "B": 0.0, "three_phase": 0.0}
    total_w = 0.0
    ev_circuits = 0

    for c in circuits:
        load_w = _qty_value(c.properties.get("load"), "W")
        brk_a = _qty_value(c.properties.get("breaker"), "A")
        ph = str(c.properties.get("phase", "R"))
        phase_w[ph] = phase_w.get(ph, 0.0) + load_w
        total_w += load_w
        if c.properties.get("circuit_type") == "ev_charger":
            ev_circuits += 1
        # Rough current sanity check (230V 1-phase or 415V 3-phase, pf=0.9)
        if brk_a > 0 and load_w > 0:
            est_i = load_w / (415.0 * 1.732 * 0.9) if ph == "three_phase" else load_w / (230.0 * 0.9)
            if est_i > brk_a * 0.9:
                findings.append({
                    "discipline": "electrical",
                    "status": "WARNING",
                    "code": "ENG-ELC-02",
                    "message": f"Circuit '{c.qualified_path}' estimated current ({est_i:.1f}A) exceeds 90% of {brk_a:.0f}A breaker rating.",
                })

    has_earthing = any(bool(p.properties.get("earthing", False)) for p in panels)
    if panels and not has_earthing:
        findings.append({
            "discipline": "electrical",
            "status": "WARNING",
            "code": "ENG-ELC-01",
            "message": "No elec_panel declares earthing: true (earthing pits & lightning protection required).",
        })
    elif not panels:
        findings.append({
            "discipline": "electrical",
            "status": "WARNING",
            "code": "ENG-ELC-01",
            "message": "No elec_panel defined in model.",
        })
    else:
        findings.append({
            "discipline": "electrical",
            "status": "PASS",
            "code": "ENG-ELC-01",
            "message": f"Connected load {total_w / 1000.0:.2f} kW (~{total_w * 0.65 / 1000.0:.2f} kW @ 0.65 diversity), earthing declared, EV circuits={ev_circuits}.",
        })

    # --- 4. EMERGENCY & FIRE: per-floor extinguishers, detectors, exit signs, egress width ---
    fire_devices = [e for e in model.by_uid.values() if e.kind == "fire_device"]
    floors_missing_ext: list[str] = []
    floors_missing_det: list[str] = []
    for lvl in levels:
        devs = [c.properties.get("device_type") for c in lvl.children if c.kind == "fire_device"]
        if "extinguisher" not in devs:
            floors_missing_ext.append(lvl.name)
        if "smoke_detector" not in devs and "heat_detector" not in devs:
            floors_missing_det.append(lvl.name)
    if floors_missing_ext:
        findings.append({
            "discipline": "emergency",
            "status": "WARNING",
            "code": "ENG-FIR-01",
            "message": f"Floors missing conceptual fire extinguisher: {', '.join(floors_missing_ext)}.",
        })
    if floors_missing_det:
        findings.append({
            "discipline": "emergency",
            "status": "WARNING",
            "code": "ENG-FIR-02",
            "message": f"Floors missing smoke/heat detector: {', '.join(floors_missing_det)}.",
        })
    if not floors_missing_ext and not floors_missing_det and levels:
        findings.append({
            "discipline": "emergency",
            "status": "PASS",
            "code": "ENG-FIR-01",
            "message": f"All {len(levels)} level(s) include extinguisher and smoke/heat detector placeholders ({len(fire_devices)} total devices).",
        })

    findings.append({
        "discipline": "emergency",
        "status": "MANUAL_REVIEW",
        "code": "ENG-FIR-03",
        "message": "Fire egress travel distance, wet-riser/hydrant pressure, signage, and statutory NOC require fire-safety specialist review.",
    })

    # --- 5. TRIBUTARY GRAVITY LOADS & PRELIMINARY FOOTING AREA (Voronoi tributary areas) ---
    trib = _tributary_column_loads(levels)
    total_slab_m2 = trib["total_slab_m2"]
    if trib["columns"]:
        worst = max(trib["columns"], key=lambda c: c["factored_kn"])
        findings.append({
            "discipline": "structure",
            "status": "MANUAL_REVIEW",
            "code": "ENG-STR-04",
            "message": (
                f"Voronoi tributary gravity loads over {total_slab_m2:.1f} m2 of slab: worst column "
                f"'{worst['column']}' ~{worst['factored_kn']:.0f} kN factored (~{worst['service_kn']:.0f} kN service "
                f"-> ~{worst['footing_area_m2']:.2f} m2 footing @ {SBC_KPA:.0f} kPa assumed SBC); "
                f"average {trib['avg_factored_kn']:.0f} kN. Slab self-weight + {FINISH_KN_M2} kN/m2 finishes + "
                f"{LIVE_KN_M2} kN/m2 live, 1.5 load factor; beams, walls, and lateral loads excluded. "
                "Conceptual only — verify soil report & IS 456 / IS 875 / IS 1893."
            ),
        })
        undersized = [
            c for c in trib["columns"]
            if c["declared_footing_m2"] is not None and c["declared_footing_m2"] + 1e-6 < c["footing_area_m2"]
        ]
        if undersized:
            findings.append({
                "discipline": "structure",
                "status": "WARNING",
                "code": "ENG-STR-05",
                "message": "Declared footing plan area below preliminary requirement: " + ", ".join(
                    f"{c['column']} ({c['declared_footing_m2']:.2f} < {c['footing_area_m2']:.2f} m2)" for c in undersized
                ) + ".",
            })

    # --- 6. ELECTRICAL VOLTAGE DROP (uses circuit `length`; 15 m assumed when absent) ---
    vdrop_warnings = 0
    assumed_length_circuits = 0
    for c in circuits:
        load_w = _qty_value(c.properties.get("load"), "W")
        if load_w <= 0:
            continue
        ph = str(c.properties.get("phase", "R"))
        ctype = str(c.properties.get("circuit_type", "socket"))
        three = ph == "three_phase"
        est_i = load_w / (415.0 * 1.732 * 0.9) if three else load_w / (230.0 * 0.9)
        cable_mm2 = 2.5 if est_i <= 16 else (4.0 if est_i <= 25 else (6.0 if est_i <= 32 else 10.0))
        length_mm = _qty_value(c.properties.get("length"), "mm")
        if length_mm <= 0:
            assumed_length_circuits += 1
            run_m = DEFAULT_CIRCUIT_LENGTH_M
        else:
            run_m = length_mm / 1000.0
        # Typical PVC Cu mV/A/m: single-phase (2-core) vs three-phase (line) values
        mv_table = (
            {2.5: 15.0, 4.0: 9.5, 6.0: 6.4, 10.0: 3.8} if three else {2.5: 18.0, 4.0: 11.0, 6.0: 7.3, 10.0: 4.4}
        )
        v_nom = 415.0 if three else 230.0
        vd_pct = (est_i * run_m * mv_table[cable_mm2] / 1000.0) / v_nom * 100.0
        limit_pct = 3.0 if ctype == "lighting" else 5.0
        if vd_pct > limit_pct:
            vdrop_warnings += 1
            findings.append({
                "discipline": "electrical",
                "status": "WARNING",
                "code": "ENG-ELC-03",
                "message": (
                    f"Circuit '{c.qualified_path}' estimated voltage drop {vd_pct:.2f}% exceeds {limit_pct:.1f}% "
                    f"({run_m:.0f} m{' assumed' if length_mm <= 0 else ''}, {cable_mm2} mm2 Cu, {est_i:.1f} A)."
                ),
            })
    if assumed_length_circuits:
        findings.append({
            "discipline": "electrical",
            "status": "MANUAL_REVIEW",
            "code": "ENG-ELC-04",
            "message": (
                f"{assumed_length_circuits} circuit(s) have no `length`; voltage drop assumed {DEFAULT_CIRCUIT_LENGTH_M:.0f} m runs."
            ),
        })

    # --- 7. DAYLIGHT (per room) & EGRESS (straight-line room centroid -> nearest exit) ---
    daylight_checked = 0
    daylight_low: list[str] = []
    max_egress_m = 0.0
    egress_warnings = 0
    for lvl in levels:
        walls = [c for c in lvl.children if c.kind == "wall"]
        rooms = [c for c in lvl.children if c.kind == "room"]
        wall_pts = [p for w in walls for p in (_pt(w.properties.get("start")), _pt(w.properties.get("end"))) if p]
        exits: list[tuple[float, float]] = []
        for st in (c for c in lvl.children if c.kind == "stair"):
            exits.extend(_stair_exit_points(st))
        windows: list[tuple[float, float, float]] = []  # x, y, area_m2
        if wall_pts:
            bminx = min(p[0] for p in wall_pts)
            bmaxx = max(p[0] for p in wall_pts)
            bminy = min(p[1] for p in wall_pts)
            bmaxy = max(p[1] for p in wall_pts)
        for w in walls:
            s, e = _pt(w.properties.get("start")), _pt(w.properties.get("end"))
            if not (s and e):
                continue
            exterior = wall_pts and (
                (abs(s[0] - bminx) < 1 and abs(e[0] - bminx) < 1)
                or (abs(s[0] - bmaxx) < 1 and abs(e[0] - bmaxx) < 1)
                or (abs(s[1] - bminy) < 1 and abs(e[1] - bminy) < 1)
                or (abs(s[1] - bmaxy) < 1 and abs(e[1] - bmaxy) < 1)
            )
            for op in w.children:
                off = _qty_value(op.properties.get("offset"), "mm")
                wid = _qty_value(op.properties.get("width"), "mm")
                centre = _along(s, e, off + wid / 2.0)
                if op.kind == "door" and exterior:
                    exits.append(centre)
                elif op.kind == "window":
                    hgt = _qty_value(op.properties.get("height"), "mm")
                    windows.append((centre[0], centre[1], wid * hgt / 1e6))

        for r in rooms:
            poly = _room_polygon(r)
            if poly is None:
                continue
            use = str(r.properties.get("use", "")).lower()
            if use in HABITABLE_USES and poly.area > 0:
                daylight_checked += 1
                glaze = sum(a for x, y, a in windows if poly.buffer(200.0).contains(Point(x, y)))
                ratio = glaze / (poly.area / 1e6) * 100.0
                if ratio < 10.0:
                    daylight_low.append(f"{lvl.name}.{r.name} ({ratio:.1f}%)")
            if use in HABITABLE_USES and exits:
                c = poly.centroid
                d_m = min(math.hypot(c.x - ex, c.y - ey) for ex, ey in exits) / 1000.0
                max_egress_m = max(max_egress_m, d_m)
                if d_m > EGRESS_LIMIT_M:
                    egress_warnings += 1
                    findings.append({
                        "discipline": "emergency",
                        "status": "WARNING",
                        "code": "ENG-FIR-04",
                        "message": (
                            f"Room '{lvl.name}.{r.name}' straight-line distance to nearest stair/exterior exit "
                            f"({d_m:.1f} m) exceeds {EGRESS_LIMIT_M} m conceptual travel-distance limit."
                        ),
                    })
        if not exits and any(str(r.properties.get("use", "")).lower() in HABITABLE_USES for r in rooms):
            egress_warnings += 1
            findings.append({
                "discipline": "emergency",
                "status": "WARNING",
                "code": "ENG-FIR-05",
                "message": f"Level '{lvl.name}' has habitable rooms but no modelled stair or exterior door.",
            })

    if daylight_low:
        findings.append({
            "discipline": "architecture",
            "status": "WARNING",
            "code": "ENG-DAY-01",
            "message": f"Habitable rooms below 10% window-to-floor-area ratio (NBC 2016 Part 8): {', '.join(daylight_low)}.",
        })
    elif daylight_checked > 0:
        findings.append({
            "discipline": "architecture",
            "status": "PASS",
            "code": "ENG-DAY-01",
            "message": f"All {daylight_checked} habitable room(s) meet the 10% window-to-floor-area daylight ratio.",
        })
    # --- 7b. PATH-BASED WALKING EGRESS & ACCESSIBILITY (Dijkstra portal graph) ---
    from .diagnostics import DiagnosticBag
    from .egress import evaluate_project_egress
    from .geom2d import build_geometry

    tmp_diags = DiagnosticBag()
    pgeoms = build_geometry(model, tmp_diags)
    max_walking_egress_m = round(max_egress_m, 2)
    trapped_rooms: list[str] = []
    dead_end_count = 0
    accessibility_issue_count = 0
    if pgeoms:
        eg = evaluate_project_egress(pgeoms[0], travel_limit_m=EGRESS_LIMIT_M)
        es = eg["summary"]
        if es["max_walking_distance_m"] > 0:
            max_walking_egress_m = es["max_walking_distance_m"]
        trapped_rooms = es["trapped_rooms"]
        dead_end_count = es["dead_end_corridor_count"]
        accessibility_issue_count = es["accessibility_issue_count"]
        for tr in trapped_rooms:
            egress_warnings += 1
            findings.append({
                "discipline": "emergency",
                "status": "WARNING",
                "code": "ENG-FIR-07",
                "message": f"Habitable room '{tr}' has enclosing walls with no connected >=750 mm door route to a stair/exterior exit.",
            })
        for over_r in es["over_limit_rooms"]:
            egress_warnings += 1
            findings.append({
                "discipline": "emergency",
                "status": "WARNING",
                "code": "ENG-FIR-08",
                "message": f"Walking-path egress travel distance around walls exceeds {EGRESS_LIMIT_M} m for '{over_r}'.",
            })
        if dead_end_count > 0:
            egress_warnings += 1
            findings.append({
                "discipline": "emergency",
                "status": "WARNING",
                "code": "ENG-FIR-09",
                "message": f"{dead_end_count} corridor(s) exceed the 6.0 m single-direction dead-end limit (NBC 2016 Part 4).",
            })
        if accessibility_issue_count > 0:
            findings.append({
                "discipline": "accessibility",
                "status": "MANUAL_REVIEW",
                "code": "ENG-ACC-01",
                "message": f"{accessibility_issue_count} barrier-free note(s) (<900 mm door leaves or <1500 mm corridor turning circle).",
            })

    findings.append({
        "discipline": "emergency",
        "status": "MANUAL_REVIEW" if egress_warnings == 0 else "WARNING",
        "code": "ENG-FIR-06",
        "message": (
            f"Max walking-path room-to-exit distance {max_walking_egress_m:.1f} m "
            f"(straight-line {max_egress_m:.1f} m; trapped_rooms={len(trapped_rooms)}; dead_ends={dead_end_count}). "
            "Verify NBC Part 4 travel distances and statutory fire NOC."
        ),
    })

    return {
        "schema": "archeng/0.3",
        "disclaimer": "Conceptual engineering pre-checks only — NOT stamped engineering design or statutory approval.",
        "summary": {
            "footings": total_footings,
            "columns": total_columns,
            "total_slab_area_m2": round(total_slab_m2, 2),
            "est_gravity_load_kn": round(trib["total_factored_kn"], 1),
            "est_avg_col_load_kn": round(trib["avg_factored_kn"], 1),
            "est_max_col_load_kn": round(trib["max_factored_kn"], 1),
            "prelim_footing_area_m2": round(trib["max_footing_area_m2"], 2),
            "tributary_columns": trib["columns"],
            "water_storage_litres": round(sump_l + oht_l, 1),
            "estimated_daily_demand_litres": round(daily_demand_l, 1),
            "plumbing_runs": pipe_count,
            "elec_panels": len(panels),
            "elec_circuits": len(circuits),
            "connected_load_kw": round(total_w / 1000.0, 2),
            "estimated_demand_kw_65pct": round(total_w * 0.65 / 1000.0, 2),
            "phase_loads_kw": {k: round(v / 1000.0, 2) for k, v in phase_w.items()},
            "voltage_drop_warnings": vdrop_warnings,
            "circuits_assumed_length": assumed_length_circuits,
            "fire_devices": len(fire_devices),
            "max_egress_distance_m": round(max_egress_m, 2),
            "max_walking_egress_m": round(max_walking_egress_m, 2),
            "trapped_rooms": trapped_rooms,
            "dead_end_corridors": dead_end_count,
            "accessibility_issues": accessibility_issue_count,
            "egress_warnings": egress_warnings,
        },
        "findings": findings,
    }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

SBC_KPA = 150.0
FINISH_KN_M2 = 1.5
LIVE_KN_M2 = 2.0
LOAD_FACTOR = 1.5
DEFAULT_CIRCUIT_LENGTH_M = 15.0
EGRESS_LIMIT_M = 22.5
HABITABLE_USES = {"living", "bedroom", "study", "dining", "kitchen", "office"}


def _pt(val: Any) -> tuple[float, float] | None:
    if isinstance(val, tuple) and len(val) >= 2 and all(isinstance(v, Quantity) for v in val[:2]):
        return (val[0].to_mm(), val[1].to_mm())
    return None


def _along(s: tuple[float, float], e: tuple[float, float], dist: float) -> tuple[float, float]:
    length = math.hypot(e[0] - s[0], e[1] - s[1]) or 1.0
    return (s[0] + (e[0] - s[0]) * dist / length, s[1] + (e[1] - s[1]) * dist / length)


def _ring(val: Any) -> list[tuple[float, float]]:
    if not isinstance(val, list):
        return []
    pts = [_pt(p) for p in val]
    return [p for p in pts if p is not None]


def _room_polygon(r: Any) -> Polygon | None:
    pts = _ring(r.properties.get("polygon"))
    if len(pts) >= 3:
        return Polygon(pts)
    o, s = _pt(r.properties.get("origin")), _pt(r.properties.get("size"))
    if o and s:
        return box(o[0], o[1], o[0] + s[0], o[1] + s[1])
    return None


def _stair_exit_points(st: Any) -> list[tuple[float, float]]:
    o = _pt(st.properties.get("origin"))
    if not o:
        return []
    run = _qty_value(st.properties.get("run"), "mm")
    width = _qty_value(st.properties.get("width"), "mm")
    rot = st.properties.get("rotation")
    ang = math.radians(rot.to_deg()) if isinstance(rot, Quantity) and rot.kind == DimKind.ANGLE else 0.0
    # Both landings (bottom and top of flight) count as the exit point into the stair
    pts = []
    for along in (0.0, run):
        lx, ly = along, width / 2.0
        pts.append((o[0] + lx * math.cos(ang) - ly * math.sin(ang), o[1] + lx * math.sin(ang) + ly * math.cos(ang)))
    return pts


def _tributary_column_loads(levels: list[Any]) -> dict[str, Any]:
    """Voronoi tributary areas of the lowest column grid, accumulated over every slab above."""
    base_cols: list[tuple[str, float, float]] = []
    base_level = None
    for lvl in levels:
        cols = [c for c in lvl.children if c.kind == "column"]
        if cols:
            base_level = lvl
            for c in cols:
                o, s = _pt(c.properties.get("origin")), _pt(c.properties.get("size"))
                if o and s:
                    base_cols.append((f"{lvl.name}.{c.name}", o[0] + s[0] / 2.0, o[1] + s[1] / 2.0))
            break

    footing_rects: list[tuple[float, float, float, float]] = []
    if base_level is not None:
        for f in (c for c in base_level.children if c.kind == "footing"):
            o, s = _pt(f.properties.get("origin")), _pt(f.properties.get("size"))
            if o and s:
                footing_rects.append((o[0], o[1], o[0] + s[0], o[1] + s[1]))

    slabs: list[tuple[Polygon, float]] = []
    for lvl in levels:
        for c in lvl.children:
            if c.kind != "slab":
                continue
            outer = _ring(c.properties.get("boundary"))
            if len(outer) < 3:
                continue
            holes = [h for h in (_ring(h) for h in (c.properties.get("holes") or [])) if len(h) >= 3]
            poly = Polygon(outer, holes).buffer(0)
            t_m = _qty_value(c.properties.get("thickness"), "mm") / 1000.0 or 0.15
            slabs.append((poly, t_m))

    total_slab_m2 = sum(p.area for p, _ in slabs) / 1e6
    result: dict[str, Any] = {
        "total_slab_m2": total_slab_m2,
        "columns": [],
        "total_factored_kn": 0.0,
        "avg_factored_kn": 0.0,
        "max_factored_kn": 0.0,
        "max_footing_area_m2": 0.0,
    }
    if not base_cols or not slabs:
        return result

    if len(base_cols) == 1:
        cells = [None]
    else:
        env = unary_union([p for p, _ in slabs]).envelope.buffer(10000.0)
        vor = voronoi_polygons(MultiPoint([(x, y) for _, x, y in base_cols]), extend_to=env)
        cells = []
        for _, x, y in base_cols:
            pt = Point(x, y)
            cells.append(next((g for g in vor.geoms if g.covers(pt)), None))

    rows = []
    for (name, x, y), cell in zip(base_cols, cells):
        area_m2 = 0.0
        factored = 0.0
        for poly, t_m in slabs:
            a = (poly.area if cell is None else poly.intersection(cell).area) / 1e6
            area_m2 += a
            factored += a * LOAD_FACTOR * (t_m * 25.0 + FINISH_KN_M2 + LIVE_KN_M2)
        service = factored / LOAD_FACTOR
        declared = next(
            ((fx1 - fx0) * (fy1 - fy0) / 1e6 for fx0, fy0, fx1, fy1 in footing_rects if fx0 <= x <= fx1 and fy0 <= y <= fy1),
            None,
        )
        rows.append({
            "column": name,
            "tributary_area_m2": round(area_m2, 2),
            "factored_kn": round(factored, 1),
            "service_kn": round(service, 1),
            "footing_area_m2": round(service / SBC_KPA, 2),
            "declared_footing_m2": None if declared is None else round(declared, 2),
        })
    result["columns"] = rows
    result["total_factored_kn"] = sum(r["factored_kn"] for r in rows)
    result["avg_factored_kn"] = result["total_factored_kn"] / len(rows)
    result["max_factored_kn"] = max(r["factored_kn"] for r in rows)
    result["max_footing_area_m2"] = max(r["footing_area_m2"] for r in rows)
    return result
