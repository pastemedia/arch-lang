"""Tests for ArchLang v0.5.0 features: clash detection, analytical export, DXF import,
multi-sheet PDF drawing set, BOQ CSV, upgraded engineering checks, LSP hover, MCP tools,
the NBC screening rule pack, CLI `watch` / `import-dxf`, and the studio clash/engineer API.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from archlang import __version__
from archlang.clash import detect_clashes
from archlang.cli import main as cli_main
from archlang.cost import compute_quantities
from archlang.cost_csv import export_boq_csv
from archlang.diagnostics import DiagnosticBag
from archlang.engineering import evaluate_engineering
from archlang.export_analytical import export_analytical_model
from archlang.export_ifc import export_project_ifc
from archlang.export_sheets import SCHEDULE_ROWS_PER_PAGE, export_drawing_set_pdf
from archlang.geom2d import build_geometry
from archlang.import_dxf import dxf_to_arch, dxf_unit_scale_mm
from archlang.lsp import ArchLanguageServer
from archlang.mcp_server import TOOLS, handle_tool_call
from archlang.parser import parse_source
from archlang.rules import evaluate_rule_pack
from archlang.sema import SemanticAnalyzer
from archlang.studio_server import create_studio_server

ROOT = Path(__file__).resolve().parent.parent
G3_ARCH = ROOT / "examples" / "g3_residential_tower.arch"
COURTYARD_ARCH = ROOT / "examples" / "indian_3bhk_courtyard.arch"


def _compile(path: Path):
    src = path.read_text(encoding="utf-8")
    return _compile_src(src, str(path))


def _compile_src(src: str, name: str = "t.arch"):
    diags = DiagnosticBag()
    doc = parse_source(src, name, diags)
    model = SemanticAnalyzer(doc, diags).analyze()
    pgeoms = build_geometry(model, diags)
    return src, model, (pgeoms[0] if pgeoms else None), diags


def _project(body: str, height: str = "3000mm") -> str:
    return (
        "@version 0.3;\nproject t {\n  label: \"T\";\n  units: mm;\n"
        f"  level ground {{\n    elevation: 0mm;\n    height: {height};\n{body}\n  }}\n}}\n"
    )


def _dxf(entities: list[str], insunits: int | None = None) -> str:
    head: list[str] = []
    if insunits is not None:
        head = ["0", "SECTION", "2", "HEADER", "9", "$INSUNITS", "70", str(insunits), "0", "ENDSEC"]
    return "\n".join(head + ["0", "SECTION", "2", "ENTITIES"] + entities + ["0", "ENDSEC", "0", "EOF"])


class TestClash(unittest.TestCase):
    def test_g3_example_is_clash_free(self) -> None:
        _, model, pg, diags = _compile(G3_ARCH)
        self.assertFalse(diags.has_errors())
        rep = detect_clashes(pg, model)
        self.assertEqual(rep["schema"], "archclash/0.2")
        self.assertEqual(rep["summary"]["levels_checked"], 5)
        self.assertEqual(rep["summary"]["errors"], 0, rep["findings"])
        self.assertEqual(rep["summary"]["warnings"], 0, rep["findings"])

    def test_elec_panel_in_wet_room_on_valid_model(self) -> None:
        src = _project(
            '    room bath1 { label: "Bath"; origin: (0mm, 0mm); size: (2000mm, 2000mm); use: bathroom; }\n'
            "    elec_panel bad_db { origin: (1000mm, 1000mm); panel_type: sub_db; earthing: true; }"
        )
        _, model, pg, diags = _compile_src(src)
        self.assertFalse(diags.has_errors(), diags.to_list())
        codes = [f["code"] for f in detect_clashes(pg, model)["findings"]]
        self.assertIn("CLASH-ELC-01", codes)

    def test_elec_room_utility_is_not_wet(self) -> None:
        src = _project(
            '    room elec_room { label: "LT"; origin: (0mm, 0mm); size: (2000mm, 2000mm); use: utility; }\n'
            "    elec_panel LT { origin: (1000mm, 1000mm); panel_type: lt_main; }"
        )
        _, model, pg, diags = _compile_src(src)
        self.assertFalse(diags.has_errors(), diags.to_list())
        self.assertEqual(detect_clashes(pg, model)["summary"]["total"], 0)

    def test_column_vs_window_uses_min_corner_geometry(self) -> None:
        # Column occupies x 2000-2300 (origin = min corner). Window A covers x 1000-1900 (clear);
        # window B covers x 2200-3000 (overlaps). A centre-origin bug would flag A, not B.
        src = _project(
            "    column C1 { origin: (2000mm, -115mm); size: (300mm, 300mm); height: 3000mm; }\n"
            "    wall W1 { start: (0mm, 0mm); end: (6000mm, 0mm); thickness: 230mm; height: 3000mm;\n"
            "      window A { offset: 1000mm; width: 900mm; height: 1200mm; sill: 900mm; }\n"
            "      window B { offset: 2200mm; width: 800mm; height: 1200mm; sill: 900mm; }\n"
            "    }"
        )
        _, model, pg, diags = _compile_src(src)
        self.assertFalse(diags.has_errors(), diags.to_list())
        hits = [f["elements"] for f in detect_clashes(pg, model)["findings"] if f["code"] == "CLASH-STR-01"]
        self.assertEqual(hits, [["C1", "W1.B"]])

    def _pipe_beam(self, pipe_extra: str) -> list[dict]:
        src = _project(
            "    beam BM { start: (0mm, 1000mm); end: (4000mm, 1000mm); width: 230mm; depth: 450mm; }\n"
            f"    plumbing_run P1 {{ start: (2000mm, 0mm); end: (2000mm, 2000mm); diameter: 110mm; system: soil;{pipe_extra} }}"
        )
        _, model, pg, diags = _compile_src(src)
        self.assertFalse(diags.has_errors(), diags.to_list())
        return [f for f in detect_clashes(pg, model)["findings"] if f["code"] == "CLASH-PLB-01"]

    def test_pipe_beam_z_filtering(self) -> None:
        # Beam soffit defaults to level height - depth = 2550 mm, top 3000 mm.
        no_z = self._pipe_beam("")
        self.assertEqual([f["severity"] for f in no_z], ["INFO"])
        through = self._pipe_beam(" elevation: 2700mm;")
        self.assertEqual([f["severity"] for f in through], ["WARNING"])
        below = self._pipe_beam(" elevation: 2300mm;")
        self.assertEqual(below, [])

    def test_pipe_footing_z_filtering(self) -> None:
        def run(extra: str) -> list[str]:
            src = _project(
                "    footing F1 { origin: (1500mm, 500mm); size: (1000mm, 1000mm); depth: 450mm; }\n"
                f"    plumbing_run P1 {{ start: (2000mm, 0mm); end: (2000mm, 2000mm); diameter: 110mm; system: soil;{extra} }}"
            )
            _, model, pg, diags = _compile_src(src)
            self.assertFalse(diags.has_errors(), diags.to_list())
            return [f["severity"] for f in detect_clashes(pg, model)["findings"] if f["code"] == "CLASH-PLB-02"]

        self.assertEqual(run(""), ["INFO"])
        self.assertEqual(run(" elevation: -1700mm;"), ["WARNING"])  # default footing top -1500, bottom -1950
        self.assertEqual(run(" elevation: -600mm;"), [])


class TestAnalytical(unittest.TestCase):
    def test_g3_model_is_connected_and_supported_at_base_only(self) -> None:
        _, model, pg, _ = _compile(G3_ARCH)
        ana = export_analytical_model(pg, model)
        s = ana["summary"]
        self.assertEqual(ana["schema"], "archanalytical/0.2")
        self.assertEqual(s["connected_components"], 1)
        self.assertEqual(s["unsnapped_beam_ends"], 0)
        self.assertEqual(s["supports"], 12)  # 12 stilt columns only
        self.assertEqual(s["base_columns_without_footing"], [])
        nodes = {n["id"]: n for n in ana["nodes"]}
        fixed_z = {nodes[i]["z_mm"] for i in nodes if nodes[i]["restraint"] == "fixed"}
        self.assertEqual(fixed_z, {0.0})
        col_nodes = {n for f in ana["frames"] if f["kind"] == "column" for n in (f["i_node"], f["j_node"])}
        beam_nodes = {n for f in ana["frames"] if f["kind"] == "beam" for n in (f["i_node"], f["j_node"])}
        self.assertTrue(beam_nodes <= col_nodes, "every beam end must land on a column node")

    def test_column_nodes_at_centroid(self) -> None:
        src = _project("    column C1 { origin: (1000mm, 2000mm); size: (300mm, 500mm); height: 3000mm; }")
        _, model, pg, _ = _compile_src(src)
        ana = export_analytical_model(pg, model)
        xy = {(n["x_mm"], n["y_mm"]) for n in ana["nodes"]}
        self.assertEqual(xy, {(1150.0, 2250.0)})


class TestEngineering(unittest.TestCase):
    def test_g3_engineering_v03(self) -> None:
        _, model, _, _ = _compile(G3_ARCH)
        rep = evaluate_engineering(model)
        self.assertEqual(rep["schema"], "archeng/0.3")
        s = rep["summary"]
        self.assertGreater(s["total_slab_area_m2"], 0)
        self.assertGreater(s["est_max_col_load_kn"], s["est_avg_col_load_kn"])
        self.assertEqual(len(s["tributary_columns"]), 12)
        codes = {f["code"]: f["status"] for f in rep["findings"]}
        self.assertIn("ENG-STR-04", codes)
        self.assertNotIn("ENG-STR-05", codes)  # example footings resized to match tributary demand
        self.assertEqual(s["circuits_assumed_length"], 2)

    def _circuit(self, extra: str) -> dict:
        src = _project(f"    elec_circuit C1 {{ load: 3.5kW; breaker: 25A; phase: R; circuit_type: ac;{extra} }}")
        _, model, _, diags = _compile_src(src)
        self.assertFalse(diags.has_errors(), diags.to_list())
        return evaluate_engineering(model)

    def test_voltage_drop_honours_length(self) -> None:
        short = self._circuit(" length: 10m;")
        self.assertEqual(short["summary"]["voltage_drop_warnings"], 0)
        self.assertEqual(short["summary"]["circuits_assumed_length"], 0)
        long = self._circuit(" length: 90m;")  # ~16.9 A on 4 mm2 -> ~7% drop
        self.assertEqual(long["summary"]["voltage_drop_warnings"], 1)
        assumed = self._circuit("")
        self.assertEqual(assumed["summary"]["circuits_assumed_length"], 1)

    def test_egress_uses_exterior_doors_only(self) -> None:
        walls = (
            "    wall S { start: (0mm, 0mm); end: (40000mm, 0mm); thickness: 230mm; height: 3000mm;@DOOR@ }\n"
            "    wall E { start: (40000mm, 0mm); end: (40000mm, 5000mm); thickness: 230mm; height: 3000mm; }\n"
            "    wall N { start: (40000mm, 5000mm); end: (0mm, 5000mm); thickness: 230mm; height: 3000mm; }\n"
            "    wall W { start: (0mm, 5000mm); end: (0mm, 0mm); thickness: 230mm; height: 3000mm; }\n"
            "    wall I { start: (20000mm, 0mm); end: (20000mm, 5000mm); thickness: 115mm; height: 3000mm;\n"
            "      door DI { offset: 2000mm; width: 900mm; height: 2100mm; } }\n"
            '    room hall { label: "Hall"; origin: (20000mm, 0mm); size: (20000mm, 5000mm); use: living; }'
        )
        # Only an internal door -> no exit on the level.
        _, model, _, diags = _compile_src(_project(walls.replace("@DOOR@", "")))
        self.assertFalse(diags.has_errors(), diags.to_list())
        codes = [f["code"] for f in evaluate_engineering(model)["findings"]]
        self.assertIn("ENG-FIR-05", codes)
        # Exterior door at far west end: hall centroid (30 m, 2.5 m) is ~29.5 m away -> FIR-04.
        door = " door DX { offset: 100mm; width: 1000mm; height: 2100mm; }"
        _, model, _, diags = _compile_src(_project(walls.replace("@DOOR@", door)))
        self.assertFalse(diags.has_errors(), diags.to_list())
        rep = evaluate_engineering(model)
        codes = [f["code"] for f in rep["findings"]]
        self.assertIn("ENG-FIR-04", codes)
        self.assertNotIn("ENG-FIR-05", codes)
        self.assertGreater(rep["summary"]["max_egress_distance_m"], 22.5)


class TestExportsAndImports(unittest.TestCase):
    def test_ifc4_contains_psets(self) -> None:
        _, _, pg, _ = _compile(COURTYARD_ARCH)
        ifc = export_project_ifc(pg)
        self.assertIn("Pset_WallCommon", ifc)
        self.assertIn("Pset_SlabCommon", ifc)
        self.assertIn("IFCRELFILLSELEMENT", ifc)

    def test_multipage_pdf_sheets_paginate_without_truncation(self) -> None:
        _, _, pg, _ = _compile(G3_ARCH)
        pdf = export_drawing_set_pdf(pg, scale_denom=100.0)
        self.assertTrue(pdf.startswith(b"%PDF-1.4"))
        n_rooms = sum(len(l.rooms) for l in pg.levels)
        n_ops = sum(len(w.openings) for l in pg.levels for w in l.walls)
        per = SCHEDULE_ROWS_PER_PAGE
        n_sched = max(1, -(-n_rooms // per), -(-n_ops // per))
        self.assertGreater(n_ops, per, "fixture should need more than one schedule page")
        expected = 1 + len(pg.levels) + n_sched
        self.assertIn(f"/Count {expected}".encode(), pdf)
        text = pdf.decode("latin-1")
        for lvl in pg.levels:
            for r in lvl.rooms:
                self.assertIn(f" {r.name} ", text)
            for w in lvl.walls:
                for op in w.openings:
                    self.assertIn(f" {op.name} ", text)
        self.assertIn("A-SCH2", text)  # index lists the continuation sheet

    def test_boq_csv_export(self) -> None:
        _, model, pg, diags = _compile(COURTYARD_ARCH)
        qrep = compute_quantities(model, pg, diags)
        csv_text = export_boq_csv(qrep)
        self.assertIn("level,category,name,material,unit", csv_text)
        self.assertIn("SUMMARY,known_cost_inr", csv_text)

    def test_dxf_import_produces_valid_arch(self) -> None:
        ents = [
            "0", "LINE", "8", "WALLS", "10", "0", "20", "0", "11", "4000", "21", "0",
            "0", "LWPOLYLINE", "8", "WALLS", "70", "1",
            "10", "0", "20", "0", "10", "0", "20", "3000", "10", "4000", "20", "3000",
        ]
        arch_src = dxf_to_arch(_dxf(ents), "demo_dxf")
        _, _, _, diags = _compile_src(arch_src, "demo_dxf.arch")
        self.assertFalse(diags.has_errors(), diags.to_list())
        self.assertIn("wall W01", arch_src)
        self.assertIn("wall W04", arch_src)

    def test_dxf_insunits_scaling(self) -> None:
        line = ["0", "LINE", "10", "0", "20", "0", "11", "4", "21", "0"]
        self.assertEqual(dxf_unit_scale_mm(_dxf(line, 6)), 1000.0)
        self.assertEqual(dxf_unit_scale_mm(_dxf(line, 1)), 25.4)
        self.assertEqual(dxf_unit_scale_mm(_dxf(line)), 1.0)
        self.assertIn("end: (4000mm, 0mm)", dxf_to_arch(_dxf(line, 6)))  # 4 m
        self.assertIn("end: (1219mm, 0mm)", dxf_to_arch(_dxf(line, 2)))  # 4 ft
        # 4 mm line is below the 50 mm wall threshold when unitless.
        self.assertNotIn("wall W01", dxf_to_arch(_dxf(line)))


class TestRulePack(unittest.TestCase):
    def test_nbc_pack_loads_and_evaluates(self) -> None:
        _, _, pg, _ = _compile(G3_ARCH)
        rep = evaluate_rule_pack(pg, ROOT / "rules" / "india_nbc2016_general.archrule").to_dict()
        text = json.dumps(rep)
        self.assertIn("in-nbc2016-general-residential-screening", text)
        self.assertIn("NBC-GEN-003", text)  # bathroom rule matched real rooms
        self.assertNotIn('"FAIL": 1', text)


class TestToolingIntegration(unittest.TestCase):
    def test_mcp_new_tools_registered_and_callable(self) -> None:
        names = {t["name"] for t in TOOLS}
        for req in ("arch_clash", "arch_engineer", "arch_scenarios", "arch_analytical"):
            self.assertIn(req, names)
        src = G3_ARCH.read_text(encoding="utf-8")
        for tool in ("arch_clash", "arch_engineer", "arch_scenarios", "arch_analytical"):
            self.assertTrue(handle_tool_call(tool, {"source": src})["ok"], tool)

    def test_server_versions_track_package(self) -> None:
        captured: list[dict] = []
        srv = ArchLanguageServer()
        srv._send = captured.append  # type: ignore[method-assign]
        srv.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(captured[0]["result"]["serverInfo"]["version"], __version__)
        src = (ROOT / "src" / "archlang" / "mcp_server.py").read_text(encoding="utf-8")
        self.assertIn('"version": __version__', src)

    def test_lsp_hover_returns_schema_docs(self) -> None:
        captured: list[dict] = []
        srv = ArchLanguageServer()
        srv._send = captured.append  # type: ignore[method-assign]
        srv.docs["file:///test.arch"] = "  wall W01 {\n"
        srv.handle_message({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "textDocument/hover",
            "params": {
                "textDocument": {"uri": "file:///test.arch"},
                "position": {"line": 0, "character": 3},
            },
        })
        self.assertEqual(len(captured), 1)
        val = captured[0]["result"]["contents"]["value"]
        self.assertIn("ArchLang entity `wall`", val)
        self.assertIn("Required:", val)

    def test_cli_watch_once_and_import_dxf(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_main(["watch", str(G3_ARCH), "--once"])
        self.assertEqual(rc, 0)
        self.assertRegex(buf.getvalue(), r"\[watch\] g3_residential_tower\.arch: errors=0 .*clash_errors=0")

        with tempfile.TemporaryDirectory() as td:
            dxf_path = Path(td) / "plan.dxf"
            dxf_path.write_text(_dxf(["0", "LINE", "10", "0", "20", "0", "11", "5", "21", "0"], 6), encoding="utf-8")
            out = Path(td) / "plan.arch"
            with contextlib.redirect_stdout(io.StringIO()):
                rc = cli_main(["import-dxf", str(dxf_path), "-o", str(out)])
            self.assertEqual(rc, 0)
            self.assertIn("end: (5000mm, 0mm)", out.read_text(encoding="utf-8"))

    def test_cli_clash_strict_exit_code(self) -> None:
        src = _project(
            '    room bath1 { label: "Bath"; origin: (0mm, 0mm); size: (2000mm, 2000mm); use: bathroom; }\n'
            "    elec_panel bad_db { origin: (1000mm, 1000mm); panel_type: sub_db; }"
        )
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "wet.arch"
            p.write_text(src, encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as buf:
                self.assertEqual(cli_main(["clash", str(p)]), 0)
                self.assertEqual(cli_main(["clash", str(p), "--strict"]), 3)
            self.assertIn("info", buf.getvalue())

    def test_studio_clash_and_engineer_endpoints(self) -> None:
        server = create_studio_server(G3_ARCH, port=0)
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}"
            with urllib.request.urlopen(f"{base}/api/clash", timeout=30) as r:
                clash = json.loads(r.read())
            with urllib.request.urlopen(f"{base}/api/engineer", timeout=30) as r:
                eng = json.loads(r.read())
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(clash["schema"], "archclash/0.2")
        self.assertEqual(clash["summary"]["errors"], 0)
        self.assertEqual(eng["schema"], "archeng/0.3")
        self.assertTrue(re.match(r"\d+\.\d+\.\d+", __version__))


if __name__ == "__main__":
    unittest.main()
