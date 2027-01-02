"""Pure-Python OpenXML (`.xlsx`) Multi-Tab BOQ Workbook Exporter (`arch boq-xlsx`).

Generates a zero-dependency, standards-compliant ECMA-376 SpreadsheetML `.xlsx`
workbook with 4 tabs, styled headers, number formatting, and live Excel formulas:
  1. `Abstract Summary`        — Trade-wise abstract + `=SUM(...)`, GST (18%), Contingency (5%)
  2. `IS-1200 Detailed BOQ`    — Every line item with `=MAX(0,H{r}-I{r})` net qty & `=ROUND(J{r}*K{r},2)` amount
  3. `Rebar & Formwork`        — IS 456 / IS 13920 member-wise steel schedule (`=ROUND(D{r}*E{r},2)`)
  4. `Masonry Scenarios`       — CPWD Red Brick vs AAC Block vs Fly-Ash Brick comparison
"""

from __future__ import annotations

import io
import zipfile
from typing import Any
from xml.sax.saxutils import escape

from .cost_is1200 import IS1200Report


def _col_letter(col_idx_1based: int) -> str:
    res = ""
    n = col_idx_1based
    while n > 0:
        n, rem = divmod(n - 1, 26)
        res = chr(65 + rem) + res
    return res


class _XlsxSheet:
    def __init__(self, title: str, col_widths: list[float]) -> None:
        self.title = title
        self.col_widths = col_widths
        self.rows: list[list[dict[str, Any]]] = []

    def add_row(self, cells: list[Any], *, style: int = 0) -> int:
        row_cells: list[dict[str, Any]] = []
        for c in cells:
            if isinstance(c, dict) and "formula" in c:
                row_cells.append({
                    "kind": "formula",
                    "formula": c["formula"],
                    "cached": c.get("value", 0.0),
                    "style": c.get("style", style),
                })
            elif isinstance(c, (int, float)) and not isinstance(c, bool):
                row_cells.append({"kind": "num", "value": c, "style": style})
            else:
                row_cells.append({"kind": "str", "value": "" if c is None else str(c), "style": style})
        self.rows.append(row_cells)
        return len(self.rows)

    def to_xml(self) -> bytes:
        out: list[str] = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
            "  <cols>",
        ]
        for idx, w in enumerate(self.col_widths, start=1):
            out.append(f'    <col min="{idx}" max="{idx}" width="{w:.1f}" customWidth="1"/>')
        out.append("  </cols>")
        out.append("  <sheetData>")

        for r_idx, row in enumerate(self.rows, start=1):
            out.append(f'    <row r="{r_idx}">')
            for c_idx, cell in enumerate(row, start=1):
                ref = f"{_col_letter(c_idx)}{r_idx}"
                st = cell["style"]
                s_attr = f' s="{st}"' if st else ""
                if cell["kind"] == "formula":
                    f_txt = escape(str(cell["formula"]).lstrip("="))
                    val = cell["cached"]
                    out.append(f'      <c r="{ref}"{s_attr}><f>{f_txt}</f><v>{val:.4f}</v></c>')
                elif cell["kind"] == "num":
                    out.append(f'      <c r="{ref}"{s_attr}><v>{cell["value"]}</v></c>')
                else:
                    txt = escape(cell["value"])
                    out.append(f'      <c r="{ref}" t="inlineStr"{s_attr}><is><t>{txt}</t></is></c>')
            out.append("    </row>")

        out.extend(["  </sheetData>", "</worksheet>"])
        return ("\n".join(out)).encode("utf-8")


def _styles_xml() -> bytes:
    # Styles: 0=default, 1=title bold 13pt, 2=table header navy fill white bold, 3=currency/decimal #,##0.00, 4=total row bold #,##0.00
    return b"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <numFmts count="1">
    <numFmt numFmtId="164" formatCode="#,##0.00"/>
  </numFmts>
  <fonts count="4">
    <font><sz val="10"/><name val="Calibri"/></font>
    <font><b/><sz val="13"/><name val="Calibri"/></font>
    <font><b/><sz val="10"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>
    <font><b/><sz val="10"/><name val="Calibri"/></font>
  </fonts>
  <fills count="4">
    <fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FF1E293B"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFE2E8F0"/></patternFill></fill>
  </fills>
  <borders count="2">
    <border><left/><right/><top/><bottom/><diagonal/></border>
    <border>
      <left style="thin"><color rgb="FFCBD5E1"/></left>
      <right style="thin"><color rgb="FFCBD5E1"/></right>
      <top style="thin"><color rgb="FFCBD5E1"/></top>
      <bottom style="thin"><color rgb="FFCBD5E1"/></bottom>
      <diagonal/>
    </border>
  </borders>
  <cellStyleXfs count="1">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>
  </cellStyleXfs>
  <cellXfs count="5">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1"/>
    <xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>
    <xf numFmtId="0" fontId="2" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1"/>
    <xf numFmtId="164" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1"/>
    <xf numFmtId="164" fontId="3" fillId="3" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1"/>
  </cellXfs>
</styleSheet>"""


def export_boq_xlsx(rep: IS1200Report) -> bytes:
    """Serialize an `IS1200Report` into a 4-sheet OpenXML `.xlsx` binary with live formulas."""
    # Sheet 2 built first so we know exact row bounds for formulas
    sh_det = _XlsxSheet("IS-1200 Detailed BOQ", [7, 13, 26, 12, 24, 52, 8, 13, 13, 13, 14, 16, 36])
    sh_det.add_row([f"{rep.project_label} — Detailed IS-1200 / CPWD DSR Quantity Takeoff"], style=1)
    sh_det.add_row([f"Standard: {rep.standard} | Conceptual Estimate Only (INR)"])
    sh_det.add_row([])
    hdr_row = sh_det.add_row(
        ["S.No", "DSR Code", "Trade", "Level", "Element", "Description", "Unit", "Gross Qty", "Deduction", "Net Qty", "Rate (INR)", "Amount (INR)", "IS-1200 Rule Note"],
        style=2,
    )
    first_det_row = hdr_row + 1
    for ln in rep.lines:
        r = len(sh_det.rows) + 1
        sh_det.add_row([
            ln.sno,
            ln.dsr_code,
            ln.trade,
            ln.level,
            ln.element,
            ln.description,
            ln.unit,
            round(ln.gross_qty, 3),
            round(ln.deduction_qty, 3),
            {"formula": f"MAX(0,H{r}-I{r})", "value": ln.net_qty, "style": 3},
            round(ln.rate_inr, 2),
            {"formula": f"ROUND(J{r}*K{r},2)", "value": ln.amount_inr, "style": 3},
            ln.is1200_note,
        ])
    last_det_row = max(first_det_row, len(sh_det.rows))
    if not rep.lines:
        sh_det.add_row(["-", "-", "No items", "-", "-", "-", "-", 0, 0, 0, 0, 0, "-"])
        last_det_row = len(sh_det.rows)

    sub_r = sh_det.add_row(
        ["", "", "SUBTOTAL (Base Works)", "", "", "", "", "", "", "", "", {"formula": f"SUM(L{first_det_row}:L{last_det_row})", "value": rep.subtotal_inr, "style": 4}, ""],
        style=4,
    )
    gst_r = sh_det.add_row(
        ["", "", "ADD: GST @ 18%", "", "", "", "", "", "", "", "", {"formula": f"ROUND(L{sub_r}*0.18,2)", "value": rep.gst_18pct_inr, "style": 4}, ""],
        style=4,
    )
    cnt_r = sh_det.add_row(
        ["", "", "ADD: Contingency @ 5%", "", "", "", "", "", "", "", "", {"formula": f"ROUND((L{sub_r}+L{gst_r})*0.05,2)", "value": rep.contingency_5pct_inr, "style": 4}, ""],
        style=4,
    )
    sh_det.add_row(
        ["", "", "GRAND TOTAL (INR)", "", "", "", "", "", "", "", "", {"formula": f"SUM(L{sub_r}:L{cnt_r})", "value": rep.grand_total_inr, "style": 4}, ""],
        style=4,
    )

    # Sheet 1: Abstract Summary
    sh_abs = _XlsxSheet("Abstract Summary", [34, 18, 36])
    sh_abs.add_row([f"{rep.project_label} — Abstract of Cost (IS-1200 / CPWD DSR)"], style=1)
    sh_abs.add_row(["DISCLAIMER: Conceptual preliminary estimate only — obtain licensed QS & vendor quotes before tender."])
    sh_abs.add_row([])
    abs_hdr = sh_abs.add_row(["Trade / Discipline Head", "Amount (INR)", "Basis / Standard"], style=2)
    a_first = abs_hdr + 1
    for trade, amt in rep.trade_totals_inr.items():
        r = len(sh_abs.rows) + 1
        safe_t = trade.replace('"', '""')
        sh_abs.add_row([
            trade,
            {
                "formula": f'SUMIF(\'IS-1200 Detailed BOQ\'!C{first_det_row}:C{last_det_row},"{safe_t}",\'IS-1200 Detailed BOQ\'!L{first_det_row}:L{last_det_row})',
                "value": amt,
                "style": 3,
            },
            "IS 1200 / CPWD DSR Conceptual",
        ])
    if not rep.trade_totals_inr:
        sh_abs.add_row(["No Priced Trades", 0.0, "-"])
    a_last = len(sh_abs.rows)
    a_sub = sh_abs.add_row(["Base Construction Subtotal", {"formula": f"SUM(B{a_first}:B{a_last})", "value": rep.subtotal_inr, "style": 4}, "Excl. taxes"], style=4)
    a_gst = sh_abs.add_row(["GST (18%)", {"formula": f"ROUND(B{a_sub}*0.18,2)", "value": rep.gst_18pct_inr, "style": 4}, "Statutory GST"], style=4)
    a_cnt = sh_abs.add_row(["Contingencies & Sundries (5%)", {"formula": f"ROUND((B{a_sub}+B{a_gst})*0.05,2)", "value": rep.contingency_5pct_inr, "style": 4}, "Unforeseen items"], style=4)
    sh_abs.add_row(["GRAND TOTAL (INR)", {"formula": f"SUM(B{a_sub}:B{a_cnt})", "value": rep.grand_total_inr, "style": 4}, "Conceptual Total"], style=4)
    sh_abs.add_row([])
    sh_abs.add_row(["Key Physical Quantities", "Quantity", "Unit"], style=2)
    sh_abs.add_row(["Total Structural Concrete (RCC)", round(rep.total_concrete_m3, 3), "m3"])
    sh_abs.add_row(["Total Shuttering / Formwork", round(rep.total_formwork_m2, 2), "m2"])
    sh_abs.add_row(["Total TMT Fe-500D Reinforcement", round(rep.total_rebar_kg, 1), "kg"])
    sh_abs.add_row(["Total Masonry (Net IS-1200)", round(rep.total_masonry_m3, 3), "m3"])
    sh_abs.add_row(["Total Internal + External Plaster", round(rep.total_plaster_m2, 2), "m2"])

    # Sheet 3: Rebar & Formwork Schedule
    sh_reb = _XlsxSheet("Rebar & Formwork", [14, 16, 14, 16, 18, 18])
    sh_reb.add_row([f"{rep.project_label} — Preliminary Reinforcement Schedule (IS 456 / IS 13920)"], style=1)
    sh_reb.add_row([])
    r_hdr = sh_reb.add_row(["Level", "Member Type", "Count", "Concrete (m3)", "Norm (kg/m3)", "TMT Steel (kg)"], style=2)
    r_first = r_hdr + 1
    for rr in rep.rebar_schedule:
        r = len(sh_reb.rows) + 1
        sh_reb.add_row([
            rr.level,
            rr.member_type,
            rr.member_count,
            round(rr.concrete_m3, 3),
            round(rr.ratio_kg_m3, 1),
            {"formula": f"ROUND(D{r}*E{r},2)", "value": rr.steel_kg, "style": 3},
        ])
    if not rep.rebar_schedule:
        sh_reb.add_row(["-", "-", 0, 0.0, 0.0, 0.0])
    r_last = len(sh_reb.rows)
    sh_reb.add_row(
        ["TOTAL", "", "", {"formula": f"SUM(D{r_first}:D{r_last})", "value": rep.total_concrete_m3, "style": 4}, "", {"formula": f"SUM(F{r_first}:F{r_last})", "value": rep.total_rebar_kg, "style": 4}],
        style=4,
    )

    # Sheet 4: Masonry Scenarios
    sh_scn = _XlsxSheet("Masonry Scenarios", [26, 36, 16, 16, 16, 18])
    sh_scn.add_row(["IS-1200 / CPWD Wall-Material Cost Scenario Comparison"], style=1)
    sh_scn.add_row([])
    sh_scn.add_row(["Scenario ID", "Wall Material", "Net Wall (m3)", "Base + Labour (INR)", "GST (INR)", "Total incl. Contingency (INR)"], style=2)
    for sc in rep.scenarios:
        sh_scn.add_row([
            sc.get("id", ""),
            sc.get("label", ""),
            sc.get("net_wall_m3", 0.0),
            round(float(sc.get("base_material_inr", 0.0)) + float(sc.get("wastage_inr", 0.0)) + float(sc.get("labour_inr", 0.0)), 2),
            sc.get("gst_inr", 0.0),
            sc.get("grand_total_inr", 0.0),
        ])

    sheets = [sh_abs, sh_det, sh_reb, sh_scn]

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        overrides = "\n".join(
            f'  <Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        zf.writestr(
            "[Content_Types].xml",
            f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
{overrides}
</Types>""",
        )
        zf.writestr(
            "_rels/.rels",
            """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>""",
        )
        sheet_tags = "\n".join(
            f'    <sheet name="{escape(sh.title)}" sheetId="{i}" r:id="rId{i}"/>'
            for i, sh in enumerate(sheets, start=1)
        )
        zf.writestr(
            "xl/workbook.xml",
            f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets>
{sheet_tags}
  </sheets>
</workbook>""",
        )
        wb_rels = "\n".join(
            f'  <Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        wb_rels += f'\n  <Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
{wb_rels}
</Relationships>""",
        )
        zf.writestr("xl/styles.xml", _styles_xml())
        for i, sh in enumerate(sheets, start=1):
            zf.writestr(f"xl/worksheets/sheet{i}.xml", sh.to_xml())

    return buf.getvalue()
