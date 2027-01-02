"""Live-editable local ArchStudio HTTP/JSON server (Spec §8, §9).

Provides a zero-dependency local server backed by `ArchSession` so visual edits
and property changes commit real `archpatch/0.1` transactions with undo/redo,
atomic file save, and live plan/elevation/section/BOQ refresh.
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from .cost import compute_quantities
from .diagnostics import DiagnosticBag
from .export_elevation import export_elevation_svg
from .export_section import export_section_svg
from .export_svg import export_level_svg
from .geom2d import build_geometry
from .ir import build_ir
from .parser import parse_source
from .rules import evaluate_rule_pack
from .sdk import ArchSession
from .sema import SemanticAnalyzer
from .studio import export_studio_html


def _snapshot_payload(session: ArchSession) -> dict[str, Any]:
    diags = DiagnosticBag()
    doc = parse_source(session.source, session.filename, diags)
    model = SemanticAnalyzer(doc, diags).analyze()
    pgeoms = build_geometry(model, diags)
    ir = build_ir(model)
    out: dict[str, Any] = {
        "revision_id": ir["revision_id"],
        "semantic_hash": ir["semantic_hash"],
        "source": session.source,
        "diagnostics": diags.to_list(),
        "can_undo": len(session._history) > 0,
    }
    if pgeoms:
        pg = pgeoms[0]
        qrep = compute_quantities(model, pg, diags)
        rrep = evaluate_rule_pack(pg)
        out["quantities"] = qrep.to_dict()
        out["rules"] = rrep.to_dict()
        out["levels"] = [
            {
                "name": lvl.name,
                "label": lvl.label,
                "plan_svg": export_level_svg(pg, lvl),
            }
            for lvl in pg.levels
        ]
        out["elevation_svg"] = export_elevation_svg(pg, direction="south")
        out["section_svg"] = export_section_svg(pg, axis="y")
    return out


def create_studio_server(arch_file: Path, host: str = "127.0.0.1", port: int = 8765) -> HTTPServer:
    """Create a local HTTPServer serving the live ArchStudio workspace and patch API."""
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

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def log_message(self, format: str, *args: Any) -> None:
            return  # keep CLI output clean

        def do_GET(self) -> None:
            if self.path == "/api/model":
                self._send_json(200, _snapshot_payload(session))
                return
            if self.path == "/api/clash":
                from .clash import detect_clashes
                diags = DiagnosticBag()
                doc = parse_source(session.source, session.filename, diags)
                model = SemanticAnalyzer(doc, diags).analyze()
                pgeoms = build_geometry(model, diags)
                if not pgeoms:
                    self._send_json(400, {"ok": False, "diagnostics": diags.to_list()})
                    return
                self._send_json(200, detect_clashes(pgeoms[0], model))
                return
            if self.path == "/api/engineer":
                from .engineering import evaluate_engineering
                diags = DiagnosticBag()
                doc = parse_source(session.source, session.filename, diags)
                model = SemanticAnalyzer(doc, diags).analyze()
                self._send_json(200, evaluate_engineering(model))
                return
            if self.path in ("/", "/index.html"):
                diags = DiagnosticBag()
                doc = parse_source(session.source, session.filename, diags)
                model = SemanticAnalyzer(doc, diags).analyze()
                pg = build_geometry(model, diags)[0]
                ir = build_ir(model)
                qrep = compute_quantities(model, pg, diags)
                rrep = evaluate_rule_pack(pg)
                html_str = export_studio_html(pg, ir, qrep, rrep, diags, session.source)
                live_bar = """
<div id="live-patch-bar" style="position:fixed;bottom:0;left:0;right:0;background:#0f172a;color:#e2e8f0;padding:8px 14px;display:flex;gap:8px;align-items:center;font:12px system-ui,sans-serif;border-top:1px solid #334155;z-index:9999;flex-wrap:wrap;">
  <strong>Live Edit</strong>
  <span id="lp-rev" style="color:#94a3b8;">rev: ...</span>
  <select id="lp-pick" onchange="lpPick()" style="max-width:200px;padding:4px;background:#1e293b;color:#f8fafc;border:1px solid #475569;border-radius:4px;">
    <option value="">Pick element...</option>
  </select>
  <input id="lp-target" placeholder="target (e.g. ground.W01.D01)" style="width:180px;padding:4px;background:#1e293b;color:#f8fafc;border:1px solid #475569;border-radius:4px;"/>
  <input id="lp-key" placeholder="key (e.g. width)" style="width:95px;padding:4px;background:#1e293b;color:#f8fafc;border:1px solid #475569;border-radius:4px;"/>
  <input id="lp-num" placeholder="number" style="width:75px;padding:4px;background:#1e293b;color:#f8fafc;border:1px solid #475569;border-radius:4px;"/>
  <input id="lp-unit" value="mm" style="width:48px;padding:4px;background:#1e293b;color:#f8fafc;border:1px solid #475569;border-radius:4px;"/>
  <button onclick="lpRun('preview')" style="padding:4px 10px;background:#334155;color:#fff;border:none;border-radius:4px;cursor:pointer;">Preview</button>
  <button onclick="lpRun('apply')" style="padding:4px 10px;background:#0284c7;color:#fff;border:none;border-radius:4px;cursor:pointer;">Apply</button>
  <button onclick="lpUndo()" style="padding:4px 10px;background:#475569;color:#fff;border:none;border-radius:4px;cursor:pointer;">Undo</button>
  <span id="lp-msg" style="margin-left:auto;color:#38bdf8;"></span>
</div>
<script>
let LP_REV = "";
async function lpSync(){
  const r = await fetch('/api/model'); const m = await r.json();
  LP_REV = m.revision_id;
  document.getElementById('lp-rev').textContent = 'rev: ' + LP_REV;
  const sel = document.getElementById('lp-pick');
  sel.innerHTML = '<option value="">Pick element...</option>';
  for (const line of (m.quantities?.lines || [])) {
    if (line.category === 'door' || line.category === 'window' || line.category === 'wall') {
      const opt = document.createElement('option');
      const target = line.level + '.' + line.name;
      opt.value = JSON.stringify({target, key: line.category === 'wall' ? 'height' : 'width'});
      opt.textContent = '[' + line.category + '] ' + target;
      sel.appendChild(opt);
    }
  }
}
function lpPick(){
  const v = document.getElementById('lp-pick').value;
  if (!v) return;
  const obj = JSON.parse(v);
  document.getElementById('lp-target').value = obj.target;
  document.getElementById('lp-key').value = obj.key;
}
async function lpRun(mode){
  const patch = {schema:'archpatch/0.1', base_revision:LP_REV, ops:[{
    op:'set',
    target:document.getElementById('lp-target').value.trim(),
    key:document.getElementById('lp-key').value.trim(),
    value:{number:Number(document.getElementById('lp-num').value), unit:document.getElementById('lp-unit').value.trim()}
  }]};
  const r = await fetch('/api/patch/' + mode, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(patch)});
  const d = await r.json();
  document.getElementById('lp-msg').textContent = d.ok ? (mode === 'apply' ? 'Applied! Reloading...' : 'Valid diff') : ((d.diagnostics||[])[0]?.message || 'Rejected');
  if (d.ok && mode === 'apply') location.reload();
}
async function lpUndo(){
  const r = await fetch('/api/undo', {method:'POST', body:'{}'});
  const d = await r.json();
  if (d.ok) location.reload();
}
lpSync();
</script>
"""
                html_str = html_str.replace("</body>", live_bar + "</body>")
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
                res = session.preview_patch(self._read_json())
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
                res = session.commit_patch(self._read_json())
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
            if self.path == "/api/undo":
                undone = session.undo()
                if undone:
                    arch_file.write_text(session.source, encoding="utf-8")
                self._send_json(200, {"ok": undone, "model": _snapshot_payload(session)})
                return
            self._send_json(404, {"error": "Not found"})

    return HTTPServer((host, port), Handler)
