"""Versioned jurisdiction rule pack evaluator (.archrule, Spec §7.3).

Every rule outcome is strictly one of: PASS, FAIL, NOT_APPLICABLE, UNKNOWN,
or MANUAL_REVIEW. Rule packs carry explicit provenance and never claim full
statutory compliance; structural, seismic, fire, accessibility, and MEP checks
always emit MANUAL_REVIEW requiring licensed specialist sign-off.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .geom2d import ProjectGeom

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


def evaluate_rule_pack(pgeom: ProjectGeom, pack_path: Path | None = None) -> RuleReport:
    p = pack_path or DEFAULT_RULE_PACK
    pack = json.loads(p.read_text(encoding="utf-8"))
    if pack.get("schema") != "archrule/0.3":
        raise ValueError(f"Unsupported .archrule schema: {pack.get('schema')!r}")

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
