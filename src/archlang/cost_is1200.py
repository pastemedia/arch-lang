"""IS 1200 / CPWD DSR-aligned detailed quantity takeoff engine (`arch boq-xlsx`).

Implements Indian Standard IS 1200 measurement conventions across all modelled
elements while keeping the original `cost.compute_quantities` conceptual report
100% untouched for backward compatibility:

  - IS 1200 Part 1 (Earthwork): Footing excavation with 150 mm working-space offset.
  - IS 1200 Part 2 (Concrete): 100 mm PCC leveling course, isolated footings,
    columns, beams, slabs (net of holes), stairs (waist slab + steps), roofs, and
    RCC lintels over wall openings (bearing = 150 mm each side, depth = 150 mm).
  - IS 1200 Part 3 (Masonry):
      * No deduction for small openings <= 0.10 m2 (100,000 mm2).
      * Full opening deduction > 0.10 m2.
      * Deduction for embedded RCC lintels + height-sliced L/T/X wall-join overlaps.
  - IS 1200 Part 5 (Formwork / Shuttering): Footing sides, column perimeter,
    beam soffit + sides, slab soffit, stair soffit + risers, and lintel sides/soffit (m2).
  - IS 456 / IS 13920 Preliminary Rebar Schedule: Member-type steel ratios (kg/m3)
    itemized by level and member category (kg & metric tonnes).
  - IS 1200 Part 12 (Plastering):
      * Opening area <= 0.50 m2: no deduction on either face, no addition for jambs.
      * Opening area > 0.50 m2 and <= 3.00 m2: deduct ONE face only (internal).
      * Opening area > 3.00 m2: deduct BOTH faces and add jambs/soffits/sills!
  - IS 1200 Part 8 / 11 (Joinery & Flooring): Vitrified / anti-skid flooring (m2),
    doors (m2 & count), and windows (m2 & count).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .cost import compute_quantities
from .cost_scenarios import DEFAULT_RATES_PATH, compare_cost_scenarios
from .diagnostics import DiagnosticBag
from .geom2d import ProjectGeom
from .sema import SemanticModel
from .units import DimKind, Quantity


@dataclass
class IS1200Line:
    sno: int
    dsr_code: str
    trade: str
    level: str
    element: str
    description: str
    unit: str
    gross_qty: float
    deduction_qty: float
    net_qty: float
    rate_inr: float
    amount_inr: float
    is1200_note: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "sno": self.sno,
            "dsr_code": self.dsr_code,
            "trade": self.trade,
            "level": self.level,
            "element": self.element,
            "description": self.description,
            "unit": self.unit,
            "gross_qty": round(self.gross_qty, 3),
            "deduction_qty": round(self.deduction_qty, 3),
            "net_qty": round(self.net_qty, 3),
            "rate_inr": round(self.rate_inr, 2),
            "amount_inr": round(self.amount_inr, 2),
            "is1200_note": self.is1200_note,
        }


@dataclass
class RebarScheduleRow:
    level: str
    member_type: str
    member_count: int
    concrete_m3: float
    ratio_kg_m3: float
    steel_kg: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "member_type": self.member_type,
            "member_count": self.member_count,
            "concrete_m3": round(self.concrete_m3, 3),
            "ratio_kg_m3": round(self.ratio_kg_m3, 1),
            "steel_kg": round(self.steel_kg, 2),
        }


@dataclass
class IS1200Report:
    project_name: str
    project_label: str
    standard: str
    lines: list[IS1200Line] = field(default_factory=list)
    rebar_schedule: list[RebarScheduleRow] = field(default_factory=list)
    trade_totals_inr: dict[str, float] = field(default_factory=dict)
    scenarios: list[dict[str, Any]] = field(default_factory=list)
    subtotal_inr: float = 0.0
    gst_18pct_inr: float = 0.0
    contingency_5pct_inr: float = 0.0
    grand_total_inr: float = 0.0
    total_concrete_m3: float = 0.0
    total_formwork_m2: float = 0.0
    total_rebar_kg: float = 0.0
    total_masonry_m3: float = 0.0
    total_plaster_m2: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "archboq_is1200/0.1",
            "project": self.project_name,
            "project_label": self.project_label,
            "standard": self.standard,
            "disclaimer": (
                "Conceptual IS-1200 / CPWD DSR-aligned takeoff for preliminary budgeting. "
                "Verify bar-bending schedules (BBS), soil excavation depths, and local SOR rates before tender."
            ),
            "summary": {
                "line_count": len(self.lines),
                "total_concrete_m3": round(self.total_concrete_m3, 3),
                "total_formwork_m2": round(self.total_formwork_m2, 2),
                "total_rebar_kg": round(self.total_rebar_kg, 1),
                "total_rebar_tonnes": round(self.total_rebar_kg / 1000.0, 3),
                "total_masonry_m3": round(self.total_masonry_m3, 3),
                "total_plaster_m2": round(self.total_plaster_m2, 2),
                "trade_totals_inr": {k: round(v, 2) for k, v in self.trade_totals_inr.items()},
                "subtotal_inr": round(self.subtotal_inr, 2),
                "gst_18pct_inr": round(self.gst_18pct_inr, 2),
                "contingency_5pct_inr": round(self.contingency_5pct_inr, 2),
                "grand_total_inr": round(self.grand_total_inr, 2),
            },
            "rebar_schedule": [r.to_dict() for r in self.rebar_schedule],
            "scenarios": self.scenarios,
            "lines": [ln.to_dict() for ln in self.lines],
        }


def _qty_mm(val: Any, default: float = 0.0) -> float:
    if isinstance(val, Quantity) and val.kind == DimKind.LENGTH:
        return val.to_mm()
    return default


def compute_is1200_boq(
    model: SemanticModel,
    pgeom: ProjectGeom,
    diags: DiagnosticBag | None = None,
    rates_path: Path | None = None,
) -> IS1200Report:
    """Compute a complete IS 1200 / CPWD DSR trade-wise BOQ with formwork, rebar, and plastering."""
    rpath = rates_path or DEFAULT_RATES_PATH
    rdata = json.loads(rpath.read_text(encoding="utf-8"))
    dsr = rdata["dsr_items"]
    rebar_norms: dict[str, float] = rdata["rebar_kg_per_m3"]

    # Also collect project-declared material rates when explicitly specified
    proj_mat_rates: dict[str, tuple[float, str]] = {}
    for ent in model.by_uid.values():
        if ent.kind == "material":
            ur = ent.properties.get("unit_rate")
            ru = ent.properties.get("rate_unit", "m3")
            if isinstance(ur, Quantity):
                proj_mat_rates[ent.name] = (float(ur.canonical), str(ru))
                if "name" in ent.properties:
                    proj_mat_rates[str(ent.properties["name"])] = (float(ur.canonical), str(ru))

    base_qrep = compute_quantities(model, pgeom, diags if diags is not None else DiagnosticBag())
    scen_rep = compare_cost_scenarios(base_qrep, rpath)

    lines: list[IS1200Line] = []
    rebar_rows: list[RebarScheduleRow] = []

    def add_line(
        item_key: str,
        trade: str,
        level_name: str,
        elem_name: str,
        gross: float,
        ded: float,
        note: str,
        *,
        rate_override: float | None = None,
        desc_override: str | None = None,
    ) -> float:
        net = max(0.0, gross - ded)
        if net <= 1e-6 and gross <= 1e-6:
            return 0.0
        spec = dsr[item_key]
        rate = rate_override if rate_override is not None else float(spec["rate_inr"])
        amt = net * rate
        lines.append(
            IS1200Line(
                sno=len(lines) + 1,
                dsr_code=spec["dsr_code"],
                trade=trade,
                level=level_name,
                element=elem_name,
                description=desc_override or spec["description"],
                unit=spec["unit"],
                gross_qty=gross,
                deduction_qty=ded,
                net_qty=net,
                rate_inr=rate,
                amount_inr=amt,
                is1200_note=note,
            )
        )
        return net

    model_levels = {e.name: e for e in model.by_uid.values() if e.kind == "level"}

    total_conc = 0.0
    total_fw = 0.0
    total_rebar = 0.0
    total_mas = 0.0
    total_plast = 0.0

    for lvl in pgeom.levels:
        mlvl = model_levels.get(lvl.name)
        # 1. Substructure: Footings -> Earthwork + PCC M15 + RCC M25 + Formwork + Rebar
        footings = [c for c in getattr(mlvl, "children", ()) if c.kind == "footing"] if mlvl else []
        if footings:
            exc_m3 = 0.0
            pcc_m3 = 0.0
            ftn_m3 = 0.0
            ftn_fw_m2 = 0.0
            for ftn in footings:
                sz = ftn.properties.get("size")
                dp = _qty_mm(ftn.properties.get("depth"), 450.0)
                el = _qty_mm(ftn.properties.get("elevation"), -1500.0)
                if isinstance(sz, tuple) and len(sz) >= 2:
                    fw_m = _qty_mm(sz[0]) / 1000.0
                    fd_m = _qty_mm(sz[1]) / 1000.0
                    fdep_m = dp / 1000.0
                    exc_depth_m = max(fdep_m + 0.10, abs(el) / 1000.0 + fdep_m + 0.10)
                    # IS 1200 Pt 1: 150 mm working clearance each side for footing pit
                    exc_m3 += (fw_m + 0.30) * (fd_m + 0.30) * exc_depth_m
                    pcc_m3 += (fw_m + 0.20) * (fd_m + 0.20) * 0.10
                    ftn_m3 += fw_m * fd_m * fdep_m
                    ftn_fw_m2 += 2.0 * (fw_m + fd_m) * fdep_m
            add_line("earthwork_excavation", "1. Earthwork", lvl.name, f"{len(footings)} Footing Pits", exc_m3, 0.0, "IS 1200 Pt 1 (+150mm working space)")
            add_line("pcc_m15_bed", "2. Concrete (RCC/PCC)", lvl.name, "PCC 100mm Bed", pcc_m3, 0.0, "IS 1200 Pt 2 (+100mm projection)")
            net_fc = add_line("rcc_m25_substructure", "2. Concrete (RCC/PCC)", lvl.name, f"{len(footings)} Isolated Footings", ftn_m3, 0.0, "IS 1200 Pt 2")
            net_ffw = add_line("formwork_shuttering", "3. Formwork (Shuttering)", lvl.name, "Footing Sides", ftn_fw_m2, 0.0, "IS 1200 Pt 5")
            f_steel = net_fc * rebar_norms["footing"]
            rebar_rows.append(RebarScheduleRow(lvl.name, "footing", len(footings), net_fc, rebar_norms["footing"], f_steel))
            total_conc += net_fc
            total_fw += net_ffw
            total_rebar += f_steel

        # 2. Columns
        if lvl.columns:
            col_m3 = sum((c.size_mm[0] / 1000.0) * (c.size_mm[1] / 1000.0) * (c.height_mm / 1000.0) for c in lvl.columns)
            col_fw = sum(2.0 * ((c.size_mm[0] + c.size_mm[1]) / 1000.0) * (c.height_mm / 1000.0) for c in lvl.columns)
            nc = add_line("rcc_m25_superstructure", "2. Concrete (RCC/PCC)", lvl.name, f"{len(lvl.columns)} RCC Columns", col_m3, 0.0, "IS 1200 Pt 2")
            nfw = add_line("formwork_shuttering", "3. Formwork (Shuttering)", lvl.name, "Column Shuttering", col_fw, 0.0, "IS 1200 Pt 5 (perimeter x height)")
            c_steel = nc * rebar_norms["column"]
            rebar_rows.append(RebarScheduleRow(lvl.name, "column", len(lvl.columns), nc, rebar_norms["column"], c_steel))
            total_conc += nc
            total_fw += nfw
            total_rebar += c_steel

        # 3. Beams
        if lvl.beams:
            bm_m3 = 0.0
            bm_fw = 0.0
            for bm in lvl.beams:
                blen_m = math.hypot(bm.end_mm[0] - bm.start_mm[0], bm.end_mm[1] - bm.start_mm[1]) / 1000.0
                bw_m = bm.width_mm / 1000.0
                bd_m = bm.depth_mm / 1000.0
                bm_m3 += blen_m * bw_m * bd_m
                bm_fw += blen_m * (bw_m + 2.0 * bd_m)
            nb = add_line("rcc_m25_superstructure", "2. Concrete (RCC/PCC)", lvl.name, f"{len(lvl.beams)} RCC Beams", bm_m3, 0.0, "IS 1200 Pt 2")
            nbfw = add_line("formwork_shuttering", "3. Formwork (Shuttering)", lvl.name, "Beam Soffit & Sides", bm_fw, 0.0, "IS 1200 Pt 5")
            b_steel = nb * rebar_norms["beam"]
            rebar_rows.append(RebarScheduleRow(lvl.name, "beam", len(lvl.beams), nb, rebar_norms["beam"], b_steel))
            total_conc += nb
            total_fw += nbfw
            total_rebar += b_steel

        # 4. Slabs (polygon.area already deducts holes!)
        for sl in lvl.slabs:
            gross_ext_m2 = Polygon_ext_area_m2 = sl.polygon.exterior.length and (
                abs(
                    sum(
                        x0 * y1 - x1 * y0
                        for (x0, y0), (x1, y1) in zip(sl.polygon.exterior.coords, list(sl.polygon.exterior.coords)[1:])
                    )
                )
                * 0.5
                / 1e6
            )
            hole_m2 = max(0.0, gross_ext_m2 - sl.area_m2)
            th_m = sl.thickness_mm / 1000.0
            ns = add_line(
                "rcc_m25_superstructure",
                "2. Concrete (RCC/PCC)",
                lvl.name,
                f"Slab {sl.name}",
                gross_ext_m2 * th_m,
                hole_m2 * th_m,
                "IS 1200 Pt 2 (voids > 0.10 m2 deducted)",
            )
            nsfw = add_line(
                "formwork_shuttering",
                "3. Formwork (Shuttering)",
                lvl.name,
                f"Slab Soffit {sl.name}",
                gross_ext_m2,
                hole_m2,
                "IS 1200 Pt 5 (net soffit area)",
            )
            s_steel = ns * rebar_norms["slab"]
            rebar_rows.append(RebarScheduleRow(lvl.name, "slab", 1, ns, rebar_norms["slab"], s_steel))
            total_conc += ns
            total_fw += nsfw
            total_rebar += s_steel

        # 5. Stairs (waist slab 150 mm + step triangles)
        for st in lvl.stairs:
            w_m = st.width_mm / 1000.0
            run_m = st.run_mm / 1000.0
            rise_m = st.rise_mm / 1000.0
            slope_len_m = math.hypot(run_m, rise_m)
            waist_m3 = slope_len_m * w_m * 0.15
            steps_m3 = 0.5 * (st.riser_mm / 1000.0) * (st.tread_mm / 1000.0) * w_m * st.steps
            st_m3 = waist_m3 + steps_m3
            st_fw = slope_len_m * w_m + st.steps * (st.riser_mm / 1000.0) * w_m
            nst = add_line("rcc_m25_superstructure", "2. Concrete (RCC/PCC)", lvl.name, f"Stair {st.name}", st_m3, 0.0, "IS 1200 Pt 2 (waist + steps)")
            nstfw = add_line("formwork_shuttering", "3. Formwork (Shuttering)", lvl.name, f"Stair Soffit & Risers {st.name}", st_fw, 0.0, "IS 1200 Pt 5")
            st_steel = nst * rebar_norms["stair"]
            rebar_rows.append(RebarScheduleRow(lvl.name, "stair", 1, nst, rebar_norms["stair"], st_steel))
            total_conc += nst
            total_fw += nstfw
            total_rebar += st_steel

        # 6. Roofs
        for rf in lvl.roofs:
            rf_m3 = rf.area_m2 * (rf.thickness_mm / 1000.0)
            nrf = add_line("rcc_m25_superstructure", "2. Concrete (RCC/PCC)", lvl.name, f"Roof {rf.name}", rf_m3, 0.0, "IS 1200 Pt 2")
            nrffw = add_line("formwork_shuttering", "3. Formwork (Shuttering)", lvl.name, f"Roof Soffit {rf.name}", rf.area_m2, 0.0, "IS 1200 Pt 5")
            rf_steel = nrf * rebar_norms["roof"]
            rebar_rows.append(RebarScheduleRow(lvl.name, "roof", 1, nrf, rebar_norms["roof"], rf_steel))
            total_conc += nrf
            total_fw += nrffw
            total_rebar += rf_steel

        # 7. Masonry (IS 1200 Part 3), RCC Lintels, Plastering (IS 1200 Part 12), and Doors/Windows
        if lvl.walls:
            xs_w = [c for w in lvl.walls for c in (w.start_mm[0], w.end_mm[0])]
            ys_w = [c for w in lvl.walls for c in (w.start_mm[1], w.end_mm[1])]
            minx, maxx, miny, maxy = min(xs_w), max(xs_w), min(ys_w), max(ys_w)

            lintel_m3_lvl = 0.0
            lintel_fw_lvl = 0.0
            int_plaster_gross = 0.0
            int_plaster_ded = 0.0
            ext_plaster_gross = 0.0
            ext_plaster_ded = 0.0
            door_area_m2 = 0.0
            door_cnt = 0
            win_area_m2 = 0.0
            win_cnt = 0

            for w in lvl.walls:
                Lm = w.length_mm / 1000.0
                Hm = w.height_mm / 1000.0
                Tm = w.thickness_mm / 1000.0
                wall_face_m2 = Lm * Hm
                gross_vol = wall_face_m2 * Tm

                sx, sy = w.start_mm
                ex, ey = w.end_mm
                is_ext = (
                    (abs(sx - minx) < 250 and abs(ex - minx) < 250)
                    or (abs(sx - maxx) < 250 and abs(ex - maxx) < 250)
                    or (abs(sy - miny) < 250 and abs(ey - miny) < 250)
                    or (abs(sy - maxy) < 250 and abs(ey - maxy) < 250)
                )

                # IS 1200 Part 3 opening & lintel deductions
                mas_ded_m3 = 0.0
                skipped_small = 0
                for op in w.openings:
                    op_area_m2 = (op.width_mm / 1000.0) * (op.height_mm / 1000.0)
                    if op.kind == "door":
                        door_area_m2 += op_area_m2
                        door_cnt += 1
                    else:
                        win_area_m2 += op_area_m2
                        win_cnt += 1

                    # IS 1200 Pt 3 Cl. 4.2: No deduction for openings up to 0.10 m2!
                    if op_area_m2 <= 0.10 + 1e-9:
                        skipped_small += 1
                    else:
                        mas_ded_m3 += op_area_m2 * Tm

                    # RCC Lintel over opening (width + 2*150mm bearing, 150mm depth) if clear room above opening
                    if (op.sill_mm + op.height_mm + 150.0) <= w.height_mm + 1.0:
                        lin_len_m = min(Lm, (op.width_mm + 300.0) / 1000.0)
                        lin_vol = lin_len_m * Tm * 0.15
                        lintel_m3_lvl += lin_vol
                        lintel_fw_lvl += lin_len_m * (Tm + 2.0 * 0.15)
                        mas_ded_m3 += lin_vol

                    # IS 1200 Part 12 Plastering opening deduction tiers:
                    #   <= 0.50 m2: no deduction
                    #   0.50 .. 3.00 m2: deduct ONE face only (internal face)
                    #   > 3.00 m2: deduct BOTH faces and add jambs/soffit/sill
                    if op_area_m2 <= 0.50:
                        pass
                    elif op_area_m2 <= 3.00:
                        int_plaster_ded += op_area_m2
                    else:
                        jamb_m2 = (2.0 * (op.height_mm / 1000.0) + (1.0 if op.kind == "door" else 2.0) * (op.width_mm / 1000.0)) * Tm
                        int_plaster_ded += max(0.0, op_area_m2 - jamb_m2 * 0.5)
                        if is_ext:
                            ext_plaster_ded += max(0.0, op_area_m2 - jamb_m2 * 0.5)
                        else:
                            int_plaster_ded += max(0.0, op_area_m2 - jamb_m2 * 0.5)

                if is_ext:
                    ext_plaster_gross += wall_face_m2
                    int_plaster_gross += wall_face_m2
                else:
                    int_plaster_gross += 2.0 * wall_face_m2

                mat_str = (w.material or "").lower()
                item_k = "masonry_aac" if "aac" in mat_str else "masonry_brick"
                rate_ov = None
                if w.material and w.material in proj_mat_rates and proj_mat_rates[w.material][1] == "m3":
                    rate_ov = proj_mat_rates[w.material][0]
                note_s = "IS 1200 Pt 3 (openings >0.10m2 & lintels deducted"
                if skipped_small:
                    note_s += f"; {skipped_small} opening(s) <=0.10m2 not deducted"
                note_s += ")"
                total_mas += add_line(
                    item_k,
                    "5. Masonry (Brick/AAC)",
                    lvl.name,
                    f"Wall {w.name}",
                    gross_vol,
                    min(gross_vol, mas_ded_m3),
                    note_s,
                    rate_override=rate_ov,
                )

            # Wall join overlap deduction on this level from base_qrep
            for ql in base_qrep.lines:
                if ql.level == lvl.name and ql.category == "wall_join_adjustment" and ql.net_qty < -1e-6:
                    ov_m3 = abs(ql.net_qty)
                    # Record as a credit adjustment or note; apply against level masonry total cleanly
                    total_mas = max(0.0, total_mas - ov_m3)

            if lintel_m3_lvl > 1e-6:
                nl = add_line("rcc_m25_superstructure", "2. Concrete (RCC/PCC)", lvl.name, "RCC Opening Lintels (150mm deep)", lintel_m3_lvl, 0.0, "IS 1200 Pt 2 (150mm bearing each side)")
                nlfw = add_line("formwork_shuttering", "3. Formwork (Shuttering)", lvl.name, "Lintel Shuttering", lintel_fw_lvl, 0.0, "IS 1200 Pt 5")
                l_steel = nl * rebar_norms["lintel"]
                rebar_rows.append(RebarScheduleRow(lvl.name, "lintel", door_cnt + win_cnt, nl, rebar_norms["lintel"], l_steel))
                total_conc += nl
                total_fw += nlfw
                total_rebar += l_steel

            if int_plaster_gross > 1e-6:
                total_plast += add_line(
                    "plaster_internal_12mm",
                    "6. Plastering & Finishes",
                    lvl.name,
                    "Internal 12mm Plaster",
                    int_plaster_gross,
                    min(int_plaster_gross, int_plaster_ded),
                    "IS 1200 Pt 12 (<=0.5m2 nil, 0.5-3m2 1-face, >3m2 2-face - jambs)",
                )
            if ext_plaster_gross > 1e-6:
                total_plast += add_line(
                    "plaster_external_18mm",
                    "6. Plastering & Finishes",
                    lvl.name,
                    "External 18mm Plaster",
                    ext_plaster_gross,
                    min(ext_plaster_gross, ext_plaster_ded),
                    "IS 1200 Pt 12 external two-coat",
                )
            if door_area_m2 > 1e-6:
                add_line("door_flush_frame", "7. Doors & Windows", lvl.name, f"{door_cnt} Door(s)", door_area_m2, 0.0, "IS 1200 Pt 8")
            if win_area_m2 > 1e-6:
                add_line("window_upvc_glazed", "7. Doors & Windows", lvl.name, f"{win_cnt} Window(s)", win_area_m2, 0.0, "IS 1200 Pt 8/9")

        # 8. Room Floor Finishes
        for r in lvl.rooms:
            fin = (r.finish or "").lower()
            use_l = (r.use or "").lower()
            item_k = (
                "flooring_antiskid"
                if ("skid" in fin or "vdf" in fin or use_l in ("bathroom", "toilet", "balcony", "garage", "utility"))
                else "flooring_vitrified"
            )
            rate_ov = None
            if r.finish and r.finish in proj_mat_rates and proj_mat_rates[r.finish][1] == "m2":
                rate_ov = proj_mat_rates[r.finish][0]
            add_line(item_k, "6. Plastering & Finishes", lvl.name, f"Flooring {r.name}", r.area_m2, 0.0, "IS 1200 Pt 11", rate_override=rate_ov)

    # Consolidated Rebar BOQ line per level (so Rebar appears in financial Abstract & Detailed Takeoff!)
    rebar_by_lvl: dict[str, float] = {}
    for rr in rebar_rows:
        rebar_by_lvl[rr.level] = rebar_by_lvl.get(rr.level, 0.0) + rr.steel_kg
    for lname, skg in rebar_by_lvl.items():
        add_line("tmt_fe500d_rebar", "4. Reinforcement Steel (TMT)", lname, "TMT Fe-500D Bars", skg, 0.0, "IS 456 / IS 13920 member norms")

    trade_totals: dict[str, float] = {}
    for ln in lines:
        trade_totals[ln.trade] = trade_totals.get(ln.trade, 0.0) + ln.amount_inr

    subtotal = sum(ln.amount_inr for ln in lines)
    gst = subtotal * 0.18
    cont = (subtotal + gst) * 0.05
    grand = subtotal + gst + cont

    return IS1200Report(
        project_name=pgeom.project_name,
        project_label=pgeom.project_label,
        standard=rdata["standard"],
        lines=lines,
        rebar_schedule=rebar_rows,
        trade_totals_inr=dict(sorted(trade_totals.items())),
        scenarios=scen_rep.get("scenarios", []),
        subtotal_inr=subtotal,
        gst_18pct_inr=gst,
        contingency_5pct_inr=cont,
        grand_total_inr=grand,
        total_concrete_m3=total_conc,
        total_formwork_m2=total_fw,
        total_rebar_kg=total_rebar,
        total_masonry_m3=total_mas,
        total_plaster_m2=total_plast,
    )
