"""ArchLang MCP-compatible JSON-RPC 2.0 tool server over stdio (Spec §9).

Exposes compact, schema-validated tools for AI agents without requiring raw mesh
context or arbitrary shell access:
  - arch_schema_slice
  - arch_check
  - arch_preview_patch
  - arch_quantities
  - arch_solve_alternatives
"""

from __future__ import annotations

import json
import sys
from typing import Any

from . import __version__
from .clash import detect_clashes
from .cost import compute_quantities
from .cost_scenarios import compare_cost_scenarios
from .diagnostics import DiagnosticBag
from .engineering import evaluate_engineering
from .export_analytical import export_analytical_model
from .geom2d import build_geometry
from .ir import build_ir
from .parser import parse_source
from .patch import preview_patch
from .sdk import ArchSession
from .sema import SemanticAnalyzer
from .spatial import solve_layout_alternatives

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
        "description": "Validate and preview an archpatch/0.1 transaction against base_revision (comment-preserving).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string"},
                "patch": {"type": "object"},
                "filename": {"type": "string"},
            },
            "required": ["source", "patch"],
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
        "name": "arch_solve_alternatives",
        "description": "Generate top-k diverse deterministic floor-plan candidates from a v0.2 layout spec.",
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
        "name": "arch_clash",
        "description": "Run multi-discipline conceptual clash detection across architecture, structure, plumbing, electrical, and furniture.",
        "inputSchema": {
            "type": "object",
            "properties": {"source": {"type": "string"}},
            "required": ["source"],
        },
    },
    {
        "name": "arch_engineer",
        "description": "Run conceptual structural, tributary load-path, plumbing, electrical voltage-drop, daylight, and egress pre-checks.",
        "inputSchema": {
            "type": "object",
            "properties": {"source": {"type": "string"}},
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
]


def handle_tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "arch_schema_slice":
        return ArchSession.schema_slice(args.get("entities"))

    if name == "arch_check":
        diags = DiagnosticBag()
        src = args["source"]
        fn = args.get("filename", "model.arch")
        doc = parse_source(src, fn, diags)
        model = SemanticAnalyzer(doc, diags).analyze()
        build_geometry(model, diags)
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
            "diagnostics": res.diagnostics.to_list(),
        }

    if name == "arch_quantities":
        diags = DiagnosticBag()
        doc = parse_source(args["source"], "model.arch", diags)
        model = SemanticAnalyzer(doc, diags).analyze()
        pgeoms = build_geometry(model, diags)
        if not pgeoms or diags.has_errors():
            return {"ok": False, "diagnostics": diags.to_list()}
        return {"ok": True, "quantities": compute_quantities(model, pgeoms[0], diags).to_dict()}

    if name == "arch_solve_alternatives":
        diags = DiagnosticBag()
        doc = parse_source(args["source"], "model.arch", diags)
        model = SemanticAnalyzer(doc, diags).analyze()
        if diags.has_errors():
            return {"ok": False, "diagnostics": diags.to_list()}
        alts = solve_layout_alternatives(
            model,
            count=int(args.get("count", 3)),
            base_seed=int(args.get("seed", 42)),
        )
        return {"ok": True, "alternatives": [a.to_dict() for a in alts]}

    if name == "arch_clash":
        diags = DiagnosticBag()
        doc = parse_source(args["source"], "model.arch", diags)
        model = SemanticAnalyzer(doc, diags).analyze()
        pgeoms = build_geometry(model, diags)
        if not pgeoms or diags.has_errors():
            return {"ok": False, "diagnostics": diags.to_list()}
        return {"ok": True, "clash": detect_clashes(pgeoms[0], model)}

    if name == "arch_engineer":
        diags = DiagnosticBag()
        doc = parse_source(args["source"], "model.arch", diags)
        model = SemanticAnalyzer(doc, diags).analyze()
        if diags.has_errors():
            return {"ok": False, "diagnostics": diags.to_list()}
        return {"ok": True, "engineering": evaluate_engineering(model)}

    if name == "arch_scenarios":
        diags = DiagnosticBag()
        doc = parse_source(args["source"], "model.arch", diags)
        model = SemanticAnalyzer(doc, diags).analyze()
        pgeoms = build_geometry(model, diags)
        if not pgeoms or diags.has_errors():
            return {"ok": False, "diagnostics": diags.to_list()}
        qrep = compute_quantities(model, pgeoms[0], diags)
        return {"ok": True, "scenarios": compare_cost_scenarios(qrep)}

    if name == "arch_analytical":
        diags = DiagnosticBag()
        doc = parse_source(args["source"], "model.arch", diags)
        model = SemanticAnalyzer(doc, diags).analyze()
        pgeoms = build_geometry(model, diags)
        if not pgeoms or diags.has_errors():
            return {"ok": False, "diagnostics": diags.to_list()}
        return {"ok": True, "analytical": export_analytical_model(pgeoms[0], model)}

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
