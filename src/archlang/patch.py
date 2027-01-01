"""Revisioned lossless CST patch engine (Spec §8, §9, §10 — archpatch/0.1)."""

from __future__ import annotations

import difflib
import json
from dataclasses import dataclass
from typing import Any

from .diagnostics import DiagnosticBag
from .geom2d import build_geometry
from .ir import build_ir
from .parser import parse_source
from .sema import SemanticAnalyzer, SemanticModel


@dataclass
class PatchResult:
    ok: bool
    base_revision: str
    new_revision: str | None
    updated_source: str | None
    diff: str
    diagnostics: DiagnosticBag


def _format_patch_value(val: Any) -> str:
    if isinstance(val, dict) and "number" in val and "unit" in val:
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


def _find_target_entity(model: SemanticModel, target: str):
    # Support full qualified path (residence.ground.W01.D01) or suffix path (ground.W01.D01)
    if target in model.by_path:
        return model.by_path[target]
    matches = [
        ent for path, ent in model.by_path.items() if path.endswith(f".{target}") or path == target
    ]
    if len(matches) == 1:
        return matches[0]
    return None


def preview_patch(
    source: str, filename: str, patch_obj: dict[str, Any]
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

    if patch_obj.get("schema") != "archpatch/0.1":
        diags.error(
            "E1003",
            f"Unsupported patch schema {patch_obj.get('schema')!r}; expected 'archpatch/0.1'",
        )
        return PatchResult(False, cur_rev, None, None, "", diags)

    req_rev = patch_obj.get("base_revision")
    if not isinstance(req_rev, str) or not req_rev:
        diags.error(
            "E4201",
            f"Patch must specify non-empty 'base_revision' (current revision is '{cur_rev}')",
        )
        return PatchResult(False, cur_rev, None, None, "", diags)
    if req_rev != cur_rev:
        diags.error(
            "E4201",
            f"Stale base_revision '{req_rev}' does not match current revision '{cur_rev}'",
        )
        return PatchResult(False, cur_rev, None, None, "", diags)

    ops = patch_obj.get("ops", [])
    if not isinstance(ops, list) or not ops:
        diags.error("E1002", "Patch 'ops' must be a non-empty list")
        return PatchResult(False, cur_rev, None, None, "", diags)

    # Collect byte-span replacements so we only touch targeted AST ranges (preserving comments/trivia!)
    replacements: list[tuple[int, int, str]] = []
    for op in ops:
        if op.get("op") != "set":
            diags.error("E1004", f"Unsupported patch op {op.get('op')!r}")
            return PatchResult(False, cur_rev, None, None, "", diags)
        target_str = op.get("target", "")
        key = op.get("key", "")
        ent = _find_target_entity(model, target_str)
        if ent is None:
            diags.error("E2010", f"Patch target '{target_str}' not found")
            return PatchResult(False, cur_rev, None, None, "", diags)
        if key not in ent.property_spans:
            diags.error(
                "E1004",
                f"Property '{key}' not found on target '{ent.qualified_path}'",
                ent.span,
                object_id=ent.uid,
            )
            return PatchResult(False, cur_rev, None, None, "", diags)
        vspan = ent.property_spans[key]
        try:
            new_text = _format_patch_value(op["value"])
        except (KeyError, ValueError) as exc:
            diags.error("E1001", str(exc))
            return PatchResult(False, cur_rev, None, None, "", diags)
        replacements.append((vspan.start_byte, vspan.end_byte, new_text))

    # Reject duplicate or overlapping edit spans
    sorted_asc = sorted(replacements, key=lambda r: (r[0], r[1]))
    for i in range(1, len(sorted_asc)):
        prev_s, prev_e, _ = sorted_asc[i - 1]
        cur_s, cur_e, _ = sorted_asc[i]
        if cur_s < prev_e:
            diags.error(
                "E1005",
                f"Overlapping patch operations detected on source range [{prev_s}..{prev_e}] and [{cur_s}..{cur_e}]",
            )
            return PatchResult(False, cur_rev, None, None, "", diags)

    # Apply replacements from back to front so earlier offsets stay valid
    replacements.sort(key=lambda r: r[0], reverse=True)
    updated = source
    for s, e, txt in replacements:
        updated = updated[:s] + txt + updated[e:]

    # Re-parse, type-check, and geometrically validate the patched source before approving!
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
