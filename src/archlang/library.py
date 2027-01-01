"""Typed component library (.archlib) loader and clearance validator (Spec §3.6, §6)."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from shapely.geometry import Point, Polygon

from .diagnostics import DiagnosticBag
from .geom2d import ProjectGeom

DEFAULT_LIB_PATH = Path(__file__).resolve().parent.parent.parent / "libraries" / "default.archlib"


@dataclass
class ComponentDef:
    asset_id: str
    name: str
    category: str
    default_size_mm: tuple[float, float, float]
    clearance_mm: float
    unit_rate_inr: Optional[float]
    license: str
    provenance: str
    billable_subparts: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ComponentLibrary:
    schema: str
    name: str
    version: str
    components: dict[str, ComponentDef]

    @classmethod
    def load(cls, path: Path | None = None) -> "ComponentLibrary":
        p = path or DEFAULT_LIB_PATH
        raw = json.loads(p.read_text(encoding="utf-8"))
        if raw.get("schema") != "archlib/0.3":
            raise ValueError(f"Unsupported .archlib schema: {raw.get('schema')!r}")
        comps: dict[str, ComponentDef] = {}
        for item in raw.get("components", []):
            sz = item["default_size_mm"]
            cdef = ComponentDef(
                asset_id=item["id"],
                name=item["name"],
                category=item.get("category", "furniture"),
                default_size_mm=(float(sz[0]), float(sz[1]), float(sz[2])),
                clearance_mm=float(item.get("clearance_mm", 0.0)),
                unit_rate_inr=item.get("unit_rate_inr"),
                license=item.get("license", "unspecified"),
                provenance=item.get("provenance", "unspecified"),
                billable_subparts=item.get("billable_subparts", []),
            )
            comps[cdef.asset_id] = cdef
        return cls(
            schema=raw["schema"],
            name=raw.get("name", p.stem),
            version=raw.get("version", "0.3.0"),
            components=comps,
        )


def _door_swing_polygon(
    p1: tuple[float, float],
    p2: tuple[float, float],
    normal: tuple[float, float],
    width_mm: float,
    swing: str,
) -> Optional[Polygon]:
    """Approximate 90-degree door swing arc for hinged doors (returns None for sliding/none)."""
    if swing in ("sliding", "none"):
        return None
    nx, ny = normal
    sign = -1.0 if "out" in swing else 1.0
    if "right" in swing:
        hx, hy = p2
        vx, vy = p1[0] - hx, p1[1] - hy
    else:
        hx, hy = p1
        vx, vy = p2[0] - hx, p2[1] - hy
    lx, ly = nx * sign * width_mm, ny * sign * width_mm
    pts = [(hx, hy)]
    for i in range(9):
        t = (math.pi / 2.0) * (i / 8.0)
        px = hx + vx * math.cos(t) + lx * math.sin(t)
        py = hy + vy * math.cos(t) + ly * math.sin(t)
        pts.append((px, py))
    return Polygon(pts)


def validate_library_and_clearances(
    pgeom: ProjectGeom,
    lib: ComponentLibrary,
    diags: DiagnosticBag,
) -> list[dict[str, Any]]:
    """Check furniture assets against .archlib definitions, wall collisions, door swings, and clearances."""
    findings: list[dict[str, Any]] = []
    for lvl in pgeom.levels:
        door_swings: list[tuple[str, Polygon]] = []
        for w in lvl.walls:
            for o in w.openings:
                if o.kind == "door":
                    dpoly = _door_swing_polygon(
                        o.p1_mm, o.p2_mm, o.normal, o.width_mm, o.swing
                    )
                    if dpoly is not None:
                        door_swings.append((o.name, dpoly))

        for i, f in enumerate(lvl.furniture):
            cdef = lib.components.get(f.asset)
            if cdef is None:
                diags.warning(
                    "W3202",
                    f"Furniture '{f.name}' references unknown library asset '{f.asset}'",
                    object_id=f.uid,
                )
                findings.append({"furniture": f.name, "status": "UNKNOWN_ASSET", "asset": f.asset})
                continue

            # Check collision with solid walls
            if lvl.wall_union_footprint is not None and f.polygon.intersects(lvl.wall_union_footprint):
                inter_area = f.polygon.intersection(lvl.wall_union_footprint).area
                if inter_area > 100.0:  # > 1 cm2 overlap
                    diags.warning(
                        "W3201",
                        f"Furniture '{f.name}' overlaps wall geometry on level '{lvl.name}' ({inter_area/100:.1f} cm2)",
                        object_id=f.uid,
                    )
                    findings.append({"furniture": f.name, "status": "WALL_CLASH", "area_cm2": round(inter_area / 100, 2)})

            # Check collision with door swing zones
            for dname, dpoly in door_swings:
                if f.polygon.intersects(dpoly) and f.polygon.intersection(dpoly).area > 100.0:
                    diags.warning(
                        "W3201",
                        f"Furniture '{f.name}' obstructs door '{dname}' swing arc on level '{lvl.name}'",
                        object_id=f.uid,
                    )
                    findings.append({"furniture": f.name, "status": "DOOR_SWING_CLASH", "door": dname})

            # Actual clearance buffer check against other furniture items
            if cdef.clearance_mm > 0:
                clear_poly = f.polygon.buffer(cdef.clearance_mm)
                clashes: list[str] = []
                for j, other in enumerate(lvl.furniture):
                    if i == j:
                        continue
                    if clear_poly.intersects(other.polygon) and clear_poly.intersection(other.polygon).area > 100.0:
                        clashes.append(other.name)
                if clashes:
                    diags.warning(
                        "W3201",
                        f"Furniture '{f.name}' violates {cdef.clearance_mm:.0f}mm clearance against {', '.join(clashes)} on level '{lvl.name}'",
                        object_id=f.uid,
                    )
                    findings.append(
                        {
                            "furniture": f.name,
                            "asset": cdef.asset_id,
                            "clearance_mm": cdef.clearance_mm,
                            "status": "CLEARANCE_CLASH",
                            "clashes": clashes,
                        }
                    )
                else:
                    findings.append(
                        {
                            "furniture": f.name,
                            "asset": cdef.asset_id,
                            "clearance_mm": cdef.clearance_mm,
                            "status": "CLEARANCE_OK",
                        }
                    )
    return findings
