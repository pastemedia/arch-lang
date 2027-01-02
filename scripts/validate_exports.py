"""CI export validation script compiling all bundled examples and verifying SVG, PDF, DXF, GLB, and IFC4 outputs."""

from __future__ import annotations

import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from archlang.diagnostics import DiagnosticBag
from archlang.export_dxf import export_level_dxf
from archlang.export_glb import export_project_glb
from archlang.export_ifc import export_project_ifc
from archlang.export_pdf import export_level_pdf
from archlang.export_section import export_section_svg
from archlang.export_svg import export_level_svg
from archlang.geom2d import build_geometry
from archlang.parser import parse_source
from archlang.sema import SemanticAnalyzer

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tests.test_validators import validate_glb, validate_ifc4  # noqa: E402


def main() -> int:
    examples = [
        "minimal_wall.arch",
        "imphal_residence.arch",
        "two_storey_villa.arch",
        "indian_3bhk_courtyard.arch",
    ]
    failures: list[str] = []
    for name in examples:
        path = ROOT / "examples" / name
        diags = DiagnosticBag()
        doc = parse_source(path.read_text(encoding="utf-8"), name, diags)
        model = SemanticAnalyzer(doc, diags).analyze()
        pgeoms = build_geometry(model, diags)
        if diags.has_errors() or not pgeoms:
            failures.append(f"{name}: compile failed: {diags.to_list()}")
            continue
        pg = pgeoms[0]
        glb_errs = validate_glb(export_project_glb(pg))
        if glb_errs:
            failures.append(f"{name}: GLB invalid: {glb_errs}")
        ifc_errs = validate_ifc4(export_project_ifc(pg))
        if ifc_errs:
            failures.append(f"{name}: IFC4 invalid: {ifc_errs}")
        for lvl in pg.levels:
            ET.fromstring(export_level_svg(pg, lvl))
            pdf = export_level_pdf(pg, lvl)
            if not pdf.startswith(b"%PDF-1.4") or not pdf.strip().endswith(b"%%EOF"):
                failures.append(f"{name}/{lvl.name}: invalid PDF envelope")
            dxf = export_level_dxf(pg, lvl)
            if not dxf.strip().endswith("EOF"):
                failures.append(f"{name}/{lvl.name}: invalid DXF footer")
        ET.fromstring(export_section_svg(pg, axis="y"))

    if failures:
        for f in failures:
            print("FAIL:", f, file=sys.stderr)
        return 1
    print(f"OK: validated GLB, IFC4, SVG, PDF, DXF, and section outputs for {len(examples)} examples.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
