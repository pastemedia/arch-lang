"""Revisioned lossless CST patch engine (Spec §8, §9, §10 — archpatch/0.1, archpatch/0.2 & Compact Patch DSL).

Supports both structured JSON patches (`archpatch/0.1` / `archpatch/0.2`) and the
low-token Compact Patch DSL (`<= 20` BPE/regex tokens per edit):

  @r-71ffaac5b090
  set ground.W01.D01.width = 1000mm;
  add ground.W01 window X02 { offset: 2200mm; width: 1200mm; height: 1200mm; sill: 900mm; }
  move ground.C1 = (2000mm, 3000mm);
  move ground.W02 by (0mm, 500mm);
  rename ground.W01.D01 -> D_main;
  delete ground.W01.D01;
"""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass, field
from typing import Any

from .ast_nodes import PropertyDecl
from .diagnostics import DiagnosticBag
from .geom2d import build_geometry
from .ir import build_ir
from .parser import parse_source
from .sema import ENTITY_SCHEMA, SemanticAnalyzer, SemanticModel


@dataclass
class PatchResult:
    ok: bool
    base_revision: str
    new_revision: str | None
    updated_source: str | None
    diff: str
    diagnostics: DiagnosticBag
    applied_patches: list[str] = field(default_factory=list)
    remaining_errors: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "base_revision": self.base_revision,
            "new_revision": self.new_revision,
            "updated_source": self.updated_source,
            "patched_source": self.updated_source,
            "diff": self.diff,
            "applied_patches": list(self.applied_patches),
            "remaining_errors": self.remaining_errors,
            "diagnostics": self.diagnostics.to_list(),
        }


def _format_patch_value(val: Any) -> str:
    if isinstance(val, dict):
        if "raw" in val and isinstance(val["raw"], str):
            return val["raw"].strip()
        if "number" in val and "unit" in val:
            num = val["number"]
            unit = val["unit"]
            if unit == "INR":
                return f"{num} INR"
            return f"{num}{unit}"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, str):
        return json.dumps(val)
    raise ValueError(f"Unsupported patch value: {val!r}")


def format_compact_patch(patch_obj: dict[str, Any]) -> str:
    """Serialize a JSON patch object into the minimal `<40`-token Compact Patch DSL."""
    rev = patch_obj.get("base_revision", "")
    parts: list[str] = [f"@{rev}"]
    for op in patch_obj.get("ops", []):
        kind = op.get("op")
        target = op.get("target", "")
        if kind == "set":
            vtxt = _format_patch_value(op["value"])
            parts.append(f"set {target}.{op['key']} = {vtxt};")
        elif kind == "delete":
            if op.get("key"):
                parts.append(f"delete {target}.{op['key']};")
            else:
                parts.append(f"delete {target};")
        elif kind == "rename":
            parts.append(f"rename {target} -> {op['new_name']};")
        elif kind == "move":
            if "delta" in op:
                parts.append(f"move {target} by {_format_patch_value(op['delta'])};")
            else:
                parts.append(f"move {target} = {_format_patch_value(op['value'])};")
        elif kind == "add":
            body = op.get("body", "").strip()
            parts.append(f"add {target} {op['kind']} {op['name']} {{ {body} }}")
    return " ".join(parts)


def parse_compact_patch(text: str) -> dict[str, Any]:
    """Parse Compact Patch DSL text into a structured `archpatch/0.2` dictionary."""
    s = text.strip()
    if s.startswith("{"):
        return json.loads(s)

    # Extract header `@rev r-xxxx`, `@r-xxxx`, `@*`, or `@HEAD`
    m_rev = re.match(r"^@(?:rev\s+)?(\*|HEAD|r-[0-9a-fA-F]+)(?=\s|;|$)", s)
    if not m_rev:
        return {"schema": "archpatch/0.2", "base_revision": "", "ops": []}
    base_rev = m_rev.group(1)
    pos = m_rev.end()
    n = len(s)
    ops: list[dict[str, Any]] = []

    while pos < n:
        while pos < n and s[pos].isspace():
            pos += 1
        if pos >= n:
            break
        # Skip `//` line comments
        if s.startswith("//", pos):
            nl = s.find("\n", pos)
            pos = n if nl < 0 else nl + 1
            continue

        m_kw = re.match(r"^(set|add|delete|move|rename)\b", s[pos:])
        if not m_kw:
            raise ValueError(f"Unexpected compact patch statement near: {s[pos:pos + 40]!r}")
        kw = m_kw.group(1)
        pos += m_kw.end()

        if kw == "add":
            m_head = re.match(r"^\s+([A-Za-z0-9_.]+)\s+([A-Za-z_][A-Za-z0-9_]*)\s+([A-Za-z_][A-Za-z0-9_]*)\s*\{", s[pos:])
            if not m_head:
                raise ValueError(f"Malformed 'add' patch statement near: {s[pos:pos + 50]!r}")
            target, ekind, ename = m_head.group(1), m_head.group(2), m_head.group(3)
            pos += m_head.end()
            depth = 1
            body_start = pos
            in_str = False
            esc = False
            while pos < n and depth > 0:
                ch = s[pos]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                else:
                    if ch == '"':
                        in_str = True
                    elif ch == "{":
                        depth += 1
                    elif ch == "}":
                        depth -= 1
                        if depth == 0:
                            break
                pos += 1
            if depth != 0:
                raise ValueError("Unterminated '{' in compact 'add' patch")
            body = s[body_start:pos].strip()
            pos += 1  # consume '}'
            if pos < n and s[pos] == ";":
                pos += 1
            ops.append({"op": "add", "target": target, "kind": ekind, "name": ename, "body": body})
            continue

        # Read until unquoted ';'
        stmt_start = pos
        in_str = False
        esc = False
        while pos < n:
            ch = s[pos]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == ";":
                break
            pos += 1
        if pos >= n or s[pos] != ";":
            raise ValueError(f"Missing ';' in compact '{kw}' patch statement")
        stmt = s[stmt_start:pos].strip()
        pos += 1  # consume ';'

        if kw == "set":
            if "=" not in stmt:
                raise ValueError(f"Expected '=' in set statement: {stmt!r}")
            lhs, rhs = stmt.split("=", 1)
            lhs = lhs.strip()
            if "." not in lhs:
                raise ValueError(f"Expected '<target>.<property>' in set statement: {lhs!r}")
            target, prop = lhs.rsplit(".", 1)
            ops.append({"op": "set", "target": target.strip(), "key": prop.strip(), "value": {"raw": rhs.strip()}})

        elif kw == "delete":
            ops.append({"op": "delete", "target": stmt.strip()})

        elif kw == "rename":
            if "->" not in stmt:
                raise ValueError(f"Expected '->' in rename statement: {stmt!r}")
            lhs, rhs = stmt.split("->", 1)
            ops.append({"op": "rename", "target": lhs.strip(), "new_name": rhs.strip()})

        elif kw == "move":
            m_by = re.match(r"^([A-Za-z0-9_.]+)\s+by\s+(.+)$", stmt)
            if m_by:
                ops.append({"op": "move", "target": m_by.group(1), "delta": {"raw": m_by.group(2).strip()}})
            elif "=" in stmt:
                lhs, rhs = stmt.split("=", 1)
                ops.append({"op": "move", "target": lhs.strip(), "value": {"raw": rhs.strip()}})
            else:
                raise ValueError(f"Expected '=' or 'by' in move statement: {stmt!r}")

    return {"schema": "archpatch/0.2", "base_revision": base_rev, "ops": ops}


def _find_target_entity(model: SemanticModel, target: str):
    if target in model.by_path:
        return model.by_path[target]
    matches = [
        ent for path, ent in model.by_path.items() if path.endswith(f".{target}") or path == target
    ]
    if len(matches) == 1:
        return matches[0]
    return None


def _entity_indent(source: str, start_byte: int) -> str:
    line_start = source.rfind("\n", 0, start_byte) + 1
    prefix = source[line_start:start_byte]
    ws = ""
    for ch in prefix:
        if ch in (" ", "\t"):
            ws += ch
        else:
            break
    return ws


def _parse_xy_pair(raw: str) -> tuple[float, float] | None:
    m = re.match(
        r"^\(\s*(-?\d+(?:\.\d+)?)\s*(mm|cm|m)\s*,\s*(-?\d+(?:\.\d+)?)\s*(mm|cm|m)\s*\)$",
        raw.strip(),
    )
    if not m:
        return None
    factors = {"mm": 1.0, "cm": 10.0, "m": 1000.0}
    return float(m.group(1)) * factors[m.group(2)], float(m.group(3)) * factors[m.group(4)]


def preview_patch(
    source: str, filename: str, patch_obj: dict[str, Any] | str
) -> PatchResult:
    diags = DiagnosticBag()
    doc = parse_source(source, filename, diags)
    if diags.has_errors():
        return PatchResult(False, "", None, None, "", diags)
    model = SemanticAnalyzer(doc, diags).analyze()
    if diags.has_errors():
        return PatchResult(False, "", None, None, "", diags)
    ir = build_ir(model)
    cur_rev = ir["revision_id"]

    if isinstance(patch_obj, str):
        try:
            patch_dict = parse_compact_patch(patch_obj)
        except ValueError as exc:
            diags.error("E1002", str(exc))
            return PatchResult(False, cur_rev, None, None, "", diags)
    else:
        patch_dict = patch_obj

    schema = patch_dict.get("schema")
    if schema not in ("archpatch/0.1", "archpatch/0.2"):
        diags.error(
            "E1003",
            f"Unsupported patch schema {schema!r}; expected 'archpatch/0.1' or 'archpatch/0.2'",
        )
        return PatchResult(False, cur_rev, None, None, "", diags)

    req_rev = patch_dict.get("base_revision")
    if not isinstance(req_rev, str) or not req_rev:
        diags.error(
            "E4201",
            f"Patch must specify non-empty 'base_revision' (current revision is '{cur_rev}')",
        )
        return PatchResult(False, cur_rev, None, None, "", diags)
    if req_rev not in ("*", "HEAD") and req_rev != cur_rev:
        diags.error(
            "E4201",
            f"Stale base_revision '{req_rev}' does not match current revision '{cur_rev}'",
        )
        return PatchResult(False, cur_rev, None, None, "", diags)

    ops = patch_dict.get("ops", [])
    if not isinstance(ops, list) or not ops:
        diags.error("E1002", "Patch 'ops' must be a non-empty list")
        return PatchResult(False, cur_rev, None, None, "", diags)

    replacements: list[tuple[int, int, str]] = []
    for op in ops:
        op_kind = op.get("op")
        target_str = str(op.get("target", ""))

        if op_kind == "set":
            key = str(op.get("key", ""))
            ent = _find_target_entity(model, target_str)
            if ent is None:
                diags.error("E2010", f"Patch target '{target_str}' not found")
                return PatchResult(False, cur_rev, None, None, "", diags)
            try:
                new_text = _format_patch_value(op["value"])
            except (KeyError, ValueError) as exc:
                diags.error("E1001", str(exc))
                return PatchResult(False, cur_rev, None, None, "", diags)

            if key in ent.property_spans:
                vspan = ent.property_spans[key]
                replacements.append((vspan.start_byte, vspan.end_byte, new_text))
            else:
                allowed = ENTITY_SCHEMA.get(ent.kind, (set(), set(), set()))[1]
                if schema == "archpatch/0.2" and key in allowed:
                    ins_pos = ent.span.end_byte - 1  # right before closing '}'
                    indent = _entity_indent(source, ent.span.start_byte)
                    prop_line = f"  {key}: {new_text};\n{indent}"
                    replacements.append((ins_pos, ins_pos, prop_line))
                else:
                    diags.error(
                        "E1004",
                        f"Property '{key}' not found on target '{ent.qualified_path}'",
                        ent.span,
                        object_id=ent.uid,
                    )
                    return PatchResult(False, cur_rev, None, None, "", diags)

        elif op_kind == "add":
            ent = _find_target_entity(model, target_str)
            if ent is None:
                diags.error("E2010", f"Patch parent target '{target_str}' not found")
                return PatchResult(False, cur_rev, None, None, "", diags)
            ckind = str(op.get("kind", ""))
            cname = str(op.get("name", ""))
            if "body" in op:
                body = str(op["body"]).strip()
            elif isinstance(op.get("properties"), dict):
                body = " ".join(f"{pk}: {_format_patch_value(pv)};" for pk, pv in op["properties"].items())
            else:
                diags.error("E1002", "'add' op requires 'body' or 'properties'")
                return PatchResult(False, cur_rev, None, None, "", diags)
            ins_pos = ent.span.end_byte - 1
            indent = _entity_indent(source, ent.span.start_byte)
            child_txt = f"  {ckind} {cname} {{ {body} }}\n{indent}"
            replacements.append((ins_pos, ins_pos, child_txt))

        elif op_kind == "delete":
            ent = _find_target_entity(model, target_str)
            if ent is not None and not op.get("key"):
                s_b, e_b = ent.span.start_byte, ent.span.end_byte
                # Also trim trailing newline/leading indent on the same line if clean
                ls = source.rfind("\n", 0, s_b) + 1
                if source[ls:s_b].strip() == "":
                    s_b = ls
                    if e_b < len(source) and source[e_b] == "\n":
                        e_b += 1
                replacements.append((s_b, e_b, ""))
            else:
                # Try `<entity>.<property>` deletion
                prop_key = op.get("key")
                if not prop_key and "." in target_str:
                    parent_t, prop_key = target_str.rsplit(".", 1)
                    ent = _find_target_entity(model, parent_t)
                if ent is None or not prop_key or ent.ast_node is None:
                    diags.error("E2010", f"Delete target '{target_str}' not found")
                    return PatchResult(False, cur_rev, None, None, "", diags)
                pdecl = next(
                    (m for m in ent.ast_node.members if isinstance(m, PropertyDecl) and m.key == prop_key),
                    None,
                )
                if pdecl is None:
                    diags.error("E1004", f"Property '{prop_key}' not found on '{ent.qualified_path}'")
                    return PatchResult(False, cur_rev, None, None, "", diags)
                replacements.append((pdecl.span.start_byte, pdecl.span.end_byte, ""))

        elif op_kind == "rename":
            ent = _find_target_entity(model, target_str)
            new_name = str(op.get("new_name", "")).strip()
            if ent is None or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", new_name):
                diags.error("E2010", f"Invalid rename target '{target_str}' or new_name '{new_name}'")
                return PatchResult(False, cur_rev, None, None, "", diags)
            head_slice = source[ent.span.start_byte:ent.span.end_byte]
            m_nm = re.match(rf"^({re.escape(ent.kind)}\s+)({re.escape(ent.name)})\b", head_slice)
            if not m_nm:
                diags.error("E1004", f"Cannot locate header identifier for '{ent.qualified_path}'")
                return PatchResult(False, cur_rev, None, None, "", diags)
            nm_s = ent.span.start_byte + m_nm.start(2)
            nm_e = ent.span.start_byte + m_nm.end(2)
            replacements.append((nm_s, nm_e, new_name))

        elif op_kind == "move":
            ent = _find_target_entity(model, target_str)
            if ent is None:
                diags.error("E2010", f"Move target '{target_str}' not found")
                return PatchResult(False, cur_rev, None, None, "", diags)
            if "delta" in op:
                d_txt = _format_patch_value(op["delta"])
                dxy = _parse_xy_pair(d_txt)
                if dxy is None:
                    diags.error("E1001", f"Invalid 2D move delta: {d_txt!r}")
                    return PatchResult(False, cur_rev, None, None, "", diags)
                dx, dy = dxy
                moved_any = False
                for pkey in ("origin", "start", "end"):
                    if pkey in ent.property_spans and isinstance(ent.properties.get(pkey), tuple):
                        pt = ent.properties[pkey]
                        nx = round(pt[0].to_mm() + dx, 2)
                        ny = round(pt[1].to_mm() + dy, 2)
                        vspan = ent.property_spans[pkey]
                        nx_s = int(nx) if nx == int(nx) else nx
                        ny_s = int(ny) if ny == int(ny) else ny
                        replacements.append((vspan.start_byte, vspan.end_byte, f"({nx_s}mm, {ny_s}mm)"))
                        moved_any = True
                if not moved_any:
                    diags.error("E1004", f"Target '{ent.qualified_path}' has no origin/start/end to move")
                    return PatchResult(False, cur_rev, None, None, "", diags)
            else:
                if "origin" not in ent.property_spans:
                    diags.error("E1004", f"Target '{ent.qualified_path}' has no 'origin' property for '=' move")
                    return PatchResult(False, cur_rev, None, None, "", diags)
                vspan = ent.property_spans["origin"]
                replacements.append((vspan.start_byte, vspan.end_byte, _format_patch_value(op["value"])))

        else:
            diags.error("E1004", f"Unsupported patch op {op_kind!r}")
            return PatchResult(False, cur_rev, None, None, "", diags)

    # Reject duplicate or overlapping edit spans
    sorted_asc = sorted(replacements, key=lambda r: (r[0], r[1]))
    for i in range(1, len(sorted_asc)):
        prev_s, prev_e, _ = sorted_asc[i - 1]
        cur_s, cur_e, _ = sorted_asc[i]
        if (prev_s == cur_s and prev_e == cur_e) or cur_s < prev_e:
            diags.error(
                "E1005",
                f"Overlapping patch operations detected on source range [{prev_s}..{prev_e}] and [{cur_s}..{cur_e}]",
            )
            return PatchResult(False, cur_rev, None, None, "", diags)

    replacements.sort(key=lambda r: (r[0], r[1]), reverse=True)
    updated = source
    for s, e, txt in replacements:
        updated = updated[:s] + txt + updated[e:]

    val_diags = DiagnosticBag()
    new_doc = parse_source(updated, filename, val_diags)
    new_model = SemanticAnalyzer(new_doc, val_diags).analyze()
    build_geometry(new_model, val_diags)
    if val_diags.has_errors():
        return PatchResult(False, cur_rev, None, None, "", val_diags)

    new_ir = build_ir(new_model)
    diff_lines = list(
        difflib.unified_diff(
            source.splitlines(keepends=True),
            updated.splitlines(keepends=True),
            fromfile=f"{filename} ({cur_rev})",
            tofile=f"{filename} ({new_ir['revision_id']})",
        )
    )
    return PatchResult(
        ok=True,
        base_revision=cur_rev,
        new_revision=new_ir["revision_id"],
        updated_source=updated,
        diff="".join(diff_lines),
        diagnostics=val_diags,
    )


def auto_fix_clashes(
    source: str,
    filename: str = "model.arch",
    *,
    max_passes: int = 4,
    max_rounds: int | None = None,
) -> PatchResult:
    """Closed-loop AI/Studio auto-repair: iteratively applies clash `fix_hints` cleanly."""
    from .clash import detect_clashes

    passes = max_rounds if max_rounds is not None else max_passes
    cur_src = source
    init_diags = DiagnosticBag()
    doc0 = parse_source(source, filename, init_diags)
    if init_diags.has_errors():
        return PatchResult(False, "", None, None, "", init_diags)
    m0 = SemanticAnalyzer(doc0, init_diags).analyze()
    if init_diags.has_errors():
        return PatchResult(False, "", None, None, "", init_diags)
    base_rev = build_ir(m0)["revision_id"]
    applied_patches: list[str] = []

    for _ in range(passes):
        d = DiagnosticBag()
        doc = parse_source(cur_src, filename, d)
        model = SemanticAnalyzer(doc, d).analyze()
        pgeoms = build_geometry(model, d)
        if d.has_errors() or not pgeoms:
            break
        rev = build_ir(model)["revision_id"]
        rep = detect_clashes(pgeoms[0], model)
        seen_targets: set[str] = set()
        stmts: list[str] = []
        for f in rep["findings"]:
            for h in f.get("fix_hints", []):
                sp = h.get("suggested_patch")
                tgt = f"{h.get('target')}:{h.get('property', '')}"
                if sp and tgt not in seen_targets:
                    seen_targets.add(tgt)
                    stmts.append(sp)
                    break
        if not stmts:
            break
        applied_any = False
        batch_res = preview_patch(cur_src, filename, f"@{rev}\n" + "\n".join(stmts))
        if batch_res.ok and batch_res.updated_source is not None:
            cur_src = batch_res.updated_source
            applied_patches.extend(stmts)
            applied_any = True
        else:
            for st in stmts:
                d_sub = DiagnosticBag()
                m_sub = SemanticAnalyzer(parse_source(cur_src, filename, d_sub), d_sub).analyze()
                r_sub = build_ir(m_sub)["revision_id"]
                one_res = preview_patch(cur_src, filename, f"@{r_sub} {st}")
                if one_res.ok and one_res.updated_source is not None:
                    cur_src = one_res.updated_source
                    applied_patches.append(st)
                    applied_any = True
        if not applied_any:
            break

    final_diags = DiagnosticBag()
    fdoc = parse_source(cur_src, filename, final_diags)
    fmodel = SemanticAnalyzer(fdoc, final_diags).analyze()
    fpgeoms = build_geometry(fmodel, final_diags)
    rem_errs = detect_clashes(fpgeoms[0], fmodel)["summary"]["errors"] if fpgeoms and not final_diags.has_errors() else 0
    new_rev = build_ir(fmodel)["revision_id"]
    diff_lines = list(
        difflib.unified_diff(
            source.splitlines(keepends=True),
            cur_src.splitlines(keepends=True),
            fromfile=f"{filename} ({base_rev})",
            tofile=f"{filename} ({new_rev})",
        )
    )
    return PatchResult(
        ok=not final_diags.has_errors(),
        base_revision=base_rev,
        new_revision=new_rev,
        updated_source=cur_src,
        diff="".join(diff_lines),
        diagnostics=final_diags,
        applied_patches=applied_patches,
        remaining_errors=rem_errs,
    )
