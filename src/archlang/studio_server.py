"""Live-editable local ArchStudio HTTP/JSON server (Spec §8, §9).

Provides a zero-dependency local server backed by `ArchSession` so 2D SVG
drag-to-patch edits, Compact Patch (`<= 40` tokens) commands, JSON patches,
1-click Auto-Fix Clashes, and undo transactions commit atomically to disk.
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from .clash import detect_clashes
from .climate import evaluate_climate_envelope
from .cost import compute_quantities
from .cost_is1200 import compute_is1200_boq
from .diagnostics import DiagnosticBag
from .egress import evaluate_project_egress
from .engineering import evaluate_engineering
from .fea import run_space_frame_fea
from .geom2d import build_geometry
from .ir import build_ir
from .parser import parse_source
from .rules import evaluate_rule_pack
from .rust_bridge import get_wasm_bytes
from .sdk import ArchSession
from .sema import SemanticAnalyzer
from .studio import _build_studio_payload, export_studio_html


def _snapshot_payload(session: ArchSession) -> dict[str, Any]:
    diags = DiagnosticBag()
    doc = parse_source(session.source, session.filename, diags)
    model = SemanticAnalyzer(doc, diags).analyze()
    pgeoms = build_geometry(model, diags)
    ir = build_ir(model)
    if pgeoms:
        pg = pgeoms[0]
        qrep = compute_quantities(model, pg, diags)
        rrep = evaluate_rule_pack(pg)
        snap = _build_studio_payload(pg, ir, qrep, rrep, diags, session.source, model=model)
        snap["can_undo"] = len(session._history) > 1
        return snap
    return {
        "revision_id": ir["revision_id"],
        "semantic_hash": ir["semantic_hash"],
        "source": session.source,
        "diagnostics": diags.to_list(),
        "can_undo": len(session._history) > 1,
    }


def _extract_patch_input(body_obj: Any) -> dict[str, Any] | str:
    if isinstance(body_obj, str):
        return body_obj
    if isinstance(body_obj, dict) and "compact" in body_obj and isinstance(body_obj["compact"], str):
        return body_obj["compact"]
    return body_obj


def create_studio_server(arch_file: Path, host: str = "127.0.0.1", port: int = 8765) -> HTTPServer:
    """Create a local HTTPServer serving the live ArchStudio workspace and patch/analysis APIs."""
    source = arch_file.read_text(encoding="utf-8")
    session = ArchSession(source, str(arch_file))

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_payload(self) -> Any:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            ctype = self.headers.get("Content-Type", "")
            text = raw.decode("utf-8")
            if "text/plain" in ctype:
                return text
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return text

        def log_message(self, format: str, *args: Any) -> None:
            return  # keep CLI output clean

        def do_GET(self) -> None:
            if self.path == "/api/model":
                self._send_json(200, _snapshot_payload(session))
                return
            if self.path == "/api/wasm":
                wasm_bytes = get_wasm_bytes()
                if wasm_bytes is None:
                    self._send_json(404, {"error": "WASM binary not built"})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/wasm")
                self.send_header("Content-Length", str(len(wasm_bytes)))
                self.end_headers()
                self.wfile.write(wasm_bytes)
                return
            if self.path == "/api/clash":
                if not session.pgeoms:
                    self._send_json(400, {"ok": False, "diagnostics": session.diags.to_list()})
                    return
                self._send_json(200, detect_clashes(session.pgeoms[0], session.model))
                return
            if self.path == "/api/engineer":
                if session.model is None:
                    self._send_json(400, {"ok": False, "diagnostics": session.diags.to_list()})
                    return
                self._send_json(200, evaluate_engineering(session.model))
                return
            if self.path == "/api/egress":
                if not session.pgeoms:
                    self._send_json(400, {"ok": False})
                    return
                self._send_json(200, evaluate_project_egress(session.pgeoms[0]))
                return
            if self.path == "/api/fea":
                if not session.pgeoms:
                    self._send_json(400, {"ok": False})
                    return
                self._send_json(200, run_space_frame_fea(session.pgeoms[0], model=session.model))
                return
            if self.path == "/api/climate":
                if not session.pgeoms:
                    self._send_json(400, {"ok": False})
                    return
                self._send_json(200, evaluate_climate_envelope(session.pgeoms[0]))
                return
            if self.path == "/api/boq-is1200":
                if not session.pgeoms or session.model is None:
                    self._send_json(400, {"ok": False})
                    return
                self._send_json(200, compute_is1200_boq(session.model, session.pgeoms[0]).to_dict())
                return
            if self.path in ("/", "/index.html"):
                diags = DiagnosticBag()
                doc = parse_source(session.source, session.filename, diags)
                model = SemanticAnalyzer(doc, diags).analyze()
                pg = build_geometry(model, diags)[0]
                ir = build_ir(model)
                qrep = compute_quantities(model, pg, diags)
                rrep = evaluate_rule_pack(pg)
                html_str = export_studio_html(pg, ir, qrep, rrep, diags, session.source, model=model)
                body = html_str.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            if self.path == "/api/patch/preview":
                patch_in = _extract_patch_input(self._read_payload())
                res = session.preview_patch(patch_in)
                self._send_json(
                    200 if res.ok else 400,
                    {
                        "ok": res.ok,
                        "base_revision": res.base_revision,
                        "new_revision": res.new_revision,
                        "diff": res.diff,
                        "diagnostics": res.diagnostics.to_list(),
                    },
                )
                return
            if self.path == "/api/patch/apply":
                patch_in = _extract_patch_input(self._read_payload())
                res = session.commit_patch(patch_in)
                if not res.ok:
                    self._send_json(
                        409,
                        {
                            "ok": False,
                            "diagnostics": res.diagnostics.to_list(),
                        },
                    )
                    return
                arch_file.write_text(session.source, encoding="utf-8")
                self._send_json(200, {"ok": True, "diff": res.diff, "model": _snapshot_payload(session)})
                return
            if self.path == "/api/autofix":
                fix_rep = session.auto_fix()
                if fix_rep.applied_patches:
                    arch_file.write_text(session.source, encoding="utf-8")
                self._send_json(200, {**fix_rep.to_dict(), "model": _snapshot_payload(session)})
                return
            if self.path == "/api/undo":
                undone = session.undo()
                if undone:
                    arch_file.write_text(session.source, encoding="utf-8")
                self._send_json(200, {"ok": undone, "model": _snapshot_payload(session)})
                return
            self._send_json(404, {"error": "Not found"})

    return HTTPServer((host, port), Handler)
