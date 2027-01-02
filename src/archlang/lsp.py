"""Full JSON-RPC 2.0 Language Server Protocol (LSP) for ArchLang (Spec §8, §10).

Supports:
  - Live syntax, semantic, geometry, and 2.5D/3D clash diagnostics (`publishDiagnostics`)
  - Schema-driven completions (`entities`, `properties`, `enums`, `units`, `@refs`, `modules`)
  - Rich hover documentation (entities, property types/enums, `let` values, `@grid` coordinates)
  - Go-to-Definition (`textDocument/definition`) for entities, `@refs`, `let` constants, `module`, `clone`
  - Document Outline (`textDocument/documentSymbol`) across project -> level -> elements
  - 1-Click Clash Quick-Fix Code Actions (`textDocument/codeAction`) powered by Compact Patch `fix_hints`
  - Lossless comment-preserving formatting (`textDocument/formatting`)
"""

from __future__ import annotations

import json
import sys
from typing import Any, Optional

from . import __version__
from .ast_nodes import CloneDecl, ConstDecl, Document, EntityDecl, ModuleDecl, Span
from .clash import detect_clashes
from .diagnostics import DiagnosticBag, Severity
from .formatter import format_document
from .geom2d import build_geometry
from .ir import build_ir
from .parser import parse_source
from .patch import auto_fix_clashes, preview_patch
from .sema import (
    ANGLE_PROPERTIES,
    AREA_PROPERTIES,
    COORD_PROPERTIES,
    ENTITY_SCHEMA,
    ENUM_PROPERTIES,
    LENGTH_PROPERTIES,
    MONEY_PROPERTIES,
    POLYGON_PROPERTIES,
    SemanticAnalyzer,
    SemanticModel,
)

PARAMETRIC_DOCS: dict[str, str] = {
    "module": "**ArchLang `module`** — Parameterized reusable architectural/structural component block.\n\nSyntax: `module name(param: default) { ... }`",
    "use": "**ArchLang `use`** — Instantiate a `module` inside a project or level with optional alias prefix.\n\nSyntax: `use mod_name(param: value) as alias;`",
    "clone": "**ArchLang `clone`** — Typical-floor / prototype entity cloner with property overrides.\n\nSyntax: `level second = clone(first, elevation: 6000mm);`",
    "repeat": "**ArchLang `repeat`** — Bounded deterministic repetition loop (`<= 500` iterations).\n\nSyntax: `repeat i in 0..3 { ... }`",
}


def _span_to_lsp_range(span: Optional[Span]) -> dict[str, Any]:
    if span is None:
        return {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 1}}
    return {
        "start": {"line": max(0, span.start_line - 1), "character": max(0, span.start_col - 1)},
        "end": {"line": max(0, span.end_line - 1), "character": max(0, span.end_col - 1)},
    }


def _find_entity_span_for_clash(model: SemanticModel, level_name: str, elem_name: str) -> Optional[Span]:
    candidates = [elem_name, f"{level_name}.{elem_name}"]
    for ent in model.by_uid.values():
        short = ent.qualified_path.split(".", 1)[-1] if "." in ent.qualified_path else ent.qualified_path
        if ent.name == elem_name and (not level_name or f".{level_name}." in f".{ent.qualified_path}."):
            return ent.span
        if short in candidates or ent.qualified_path in candidates:
            return ent.span
    return None


class ArchLanguageServer:
    def __init__(self) -> None:
        self.docs: dict[str, str] = {}
        self.running = True

    def _send(self, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
        sys.stdout.buffer.write(header + raw)
        sys.stdout.buffer.flush()

    def _analyze_doc(self, uri: str, text: str):
        diags = DiagnosticBag()
        doc = parse_source(text, uri, diags)
        model = SemanticAnalyzer(doc, diags).analyze()
        pgeoms = build_geometry(model, diags)
        return doc, model, pgeoms, diags

    def _validate_and_publish(self, uri: str, text: str) -> None:
        _, model, pgeoms, diags = self._analyze_doc(uri, text)
        lsp_diags = []
        for d in diags.items:
            sev = 1 if d.severity == Severity.ERROR else 2
            lsp_diags.append(
                {
                    "range": _span_to_lsp_range(d.span),
                    "severity": sev,
                    "code": d.code,
                    "source": "archlang",
                    "message": d.message,
                }
            )
        if pgeoms and not diags.has_errors():
            clash_rep = detect_clashes(pgeoms[0], model)
            for f in clash_rep.get("findings", []):
                sev_s = str(f.get("severity", "WARNING")).upper()
                sev_num = 1 if sev_s == "ERROR" else (2 if sev_s == "WARNING" else 3)
                elems = f.get("elements") or []
                sp = None
                for el_nm in reversed(elems):
                    sp = _find_entity_span_for_clash(model, f.get("level", ""), el_nm)
                    if sp is not None:
                        break
                lsp_diags.append(
                    {
                        "range": _span_to_lsp_range(sp),
                        "severity": sev_num,
                        "code": f.get("code", "CLASH"),
                        "source": "archlang-clash",
                        "message": f.get("message", "Spatial clash detected"),
                    }
                )
        self._send(
            {
                "jsonrpc": "2.0",
                "method": "textDocument/publishDiagnostics",
                "params": {"uri": uri, "diagnostics": lsp_diags},
            }
        )

    def _extract_token_at(self, text: str, line_idx: int, char_idx: int) -> tuple[str, str]:
        """Return (word, full_ref_or_word) around cursor."""
        lines = text.splitlines()
        if not (0 <= line_idx < len(lines)):
            return "", ""
        ln = lines[line_idx]
        char_idx = min(max(0, char_idx), len(ln))
        start = char_idx
        while start > 0 and (ln[start - 1].isalnum() or ln[start - 1] == "_"):
            start -= 1
        end = char_idx
        while end < len(ln) and (ln[end].isalnum() or ln[end] == "_"):
            end += 1
        word = ln[start:end]

        rstart = start
        while rstart > 0 and (ln[rstart - 1].isalnum() or ln[rstart - 1] in "_@."):
            rstart -= 1
        rend = end
        while rend < len(ln) and (ln[rend].isalnum() or ln[rend] in "_."):
            rend += 1
        return word, ln[rstart:rend]

    def _collect_symbol_defs(self, doc: Document, model: SemanticModel) -> dict[str, Span]:
        defs: dict[str, Span] = {}

        def walk_members(members: list[Any]) -> None:
            for m in members:
                if isinstance(m, ConstDecl):
                    defs.setdefault(m.name, m.span)
                elif isinstance(m, ModuleDecl):
                    defs.setdefault(m.name, m.span)
                    walk_members(m.members)
                elif isinstance(m, EntityDecl):
                    defs.setdefault(m.name, m.span)
                    walk_members(m.members)
                elif isinstance(m, CloneDecl):
                    defs.setdefault(m.name, m.span)
                    walk_members(m.extra_members)

        for d in doc.declarations:
            if isinstance(d, ConstDecl):
                defs.setdefault(d.name, d.span)
            elif isinstance(d, ModuleDecl):
                defs.setdefault(d.name, d.span)
                walk_members(d.members)
            elif isinstance(d, EntityDecl):
                defs.setdefault(d.name, d.span)
                walk_members(d.members)

        for ent in model.by_uid.values():
            defs.setdefault(ent.name, ent.span)
            defs.setdefault(ent.qualified_path, ent.span)
            if "." in ent.qualified_path:
                defs.setdefault(ent.qualified_path.split(".", 1)[1], ent.span)
        return defs

    def _build_doc_symbols(self, doc: Document) -> list[dict[str, Any]]:
        kind_map = {
            "project": 2,   # Module
            "grid": 11,     # Interface
            "site": 5,      # Class
            "level": 3,     # Namespace
            "room": 23,     # Struct
            "wall": 8,      # Field
            "door": 24,     # Event
            "window": 24,
            "column": 23,
            "beam": 8,
            "slab": 23,
            "stair": 23,
            "material": 14, # Constant
        }

        def from_members(members: list[Any]) -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            for m in members:
                if isinstance(m, EntityDecl):
                    rng = _span_to_lsp_range(m.span)
                    out.append(
                        {
                            "name": f"{m.kind} {m.name}",
                            "kind": kind_map.get(m.kind, 13),
                            "range": rng,
                            "selectionRange": rng,
                            "children": from_members(m.members),
                        }
                    )
                elif isinstance(m, ModuleDecl):
                    rng = _span_to_lsp_range(m.span)
                    out.append(
                        {
                            "name": f"module {m.name}",
                            "kind": 12,  # Function
                            "range": rng,
                            "selectionRange": rng,
                            "children": from_members(m.members),
                        }
                    )
                elif isinstance(m, CloneDecl):
                    rng = _span_to_lsp_range(m.span)
                    out.append(
                        {
                            "name": f"{m.kind} {m.name} = clone({m.source_name})",
                            "kind": kind_map.get(m.kind, 3),
                            "range": rng,
                            "selectionRange": rng,
                            "children": from_members(m.extra_members),
                        }
                    )
                elif isinstance(m, ConstDecl):
                    rng = _span_to_lsp_range(m.span)
                    out.append(
                        {
                            "name": f"let {m.name}",
                            "kind": 14,
                            "range": rng,
                            "selectionRange": rng,
                        }
                    )
            return out

        return from_members(list(doc.declarations))

    def _property_doc(self, key: str) -> Optional[str]:
        owners = sorted(k for k, spec in ENTITY_SCHEMA.items() if key in spec[1])
        if not owners:
            return None
        if key in ENUM_PROPERTIES:
            dtype = f"Enum ({', '.join(f'`{v}`' for v in sorted(ENUM_PROPERTIES[key]))})"
        elif key in LENGTH_PROPERTIES:
            dtype = "Length (`mm`, `cm`, `m`, `in`, `ft`)"
        elif key in COORD_PROPERTIES:
            dtype = "2D Coordinate Tuple `(Length, Length)` or `@grid.A1`"
        elif key in POLYGON_PROPERTIES:
            dtype = "Polygon `[(Length, Length), ...]`"
        elif key in AREA_PROPERTIES:
            dtype = "Area (`m2`, `mm2`, `ft2`)"
        elif key in ANGLE_PROPERTIES:
            dtype = "Angle (`deg`, `rad`)"
        elif key in MONEY_PROPERTIES:
            dtype = "Currency (`INR`)"
        else:
            dtype = "Typed ArchLang value"
        return (
            f"**ArchLang property `{key}`**\n\n"
            f"- Type: {dtype}\n"
            f"- Valid on: {', '.join(f'`{o}`' for o in owners)}"
        )

    def handle_message(self, msg: dict[str, Any]) -> None:
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}

        if method == "initialize":
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "capabilities": {
                            "textDocumentSync": 1,
                            "completionProvider": {"triggerCharacters": ["@", ":", "."]},
                            "documentFormattingProvider": True,
                            "hoverProvider": True,
                            "definitionProvider": True,
                            "documentSymbolProvider": True,
                            "codeActionProvider": True,
                        },
                        "serverInfo": {"name": "archlang-lsp", "version": __version__},
                    },
                }
            )
        elif method == "textDocument/didOpen":
            td = params["textDocument"]
            self.docs[td["uri"]] = td["text"]
            self._validate_and_publish(td["uri"], td["text"])
        elif method == "textDocument/didChange":
            uri = params["textDocument"]["uri"]
            changes = params.get("contentChanges", [])
            if changes:
                self.docs[uri] = changes[-1]["text"]
                self._validate_and_publish(uri, self.docs[uri])
        elif method == "textDocument/completion":
            uri = params.get("textDocument", {}).get("uri", "")
            text = self.docs.get(uri, "")
            items = [
                {"label": k, "kind": 7, "detail": f"ArchLang entity ({k})"}
                for k in sorted(ENTITY_SCHEMA.keys())
            ]
            for kw in ("module", "use", "clone", "repeat"):
                items.append({"label": kw, "kind": 14, "detail": "ArchLang v1.0 parametric keyword"})
            seen_keys: set[str] = set()
            for spec in ENTITY_SCHEMA.values():
                for prop_key in sorted(spec[1]):
                    if prop_key not in seen_keys:
                        seen_keys.add(prop_key)
                        items.append({"label": prop_key, "kind": 10, "detail": "ArchLang property key"})
            for enum_k, vals in sorted(ENUM_PROPERTIES.items()):
                for v in sorted(vals):
                    items.append({"label": v, "kind": 20, "detail": f"Enum value for {enum_k}"})
            for unit_lbl in ("mm", "cm", "m", "in", "ft", "mm2", "m2", "ft2", "m3", "L", "W", "kW", "A", "K", "kg", "%", "deg", "rad", "INR"):
                items.append({"label": unit_lbl, "kind": 11, "detail": "ArchLang unit"})
            if text:
                _, model, pgeoms, _ = self._analyze_doc(uri, text)
                if pgeoms:
                    for g in pgeoms[0].grids:
                        for xl, _ in g.x_axes:
                            for yl, _ in g.y_axes:
                                items.append({"label": f"@{g.name}.{xl}{yl}", "kind": 12, "detail": f"Grid intersection {g.name}.{xl}{yl}"})
                for cname in sorted(model.constants.keys()):
                    items.append({"label": cname, "kind": 21, "detail": "ArchLang constant"})
            self._send({"jsonrpc": "2.0", "id": msg_id, "result": items})
        elif method == "textDocument/hover":
            uri = params.get("textDocument", {}).get("uri", "")
            pos = params.get("position", {})
            text = self.docs.get(uri, "")
            word, ref_tok = self._extract_token_at(text, int(pos.get("line", 0)), int(pos.get("character", 0)))
            md: Optional[str] = None

            if word in ENTITY_SCHEMA:
                req_set, allowed_set, child_set = ENTITY_SCHEMA[word]
                req = sorted(req_set)
                opt = sorted(set(allowed_set) - set(req_set))
                children = sorted(child_set)
                md = (
                    f"**ArchLang entity `{word}`**\n\n"
                    f"- Required: {', '.join(f'`{k}`' for k in req) or 'none'}\n"
                    f"- Optional: {', '.join(f'`{k}`' for k in opt) or 'none'}\n"
                    f"- Children: {', '.join(f'`{k}`' for k in children) or 'none'}"
                )
            elif word in PARAMETRIC_DOCS:
                md = PARAMETRIC_DOCS[word]
            else:
                _, model, pgeoms, _ = self._analyze_doc(uri, text)
                if ref_tok.startswith("@") and pgeoms:
                    parts = ref_tok[1:].split(".")
                    if len(parts) == 2:
                        for g in pgeoms[0].grids:
                            if g.name == parts[0]:
                                xm = dict(g.x_axes)
                                ym = dict(g.y_axes)
                                for xl, xv in xm.items():
                                    if parts[1].startswith(xl) and parts[1][len(xl):] in ym:
                                        yv = ym[parts[1][len(xl):]]
                                        md = f"**Grid Intersection `{ref_tok}`**\n\nResolved local coordinates: `({xv:.1f} mm, {yv:.1f} mm)`"
                                        break
                if md is None and word in model.constants:
                    md = f"**Constant `{word}`** = `{model.constants[word]}`"
                if md is None:
                    md = self._property_doc(word)

            if md is not None:
                self._send({"jsonrpc": "2.0", "id": msg_id, "result": {"contents": {"kind": "markdown", "value": md}}})
            else:
                self._send({"jsonrpc": "2.0", "id": msg_id, "result": None})
        elif method == "textDocument/definition":
            uri = params.get("textDocument", {}).get("uri", "")
            pos = params.get("position", {})
            text = self.docs.get(uri, "")
            word, ref_tok = self._extract_token_at(text, int(pos.get("line", 0)), int(pos.get("character", 0)))
            doc, model, _, _ = self._analyze_doc(uri, text)
            defs = self._collect_symbol_defs(doc, model)
            target_span = None
            if ref_tok.startswith("@"):
                parts = ref_tok[1:].split(".")
                if parts[0] in defs:
                    target_span = defs[parts[0]]
            if target_span is None and word in defs:
                target_span = defs[word]
            if target_span is not None:
                self._send(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {"uri": uri, "range": _span_to_lsp_range(target_span)},
                    }
                )
            else:
                self._send({"jsonrpc": "2.0", "id": msg_id, "result": None})
        elif method == "textDocument/documentSymbol":
            uri = params.get("textDocument", {}).get("uri", "")
            text = self.docs.get(uri, "")
            diags = DiagnosticBag()
            doc = parse_source(text, uri, diags)
            self._send({"jsonrpc": "2.0", "id": msg_id, "result": self._build_doc_symbols(doc)})
        elif method == "textDocument/codeAction":
            uri = params.get("textDocument", {}).get("uri", "")
            text = self.docs.get(uri, "")
            _, model, pgeoms, diags = self._analyze_doc(uri, text)
            actions: list[dict[str, Any]] = []
            if pgeoms and not diags.has_errors():
                ir = build_ir(model)
                rev = ir["revision_id"]
                lines = text.splitlines()
                full_range = {
                    "start": {"line": 0, "character": 0},
                    "end": {"line": len(lines), "character": len(lines[-1]) if lines else 0},
                }
                clash_rep = detect_clashes(pgeoms[0], model)
                for f in clash_rep.get("findings", []):
                    for hint in f.get("fix_hints") or []:
                        spatch = hint.get("suggested_patch")
                        if not spatch:
                            continue
                        cmd = spatch if spatch.startswith("@") else f"@{rev} {spatch}"
                        pres = preview_patch(text, uri, cmd)
                        if pres.ok and pres.updated_source:
                            actions.append(
                                {
                                    "title": f"Fix {f['code']}: {spatch}",
                                    "kind": "quickfix",
                                    "edit": {
                                        "changes": {
                                            uri: [{"range": full_range, "newText": pres.updated_source}]
                                        }
                                    },
                                }
                            )
                if len(actions) >= 2:
                    af = auto_fix_clashes(text, uri)
                    if af.applied_patches and af.updated_source:
                        actions.append(
                            {
                                "title": f"Auto-Fix All Clashes ({len(af.applied_patches)} patches)",
                                "kind": "quickfix",
                                "isPreferred": True,
                                "edit": {
                                    "changes": {
                                        uri: [{"range": full_range, "newText": af.updated_source}]
                                    }
                                },
                            }
                        )
            self._send({"jsonrpc": "2.0", "id": msg_id, "result": actions})
        elif method == "textDocument/formatting":
            uri = params["textDocument"]["uri"]
            text = self.docs.get(uri, "")
            diags = DiagnosticBag()
            doc = parse_source(text, uri, diags)
            if not diags.has_errors():
                formatted = format_document(doc)
                lines = text.splitlines()
                edit = {
                    "range": {
                        "start": {"line": 0, "character": 0},
                        "end": {"line": len(lines), "character": 0},
                    },
                    "newText": formatted,
                }
                self._send({"jsonrpc": "2.0", "id": msg_id, "result": [edit]})
            else:
                self._send({"jsonrpc": "2.0", "id": msg_id, "result": []})
        elif method == "shutdown":
            self._send({"jsonrpc": "2.0", "id": msg_id, "result": None})
        elif method == "exit":
            self.running = False

    def serve_stdio(self) -> None:
        buf = sys.stdin.buffer
        while self.running:
            headers: dict[str, str] = {}
            while True:
                line = buf.readline()
                if not line:
                    return
                decoded = line.decode("ascii", errors="ignore").strip()
                if not decoded:
                    break
                if ":" in decoded:
                    k, v = decoded.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            length = int(headers.get("content-length", "0"))
            if length <= 0:
                continue
            body = buf.read(length)
            if not body:
                return
            self.handle_message(json.loads(body.decode("utf-8")))
