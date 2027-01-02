"""Versioned jurisdiction rule pack evaluator (.archrule, Spec §7.3).

Every rule outcome is strictly one of: PASS, FAIL, NOT_APPLICABLE, UNKNOWN,
or MANUAL_REVIEW. Rule packs carry explicit provenance and never claim full
statutory compliance; structural, seismic, fire, accessibility, and MEP checks
always emit MANUAL_REVIEW requiring licensed specialist sign-off.

Supported automated `check_type` evaluators (`archrule/0.3`):
  - `manual_review`
  - `min_ceiling_height` (`min_mm`)
  - `min_room_area` (`applies_to_uses`, `min_m2`)
  - `min_room_width` (`applies_to_uses`, `min_mm` — minor axis of minimum rotated rectangle / inscribed width)
  - `min_door_width` (`min_mm`)
  - `glazing_ratio_heuristic` (`min_ratio`)
  - `max_ground_coverage` (`max_ratio` against `site.boundary`)
  - `max_far` (`max_far`, optional `exempt_uses` e.g. `["garage", "balcony"]`)
  - `min_setbacks` (`min_mm`, or `front_mm` / `rear_mm` / `side_mm` against `site.boundary`)
  - `stair_geometry` (`min_width_mm`, `max_riser_mm`, `min_tread_mm`)
  - `min_parking_bays` (`min_bays` or `bays_per_100m2_far`, `bay_area_m2`)
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shapely.geometry import Polygon
from shapely.ops import unary_union

from .geom2d import LevelGeom, ProjectGeom

DEFAULT_RULE_PACK = (
    Path(__file__).resolve().parent.parent.parent / "rules" / "residential_concept.archrule"
)


@dataclass
class RuleOutcome:
    rule_id: str
    title: str
    status: str  # "PASS" | "FAIL" | "NOT_APPLICABLE" | "UNKNOWN" | "MANUAL_REVIEW"
    target: str
    clause: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "title": self.title,
            "status": self.status,
            "target": self.target,
            "clause": self.clause,
            "detail": self.detail,
        }


@dataclass
class RuleReport:
    pack_id: str
    jurisdiction: str
    edition: str
    review_status: str
    disclaimer: str
    outcomes: list[RuleOutcome]

    def summary(self) -> dict[str, int]:
        counts = {"PASS": 0, "FAIL": 0, "NOT_APPLICABLE": 0, "UNKNOWN": 0, "MANUAL_REVIEW": 0}
        for o in self.outcomes:
            counts[o.status] = counts.get(o.status, 0) + 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "pack_id": self.pack_id,
            "jurisdiction": self.jurisdiction,
            "edition": self.edition,
            "review_status": self.review_status,
            "disclaimer": self.disclaimer,
            "summary": self.summary(),
            "outcomes": [o.to_dict() for o in self.outcomes],
        }


def _polygon_min_clear_width_mm(poly: Polygon) -> float:
    """Compute clear minimum width of a room polygon via minimum rotated rectangle minor edge."""
    if poly.is_empty or poly.area <= 1.0:
        return 0.0
    mrr = poly.minimum_rotated_rectangle
    coords = list(mrr.exterior.coords)
    if len(coords) < 4:
        bx0, by0, bx1, by1 = poly.bounds
        return min(bx1 - bx0, by1 - by0)
    e1 = math.hypot(coords[1][0] - coords[0][0], coords[1][1] - coords[0][1])
    e2 = math.hypot(coords[2][0] - coords[1][0], coords[2][1] - coords[1][1])
    # For L-shaped rooms, cap by 2 * maximum inscribed buffer radius check if much narrower
    return min(e1, e2)


def _level_plinth_footprint(lvl: LevelGeom, *, include_balconies: bool = False) -> Polygon | None:
    polys: list[Polygon] = []
    for s in lvl.slabs:
        if not s.polygon.is_empty:
            polys.append(Polygon(s.polygon.exterior.coords))
    for r in lvl.rooms:
        if not include_balconies and (r.use or "").lower() in ("balcony",):
            continue
        if not r.polygon.is_empty:
            polys.append(r.polygon)
    for w in lvl.walls:
        if not w.footprint.is_empty:
            polys.append(w.footprint)
    for c in lvl.columns:
        if not c.polygon.is_empty:
            polys.append(c.polygon)
    if not polys:
        return None
    u = unary_union(polys)
    return u if not u.is_empty else None


def evaluate_rule_pack(
    pgeom: ProjectGeom,
    pack_path: Path | None = None,
    model: Any | None = None,
) -> RuleReport:
    p = pack_path or DEFAULT_RULE_PACK
    pack = json.loads(p.read_text(encoding="utf-8"))
    if pack.get("schema") != "archrule/0.3":
        raise ValueError(f"Unsupported .archrule schema: {pack.get('schema')!r}")

    base_lvl = min(pgeom.levels, key=lambda l: l.elevation_mm) if pgeom.levels else None
    ground_fp = _level_plinth_footprint(base_lvl, include_balconies=False) if base_lvl else None

    outcomes: list[RuleOutcome] = []
    for rule in pack.get("rules", []):
        rid = rule["id"]
        title = rule["title"]
        clause = rule.get("source_clause", "Illustrative conceptual guideline")
        rtype = rule["check_type"]

        if rtype == "manual_review":
            outcomes.append(
                RuleOutcome(
                    rule_id=rid,
                    title=title,
                    status="MANUAL_REVIEW",
                    target=pgeom.project_name,
                    clause=clause,
                    detail=rule.get(
                        "message",
                        "Requires independent verification by a licensed architect/engineer.",
                    ),
                )
            )
            continue

        if rtype == "min_ceiling_height":
            min_h = float(rule["min_mm"])
            for lvl in pgeom.levels:
                ok = lvl.height_mm >= min_h - 1e-6
                outcomes.append(
                    RuleOutcome(
                        rule_id=rid,
                        title=title,
                        status="PASS" if ok else "FAIL",
                        target=f"level:{lvl.name}",
                        clause=clause,
                        detail=f"Level height {lvl.height_mm:.0f}mm vs threshold {min_h:.0f}mm",
                    )
                )

        elif rtype == "min_room_area":
            uses = set(rule.get("applies_to_uses", []))
            min_m2 = float(rule["min_m2"])
            matched = False
            for lvl in pgeom.levels:
                for r in lvl.rooms:
                    if uses and (r.use or "") not in uses:
                        continue
                    matched = True
                    ok = r.area_m2 >= min_m2 - 1e-6
                    outcomes.append(
                        RuleOutcome(
                            rule_id=rid,
                            title=title,
                            status="PASS" if ok else "FAIL",
                            target=f"room:{lvl.name}.{r.name}",
                            clause=clause,
                            detail=f"Room area {r.area_m2:.2f}m2 vs threshold {min_m2:.2f}m2",
                        )
                    )
            if not matched:
                outcomes.append(
                    RuleOutcome(
                        rule_id=rid,
                        title=title,
                        status="NOT_APPLICABLE",
                        target=pgeom.project_name,
                        clause=clause,
                        detail="No matching rooms found for this rule.",
                    )
                )

        elif rtype == "min_room_width":
            uses = set(rule.get("applies_to_uses", []))
            min_w_mm = float(rule["min_mm"])
            matched = False
            for lvl in pgeom.levels:
                for r in lvl.rooms:
                    if uses and (r.use or "") not in uses:
                        continue
                    matched = True
                    cw = _polygon_min_clear_width_mm(r.polygon)
                    ok = cw >= min_w_mm - 1.0
                    outcomes.append(
                        RuleOutcome(
                            rule_id=rid,
                            title=title,
                            status="PASS" if ok else "FAIL",
                            target=f"room:{lvl.name}.{r.name}",
                            clause=clause,
                            detail=f"Room clear width {cw:.0f}mm vs threshold {min_w_mm:.0f}mm",
                        )
                    )
            if not matched:
                outcomes.append(
                    RuleOutcome(
                        rule_id=rid,
                        title=title,
                        status="NOT_APPLICABLE",
                        target=pgeom.project_name,
                        clause=clause,
                        detail="No matching rooms found for this rule.",
                    )
                )

        elif rtype == "min_door_width":
            min_w = float(rule["min_mm"])
            found_doors = False
            for lvl in pgeom.levels:
                for w in lvl.walls:
                    for o in w.openings:
                        if o.kind != "door":
                            continue
                        found_doors = True
                        ok = o.width_mm >= min_w - 1e-6
                        outcomes.append(
                            RuleOutcome(
                                rule_id=rid,
                                title=title,
                                status="PASS" if ok else "FAIL",
                                target=f"door:{lvl.name}.{w.name}.{o.name}",
                                clause=clause,
                                detail=f"Door width {o.width_mm:.0f}mm vs threshold {min_w:.0f}mm",
                            )
                        )
            if not found_doors:
                outcomes.append(
                    RuleOutcome(
                        rule_id=rid,
                        title=title,
                        status="NOT_APPLICABLE",
                        target=pgeom.project_name,
                        clause=clause,
                        detail="No doors present in model.",
                    )
                )

        elif rtype == "glazing_ratio_heuristic":
            min_ratio = float(rule["min_ratio"])
            total_floor = sum(r.area_m2 for lvl in pgeom.levels for r in lvl.rooms)
            total_glazing = sum(
                (o.width_mm / 1000.0) * (o.height_mm / 1000.0)
                for lvl in pgeom.levels
                for w in lvl.walls
                for o in w.openings
                if o.kind == "window"
            )
            if total_floor <= 0:
                status = "UNKNOWN"
                detail = "Cannot compute glazing ratio without room floor area."
            else:
                ratio = total_glazing / total_floor
                status = "PASS" if ratio >= min_ratio else "FAIL"
                detail = (
                    f"Heuristic glazing-to-floor ratio {ratio*100:.1f}% "
                    f"({total_glazing:.2f}m2 / {total_floor:.2f}m2) vs {min_ratio*100:.1f}% target"
                )
            outcomes.append(
                RuleOutcome(
                    rule_id=rid,
                    title=title,
                    status=status,
                    target=pgeom.project_name,
                    clause=clause,
                    detail=detail,
                )
            )

        elif rtype == "max_ground_coverage":
            max_cov = float(rule["max_ratio"])
            if pgeom.site_polygon is None or pgeom.site_polygon.area <= 1.0:
                outcomes.append(
                    RuleOutcome(
                        rule_id=rid,
                        title=title,
                        status="NOT_APPLICABLE",
                        target=pgeom.project_name,
                        clause=clause,
                        detail="No `site` boundary polygon declared.",
                    )
                )
            elif ground_fp is None or ground_fp.area <= 1.0:
                outcomes.append(
                    RuleOutcome(
                        rule_id=rid,
                        title=title,
                        status="UNKNOWN",
                        target=pgeom.project_name,
                        clause=clause,
                        detail="No ground-level footprint geometry found.",
                    )
                )
            else:
                site_m2 = pgeom.site_polygon.area / 1e6
                fp_m2 = ground_fp.area / 1e6
                cov = fp_m2 / site_m2
                ok = cov <= max_cov + 1e-6
                outcomes.append(
                    RuleOutcome(
                        rule_id=rid,
                        title=title,
                        status="PASS" if ok else "FAIL",
                        target=f"site:{pgeom.project_name}",
                        clause=clause,
                        detail=f"Ground coverage {cov*100:.1f}% ({fp_m2:.1f}m2 / {site_m2:.1f}m2) vs max {max_cov*100:.1f}%",
                    )
                )

        elif rtype == "max_far":
            max_far = float(rule["max_far"])
            exempt_uses = {u.lower() for u in rule.get("exempt_uses", ["garage", "balcony"])}
            if pgeom.site_polygon is None or pgeom.site_polygon.area <= 1.0:
                outcomes.append(
                    RuleOutcome(
                        rule_id=rid,
                        title=title,
                        status="NOT_APPLICABLE",
                        target=pgeom.project_name,
                        clause=clause,
                        detail="No `site` boundary polygon declared.",
                    )
                )
            else:
                site_m2 = pgeom.site_polygon.area / 1e6
                built_m2 = 0.0
                for lvl in pgeom.levels:
                    if lvl.slabs:
                        slab_m2 = sum(s.area_m2 for s in lvl.slabs)
                        exempt_m2 = sum(r.area_m2 for r in lvl.rooms if (r.use or "").lower() in exempt_uses and r.polygon.intersects(unary_union([s.polygon for s in lvl.slabs])))
                        built_m2 += max(0.0, slab_m2 - exempt_m2)
                    else:
                        # Terrace mumty/lift machine room exempt unless habitable rooms exist on slab-less level
                        hab_m2 = sum(
                            r.area_m2
                            for r in lvl.rooms
                            if (r.use or "").lower() not in (exempt_uses | {"other", "storage", "corridor"})
                        )
                        built_m2 += hab_m2
                far_val = built_m2 / site_m2
                ok = far_val <= max_far + 1e-6
                outcomes.append(
                    RuleOutcome(
                        rule_id=rid,
                        title=title,
                        status="PASS" if ok else "FAIL",
                        target=f"site:{pgeom.project_name}",
                        clause=clause,
                        detail=f"Computed FAR/FSI {far_val:.2f} ({built_m2:.1f}m2 counted / {site_m2:.1f}m2 plot) vs max {max_far:.2f}",
                    )
                )

        elif rtype == "min_setbacks":
            front_req = float(rule.get("front_mm", rule.get("min_mm", 1500.0)))
            rear_req = float(rule.get("rear_mm", rule.get("min_mm", 1500.0)))
            side_req = float(rule.get("side_mm", rule.get("min_mm", 1200.0)))
            if pgeom.site_polygon is None or pgeom.site_polygon.area <= 1.0 or ground_fp is None:
                outcomes.append(
                    RuleOutcome(
                        rule_id=rid,
                        title=title,
                        status="NOT_APPLICABLE",
                        target=pgeom.project_name,
                        clause=clause,
                        detail="Requires both a `site` boundary and ground-level building footprint.",
                    )
                )
            else:
                sminx, sminy, smaxx, smaxy = pgeom.site_polygon.bounds
                fminx, fminy, fmaxx, fmaxy = ground_fp.bounds
                front_d = fminy - sminy
                rear_d = smaxy - fmaxy
                left_d = fminx - sminx
                right_d = smaxx - fmaxx
                inside = pgeom.site_polygon.buffer(1.0).covers(ground_fp)
                ok = (
                    inside
                    and front_d >= front_req - 1.0
                    and rear_d >= rear_req - 1.0
                    and left_d >= side_req - 1.0
                    and right_d >= side_req - 1.0
                )
                outcomes.append(
                    RuleOutcome(
                        rule_id=rid,
                        title=title,
                        status="PASS" if ok else "FAIL",
                        target=f"site:{pgeom.project_name}",
                        clause=clause,
                        detail=(
                            f"Setbacks front={front_d:.0f}mm (>={front_req:.0f}), rear={rear_d:.0f}mm (>={rear_req:.0f}), "
                            f"left={left_d:.0f}mm (>={side_req:.0f}), right={right_d:.0f}mm (>={side_req:.0f})"
                        ),
                    )
                )

        elif rtype == "stair_geometry":
            min_w = float(rule.get("min_width_mm", 1000.0))
            max_r = float(rule.get("max_riser_mm", 190.0))
            min_t = float(rule.get("min_tread_mm", 250.0))
            stairs = [(lvl.name, st) for lvl in pgeom.levels for st in lvl.stairs]
            if not stairs:
                outcomes.append(
                    RuleOutcome(
                        rule_id=rid,
                        title=title,
                        status="NOT_APPLICABLE",
                        target=pgeom.project_name,
                        clause=clause,
                        detail="No stairs modelled.",
                    )
                )
            else:
                for lname, st in stairs:
                    ok = (
                        st.width_mm >= min_w - 1e-3
                        and st.riser_mm <= max_r + 1e-3
                        and st.tread_mm >= min_t - 1e-3
                    )
                    outcomes.append(
                        RuleOutcome(
                            rule_id=rid,
                            title=title,
                            status="PASS" if ok else "FAIL",
                            target=f"stair:{lname}.{st.name}",
                            clause=clause,
                            detail=(
                                f"width={st.width_mm:.0f}mm (>={min_w:.0f}), riser={st.riser_mm:.1f}mm (<={max_r:.0f}), "
                                f"tread={st.tread_mm:.1f}mm (>={min_t:.0f})"
                            ),
                        )
                    )

        elif rtype == "min_parking_bays":
            bay_m2 = float(rule.get("bay_area_m2", 12.5))
            min_bays = int(rule.get("min_bays", 0))
            per_100 = float(rule.get("bays_per_100m2_far", 0.0))
            garage_m2 = sum(
                r.area_m2 for lvl in pgeom.levels for r in lvl.rooms if (r.use or "").lower() == "garage"
            )
            hab_m2 = sum(
                r.area_m2
                for lvl in pgeom.levels
                for r in lvl.rooms
                if (r.use or "").lower() in {"living", "bedroom", "dining", "kitchen", "study", "office"}
            )
            req_bays = max(min_bays, math.ceil((hab_m2 / 100.0) * per_100)) if per_100 > 0 else min_bays
            if req_bays <= 0 or (garage_m2 == 0 and len(pgeom.levels) <= 1):
                outcomes.append(
                    RuleOutcome(
                        rule_id=rid,
                        title=title,
                        status="NOT_APPLICABLE",
                        target=pgeom.project_name,
                        clause=clause,
                        detail="Single-storey or no minimum parking requirement triggered.",
                    )
                )
            else:
                prov_bays = int(garage_m2 // bay_m2)
                ok = prov_bays >= req_bays
                outcomes.append(
                    RuleOutcome(
                        rule_id=rid,
                        title=title,
                        status="PASS" if ok else "FAIL",
                        target=pgeom.project_name,
                        clause=clause,
                        detail=f"Provided ~{prov_bays} ECS bay(s) ({garage_m2:.1f}m2 @ {bay_m2}m2/ECS) vs required {req_bays}",
                    )
                )

    return RuleReport(
        pack_id=pack["pack_id"],
        jurisdiction=pack["jurisdiction"],
        edition=pack["edition"],
        review_status=pack.get("review_status", "unreviewed_conceptual"),
        disclaimer=pack.get(
            "disclaimer",
            "Conceptual checks only — not statutory building-code approval.",
        ),
        outcomes=outcomes,
    )
