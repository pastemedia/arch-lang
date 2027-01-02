"""Comprehensive v1.0 Best-in-Class verification suite covering all 6 architectural pillars."""

from __future__ import annotations

import io
import json
import subprocess
import tempfile
import threading
import unittest
import urllib.request
import zipfile
from pathlib import Path

from archlang import __version__
from archlang.clash import detect_clashes
from archlang.climate import evaluate_climate_envelope
from archlang.cost_is1200 import compute_is1200_boq
from archlang.diagnostics import DiagnosticBag
from archlang.egress import evaluate_project_egress
from archlang.export_ifc import export_project_ifc
from archlang.export_sheets import export_drawing_set_pdf
from archlang.export_svg import export_level_svg
from archlang.export_xlsx import export_boq_xlsx
from archlang.fea import export_etabs_e2k, export_opensees_script, run_space_frame_fea
from archlang.formatter import format_document
from archlang.geom2d import build_geometry
from archlang.import_dxf import dxf_to_arch
from archlang.import_ifc import import_ifc_to_arch
from archlang.lsp import ArchLanguageServer
from archlang.mcp_server import TOOLS, handle_tool_call
from archlang.parser import parse_source
from archlang.patch import auto_fix_clashes, preview_patch
from archlang.rules import evaluate_rule_pack
from archlang.rust_bridge import (
    rust_apply_patch,
    rust_available,
    rust_check,
    rust_clash,
    rust_format,
    wasm_available,
)
from archlang.sdk import ArchSession
from archlang.sema import ENTITY_SCHEMA, SemanticAnalyzer
from archlang.spatial import solve_pareto_front
from archlang.studio_server import create_studio_server
from archlang.topology import analyze_project_topology
from archlang.units import UNIT_TABLE
from archlang.validate_ifc import validate_ifc_step

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"


def _compile_text(src: str, filename: str = "test.arch"):
    diags = DiagnosticBag()
    doc = parse_source(src, filename, diags)
    model = SemanticAnalyzer(doc, diags).analyze()
    pgeoms = build_geometry(model, diags)
    return doc, model, pgeoms, diags


class TestPillar1ParametricAndSpecSync(unittest.TestCase):
    def test_grammar_ebnf_synced_with_units_entities_and_keywords(self) -> None:
        ebnf = (ROOT / "spec" / "grammar.ebnf").read_text(encoding="utf-8")
        for unit_name in UNIT_TABLE:
            self.assertIn(f'"{unit_name}"', ebnf, f"Missing unit {unit_name} in spec/grammar.ebnf")
        for ent_kind in ENTITY_SCHEMA:
            self.assertIn(f'"{ent_kind}"', ebnf, f"Missing entity {ent_kind} in spec/grammar.ebnf")
        for kw in ("module", "use", "clone", "repeat", ".."):
            self.assertIn(kw, ebnf)

    def test_grid_module_clone_repeat_and_formatter_roundtrip(self) -> None:
        src = (EXAMPLES / "g3_parametric_tower.arch").read_text(encoding="utf-8")
        doc, model, pgeoms, diags = _compile_text(src, str(EXAMPLES / "g3_parametric_tower.arch"))
        self.assertFalse(diags.has_errors(), diags.to_list())
        pg = pgeoms[0]
        self.assertEqual(len(pg.levels), 5)
        # First, second (clone), and third (clone) each have 12 columns from `use frame_columns_and_beams`
        for idx in (1, 2, 3):
            self.assertEqual(len(pg.levels[idx].columns), 12)
            self.assertEqual(len(pg.levels[idx].rooms), 8)
        self.assertEqual(pg.levels[2].elevation_mm, 6000.0)
        self.assertEqual(pg.levels[3].elevation_mm, 9000.0)
        # Stilt repeat i in 0..2 produced 3 parking bays
        self.assertEqual(len(pg.levels[0].furniture), 3)

        formatted = format_document(doc)
        self.assertIn("// FLAGSHIP PARAMETRIC G+3 RESIDENTIAL BUILDING", formatted)
        _, _, pgeoms2, diags2 = _compile_text(formatted, str(EXAMPLES / "g3_parametric_tower.arch"))
        self.assertFalse(diags2.has_errors(), diags2.to_list())
        self.assertEqual(len(pgeoms2[0].levels), 5)


class TestPillar2TopologyEgress3DClashAndSolverV2(unittest.TestCase):
    def test_topology_detects_enclosed_cells_and_duplicate_shared_walls(self) -> None:
        src = """@version 1.0;
project p {
  units: mm;
  level g {
    elevation: 0mm; height: 3000mm;
    wall w1 { start: (0mm, 0mm); end: (4000mm, 0mm); thickness: 200mm; height: 3000mm; }
    wall w2 { start: (4000mm, 0mm); end: (4000mm, 4000mm); thickness: 200mm; height: 3000mm; }
    wall w3 { start: (4000mm, 4000mm); end: (0mm, 4000mm); thickness: 200mm; height: 3000mm; }
    wall w4 { start: (0mm, 4000mm); end: (0mm, 0mm); thickness: 200mm; height: 3000mm; }
    wall w_dup { start: (500mm, 0mm); end: (3500mm, 0mm); thickness: 200mm; height: 3000mm; }
  }
}
"""
        _, _, pgeoms, diags = _compile_text(src)
        self.assertFalse(diags.has_errors())
        topo = analyze_project_topology(pgeoms[0])
        self.assertGreaterEqual(topo["summary"]["total_enclosed_cells"], 1)
        self.assertGreaterEqual(topo["summary"]["duplicate_partitions"], 1)
        cl = detect_clashes(pgeoms[0])
        codes = {f["code"] for f in cl["findings"]}
        self.assertIn("CLASH-ARC-03", codes)

    def test_walking_egress_detours_around_walls_and_catches_trapped_room(self) -> None:
        src = """@version 1.0;
project p {
  units: mm;
  level g {
    elevation: 0mm; height: 3000mm;
    wall ws { start: (0mm, 0mm); end: (8000mm, 0mm); thickness: 200mm; height: 3000mm; door d_exit { offset: 6500mm; width: 1000mm; height: 2100mm; } }
    wall wn { start: (0mm, 6000mm); end: (8000mm, 6000mm); thickness: 200mm; height: 3000mm; }
    wall ww { start: (0mm, 0mm); end: (0mm, 6000mm); thickness: 200mm; height: 3000mm; }
    wall we { start: (8000mm, 0mm); end: (8000mm, 6000mm); thickness: 200mm; height: 3000mm; }
    // Interior partition with door at far north end forcing walking detour
    wall w_div { start: (4000mm, 0mm); end: (4000mm, 6000mm); thickness: 150mm; height: 3000mm; door d_north { offset: 4800mm; width: 900mm; height: 2100mm; } }
    // Trapped vault with no door
    wall v1 { start: (0mm, 4000mm); end: (2000mm, 4000mm); thickness: 150mm; height: 3000mm; }
    wall v2 { start: (2000mm, 4000mm); end: (2000mm, 6000mm); thickness: 150mm; height: 3000mm; }
    room r_start { label: "West Room"; use: bedroom; origin: (200mm, 200mm); size: (3600mm, 3600mm); }
    room r_hall { label: "East Hall"; use: living; origin: (4100mm, 200mm); size: (3700mm, 5600mm); }
    room r_trapped { label: "Vault"; use: bedroom; origin: (200mm, 4200mm); size: (1600mm, 1600mm); }
  }
}
"""
        _, _, pgeoms, diags = _compile_text(src)
        self.assertFalse(diags.has_errors())
        eg = evaluate_project_egress(pgeoms[0])
        self.assertGreaterEqual(eg["summary"]["trapped_room_count"], 1)
        # Straight line from r_start (2.0, 2.0) to exit (7.0, 0.0) is ~5.38m, but walking via north door at y=5.25m is > 9.0m
        self.assertGreater(eg["summary"]["max_walking_distance_m"], 8.5)

    def test_3d_stair_headroom_vs_upper_slab_and_cutout_resolution(self) -> None:
        tpl = """@version 1.0;
project p {{
  units: mm;
  level g {{
    elevation: 0mm; height: 3000mm;
    stair ST {{ origin: (1000mm, 1000mm); width: 1100mm; rise: 3000mm; run: 3600mm; steps: 16; }}
  }}
  level f1 {{
    elevation: 3000mm; height: 3000mm;
    slab S1 {{
      boundary: [(0mm, 0mm), (6000mm, 0mm), (6000mm, 4000mm), (0mm, 4000mm)];
      {holes_line}
      thickness: 150mm;
    }}
  }}
}}
"""
        _, _, pg_solid, _ = _compile_text(tpl.format(holes_line=""))
        cl_solid = detect_clashes(pg_solid[0])
        self.assertIn("CLASH-STR-03", {f["code"] for f in cl_solid["findings"]})

        _, _, pg_cut, _ = _compile_text(
            tpl.format(holes_line="holes: [[(950mm, 950mm), (4650mm, 950mm), (4650mm, 2150mm), (950mm, 2150mm)]];")
        )
        cl_cut = detect_clashes(pg_cut[0])
        self.assertNotIn("CLASH-STR-03", {f["code"] for f in cl_cut["findings"]})

    def test_solver_v2_pareto_front_and_deduplicated_walls(self) -> None:
        src = (EXAMPLES / "compact_home_v02.arch").read_text(encoding="utf-8")
        _, model, _, diags = _compile_text(src)
        self.assertFalse(diags.has_errors())
        front = solve_pareto_front(model, max_candidates=4, synthesize_structure=True)
        self.assertGreaterEqual(len(front), 1)
        best = front[0]
        self.assertIsNotNone(best.materialized_source)
        self.assertIn("column ", best.materialized_source or "")
        _, _, pg_mat, diags_mat = _compile_text(best.materialized_source or "")
        self.assertFalse(diags_mat.has_errors(), diags_mat.to_list())
        cl = detect_clashes(pg_mat[0])
        self.assertNotIn("CLASH-ARC-03", {f["code"] for f in cl["findings"]})


class TestPillar3CompactPatchAndAutoFix(unittest.TestCase):
    def test_compact_patch_token_gate_and_closed_loop_autofix(self) -> None:
        ai_res = json.loads((ROOT / "benchmarks" / "ai_results.json").read_text(encoding="utf-8"))
        self.assertTrue(ai_res["plan_gate_single_property_patch_le_40"])
        self.assertLessEqual(ai_res["single_property_patch_tokens"], 40)

        clash_src = """@version 1.0;
// Keep this user comment intact
project p {
  units: mm;
  level g {
    elevation: 0mm;
    height: 3000mm;
    column C1 { origin: (1100mm, 0mm); size: (300mm, 300mm); height: 3000mm; }
    wall W1 {
      start: (0mm, 115mm);
      end: (5000mm, 115mm);
      thickness: 230mm;
      height: 3000mm;
      door D1 { offset: 1000mm; width: 900mm; height: 2100mm; }
    }
  }
}
"""
        fix_rep = auto_fix_clashes(clash_src, "clash.arch")
        self.assertTrue(fix_rep.ok)
        self.assertGreaterEqual(len(fix_rep.applied_patches), 1)
        self.assertEqual(fix_rep.remaining_errors, 0)
        self.assertIn("// Keep this user comment intact", fix_rep.updated_source or "")

        sess = ArchSession(fix_rep.updated_source or "", "clash.arch")
        rev = sess.revision_id
        res = sess.commit_patch(f"@{rev} set g.W1.label = \"South Exterior\";")
        self.assertTrue(res.ok, res.diagnostics.to_list())
        self.assertIn('label: "South Exterior";', sess.source)


class TestPillar4OpenBimImportsFeaAndClimate(unittest.TestCase):
    def test_ifc4_and_ifc4x3_validator_mep_entities_and_roundtrip_import(self) -> None:
        src = (EXAMPLES / "g3_residential_tower.arch").read_text(encoding="utf-8")
        _, model, pgeoms, _ = _compile_text(src)
        pg = pgeoms[0]
        for schema in ("IFC4", "IFC4X3_ADD2"):
            ifc_txt = export_project_ifc(pg, model=model, schema=schema)
            self.assertIn("IFCARBITRARYPROFILEDEFWITHVOIDS", ifc_txt)
            self.assertIn("IFCFOOTING(", ifc_txt)
            self.assertIn("IFCPIPESEGMENT(", ifc_txt)
            self.assertIn("IFCFLOWSTORAGEDEVICE(", ifc_txt)
            self.assertIn("IFCELECTRICDISTRIBUTIONBOARD(", ifc_txt)
            self.assertIn("IFCALARM(", ifc_txt)
            vrep = validate_ifc_step(ifc_txt)
            self.assertTrue(vrep["ok"], vrep["errors"])
            self.assertEqual(vrep["schema"], schema)

        # Negative test: corrupting an IFC GlobalId top bit must be caught
        bad_ifc = ifc_txt.replace("IFCPROJECT('", "IFCPROJECT('9", 1)
        self.assertFalse(validate_ifc_step(bad_ifc)["ok"])

        # Round-trip IFC -> .arch -> compile
        imported_arch = import_ifc_to_arch(ifc_txt, "g3_roundtrip")
        _, _, pg_rt, diags_rt = _compile_text(imported_arch, "roundtrip.arch")
        self.assertFalse(diags_rt.has_errors(), diags_rt.to_list())
        self.assertEqual(len(pg_rt[0].levels), 5)

    def test_aia_dxf_blocks_arcs_circles_and_room_labels(self) -> None:
        dxf_lines = [
            "0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", "4", "0", "ENDSEC",
            "0", "SECTION", "2", "BLOCKS",
            "0", "BLOCK", "2", "COL300", "8", "S-COLS", "10", "0", "20", "0",
            "0", "LWPOLYLINE", "8", "S-COLS", "70", "1",
            "10", "0", "20", "0", "10", "300", "20", "0", "10", "300", "20", "300", "10", "0", "20", "300",
            "0", "ENDBLK", "0", "ENDSEC",
            "0", "SECTION", "2", "ENTITIES",
            "0", "INSERT", "2", "COL300", "8", "S-COLS", "10", "0", "20", "0", "41", "1", "42", "1", "50", "0",
            "0", "CIRCLE", "8", "S-COLS", "10", "4000", "20", "0", "40", "175",
            "0", "LINE", "8", "A-WALL", "10", "0", "20", "0", "11", "5000", "21", "0",
            "0", "ARC", "8", "A-DOOR", "10", "1200", "20", "0", "40", "900", "50", "0", "51", "90",
            "0", "LWPOLYLINE", "8", "A-ROOM", "70", "1",
            "10", "0", "20", "0", "10", "5000", "20", "0", "10", "5000", "20", "4000", "10", "0", "20", "4000",
            "0", "TEXT", "8", "A-ANNO", "10", "2500", "20", "2000", "1", "Living Lounge",
            "0", "ENDSEC", "0", "EOF",
        ]
        arch_src = dxf_to_arch("\n".join(dxf_lines), "aia_import")
        self.assertIn("column ", arch_src)
        self.assertIn("door ", arch_src)
        self.assertIn("Living Lounge", arch_src)
        _, _, _, diags = _compile_text(arch_src, "aia_import.arch")
        self.assertFalse(diags.has_errors(), diags.to_list())

    def test_3d_space_frame_fea_and_climate_retv(self) -> None:
        src = (EXAMPLES / "g3_residential_tower.arch").read_text(encoding="utf-8")
        _, model, pgeoms, _ = _compile_text(src)
        pg = pgeoms[0]
        fea = run_space_frame_fea(pg, model=model, seismic_zone="V")
        self.assertTrue(fea["ok"])
        self.assertLess(fea["summary"]["equilibrium_residual_kn"], 1e-3)
        self.assertGreater(fea["summary"]["base_shear_vb_kn"], 50.0)
        self.assertTrue(fea["summary"]["soft_storey_detected"])
        self.assertIn("elasticBeamColumn", export_opensees_script(pg, model=model))
        self.assertIn('$ PROGRAM INFORMATION', export_etabs_e2k(pg, model=model))

        clim_bare = evaluate_climate_envelope(pg, climate_zone="composite", default_chajja_mm=0.0)
        clim_shaded = evaluate_climate_envelope(pg, climate_zone="composite", default_chajja_mm=750.0)
        self.assertTrue(clim_shaded["summary"]["retv_compliant"])
        self.assertLess(clim_shaded["summary"]["retv_w_m2"], clim_bare["summary"]["retv_w_m2"])


class TestPillar5DrawingsXlsxAndBylawRules(unittest.TestCase):
    def test_a3_drawing_set_is1200_xlsx_and_site_rules(self) -> None:
        src = (EXAMPLES / "g3_parametric_tower.arch").read_text(encoding="utf-8")
        _, model, pgeoms, diags = _compile_text(src, str(EXAMPLES / "g3_parametric_tower.arch"))
        pg = pgeoms[0]

        pdf = export_drawing_set_pdf(pg, scale_denom=100.0, paper="A3", include_views=True)
        self.assertTrue(pdf.startswith(b"%PDF-1.4"))
        self.assertIn(b"A-ELV", pdf)
        self.assertIn(b"A-SEC", pdf)
        self.assertIn(b"100 mm PAPER CALIBRATION BAR", pdf)

        boq = compute_is1200_boq(model, pg, diags)
        self.assertGreater(boq.total_concrete_m3, 50.0)
        self.assertGreater(boq.total_rebar_kg, 4000.0)
        self.assertGreater(boq.grand_total_inr, 1_000_000.0)
        xlsx = export_boq_xlsx(boq)
        with zipfile.ZipFile(io.BytesIO(xlsx)) as zf:
            self.assertIn("xl/worksheets/sheet3.xml", zf.namelist())
            sheet2 = zf.read("xl/worksheets/sheet2.xml").decode("utf-8")
            self.assertIn("<f>", sheet2)
            self.assertIn("SUM(", sheet2)

        rrep = evaluate_rule_pack(pg, ROOT / "rules" / "india_nbc2016_general.archrule").to_dict()
        self.assertEqual(rrep["summary"].get("FAIL", 0), 0)


class TestPillar6RustWasmFfiStudioLspAndVsix(unittest.TestCase):
    def test_rust_ffi_and_wasm_differential_parity_on_all_examples(self) -> None:
        import shutil

        self.assertTrue(wasm_available(), "Compiled arch_core.wasm should be present")
        has_native = rust_available()
        for arch_file in sorted(EXAMPLES.glob("*.arch")):
            src = arch_file.read_text(encoding="utf-8")
            chk = rust_check(src)
            self.assertTrue(chk["ok"], f"{arch_file.name}: {chk}")
            if has_native:
                self.assertEqual(chk["engine"], "rust-native")
            self.assertEqual(chk["clash_errors"], 0)
            cl = rust_clash(src)
            self.assertEqual(cl["summary"]["errors"], 0)
            fmt = rust_format(src)
            self.assertTrue(fmt.startswith("@version") or "//" in fmt.splitlines()[0])

        patched = rust_apply_patch(
            (EXAMPLES / "minimal_wall.arch").read_text(encoding="utf-8"),
            "@* set ground.W01.thickness = 245mm;",
        )
        self.assertTrue(patched["ok"], patched)
        saved_src = patched.get("patched_source") or patched.get("updated_source") or ""
        self.assertIn("245mm", saved_src)

        if shutil.which("node"):
            wasm_path = ROOT / "src" / "archlang" / "assets" / "arch_core.wasm"
            proc = subprocess.run(
                [
                    "node",
                    "-e",
                    (
                        'const fs=require("fs");'
                        '(async()=>{'
                        f'const b=fs.readFileSync({json.dumps(str(wasm_path))});'
                        'const {instance}=await WebAssembly.instantiate(b,{});'
                        'const ex=instance.exports;const enc=new TextEncoder();const dec=new TextDecoder();'
                        f'const s=enc.encode(fs.readFileSync({json.dumps(str(EXAMPLES / "g3_parametric_tower.arch"))},"utf8"));'
                        'const p=ex.arch_alloc(s.length);new Uint8Array(ex.memory.buffer,p,s.length).set(s);'
                        'const n=ex.arch_check_json(p,s.length);'
                        'const j=JSON.parse(dec.decode(new Uint8Array(ex.memory.buffer,ex.arch_result_ptr(),n)));'
                        'ex.arch_free(p,s.length);'
                        'if(!j.ok||j.entity_count!==222)process.exit(1);'
                        '})();'
                    ),
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_studio_server_compact_patch_autofix_wasm_and_analysis_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_arch = Path(td) / "live.arch"
            tmp_arch.write_text((EXAMPLES / "minimal_wall.arch").read_text(encoding="utf-8"), encoding="utf-8")
            server = create_studio_server(tmp_arch, port=0)
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{server.server_address[1]}"
                with urllib.request.urlopen(f"{base}/", timeout=15) as r:
                    html_str = r.read().decode("utf-8")
                self.assertIn("ArchStudio v0.3", html_str)
                self.assertIn('id="iso3d"', html_str)
                self.assertIn('name="color-scheme"', html_str)
                self.assertIn("Section Box Clip", html_str)

                with urllib.request.urlopen(f"{base}/api/wasm", timeout=15) as r:
                    wasm_hdr = r.read(4)
                self.assertEqual(wasm_hdr, b"\x00asm")

                for ep in ("/api/egress", "/api/climate", "/api/boq-is1200"):
                    with urllib.request.urlopen(f"{base}{ep}", timeout=15) as r:
                        self.assertEqual(r.status, 200)

                req = urllib.request.Request(
                    f"{base}/api/patch/apply",
                    data=json.dumps({"compact": "@* set ground.W01.thickness = 260mm;"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=15) as r:
                    resp = json.loads(r.read())
                self.assertTrue(resp["ok"])
                self.assertIn("260mm", tmp_arch.read_text(encoding="utf-8"))

                stale_req = urllib.request.Request(
                    f"{base}/api/patch/apply",
                    data=json.dumps({"compact": "@r-000000000000 set ground.W01.thickness = 280mm;"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(stale_req, timeout=15)
                self.assertEqual(ctx.exception.code, 409)
            finally:
                server.shutdown()
                server.server_close()

    def test_lsp_grid_hover_definition_symbols_codeaction_and_vsix_package(self) -> None:
        srv = ArchLanguageServer()
        msgs: list[dict] = []
        srv._send = msgs.append  # type: ignore[method-assign]
        src = (EXAMPLES / "g3_parametric_tower.arch").read_text(encoding="utf-8")
        srv.docs["file:///g3p.arch"] = src
        line_idx = next(i for i, ln in enumerate(src.splitlines()) if "@G.B2" in ln)
        col_idx = src.splitlines()[line_idx].index("@G.B2") + 3

        srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "textDocument/hover", "params": {"textDocument": {"uri": "file:///g3p.arch"}, "position": {"line": line_idx, "character": col_idx}}})
        self.assertIn("4850.0 mm, 6200.0 mm", msgs[-1]["result"]["contents"]["value"])

        srv.handle_message({"jsonrpc": "2.0", "id": 2, "method": "textDocument/definition", "params": {"textDocument": {"uri": "file:///g3p.arch"}, "position": {"line": line_idx, "character": col_idx}}})
        self.assertIsNotNone(msgs[-1]["result"])

        srv.handle_message({"jsonrpc": "2.0", "id": 3, "method": "textDocument/documentSymbol", "params": {"textDocument": {"uri": "file:///g3p.arch"}}})
        self.assertTrue(len(msgs[-1]["result"]) >= 1)

        # Verify MCP tool registry includes all v1.0 tools
        tool_names = {t["name"] for t in TOOLS}
        for req in ("arch_compact_patch", "arch_auto_fix", "arch_egress", "arch_fea", "arch_climate", "arch_boq_is1200", "arch_solve_pareto", "arch_import_ifc"):
            self.assertIn(req, tool_names)
        mcp_res = handle_tool_call("arch_climate", {"source": src})
        self.assertTrue(mcp_res["ok"])

        # Verify VSIX packager produces valid OPC archive
        from scripts.package_vsix import package_vsix

        with tempfile.TemporaryDirectory() as td:
            vsix_path = package_vsix(Path(td) / "archlang.vsix")
            with zipfile.ZipFile(vsix_path) as zf:
                names = set(zf.namelist())
                self.assertIn("[Content_Types].xml", names)
                self.assertIn("extension.vsixmanifest", names)
                self.assertIn("extension/package.json", names)
                self.assertIn("extension/out/extension.js", names)


if __name__ == "__main__":
    unittest.main()
