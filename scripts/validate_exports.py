"""CI export validation script compiling all bundled examples and verifying SVG, PDF, A3 Sheets, DXF, GLB, IFC4/IFC4.3, and IS-1200 XLSX outputs."""

from __future__ import annotations

import io
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from archlang.cost_is1200 import compute_is1200_boq
from archlang.diagnostics import DiagnosticBag
from archlang.export_dxf import export_level_dxf
from archlang.export_glb import export_project_glb
from archlang.export_ifc import export_project_ifc
from archlang.export_pdf import export_level_pdf
from archlang.export_section import export_section_svg
from archlang.export_sheets import export_drawing_set_pdf
from archlang.export_svg import export_level_svg
from archlang.export_xlsx import export_boq_xlsx
from archlang.geom2d import build_geometry
from archlang.parser import parse_source
from archlang.sema import SemanticAnalyzer
from archlang.validate_ifc import validate_ifc_step

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tests.test_validators import validate_glb, validate_ifc4  # noqa: E402


def main() -> int:
    examples = [
        "minimal_wall.arch",
        "imphal_residence.arch",
        "two_storey_villa.arch",
        "indian_3bhk_courtyard.arch",
        "g3_residential_tower.arch",
        "g3_parametric_tower.arch",
    ]
    failures: list[str] = []
    for name in examples:
        path = ROOT / "examples" / name
        diags = DiagnosticBag()
        doc = parse_source(path.read_text(encoding="utf-8"), str(path), diags)
        model = SemanticAnalyzer(doc, diags).analyze()
        pgeoms = build_geometry(model, diags)
        if diags.has_errors() or not pgeoms:
            failures.append(f"{name}: compile failed: {diags.to_list()}")
            continue
        pg = pgeoms[0]
        glb_errs = validate_glb(export_project_glb(pg))
        if glb_errs:
            failures.append(f"{name}: GLB invalid: {glb_errs}")
        for schema in ("IFC4", "IFC4X3_ADD2"):
            ifc_txt = export_project_ifc(pg, model=model, schema=schema)
            if schema == "IFC4":
                ifc_errs = validate_ifc4(ifc_txt)
                if ifc_errs:
                    failures.append(f"{name}: IFC4 invalid: {ifc_errs}")
            vrep = validate_ifc_step(ifc_txt)
            if not vrep["ok"]:
                failures.append(f"{name}: {schema} EXPRESS validation failed: {vrep['errors']}")
        for lvl in pg.levels:
            ET.fromstring(export_level_svg(pg, lvl))
            pdf = export_level_pdf(pg, lvl)
            if not pdf.startswith(b"%PDF-1.4") or not pdf.strip().endswith(b"%%EOF"):
                failures.append(f"{name}/{lvl.name}: invalid PDF envelope")
            dxf = export_level_dxf(pg, lvl)
            if not dxf.strip().endswith("EOF"):
                failures.append(f"{name}/{lvl.name}: invalid DXF footer")
        ET.fromstring(export_section_svg(pg, axis="y"))

        sheets_pdf = export_drawing_set_pdf(pg, scale_denom=100.0, paper="A3", include_views=True)
        if b"A-ELV" not in sheets_pdf or b"A-SEC" not in sheets_pdf:
            failures.append(f"{name}: missing A-ELV or A-SEC in drawing set")

        boq = compute_is1200_boq(model, pg, diags)
        xlsx = export_boq_xlsx(boq)
        with zipfile.ZipFile(io.BytesIO(xlsx)) as zf:
            if "xl/workbook.xml" not in zf.namelist():
                failures.append(f"{name}: invalid XLSX workbook structure")

    if failures:
        for f in failures:
            print("FAIL:", f, file=sys.stderr)
        return 1
    print(f"OK: validated GLB, IFC4, IFC4X3_ADD2, SVG, PDF, A3 Sheets, DXF, Section, and IS-1200 XLSX outputs for {len(examples)} examples.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
