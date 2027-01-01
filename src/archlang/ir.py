"""Canonical ArchIR serialization and deterministic SHA-256 hashing (Spec §4)."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any

from .sema import ResolvedEntity, SemanticModel
from .units import Quantity, Ratio, RefValue


def _serialize_value(val: Any) -> Any:
    if isinstance(val, Quantity):
        return val.to_ir_dict()
    if isinstance(val, Ratio):
        return val.to_ir_dict()
    if isinstance(val, RefValue):
        return val.to_ir_dict()
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, tuple):
        return {"type": "tuple", "elements": [_serialize_value(v) for v in val]}
    if isinstance(val, list):
        return [_serialize_value(v) for v in val]
    if isinstance(val, dict):
        return {k: _serialize_value(v) for k, v in sorted(val.items())}
    return val


def _serialize_entity(ent: ResolvedEntity) -> dict[str, Any]:
    return {
        "uid": ent.uid,
        "kind": ent.kind,
        "name": ent.name,
        "qualified_path": ent.qualified_path,
        "parent_uid": ent.parent_uid,
        "properties": {k: _serialize_value(v) for k, v in sorted(ent.properties.items())},
        "constraints": [_serialize_value(c) for c in ent.constraints],
        "children": [_serialize_entity(c) for c in ent.children],
    }


def build_ir(model: SemanticModel) -> dict[str, Any]:
    """Build canonical, deterministic ArchIR graph with semantic SHA-256 hash."""
    body = {
        "ir_schema": "archir/0.2",
        "language_version": model.version,
        "coordinate_frame": {"x": "east", "y": "north", "z": "up", "handedness": "right"},
        "entities": [_serialize_entity(e) for e in model.root_entities],
    }
    canonical_bytes = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    semantic_hash = hashlib.sha256(canonical_bytes).hexdigest()
    return {
        "semantic_hash": semantic_hash,
        "revision_id": f"r-{semantic_hash[:12]}",
        **body,
    }


def ir_to_canonical_json(ir: dict[str, Any]) -> str:
    return json.dumps(ir, indent=2, sort_keys=True) + "\n"
