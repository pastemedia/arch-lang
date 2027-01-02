"""Comprehensive Acceptance & Conformance Test Suite for ArchLang v0.1–v0.3 (Spec §14)."""

from __future__ import annotations

import json
import struct
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from archlang.cli import main as cli_main
from archlang.cost import compute_quantities
from archlang.diagnostics import DiagnosticBag, ExitCode
from archlang.export_dxf import export_level_dxf
from archlang.export_elevation import export_elevation_svg
from archlang.export_glb import export_project_glb
from archlang.export_ifc import export_project_ifc, uuid_to_ifc_guid
from archlang.export_svg import export_level_svg
from archlang.formatter import format_document
from archlang.geom2d import build_geometry
from archlang.ir import build_ir
from archlang.library import ComponentLibrary, validate_library_and_clearances
from archlang.parser import parse_source
from archlang.patch import preview_patch
from archlang.pkg import PackageSecurityError, pack_project, validate_and_unpack_pkg
from archlang.rules import evaluate_rule_pack
from archlang.sdk import ArchSession
from archlang.sema import SemanticAnalyzer
from archlang.spatial import solve_layout
from archlang.studio import export_studio_html
from archlang.units import Quantity

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def _compile(src: str, filename: str = "test.arch"):
    diags = DiagnosticBag()
    doc = parse_source(src, filename, diags)
    model = SemanticAnalyzer(doc, diags).analyze()
    pgeoms = build_geometry(model, diags)
    ir = build_ir(model)
    return doc, model, pgeoms, ir, diags


class TestArchLangConformance(unittest.TestCase):
    def test_01_unit_equivalence(self) -> None:
        self.assertEqual(Quantity.from_literal(1000, "mm"), Quantity.from_literal(1, "m"))
        self.assertEqual(Quantity.from_literal(1, "in"), Quantity.from_literal("25.4", "mm"))
        self.assertEqual(Quantity.from_literal(1, "ft"), Quantity.from_literal("304.8", "mm"))
        self.assertEqual(Quantity.from_literal(100, "cm"), Quantity.from_literal(1, "m"))

    def test_02_rectangle_room_area(self) -> None:
        src = (EXAMPLES_DIR / "minimal_wall.arch").read_text(encoding="utf-8")
        _, _, pgeoms, _, diags = _compile(src)
        self.assertFalse(diags.has_errors(), diags.to_list())
        room = pgeoms[0].levels[0].rooms[0]
        self.assertAlmostEqual(room.area_m2, 24.0, places=6)
        self.assertTrue(room.polygon.is_valid)

    def test_03_analytical_wall_opening_volume(self) -> None:
        src = (EXAMPLES_DIR / "minimal_wall.arch").read_text(encoding="utf-8")
        _, model, pgeoms, _, diags = _compile(src)
        self.assertFalse(diags.has_errors(), diags.to_list())
        qrep = compute_quantities(model, pgeoms[0], diags)
        self.assertAlmostEqual(qrep.total_wall_gross_m3, 4.14, places=6)
        self.assertAlmostEqual(qrep.total_opening_deduction_m3, 0.4347, places=6)
        self.assertAlmostEqual(qrep.total_wall_net_m3, 3.7053, places=6)
        self.assertTrue(any(d.code == "W5002" for d in diags.items))

    def test_04_l_and_t_wall_joins_no_double_counting(self) -> None:
        src = """@version 0.1;
        project l_join {
          units: mm;
          level ground {
            elevation: 0mm;
            height: 3000mm;
            wall W1 { start: (0mm, 0mm); end: (4000mm, 0mm); thickness: 200mm; height: 3000mm; }
            wall W2 { start: (0mm, 0mm); end: (0mm, 4000mm); thickness: 200mm; height: 3000mm; }
          }
        }
        """
        _, model, pgeoms, _, diags = _compile(src)
        self.assertFalse(diags.has_errors(), diags.to_list())
        lvl = pgeoms[0].levels[0]
        self.assertAlmostEqual(lvl.wall_overlap_area_m2, 0.01, places=6)
        qrep = compute_quantities(model, pgeoms[0], diags)
        self.assertAlmostEqual(qrep.total_wall_gross_m3, 4.8, places=6)
        self.assertAlmostEqual(qrep.total_join_overlap_deduction_m3, 0.03, places=6)
        self.assertAlmostEqual(qrep.total_wall_net_m3, 4.77, places=6)

    def test_05_invalid_self_intersecting_polygon_rejected(self) -> None:
        src = """@version 0.1;
        project bad_poly {
          units: mm;
          level ground {
            elevation: 0mm; height: 3000mm;
            room bowtie { polygon: [(0m, 0m), (4m, 4m), (4m, 0m), (0m, 4m)]; }
          }
        }
        """
        _, _, _, _, diags = _compile(src)
        self.assertTrue(diags.has_errors())
        e3101 = [d for d in diags.items if d.code == "E3101"]
        self.assertEqual(len(e3101), 1)
        self.assertIsNotNone(e3101[0].span)

    def test_06_bare_length_rejected_e1001(self) -> None:
        src = """@version 0.1;
        project bare_len { units: mm; level ground { elevation: 0; height: 3000mm; } }
        """
        _, _, _, _, diags = _compile(src)
        self.assertTrue(any(d.code == "E1001" for d in diags.items))
        self.assertEqual(diags.exit_code(), ExitCode.PARSE_OR_TYPE_ERROR)

    def test_07_dangling_reference_e2010(self) -> None:
        src = """@version 0.1;
        project bad_ref { units: mm; view v1 { kind: plan; level: @nonexistent; } }
        """
        _, _, _, _, diags = _compile(src)
        self.assertTrue(any(d.code == "E2010" for d in diags.items))

    def test_08_too_wide_door_rejected_and_patch_blocked(self) -> None:
        src = (EXAMPLES_DIR / "minimal_wall.arch").read_text(encoding="utf-8")
        _, _, _, ir, _ = _compile(src)
        bad_patch = {
            "schema": "archpatch/0.1",
            "base_revision": ir["revision_id"],
            "ops": [{"op": "set", "target": "ground.W01.D01", "key": "width", "value": {"number": 5500, "unit": "mm"}}],
        }
        res = preview_patch(src, "minimal_wall.arch", bad_patch)
        self.assertFalse(res.ok)
        self.assertIsNone(res.updated_source)
        self.assertTrue(any(d.code == "E3004" for d in res.diagnostics.items))

    def test_09_single_property_cst_patch_preserves_comments(self) -> None:
        src = (EXAMPLES_DIR / "minimal_wall.arch").read_text(encoding="utf-8")
        _, _, _, ir, _ = _compile(src)
        good_patch = {
            "schema": "archpatch/0.1",
            "base_revision": ir["revision_id"],
            "ops": [{"op": "set", "target": "ground.W01.D01", "key": "width", "value": {"number": 1000, "unit": "mm"}}],
        }
        res = preview_patch(src, "minimal_wall.arch", good_patch)
        self.assertTrue(res.ok, res.diagnostics.to_list())
        assert res.updated_source is not None
        self.assertIn("// Analytical verification fixture", res.updated_source)
        self.assertIn("width: 1000mm;", res.updated_source)
        self.assertNotEqual(res.base_revision, res.new_revision)

        stale_res = preview_patch(src, "minimal_wall.arch", dict(good_patch, base_revision="r-stale0000000"))
        self.assertFalse(stale_res.ok)
        self.assertTrue(any(d.code == "E4201" for d in stale_res.diagnostics.items))

    def test_10_imphal_residence_svg_dxf_glb_and_determinism(self) -> None:
        src = (EXAMPLES_DIR / "imphal_residence.arch").read_text(encoding="utf-8")
        _, model1, pgeoms1, ir1, diags1 = _compile(src)
        _, _, _, ir2, _ = _compile(src)
        self.assertFalse(diags1.has_errors(), diags1.to_list())
        self.assertEqual(ir1["semantic_hash"], ir2["semantic_hash"])

        pgeom = pgeoms1[0]
        lvl = pgeom.levels[0]
        self.assertAlmostEqual(sum(r.area_m2 for r in lvl.rooms), 85.0, places=6)

        svg = export_level_svg(pgeom, lvl, scale_denom=100.0)
        root = ET.fromstring(svg)
        self.assertEqual(root.attrib.get("data-archlang-scale"), "1:100")
        self.assertIn("100 mm calibration bar", svg)

        dxf = export_level_dxf(pgeom, lvl)
        self.assertIn("AC1009", dxf)
        self.assertTrue(dxf.strip().endswith("EOF"))

        glb = export_project_glb(pgeom)
        magic, version, total_len = struct.unpack_from("<III", glb, 0)
        self.assertEqual(magic, 0x46546C67)
        self.assertEqual(version, 2)
        self.assertEqual(total_len, len(glb))

        qrep = compute_quantities(model1, pgeom, diags1)
        self.assertIn("wall_join_adjustment", qrep.to_csv())

    def test_11_formatter_preserves_comments(self) -> None:
        src = (EXAMPLES_DIR / "minimal_wall.arch").read_text(encoding="utf-8")
        doc, _, _, _, diags = _compile(src)
        self.assertFalse(diags.has_errors())
        formatted = format_document(doc)
        self.assertIn("// Analytical verification fixture", formatted)
        _, _, _, _, diags2 = _compile(formatted)
        self.assertFalse(diags2.has_errors())

    def test_12_cli_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "build"
            rc = cli_main(["compile", str(EXAMPLES_DIR / "imphal_residence.arch"), "--out", str(out_dir)])
            self.assertEqual(rc, ExitCode.SUCCESS)
            for fn in ("model.archir", "ground_plan.svg", "south_elevation.svg", "ground_plan.dxf", "imphal_residence.glb", "imphal_residence.ifc", "boq.csv", "rules_report.json", "studio.html"):
                self.assertTrue((out_dir / fn).exists(), f"Missing {fn}")

    def test_13_v02_layout_solver_deterministic_fixed_seed(self) -> None:
        src = (EXAMPLES_DIR / "compact_home_v02.arch").read_text(encoding="utf-8")
        _, model1, _, _, diags1 = _compile(src)
        self.assertFalse(diags1.has_errors(), diags1.to_list())
        res1 = solve_layout(model1, DiagnosticBag(), seed_override=42, timeout_ms_override=2000)
        res2 = solve_layout(model1, DiagnosticBag(), seed_override=42, timeout_ms_override=2000)
        self.assertIn(res1.status, ("OPTIMAL", "FEASIBLE"))
        self.assertEqual(res1.materialized_source, res2.materialized_source)
        assert res1.materialized_source is not None
        _, _, pgeoms_s, _, diags_s = _compile(res1.materialized_source)
        self.assertFalse(diags_s.has_errors())
        self.assertEqual(len(pgeoms_s[0].levels[0].rooms), 3)

    def test_14_v02_impossible_layout_infeasible_status(self) -> None:
        src = """@version 0.2;
        project impossible {
          units: mm;
          site S { boundary: [(0m, 0m), (3m, 0m), (3m, 3m), (0m, 3m)]; }
          level ground {
            elevation: 0m; height: 3m;
            space hall { usage: living; target_area: 40m2; min_width: 5m; }
            layout L { boundary: @S.boundary; require inside(@hall, @S); seed: 1; max_time_ms: 1000; }
          }
        }
        """
        _, model, _, _, _ = _compile(src)
        sdiags = DiagnosticBag()
        res = solve_layout(model, sdiags)
        self.assertEqual(res.status, "INFEASIBLE")
        self.assertTrue(any(d.code == "E4201" for d in sdiags.items))

    def test_15_v02_ifc4_export_and_stable_guids(self) -> None:
        src = (EXAMPLES_DIR / "two_storey_villa.arch").read_text(encoding="utf-8")
        _, _, pgeoms, _, _ = _compile(src)
        ifc1 = export_project_ifc(pgeoms[0])
        ifc2 = export_project_ifc(pgeoms[0])
        self.assertEqual(ifc1, ifc2)
        self.assertIn("FILE_SCHEMA(('IFC4'));", ifc1)
        self.assertIn("IFCWALLSTANDARDCASE", ifc1)
        self.assertEqual(len(uuid_to_ifc_guid(pgeoms[0].project_uid)), 22)

    def test_16_v02_multi_storey_elevation_svg(self) -> None:
        src = (EXAMPLES_DIR / "two_storey_villa.arch").read_text(encoding="utf-8")
        _, _, pgeoms, _, _ = _compile(src)
        elev_svg = export_elevation_svg(pgeoms[0], direction="south", scale_denom=100.0)
        ET.fromstring(elev_svg)
        self.assertIn("Ground Floor (+0.00m)", elev_svg)
        self.assertIn("First Floor (+3.00m)", elev_svg)

    def test_17_v02_sdk_session_commit_undo_and_schema_slice(self) -> None:
        src = (EXAMPLES_DIR / "minimal_wall.arch").read_text(encoding="utf-8")
        sess = ArchSession(src, "minimal_wall.arch")
        r0 = sess.revision_id
        patch = {
            "schema": "archpatch/0.1",
            "base_revision": r0,
            "ops": [{"op": "set", "target": "ground.W01.D01", "key": "width", "value": {"number": 1000, "unit": "mm"}}],
        }
        self.assertTrue(sess.commit_patch(patch).ok)
        self.assertNotEqual(sess.revision_id, r0)
        self.assertTrue(sess.undo())
        self.assertEqual(sess.revision_id, r0)
        sl = ArchSession.schema_slice(["wall", "door"])
        self.assertIn("swing", sl["entities"]["door"]["enums"])

    def test_18_v02_cli_solve_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_arch = Path(tmp) / "solved.arch"
            rc = cli_main(["solve", str(EXAMPLES_DIR / "compact_home_v02.arch"), "--seed", "42", "--out", str(out_arch)])
            self.assertEqual(rc, ExitCode.SUCCESS)
            self.assertEqual(cli_main(["check", str(out_arch)]), ExitCode.SUCCESS)

    # --- v0.3 Acceptance Tests ---

    def test_19_v03_archlib_clearance_detects_door_swing_clash(self) -> None:
        """Spec §3.6 & §6: .archlib validates assets and flags furniture obstructing door swing."""
        src = """@version 0.1;
        project clash_test {
          units: mm;
          level ground {
            elevation: 0mm; height: 3000mm;
            wall W1 {
              start: (0mm, 0mm); end: (5000mm, 0mm); thickness: 200mm; height: 3000mm;
              door D1 { offset: 1000mm; width: 900mm; height: 2100mm; swing: in_left; }
            }
            furniture blocking_sofa {
              asset: "sofa_3seat";
              origin: (900mm, 200mm);
              size: (2200mm, 900mm);
            }
          }
        }
        """
        _, _, pgeoms, _, diags = _compile(src)
        lib = ComponentLibrary.load()
        findings = validate_library_and_clearances(pgeoms[0], lib, diags)
        self.assertTrue(any(f["status"] == "DOOR_SWING_CLASH" for f in findings))
        self.assertTrue(any(d.code == "W3201" for d in diags.items))

    def test_20_v03_archrule_pack_with_manual_review_gates(self) -> None:
        """Spec §7.3: Rule pack returns PASS/FAIL/MANUAL_REVIEW with Seismic Zone V sign-off."""
        src = (EXAMPLES_DIR / "imphal_residence.arch").read_text(encoding="utf-8")
        _, _, pgeoms, _, _ = _compile(src)
        rep = evaluate_rule_pack(pgeoms[0])
        summary = rep.summary()
        self.assertGreater(summary["PASS"], 0)
        self.assertGreaterEqual(summary["MANUAL_REVIEW"], 2)
        self.assertTrue(any(o.rule_id == "R-SEIS-01" and o.status == "MANUAL_REVIEW" for o in rep.outcomes))

    def test_21_v03_archpkg_pack_and_unpack_sha256_verified(self) -> None:
        """Spec §10: Portable .archpkg round-trip with SHA-256 manifest verification."""
        with tempfile.TemporaryDirectory() as tmp:
            pkg_path = Path(tmp) / "imphal.archpkg"
            unpack_dir = Path(tmp) / "unpacked"
            src_path = EXAMPLES_DIR / "imphal_residence.arch"
            _, _, _, ir, _ = _compile(src_path.read_text(encoding="utf-8"))
            pack_project(src_path, pkg_path, semantic_hash=ir["semantic_hash"])
            manifest = validate_and_unpack_pkg(pkg_path, unpack_dir)
            self.assertEqual(manifest["schema"], "archpkg/0.3")
            self.assertTrue((unpack_dir / manifest["entry"]).exists())

    def test_22_v03_malicious_archpkg_rejected(self) -> None:
        """Spec §14: Malicious package rejects path traversal and tampered SHA-256."""
        with tempfile.TemporaryDirectory() as tmp:
            evil_pkg = Path(tmp) / "evil.archpkg"
            with zipfile.ZipFile(evil_pkg, "w") as zf:
                zf.writestr("../escape.txt", "pwned")
                zf.writestr("manifest.json", json.dumps({"schema": "archpkg/0.3", "files": []}))
            with self.assertRaises(PackageSecurityError):
                validate_and_unpack_pkg(evil_pkg, Path(tmp) / "out")

    def test_23_v03_archstudio_html_workspace_export(self) -> None:
        """Spec §8: ArchStudio exports self-contained offline HTML with plan, elevation, 3D & BOQ."""
        src = (EXAMPLES_DIR / "imphal_residence.arch").read_text(encoding="utf-8")
        _, model, pgeoms, ir, diags = _compile(src)
        qrep = compute_quantities(model, pgeoms[0], diags)
        rrep = evaluate_rule_pack(pgeoms[0])
        html_str = export_studio_html(pgeoms[0], ir, qrep, rrep, diags, src)
        self.assertIn("ArchStudio v0.3", html_str)
        self.assertIn('id="iso3d"', html_str)
        self.assertIn("Imphal Residence (2BHK)", html_str)

    def test_24_v03_cli_rules_pack_and_studio(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            src = str(EXAMPLES_DIR / "imphal_residence.arch")
            self.assertEqual(cli_main(["rules", src]), ExitCode.SUCCESS)
            self.assertEqual(cli_main(["pack", src, "--out", str(t / "p.archpkg")]), ExitCode.SUCCESS)
            self.assertEqual(cli_main(["unpack", str(t / "p.archpkg"), "--out", str(t / "unp")]), ExitCode.SUCCESS)
            self.assertEqual(cli_main(["studio", src, "--out", str(t / "studio.html")]), ExitCode.SUCCESS)
            self.assertTrue((t / "studio.html").exists())

    # --- Review Fix Regression Tests ---

    def test_25_pkg_rejects_unlisted_and_backslash_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            p1 = t / "unlisted.archpkg"
            with zipfile.ZipFile(p1, "w") as zf:
                zf.writestr("src/ok.arch", "@version 0.3; project p { units: mm; }")
                zf.writestr("evil.bin", "sneaky")
                zf.writestr("manifest.json", json.dumps({"schema": "archpkg/0.3", "files": []}))
            with self.assertRaises(PackageSecurityError):
                validate_and_unpack_pkg(p1, t / "out1")

            p2 = t / "bslash.archpkg"
            with zipfile.ZipFile(p2, "w") as zf:
                zf.writestr(r"sub\..\..\escape.txt", "pwn")
                zf.writestr("manifest.json", json.dumps({"schema": "archpkg/0.3", "files": []}))
            with self.assertRaises(PackageSecurityError):
                validate_and_unpack_pkg(p2, t / "out2")

    def test_26_cost_multi_height_join_and_deduction_and_unknown_rates(self) -> None:
        src = """@version 0.3;
        project join_cost {
          units: mm;
          material brick { name: "brick"; unit_rate: 1000 INR; rate_unit: m3; }
          level ground {
            elevation: 0mm; height: 3000mm;
            wall W1 { start: (0mm, 0mm); end: (4000mm, 0mm); thickness: 200mm; height: 3000mm; material: "brick"; }
            wall W2 { start: (0mm, 0mm); end: (0mm, 4000mm); thickness: 200mm; height: 1000mm; material: "brick"; }
          }
        }
        """
        _, model, pgeoms, _, diags = _compile(src)
        self.assertFalse(diags.has_errors(), diags.to_list())
        qrep = compute_quantities(model, pgeoms[0], diags)
        # Overlap area = 0.1 * 0.1 = 0.01 m2, intersection height = min(3m, 1m) = 1m => 0.01 m3
        self.assertAlmostEqual(qrep.total_join_overlap_deduction_m3, 0.01, places=6)
        self.assertAlmostEqual(qrep.total_wall_gross_m3, 3.2, places=6)
        self.assertAlmostEqual(qrep.total_wall_net_m3, 3.19, places=6)
        self.assertAlmostEqual(float(qrep.known_cost_inr), 3190.0, places=2)
        self.assertFalse(qrep.has_unknown_rates)

    def test_27_cost_unpriced_door_sets_has_unknown_rates(self) -> None:
        src = """@version 0.3;
        project door_rate {
          units: mm;
          material brick { name: "brick"; unit_rate: 1000 INR; rate_unit: m3; }
          level ground {
            elevation: 0mm; height: 3000mm;
            wall W1 {
              start: (0mm, 0mm); end: (4000mm, 0mm); thickness: 200mm; height: 3000mm; material: "brick";
              door D1 { offset: 1000mm; width: 900mm; height: 2100mm; }
            }
          }
        }
        """
        _, model, pgeoms, _, diags = _compile(src)
        qrep = compute_quantities(model, pgeoms[0], diags)
        self.assertTrue(qrep.has_unknown_rates)

    def test_28_patch_requires_base_revision_and_rejects_overlap(self) -> None:
        src = (EXAMPLES_DIR / "minimal_wall.arch").read_text(encoding="utf-8")
        _, _, _, ir, _ = _compile(src)
        missing_rev = {
            "schema": "archpatch/0.1",
            "ops": [{"op": "set", "target": "ground.W01.D01", "key": "width", "value": {"number": 1000, "unit": "mm"}}],
        }
        res_missing = preview_patch(src, "minimal_wall.arch", missing_rev)
        self.assertFalse(res_missing.ok)
        self.assertTrue(any(d.code == "E4201" for d in res_missing.diagnostics.items))

        dup_ops = {
            "schema": "archpatch/0.1",
            "base_revision": ir["revision_id"],
            "ops": [
                {"op": "set", "target": "ground.W01.D01", "key": "width", "value": {"number": 1000, "unit": "mm"}},
                {"op": "set", "target": "ground.W01.D01", "key": "width", "value": {"number": 1100, "unit": "mm"}},
            ],
        }
        res_dup = preview_patch(src, "minimal_wall.arch", dup_ops)
        self.assertFalse(res_dup.ok)
        self.assertTrue(any(d.code == "E1005" for d in res_dup.diagnostics.items))

    def test_29_solver_respects_l_shaped_boundary(self) -> None:
        from shapely.geometry import Polygon as _Poly, box as _box

        src = """@version 0.2;
        project l_plot {
          units: mm;
          site S {
            boundary: [(0m, 0m), (10m, 0m), (10m, 5m), (5m, 5m), (5m, 10m), (0m, 10m)];
          }
          level ground {
            elevation: 0m; height: 3m;
            space living { usage: living; target_area: 16m2; min_width: 3m; }
            space bedroom { usage: bedroom; target_area: 12m2; min_width: 3m; }
            layout L {
              boundary: @S.boundary;
              require inside(@living, @S);
              require inside(@bedroom, @S);
              require nonoverlap([@living, @bedroom]);
              seed: 7;
              max_time_ms: 2000;
              grid_step: 500mm;
            }
          }
        }
        """
        _, model, _, _, diags = _compile(src)
        self.assertFalse(diags.has_errors(), diags.to_list())
        res = solve_layout(model, DiagnosticBag(), seed_override=7, timeout_ms_override=2000)
        self.assertIn(res.status, ("OPTIMAL", "FEASIBLE"))
        site = _Poly([(0, 0), (10000, 0), (10000, 5000), (5000, 5000), (5000, 10000), (0, 10000)])
        for r in res.rooms:
            rbox = _box(r.x_mm, r.y_mm, r.x_mm + r.w_mm, r.y_mm + r.h_mm)
            self.assertTrue(site.covers(rbox), f"Room {r.name} spilled outside L-shaped site: {r}")

    def test_30_furniture_rotation_and_sliding_door_and_clearance(self) -> None:
        src = """@version 0.3;
        project furn_checks {
          units: mm;
          level ground {
            elevation: 0mm; height: 3000mm;
            wall W1 {
              start: (0mm, 0mm); end: (5000mm, 0mm); thickness: 200mm; height: 3000mm;
              door D1 { offset: 1000mm; width: 900mm; height: 2100mm; swing: sliding; }
            }
            furniture sofa1 {
              asset: "sofa_3seat";
              origin: (1000mm, 300mm);
              size: (2000mm, 900mm);
              rotation: 90deg;
            }
            furniture table1 {
              asset: "dining_table_4";
              origin: (2100mm, 300mm);
              size: (1200mm, 800mm);
            }
          }
        }
        """
        _, _, pgeoms, _, diags = _compile(src)
        self.assertFalse(diags.has_errors(), diags.to_list())
        f0 = pgeoms[0].levels[0].furniture[0]
        minx, miny, maxx, maxy = f0.polygon.bounds
        # Rotated 90 deg: width along X should now be ~900mm, height along Y ~2000mm
        self.assertAlmostEqual(maxx - minx, 900.0, delta=1.0)
        self.assertAlmostEqual(maxy - miny, 2000.0, delta=1.0)

        lib = ComponentLibrary.load()
        findings = validate_library_and_clearances(pgeoms[0], lib, diags)
        # Sliding door must NOT emit DOOR_SWING_CLASH
        self.assertFalse(any(f["status"] == "DOOR_SWING_CLASH" for f in findings))
        # Adjacent furniture within clearance buffer must emit CLEARANCE_CLASH
        self.assertTrue(any(f["status"] == "CLEARANCE_CLASH" for f in findings))

    def test_31_ifc_exports_slabs_polygonal_space_alignment_and_version(self) -> None:
        src = """@version 0.3;
        project ifc_check {
          units: mm;
          level ground {
            elevation: 0mm; height: 3000mm;
            room l_room { polygon: [(0m, 0m), (4m, 0m), (4m, 2m), (2m, 2m), (2m, 4m), (0m, 4m)]; }
            slab S1 { boundary: [(0m, 0m), (4m, 0m), (4m, 4m), (0m, 4m)]; thickness: 150mm; }
            wall W1 { start: (0mm, 0mm); end: (4000mm, 0mm); thickness: 200mm; height: 3000mm; alignment: left; }
          }
        }
        """
        _, _, pgeoms, _, diags = _compile(src)
        self.assertFalse(diags.has_errors(), diags.to_list())
        from archlang import __version__

        ifc = export_project_ifc(pgeoms[0])
        self.assertIn("IFCSLAB(", ifc)
        self.assertIn("IFCARBITRARYCLOSEDPROFILEDEF", ifc)
        self.assertIn(f"ArchLang v{__version__}", ifc)
        self.assertIn("IFCCARTESIANPOINT((2000.000,100.000))", ifc)

    def test_32_forward_ref_and_leading_version_comment(self) -> None:
        src = """// Top-of-file header comment
@version 0.3;
project fwd_ref {
  units: mm;
  level ground {
    elevation: 0m; height: 3m;
    space hall { usage: living; target_area: 12m2; }
    layout L { boundary: @S.boundary; require inside(@hall, @S); }
  }
  site S {
    boundary: [(0m, 0m), (6m, 0m), (6m, 6m), (0m, 6m)];
  }
}
"""
        doc, _, _, _, diags = _compile(src)
        self.assertFalse(diags.has_errors(), diags.to_list())
        formatted = format_document(doc)
        self.assertTrue(formatted.startswith("// Top-of-file header comment\n@version 0.3;"))


if __name__ == "__main__":
    unittest.main()
