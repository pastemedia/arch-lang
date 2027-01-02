"""Semantic analysis, lexical scope resolution, dimensional type checking, and schema validation (Spec §3.3, §3.4, §3.5)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Optional

from .ast_nodes import (
    BinaryExpr,
    BoolExpr,
    CallExpr,
    ConstDecl,
    ConstraintDecl,
    Document,
    EntityDecl,
    Expr,
    IdentExpr,
    ListExpr,
    NumberExpr,
    ParenExpr,
    PropertyDecl,
    QuantityExpr,
    RefExpr,
    StringExpr,
    TupleExpr,
    UnaryExpr,
)
from .diagnostics import DiagnosticBag, Span
from .units import DimKind, Quantity, Ratio, RefValue

SUPPORTED_VERSIONS = {"0.1", "0.2", "0.3"}

# Fixed deterministic UUIDv5 namespace for ArchLang stable IDs
ARCHLANG_NAMESPACE = uuid.UUID("6e3f0b2c-9a6e-4c1b-8c7b-5d4e3f2a1b0c")


def stable_uuid(qualified_path: str) -> str:
    return str(uuid.uuid5(ARCHLANG_NAMESPACE, qualified_path))


# Schema definition: entity_kind -> (required_keys, allowed_keys, allowed_children)
ENTITY_SCHEMA: dict[str, tuple[set[str], set[str], set[str]]] = {
    "project": (
        {"units"},
        {"units", "label", "quality_policy"},
        {"site", "level", "material", "view", "export"},
    ),
    "site": (
        {"boundary"},
        {"boundary", "origin", "north_angle", "setbacks", "crs", "label"},
        set(),
    ),
    "level": (
        {"elevation", "height"},
        {"elevation", "height", "finish_datum", "label"},
        {
            "room", "wall", "slab", "column", "beam", "roof", "stair",
            "footing", "water_tank", "plumbing_run", "elec_panel", "elec_circuit", "fire_device",
            "furniture", "space", "layout",
        },
    ),
    "footing": (
        {"origin", "size", "depth"},
        {"origin", "size", "depth", "elevation", "material", "label"},
        set(),
    ),
    "water_tank": (
        {"origin", "capacity", "tank_type"},
        {"origin", "capacity", "tank_type", "elevation", "material", "label"},
        set(),
    ),
    "plumbing_run": (
        {"start", "end", "diameter", "system"},
        {"start", "end", "diameter", "system", "slope_pct", "elevation", "material", "label"},
        set(),
    ),
    "elec_panel": (
        {"origin", "panel_type"},
        {"origin", "panel_type", "earthing", "rated_current", "label"},
        set(),
    ),
    "elec_circuit": (
        {"load", "breaker", "phase"},
        {"load", "breaker", "phase", "panel", "circuit_type", "length", "label"},
        set(),
    ),
    "fire_device": (
        {"origin", "device_type"},
        {"origin", "device_type", "label"},
        set(),
    ),
    "room": (
        set(),  # requires either polygon OR (origin + size)
        {"origin", "size", "polygon", "label", "target_area", "finish", "use"},
        set(),
    ),
    "wall": (
        {"start", "end", "thickness", "height"},
        {"start", "end", "thickness", "height", "alignment", "material", "assembly", "label"},
        {"door", "window"},
    ),
    "door": (
        {"offset", "width", "height"},
        {"offset", "width", "height", "swing", "hand", "threshold", "material", "label"},
        set(),
    ),
    "window": (
        {"offset", "width", "height", "sill"},
        {"offset", "width", "height", "sill", "type", "frame", "material", "label"},
        set(),
    ),
    "slab": (
        {"boundary", "thickness"},
        {"boundary", "thickness", "material", "holes", "label"},
        set(),
    ),
    "column": (
        {"origin", "size", "height"},
        {"origin", "size", "height", "material", "family", "label"},
        set(),
    ),
    "beam": (
        {"start", "end", "width", "depth"},
        {"start", "end", "width", "depth", "elevation", "material", "family", "label"},
        set(),
    ),
    "roof": (
        {"boundary", "thickness"},
        {"boundary", "thickness", "roof_type", "slope", "overhang", "parapet_height", "elevation", "material", "label"},
        set(),
    ),
    "stair": (
        {"origin", "width", "rise", "run", "steps"},
        {"origin", "width", "rise", "run", "steps", "rotation", "material", "label"},
        set(),
    ),
    "furniture": (
        {"asset", "origin", "size"},
        {"asset", "origin", "size", "height", "rotation", "clearance", "anchor", "label"},
        set(),
    ),
    "material": (
        {"name"},
        {"name", "color", "colour", "density", "unit_rate", "rate_unit", "provenance"},
        set(),
    ),
    "view": (
        {"kind"},
        {"kind", "level", "direction", "cut_height", "scale", "crop", "layers", "label"},
        set(),
    ),
    "export": (
        {"format", "path"},
        {"format", "path", "view", "source", "options"},
        set(),
    ),
    # v0.2 intent entities
    "space": (
        {"usage"},
        {"usage", "target_area", "min_width", "max_width", "label"},
        set(),
    ),
    "layout": (
        {"boundary"},
        {"boundary", "seed", "max_time_ms", "grid_step"},
        set(),
    ),
}

# Known enum values for enum properties
ENUM_PROPERTIES: dict[str, set[str]] = {
    "units": {"mm", "cm", "m", "in", "ft"},
    "alignment": {"center", "left", "right"},
    "swing": {"in_left", "in_right", "out_left", "out_right", "sliding", "none"},
    "hand": {"left", "right"},
    "roof_type": {"flat", "gable", "hip", "shed"},
    "tank_type": {"sump", "oht", "septic", "rwh"},
    "system": {"supply", "waste", "soil", "vent", "rainwater", "fire_riser"},
    "panel_type": {"lt_main", "sub_db", "ev_db", "ups_db"},
    "phase": {"R", "Y", "B", "three_phase"},
    "circuit_type": {"lighting", "socket", "ac", "geyser", "kitchen", "ev_charger", "pump", "lift"},
    "device_type": {"extinguisher", "smoke_detector", "heat_detector", "hydrant", "wet_riser", "exit_sign", "emergency_light", "manual_call_point"},
    "kind": {"plan", "section", "elevation", "3d"},
    "direction": {"south", "north", "east", "west"},
    "format": {"svg", "dxf", "glb", "ifc", "csv", "json", "pdf"},
    "rate_unit": {"m3", "m2", "m", "item"},
    "use": {
        "living",
        "dining",
        "kitchen",
        "bedroom",
        "bathroom",
        "toilet",
        "verandah",
        "balcony",
        "corridor",
        "study",
        "storage",
        "utility",
        "garage",
        "office",
        "retail",
        "other",
    },
    "usage": {
        "living",
        "dining",
        "kitchen",
        "bedroom",
        "bathroom",
        "toilet",
        "verandah",
        "corridor",
        "study",
        "storage",
        "office",
        "other",
    },
}

LENGTH_PROPERTIES = {
    "elevation",
    "height",
    "thickness",
    "offset",
    "width",
    "sill",
    "depth",
    "cut_height",
    "min_width",
    "max_width",
    "clearance",
    "finish_datum",
    "grid_step",
    "overhang",
    "parapet_height",
    "rise",
    "run",
    "diameter",
}

COORD_PROPERTIES = {"origin", "size", "start", "end"}
POLYGON_PROPERTIES = {"boundary", "polygon"}
AREA_PROPERTIES = {"target_area"}
ANGLE_PROPERTIES = {"north_angle", "rotation", "slope"}
MONEY_PROPERTIES = {"unit_rate"}


@dataclass
class ResolvedEntity:
    uid: str
    kind: str
    name: str
    qualified_path: str
    parent_uid: Optional[str]
    span: Span
    properties: dict[str, Any] = field(default_factory=dict)
    property_spans: dict[str, Span] = field(default_factory=dict)
    children: list["ResolvedEntity"] = field(default_factory=list)
    constraints: list[dict[str, Any]] = field(default_factory=list)
    ast_node: Optional[EntityDecl] = None


@dataclass
class SemanticModel:
    version: str
    filename: str
    root_entities: list[ResolvedEntity]
    by_uid: dict[str, ResolvedEntity]
    by_path: dict[str, ResolvedEntity]
    constants: dict[str, Any]
    document: Document


class _Scope:
    def __init__(self, parent: Optional["_Scope"] = None, prefix: str = "") -> None:
        self.parent = parent
        self.prefix = prefix
        self.entities: dict[str, ResolvedEntity] = {}
        self.constants: dict[str, Any] = {}

    def lookup_entity(self, name: str) -> Optional[ResolvedEntity]:
        if name in self.entities:
            return self.entities[name]
        if self.parent is not None:
            return self.parent.lookup_entity(name)
        return None

    def lookup_const(self, name: str) -> tuple[bool, Any]:
        if name in self.constants:
            return True, self.constants[name]
        if self.parent is not None:
            return self.parent.lookup_const(name)
        return False, None


class SemanticAnalyzer:
    def __init__(self, doc: Document, diags: DiagnosticBag) -> None:
        self.doc = doc
        self.diags = diags
        self.by_uid: dict[str, ResolvedEntity] = {}
        self.by_path: dict[str, ResolvedEntity] = {}
        self.root_scope = _Scope()
        self.entity_scopes: dict[str, _Scope] = {}
        self._deferred_refs: list[tuple[ResolvedEntity, str, RefValue, Span]] = []

    def analyze(self) -> SemanticModel:
        if self.doc.version not in SUPPORTED_VERSIONS:
            self.diags.error(
                "E1003",
                f"Unsupported @version '{self.doc.version}'. Supported versions: {sorted(SUPPORTED_VERSIONS)}",
                self.doc.version_span,
            )

        roots: list[ResolvedEntity] = []
        for decl in self.doc.declarations:
            if isinstance(decl, EntityDecl):
                ent = self._register_entity(decl, self.root_scope, parent_uid=None, prefix="")
                if ent is not None:
                    roots.append(ent)
            elif type(decl).__name__ == "ImportDecl":
                self._resolve_import(decl)

        for decl in self.doc.declarations:
            if isinstance(decl, ConstDecl):
                val = self._eval_expr(decl.value, self.root_scope)
                self.root_scope.constants[decl.name] = val

        for root in roots:
            self._populate_entity(root)

        self._resolve_deferred_refs()

        return SemanticModel(
            version=self.doc.version,
            filename=self.doc.filename,
            root_entities=roots,
            by_uid=self.by_uid,
            by_path=self.by_path,
            constants=dict(self.root_scope.constants),
            document=self.doc,
        )

    def _resolve_import(self, imp: Any) -> None:
        from pathlib import Path
        from .parser import parse_source

        base_dir = Path(self.doc.filename).resolve().parent
        imp_path = (base_dir / imp.path).resolve()
        if not imp_path.is_relative_to(base_dir):
            self.diags.error(
                "E1004",
                f"Import path '{imp.path}' escapes project directory",
                imp.span,
            )
            return
        if not imp_path.is_file():
            self.diags.error(
                "E1004",
                f"Imported file '{imp.path}' not found",
                imp.span,
            )
            return
        seen = getattr(self, "_active_imports", set())
        if str(imp_path) in seen:
            self.diags.error(
                "E1005",
                f"Cyclic import detected for '{imp.path}'",
                imp.span,
            )
            return
        prev_seen = getattr(self, "_active_imports", set())
        self._active_imports = prev_seen | {str(imp_path)}
        try:
            imp_src = imp_path.read_text(encoding="utf-8")
            imp_doc = parse_source(imp_src, str(imp_path), self.diags)
            for decl in imp_doc.declarations:
                if isinstance(decl, ConstDecl):
                    val = self._eval_expr(decl.value, self.root_scope)
                    self.root_scope.constants[f"{imp.alias}_{decl.name}"] = val
                elif isinstance(decl, EntityDecl):
                    self._register_entity(decl, self.root_scope, parent_uid=None, prefix=imp.alias)
        finally:
            self._active_imports = prev_seen

    def _resolve_deferred_refs(self) -> None:
        for ent, key, ref, span in self._deferred_refs:
            target = self.by_uid.get(ref.resolved_id or "")
            if target is None or len(ref.path) < 2 or ref.path[-1] not in target.properties:
                self.diags.error(
                    "E2010",
                    f"Forward reference '@{'.'.join(ref.path)}' could not be resolved",
                    span,
                    object_id=ent.uid,
                )
                continue
            val = target.properties[ref.path[-1]]
            if key in POLYGON_PROPERTIES and (
                not isinstance(val, list)
                or not all(
                    isinstance(pt, tuple)
                    and len(pt) == 2
                    and all(isinstance(c, Quantity) and c.kind == DimKind.LENGTH for c in pt)
                    for pt in val
                )
            ):
                self.diags.error(
                    "E1001",
                    f"Property '{key}' requires a list of 2D Length coordinates",
                    span,
                    object_id=ent.uid,
                )
                continue
            ent.properties[key] = val

    def _register_entity(
        self,
        decl: EntityDecl,
        parent_scope: _Scope,
        parent_uid: Optional[str],
        prefix: str,
    ) -> Optional[ResolvedEntity]:
        if decl.kind not in ENTITY_SCHEMA:
            self.diags.error("E1004", f"Unknown entity type '{decl.kind}'", decl.span)
            return None

        if decl.name in parent_scope.entities:
            prev = parent_scope.entities[decl.name]
            self.diags.error(
                "E1005",
                f"Duplicate entity identifier '{decl.name}' in scope",
                decl.span,
                related_spans=[prev.span],
            )
            return None

        qpath = f"{prefix}.{decl.name}" if prefix else decl.name
        uid = stable_uuid(qpath)
        ent = ResolvedEntity(
            uid=uid,
            kind=decl.kind,
            name=decl.name,
            qualified_path=qpath,
            parent_uid=parent_uid,
            span=decl.span,
            ast_node=decl,
        )
        parent_scope.entities[decl.name] = ent
        self.by_uid[uid] = ent
        self.by_path[qpath] = ent

        child_scope = _Scope(parent=parent_scope, prefix=qpath)
        self.entity_scopes[uid] = child_scope

        _, _, allowed_children = ENTITY_SCHEMA[decl.kind]
        for member in decl.members:
            if isinstance(member, EntityDecl):
                if member.kind not in allowed_children:
                    self.diags.error(
                        "E1004",
                        f"Entity '{member.kind}' is not allowed inside '{decl.kind}'",
                        member.span,
                        object_id=uid,
                    )
                    continue
                child = self._register_entity(member, child_scope, parent_uid=uid, prefix=qpath)
                if child is not None:
                    ent.children.append(child)

        return ent

    def _populate_entity(self, ent: ResolvedEntity) -> None:
        assert ent.ast_node is not None
        scope = self.entity_scopes[ent.uid]
        required_keys, allowed_keys, _ = ENTITY_SCHEMA[ent.kind]

        for member in ent.ast_node.members:
            if isinstance(member, ConstDecl):
                scope.constants[member.name] = self._eval_expr(member.value, scope)

        for member in ent.ast_node.members:
            if isinstance(member, PropertyDecl):
                if member.key not in allowed_keys:
                    self.diags.error(
                        "E1004",
                        f"Unknown property '{member.key}' on {ent.kind} '{ent.name}'",
                        member.span,
                        object_id=ent.uid,
                    )
                    continue
                if member.key in ent.properties:
                    self.diags.error(
                        "E1005",
                        f"Duplicate property '{member.key}' on {ent.kind} '{ent.name}'",
                        member.span,
                        object_id=ent.uid,
                    )
                    continue
                val = self._eval_property_value(member.key, member.value, scope, ent.uid)
                ent.properties[member.key] = val
                ent.property_spans[member.key] = member.value.span

        # Constraints (v0.2 layout predicates like inside/nonoverlap/adjacent/daylight_score/compactness)
        for member in ent.ast_node.members:
            if isinstance(member, ConstraintDecl):
                c_record = self._eval_constraint(member, scope)
                ent.constraints.append(c_record)

        for rk in sorted(required_keys):
            if rk not in ent.properties:
                self.diags.error(
                    "E1004",
                    f"Missing required property '{rk}' on {ent.kind} '{ent.name}'",
                    ent.span,
                    object_id=ent.uid,
                )

        if ent.kind == "room":
            has_poly = "polygon" in ent.properties
            has_rect = "origin" in ent.properties and "size" in ent.properties
            if not has_poly and not has_rect:
                self.diags.error(
                    "E1004",
                    f"Room '{ent.name}' must define either 'polygon' or both 'origin' and 'size'",
                    ent.span,
                    object_id=ent.uid,
                )

        for child in ent.children:
            self._populate_entity(child)

    def _eval_constraint(self, c: ConstraintDecl, scope: _Scope) -> dict[str, Any]:
        """Parse & resolve constraint predicate call arguments without failing on solver built-ins."""
        rec: dict[str, Any] = {
            "kind": c.kind,
            "weight": float(c.weight) if c.weight is not None else 1.0,
            "span": c.span.to_dict(),
        }
        if isinstance(c.expr, CallExpr):
            rec["predicate"] = c.expr.callee
            resolved_args: list[Any] = []
            for a in c.expr.args:
                resolved_args.append(self._eval_expr(a, scope))
            rec["args"] = resolved_args
        else:
            rec["predicate"] = "expr"
            rec["args"] = [self._eval_expr(c.expr, scope)]
        return rec

    def _eval_property_value(
        self, key: str, expr: Expr, scope: _Scope, object_id: str
    ) -> Any:
        if key in ENUM_PROPERTIES and isinstance(expr, IdentExpr):
            if expr.name not in ENUM_PROPERTIES[key]:
                self.diags.error(
                    "E1001",
                    f"Invalid enum value '{expr.name}' for '{key}'. Expected one of {sorted(ENUM_PROPERTIES[key])}",
                    expr.span,
                    object_id=object_id,
                )
                return expr.name
            return expr.name

        val = self._eval_expr(expr, scope)
        if val is None:
            return None

        # Dereference property references like `boundary: @S.boundary;` (Spec §3.5)
        if isinstance(val, RefValue) and key in POLYGON_PROPERTIES and val.resolved_id is not None:
            target = self.by_uid.get(val.resolved_id)
            if target is not None and len(val.path) >= 2:
                if val.path[-1] in target.properties:
                    val = target.properties[val.path[-1]]
                else:
                    owner = self.by_uid.get(object_id)
                    if owner is not None:
                        self._deferred_refs.append((owner, key, val, expr.span))
                    return val

        if key in LENGTH_PROPERTIES:
            if not isinstance(val, Quantity) or val.kind != DimKind.LENGTH:
                self.diags.error(
                    "E1001",
                    f"Property '{key}' requires a dimensioned Length (e.g. 230mm, 3m); bare numbers or other types are not allowed",
                    expr.span,
                    object_id=object_id,
                )
                return None

        elif key in AREA_PROPERTIES:
            if not isinstance(val, Quantity) or val.kind != DimKind.AREA:
                self.diags.error(
                    "E1001",
                    f"Property '{key}' requires a dimensioned Area (e.g. 24m2)",
                    expr.span,
                    object_id=object_id,
                )
                return None

        elif key in ANGLE_PROPERTIES:
            if not isinstance(val, Quantity) or val.kind != DimKind.ANGLE:
                self.diags.error(
                    "E1001",
                    f"Property '{key}' requires an Angle (e.g. 90deg)",
                    expr.span,
                    object_id=object_id,
                )
                return None

        elif key in MONEY_PROPERTIES:
            if not isinstance(val, Quantity) or val.kind != DimKind.MONEY:
                self.diags.error(
                    "E1001",
                    f"Property '{key}' requires a Money quantity (e.g. 5000 INR)",
                    expr.span,
                    object_id=object_id,
                )
                return None

        elif key in COORD_PROPERTIES:
            if not isinstance(val, tuple) or len(val) not in (2, 3) or not all(
                isinstance(c, Quantity) and c.kind == DimKind.LENGTH for c in val
            ):
                self.diags.error(
                    "E1001",
                    f"Property '{key}' requires a coordinate tuple of dimensioned Lengths, e.g. (0mm, 0mm)",
                    expr.span,
                    object_id=object_id,
                )
                return None

        elif key in POLYGON_PROPERTIES:
            if not isinstance(val, list) or not all(
                isinstance(pt, tuple)
                and len(pt) == 2
                and all(isinstance(c, Quantity) and c.kind == DimKind.LENGTH for c in pt)
                for pt in val
            ):
                self.diags.error(
                    "E1001",
                    f"Property '{key}' requires a list of 2D Length coordinates, e.g. [(0m, 0m), (6m, 0m), (6m, 4m), (0m, 4m)]",
                    expr.span,
                    object_id=object_id,
                )
                return None

        elif key in ENUM_PROPERTIES:
            if not isinstance(val, str) or val not in ENUM_PROPERTIES[key]:
                self.diags.error(
                    "E1001",
                    f"Invalid enum value {val!r} for '{key}'. Expected one of {sorted(ENUM_PROPERTIES[key])}",
                    expr.span,
                    object_id=object_id,
                )
                return None

        return val

    def _eval_expr(self, expr: Expr, scope: _Scope) -> Any:
        if isinstance(expr, QuantityExpr):
            try:
                return Quantity.from_literal(expr.number_text, expr.unit)
            except (ValueError, OverflowError) as exc:
                self.diags.error("E1001", str(exc), expr.span)
                return None

        if isinstance(expr, NumberExpr):
            return Decimal(expr.text)

        if isinstance(expr, StringExpr):
            return expr.value

        if isinstance(expr, BoolExpr):
            return expr.value

        if isinstance(expr, ParenExpr):
            return self._eval_expr(expr.inner, scope)

        if isinstance(expr, IdentExpr):
            found, val = scope.lookup_const(expr.name)
            if found:
                return val
            self.diags.error("E2010", f"Undefined identifier '{expr.name}'", expr.span)
            return None

        if isinstance(expr, RefExpr):
            return self._resolve_ref(expr, scope)

        if isinstance(expr, TupleExpr):
            vals = [self._eval_expr(e, scope) for e in expr.elements]
            if any(v is None for v in vals):
                return None
            return tuple(vals)

        if isinstance(expr, ListExpr):
            vals = [self._eval_expr(e, scope) for e in expr.elements]
            if any(v is None for v in vals):
                return None
            return vals

        if isinstance(expr, UnaryExpr):
            v = self._eval_expr(expr.operand, scope)
            if v is None:
                return None
            if expr.op == "-":
                if isinstance(v, (Decimal, Quantity)):
                    return -v
                self.diags.error("E1001", f"Cannot negate {type(v).__name__}", expr.span)
                return None
            if expr.op == "!":
                if isinstance(v, bool):
                    return not v
                self.diags.error("E1001", f"Cannot apply '!' to {type(v).__name__}", expr.span)
                return None

        if isinstance(expr, BinaryExpr):
            return self._eval_binary(expr, scope)

        if isinstance(expr, CallExpr):
            return self._eval_call(expr, scope)

        return None

    def _resolve_ref(self, expr: RefExpr, scope: _Scope) -> Optional[RefValue]:
        head = scope.lookup_entity(expr.parts[0])
        if head is None:
            self.diags.error(
                "E2010",
                f"Reference '@{'.'.join(expr.parts)}' could not be resolved",
                expr.span,
            )
            return None
        cur = head
        for i, seg in enumerate(expr.parts[1:], start=1):
            child_scope = self.entity_scopes.get(cur.uid)
            if child_scope and seg in child_scope.entities:
                cur = child_scope.entities[seg]
            elif i == len(expr.parts) - 1 and seg in ENTITY_SCHEMA[cur.kind][1]:
                # Property reference on entity, e.g. @S.boundary
                return RefValue(path=tuple(expr.parts), resolved_id=cur.uid)
            else:
                self.diags.error(
                    "E2010",
                    f"Reference '@{'.'.join(expr.parts)}': '{seg}' not found inside '{cur.name}'",
                    expr.span,
                )
                return None
        return RefValue(path=tuple(expr.parts), resolved_id=cur.uid)

    def _eval_binary(self, expr: BinaryExpr, scope: _Scope) -> Any:
        left = self._eval_expr(expr.left, scope)
        right = self._eval_expr(expr.right, scope)
        if left is None or right is None:
            return None
        op = expr.op
        try:
            if op == "+":
                if isinstance(left, Quantity) and isinstance(right, Quantity):
                    return left.add(right)
                if isinstance(left, Decimal) and isinstance(right, Decimal):
                    return left + right
                raise TypeError(f"Cannot add {type(left).__name__} and {type(right).__name__}")
            if op == "-":
                if isinstance(left, Quantity) and isinstance(right, Quantity):
                    return left.sub(right)
                if isinstance(left, Decimal) and isinstance(right, Decimal):
                    return left - right
                raise TypeError(f"Cannot subtract {type(right).__name__} from {type(left).__name__}")
            if op == "*":
                if isinstance(left, Quantity) and isinstance(right, Decimal):
                    return left.mul_scalar(right)
                if isinstance(left, Decimal) and isinstance(right, Quantity):
                    return right.mul_scalar(left)
                if isinstance(left, Quantity) and isinstance(right, Quantity):
                    return left.mul_quantity(right)
                if isinstance(left, Decimal) and isinstance(right, Decimal):
                    return left * right
                raise TypeError(f"Cannot multiply {type(left).__name__} and {type(right).__name__}")
            if op == "/":
                if isinstance(left, Quantity) and isinstance(right, Decimal):
                    return left.div_scalar(right)
                if isinstance(left, Quantity) and isinstance(right, Quantity):
                    return left.div_quantity(right)
                if isinstance(left, Decimal) and isinstance(right, Decimal):
                    if right == 0:
                        raise ZeroDivisionError("Division by zero")
                    return left / right
                raise TypeError(f"Cannot divide {type(left).__name__} by {type(right).__name__}")
            if op == "==":
                return left == right
            if op == "!=":
                return left != right
            if op == "<":
                return left < right
            if op == "<=":
                return left <= right
            if op == ">":
                return left > right
            if op == ">=":
                return left >= right
        except ZeroDivisionError:
            self.diags.error("E1006", "Division by zero in expression", expr.span)
            return None
        except TypeError as exc:
            self.diags.error("E1001", str(exc), expr.span)
            return None
        return None

    def _eval_call(self, expr: CallExpr, scope: _Scope) -> Any:
        args = [self._eval_expr(a, scope) for a in expr.args]
        if any(a is None for a in args):
            return None

        if expr.callee == "ratio":
            if len(args) != 2 or not all(isinstance(a, Decimal) for a in args):
                self.diags.error("E1001", "ratio(num, den) expects two scalar numbers", expr.span)
                return None
            if args[1] == 0:
                self.diags.error("E1006", "ratio() denominator cannot be zero", expr.span)
                return None
            return Ratio(args[0], args[1])

        if expr.callee == "all":
            if not all(isinstance(a, bool) for a in args):
                self.diags.error("E1001", "all(...) expects boolean arguments", expr.span)
                return None
            return all(args)

        if expr.callee == "any":
            if not all(isinstance(a, bool) for a in args):
                self.diags.error("E1001", "any(...) expects boolean arguments", expr.span)
                return None
            return any(args)

        if expr.callee == "not":
            if len(args) != 1 or not isinstance(args[0], bool):
                self.diags.error("E1001", "not(x) expects one boolean argument", expr.span)
                return None
            return not args[0]

        if expr.callee in ("min", "max"):
            if not args:
                self.diags.error("E1001", f"{expr.callee}() requires at least one argument", expr.span)
                return None
            try:
                return min(args) if expr.callee == "min" else max(args)
            except TypeError as exc:
                self.diags.error("E1001", str(exc), expr.span)
                return None

        if expr.callee == "abs":
            if len(args) != 1:
                self.diags.error("E1001", "abs(x) expects one argument", expr.span)
                return None
            v = args[0]
            if isinstance(v, Decimal):
                return abs(v)
            if isinstance(v, Quantity):
                return Quantity(v.kind, abs(v.canonical), abs(v.display_value), v.display_unit)
            self.diags.error("E1001", "abs(x) expects number or quantity", expr.span)
            return None

        self.diags.error("E1004", f"Unknown built-in function '{expr.callee}'", expr.span)
        return None
