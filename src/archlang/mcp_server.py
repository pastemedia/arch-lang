"""ArchLang MCP-compatible JSON-RPC 2.0 tool server over stdio (Spec §9).

Exposes compact, schema-validated tools for AI agents without requiring raw mesh
context or arbitrary shell access:
  - arch_schema_slice
  - arch_check
  - arch_preview_patch
  - arch_compact_patch
  - arch_auto_fix
  - arch_quantities
  - arch_boq_is1200
  - arch_solve_alternatives
  - arch_solve_pareto
  - arch_clash
  - arch_egress
  - arch_topology
  - arch_engineer
  - arch_fea
  - arch_climate
  - arch_scenarios
  - arch_analytical
  - arch_import_ifc
"""

from __future__ import annotations

import json
import sys
from typing import Any

from . import __version__
from .clash import detect_clashes
from .climate import evaluate_climate_envelope
from .cost import compute_quantities
from .cost_is1200 import compute_is1200_boq
from .cost_scenarios import compare_cost_scenarios
from .diagnostics import DiagnosticBag
from .egress import evaluate_project_egress
from .engineering import evaluate_engineering
from .export_analytical import export_analytical_model
from .fea import run_space_frame_fea
from .geom2d import build_geometry
from .import_ifc import ifc_to_arch
from .ir import build_ir
from .parser import parse_source
from .patch import auto_fix_clashes, preview_patch
from .sdk import ArchSession
from .sema import SemanticAnalyzer
from .spatial import solve_layout_alternatives, solve_pareto_front
from .topology import analyze_project_topology

TOOLS: list[dict[str, Any]] = [
    {
        "name": "arch_schema_slice",
        "description": "Return compact entity schema slice (required/allowed keys, enums) for AI-efficient editing.",
        "inputSchema": {
            "type": "object",
            "properties": {"entities": {"type": "array", "items": {"type": "string"}}},
        },
    },
    {
        "name": "arch_check",
        "description": "Parse, type-check, and validate ArchLang source; returns diagnostics and revision_id.",
        "inputSchema": {
            "type": "object",
            "properties": {"source": {"type": "string"}, "filename": {"type": "string"}},
            "required": ["source"],
        },
    },
    {
        "name": "arch_preview_patch",
        "description": "Validate and preview an archpatch/0.1 JSON or Compact Patch string against base_revision (comment-preserving).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string"},
                "patch": {"type": ["object", "string"]},
                "filename": {"type": "string"},
            },
            "required": ["source", "patch"],
        },
    },
    {
        "name": "arch_compact_patch",
        "description": "Apply a <=40-token Compact Patch DSL command (e.g. '@r-... set ground.W01.D01.offset = 1400mm;').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string"},
                "compact_patch": {"type": "string"},
                "filename": {"type": "string"},
            },
            "required": ["source", "compact_patch"],
        },
    },
    {
        "name": "arch_auto_fix",
        "description": "Closed-loop automatic clash resolver applying feasible fix_hints and returning updated source.",
        "inputSchema": {
            "type": "object",
            "properties": {"source": {"type": "string"}, "max_rounds": {"type": "integer"}},
            "required": ["source"],
        },
    },
    {
        "name": "arch_quantities",
        "description": "Compute exact geometric BOQ takeoff and known/unknown INR costs.",
        "inputSchema": {
            "type": "object",
            "properties": {"source": {"type": "string"}},
            "required": ["source"],
        },
    },
    {
        "name": "arch_boq_is1200",
        "description": "Compute detailed IS-1200 / CPWD DSR trade-wise BOQ with earthwork, concrete, formwork, rebar, masonry, and plastering deductions.",
        "inputSchema": {
            "type": "object",
            "properties": {"source": {"type": "string"}},
            "required": ["source"],
        },
    },
    {
        "name": "arch_solve_alternatives",
        "description": "Generate top-k diverse deterministic floor-plan candidates from a layout spec.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string"},
                "count": {"type": "integer", "minimum": 1, "maximum": 5},
                "seed": {"type": "integer"},
            },
            "required": ["source"],
        },
    },
    {
        "name": "arch_solve_pareto",
        "description": "Solve multi-objective Pareto front floor plans (daylight, circulation, wet-stack, structural span) with optional corridor & column synthesis.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string"},
                "synthesize_corridor": {"type": "boolean"},
                "synthesize_structure": {"type": "boolean"},
                "seed": {"type": "integer"},
            },
            "required": ["source"],
        },
    },
    {
        "name": "arch_clash",
        "description": "Run 2.5D/3D swept multi-discipline clash detection (columns, beams, stairs, upper-slab headroom, openings, MEP) with feasible fix_hints.",
        "inputSchema": {
            "type": "object",
            "properties": {"source": {"type": "string"}},
            "required": ["source"],
        },
    },
    {
        "name": "arch_egress",
        "description": "Evaluate Dijkstra obstacle-avoiding walking-path egress around walls through clear doors, dead-end corridors, and 1500mm wheelchair turning circles.",
        "inputSchema": {
            "type": "object",
            "properties": {"source": {"type": "string"}},
            "required": ["source"],
        },
    },
    {
        "name": "arch_topology",
        "description": "Analyze planar wall-network cell complex, room-cell containment, and duplicate collinear shared walls.",
        "inputSchema": {
            "type": "object",
            "properties": {"source": {"type": "string"}},
            "required": ["source"],
        },
    },
    {
        "name": "arch_engineer",
        "description": "Run conceptual structural, tributary load-path, plumbing, electrical voltage-drop, daylight, and walking-egress pre-checks.",
        "inputSchema": {
            "type": "object",
            "properties": {"source": {"type": "string"}},
            "required": ["source"],
        },
    },
    {
        "name": "arch_fea",
        "description": "Run executable 3D 12-DOF Euler-Bernoulli space-frame Direct Stiffness Matrix analysis + IS 1893 bidirectional soft-storey screening.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string"},
                "seismic_zone": {"type": "string", "enum": ["II", "III", "IV", "V"]},
            },
            "required": ["source"],
        },
    },
    {
        "name": "arch_climate",
        "description": "Run Eco-Niwas Samhita / ECBC solar orientation WWR, chajja shading, and Residential Envelope Transmittance Value (RETV) evaluation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string"},
                "climate_zone": {"type": "string"},
            },
            "required": ["source"],
        },
    },
    {
        "name": "arch_scenarios",
        "description": "Compare CPWD/IS-1200 masonry material cost scenarios with wastage, labour, GST, and contingency.",
        "inputSchema": {
            "type": "object",
            "properties": {"source": {"type": "string"}},
            "required": ["source"],
        },
    },
    {
        "name": "arch_analytical",
        "description": "Export a conceptual ETABS/OpenSees-ready centerline structural stick model JSON.",
        "inputSchema": {
            "type": "object",
            "properties": {"source": {"type": "string"}},
            "required": ["source"],
        },
    },
    {
        "name": "arch_import_ifc",
        "description": "Import an IFC4 / IFC4X3_ADD2 STEP text payload into structured ArchLang source.",
        "inputSchema": {
            "type": "object",
            "properties": {"ifc_text": {"type": "string"}, "project_name": {"type": "string"}},
            "required": ["ifc_text"],
        },
    },
]


def _compile_inline(source: str, filename: str = "model.arch"):
    diags = DiagnosticBag()
    doc = parse_source(source, filename, diags)
    model = SemanticAnalyzer(doc, diags).analyze()
    pgeoms = build_geometry(model, diags)
    return doc, model, pgeoms, diags


def handle_tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "arch_schema_slice":
        return ArchSession.schema_slice(args.get("entities"))

    if name == "arch_check":
        _, model, _, diags = _compile_inline(args["source"], args.get("filename", "model.arch"))
        ir = build_ir(model)
        return {
            "ok": not diags.has_errors(),
            "revision_id": ir["revision_id"],
            "diagnostics": diags.to_list(),
        }

    if name == "arch_preview_patch":
        res = preview_patch(args["source"], args.get("filename", "model.arch"), args["patch"])
        return {
            "ok": res.ok,
            "base_revision": res.base_revision,
            "new_revision": res.new_revision,
            "diff": res.diff,
            "updated_source": res.updated_source,
            "diagnostics": res.diagnostics.to_list(),
        }

    if name == "arch_compact_patch":
        res = preview_patch(args["source"], args.get("filename", "model.arch"), args["compact_patch"])
        return {
            "ok": res.ok,
            "base_revision": res.base_revision,
            "new_revision": res.new_revision,
            "diff": res.diff,
            "updated_source": res.updated_source,
            "diagnostics": res.diagnostics.to_list(),
        }

    if name == "arch_auto_fix":
        rep = auto_fix_clashes(args["source"], "model.arch", max_rounds=int(args.get("max_rounds", 6)))
        return rep.to_dict()

    if name == "arch_quantities":
        _, model, pgeoms, diags = _compile_inline(args["source"])
        if not pgeoms or diags.has_errors():
            return {"ok": False, "diagnostics": diags.to_list()}
        return {"ok": True, "quantities": compute_quantities(model, pgeoms[0], diags).to_dict()}

    if name == "arch_boq_is1200":
        _, model, pgeoms, diags = _compile_inline(args["source"])
        if not pgeoms or diags.has_errors():
            return {"ok": False, "diagnostics": diags.to_list()}
        return {"ok": True, "boq_is1200": compute_is1200_boq(model, pgeoms[0], diags).to_dict()}

    if name == "arch_solve_alternatives":
        _, model, _, diags = _compile_inline(args["source"])
        if diags.has_errors():
            return {"ok": False, "diagnostics": diags.to_list()}
        alts = solve_layout_alternatives(
            model,
            count=int(args.get("count", 3)),
            base_seed=int(args.get("seed", 42)),
        )
        return {"ok": True, "alternatives": [a.to_dict() for a in alts]}

    if name == "arch_solve_pareto":
        _, model, _, diags = _compile_inline(args["source"])
        if diags.has_errors():
            return {"ok": False, "diagnostics": diags.to_list()}
        front = solve_pareto_front(
            model,
            base_seed=int(args.get("seed", 42)),
            synthesize_corridor=bool(args.get("synthesize_corridor", False)),
            synthesize_structure=bool(args.get("synthesize_structure", False)),
        )
        return {"ok": True, "pareto_front": [r.to_dict() for r in front]}

    if name == "arch_clash":
        _, model, pgeoms, diags = _compile_inline(args["source"])
        if not pgeoms or diags.has_errors():
            return {"ok": False, "diagnostics": diags.to_list()}
        return {"ok": True, "clash": detect_clashes(pgeoms[0], model)}

    if name == "arch_egress":
        _, _, pgeoms, diags = _compile_inline(args["source"])
        if not pgeoms or diags.has_errors():
            return {"ok": False, "diagnostics": diags.to_list()}
        return {"ok": True, "egress": evaluate_project_egress(pgeoms[0])}

    if name == "arch_topology":
        _, _, pgeoms, diags = _compile_inline(args["source"])
        if not pgeoms or diags.has_errors():
            return {"ok": False, "diagnostics": diags.to_list()}
        return {"ok": True, "topology": analyze_project_topology(pgeoms[0])}

    if name == "arch_engineer":
        _, model, _, diags = _compile_inline(args["source"])
        if diags.has_errors():
            return {"ok": False, "diagnostics": diags.to_list()}
        return {"ok": True, "engineering": evaluate_engineering(model)}

    if name == "arch_fea":
        _, model, pgeoms, diags = _compile_inline(args["source"])
        if not pgeoms or diags.has_errors():
            return {"ok": False, "diagnostics": diags.to_list()}
        zone = str(args.get("seismic_zone", "V"))
        return {"ok": True, "fea": run_space_frame_fea(pgeoms[0], model=model, seismic_zone=zone)}

    if name == "arch_climate":
        _, _, pgeoms, diags = _compile_inline(args["source"])
        if not pgeoms or diags.has_errors():
            return {"ok": False, "diagnostics": diags.to_list()}
        cz = str(args.get("climate_zone", "composite"))
        return {"ok": True, "climate": evaluate_climate_envelope(pgeoms[0], climate_zone=cz)}

    if name == "arch_scenarios":
        _, model, pgeoms, diags = _compile_inline(args["source"])
        if not pgeoms or diags.has_errors():
            return {"ok": False, "diagnostics": diags.to_list()}
        qrep = compute_quantities(model, pgeoms[0], diags)
        return {"ok": True, "scenarios": compare_cost_scenarios(qrep)}

    if name == "arch_analytical":
        _, model, pgeoms, diags = _compile_inline(args["source"])
        if not pgeoms or diags.has_errors():
            return {"ok": False, "diagnostics": diags.to_list()}
        return {"ok": True, "analytical": export_analytical_model(pgeoms[0], model)}

    if name == "arch_import_ifc":
        arch_src = ifc_to_arch(args["ifc_text"], project_name=args.get("project_name"))
        return {"ok": True, "arch_source": arch_src}

    raise ValueError(f"Unknown MCP tool: {name}")


def handle_rpc_request(req: dict[str, Any]) -> dict[str, Any] | None:
    rid = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "archlang-mcp", "version": __version__},
                "capabilities": {"tools": {}},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        try:
            payload = handle_tool_call(params["name"], params.get("arguments") or {})
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
                    "isError": not payload.get("ok", True),
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "content": [{"type": "text", "text": str(exc)}],
                    "isError": True,
                },
            }
    if rid is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": rid,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def run_stdio_mcp_server() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        resp = handle_rpc_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
    return 0
