"""Programmatic AI & Studio Transaction SDK (Spec §8, §9, §10).

Provides revisioned compare-and-swap sessions, task-scoped compact schema slices
for low-token AI editing, patch preview/commit with automatic rollback on
validation failure, and direct export/solve hooks.
"""

from __future__ import annotations

from typing import Any, Optional

from .cost import QuantityReport, compute_quantities
from .diagnostics import DiagnosticBag
from .export_dxf import export_level_dxf
from .export_elevation import export_elevation_svg
from .export_glb import export_project_glb
from .export_ifc import export_project_ifc
from .export_svg import export_level_svg
from .geom2d import ProjectGeom, build_geometry
from .ir import build_ir
from .parser import parse_source
from .patch import PatchResult, preview_patch
from .sema import ENTITY_SCHEMA, ENUM_PROPERTIES, SemanticAnalyzer, SemanticModel
from .spatial import SolveResult, solve_layout


class ArchSession:
    """Revisioned stateful session over an ArchLang source document."""

    def __init__(self, source: str, filename: str = "model.arch") -> None:
        self.filename = filename
        self._source = source
        self._history: list[str] = [source]
        self.diags = DiagnosticBag()
        self.model: Optional[SemanticModel] = None
        self.pgeoms: list[ProjectGeom] = []
        self.ir: dict[str, Any] = {}
        self._recompile()

    def _recompile(self) -> None:
        self.diags = DiagnosticBag()
        doc = parse_source(self._source, self.filename, self.diags)
        self.model = SemanticAnalyzer(doc, self.diags).analyze()
        self.pgeoms = build_geometry(self.model, self.diags)
        self.ir = build_ir(self.model)

    @property
    def source(self) -> str:
        return self._source

    @property
    def revision_id(self) -> str:
        return self.ir.get("revision_id", "")

    @property
    def semantic_hash(self) -> str:
        return self.ir.get("semantic_hash", "")

    def snapshot(self) -> dict[str, Any]:
        return {
            "revision_id": self.revision_id,
            "semantic_hash": self.semantic_hash,
            "ok": not self.diags.has_errors(),
            "diagnostics": self.diags.to_list(),
            "entity_count": len(self.model.by_uid) if self.model else 0,
        }

    def preview_patch(self, patch_obj: dict[str, Any] | str) -> PatchResult:
        return preview_patch(self._source, self.filename, patch_obj)

    def commit_patch(self, patch_obj: dict[str, Any] | str) -> PatchResult:
        res = preview_patch(self._source, self.filename, patch_obj)
        if res.ok and res.updated_source is not None:
            self._source = res.updated_source
            self._history.append(self._source)
            self._recompile()
        return res

    def auto_fix(self) -> PatchResult:
        from .patch import auto_fix_clashes

        res = auto_fix_clashes(self._source, self.filename)
        if res.ok and res.updated_source is not None and res.updated_source != self._source:
            self._source = res.updated_source
            self._history.append(self._source)
            self._recompile()
        return res

    def undo(self) -> bool:
        if len(self._history) <= 1:
            return False
        self._history.pop()
        self._source = self._history[-1]
        self._recompile()
        return True

    def solve(
        self, *, seed: Optional[int] = None, timeout_ms: Optional[int] = None
    ) -> SolveResult:
        assert self.model is not None
        sdiags = DiagnosticBag()
        return solve_layout(
            self.model, sdiags, seed_override=seed, timeout_ms_override=timeout_ms
        )

    def quantities(self) -> Optional[QuantityReport]:
        if not self.model or not self.pgeoms:
            return None
        qdiags = DiagnosticBag()
        return compute_quantities(self.model, self.pgeoms[0], qdiags)

    def export(self, fmt: str, *, direction: str = "south") -> bytes | str:
        if not self.pgeoms:
            raise RuntimeError("No valid project geometry to export")
        pgeom = self.pgeoms[0]
        f = fmt.lower()
        if f == "svg":
            return export_level_svg(pgeom, pgeom.levels[0])
        if f == "elevation":
            return export_elevation_svg(pgeom, direction=direction)
        if f == "dxf":
            return export_level_dxf(pgeom, pgeom.levels[0])
        if f == "glb":
            return export_project_glb(pgeom)
        if f == "ifc":
            return export_project_ifc(pgeom)
        raise ValueError(f"Unsupported format: {fmt}")

    @staticmethod
    def schema_slice(entity_kinds: list[str]) -> dict[str, Any]:
        """Return a compact, low-token schema slice for AI editing tasks (Spec §9)."""
        out: dict[str, Any] = {"patch_schema": "archpatch/0.1", "entities": {}}
        for k in entity_kinds:
            if k in ENTITY_SCHEMA:
                req, allowed, children = ENTITY_SCHEMA[k]
                out["entities"][k] = {
                    "required": sorted(req),
                    "allowed": sorted(allowed),
                    "children": sorted(children),
                    "enums": {
                        p: sorted(ENUM_PROPERTIES[p])
                        for p in sorted(allowed)
                        if p in ENUM_PROPERTIES
                    },
                }
        return out
