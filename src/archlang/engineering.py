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

    return {
        "schema": "archeng/0.1",
        "disclaimer": "Conceptual engineering pre-checks only — NOT stamped engineering design or statutory approval.",
        "summary": {
            "footings": total_footings,
            "columns": total_columns,
            "water_storage_litres": round(sump_l + oht_l, 1),
            "estimated_daily_demand_litres": round(daily_demand_l, 1),
            "plumbing_runs": pipe_count,
            "elec_panels": len(panels),
            "elec_circuits": len(circuits),
            "connected_load_kw": round(total_w / 1000.0, 2),
            "estimated_demand_kw_65pct": round(total_w * 0.65 / 1000.0, 2),
            "phase_loads_kw": {k: round(v / 1000.0, 2) for k, v in phase_w.items()},
            "fire_devices": len(fire_devices),
        },
        "findings": findings,
    }
