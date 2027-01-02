"""Tests for structural, plumbing, electrical, and emergency/fire engineering pre-checks."""

from __future__ import annotations

import unittest
from pathlib import Path

from archlang.diagnostics import DiagnosticBag
from archlang.engineering import evaluate_engineering
from archlang.parser import parse_source
from archlang.sema import SemanticAnalyzer

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


class TestEngineeringPreChecks(unittest.TestCase):
    def _analyze(self, src: str, name: str = "eng.arch"):
        diags = DiagnosticBag()
        doc = parse_source(src, name, diags)
        model = SemanticAnalyzer(doc, diags).analyze()
        return model, diags

    def test_g3_tower_passes_conceptual_mep_and_fire_checks(self) -> None:
        src = (EXAMPLES / "g3_residential_tower.arch").read_text(encoding="utf-8")
        model, diags = self._analyze(src, "g3_residential_tower.arch")
        self.assertFalse(diags.has_errors(), diags.to_list())
        rep = evaluate_engineering(model)
        s = rep["summary"]
        self.assertEqual(s["footings"], 12)
        self.assertEqual(s["columns"], 48)
        self.assertEqual(s["water_storage_litres"], 10000.0)
        self.assertAlmostEqual(s["connected_load_kw"], 24.4, places=2)
        self.assertEqual(s["fire_devices"], 16)
        self.assertEqual(s["elec_panels"], 4)
        statuses = {f["code"]: f["status"] for f in rep["findings"]}
        self.assertEqual(statuses["ENG-PLB-01"], "PASS")
        self.assertEqual(statuses["ENG-ELC-01"], "PASS")
        self.assertEqual(statuses["ENG-FIR-01"], "PASS")
        self.assertNotIn("ENG-STR-01", statuses)
        self.assertNotIn("ENG-STR-02", statuses)
        self.assertEqual(statuses["ENG-STR-03"], "MANUAL_REVIEW")
        self.assertEqual(statuses["ENG-FIR-03"], "MANUAL_REVIEW")

    def test_catches_misaligned_column_missing_slope_overload_breaker_and_missing_extinguisher(self) -> None:
        src = """@version 0.3;
        project bad_eng {
          units: mm;
          level g {
            elevation: 0mm; height: 3000mm;
            column C0 { origin: (0mm, 0mm); size: (300mm, 300mm); height: 3000mm; }
            plumbing_run P_bad { start: (0mm, 0mm); end: (4000mm, 0mm); diameter: 110mm; system: soil; }
            elec_panel DB { origin: (1000mm, 0mm); panel_type: sub_db; earthing: false; }
            elec_circuit C_over { load: 5kW; breaker: 16A; phase: R; circuit_type: ac; }
          }
          level f1 {
            elevation: 3000mm; height: 3000mm;
            column C1 { origin: (2000mm, 2000mm); size: (300mm, 300mm); height: 3000mm; }
          }
        }
        """
        model, diags = self._analyze(src)
        self.assertFalse(diags.has_errors(), diags.to_list())
        rep = evaluate_engineering(model)
        codes = {f["code"] for f in rep["findings"] if f["status"] == "WARNING"}
        for expected in ("ENG-STR-01", "ENG-STR-02", "ENG-PLB-01", "ENG-PLB-02", "ENG-ELC-01", "ENG-ELC-02", "ENG-FIR-01", "ENG-FIR-02"):
            self.assertIn(expected, codes, f"Missing expected warning {expected}; got {codes}")


if __name__ == "__main__":
    unittest.main()
