"""ArchStudio v0.3 — Self-contained offline interactive visual workspace exporter (Spec §8).

Generates a single zero-dependency HTML workspace featuring:
- Left project hierarchy tree (Levels -> Rooms, Walls, Openings, Furniture)
- Center tabbed viewport: 2D Floor Plan (SVG), South Elevation (SVG), and
  Interactive Software-3D Isometric Orbit Preview (zero GPU/CDN required)
- Right Property Inspector + live archpatch/0.1 JSON snippet generator
- Bottom drawer: Quantities/BOQ, Rule Checks (.archrule), and Diagnostics
- Dark & Light theme toggle
"""

from __future__ import annotations

import html
import json
from typing import Any

from .cost import QuantityReport
from .diagnostics import DiagnosticBag
from .export_elevation import export_elevation_svg
from .export_svg import export_level_svg
from .geom2d import ProjectGeom
from .rules import RuleReport


def _build_studio_payload(
    pgeom: ProjectGeom,
    ir: dict[str, Any],
    qrep: QuantityReport,
    rrep: RuleReport,
    diags: DiagnosticBag,
    source_code: str,
) -> dict[str, Any]:
    levels_data = []
    for lvl in pgeom.levels:
        levels_data.append(
            {
                "uid": lvl.uid,
                "name": lvl.name,
                "label": lvl.label,
                "elevation_mm": lvl.elevation_mm,
                "height_mm": lvl.height_mm,
                "plan_svg": export_level_svg(pgeom, lvl, scale_denom=100.0),
                "rooms": [
                    {
                        "uid": r.uid,
                        "name": r.name,
                        "label": r.label,
                        "use": r.use or "other",
                        "area_m2": round(r.area_m2, 3),
                        "bounds": list(r.polygon.bounds),
                    }
                    for r in lvl.rooms
                ],
                "walls": [
                    {
                        "uid": w.uid,
                        "name": w.name,
                        "path": w.qualified_path,
                        "start": list(w.start_mm),
                        "end": list(w.end_mm),
                        "length_mm": round(w.length_mm, 1),
                        "thickness_mm": w.thickness_mm,
                        "height_mm": w.height_mm,
                        "material": w.material or "unspecified",
                        "openings": [
                            {
                                "uid": o.uid,
                                "kind": o.kind,
                                "name": o.name,
                                "offset_mm": o.offset_mm,
                                "width_mm": o.width_mm,
                                "height_mm": o.height_mm,
                                "sill_mm": o.sill_mm,
                            }
                            for o in w.openings
                        ],
                    }
                    for w in lvl.walls
                ],
                "furniture": [
                    {
                        "uid": f.uid,
                        "name": f.name,
                        "asset": f.asset,
                        "origin": list(f.origin_mm),
                        "size": list(f.size_mm),
                        "height_mm": f.height_mm,
                    }
                    for f in lvl.furniture
                ],
            }
        )

    return {
        "project": pgeom.project_name,
        "label": pgeom.project_label,
        "revision_id": ir.get("revision_id", ""),
        "semantic_hash": ir.get("semantic_hash", ""),
        "elevation_svg": export_elevation_svg(pgeom, direction="south", scale_denom=100.0),
        "levels": levels_data,
        "quantities": qrep.to_dict(),
        "rules": rrep.to_dict(),
        "diagnostics": diags.to_list(),
        "source": source_code,
    }


def export_studio_html(
    pgeom: ProjectGeom,
    ir: dict[str, Any],
    qrep: QuantityReport,
    rrep: RuleReport,
    diags: DiagnosticBag,
    source_code: str,
) -> str:
    payload = _build_studio_payload(pgeom, ir, qrep, rrep, diags, source_code)
    payload_json = json.dumps(payload).replace("</", "<\\/")
    title = html.escape(f"ArchStudio v0.3 — {pgeom.project_label}")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
  :root {{
    --bg: #0f172a; --panel: #1e293b; --panel2: #162033; --border: #334155;
    --text: #f1f5f9; --muted: #94a3b8; --accent: #38bdf8; --pass: #22c55e;
    --warn: #f59e0b; --fail: #ef4444;
  }}
  body.light {{
    --bg: #f8fafc; --panel: #ffffff; --panel2: #f1f5f9; --border: #cbd5e1;
    --text: #0f172a; --muted: #475569; --accent: #0284c7;
  }}
  * {{ box-sizing: border-box; }}
  html, body {{ margin: 0; padding: 0; height: 100%; background: var(--bg); color: var(--text); font-family: system-ui, -apple-system, sans-serif; font-size: 13px; }}
  .app {{ display: grid; grid-template-rows: 44px 1fr 220px; height: 100vh; }}
  header {{ display: flex; align-items: center; justify-content: space-between; padding: 0 14px; background: var(--panel); border-bottom: 1px solid var(--border); }}
  .brand {{ font-weight: 700; letter-spacing: 0.02em; }}
  .badge {{ font-family: monospace; font-size: 11px; padding: 2px 7px; border-radius: 4px; background: var(--panel2); border: 1px solid var(--border); color: var(--accent); }}
  .tabs {{ display: flex; gap: 6px; }}
  button {{ background: var(--panel2); color: var(--text); border: 1px solid var(--border); border-radius: 5px; padding: 5px 10px; cursor: pointer; font-size: 12px; }}
  button.active {{ background: var(--accent); color: #0f172a; border-color: var(--accent); font-weight: 600; }}
  .main {{ display: grid; grid-template-columns: 240px 1fr 280px; min-height: 0; }}
  aside {{ background: var(--panel); overflow: auto; padding: 10px; }}
  aside.left {{ border-right: 1px solid var(--border); }}
  aside.right {{ border-left: 1px solid var(--border); }}
  .viewport {{ position: relative; background: var(--panel2); overflow: auto; display: flex; align-items: center; justify-content: center; padding: 16px; }}
  .viewport svg {{ max-width: 100%; max-height: 100%; background: #ffffff; border-radius: 6px; box-shadow: 0 8px 24px rgba(0,0,0,0.28); }}
  canvas#iso3d {{ background: #0b1220; border-radius: 6px; cursor: grab; max-width: 100%; max-height: 100%; }}
  .tree-group {{ font-weight: 700; margin: 10px 0 4px; color: var(--muted); font-size: 11px; text-transform: uppercase; }}
  .tree-item {{ padding: 4px 8px; border-radius: 4px; cursor: pointer; display: flex; justify-content: space-between; }}
  .tree-item:hover, .tree-item.sel {{ background: rgba(56,189,248,0.16); color: var(--accent); }}
  .prop-row {{ display: flex; justify-content: space-between; padding: 5px 0; border-bottom: 1px solid var(--border); gap: 8px; }}
  .prop-k {{ color: var(--muted); }}
  .prop-v {{ font-family: monospace; text-align: right; }}
  pre.code {{ background: var(--panel2); border: 1px solid var(--border); padding: 8px; border-radius: 4px; overflow: auto; font-size: 11px; max-height: 200px; }}
  .drawer {{ background: var(--panel); border-top: 1px solid var(--border); display: flex; flex-direction: column; min-height: 0; }}
  .drawer-head {{ display: flex; gap: 6px; padding: 6px 10px; border-bottom: 1px solid var(--border); }}
  .drawer-body {{ overflow: auto; padding: 8px 12px; flex: 1; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
  th, td {{ text-align: left; padding: 5px 8px; border-bottom: 1px solid var(--border); }}
  th {{ color: var(--muted); font-weight: 600; }}
  .pill {{ padding: 1px 6px; border-radius: 3px; font-size: 11px; font-weight: 700; }}
  .PASS {{ background: rgba(34,197,94,0.2); color: var(--pass); }}
  .FAIL {{ background: rgba(239,68,68,0.2); color: var(--fail); }}
  .MANUAL_REVIEW, .UNKNOWN {{ background: rgba(245,158,11,0.2); color: var(--warn); }}
</style>
</head>
<body>
<div class="app">
  <header>
    <div style="display:flex;align-items:center;gap:10px;">
      <span class="brand">ArchStudio v0.3</span>
      <span id="projTitle" style="color:var(--muted);"></span>
      <span id="revBadge" class="badge"></span>
    </div>
    <div class="tabs">
      <button id="tabPlan" class="active" onclick="setView('plan')">2D Plan</button>
      <button id="tabElev" onclick="setView('elev')">Elevation</button>
      <button id="tab3d" onclick="setView('3d')">3D Orbit</button>
      <button id="tabSrc" onclick="setView('src')">Source</button>
      <button onclick="document.body.classList.toggle('light')">Theme</button>
    </div>
  </header>

  <div class="main">
    <aside class="left">
      <div style="font-weight:700;margin-bottom:6px;">Project Hierarchy</div>
      <select id="levelSel" style="width:100%;margin-bottom:8px;padding:4px;background:var(--panel2);color:var(--text);border:1px solid var(--border);border-radius:4px;"></select>
      <div id="tree"></div>
    </aside>
    <main class="viewport" id="viewport"></main>
    <aside class="right">
      <div style="font-weight:700;margin-bottom:8px;">Property Inspector</div>
      <div id="inspector"><div style="color:var(--muted);">Select a room, wall, opening, or furniture item from the hierarchy.</div></div>
    </aside>
  </div>

  <section class="drawer">
    <div class="drawer-head">
      <button id="dBoq" class="active" onclick="setDrawer('boq')">Quantities / BOQ</button>
      <button id="dRules" onclick="setDrawer('rules')">Rule Checks</button>
      <button id="dDiag" onclick="setDrawer('diag')">Diagnostics</button>
    </div>
    <div class="drawer-body" id="drawerBody"></div>
  </section>
</div>

<script>
const DATA = {payload_json};
let curLevel = 0, curView = 'plan', curDrawer = 'boq', yaw = 0.65, pitch = 0.55;

document.getElementById('projTitle').textContent = DATA.label;
document.getElementById('revBadge').textContent = DATA.revision_id;

const levelSel = document.getElementById('levelSel');
DATA.levels.forEach((l, i) => {{
  const opt = document.createElement('option');
  opt.value = i; opt.textContent = l.label + ' (+' + (l.elevation_mm/1000).toFixed(2) + 'm)';
  levelSel.appendChild(opt);
}});
levelSel.onchange = () => {{ curLevel = +levelSel.value; renderTree(); renderViewport(); }};

function renderTree() {{
  const lvl = DATA.levels[curLevel];
  const el = document.getElementById('tree');
  el.innerHTML = '';
  const addGroup = (title, items, kind) => {{
    if (!items.length) return;
    const h = document.createElement('div'); h.className = 'tree-group'; h.textContent = title; el.appendChild(h);
    items.forEach(it => {{
      const row = document.createElement('div'); row.className = 'tree-item';
      row.innerHTML = `<span>${{it.name}}</span><span style="color:var(--muted);font-size:11px;">${{kind}}</span>`;
      row.onclick = () => {{
        document.querySelectorAll('.tree-item').forEach(n => n.classList.remove('sel'));
        row.classList.add('sel');
        inspectItem(kind, it);
      }};
      el.appendChild(row);
    }});
  }};
  addGroup('Rooms', lvl.rooms, 'room');
  addGroup('Walls', lvl.walls, 'wall');
  const openings = lvl.walls.flatMap(w => w.openings.map(o => ({{...o, host: w.path}})));
  addGroup('Openings', openings, 'opening');
  addGroup('Furniture', lvl.furniture, 'furniture');
}}

function inspectItem(kind, it) {{
  const box = document.getElementById('inspector');
  const rows = Object.entries(it).filter(([k]) => !['openings','bounds','plan_svg'].includes(k))
    .map(([k,v]) => `<div class="prop-row"><span class="prop-k">${{k}}</span><span class="prop-v">${{Array.isArray(v)?v.join(', '):v}}</span></div>`).join('');
  let patchHtml = '';
  if (kind === 'opening') {{
    const p = JSON.stringify({{schema:'archpatch/0.1',base_revision:DATA.revision_id,ops:[{{op:'set',target:it.host+'.'+it.name,key:'width',value:{{number:it.width_mm+100,unit:'mm'}}}}]}}, null, 2);
    patchHtml = `<div style="margin-top:10px;font-weight:700;">Sample archpatch/0.1</div><pre class="code">${{p}}</pre>`;
  }}
  box.innerHTML = rows + patchHtml;
}}

function setView(v) {{
  curView = v;
  ['Plan','Elev','3d','Src'].forEach(k => document.getElementById('tab'+k).classList.remove('active'));
  const map = {{plan:'tabPlan', elev:'tabElev', '3d':'tab3d', src:'tabSrc'}};
  document.getElementById(map[v]).classList.add('active');
  renderViewport();
}}

function renderViewport() {{
  const vp = document.getElementById('viewport');
  const lvl = DATA.levels[curLevel];
  if (curView === 'plan') {{ vp.innerHTML = lvl.plan_svg; }}
  else if (curView === 'elev') {{ vp.innerHTML = DATA.elevation_svg; }}
  else if (curView === 'src') {{ vp.innerHTML = `<pre class="code" style="width:100%;height:100%;max-height:none;">${{DATA.source.replace(/</g,'&lt;')}}</pre>`; }}
  else {{
    vp.innerHTML = '<canvas id="iso3d" width="760" height="440"></canvas>';
    init3D(document.getElementById('iso3d'));
  }}
}}

function init3D(canvas) {{
  const ctx = canvas.getContext('2d');
  let drag = false, lx = 0, ly = 0;
  canvas.onmousedown = e => {{ drag = true; lx = e.clientX; ly = e.clientY; }};
  window.onmouseup = () => drag = false;
  window.onmousemove = e => {{ if (!drag) return; yaw += (e.clientX - lx)*0.01; pitch = Math.max(0.1, Math.min(1.4, pitch + (e.clientY - ly)*0.01)); lx = e.clientX; ly = e.clientY; draw(); }};
  function proj(x, y, z) {{
    const cx = x/1000 - 5, cy = y/1000 - 4, cz = z/1000 - 1.5;
    const rx = cx*Math.cos(yaw) - cy*Math.sin(yaw);
    const ry = cx*Math.sin(yaw) + cy*Math.cos(yaw);
    const rz = cz*Math.cos(pitch) + ry*Math.sin(pitch);
    const scale = 38;
    return [canvas.width/2 + rx*scale, canvas.height/2 - rz*scale];
  }}
  function draw() {{
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.strokeStyle = '#38bdf8'; ctx.lineWidth = 1.4;
    DATA.levels.forEach(lvl => {{
      const z0 = lvl.elevation_mm, z1 = z0 + lvl.height_mm;
      lvl.walls.forEach(w => {{
        const [x1,y1] = w.start, [x2,y2] = w.end;
        const a = proj(x1,y1,z0), b = proj(x2,y2,z0), c = proj(x2,y2,z1), d = proj(x1,y1,z1);
        ctx.fillStyle = 'rgba(56,189,248,0.10)';
        ctx.beginPath(); ctx.moveTo(...a); ctx.lineTo(...b); ctx.lineTo(...c); ctx.lineTo(...d); ctx.closePath(); ctx.fill(); ctx.stroke();
      }});
    }});
    ctx.fillStyle = '#94a3b8'; ctx.font = '12px sans-serif';
    ctx.fillText('Drag to orbit 3D wireframe (offline CPU Canvas preview)', 14, 22);
  }}
  draw();
}}

function setDrawer(d) {{
  curDrawer = d;
  ['dBoq','dRules','dDiag'].forEach(k => document.getElementById(k).classList.remove('active'));
  document.getElementById({{boq:'dBoq', rules:'dRules', diag:'dDiag'}}[d]).classList.add('active');
  renderDrawer();
}}

function renderDrawer() {{
  const el = document.getElementById('drawerBody');
  if (curDrawer === 'boq') {{
    const s = DATA.quantities.summary;
    const rows = DATA.quantities.lines.map(l => `<tr><td>${{l.category}}</td><td>${{l.name}}</td><td>${{l.level}}</td><td>${{l.net_qty}} ${{l.unit}}</td><td>${{l.rate_status}}</td><td>${{l.formula}}</td></tr>`).join('');
    el.innerHTML = `<div style="margin-bottom:6px;color:var(--muted);">Rooms: <b>${{s.total_room_net_area_m2}} m²</b> | Walls Net: <b>${{s.total_wall_net_m3}} m³</b> | Doors: <b>${{s.total_door_count}}</b> | Windows: <b>${{s.total_window_count}}</b></div><table><thead><tr><th>Category</th><th>Item</th><th>Level</th><th>Net Qty</th><th>Rate</th><th>Formula Audit</th></tr></thead><tbody>${{rows}}</tbody></table>`;
  }} else if (curDrawer === 'rules') {{
    const r = DATA.rules;
    const rows = r.outcomes.map(o => `<tr><td>${{o.rule_id}}</td><td><span class="pill ${{o.status}}">${{o.status}}</span></td><td>${{o.target}}</td><td>${{o.title}}</td><td>${{o.detail}}</td></tr>`).join('');
    el.innerHTML = `<div style="margin-bottom:6px;color:var(--warn);">${{r.jurisdiction}} — ${{r.disclaimer}}</div><table><thead><tr><th>ID</th><th>Status</th><th>Target</th><th>Rule</th><th>Detail</th></tr></thead><tbody>${{rows}}</tbody></table>`;
  }} else {{
    if (!DATA.diagnostics.length) {{ el.innerHTML = '<div style="color:var(--pass);">No diagnostics — model is clean.</div>'; return; }}
    const rows = DATA.diagnostics.map(d => `<tr><td>${{d.code}}</td><td>${{d.severity}}</td><td>${{d.message}}</td></tr>`).join('');
    el.innerHTML = `<table><thead><tr><th>Code</th><th>Severity</th><th>Message</th></tr></thead><tbody>${{rows}}</tbody></table>`;
  }}
}}

renderTree(); renderViewport(); renderDrawer();
</script>
</body>
</html>
"""
