"""ECBC & Eco-Niwas Samhita (ENS) Solar & Envelope Thermal Screening (`arch climate`).

Evaluates residential & commercial building envelope thermal performance across
India's 5 NBC / ECBC climate zones (`composite`, `hot_dry`, `warm_humid`,
`temperate`, `cold`):
  - Opaque wall & roof U-values (W/m2.K) inferred from material type & thickness
    (`aac_block`, `brick`, `fly_ash`, `rcc`, etc.).
  - Window-to-Wall Ratio (WWR) across N / E / S / W facade orientations honoring
    `site.north_angle`.
  - Roof / balcony overhang shading Projection Factor (`PF = overhang / height`)
    reducing effective Solar Heat Gain Coefficient (`SHGC_eff`).
  - Residential Envelope Transmittance Value (**RETV**, W/m2) checked against
    the Eco-Niwas Samhita Part 1 threshold (`<= 15.0 W/m2` for non-cold zones)
    and roof U-value threshold (`<= 1.20 W/m2.K`).

Conceptual envelope screening only — not an hourly EnergyPlus dynamic simulation.
"""

from __future__ import annotations

import math
from typing import Any

from .geom2d import ProjectGeom

# Eco-Niwas Samhita (Part 1) climate zone coefficients (a_opaque, b_non_opaque, c_cond) & orientation omega factors
# Reference: BEE Eco-Niwas Samhita 2018 Building Envelope RETV formulation
ENS_ZONE_COEFFS: dict[str, dict[str, Any]] = {
    "composite": {
        "label": "Composite (Delhi / Lucknow / Bhopal)",
        "a": 6.06,
        "b": 1.85,
        "c": 68.99,
        "omega": {"N": 0.55, "E": 1.12, "S": 0.96, "W": 1.25},
        "retv_limit": 15.0,
        "roof_u_limit": 1.20,
    },
    "hot_dry": {
        "label": "Hot-Dry (Ahmedabad / Jaipur / Jodhpur)",
        "a": 5.15,
        "b": 2.31,
        "c": 65.21,
        "omega": {"N": 0.53, "E": 1.14, "S": 0.97, "W": 1.28},
        "retv_limit": 15.0,
        "roof_u_limit": 1.20,
    },
    "warm_humid": {
        "label": "Warm-Humid (Mumbai / Chennai / Kolkata / Guwahati)",
        "a": 5.15,
        "b": 1.31,
        "c": 65.21,
        "omega": {"N": 0.61, "E": 1.11, "S": 0.94, "W": 1.22},
        "retv_limit": 15.0,
        "roof_u_limit": 1.20,
    },
    "temperate": {
        "label": "Temperate / Sub-Himalayan Hill (Bengaluru / Imphal / Pune)",
        "a": 3.38,
        "b": 0.37,
        "c": 63.69,
        "omega": {"N": 0.58, "E": 1.13, "S": 0.92, "W": 1.24},
        "retv_limit": 15.0,
        "roof_u_limit": 1.20,
    },
    "cold": {
        "label": "Cold (Shimla / Shillong / Leh — U-envelope winter retention)",
        "a": 4.50,
        "b": 0.90,
        "c": 35.00,
        "omega": {"N": 0.50, "E": 1.00, "S": 1.15, "W": 1.05},
        "retv_limit": 15.0,
        "roof_u_limit": 1.20,
    },
}


def _material_conductivity_w_mk(mat_name: str | None) -> float:
    m = (mat_name or "").lower()
    if "aac" in m or "autoclaved" in m or "cellular" in m:
        return 0.16  # AAC block ~0.16 W/m.K (superior thermal performance!)
    if "fly_ash" in m or "flyash" in m:
        return 0.62
    if "rcc" in m or "concrete" in m or "m25" in m:
        return 1.58
    if "stone" in m:
        return 1.80
    return 0.81  # Standard burnt clay brick masonry


def _wall_u_value(thickness_mm: float, material: str | None) -> float:
    # R_total = R_si (0.13) + R_plaster (0.036) + t/k + R_se (0.04)
    k = _material_conductivity_w_mk(material)
    t_m = max(0.05, thickness_mm / 1000.0)
    r_tot = 0.13 + 0.036 + (t_m / k) + 0.04
    return 1.0 / r_tot


def _roof_u_value(thickness_mm: float, material: str | None) -> float:
    # Roof slab + screed/tile finish (R_si=0.10, R_finish=0.18, R_se=0.04)
    k = _material_conductivity_w_mk(material or "rcc")
    t_m = max(0.10, thickness_mm / 1000.0)
    r_tot = 0.10 + 0.18 + (t_m / k) + 0.04
    return 1.0 / r_tot


def _cardinal_orientation(nx: float, ny: float, north_angle_deg: float) -> str:
    # Outward normal angle relative to True North (+Y when north_angle=0)
    ang = (math.degrees(math.atan2(nx, ny)) - north_angle_deg) % 360.0
    if ang < 45.0 or ang >= 315.0:
        return "N"
    if ang < 135.0:
        return "E"
    if ang < 225.0:
        return "S"
    return "W"


def _shading_multiplier(pf: float) -> float:
    """ENS overhang projection factor shading credit (PF = overhang / window_height)."""
    pf_clamped = max(0.0, min(1.2, pf))
    return max(0.45, 1.0 - 0.48 * pf_clamped)


def evaluate_climate_envelope(
    pgeom: ProjectGeom,
    *,
    climate_zone: str = "temperate",
    glazing_u_w_m2k: float = 5.2,
    glazing_shgc: float = 0.60,
    default_chajja_mm: float | None = None,
) -> dict[str, Any]:
    """Compute ECBC / Eco-Niwas Samhita WWR, orientation solar gains, roof U-value, and RETV."""
    zkey = climate_zone.lower() if climate_zone.lower() in ENS_ZONE_COEFFS else "temperate"
    zc = ENS_ZONE_COEFFS[zkey]

    overhang_mm = max((rf.overhang_mm for lvl in pgeom.levels for rf in lvl.roofs), default=0.0)
    if default_chajja_mm is None:
        default_chajja_mm = max(300.0, min(900.0, overhang_mm)) if overhang_mm > 0 else 300.0

    orient_stats: dict[str, dict[str, float]] = {
        d: {"gross_wall_m2": 0.0, "window_m2": 0.0, "opaque_m2": 0.0} for d in ("N", "E", "S", "W")
    }

    opaque_u_area_sum = 0.0
    opaque_omega_u_sum = 0.0
    win_u_area_sum = 0.0
    win_shgc_omega_sum = 0.0
    total_env_area_m2 = 0.0
    total_win_area_m2 = 0.0

    for lvl in pgeom.levels:
        if not lvl.walls:
            continue
        xs = [c for w in lvl.walls for c in (w.start_mm[0], w.end_mm[0])]
        ys = [c for w in lvl.walls for c in (w.start_mm[1], w.end_mm[1])]
        minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
        cx_lvl, cy_lvl = 0.5 * (minx + maxx), 0.5 * (miny + maxy)

        for w in lvl.walls:
            sx, sy = w.start_mm
            ex, ey = w.end_mm
            is_ext = (
                (abs(sx - minx) < 250 and abs(ex - minx) < 250)
                or (abs(sx - maxx) < 250 and abs(ex - maxx) < 250)
                or (abs(sy - miny) < 250 and abs(ey - miny) < 250)
                or (abs(sy - maxy) < 250 and abs(ey - maxy) < 250)
            )
            if not is_ext:
                continue
            # Ensure outward normal points away from building centroid
            mx, my = 0.5 * (sx + ex), 0.5 * (sy + ey)
            wlen_safe = max(1.0, w.length_mm)
            nx, ny = -(ey - sy) / wlen_safe, (ex - sx) / wlen_safe
            if (mx - cx_lvl) * nx + (my - cy_lvl) * ny < 0:
                nx, ny = -nx, -ny
            card = _cardinal_orientation(nx, ny, pgeom.north_angle_deg)
            omega = float(zc["omega"][card])

            gross_m2 = (w.length_mm * w.height_mm) / 1e6
            win_m2 = sum((o.width_mm * o.height_mm) / 1e6 for o in w.openings if o.kind == "window")
            door_m2 = sum((o.width_mm * o.height_mm) / 1e6 for o in w.openings if o.kind == "door")
            opaque_m2 = max(0.0, gross_m2 - win_m2 - door_m2)

            u_wall = _wall_u_value(w.thickness_mm, w.material)
            opaque_u_area_sum += opaque_m2 * u_wall
            opaque_omega_u_sum += opaque_m2 * u_wall * omega

            for o in w.openings:
                if o.kind == "window":
                    oa_m2 = (o.width_mm * o.height_mm) / 1e6
                    pf = default_chajja_mm / max(300.0, o.height_mm)
                    shgc_eff = glazing_shgc * _shading_multiplier(pf)
                    win_u_area_sum += oa_m2 * glazing_u_w_m2k
                    win_shgc_omega_sum += oa_m2 * shgc_eff * omega

            orient_stats[card]["gross_wall_m2"] += gross_m2
            orient_stats[card]["window_m2"] += win_m2
            orient_stats[card]["opaque_m2"] += opaque_m2
            total_env_area_m2 += opaque_m2 + win_m2
            total_win_area_m2 += win_m2

    # Eco-Niwas Samhita RETV (W/m2 of envelope area excluding roof)
    if total_env_area_m2 > 1e-6:
        retv = (
            zc["a"] * opaque_omega_u_sum
            + zc["b"] * win_u_area_sum
            + zc["c"] * win_shgc_omega_sum
        ) / total_env_area_m2
    else:
        retv = 0.0

    wwr_pct = (total_win_area_m2 / total_env_area_m2 * 100.0) if total_env_area_m2 > 1e-6 else 0.0
    avg_wall_u = (
        opaque_u_area_sum / max(1e-6, total_env_area_m2 - total_win_area_m2)
        if (total_env_area_m2 - total_win_area_m2) > 1e-6
        else 0.0
    )

    roofs = [rf for lvl in pgeom.levels for rf in lvl.roofs]
    if roofs:
        roof_u = sum(_roof_u_value(rf.thickness_mm, rf.material) * rf.area_m2 for rf in roofs) / max(
            1e-6, sum(rf.area_m2 for rf in roofs)
        )
    else:
        roof_u = _roof_u_value(150.0, "rcc")

    recommendations: list[str] = []
    if retv > zc["retv_limit"]:
        recommendations.append(
            f"RETV ({retv:.2f} W/m2) exceeds Eco-Niwas Samhita limit ({zc['retv_limit']:.1f} W/m2): "
            "switch exterior walls to AAC block, add >=600 mm West/East chajja shading, or use solar-control DGU glazing (SHGC <= 0.40)."
        )
    if roof_u > zc["roof_u_limit"]:
        recommendations.append(
            f"Uninsulated RCC roof U-value ({roof_u:.2f} W/m2.K) exceeds ENS 1.20 W/m2.K target: "
            "add 50 mm XPS/PUF over-deck insulation + high-SRI cool-roof tile."
        )
    west_win = orient_stats["W"]["window_m2"]
    if total_win_area_m2 > 0 and (west_win / total_win_area_m2) > 0.35:
        recommendations.append(
            "Over 35% of window glazing faces West (peak afternoon heat gain); shift glazing to North/South or add vertical fins."
        )

    return {
        "schema": "archclimate/0.1",
        "project": pgeom.project_name,
        "climate_zone": zkey,
        "climate_zone_label": zc["label"],
        "standard": "BEE Eco-Niwas Samhita (Part 1) & ECBC Conceptual Screening",
        "summary": {
            "envelope_area_m2": round(total_env_area_m2, 2),
            "window_area_m2": round(total_win_area_m2, 2),
            "wwr_pct": round(wwr_pct, 2),
            "avg_opaque_wall_u_w_m2k": round(avg_wall_u, 3),
            "roof_u_w_m2k": round(roof_u, 3),
            "retv_w_m2": round(retv, 2),
            "retv_limit_w_m2": zc["retv_limit"],
            "retv_compliant": retv <= zc["retv_limit"],
            "roof_u_compliant": roof_u <= zc["roof_u_limit"],
        },
        "orientations": {
            k: {mk: round(mv, 2) for mk, mv in v.items()} for k, v in orient_stats.items()
        },
        "recommendations": recommendations,
    }
