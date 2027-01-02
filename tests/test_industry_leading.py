"""Tests covering Priority 1, 2, and 3 industry-leading features."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from archlang.cost import compute_quantities
from archlang.cost_scenarios import compare_cost_scenarios
from archlang.diagnostics import DiagnosticBag
from archlang.export_ifc import export_project_ifc
from archlang.export_pdf import export_level_pdf
from archlang.export_svg import export_level_svg
from archlang.geom2d import build_geometry
from archlang.mcp_server import handle_rpc_request
from archlang.parser import parse_source
from archlang.rules import evaluate_rule_pack
from archlang.sema import SemanticAnalyzer
from archlang.spatial import solve_layout_alternatives
from tests.test_validators import validate_ifc4

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"


class TestIndustryLeadingFeatures(unittest.TestCase):
    def _compile_file(self, name: str):
        src = (EXAMPLES / name).read_text(encoding="utf-8")
        diags = DiagnosticBag()
        doc = parse_source(src, name, diags)
        model = SemanticAnalyzer(doc, diags).analyze()
        pgeoms = build_geometry(model, diags)
        return src, model, pgeoms[0], diags

    def test_3bhk_courtyard_slab_holes_roof_stair_and_ifc4(self) -> None:
        _, _, pg, diags = self._compile_file("indian_3bhk_courtyard.arch")
        self.assertFalse(diags.has_errors(), diags.to_list())
        self.assertFalse(any(d.code == "W3301" for d in diags.items))
        lvl = pg.levels[0]
        # Slab = 12*10 - 4*4 courtyard hole = 104 m2
        self.assertAlmostEqual(lvl.slabs[0].area_m2, 104.0, places=4)
        # Roof = (12+1.2)*(10+1.2) = 147.84 m2 with 600mm overhang
        self.assertAlmostEqual(lvl.roofs[0].area_m2, 147.84, places=2)

        ifc = export_project_ifc(pg)
        self.assertIn("IFCROOF(", ifc)
        self.assertIn("IFCSTAIR(", ifc)
        self.assertIn("IFCMATERIAL(", ifc)
        self.assertIn("Qto_WallBaseQuantities", ifc)
        self.assertEqual(validate_ifc4(ifc), [])

        svg = export_level_svg(pg, lvl)
        self.assertIn("13200 mm", svg)
        self.assertIn('stroke-dasharray="2.5,1.5"', svg)
        self.assertIn("Schedule: 1D, 1W", svg)

        from archlang.export_glb import export_project_glb
        import struct

        glb = export_project_glb(pg)
        json_len, _ = struct.unpack_from("<II", glb, 12)
        gltf = json.loads(glb[20 : 20 + json_len].decode("utf-8"))
        kinds = {n.get("extras", {}).get("kind") for n in gltf.get("nodes", [])}
        for k in ("wall", "room", "column", "beam", "roof", "stair"):
            self.assertIn(k, kinds, f"Missing GLB node kind: {k}")

    def test_steep_stair_emits_nbc_comfort_warning(self) -> None:
        src = """@version 0.3;
        project steep {
          units: mm;
          level g {
            elevation: 0mm; height: 3000mm;
            stair S1 { origin: (0mm, 0mm); width: 900mm; rise: 3000mm; run: 2400mm; steps: 12; }
          }
        }
        """
        diags = DiagnosticBag()
        model = SemanticAnalyzer(parse_source(src, "s.arch", diags), diags).analyze()
        build_geometry(model, diags)
        self.assertTrue(any(d.code == "W3301" for d in diags.items))

    def test_pdf_transliterates_rupee_and_superscripts(self) -> None:
        src = """@version 0.3;
        project inr_pdf {
          label: "Budget ₹50L — 100 m²";
          units: mm;
          level g {
            elevation: 0mm; height: 3000mm;
            room r1 { origin: (0mm, 0mm); size: (5000mm, 4000mm); }
          }
        }
        """
        diags = DiagnosticBag()
        model = SemanticAnalyzer(parse_source(src, "p.arch", diags), diags).analyze()
        pg = build_geometry(model, diags)[0]
        pdf = export_level_pdf(pg, pg.levels[0])
        self.assertIn(b"Rs.50L", pdf)
        self.assertNotIn(b"?", pdf)

    def test_nbc2016_manipur_rules_and_cost_scenarios(self) -> None:
        _, model, pg, diags = self._compile_file("indian_3bhk_courtyard.arch")
        rep = evaluate_rule_pack(pg, ROOT / "rules" / "india_nbc2016_manipur.archrule")
        self.assertTrue(any(o.rule_id == "MAN-SEIS-01" and o.status == "MANUAL_REVIEW" for o in rep.outcomes))
        self.assertTrue(any(o.rule_id == "MAN-BYLAW-01" and o.status == "MANUAL_REVIEW" for o in rep.outcomes))

        qrep = compute_quantities(model, pg, diags)
        sc = compare_cost_scenarios(qrep)
        self.assertEqual(len(sc["scenarios"]), 3)
        aac = next(s for s in sc["scenarios"] if s["id"] == "aac_block_lightweight")
        red = next(s for s in sc["scenarios"] if s["id"] == "red_brick_traditional")
        self.assertLess(aac["grand_total_inr"], red["grand_total_inr"])

    def test_multi_alternative_solver(self) -> None:
        _, model, _, _ = self._compile_file("compact_home_v02.arch")
        alts = solve_layout_alternatives(model, count=3, base_seed=42, timeout_ms=1500)
        self.assertGreaterEqual(len(alts), 1)
        self.assertIn(alts[0].status, ("OPTIMAL", "FEASIBLE"))

    def test_mcp_stdio_rpc_handlers(self) -> None:
        init = handle_rpc_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert init is not None
        self.assertEqual(init["result"]["serverInfo"]["name"], "archlang-mcp")

        lst = handle_rpc_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert lst is not None
        tool_names = [t["name"] for t in lst["result"]["tools"]]
        self.assertIn("arch_preview_patch", tool_names)

        src = (EXAMPLES / "minimal_wall.arch").read_text(encoding="utf-8")
        chk = handle_rpc_request({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "arch_check", "arguments": {"source": src}},
        })
        assert chk is not None
        body = json.loads(chk["result"]["content"][0]["text"])
        self.assertTrue(body["ok"])

    def test_user_testing_regressions(self) -> None:
        import tempfile
        from archlang.cli import main as cli_main
        from archlang.formatter import format_document

        # 1. arch init with nested path produces a valid ASCII identifier and passes check
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "my-demo-home"
            self.assertEqual(cli_main(["init", str(proj)]), 0)
            self.assertEqual(cli_main(["check", str(proj / "main.arch")]), 0)

        # 2. Unmatched '}' at top level recovers cleanly instead of infinite-looping
        bad_src = "@version 0.3;\nproject /bad/name {\n  units: mm;\n}\n"
        diags = DiagnosticBag()
        parse_source(bad_src, "bad.arch", diags)
        self.assertTrue(diags.has_errors())

        # 3. Formatter does not duplicate leading comments on top-level EntityDecl
        src = (EXAMPLES / "minimal_wall.arch").read_text(encoding="utf-8")
        doc = parse_source(src, "minimal_wall.arch", DiagnosticBag())
        formatted = format_document(doc)
        self.assertEqual(formatted.count("// Analytical verification fixture"), 1)


if __name__ == "__main__":
    unittest.main()
