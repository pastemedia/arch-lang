"""Semantic analysis, lexical scope resolution, dimensional type checking, and schema validation (Spec §3.3, §3.4, §3.5)."""

from __future__ import annotations

import copy
import math
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Optional

from .ast_nodes import (
    BinaryExpr,
    BoolExpr,
    CallExpr,
    CloneDecl,
    ConstDecl,
    ConstraintDecl,
    Document,
    EntityDecl,
    Expr,
    IdentExpr,
    ImportDecl,
    ListExpr,
    Member,
    ModuleDecl,
    NumberExpr,
    ParenExpr,
    PropertyDecl,
    QuantityExpr,
    RefExpr,
    RepeatDecl,
    StringExpr,
    TupleExpr,
    UnaryExpr,
    UseDecl,
)
from .diagnostics import DiagnosticBag, Span
from .units import DimKind, Quantity, Ratio, RefValue

SUPPORTED_VERSIONS = {"0.1", "0.2", "0.3", "0.4", "0.5", "1.0"}

# Fixed deterministic UUIDv5 namespace for ArchLang stable IDs
ARCHLANG_NAMESPACE = uuid.UUID("6e3f0b2c-9a6e-4c1b-8c7b-5d4e3f2a1b0c")


def stable_uuid(qualified_path: str) -> str:
    return str(uuid.uuid5(ARCHLANG_NAMESPACE, qualified_path))


# Schema definition: entity_kind -> (required_keys, allowed_keys, allowed_children)
ENTITY_SCHEMA: dict[str, tuple[set[str], set[str], set[str]]] = {
    "project": (
        {"units"},
        {"units", "label", "quality_policy"},
        {"site", "grid", "level", "material", "view", "export"},
    ),
    "grid": (
        {"x", "y"},
        {"x", "y", "origin", "rotation", "label"},
        set(),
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
            "grid", "room", "wall", "slab", "column", "beam", "roof", "stair",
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
        self.modules: dict[str, tuple[ModuleDecl, "_Scope"]] = {}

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

    def lookup_module(self, name: str) -> Optional[tuple[ModuleDecl, "_Scope"]]:
        if name in self.modules:
            return self.modules[name]
        if self.parent is not None:
            return self.parent.lookup_module(name)
        return None


def _rewrite_refs_in_expr(expr: Expr, rename_map: dict[str, str]) -> Expr:
    if not rename_map:
        return expr
    if isinstance(expr, RefExpr):
        if expr.parts and expr.parts[0] in rename_map:
            return RefExpr([rename_map[expr.parts[0]]] + list(expr.parts[1:]), expr.span)
        return expr
    if isinstance(expr, CallExpr):
        return CallExpr(expr.callee, [_rewrite_refs_in_expr(a, rename_map) for a in expr.args], expr.span)
    if isinstance(expr, TupleExpr):
        return TupleExpr([_rewrite_refs_in_expr(e, rename_map) for e in expr.elements], expr.span)
    if isinstance(expr, ListExpr):
        return ListExpr([_rewrite_refs_in_expr(e, rename_map) for e in expr.elements], expr.span)
    if isinstance(expr, UnaryExpr):
        return UnaryExpr(expr.op, _rewrite_refs_in_expr(expr.operand, rename_map), expr.span)
    if isinstance(expr, BinaryExpr):
        return BinaryExpr(
            expr.op,
            _rewrite_refs_in_expr(expr.left, rename_map),
            _rewrite_refs_in_expr(expr.right, rename_map),
            expr.span,
        )
    if isinstance(expr, ParenExpr):
        return ParenExpr(_rewrite_refs_in_expr(expr.inner, rename_map), expr.span)
    return expr


def _rewrite_refs_in_member(member: Member, rename_map: dict[str, str]) -> Member:
    if not rename_map:
        return copy.deepcopy(member)
    if isinstance(member, PropertyDecl):
        return PropertyDecl(member.key, _rewrite_refs_in_expr(member.value, rename_map), member.span, member.leading_trivia)
    if isinstance(member, ConstDecl):
        return ConstDecl(member.name, _rewrite_refs_in_expr(member.value, rename_map), member.span, member.leading_trivia)
    if isinstance(member, ConstraintDecl):
        return ConstraintDecl(
            member.kind,
            _rewrite_refs_in_expr(member.expr, rename_map),
            member.weight,
            member.span,
            member.leading_trivia,
        )
    if isinstance(member, EntityDecl):
        return EntityDecl(
            member.kind,
            member.name,
            [_rewrite_refs_in_member(sub, rename_map) for sub in member.members],
            member.span,
            member.leading_trivia,
            member.closing_trivia,
        )
    return copy.deepcopy(member)


class SemanticAnalyzer:
    def __init__(self, doc: Document, diags: DiagnosticBag) -> None:
        self.doc = doc
        self.diags = diags
        self.by_uid: dict[str, ResolvedEntity] = {}
        self.by_path: dict[str, ResolvedEntity] = {}
        self.root_scope = _Scope()
        self.entity_scopes: dict[str, _Scope] = {}
        self._deferred_refs: list[tuple[ResolvedEntity, str, RefValue, Span]] = []
        self._bound_consts_by_decl_id: dict[int, dict[str, Any]] = {}
        self._expanded_members_by_uid: dict[str, list[Member]] = {}
        self._populated_uids: set[str] = set()
        self._populating_uids: set[str] = set()
        self._grid_tables: dict[str, dict[str, Any]] = {}

    def analyze(self) -> SemanticModel:
        if self.doc.version not in SUPPORTED_VERSIONS:
            self.diags.error(
                "E1003",
                f"Unsupported @version '{self.doc.version}'. Supported versions: {sorted(SUPPORTED_VERSIONS)}",
                self.doc.version_span,
            )

        imported_roots: list[ResolvedEntity] = []
        for decl in self.doc.declarations:
            if isinstance(decl, ImportDecl):
                imported_roots.extend(self._resolve_import(decl))
            elif isinstance(decl, ModuleDecl):
                self.root_scope.modules[decl.name] = (decl, self.root_scope)

        for decl in self.doc.declarations:
            if isinstance(decl, ConstDecl):
                val = self._eval_expr(decl.value, self.root_scope)
                self.root_scope.constants[decl.name] = val

        roots: list[ResolvedEntity] = []
        for decl in self.doc.declarations:
            if isinstance(decl, EntityDecl):
                ent = self._register_entity(decl, self.root_scope, parent_uid=None, prefix="")
                if ent is not None:
                    roots.append(ent)

        for imp_ent in imported_roots:
            self._populate_entity(imp_ent)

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

    def _resolve_import(self, imp: ImportDecl) -> list[ResolvedEntity]:
        from pathlib import Path
        from .parser import parse_source

        imported_ents: list[ResolvedEntity] = []
        base_dir = Path(self.doc.filename).resolve().parent
        imp_path = (base_dir / imp.path).resolve()
        if not imp_path.is_relative_to(base_dir):
            self.diags.error(
                "E1004",
                f"Import path '{imp.path}' escapes project directory",
                imp.span,
            )
            return imported_ents
        if not imp_path.is_file():
            self.diags.error(
                "E1004",
                f"Imported file '{imp.path}' not found",
                imp.span,
            )
            return imported_ents
        seen = getattr(self, "_active_imports", set())
        if str(imp_path) in seen:
            self.diags.error(
                "E1005",
                f"Cyclic import detected for '{imp.path}'",
                imp.span,
            )
            return imported_ents
        prev_seen = getattr(self, "_active_imports", set())
        self._active_imports = prev_seen | {str(imp_path)}
        try:
            imp_src = imp_path.read_text(encoding="utf-8")
            imp_doc = parse_source(imp_src, str(imp_path), self.diags)
            imp_scope = _Scope(parent=self.root_scope, prefix=imp.alias)
            for decl in imp_doc.declarations:
                if isinstance(decl, ImportDecl):
                    imported_ents.extend(self._resolve_import(decl))
                elif isinstance(decl, ConstDecl):
                    val = self._eval_expr(decl.value, imp_scope)
                    imp_scope.constants[decl.name] = val
                    self.root_scope.constants[f"{imp.alias}_{decl.name}"] = val
                elif isinstance(decl, ModuleDecl):
                    imp_scope.modules[decl.name] = (decl, imp_scope)
                    self.root_scope.modules[f"{imp.alias}_{decl.name}"] = (decl, imp_scope)
                    if decl.name not in self.root_scope.modules:
                        self.root_scope.modules[decl.name] = (decl, imp_scope)
                elif isinstance(decl, EntityDecl):
                    ent = self._register_entity(decl, imp_scope, parent_uid=None, prefix=imp.alias)
                    if ent is not None:
                        self.root_scope.entities[f"{imp.alias}_{decl.name}"] = ent
                        imported_ents.append(ent)
        finally:
            self._active_imports = prev_seen
        return imported_ents

    def _expand_members(
        self,
        members: list[Member],
        scope: _Scope,
        *,
        inherited_bindings: Optional[dict[str, Any]] = None,
        sibling_templates: Optional[dict[tuple[str, str], EntityDecl]] = None,
        module_depth: int = 0,
    ) -> list[Member]:
        if sibling_templates is None:
            sibling_templates = {}
        # Pre-index explicit EntityDecl siblings so clone(...) can reference forward or backward siblings
        for m in members:
            if isinstance(m, EntityDecl) and (m.kind, m.name) not in sibling_templates:
                sibling_templates[(m.kind, m.name)] = m
            elif isinstance(m, ModuleDecl):
                scope.modules[m.name] = (m, scope)

        # Pre-register any grid entities in this block so constants/uses/repeats can reference @G.B2 immediately
        for m in members:
            if isinstance(m, EntityDecl) and m.kind == "grid" and m.name not in scope.entities:
                qpath = f"{scope.prefix}.{m.name}" if scope.prefix else m.name
                uid = stable_uuid(qpath)
                gent = ResolvedEntity(
                    uid=uid,
                    kind="grid",
                    name=m.name,
                    qualified_path=qpath,
                    parent_uid=None,
                    span=m.span,
                    ast_node=m,
                )
                scope.entities[m.name] = gent
                self.by_uid[uid] = gent
                self.by_path[qpath] = gent
                gscope = _Scope(parent=scope, prefix=qpath)
                if inherited_bindings:
                    gscope.constants.update(inherited_bindings)
                self.entity_scopes[uid] = gscope
                self._expanded_members_by_uid[uid] = list(m.members)

        out: list[Member] = []
        active_bindings = dict(inherited_bindings) if inherited_bindings else {}

        for m in members:
            if isinstance(m, ModuleDecl):
                scope.modules[m.name] = (m, scope)
                continue

            if isinstance(m, ConstDecl):
                val = self._eval_expr(m.value, scope)
                scope.constants[m.name] = val
                active_bindings[m.name] = val
                out.append(m)
                continue

            if isinstance(m, EntityDecl):
                sibling_templates[(m.kind, m.name)] = m
                if active_bindings:
                    self._bound_consts_by_decl_id[id(m)] = dict(active_bindings)
                out.append(m)
                continue

            if isinstance(m, CloneDecl):
                tpl = sibling_templates.get((m.kind, m.source_name))
                if tpl is None:
                    self.diags.error(
                        "E2010",
                        f"Cannot clone {m.kind} '{m.source_name}': no sibling {m.kind} with that name found",
                        m.span,
                    )
                    continue
                override_map = {k: v for k, v in m.overrides}
                seen_keys: set[str] = set()
                cloned_members: list[Member] = []
                tpl_bindings = dict(self._bound_consts_by_decl_id.get(id(tpl), {}))
                tpl_bindings.update(active_bindings)
                for sub in tpl.members:
                    if isinstance(sub, PropertyDecl) and sub.key in override_map:
                        cloned_members.append(
                            PropertyDecl(sub.key, copy.deepcopy(override_map[sub.key]), m.span, sub.leading_trivia)
                        )
                        seen_keys.add(sub.key)
                    else:
                        cloned_members.append(copy.deepcopy(sub))
                for ok, ov in m.overrides:
                    if ok not in seen_keys:
                        cloned_members.append(PropertyDecl(ok, copy.deepcopy(ov), m.span))
                for extra in m.extra_members:
                    if isinstance(extra, PropertyDecl):
                        # Replace if already present, else append
                        replaced = False
                        for idx_c, cm in enumerate(cloned_members):
                            if isinstance(cm, PropertyDecl) and cm.key == extra.key:
                                cloned_members[idx_c] = copy.deepcopy(extra)
                                replaced = True
                                break
                        if not replaced:
                            cloned_members.append(copy.deepcopy(extra))
                    else:
                        cloned_members.append(copy.deepcopy(extra))
                synth = EntityDecl(
                    kind=m.kind,
                    name=m.name,
                    members=cloned_members,
                    span=m.span,
                    leading_trivia=m.leading_trivia,
                    closing_trivia=m.closing_trivia,
                )
                if tpl_bindings:
                    self._bound_consts_by_decl_id[id(synth)] = tpl_bindings
                sibling_templates[(m.kind, m.name)] = synth
                out.append(synth)
                continue

            if isinstance(m, UseDecl):
                if module_depth > 16:
                    self.diags.error("E1005", f"Cyclic or deeply nested module instantiation '{m.module_name}'", m.span)
                    continue
                looked = scope.lookup_module(m.module_name)
                if looked is None:
                    self.diags.error("E2010", f"Undefined module '{m.module_name}'", m.span)
                    continue
                mod_decl, def_scope = looked
                param_names = {p for p, _ in mod_decl.params}
                arg_vals: dict[str, Any] = {}
                for ak, aexpr in m.args:
                    if ak not in param_names:
                        self.diags.error(
                            "E1004",
                            f"Unknown parameter '{ak}' for module '{m.module_name}'",
                            aexpr.span,
                        )
                        continue
                    arg_vals[ak] = self._eval_expr(aexpr, scope)

                inst_scope = _Scope(parent=def_scope, prefix=scope.prefix)
                # Also make grids/entities from caller scope reachable inside module defaults/expressions
                for ename, eobj in scope.entities.items():
                    inst_scope.entities.setdefault(ename, eobj)
                inst_bindings = dict(active_bindings)
                for pname, pdef in mod_decl.params:
                    if pname in arg_vals:
                        inst_scope.constants[pname] = arg_vals[pname]
                        inst_bindings[pname] = arg_vals[pname]
                    elif pdef is not None:
                        val = self._eval_expr(pdef, inst_scope)
                        inst_scope.constants[pname] = val
                        inst_bindings[pname] = val
                    else:
                        self.diags.error(
                            "E1004",
                            f"Missing required argument '{pname}' in 'use {m.module_name}'",
                            m.span,
                        )

                expanded_mod = self._expand_members(
                    mod_decl.members,
                    inst_scope,
                    inherited_bindings=inst_bindings,
                    sibling_templates={},
                    module_depth=module_depth + 1,
                )
                rename_map: dict[str, str] = {}
                if m.alias:
                    for sub in expanded_mod:
                        if isinstance(sub, EntityDecl):
                            rename_map[sub.name] = f"{m.alias}_{sub.name}"

                for sub in expanded_mod:
                    if isinstance(sub, ConstDecl):
                        if m.alias:
                            cname = f"{m.alias}_{sub.name}"
                            scope.constants[cname] = inst_scope.constants.get(sub.name)
                        continue
                    rewritten = _rewrite_refs_in_member(sub, rename_map)
                    if isinstance(rewritten, EntityDecl):
                        if m.alias:
                            rewritten.name = rename_map.get(rewritten.name, f"{m.alias}_{rewritten.name}")
                        sub_bindings = dict(inst_scope.constants)
                        sub_bindings.update(self._bound_consts_by_decl_id.get(id(sub), {}))
                        self._bound_consts_by_decl_id[id(rewritten)] = sub_bindings
                        sibling_templates[(rewritten.kind, rewritten.name)] = rewritten
                    out.append(rewritten)
                continue

            if isinstance(m, RepeatDecl):
                sv = self._eval_expr(m.start_expr, scope)
                ev = self._eval_expr(m.end_expr, scope)
                if not isinstance(sv, Decimal) or not isinstance(ev, Decimal) or sv != int(sv) or ev != int(ev):
                    self.diags.error("E1001", "repeat range bounds must be integer numbers (e.g. 1..3)", m.span)
                    continue
                s_int, e_int = int(sv), int(ev)
                if e_int < s_int - 1 or (e_int - s_int + 1) > 500:
                    self.diags.error(
                        "E1004",
                        f"Invalid repeat range {s_int}..{e_int} (maximum 500 iterations)",
                        m.span,
                    )
                    continue
                for idx_val in range(s_int, e_int + 1):
                    iter_scope = _Scope(parent=scope, prefix=scope.prefix)
                    iter_bindings = dict(active_bindings)
                    iter_bindings[m.var_name] = Decimal(idx_val)
                    iter_scope.constants.update(iter_bindings)
                    # Tag direct declarations inside repeat body with `_{idx_val}` so names are distinct
                    iter_raw: list[Member] = []
                    iter_rename: dict[str, str] = {}
                    for sub in m.members:
                        if isinstance(sub, EntityDecl):
                            iter_rename[sub.name] = f"{sub.name}_{idx_val}"
                        elif isinstance(sub, CloneDecl):
                            iter_rename[sub.name] = f"{sub.name}_{idx_val}"
                    for sub in m.members:
                        sc = _rewrite_refs_in_member(sub, iter_rename)
                        if isinstance(sc, EntityDecl):
                            sc.name = f"{sc.name}_{idx_val}"
                        elif isinstance(sc, CloneDecl):
                            sc.name = f"{sc.name}_{idx_val}"
                        elif isinstance(sc, UseDecl):
                            base_alias = sc.alias or sc.module_name
                            sc = UseDecl(
                                sc.module_name,
                                f"{base_alias}_{idx_val}",
                                copy.deepcopy(sc.args),
                                sc.span,
                                sc.leading_trivia,
                            )
                        iter_raw.append(sc)
                    expanded_iter = self._expand_members(
                        iter_raw,
                        iter_scope,
                        inherited_bindings=iter_bindings,
                        sibling_templates=sibling_templates,
                        module_depth=module_depth,
                    )
                    for esub in expanded_iter:
                        if isinstance(esub, EntityDecl):
                            eb = dict(iter_scope.constants)
                            eb.update(self._bound_consts_by_decl_id.get(id(esub), {}))
                            self._bound_consts_by_decl_id[id(esub)] = eb
                            sibling_templates[(esub.kind, esub.name)] = esub
                        out.append(esub)
                continue

            out.append(m)

        return out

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
            checked = self._typecheck_property_value(key, val, span, ent.uid)
            if checked is not None:
                ent.properties[key] = checked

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

        # Re-use pre-registered grid entity if created during _expand_members
        existing = parent_scope.entities.get(decl.name)
        if existing is not None:
            if existing.kind == "grid" and existing.ast_node is decl:
                existing.parent_uid = parent_uid
                return existing
            self.diags.error(
                "E1005",
                f"Duplicate entity identifier '{decl.name}' in scope",
                decl.span,
                related_spans=[existing.span],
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
        bound = self._bound_consts_by_decl_id.get(id(decl))
        if bound:
            child_scope.constants.update(bound)
        self.entity_scopes[uid] = child_scope

        expanded = self._expand_members(
            decl.members,
            child_scope,
            inherited_bindings=bound,
        )
        self._expanded_members_by_uid[uid] = expanded

        _, _, allowed_children = ENTITY_SCHEMA[decl.kind]
        for member in expanded:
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
        if ent.uid in self._populated_uids or ent.uid in self._populating_uids:
            return
        assert ent.ast_node is not None
        self._populating_uids.add(ent.uid)
        try:
            scope = self.entity_scopes[ent.uid]
            required_keys, allowed_keys, _ = ENTITY_SCHEMA[ent.kind]
            members = self._expanded_members_by_uid.get(ent.uid, ent.ast_node.members)

            # Populate child grids first so sibling expressions can reference @grid.B2
            for child in ent.children:
                if child.kind == "grid":
                    self._populate_entity(child)

            for member in members:
                if isinstance(member, ConstDecl):
                    scope.constants[member.name] = self._eval_expr(member.value, scope)

            for member in members:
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
                    val = self._eval_property_value(member.key, member.value, scope, ent.uid, owner_kind=ent.kind)
                    ent.properties[member.key] = val
                    ent.property_spans[member.key] = member.value.span

            # Constraints (v0.2 layout predicates like inside/nonoverlap/adjacent/daylight_score/compactness)
            for member in members:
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
                if child.kind != "grid":
                    self._populate_entity(child)
            self._populated_uids.add(ent.uid)
        finally:
            self._populating_uids.discard(ent.uid)

    def _eval_grid_axes(self, key: str, expr: Expr, scope: _Scope, object_id: str) -> Optional[list[tuple[str, Quantity]]]:
        if not isinstance(expr, ListExpr):
            self.diags.error(
                "E1001",
                f"Grid '{key}' must be a list of (label, length) pairs, e.g. [(\"A\", 0mm), (\"B\", 4850mm)]",
                expr.span,
                object_id=object_id,
            )
            return None
        axes: list[tuple[str, Quantity]] = []
        seen_labels: set[str] = set()
        for item in expr.elements:
            if not isinstance(item, TupleExpr) or len(item.elements) != 2:
                self.diags.error(
                    "E1001",
                    f"Each grid '{key}' entry must be a 2-tuple (label, length), e.g. (\"A\", 0mm) or (A, 0mm)",
                    item.span,
                    object_id=object_id,
                )
                return None
            lbl_expr, pos_expr = item.elements
            if isinstance(lbl_expr, IdentExpr):
                lbl = lbl_expr.name
            elif isinstance(lbl_expr, NumberExpr):
                lbl = lbl_expr.text
            elif isinstance(lbl_expr, StringExpr):
                lbl = lbl_expr.value
            else:
                ev_lbl = self._eval_expr(lbl_expr, scope)
                lbl = str(ev_lbl) if ev_lbl is not None else ""
            lbl = lbl.strip()
            if not lbl:
                self.diags.error("E1001", f"Grid '{key}' axis label cannot be empty", lbl_expr.span, object_id=object_id)
                return None
            if lbl in seen_labels:
                self.diags.error("E1005", f"Duplicate grid '{key}' axis label '{lbl}'", lbl_expr.span, object_id=object_id)
                return None
            seen_labels.add(lbl)
            pos_val = self._eval_expr(pos_expr, scope)
            if not isinstance(pos_val, Quantity) or pos_val.kind != DimKind.LENGTH:
                self.diags.error(
                    "E1001",
                    f"Grid '{key}' coordinate for '{lbl}' must be a dimensioned Length",
                    pos_expr.span,
                    object_id=object_id,
                )
                return None
            axes.append((lbl, pos_val))
        return axes

    def _build_grid_table(self, grid_ent: ResolvedEntity) -> dict[str, Any]:
        if grid_ent.uid in self._grid_tables:
            return self._grid_tables[grid_ent.uid]
        if grid_ent.uid not in self._populated_uids:
            self._populate_entity(grid_ent)
        table: dict[str, Any] = {}
        x_axes: list[tuple[str, Quantity]] = grid_ent.properties.get("x") or []
        y_axes: list[tuple[str, Quantity]] = grid_ent.properties.get("y") or []
        orig = grid_ent.properties.get("origin")
        zero = Quantity.from_literal("0", "mm")
        ox, oy = (orig[0], orig[1]) if isinstance(orig, tuple) and len(orig) >= 2 else (zero, zero)
        rot = grid_ent.properties.get("rotation")
        rot_rad = rot.to_rad() if isinstance(rot, Quantity) and rot.kind == DimKind.ANGLE else 0.0

        for xl, xq in x_axes:
            val_x = ox.add(xq)
            table[f"x_{xl}"] = val_x
            table.setdefault(xl, val_x)
        for yl, yq in y_axes:
            val_y = oy.add(yq)
            table[f"y_{yl}"] = val_y
            table.setdefault(yl, val_y)

        cos_a, sin_a = math.cos(rot_rad), math.sin(rot_rad)
        for xl, xq in x_axes:
            for yl, yq in y_axes:
                if abs(rot_rad) <= 1e-12:
                    pt = (ox.add(xq), oy.add(yq))
                else:
                    dx_mm, dy_mm = xq.to_mm(), yq.to_mm()
                    rx = ox.to_mm() + dx_mm * cos_a - dy_mm * sin_a
                    ry = oy.to_mm() + dx_mm * sin_a + dy_mm * cos_a
                    pt = (
                        Quantity.from_literal(f"{rx:.4f}", "mm"),
                        Quantity.from_literal(f"{ry:.4f}", "mm"),
                    )
                table[f"{xl}{yl}"] = pt
                table[f"{xl}_{yl}"] = pt

        self._grid_tables[grid_ent.uid] = table
        return table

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

    def _typecheck_property_value(self, key: str, val: Any, span: Span, object_id: str) -> Any:
        if key in LENGTH_PROPERTIES:
            if not isinstance(val, Quantity) or val.kind != DimKind.LENGTH:
                self.diags.error(
                    "E1001",
                    f"Property '{key}' requires a dimensioned Length (e.g. 230mm, 3m); bare numbers or other types are not allowed",
                    span,
                    object_id=object_id,
                )
                return None

        elif key in AREA_PROPERTIES:
            if not isinstance(val, Quantity) or val.kind != DimKind.AREA:
                self.diags.error(
                    "E1001",
                    f"Property '{key}' requires a dimensioned Area (e.g. 24m2)",
                    span,
                    object_id=object_id,
                )
                return None

        elif key in ANGLE_PROPERTIES:
            if not isinstance(val, Quantity) or val.kind != DimKind.ANGLE:
                self.diags.error(
                    "E1001",
                    f"Property '{key}' requires an Angle (e.g. 90deg)",
                    span,
                    object_id=object_id,
                )
                return None

        elif key in MONEY_PROPERTIES:
            if not isinstance(val, Quantity) or val.kind != DimKind.MONEY:
                self.diags.error(
                    "E1001",
                    f"Property '{key}' requires a Money quantity (e.g. 5000 INR)",
                    span,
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
                    span,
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
                    span,
                    object_id=object_id,
                )
                return None

        elif key in ENUM_PROPERTIES:
            if not isinstance(val, str) or val not in ENUM_PROPERTIES[key]:
                self.diags.error(
                    "E1001",
                    f"Invalid enum value {val!r} for '{key}'. Expected one of {sorted(ENUM_PROPERTIES[key])}",
                    span,
                    object_id=object_id,
                )
                return None

        return val

    def _eval_property_value(
        self,
        key: str,
        expr: Expr,
        scope: _Scope,
        object_id: str,
        *,
        owner_kind: str = "",
    ) -> Any:
        if owner_kind == "grid" and key in ("x", "y"):
            return self._eval_grid_axes(key, expr, scope, object_id)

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

        # Dereference property references like `boundary: @S.boundary;` or `height: @W1.height;`
        if isinstance(val, RefValue) and val.resolved_id is not None and len(val.path) >= 2:
            target = self.by_uid.get(val.resolved_id)
            prop_name = val.path[-1]
            if target is not None and prop_name in ENTITY_SCHEMA.get(target.kind, (set(), set(), set()))[1]:
                child_scope = self.entity_scopes.get(target.uid)
                is_child_entity = bool(child_scope and prop_name in child_scope.entities)
                if not is_child_entity:
                    if prop_name in target.properties:
                        val = target.properties[prop_name]
                    else:
                        owner = self.by_uid.get(object_id)
                        if owner is not None:
                            self._deferred_refs.append((owner, key, val, expr.span))
                        return val

        return self._typecheck_property_value(key, val, expr.span, object_id)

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
                if isinstance(v, tuple) and all(isinstance(c, (Decimal, Quantity)) for c in v):
                    return tuple(-c for c in v)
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

    def _resolve_ref(self, expr: RefExpr, scope: _Scope) -> Any:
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
            if cur.kind == "grid":
                tail = expr.parts[i:]
                table = self._build_grid_table(cur)
                lookup_key = None
                if len(tail) == 1:
                    lookup_key = tail[0]
                elif len(tail) == 2 and tail[0] in ("x", "y"):
                    lookup_key = f"{tail[0]}_{tail[1]}"
                if lookup_key is not None and lookup_key in table:
                    return table[lookup_key]
                self.diags.error(
                    "E2010",
                    f"Grid '{cur.name}' has no axis or intersection '{'.'.join(tail)}'",
                    expr.span,
                )
                return None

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
                if (
                    isinstance(left, tuple)
                    and isinstance(right, tuple)
                    and len(left) == len(right)
                    and all(isinstance(a, Quantity) and isinstance(b, Quantity) for a, b in zip(left, right))
                ):
                    return tuple(a.add(b) for a, b in zip(left, right))
                raise TypeError(f"Cannot add {type(left).__name__} and {type(right).__name__}")
            if op == "-":
                if isinstance(left, Quantity) and isinstance(right, Quantity):
                    return left.sub(right)
                if isinstance(left, Decimal) and isinstance(right, Decimal):
                    return left - right
                if (
                    isinstance(left, tuple)
                    and isinstance(right, tuple)
                    and len(left) == len(right)
                    and all(isinstance(a, Quantity) and isinstance(b, Quantity) for a, b in zip(left, right))
                ):
                    return tuple(a.sub(b) for a, b in zip(left, right))
                raise TypeError(f"Cannot subtract {type(right).__name__} from {type(left).__name__}")
            if op == "*":
                if isinstance(left, Quantity) and isinstance(right, Decimal):
                    return left.mul_scalar(right)
                if isinstance(left, Decimal) and isinstance(right, Quantity):
                    return right.mul_scalar(left)
                if isinstance(left, tuple) and isinstance(right, Decimal) and all(isinstance(c, Quantity) for c in left):
                    return tuple(c.mul_scalar(right) for c in left)
                if isinstance(left, Decimal) and isinstance(right, tuple) and all(isinstance(c, Quantity) for c in right):
                    return tuple(c.mul_scalar(left) for c in right)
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

        if expr.callee == "offset":
            if (
                len(args) == 3
                and isinstance(args[0], tuple)
                and len(args[0]) == 2
                and all(isinstance(c, Quantity) for c in args[0])
                and isinstance(args[1], Quantity)
                and isinstance(args[2], Quantity)
            ):
                return (args[0][0].add(args[1]), args[0][1].add(args[2]))
            self.diags.error("E1001", "offset(pt, dx, dy) expects a 2D point and two Length offsets", expr.span)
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

