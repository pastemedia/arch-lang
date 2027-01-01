"""Exact quantity takeoff, union-aware intersection deduction, and BOQ export (Spec §7.2)."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Optional

from .diagnostics import DiagnosticBag
from .geom2d import ProjectGeom
from .sema import SemanticModel
from .units import Quantity


@dataclass
class QuantityLine:
    item_id: str
    category: str  # "wall" | "wall_join_adjustment" | "room_floor" | "slab" | "door" | "window"
    name: str
    level: str
    material: str
    unit: str
    gross_qty: float
    opening_deduction: float
    net_qty: float
    unit_rate_inr: Optional[Decimal]
    total_inr: Optional[Decimal]
    rate_status: str  # "KNOWN" | "UNKNOWN"
    formula: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "category": self.category,
            "name": self.name,
            "level": self.level,
            "material": self.material,
            "unit": self.unit,
            "gross_qty": round(self.gross_qty, 6),
            "opening_deduction": round(self.opening_deduction, 6),
            "net_qty": round(self.net_qty, 6),
            "unit_rate_inr": float(self.unit_rate_inr) if self.unit_rate_inr is not None else None,
            "total_inr": float(self.total_inr) if self.total_inr is not None else None,
            "rate_status": self.rate_status,
            "formula": self.formula,
        }


@dataclass
class QuantityReport:
    project_name: str
    lines: list[QuantityLine]
    total_wall_gross_m3: float
    total_opening_deduction_m3: float
    total_join_overlap_deduction_m3: float
    total_wall_net_m3: float
    total_room_net_area_m2: float
    total_door_count: int
    total_window_count: int
    known_cost_inr: Decimal
    has_unknown_rates: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "project": self.project_name,
            "estimate_class": "conceptual_geometric_takeoff",
            "summary": {
                "total_wall_gross_m3": round(self.total_wall_gross_m3, 6),
                "total_opening_deduction_m3": round(self.total_opening_deduction_m3, 6),
                "total_join_overlap_deduction_m3": round(self.total_join_overlap_deduction_m3, 6),
                "total_wall_net_m3": round(self.total_wall_net_m3, 6),
                "total_room_net_area_m2": round(self.total_room_net_area_m2, 6),
                "total_door_count": self.total_door_count,
                "total_window_count": self.total_window_count,
                "known_cost_inr": float(self.known_cost_inr),
                "has_unknown_rates": self.has_unknown_rates,
            },
            "lines": [ln.to_dict() for ln in self.lines],
        }

    def to_csv(self) -> str:
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "item_id",
                "category",
                "name",
                "level",
                "material",
                "unit",
                "gross_qty",
                "opening_deduction",
                "net_qty",
                "unit_rate_inr",
                "total_inr",
                "rate_status",
                "formula",
            ]
        )
        for ln in self.lines:
            writer.writerow(
                [
                    ln.item_id,
                    ln.category,
                    ln.name,
                    ln.level,
                    ln.material,
                    ln.unit,
                    f"{ln.gross_qty:.6f}",
                    f"{ln.opening_deduction:.6f}",
                    f"{ln.net_qty:.6f}",
                    f"{ln.unit_rate_inr:.2f}" if ln.unit_rate_inr is not None else "UNKNOWN",
                    f"{ln.total_inr:.2f}" if ln.total_inr is not None else "UNKNOWN",
                    ln.rate_status,
                    ln.formula,
                ]
            )
        return buf.getvalue()


def _collect_material_rates(model: SemanticModel) -> dict[str, tuple[Optional[Decimal], str]]:
    rates: dict[str, tuple[Optional[Decimal], str]] = {}
    for ent in model.by_uid.values():
        if ent.kind == "material":
            mname = ent.properties.get("name", ent.name)
            ur = ent.properties.get("unit_rate")
            ru = ent.properties.get("rate_unit", "m3")
            rate_dec = ur.to_inr() if isinstance(ur, Quantity) else None
            rates[ent.name] = (rate_dec, ru)
            rates[mname] = (rate_dec, ru)
    return rates


def compute_quantities(
    model: SemanticModel, pgeom: ProjectGeom, diags: DiagnosticBag
) -> QuantityReport:
    rates = _collect_material_rates(model)
    lines: list[QuantityLine] = []
    warned_materials: set[str] = set()

    total_wall_gross_m3 = 0.0
    total_opening_ded_m3 = 0.0
    total_join_overlap_m3 = 0.0
    total_room_m2 = 0.0
    door_count = 0
    window_count = 0
    known_cost = Decimal("0")
    has_unknown = False

    def lookup_rate(mat: Optional[str], expected_unit: str, obj_id: str) -> Optional[Decimal]:
        nonlocal has_unknown
        if not mat or mat not in rates or rates[mat][0] is None:
            has_unknown = True
            key = mat or "unspecified"
            if key not in warned_materials:
                warned_materials.add(key)
                diags.warning(
                    "W5002",
                    f"Material rate missing for '{key}' ({expected_unit}); BOQ cost marked UNKNOWN",
                    object_id=obj_id,
                )
            return None
        rate_val, rate_unit = rates[mat]
        if rate_unit != expected_unit:
            has_unknown = True
            diags.warning(
                "W5002",
                f"Material '{mat}' rate unit '{rate_unit}' does not match quantity unit '{expected_unit}'; cost marked UNKNOWN",
                object_id=obj_id,
            )
            return None
        return rate_val

    for lvl in pgeom.levels:
        # Walls
        for w in lvl.walls:
            L = w.length_mm / 1000.0
            H = w.height_mm / 1000.0
            T = w.thickness_mm / 1000.0
            gross_m3 = L * H * T
            op_m3 = sum(
                (o.width_mm / 1000.0) * (o.height_mm / 1000.0) * T for o in w.openings
            )
            net_m3 = max(0.0, gross_m3 - op_m3)

            total_wall_gross_m3 += gross_m3
            total_opening_ded_m3 += op_m3

            mat_name = w.material or "unspecified"
            rate = lookup_rate(w.material, "m3", w.uid)
            total_cost = (Decimal(str(net_m3)) * rate) if rate is not None else None
            if total_cost is not None:
                known_cost += total_cost

            formula = (
                f"{L:.4f}m * {H:.4f}m * {T:.4f}m = {gross_m3:.4f}m3 gross; "
                f"minus {op_m3:.4f}m3 openings = {net_m3:.4f}m3 net"
            )
            lines.append(
                QuantityLine(
                    item_id=w.uid,
                    category="wall",
                    name=w.name,
                    level=lvl.name,
                    material=mat_name,
                    unit="m3",
                    gross_qty=gross_m3,
                    opening_deduction=op_m3,
                    net_qty=net_m3,
                    unit_rate_inr=rate,
                    total_inr=total_cost,
                    rate_status="KNOWN" if rate is not None else "UNKNOWN",
                    formula=formula,
                )
            )

            for o in w.openings:
                if o.kind == "door":
                    door_count += 1
                else:
                    window_count += 1
                o_area = (o.width_mm / 1000.0) * (o.height_mm / 1000.0)
                has_unknown = True
                lines.append(
                    QuantityLine(
                        item_id=o.uid,
                        category=o.kind,
                        name=o.name,
                        level=lvl.name,
                        material="unspecified",
                        unit="item",
                        gross_qty=1.0,
                        opening_deduction=0.0,
                        net_qty=1.0,
                        unit_rate_inr=None,
                        total_inr=None,
                        rate_status="UNKNOWN",
                        formula=f"1 {o.kind} ({o.width_mm:.0f}mm x {o.height_mm:.0f}mm = {o_area:.4f}m2)",
                    )
                )

        # Exact height-sliced union-based L/T/X wall join intersection deduction (Spec §7.2, §14)
        if lvl.wall_overlap_area_m2 > 1e-9 and lvl.walls:
            from shapely.ops import unary_union

            distinct_heights = sorted({w.height_mm for w in lvl.walls if w.height_mm > 0})
            overlap_vol_m3 = 0.0
            overlap_cost_deduction = Decimal("0")
            any_deduct_cost = False
            all_slices_priced = True
            prev_h = 0.0
            slice_notes: list[str] = []

            for h_mm in distinct_heights:
                dh_m = (h_mm - prev_h) / 1000.0
                prev_h = h_mm
                if dh_m <= 1e-9:
                    continue
                active = [w for w in lvl.walls if w.height_mm >= h_mm - 1e-6]
                if len(active) < 2:
                    continue
                sum_a_mm2 = sum(w.footprint.area for w in active)
                union_a_mm2 = unary_union([w.footprint for w in active]).area
                slice_ov_m2 = max(0.0, sum_a_mm2 - union_a_mm2) / 1_000_000.0
                if slice_ov_m2 <= 1e-9:
                    continue
                slice_vol_m3 = slice_ov_m2 * dh_m
                overlap_vol_m3 += slice_vol_m3
                slice_notes.append(f"{slice_ov_m2:.4f}m2*{dh_m:.3f}m")

                intersecting: list = []
                for i in range(len(active)):
                    wi = active[i]
                    if any(
                        wi.footprint.intersection(active[j].footprint).area > 1.0
                        for j in range(len(active))
                        if i != j
                    ):
                        intersecting.append(wi)
                active_rates: list[Decimal] = []
                for w in intersecting:
                    if w.material and w.material in rates:
                        rv, ru = rates[w.material]
                        if rv is not None and ru == "m3":
                            active_rates.append(rv)
                if intersecting and len(active_rates) == len(intersecting):
                    avg_rate = sum(active_rates, Decimal("0")) / Decimal(len(active_rates))
                    overlap_cost_deduction += Decimal(str(slice_vol_m3)) * avg_rate
                    any_deduct_cost = True
                else:
                    all_slices_priced = False

            if overlap_vol_m3 > 1e-9:
                total_join_overlap_m3 += overlap_vol_m3
                ded_total: Optional[Decimal] = None
                ded_rate: Optional[Decimal] = None
                if any_deduct_cost:
                    ded_total = -overlap_cost_deduction
                    known_cost -= overlap_cost_deduction
                    ded_rate = (overlap_cost_deduction / Decimal(str(overlap_vol_m3))).quantize(Decimal("0.01"))
                ded_status = "KNOWN" if (any_deduct_cost and all_slices_priced) else "UNKNOWN"
                if ded_status == "UNKNOWN":
                    has_unknown = True
                lines.append(
                    QuantityLine(
                        item_id=f"{lvl.uid}:wall_joins",
                        category="wall_join_adjustment",
                        name=f"{lvl.name}_wall_joins",
                        level=lvl.name,
                        material="deduction",
                        unit="m3",
                        gross_qty=0.0,
                        opening_deduction=overlap_vol_m3,
                        net_qty=-overlap_vol_m3,
                        unit_rate_inr=ded_rate,
                        total_inr=ded_total,
                        rate_status=ded_status,
                        formula=(
                            f"Height-sliced 2D union overlap ({' + '.join(slice_notes)}) = "
                            f"-{overlap_vol_m3:.6f}m3 (prevents L/T/X-join double-counting)"
                        ),
                    )
                )

        # Rooms (net floor finish area)
        for r in lvl.rooms:
            total_room_m2 += r.area_m2
            mat_name = r.finish or "unspecified"
            rate = lookup_rate(r.finish, "m2", r.uid)
            total_cost = (Decimal(str(r.area_m2)) * rate) if rate is not None else None
            if total_cost is not None:
                known_cost += total_cost
            lines.append(
                QuantityLine(
                    item_id=r.uid,
                    category="room_floor",
                    name=r.name,
                    level=lvl.name,
                    material=mat_name,
                    unit="m2",
                    gross_qty=r.area_m2,
                    opening_deduction=0.0,
                    net_qty=r.area_m2,
                    unit_rate_inr=rate,
                    total_inr=total_cost,
                    rate_status="KNOWN" if rate is not None else "UNKNOWN",
                    formula=f"Closed polygon net area = {r.area_m2:.4f}m2",
                )
            )

        # Slabs
        for s in lvl.slabs:
            vol_m3 = s.area_m2 * (s.thickness_mm / 1000.0)
            mat_name = s.material or "unspecified"
            rate = lookup_rate(s.material, "m3", s.uid)
            total_cost = (Decimal(str(vol_m3)) * rate) if rate is not None else None
            if total_cost is not None:
                known_cost += total_cost
            lines.append(
                QuantityLine(
                    item_id=s.uid,
                    category="slab",
                    name=s.name,
                    level=lvl.name,
                    material=mat_name,
                    unit="m3",
                    gross_qty=vol_m3,
                    opening_deduction=0.0,
                    net_qty=vol_m3,
                    unit_rate_inr=rate,
                    total_inr=total_cost,
                    rate_status="KNOWN" if rate is not None else "UNKNOWN",
                    formula=f"{s.area_m2:.4f}m2 * {s.thickness_mm/1000.0:.4f}m = {vol_m3:.4f}m3",
                )
            )

    total_wall_net_m3 = max(
        0.0, total_wall_gross_m3 - total_opening_ded_m3 - total_join_overlap_m3
    )

    return QuantityReport(
        project_name=pgeom.project_name,
        lines=lines,
        total_wall_gross_m3=total_wall_gross_m3,
        total_opening_deduction_m3=total_opening_ded_m3,
        total_join_overlap_deduction_m3=total_join_overlap_m3,
        total_wall_net_m3=total_wall_net_m3,
        total_room_net_area_m2=total_room_m2,
        total_door_count=door_count,
        total_window_count=window_count,
        known_cost_inr=known_cost.quantize(Decimal("0.01")),
        has_unknown_rates=has_unknown,
    )
