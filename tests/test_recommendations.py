"""Tests verifying all recommended improvements: columns/beams IFC+SVG, join rate scoping, diamond imports, solver connectivity, live studio server, and zero warnings on imphal_residence."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from archlang.cost import compute_quantities
from archlang.diagnostics import DiagnosticBag
from archlang.export_ifc import export_project_ifc
from archlang.export_svg import export_level_svg
from archlang.geom2d import build_geometry
from archlang.library import ComponentLibrary, validate_library_and_clearances
from archlang.parser import parse_source
from archlang.sema import SemanticAnalyzer
from archlang.spatial import solve_layout
from archlang.studio_server import create_studio_server
from tests.test_validators import validate_ifc4

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


class TestRecommendations(unittest.TestCase):
    def test_imphal_residence_has_zero_clearance_warnings(self) -> None:
        src = (EXAMPLES / "imphal_residence.arch").read_text(encoding="utf-8")
        diags = DiagnosticBag()
        doc = parse_source(src, "imphal_residence.arch", diags)
        model = SemanticAnalyzer(doc, diags).analyze()
        pgeoms = build_geometry(model, diags)
        lib = ComponentLibrary.load()
        findings = validate_library_and_clearances(pgeoms[0], lib, diags)
        self.assertFalse(any(f["status"] in ("WALL_CLASH", "DOOR_SWING_CLASH", "CLEARANCE_CLASH") for f in findings))
        self.assertFalse(any(d.code == "W3201" for d in diags.items))

    def test_columns_and_beams_export_to_ifc_and_svg(self) -> None:
        src = """@version 0.3;
        project struct_test {
          units: mm;
          level ground {
            elevation: 0mm; height: 3000mm;
            column C1 { origin: (0mm, 0mm); size: (300mm, 300mm); height: 3000mm; }
            beam B1 { start: (0mm, 0mm); end: (4000mm, 0mm); width: 230mm; depth: 450mm; }
            wall W1 { start: (0mm, 0mm); end: (4000mm, 0mm); thickness: 230mm; height: 3000mm; }
          }
        }
        """
        diags = DiagnosticBag()
        doc = parse_source(src, "struct.arch", diags)
        model = SemanticAnalyzer(doc, diags).analyze()
        pgeoms = build_geometry(model, diags)
        self.assertFalse(diags.has_errors(), diags.to_list())
        ifc = export_project_ifc(pgeoms[0])
        self.assertIn("IFCCOLUMN(", ifc)
        self.assertIn("IFCBEAM(", ifc)
        self.assertEqual(validate_ifc4(ifc), [])
        svg = export_level_svg(pgeoms[0], pgeoms[0].levels[0])
        self.assertIn("stroke-dasharray", svg)

    def test_cost_join_ignores_unrelated_unpriced_wall(self) -> None:
        src = """@version 0.3;
        project scoped_join {
          units: mm;
          material brick { name: "brick"; unit_rate: 1000 INR; rate_unit: m3; }
          level ground {
            elevation: 0mm; height: 3000mm;
            wall W1 { start: (0mm, 0mm); end: (4000mm, 0mm); thickness: 200mm; height: 3000mm; material: "brick"; }
            wall W2 { start: (0mm, 0mm); end: (0mm, 4000mm); thickness: 200mm; height: 3000mm; material: "brick"; }
            wall W_iso { start: (10000mm, 0mm); end: (12000mm, 0mm); thickness: 200mm; height: 3000mm; }
          }
        }
        """
        diags = DiagnosticBag()
        doc = parse_source(src, "scoped.arch", diags)
        model = SemanticAnalyzer(doc, diags).analyze()
        pgeoms = build_geometry(model, diags)
        qrep = compute_quantities(model, pgeoms[0], diags)
        join_lines = [ln for ln in qrep.lines if ln.category == "wall_join_adjustment"]
        self.assertEqual(len(join_lines), 1)
        self.assertEqual(join_lines[0].rate_status, "KNOWN")
        self.assertAlmostEqual(float(join_lines[0].total_inr), -30.0, places=2)

    def test_diamond_imports_succeed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "base.arch").write_text("@version 0.3;\nlet BASE_H = 3000mm;\n", encoding="utf-8")
            (t / "a.arch").write_text('@version 0.3;\nimport "base.arch" as b;\nlet A_H = 3000mm;\n', encoding="utf-8")
            (t / "b.arch").write_text('@version 0.3;\nimport "base.arch" as b;\nlet B_H = 3000mm;\n', encoding="utf-8")
            main_src = '@version 0.3;\nimport "a.arch" as a;\nimport "b.arch" as b;\nproject p { units: mm; level g { elevation: 0mm; height: a_A_H; } }\n'
            mf = t / "main.arch"
            mf.write_text(main_src, encoding="utf-8")
            diags = DiagnosticBag()
            doc = parse_source(main_src, str(mf), diags)
            SemanticAnalyzer(doc, diags).analyze()
            self.assertFalse(diags.has_errors(), diags.to_list())

    def test_solver_reports_connectivity(self) -> None:
        src = (EXAMPLES / "compact_home_v02.arch").read_text(encoding="utf-8")
        diags = DiagnosticBag()
        model = SemanticAnalyzer(parse_source(src, "c.arch", diags), diags).analyze()
        res = solve_layout(model, DiagnosticBag(), seed_override=42, timeout_ms_override=2000)
        self.assertIn(res.status, ("OPTIMAL", "FEASIBLE"))
        self.assertTrue(res.is_connected)
        self.assertIn("is_connected", res.to_dict())

    def test_live_studio_server_patch_apply_and_undo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            arch_file = Path(tmp) / "minimal_wall.arch"
            arch_file.write_text((EXAMPLES / "minimal_wall.arch").read_text(encoding="utf-8"), encoding="utf-8")
            srv = create_studio_server(arch_file, host="127.0.0.1", port=0)
            port = srv.server_address[1]
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/model") as r:
                    m0 = json.loads(r.read().decode("utf-8"))
                rev0 = m0["revision_id"]

                patch = {
                    "schema": "archpatch/0.1",
                    "base_revision": rev0,
                    "ops": [{"op": "set", "target": "ground.W01.D01", "key": "width", "value": {"number": 1000, "unit": "mm"}}],
                }
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/patch/apply",
                    data=json.dumps(patch).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req) as r:
                    applied = json.loads(r.read().decode("utf-8"))
                self.assertTrue(applied["ok"])
                self.assertNotEqual(applied["model"]["revision_id"], rev0)
                self.assertIn("width: 1000mm;", arch_file.read_text(encoding="utf-8"))

                undo_req = urllib.request.Request(f"http://127.0.0.1:{port}/api/undo", data=b"{}", method="POST")
                with urllib.request.urlopen(undo_req) as r:
                    undone = json.loads(r.read().decode("utf-8"))
                self.assertTrue(undone["ok"])
                self.assertEqual(undone["model"]["revision_id"], rev0)
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
