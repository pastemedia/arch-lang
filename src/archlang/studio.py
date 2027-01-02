"""ArchStudio v1.0 (ArchStudio v0.3 compatible) — Bidirectional WASM & Drag-to-Patch Workspace (Spec §8).

Generates a single zero-dependency offline-capable HTML workspace featuring:
- Embedded compiled Rust WebAssembly kernel (`arch_core.wasm`) for sub-10ms in-browser
  syntax/semantic validation, canonical formatting, 2.5D clash checks, and Compact Patching
- Bidirectional 2D Floor Plan SVG with pointer-captured Drag-to-Patch (50 mm grid snap),
  visual clash overlays, 1-click Auto-Fix Clashes, and architectural layer toggles
- South Elevation SVG, Cross-Section SVG, and Shaded Solid 3D Isometric Viewport (`#iso3d`)
  with interactive X / Y / Z Section-Box clipping sliders
- Right Property Inspector with accessible non-drag form controls + 17-token Compact Patch editor
- Bottom engineering drawer: Quantities/BOQ, Clashes & Walking Egress, 3D FEA & Climate RETV,
  Rule Checks (.archrule), and Diagnostics
- Standards-compliant `color-scheme` / `light-dark()` theme override with zero FOUC
"""

from __future__ import annotations

import html
import json
from typing import Any, Optional

from .clash import detect_clashes
from .climate import evaluate_climate_envelope
from .cost import QuantityReport
from .diagnostics import DiagnosticBag
from .egress import evaluate_project_egress
from .export_elevation import export_elevation_svg
from .export_section import export_section_svg
from .export_svg import export_level_svg
from .fea import run_space_frame_fea
from .geom2d import ProjectGeom
from .rules import RuleReport
from .rust_bridge import get_wasm_base64
from .sema import SemanticModel


def _build_studio_payload(
    pgeom: ProjectGeom,
    ir: dict[str, Any],
    qrep: QuantityReport,
    rrep: RuleReport,
    diags: DiagnosticBag,
    source_code: str,
    model: Optional[SemanticModel] = None,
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
                "bounds_mm": list(lvl.bounds_mm),
                "plan_svg": export_level_svg(pgeom, lvl, scale_denom=100.0),
                "slabs": [
                    {
                        "uid": s.uid,
                        "name": s.name,
                        "thickness_mm": s.thickness_mm,
                        "area_m2": round(s.area_m2, 2),
                        "exterior": [[round(x, 1), round(y, 1)] for x, y in list(s.polygon.exterior.coords)[:-1]],
                        "holes": [
                            [[round(x, 1), round(y, 1)] for x, y in list(h.coords)[:-1]]
                            for h in s.polygon.interiors
                        ],
                    }
                    for s in lvl.slabs
                ],
                "columns": [
                    {
                        "uid": c.uid,
                        "name": c.name,
                        "origin": [round(c.origin_mm[0], 1), round(c.origin_mm[1], 1)],
                        "size": [round(c.size_mm[0], 1), round(c.size_mm[1], 1)],
                        "height_mm": c.height_mm,
                    }
                    for c in lvl.columns
                ],
                "beams": [
                    {
                        "uid": b.uid,
                        "name": b.name,
                        "start": [round(b.start_mm[0], 1), round(b.start_mm[1], 1)],
                        "end": [round(b.end_mm[0], 1), round(b.end_mm[1], 1)],
                        "width_mm": b.width_mm,
                        "depth_mm": b.depth_mm,
                        "elevation_mm": b.elevation_mm,
                    }
                    for b in lvl.beams
                ],
                "stairs": [
                    {
                        "uid": st.uid,
                        "name": st.name,
                        "origin": [round(st.origin_mm[0], 1), round(st.origin_mm[1], 1)],
                        "width_mm": st.width_mm,
                        "rise_mm": st.rise_mm,
                        "run_mm": st.run_mm,
                        "steps": st.steps,
                        "rotation_deg": st.rotation_deg,
                    }
                    for st in lvl.stairs
                ],
                "rooms": [
                    {
                        "uid": r.uid,
                        "name": r.name,
                        "label": r.label,
                        "use": r.use or "other",
                        "area_m2": round(r.area_m2, 3),
                        "bounds": [round(v, 1) for v in r.polygon.bounds],
                    }
                    for r in lvl.rooms
                ],
                "walls": [
                    {
                        "uid": w.uid,
                        "name": w.name,
                        "path": w.qualified_path,
                        "start": [round(w.start_mm[0], 1), round(w.start_mm[1], 1)],
                        "end": [round(w.end_mm[0], 1), round(w.end_mm[1], 1)],
                        "length_mm": round(w.length_mm, 1),
                        "thickness_mm": w.thickness_mm,
                        "height_mm": w.height_mm,
                        "material": w.material or "unspecified",
                        "openings": [
                            {
                                "uid": o.uid,
                                "kind": o.kind,
                                "name": o.name,
                                "offset_mm": round(o.offset_mm, 1),
                                "width_mm": round(o.width_mm, 1),
                                "height_mm": round(o.height_mm, 1),
                                "sill_mm": round(o.sill_mm, 1),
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
                        "origin": [round(f.origin_mm[0], 1), round(f.origin_mm[1], 1)],
                        "size": [round(f.size_mm[0], 1), round(f.size_mm[1], 1)],
                        "height_mm": f.height_mm,
                    }
                    for f in lvl.furniture
                ],
            }
        )

    clashes = detect_clashes(pgeom, model)
    egress = evaluate_project_egress(pgeom)
    climate = evaluate_climate_envelope(pgeom)
    has_frame = any(l.columns and l.beams for l in pgeom.levels)
    fea_summary = None
    if has_frame:
        try:
            fea_res = run_space_frame_fea(pgeom, model=model, seismic_zone="V")
            if fea_res.get("ok"):
                fea_summary = fea_res.get("summary")
        except Exception:
            fea_summary = None

    return {
        "project": pgeom.project_name,
        "label": pgeom.project_label,
        "revision_id": ir.get("revision_id", ""),
        "semantic_hash": ir.get("semantic_hash", ""),
        "elevation_svg": export_elevation_svg(pgeom, direction="south", scale_denom=100.0),
        "section_svg": export_section_svg(pgeom, axis="y", scale_denom=100.0),
        "levels": levels_data,
        "quantities": qrep.to_dict(),
        "rules": rrep.to_dict(),
        "clashes": clashes,
        "egress": egress,
        "climate": climate,
        "fea_summary": fea_summary,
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
    *,
    model: Optional[SemanticModel] = None,
    embed_wasm: bool = True,
) -> str:
    payload = _build_studio_payload(pgeom, ir, qrep, rrep, diags, source_code, model=model)
    payload_json = json.dumps(payload).replace("</", "<\\/")
    wasm_b64 = (get_wasm_base64() or "") if embed_wasm else ""
    title = html.escape(f"ArchStudio v1.0 (ArchStudio v0.3) — {pgeom.project_label}")

    return f"""<!DOCTYPE html>
<html lang="en" data-studio-compat="ArchStudio v0.3">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<script>
try {{
  const s = localStorage.getItem("archstudio-color-scheme");
  if (s === "light" || s === "dark") document.querySelector('meta[name="color-scheme"]').content = s;
}} catch (_) {{}}
</script>
<title>{title}</title>
<style>
  :root {{
    color-scheme: light dark;
    --brand-color: light-dark(#0284c7, #38bdf8);
    --bg: light-dark(#f8fafc, #0f172a);
    --panel: light-dark(#ffffff, #1e293b);
    --panel2: light-dark(#f1f5f9, #162033);
    --border: light-dark(#cbd5e1, #334155);
    --text: light-dark(#0f172a, #f1f5f9);
    --muted: light-dark(#475569, #94a3b8);
    --accent: var(--brand-color);
    --pass: light-dark(#15803d, #22c55e);
    --warn: light-dark(#b45309, #f59e0b);
    --fail: light-dark(#dc2626, #ef4444);
  }}
  :root:has(> head > meta[name="color-scheme"][content="dark"]) {{ color-scheme: dark; }}
  :root:has(> head > meta[name="color-scheme"][content="light"]) {{ color-scheme: light; }}

  * {{ box-sizing: border-box; }}
  html, body {{
    margin: 0; padding: 0; height: 100%;
    background: var(--bg); color: var(--text);
    accent-color: var(--brand-color);
    font-family: system-ui, -apple-system, sans-serif; font-size: 13px;
  }}
  .visually-hidden {{
    position: absolute !important; clip-path: inset(50%) !important;
    overflow: hidden !important; width: 1px !important; height: 1px !important;
    margin: -1px !important; padding: 0 !important; border: 0 !important; white-space: nowrap !important;
  }}
  @supports not (accent-color: auto) {{
    .layer-bar input[type="checkbox"] {{ position: absolute; clip-path: inset(50%); width: 1px; height: 1px; overflow: hidden; }}
    .layer-bar label {{ position: relative; padding-left: 18px; }}
    .layer-bar input[type="checkbox"] + span::before {{
      content: ""; position: absolute; left: 0; top: 50%; transform: translateY(-50%);
      width: 12px; height: 12px; border: 1.5px solid var(--border); border-radius: 3px; background: var(--panel);
    }}
    .layer-bar input[type="checkbox"]:checked + span::before {{
      background: var(--brand-color); border-color: var(--brand-color);
    }}
  }}
  .app {{ display: grid; grid-template-rows: 46px 34px 1fr 225px; height: 100vh; }}
  header {{ display: flex; align-items: center; justify-content: space-between; padding: 0 14px; background: var(--panel); border-bottom: 1px solid var(--border); gap: 8px; }}
  .layer-bar {{
    display: flex; align-items: center; gap: 10px; padding: 0 14px;
    background: var(--panel2); border-bottom: 1px solid var(--border);
    font-size: 11.5px; overflow-x: auto; white-space: nowrap;
  }}
  .layer-bar label {{ display: inline-flex; align-items: center; gap: 4px; cursor: pointer; color: var(--muted); }}
  .brand {{ font-weight: 700; letter-spacing: 0.02em; }}
  .badge {{ font-family: ui-monospace, monospace; font-size: 11px; padding: 2px 7px; border-radius: 4px; background: var(--panel2); border: 1px solid var(--border); color: var(--accent); }}
  .badge.ok {{ color: var(--pass); }}
  .badge.err {{ color: var(--fail); }}
  .tabs {{ display: flex; gap: 5px; align-items: center; flex-wrap: wrap; }}
  button {{ background: var(--panel2); color: var(--text); border: 1px solid var(--border); border-radius: 5px; padding: 5px 10px; cursor: pointer; font-size: 12px; }}
  button:hover {{ border-color: var(--accent); }}
  button.active {{ background: var(--accent); color: #0f172a; border-color: var(--accent); font-weight: 600; }}
  button.danger {{ border-color: var(--fail); color: var(--fail); font-weight: 600; }}
  .main {{ display: grid; grid-template-columns: 245px 1fr 310px; min-height: 0; }}
  aside {{ background: var(--panel); overflow: auto; padding: 10px; }}
  aside.left {{ border-right: 1px solid var(--border); }}
  aside.right {{ border-left: 1px solid var(--border); }}
  .viewport {{ position: relative; background: var(--panel2); overflow: auto; display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 12px; }}
  .viewport svg {{ max-width: 100%; max-height: 100%; background: #ffffff; border-radius: 6px; box-shadow: 0 8px 24px rgba(0,0,0,0.22); }}
  .viewport svg [data-target] {{ cursor: grab; touch-action: none; -webkit-user-select: none; user-select: none; }}
  .viewport svg [data-target].dragging {{ cursor: grabbing; opacity: 0.82; }}
  .viewport svg [data-target].selected-el {{ stroke: #0284c7 !important; stroke-width: 0.85px !important; }}
  .viewport svg [data-target].clash-err {{ stroke: #ef4444 !important; stroke-width: 1.05px !important; fill-opacity: 0.85; }}
  .viewport svg [data-target].clash-warn {{ stroke: #f59e0b !important; stroke-width: 0.9px !important; }}
  .clip-bar {{
    display: flex; gap: 12px; align-items: center; padding: 6px 10px; margin-bottom: 8px;
    background: var(--panel); border: 1px solid var(--border); border-radius: 6px; font-size: 11.5px; flex-wrap: wrap;
  }}
  .clip-bar label {{ display: inline-flex; align-items: center; gap: 5px; }}
  canvas#iso3d {{ background: #0b1220; border-radius: 6px; cursor: grab; touch-action: none; -webkit-user-select: none; user-select: none; max-width: 100%; max-height: calc(100% - 42px); }}
  canvas#iso3d.dragging {{ cursor: grabbing; }}
  .tree-group {{ font-weight: 700; margin: 10px 0 4px; color: var(--muted); font-size: 11px; text-transform: uppercase; }}
  .tree-item {{ padding: 4px 8px; border-radius: 4px; cursor: pointer; display: flex; justify-content: space-between; align-items: center; }}
  .tree-item:hover, .tree-item.sel {{ background: rgba(56,189,248,0.16); color: var(--accent); }}
  .prop-row {{ display: flex; justify-content: space-between; padding: 5px 0; border-bottom: 1px solid var(--border); gap: 8px; }}
  .prop-k {{ color: var(--muted); }}
  .prop-v {{ font-family: ui-monospace, monospace; text-align: right; }}
  input.compact-in, textarea.src-ed {{
    width: 100%; background: var(--panel2); color: var(--text); border: 1px solid var(--border);
    border-radius: 4px; padding: 6px 8px; font-family: ui-monospace, monospace; font-size: 11.5px;
  }}
  pre.code {{ background: var(--panel2); border: 1px solid var(--border); padding: 8px; border-radius: 4px; overflow: auto; font-size: 11px; max-height: 180px; }}
  .drawer {{ background: var(--panel); border-top: 1px solid var(--border); display: flex; flex-direction: column; min-height: 0; }}
  .drawer-head {{ display: flex; gap: 6px; padding: 6px 10px; border-bottom: 1px solid var(--border); align-items: center; flex-wrap: wrap; }}
  .drawer-body {{ overflow: auto; padding: 8px 12px; flex: 1; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
  th, td {{ text-align: left; padding: 5px 8px; border-bottom: 1px solid var(--border); }}
  th {{ color: var(--muted); font-weight: 600; }}
  .pill {{ padding: 1px 6px; border-radius: 3px; font-size: 11px; font-weight: 700; }}
  .PASS {{ background: rgba(34,197,94,0.2); color: var(--pass); }}
  .FAIL, .ERROR {{ background: rgba(239,68,68,0.2); color: var(--fail); }}
  .MANUAL_REVIEW, .UNKNOWN, .WARNING {{ background: rgba(245,158,11,0.2); color: var(--warn); }}
</style>
</head>
<body>
<div id="srLive" class="visually-hidden" aria-live="polite"></div>
<div class="app">
  <header>
    <div style="display:flex;align-items:center;gap:8px;min-width:0;">
      <span class="brand">ArchStudio v1.0</span>
      <span class="visually-hidden">ArchStudio v0.3</span>
      <span id="projTitle" style="color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"></span>
      <span id="revBadge" class="badge"></span>
      <span id="wasmBadge" class="badge">WASM: init</span>
    </div>
    <div class="tabs">
      <button id="tabPlan" type="button" class="active" onclick="setView('plan')">2D Plan (Drag)</button>
      <button id="tabElev" type="button" onclick="setView('elev')">Elevation</button>
      <button id="tabSec" type="button" onclick="setView('sec')">Section</button>
      <button id="tab3d" type="button" onclick="setView('3d')">3D Solid + Section Box</button>
      <button id="tabSrc" type="button" onclick="setView('src')">Source (WASM)</button>
      <button id="btnAutoFix" type="button" class="danger" onclick="runAutoFix()" style="display:none;">Auto-Fix Clashes</button>
      <button id="btnUndo" type="button" onclick="runUndo()" title="Undo last patch">Undo</button>
      <button id="btnTheme" type="button" onclick="toggleTheme()" aria-label="Switch color theme">Theme</button>
    </div>
  </header>

  <div class="layer-bar" id="layerBar" role="toolbar" aria-label="Drawing layers">
    <strong style="color:var(--text);">Layers:</strong>
    <label><input type="checkbox" data-layer="layer-grids" checked onchange="applyLayers()"><span>Grids</span></label>
    <label><input type="checkbox" data-layer="layer-rooms" checked onchange="applyLayers()"><span>Rooms</span></label>
    <label><input type="checkbox" data-layer="layer-walls-cut" checked onchange="applyLayers()"><span>Walls</span></label>
    <label><input type="checkbox" data-layer="layer-structure" checked onchange="applyLayers()"><span>Structure &amp; Stairs</span></label>
    <label><input type="checkbox" data-layer="layer-doors" checked onchange="applyLayers()"><span>Doors</span></label>
    <label><input type="checkbox" data-layer="layer-windows" checked onchange="applyLayers()"><span>Windows</span></label>
    <label><input type="checkbox" data-layer="layer-furniture" checked onchange="applyLayers()"><span>Furniture</span></label>
    <label><input type="checkbox" data-layer="layer-dimensions" checked onchange="applyLayers()"><span>Dimensions</span></label>
    <label><input type="checkbox" data-layer="layer-annotations" checked onchange="applyLayers()"><span>Labels</span></label>
    <label><input type="checkbox" id="chkClashOverlay" checked onchange="applyClashOverlays()"><span>Clash Highlights</span></label>
    <span id="dragHud" style="margin-left:auto;font-family:ui-monospace,monospace;color:var(--accent);">Drag any room, column, furniture, door or window (50 mm snap)</span>
  </div>

  <div class="main">
    <aside class="left">
      <div style="font-weight:700;margin-bottom:6px;">Project Hierarchy</div>
      <select id="levelSel" aria-label="Select storey level" style="width:100%;margin-bottom:8px;padding:5px;background:var(--panel2);color:var(--text);border:1px solid var(--border);border-radius:4px;"></select>
      <div id="tree"></div>
    </aside>
    <main class="viewport" id="viewport"></main>
    <aside class="right">
      <div style="font-weight:700;margin-bottom:8px;">Property Inspector &amp; Compact Patch</div>
      <div style="margin-bottom:10px;padding-bottom:10px;border-bottom:1px solid var(--border);">
        <label for="compactPatchInput" style="display:block;font-size:11px;color:var(--muted);margin-bottom:4px;">Compact Patch DSL (&le; 40 tokens):</label>
        <input id="compactPatchInput" class="compact-in" placeholder="@* set ground.W01.D01.offset = 1400mm;" />
        <div style="display:flex;gap:6px;margin-top:6px;">
          <button type="button" onclick="applyCompactFromInput()" style="flex:1;background:var(--accent);color:#0f172a;font-weight:600;">Apply Patch</button>
          <button type="button" onclick="nudgeSelected(-100,0)" title="Nudge -100mm X">&larr;</button>
          <button type="button" onclick="nudgeSelected(100,0)" title="Nudge +100mm X">&rarr;</button>
          <button type="button" onclick="nudgeSelected(0,100)" title="Nudge +100mm Y">&uarr;</button>
          <button type="button" onclick="nudgeSelected(0,-100)" title="Nudge -100mm Y">&darr;</button>
        </div>
        <div id="patchStatus" style="font-size:11px;color:var(--muted);margin-top:4px;"></div>
      </div>
      <div id="inspector"><div style="color:var(--muted);">Click or drag an element on the 2D plan or pick from the hierarchy.</div></div>
    </aside>
  </div>

  <section class="drawer">
    <div class="drawer-head">
      <button id="dBoq" type="button" class="active" onclick="setDrawer('boq')">Quantities / BOQ</button>
      <button id="dClash" type="button" onclick="setDrawer('clash')">Clashes &amp; Egress</button>
      <button id="dFea" type="button" onclick="setDrawer('fea')">3D FEA &amp; Climate</button>
      <button id="dRules" type="button" onclick="setDrawer('rules')">Rule Checks</button>
      <button id="dDiag" type="button" onclick="setDrawer('diag')">Diagnostics</button>
    </div>
    <div class="drawer-body" id="drawerBody"></div>
  </section>
</div>

<script>
let DATA = {payload_json};
const WASM_B64 = "{wasm_b64}";
let WASM = null;
let SERVER_LIVE = false;
let curLevel = 0, curView = 'plan', curDrawer = 'boq';
let selectedTarget = null, selectedKind = null;
let yaw = -0.68, pitch = 0.56, zoom3d = 1.0;
let clipX = 100, clipY = 100, clipZ = 100;
let offlineHistory = [DATA.source];

function announce(msg) {{
  const el = document.getElementById('srLive');
  if (!el) return;
  el.textContent = msg;
  setTimeout(() => {{ if (el.textContent === msg) el.textContent = ''; }}, 1200);
}}

function toggleTheme() {{
  const meta = document.querySelector('meta[name="color-scheme"]');
  const sysDark = matchMedia('(prefers-color-scheme: dark)').matches;
  let stored = null;
  try {{ stored = localStorage.getItem('archstudio-color-scheme'); }} catch (_) {{}}
  const curDark = stored ? (stored === 'dark') : sysDark;
  const target = curDark ? 'light' : 'dark';
  const matchesSys = (target === 'dark') === sysDark;
  try {{
    if (matchesSys) localStorage.removeItem('archstudio-color-scheme');
    else localStorage.setItem('archstudio-color-scheme', target);
  }} catch (_) {{}}
  meta.content = matchesSys ? 'light dark' : target;
}}
window.addEventListener('storage', (e) => {{
  if (e.key === 'archstudio-color-scheme') {{
    document.querySelector('meta[name="color-scheme"]').content = e.newValue ?? 'light dark';
  }}
}});

async function initWasm() {{
  const badge = document.getElementById('wasmBadge');
  try {{
    let bytes = null;
    if (WASM_B64 && WASM_B64.length > 32) {{
      const bin = atob(WASM_B64);
      bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    }} else {{
      const r = await fetch('/api/wasm');
      if (r.ok) bytes = new Uint8Array(await r.arrayBuffer());
    }}
    if (bytes) {{
      const t0 = performance.now();
      const res = await WebAssembly.instantiate(bytes, {{}});
      WASM = res.instance.exports;
      const chk = wasmCheck(DATA.source);
      const dt = (performance.now() - t0).toFixed(1);
      badge.textContent = `WASM: ready (${{dt}}ms, ${{chk.entity_count}} ents)`;
      badge.className = 'badge ok';
    }} else {{
      badge.textContent = 'WASM: server mode';
    }}
  }} catch (err) {{
    badge.textContent = 'WASM: fallback';
  }}
  try {{
    const probe = await fetch('/api/model', {{ method: 'GET' }});
    if (probe.ok) SERVER_LIVE = true;
  }} catch (_) {{ SERVER_LIVE = false; }}
}}

function wasmCallStr(fnName, s1, s2, s3) {{
  if (!WASM) return null;
  const enc = new TextEncoder(), dec = new TextDecoder();
  const b1 = enc.encode(s1);
  const p1 = WASM.arch_alloc(b1.length);
  new Uint8Array(WASM.memory.buffer, p1, b1.length).set(b1);
  let len = 0;
  if (s2 !== undefined) {{
    const b2 = enc.encode(s2), b3 = enc.encode(s3 || '');
    const p2 = WASM.arch_alloc(b2.length), p3 = WASM.arch_alloc(b3.length);
    new Uint8Array(WASM.memory.buffer, p2, b2.length).set(b2);
    if (b3.length) new Uint8Array(WASM.memory.buffer, p3, b3.length).set(b3);
    len = WASM[fnName](p1, b1.length, p2, b2.length, p3, b3.length);
    WASM.arch_free(p2, b2.length);
    if (b3.length) WASM.arch_free(p3, b3.length);
  }} else {{
    len = WASM[fnName](p1, b1.length);
  }}
  WASM.arch_free(p1, b1.length);
  const rptr = WASM.arch_result_ptr();
  return dec.decode(new Uint8Array(WASM.memory.buffer, rptr, len));
}}

function wasmCheck(src) {{
  const raw = wasmCallStr('arch_check_json', src);
  return raw ? JSON.parse(raw) : null;
}}
function wasmClash(src) {{
  const raw = wasmCallStr('arch_clash_json', src);
  return raw ? JSON.parse(raw) : null;
}}
function wasmApplyPatch(src, patchDsl) {{
  const raw = wasmCallStr('arch_apply_patch_json', src, patchDsl, DATA.revision_id);
  return raw ? JSON.parse(raw) : null;
}}

function syncHeader() {{
  document.getElementById('projTitle').textContent = DATA.label;
  document.getElementById('revBadge').textContent = DATA.revision_id;
  const nClash = (DATA.clashes?.summary?.errors || 0) + (DATA.clashes?.summary?.warnings || 0);
  const btnFix = document.getElementById('btnAutoFix');
  btnFix.style.display = nClash > 0 ? 'inline-block' : 'none';
  if (nClash > 0) btnFix.textContent = `Auto-Fix Clashes (${{nClash}})`;
}}

function populateLevels() {{
  const levelSel = document.getElementById('levelSel');
  const prev = curLevel;
  levelSel.innerHTML = '';
  DATA.levels.forEach((l, i) => {{
    const opt = document.createElement('option');
    opt.value = i;
    opt.textContent = l.label + ' (+' + (l.elevation_mm / 1000).toFixed(2) + 'm)';
    levelSel.appendChild(opt);
  }});
  curLevel = Math.min(prev, Math.max(0, DATA.levels.length - 1));
  levelSel.value = curLevel;
  levelSel.onchange = () => {{ curLevel = +levelSel.value; renderTree(); renderViewport(); }};
}}

function renderTree() {{
  const lvl = DATA.levels[curLevel];
  const el = document.getElementById('tree');
  el.innerHTML = '';
  if (!lvl) return;
  const addGroup = (title, items, kind, makeTarget) => {{
    if (!items || !items.length) return;
    const h = document.createElement('div'); h.className = 'tree-group'; h.textContent = title; el.appendChild(h);
    items.forEach(it => {{
      const tgt = makeTarget(it);
      const row = document.createElement('div');
      row.className = 'tree-item' + (selectedTarget === tgt ? ' sel' : '');
      row.dataset.treeTarget = tgt;
      row.innerHTML = `<span>${{it.name}}</span><span style="color:var(--muted);font-size:11px;">${{kind}}</span>`;
      row.onclick = () => selectTarget(tgt, kind, it);
      el.appendChild(row);
    }});
  }};
  addGroup('Rooms', lvl.rooms, 'room', it => `${{lvl.name}}.${{it.name}}`);
  addGroup('Columns', lvl.columns || [], 'column', it => `${{lvl.name}}.${{it.name}}`);
  addGroup('Beams', lvl.beams || [], 'beam', it => `${{lvl.name}}.${{it.name}}`);
  addGroup('Stairs', lvl.stairs || [], 'stair', it => `${{lvl.name}}.${{it.name}}`);
  addGroup('Walls', lvl.walls, 'wall', it => `${{lvl.name}}.${{it.name}}`);
  const openings = lvl.walls.flatMap(w => w.openings.map(o => ({{...o, wallName: w.name, host: `${{lvl.name}}.${{w.name}}`}})));
  addGroup('Openings', openings, 'opening', it => `${{it.host}}.${{it.name}}`);
  addGroup('Furniture', lvl.furniture, 'furniture', it => `${{lvl.name}}.${{it.name}}`);
}}

function selectTarget(target, kind, itemObj) {{
  selectedTarget = target;
  selectedKind = kind;
  document.querySelectorAll('.tree-item').forEach(n => n.classList.toggle('sel', n.dataset.treeTarget === target));
  document.querySelectorAll('.viewport svg [data-target]').forEach(n => n.classList.toggle('selected-el', n.dataset.target === target));

  const inp = document.getElementById('compactPatchInput');
  if (kind === 'opening' || kind === 'door' || kind === 'window') {{
    const curOff = itemObj?.offset_mm ?? 1000;
    inp.value = `@${{DATA.revision_id}} set ${{target}}.offset = ${{Math.round(curOff)}}mm;`;
  }} else if (['room', 'column', 'furniture', 'stair', 'wall'].includes(kind)) {{
    inp.value = `@${{DATA.revision_id}} move ${{target}} by (100mm, 0mm);`;
  }} else {{
    inp.value = `@${{DATA.revision_id}} set ${{target}}.width = 300mm;`;
  }}
  if (itemObj) inspectItem(kind, itemObj, target);
}}

function inspectItem(kind, it, target) {{
  const box = document.getElementById('inspector');
  const rows = Object.entries(it)
    .filter(([k]) => !['openings', 'bounds', 'plan_svg', 'exterior', 'holes'].includes(k))
    .map(([k, v]) => `<div class="prop-row"><span class="prop-k">${{k}}</span><span class="prop-v">${{Array.isArray(v) ? v.join(', ') : v}}</span></div>`)
    .join('');
  const compactSample = document.getElementById('compactPatchInput').value;
  box.innerHTML = `<div style="font-weight:700;color:var(--accent);margin-bottom:6px;">${{target || it.name}} (${{kind}})</div>` +
    rows +
    `<div style="margin-top:10px;font-weight:700;font-size:11.5px;">Active Compact Patch (17 tokens)</div><pre class="code">${{compactSample}}</pre>`;
}}

function setView(v) {{
  curView = v;
  ['Plan', 'Elev', 'Sec', '3d', 'Src'].forEach(k => document.getElementById('tab' + k).classList.remove('active'));
  const map = {{ plan: 'tabPlan', elev: 'tabElev', sec: 'tabSec', '3d': 'tab3d', src: 'tabSrc' }};
  document.getElementById(map[v]).classList.add('active');
  document.getElementById('layerBar').style.display = v === 'plan' ? 'flex' : 'none';
  renderViewport();
}}

function applyLayers() {{
  const svg = document.querySelector('#viewport svg');
  if (!svg) return;
  document.querySelectorAll('#layerBar input[data-layer]').forEach(chk => {{
    const g = svg.getElementById(chk.dataset.layer);
    if (g) g.style.display = chk.checked ? '' : 'none';
  }});
}}

function applyClashOverlays() {{
  const svg = document.querySelector('#viewport svg');
  if (!svg) return;
  svg.querySelectorAll('[data-target]').forEach(el => {{
    el.classList.remove('clash-err', 'clash-warn');
  }});
  if (!document.getElementById('chkClashOverlay')?.checked) return;
  const findings = DATA.clashes?.findings || [];
  findings.forEach(f => {{
    const cls = (f.severity || '').toLowerCase() === 'error' ? 'clash-err' : 'clash-warn';
    const els = f.elements || [f.element_a, f.element_b];
    els.filter(Boolean).forEach(nm => {{
      const candidates = [nm, `${{f.level}}.${{nm}}`];
      svg.querySelectorAll('[data-target]').forEach(node => {{
        const dt = node.dataset.target || '';
        if (candidates.includes(dt) || dt.endsWith('.' + nm)) node.classList.add(cls);
      }});
    }});
  }});
}}

function wireSvgDrag() {{
  const svg = document.querySelector('#viewport svg');
  if (!svg) return;
  const scale = parseFloat(svg.dataset.scale || '0.01');
  let active = null;

  svg.querySelectorAll('[data-target]').forEach(el => {{
    el.addEventListener('pointerdown', (ev) => {{
      if (ev.button !== 0) return;
      ev.stopPropagation();
      const target = el.dataset.target;
      const kind = el.dataset.kind;
      selectTarget(target, kind, {{ name: el.dataset.name || target, offset_mm: parseFloat(el.dataset.offset || '0') }});
      if (!['room', 'column', 'furniture', 'stair', 'door', 'window'].includes(kind)) return;
      const ctm = svg.getScreenCTM();
      if (!ctm) return;
      active = {{
        el, target, kind, pointerId: ev.pointerId,
        startClientX: ev.clientX, startClientY: ev.clientY,
        ctmA: ctm.a, ctmD: ctm.d,
        moved: false, patch: null,
      }};
      el.setPointerCapture(ev.pointerId);
    }});

    el.addEventListener('pointermove', (ev) => {{
      if (!active || active.el !== el || !el.hasPointerCapture(ev.pointerId)) return;
      const pxDx = ev.clientX - active.startClientX;
      const pxDy = ev.clientY - active.startClientY;
      if (!active.moved && Math.hypot(pxDx, pxDy) < 4) return;
      active.moved = true;
      el.classList.add('dragging');

      const svgDx = pxDx / (active.ctmA || 1);
      const svgDy = pxDy / (active.ctmD || 1);
      const snap = 50;
      const rawModelDx = svgDx / scale;
      const rawModelDy = -svgDy / scale;

      if (active.kind === 'door' || active.kind === 'window') {{
        const wx1 = parseFloat(el.dataset.wallX1 || '0'), wy1 = parseFloat(el.dataset.wallY1 || '0');
        const wx2 = parseFloat(el.dataset.wallX2 || '1'), wy2 = parseFloat(el.dataset.wallY2 || '0');
        const wlen = Math.max(1, parseFloat(el.dataset.wallLen || '1000'));
        const owid = parseFloat(el.dataset.width || '900');
        const baseOff = parseFloat(el.dataset.offset || '0');
        const ux = (wx2 - wx1) / wlen, uy = (wy2 - wy1) / wlen;
        const along = rawModelDx * ux + rawModelDy * uy;
        const newOff = Math.max(0, Math.min(wlen - owid, Math.round((baseOff + along) / snap) * snap));
        const deltaOff = newOff - baseOff;
        el.setAttribute('transform', `translate(${{(ux * deltaOff * scale).toFixed(2)}}, ${{(-uy * deltaOff * scale).toFixed(2)}})`);
        active.patch = `@${{DATA.revision_id}} set ${{active.target}}.offset = ${{newOff}}mm;`;
      }} else {{
        const dxMm = Math.round(rawModelDx / snap) * snap;
        const dyMm = Math.round(rawModelDy / snap) * snap;
        el.setAttribute('transform', `translate(${{(dxMm * scale).toFixed(2)}}, ${{(-dyMm * scale).toFixed(2)}})`);
        active.patch = (dxMm !== 0 || dyMm !== 0) ? `@${{DATA.revision_id}} move ${{active.target}} by (${{dxMm}}mm, ${{dyMm}}mm);` : null;
      }}
      if (active.patch) {{
        document.getElementById('compactPatchInput').value = active.patch;
        document.getElementById('dragHud').textContent = active.patch;
      }}
    }});

    const finishDrag = async (commit) => {{
      if (!active || active.el !== el) return;
      const st = active;
      active = null;
      el.classList.remove('dragging');
      if (commit && st.moved && st.patch) {{
        await executeCompactPatch(st.patch, `${{st.kind}} moved`);
      }} else {{
        el.removeAttribute('transform');
      }}
    }};

    el.addEventListener('pointerup', () => finishDrag(true));
    el.addEventListener('lostpointercapture', () => finishDrag(false));
  }});
}}

async function executeCompactPatch(patchStr, announceLabel) {{
  const statusEl = document.getElementById('patchStatus');
  const t0 = performance.now();
  // 1. Validate instantaneously with in-browser Rust WASM when loaded
  if (WASM) {{
    const wres = wasmApplyPatch(DATA.source, patchStr);
    if (wres && !wres.ok) {{
      statusEl.style.color = 'var(--fail)';
      statusEl.textContent = `WASM rejected (${{(performance.now()-t0).toFixed(1)}}ms): ${{wres.error}}`;
      renderViewport();
      return false;
    }}
    if (wres && wres.ok && !SERVER_LIVE) {{
      offlineHistory.push(DATA.source);
      DATA.source = wres.patched_source;
      DATA.revision_id = wres.new_revision;
      DATA.clashes = wasmClash(DATA.source);
      syncHeader();
      renderDrawer();
      statusEl.style.color = 'var(--pass)';
      statusEl.textContent = `WASM applied (${{(performance.now()-t0).toFixed(1)}}ms) -> ${{wres.new_revision}}`;
      announce(announceLabel || 'Patch applied');
      return true;
    }}
  }}
  // 2. If connected to live studio_server, commit & refresh exact server SVGs + BOQ
  if (SERVER_LIVE) {{
    try {{
      const r = await fetch('/api/patch/apply', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{ compact: patchStr }}),
      }});
      const d = await r.json();
      if (!d.ok) {{
        statusEl.style.color = 'var(--fail)';
        statusEl.textContent = (d.diagnostics || [])[0]?.message || d.error || 'Patch rejected';
        renderViewport();
        return false;
      }}
      Object.assign(DATA, d.model);
      syncHeader(); populateLevels(); renderTree(); renderViewport(); renderDrawer();
      statusEl.style.color = 'var(--pass)';
      statusEl.textContent = `Committed (${{(performance.now()-t0).toFixed(1)}}ms) -> ${{DATA.revision_id}}`;
      announce(announceLabel || 'Patch committed');
      return true;
    }} catch (err) {{
      statusEl.style.color = 'var(--fail)';
      statusEl.textContent = String(err);
    }}
  }}
  return false;
}}

async function applyCompactFromInput() {{
  const v = document.getElementById('compactPatchInput').value.trim();
  if (v) await executeCompactPatch(v, 'Patch applied');
}}

async function nudgeSelected(dx, dy) {{
  if (!selectedTarget) return;
  let patch = '';
  if (selectedKind === 'door' || selectedKind === 'window' || selectedKind === 'opening') {{
    const svgEl = document.querySelector(`.viewport svg [data-target="${{selectedTarget}}"]`);
    const base = parseFloat(svgEl?.dataset?.offset || '1000');
    const next = Math.max(0, base + (dx !== 0 ? dx : dy));
    patch = `@${{DATA.revision_id}} set ${{selectedTarget}}.offset = ${{Math.round(next)}}mm;`;
  }} else {{
    patch = `@${{DATA.revision_id}} move ${{selectedTarget}} by (${{dx}}mm, ${{dy}}mm);`;
  }}
  document.getElementById('compactPatchInput').value = patch;
  await executeCompactPatch(patch, 'Element nudged');
}}

async function runAutoFix() {{
  if (SERVER_LIVE) {{
    const r = await fetch('/api/autofix', {{ method: 'POST', body: '{{}}' }});
    const d = await r.json();
    if (d.ok && d.model) {{
      Object.assign(DATA, d.model);
      syncHeader(); populateLevels(); renderTree(); renderViewport(); renderDrawer();
      document.getElementById('patchStatus').textContent = `Auto-fixed ${{d.applied_patches?.length || 0}} clash(es)`;
      announce('Clashes automatically fixed');
      return;
    }}
  }}
  // Offline WASM auto-fix fallback via fix_hints
  const findings = DATA.clashes?.findings || [];
  for (const f of findings) {{
    const hint = (f.fix_hints && f.fix_hints[0]) || f.fix_hint;
    if (hint?.suggested_patch) {{
      await executeCompactPatch(hint.suggested_patch, 'Auto-fixed clash');
    }}
  }}
}}

async function runUndo() {{
  if (SERVER_LIVE) {{
    const r = await fetch('/api/undo', {{ method: 'POST', body: '{{}}' }});
    const d = await r.json();
    if (d.ok && d.model) {{
      Object.assign(DATA, d.model);
      syncHeader(); populateLevels(); renderTree(); renderViewport(); renderDrawer();
      announce('Undid last change');
    }}
    return;
  }}
  if (offlineHistory.length > 1) {{
    DATA.source = offlineHistory.pop();
    if (WASM) {{
      const chk = wasmCheck(DATA.source);
      if (chk) DATA.revision_id = chk.revision_id;
      DATA.clashes = wasmClash(DATA.source);
    }}
    syncHeader(); renderViewport(); renderDrawer();
  }}
}}

function renderViewport() {{
  const vp = document.getElementById('viewport');
  const lvl = DATA.levels[curLevel];
  if (curView === 'plan') {{
    vp.innerHTML = lvl ? lvl.plan_svg : '';
    applyLayers();
    applyClashOverlays();
    wireSvgDrag();
    if (selectedTarget) {{
      vp.querySelectorAll('[data-target]').forEach(n => n.classList.toggle('selected-el', n.dataset.target === selectedTarget));
    }}
  }} else if (curView === 'elev') {{
    vp.innerHTML = DATA.elevation_svg;
  }} else if (curView === 'sec') {{
    vp.innerHTML = DATA.section_svg || DATA.elevation_svg;
  }} else if (curView === 'src') {{
    vp.innerHTML = `
      <div style="width:100%;height:100%;display:flex;flex-direction:column;gap:8px;">
        <div style="display:flex;gap:8px;align-items:center;">
          <button type="button" onclick="validateSourceWasm()" style="background:var(--accent);color:#0f172a;font-weight:600;">Validate Source (Rust WASM)</button>
          <button type="button" onclick="formatSourceWasm()">Canonical Format (Rust WASM)</button>
          <span id="wasmSrcMsg" style="font-family:ui-monospace,monospace;font-size:12px;color:var(--accent);"></span>
        </div>
        <textarea id="srcEditor" class="src-ed" aria-label="ArchLang Source Editor" style="flex:1;resize:none;">${{DATA.source.replace(/</g, '&lt;')}}</textarea>
      </div>`;
  }} else {{
    vp.innerHTML = `
      <div class="clip-bar">
        <strong>Section Box Clip:</strong>
        <label>X <input type="range" min="10" max="100" value="${{clipX}}" oninput="clipX=+this.value;draw3dNow()"></label>
        <label>Y <input type="range" min="10" max="100" value="${{clipY}}" oninput="clipY=+this.value;draw3dNow()"></label>
        <label>Z (Height) <input type="range" min="10" max="100" value="${{clipZ}}" oninput="clipZ=+this.value;draw3dNow()"></label>
        <button type="button" onclick="clipX=100;clipY=100;clipZ=100;renderViewport()">Reset Box</button>
      </div>
      <canvas id="iso3d" width="880" height="470"></canvas>`;
    init3D(document.getElementById('iso3d'));
  }}
}}

function validateSourceWasm() {{
  const ed = document.getElementById('srcEditor');
  const msg = document.getElementById('wasmSrcMsg');
  if (!ed) return;
  DATA.source = ed.value;
  if (!WASM) {{ msg.textContent = 'WASM not embedded'; return; }}
  const t0 = performance.now();
  const chk = wasmCheck(DATA.source);
  const dt = (performance.now() - t0).toFixed(2);
  if (chk.ok) {{
    DATA.revision_id = chk.revision_id;
    DATA.clashes = wasmClash(DATA.source);
    syncHeader(); renderDrawer();
    msg.style.color = 'var(--pass)';
    msg.textContent = `OK in ${{dt}} ms — ${{chk.entity_count}} entities, ${{chk.clash_errors}} clash errors, rev ${{chk.revision_id}}`;
  }} else {{
    msg.style.color = 'var(--fail)';
    const d0 = chk.diagnostics[0];
    msg.textContent = `Error in ${{dt}} ms — line ${{d0?.line}}: ${{d0?.code}} ${{d0?.message}}`;
  }}
}}

function formatSourceWasm() {{
  const ed = document.getElementById('srcEditor');
  const msg = document.getElementById('wasmSrcMsg');
  if (!ed || !WASM) return;
  const t0 = performance.now();
  const fmt = wasmCallStr('arch_format_source', ed.value);
  if (fmt) {{
    ed.value = fmt;
    DATA.source = fmt;
    msg.style.color = 'var(--pass)';
    msg.textContent = `Formatted canonically in ${{(performance.now() - t0).toFixed(2)}} ms`;
  }}
}}

let draw3dNow = () => {{}};
function init3D(canvas) {{
  const ctx = canvas.getContext('2d');
  // Compute model 3D bounding box
  let minX = Infinity, minY = Infinity, minZ = 0, maxX = -Infinity, maxY = -Infinity, maxZ = 3000;
  DATA.levels.forEach(l => {{
    minZ = Math.min(minZ, l.elevation_mm);
    maxZ = Math.max(maxZ, l.elevation_mm + l.height_mm);
    const b = l.bounds_mm || [0, 0, 10000, 10000];
    minX = Math.min(minX, b[0]); minY = Math.min(minY, b[1]);
    maxX = Math.max(maxX, b[2]); maxY = Math.max(maxY, b[3]);
  }});
  if (!isFinite(minX)) {{ minX = 0; minY = 0; maxX = 10000; maxY = 10000; }}
  const midX = (minX + maxX) * 0.5, midY = (minY + maxY) * 0.5, midZ = (minZ + maxZ) * 0.5;
  const span = Math.max(maxX - minX, maxY - minY, maxZ - minZ, 4000);

  let lx = 0, ly = 0;
  canvas.addEventListener('pointerdown', e => {{
    if (e.button !== 0) return;
    lx = e.clientX; ly = e.clientY;
    canvas.classList.add('dragging');
    canvas.setPointerCapture(e.pointerId);
  }});
  canvas.addEventListener('pointermove', e => {{
    if (!canvas.hasPointerCapture(e.pointerId)) return;
    yaw += (e.clientX - lx) * 0.01;
    pitch = Math.max(0.12, Math.min(1.45, pitch + (e.clientY - ly) * 0.01));
    lx = e.clientX; ly = e.clientY;
    draw();
  }});
  canvas.addEventListener('lostpointercapture', () => canvas.classList.remove('dragging'));
  canvas.addEventListener('wheel', e => {{
    e.preventDefault();
    zoom3d = Math.max(0.45, Math.min(2.8, zoom3d * (e.deltaY < 0 ? 1.08 : 0.92)));
    draw();
  }}, {{ passive: false }});

  const cyFn = () => Math.cos(yaw), syFn = () => Math.sin(yaw);
  const cpFn = () => Math.cos(pitch), spFn = () => Math.sin(pitch);

  function proj(x, y, z) {{
    const dx = (x - midX) / 1000, dy = (y - midY) / 1000, dz = (z - midZ) / 1000;
    const rx = dx * cyFn() - dy * syFn();
    const ry = dx * syFn() + dy * cyFn();
    const syScreen = dz * cpFn() - ry * spFn();
    const depth = ry * cpFn() + dz * spFn();
    const sc = (Math.min(canvas.width, canvas.height) * 0.72 / (span / 1000)) * zoom3d;
    return [canvas.width * 0.5 + rx * sc, canvas.height * 0.54 - syScreen * sc, depth];
  }}

  function addBoxFaces(faces, x0, y0, z0, x1, y1, z1, topCol, sideColA, sideColB, edgeCol, limX, limY, limZ) {{
    if (x0 >= limX || y0 >= limY || z0 >= limZ) return;
    const cx1 = Math.min(x1, limX), cy1 = Math.min(y1, limY), cz1 = Math.min(z1, limZ);
    if (cx1 <= x0 + 1 || cy1 <= y0 + 1 || cz1 <= z0 + 1) return;
    const quads = [
      [[[x0,y0,cz1],[cx1,y0,cz1],[cx1,cy1,cz1],[x0,cy1,cz1]], topCol],
      [[[x0,y0,z0],[cx1,y0,z0],[cx1,y0,cz1],[x0,y0,cz1]], sideColA],
      [[[x0,cy1,z0],[cx1,cy1,z0],[cx1,cy1,cz1],[x0,cy1,cz1]], sideColA],
      [[[x0,y0,z0],[x0,cy1,z0],[x0,cy1,cz1],[x0,y0,cz1]], sideColB],
      [[[cx1,y0,z0],[cx1,cy1,z0],[cx1,cy1,cz1],[cx1,y0,cz1]], sideColB],
    ];
    for (const [pts, col] of quads) {{
      const p2 = pts.map(p => proj(p[0], p[1], p[2]));
      const d = (p2[0][2] + p2[1][2] + p2[2][2] + p2[3][2]) * 0.25;
      faces.push({{ pts: p2, fill: col, stroke: edgeCol, depth: d }});
    }}
  }}

  function addWallQuad(faces, x1, y1, x2, y2, z0, z1, fill, stroke, limX, limY, limZ) {{
    if (z0 >= limZ) return;
    const cz1 = Math.min(z1, limZ);
    if ((x1 > limX && x2 > limX) || (y1 > limY && y2 > limY)) return;
    const p2 = [[x1,y1,z0],[x2,y2,z0],[x2,y2,cz1],[x1,y1,cz1]].map(p => proj(p[0], p[1], p[2]));
    const d = (p2[0][2] + p2[1][2] + p2[2][2] + p2[3][2]) * 0.25;
    faces.push({{ pts: p2, fill, stroke, depth: d }});
  }}

  function draw() {{
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    const limX = minX + (maxX - minX + 500) * (clipX / 100);
    const limY = minY + (maxY - minY + 500) * (clipY / 100);
    const limZ = minZ + (maxZ - minZ + 500) * (clipZ / 100);
    const faces = [];

    DATA.levels.forEach(lvl => {{
      const z0 = lvl.elevation_mm;
      if (z0 > limZ) return;

      // 1. Slabs (with hole outlines)
      (lvl.slabs || []).forEach(s => {{
        const ext = (s.exterior || []).filter(p => p[0] <= limX + 50 && p[1] <= limY + 50);
        if (ext.length >= 3) {{
          const p2 = ext.map(p => proj(Math.min(p[0], limX), Math.min(p[1], limY), z0));
          const d = p2.reduce((a, b) => a + b[2], 0) / p2.length - 0.15;
          const holesP2 = (s.holes || []).map(h => h.map(p => proj(p[0], p[1], z0)));
          faces.push({{ pts: p2, holes: holesP2, fill: 'rgba(100,116,139,0.52)', stroke: '#64748b', depth: d }});
        }}
      }});

      // 2. Columns
      (lvl.columns || []).forEach(c => {{
        addBoxFaces(faces, c.origin[0], c.origin[1], z0, c.origin[0] + c.size[0], c.origin[1] + c.size[1], z0 + c.height_mm,
          '#94a3b8', '#64748b', '#475569', '#1e293b', limX, limY, limZ);
      }});

      // 3. Beams
      (lvl.beams || []).forEach(b => {{
        const bx0 = Math.min(b.start[0], b.end[0]) - b.width_mm * 0.5;
        const by0 = Math.min(b.start[1], b.end[1]) - b.width_mm * 0.5;
        const bx1 = Math.max(b.start[0], b.end[0]) + b.width_mm * 0.5;
        const by1 = Math.max(b.start[1], b.end[1]) + b.width_mm * 0.5;
        const bTop = z0 + b.elevation_mm;
        addBoxFaces(faces, bx0, by0, bTop - b.depth_mm, bx1, by1, bTop,
          '#78869b', '#526075', '#3e4a5c', '#1e293b', limX, limY, limZ);
      }});

      // 4. Stepped stairs
      (lvl.stairs || []).forEach(st => {{
        const n = Math.max(1, st.steps);
        const rad = (st.rotation_deg || 0) * Math.PI / 180;
        const ux = Math.cos(rad), uy = Math.sin(rad), nx = -uy, ny = ux;
        const stepRun = st.run_mm / n, stepRise = st.rise_mm / n;
        for (let k = 0; k < n; k++) {{
          const sx = st.origin[0] + ux * stepRun * k, sy = st.origin[1] + uy * stepRun * k;
          const ex = sx + ux * stepRun + nx * st.width_mm, ey = sy + uy * stepRun + ny * st.width_mm;
          addBoxFaces(faces, Math.min(sx, ex), Math.min(sy, ey), z0 + stepRise * k,
            Math.max(sx, ex), Math.max(sy, ey), z0 + stepRise * (k + 1),
            '#e2e8f0', '#cbd5e1', '#94a3b8', '#475569', limX, limY, limZ);
        }}
      }});

      // 5. Furniture
      (lvl.furniture || []).forEach(f => {{
        addBoxFaces(faces, f.origin[0], f.origin[1], z0, f.origin[0] + f.size[0], f.origin[1] + f.size[1], z0 + f.height_mm,
          'rgba(56,189,248,0.45)', 'rgba(14,165,233,0.38)', 'rgba(2,132,199,0.38)', '#38bdf8', limX, limY, limZ);
      }});

      // 6. Shaded solid wall panels split around door & window cutouts
      (lvl.walls || []).forEach(w => {{
        const [wx1, wy1] = w.start, [wx2, wy2] = w.end;
        const wlen = Math.max(1, w.length_mm);
        const ux = (wx2 - wx1) / wlen, uy = (wy2 - wy1) / wlen;
        const ops = [...(w.openings || [])].sort((a, b) => a.offset_mm - b.offset_mm);
        let cur = 0;
        const ptAt = (d) => [wx1 + ux * d, wy1 + uy * d];
        for (const op of ops) {{
          if (op.offset_mm > cur + 1) {{
            const [ax, ay] = ptAt(cur), [bx, by] = ptAt(op.offset_mm);
            addWallQuad(faces, ax, ay, bx, by, z0, z0 + w.height_mm, 'rgba(226,232,240,0.74)', '#475569', limX, limY, limZ);
          }}
          const [ox1, oy1] = ptAt(op.offset_mm), [ox2, oy2] = ptAt(op.offset_mm + op.width_mm);
          if (op.sill_mm > 1) {{
            addWallQuad(faces, ox1, oy1, ox2, oy2, z0, z0 + op.sill_mm, 'rgba(226,232,240,0.74)', '#475569', limX, limY, limZ);
          }}
          const topOp = op.sill_mm + op.height_mm;
          if (topOp < w.height_mm - 1) {{
            addWallQuad(faces, ox1, oy1, ox2, oy2, z0 + topOp, z0 + w.height_mm, 'rgba(226,232,240,0.74)', '#475569', limX, limY, limZ);
          }}
          if (op.kind === 'window') {{
            addWallQuad(faces, ox1, oy1, ox2, oy2, z0 + op.sill_mm, z0 + topOp, 'rgba(56,189,248,0.24)', '#0284c7', limX, limY, limZ);
          }}
          cur = op.offset_mm + op.width_mm;
        }}
        if (cur < wlen - 1) {{
          const [ax, ay] = ptAt(cur), [bx, by] = ptAt(wlen);
          addWallQuad(faces, ax, ay, bx, by, z0, z0 + w.height_mm, 'rgba(226,232,240,0.74)', '#475569', limX, limY, limZ);
        }}
      }});
    }});

    // Painter's algorithm back-to-front sort (larger depth = farther away in camera coords)
    faces.sort((a, b) => b.depth - a.depth);
    for (const f of faces) {{
      ctx.beginPath();
      ctx.moveTo(f.pts[0][0], f.pts[0][1]);
      for (let i = 1; i < f.pts.length; i++) ctx.lineTo(f.pts[i][0], f.pts[i][1]);
      ctx.closePath();
      if (f.holes) {{
        for (const h of f.holes) {{
          if (h.length >= 3) {{
            ctx.moveTo(h[0][0], h[0][1]);
            for (let i = 1; i < h.length; i++) ctx.lineTo(h[i][0], h[i][1]);
            ctx.closePath();
          }}
        }}
      }}
      ctx.fillStyle = f.fill;
      ctx.fill('evenodd');
      ctx.strokeStyle = f.stroke;
      ctx.lineWidth = 0.85;
      ctx.stroke();
    }}
    ctx.fillStyle = '#94a3b8';
    ctx.font = '12px system-ui, sans-serif';
    ctx.fillText(`Drag to orbit | Scroll to zoom (${{zoom3d.toFixed(2)}}x) | Section Box X:${{clipX}}% Y:${{clipY}}% Z:${{clipZ}}%`, 14, 22);
  }}
  draw3dNow = draw;
  draw();
}}

function setDrawer(d) {{
  curDrawer = d;
  ['dBoq', 'dClash', 'dFea', 'dRules', 'dDiag'].forEach(k => document.getElementById(k).classList.remove('active'));
  document.getElementById({{ boq: 'dBoq', clash: 'dClash', fea: 'dFea', rules: 'dRules', diag: 'dDiag' }}[d]).classList.add('active');
  renderDrawer();
}}

function renderDrawer() {{
  const el = document.getElementById('drawerBody');
  if (curDrawer === 'boq') {{
    const s = DATA.quantities.summary;
    const rows = DATA.quantities.lines.map(l => `<tr><td>${{l.category}}</td><td>${{l.name}}</td><td>${{l.level}}</td><td>${{l.net_qty}} ${{l.unit}}</td><td>${{l.rate_status}}</td><td>${{l.formula}}</td></tr>`).join('');
    el.innerHTML = `<div style="margin-bottom:6px;color:var(--muted);">Rooms: <b>${{s.total_room_net_area_m2}} m&sup2;</b> | Walls Net: <b>${{s.total_wall_net_m3}} m&sup3;</b> | Doors: <b>${{s.total_door_count}}</b> | Windows: <b>${{s.total_window_count}}</b></div><table><thead><tr><th>Category</th><th>Item</th><th>Level</th><th>Net Qty</th><th>Rate</th><th>Formula Audit</th></tr></thead><tbody>${{rows}}</tbody></table>`;
  }} else if (curDrawer === 'clash') {{
    const cs = DATA.clashes?.summary || {{ errors: 0, warnings: 0, total: 0 }};
    const es = DATA.egress?.summary || {{}};
    const head = `<div style="margin-bottom:6px;color:var(--muted);">2.5D/3D Clashes: <b>${{cs.errors}} errors, ${{cs.warnings}} warnings</b> | Max Walking Egress: <b>${{es.max_walking_distance_m ?? '-'}} m</b> | Trapped Rooms: <b>${{es.trapped_room_count ?? 0}}</b> | Dead-End Corridors: <b>${{es.dead_end_corridor_count ?? 0}}</b></div>`;
    const findings = DATA.clashes?.findings || [];
    if (!findings.length) {{
      el.innerHTML = head + '<div style="color:var(--pass);">Zero spatial or 3D stair/beam/opening clashes detected.</div>';
      return;
    }}
    const rows = findings.map(f => {{
      const h = (f.fix_hints && f.fix_hints[0]) || f.fix_hint;
      const btn = h?.suggested_patch ? `<button type="button" onclick="executeCompactPatch('${{h.suggested_patch.replace(/'/g, "\\'")}}','Applied fix hint')">Apply Fix</button>` : '';
      return `<tr><td><span class="pill ${{(f.severity||'').toUpperCase()}}">${{f.code}}</span></td><td>${{f.level}}</td><td>${{f.message}}</td><td><code>${{h?.suggested_patch || ''}}</code> ${{btn}}</td></tr>`;
    }}).join('');
    el.innerHTML = head + `<table><thead><tr><th>Code</th><th>Level</th><th>Detail</th><th>Actionable Fix Hint</th></tr></thead><tbody>${{rows}}</tbody></table>`;
  }} else if (curDrawer === 'fea') {{
    const fs = DATA.fea_summary;
    const cs = DATA.climate?.summary || {{}};
    let htmlOut = `<div style="margin-bottom:8px;color:var(--muted);">Eco-Niwas Samhita RETV: <b>${{cs.retv_w_m2 ?? '-'}} W/m&sup2;</b> (limit ${{cs.retv_limit_w_m2 ?? 15}} W/m&sup2;, ${{cs.retv_compliant ? 'COMPLIANT' : 'EXCEEDS'}}) | WWR: <b>${{cs.wwr_pct ?? '-'}}%</b> | Wall U: <b>${{cs.avg_opaque_wall_u_w_m2k ?? '-'}} W/m&sup2;&middot;K</b></div>`;
    if (fs) {{
      htmlOut += `<table><thead><tr><th>3D Space-Frame FEA Metric (Conceptual Screening)</th><th>Value</th></tr></thead><tbody>
        <tr><td>Nodes / 12-DOF Frame Elements / Free DOFs</td><td>${{fs.nodes}} / ${{fs.frames}} / ${{fs.free_dofs}}</td></tr>
        <tr><td>IS 1893 Base Shear Vb (Zone ${{fs.seismic_zone}}) &amp; Rayleigh T1</td><td>${{fs.base_shear_vb_kn}} kN (T1 = ${{fs.rayleigh_period_t1_s}} s)</td></tr>
        <tr><td>Global Equilibrium Residual ||R + F||</td><td>${{fs.equilibrium_residual_kn}} kN</td></tr>
        <tr><td>Max Column Axial / Moment &amp; Max Drift Ratio</td><td>${{fs.max_col_axial_kn}} kN / ${{fs.max_col_moment_knm}} kN&middot;m | Drift ${{fs.max_drift_ratio}}</td></tr>
        <tr><td>IS 1893 Cl. 7.10 Soft-Storey Screening (X &amp; Y)</td><td>${{fs.soft_storey_detected ? (fs.soft_storey_warnings || []).join(' ; ') : 'No soft-storey detected'}}</td></tr>
      </tbody></table>`;
    }} else {{
      htmlOut += '<div style="color:var(--muted);">No 3D column-beam frame modelled on this project.</div>';
    }}
    el.innerHTML = htmlOut;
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

syncHeader(); populateLevels(); renderTree(); renderViewport(); renderDrawer(); initWasm();
</script>
</body>
</html>
"""
