"""Minimal JSON-RPC 2.0 Language Server Protocol (LSP) for ArchLang (Spec §8, §10)."""

from __future__ import annotations

import json
import sys
from typing import Any

from . import __version__
from .diagnostics import DiagnosticBag, Severity
from .formatter import format_document
from .geom2d import build_geometry
from .parser import parse_source
from .sema import ENTITY_SCHEMA, SemanticAnalyzer


class ArchLanguageServer:
    def __init__(self) -> None:
        self.docs: dict[str, str] = {}
        self.running = True

    def _send(self, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
        sys.stdout.buffer.write(header + raw)
        sys.stdout.buffer.flush()

    def _validate_and_publish(self, uri: str, text: str) -> None:
        diags = DiagnosticBag()
        doc = parse_source(text, uri, diags)
        model = SemanticAnalyzer(doc, diags).analyze()
        build_geometry(model, diags)
        lsp_diags = []
        for d in diags.items:
            sev = 1 if d.severity == Severity.ERROR else 2
            sl = (d.span.start_line - 1) if d.span else 0
            sc = (d.span.start_col - 1) if d.span else 0
            el = (d.span.end_line - 1) if d.span else 0
            ec = (d.span.end_col - 1) if d.span else 1
            lsp_diags.append(
                {
                    "range": {
                        "start": {"line": max(0, sl), "character": max(0, sc)},
                        "end": {"line": max(0, el), "character": max(0, ec)},
                    },
                    "severity": sev,
                    "code": d.code,
                    "source": "archlang",
                    "message": d.message,
                }
            )
        self._send(
            {
                "jsonrpc": "2.0",
                "method": "textDocument/publishDiagnostics",
                "params": {"uri": uri, "diagnostics": lsp_diags},
            }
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
            items = [
                {"label": k, "kind": 7, "detail": f"ArchLang entity ({k})"}
                for k in sorted(ENTITY_SCHEMA.keys())
            ]
            seen_keys: set[str] = set()
            for spec in ENTITY_SCHEMA.values():
                for prop_key in spec[1]:
                    if prop_key not in seen_keys:
                        seen_keys.add(prop_key)
                        items.append({"label": prop_key, "kind": 10, "detail": "ArchLang property key"})
            for unit_lbl in ("mm", "cm", "m", "m2", "m3", "L", "W", "kW", "A", "deg", "INR"):
                items.append({"label": unit_lbl, "kind": 11, "detail": "ArchLang unit"})
            self._send({"jsonrpc": "2.0", "id": msg_id, "result": items})
        elif method == "textDocument/hover":
            uri = params.get("textDocument", {}).get("uri", "")
            pos = params.get("position", {})
            text = self.docs.get(uri, "")
            lines = text.splitlines()
            line_idx = int(pos.get("line", 0))
            char_idx = int(pos.get("character", 0))
            word = ""
            if 0 <= line_idx < len(lines):
                ln = lines[line_idx]
                start = char_idx
                while start > 0 and (ln[start - 1].isalnum() or ln[start - 1] == "_"):
                    start -= 1
                end = char_idx
                while end < len(ln) and (ln[end].isalnum() or ln[end] == "_"):
                    end += 1
                word = ln[start:end]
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
                self._send({"jsonrpc": "2.0", "id": msg_id, "result": {"contents": {"kind": "markdown", "value": md}}})
            else:
                self._send({"jsonrpc": "2.0", "id": msg_id, "result": None})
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
