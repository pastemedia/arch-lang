"""Precision 2D geometry, topology validation, wall joins, and opening checks (Spec §5.1, §3.4)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

from shapely.geometry import Polygon
from shapely.ops import unary_union

from .diagnostics import DiagnosticBag
from .sema import ResolvedEntity, SemanticModel
from .units import Quantity


@dataclass
class OpeningGeom:
    uid: str
    kind: str  # "door" | "window"
    name: str
    offset_mm: float
    width_mm: float
    height_mm: float
    sill_mm: float
    swing: str
    # World-space segment endpoints on wall centreline
    p1_mm: tuple[float, float]
    p2_mm: tuple[float, float]
    normal: tuple[float, float]
    footprint: Polygon


@dataclass
class WallGeom:
    uid: str
    name: str
    qualified_path: str
    start_mm: tuple[float, float]
    end_mm: tuple[float, float]
    length_mm: float
    thickness_mm: float
    height_mm: float
    alignment: str
    material: Optional[str]
    footprint: Polygon
    openings: list[OpeningGeom] = field(default_factory=list)


@dataclass
class RoomGeom:
    uid: str
    name: str
    label: str
    finish: Optional[str]
    use: Optional[str]
    polygon: Polygon
    area_m2: float
    centroid_mm: tuple[float, float]


@dataclass
class SlabGeom:
    uid: str
    name: str
    thickness_mm: float
    material: Optional[str]
    polygon: Polygon
    area_m2: float


@dataclass
class FurnitureGeom:
    uid: str
    name: str
    asset: str
    label: str
    origin_mm: tuple[float, float]
    size_mm: tuple[float, float]
    height_mm: float
    rotation_deg: float
    polygon: Polygon


@dataclass
class ColumnGeom:
    uid: str
    name: str
    origin_mm: tuple[float, float]
    size_mm: tuple[float, float]
    height_mm: float
    material: Optional[str]
    polygon: Polygon


@dataclass
class BeamGeom:
    uid: str
    name: str
    start_mm: tuple[float, float]
    end_mm: tuple[float, float]
    width_mm: float
    depth_mm: float
    elevation_mm: float
    material: Optional[str]
    footprint: Polygon


@dataclass
class RoofGeom:
    uid: str
    name: str
    roof_type: str
    thickness_mm: float
    slope_deg: float
    overhang_mm: float
    parapet_height_mm: float
    elevation_mm: float
    material: Optional[str]
    polygon: Polygon
    area_m2: float


@dataclass
class StairGeom:
    uid: str
    name: str
    origin_mm: tuple[float, float]
    width_mm: float
    rise_mm: float
    run_mm: float
    steps: int
    rotation_deg: float
    material: Optional[str]
    polygon: Polygon

    @property
    def riser_mm(self) -> float:
        return self.rise_mm / max(1, self.steps)

    @property
    def tread_mm(self) -> float:
        return self.run_mm / max(1, self.steps - 1) if self.steps > 1 else self.run_mm


@dataclass
class GridGeom:
    uid: str
    name: str
    label: str
    origin_mm: tuple[float, float]
    rotation_deg: float
    x_axes: list[tuple[str, float]] = field(default_factory=list)
    y_axes: list[tuple[str, float]] = field(default_factory=list)


@dataclass
class LevelGeom:
    uid: str
    name: str
    label: str
    elevation_mm: float
    height_mm: float
    rooms: list[RoomGeom] = field(default_factory=list)
    walls: list[WallGeom] = field(default_factory=list)
    slabs: list[SlabGeom] = field(default_factory=list)
    columns: list[ColumnGeom] = field(default_factory=list)
    beams: list[BeamGeom] = field(default_factory=list)
    roofs: list[RoofGeom] = field(default_factory=list)
    stairs: list[StairGeom] = field(default_factory=list)
    furniture: list[FurnitureGeom] = field(default_factory=list)
    grids: list[GridGeom] = field(default_factory=list)
    wall_union_footprint: Optional[Polygon] = None  # Polygon or MultiPolygon
    wall_overlap_area_m2: float = 0.0
    bounds_mm: tuple[float, float, float, float] = (0.0, 0.0, 1000.0, 1000.0)


@dataclass
class ProjectGeom:
    project_uid: str
    project_name: str
    project_label: str
    units: str
    levels: list[LevelGeom] = field(default_factory=list)
    site_polygon: Optional[Polygon] = None
    north_angle_deg: float = 0.0
    grids: list[GridGeom] = field(default_factory=list)
    site_setbacks_mm: Optional[tuple[float, float, float, float]] = None


def _build_grid(grid_ent: ResolvedEntity) -> GridGeom:
    orig = grid_ent.properties.get("origin")
    ox, oy = _coord_to_mm(orig) if isinstance(orig, tuple) and len(orig) >= 2 else (0.0, 0.0)
    rot = grid_ent.properties.get("rotation")
    rot_deg = rot.to_deg() if isinstance(rot, Quantity) else 0.0
    x_axes = [
        (str(lbl), q.to_mm())
        for lbl, q in (grid_ent.properties.get("x") or [])
        if isinstance(q, Quantity)
    ]
    y_axes = [
        (str(lbl), q.to_mm())
        for lbl, q in (grid_ent.properties.get("y") or [])
        if isinstance(q, Quantity)
    ]
    return GridGeom(
        uid=grid_ent.uid,
        name=grid_ent.name,
        label=grid_ent.properties.get("label", grid_ent.name),
        origin_mm=(ox, oy),
        rotation_deg=rot_deg,
        x_axes=x_axes,
        y_axes=y_axes,
    )


def _coord_to_mm(coord: tuple[Quantity, ...]) -> tuple[float, float]:
    return (coord[0].to_mm(), coord[1].to_mm())


def _make_rect_poly(ox: float, oy: float, sx: float, sy: float) -> Polygon:
    return Polygon([(ox, oy), (ox + sx, oy), (ox + sx, oy + sy), (ox, oy + sy)])


def _wall_footprint(
    start: tuple[float, float],
    end: tuple[float, float],
    thickness: float,
    alignment: str,
) -> tuple[Polygon, float, tuple[float, float], tuple[float, float]]:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length = math.hypot(dx, dy)
    if length <= 1e-6:
        return Polygon(), 0.0, (1.0, 0.0), (0.0, 1.0)
    ux, uy = dx / length, dy / length
    # Left normal (-uy, ux)
    nx, ny = -uy, ux
    if alignment == "left":
        d_left, d_right = thickness, 0.0
    elif alignment == "right":
        d_left, d_right = 0.0, -thickness
    else:  # center
        d_left, d_right = thickness / 2.0, -thickness / 2.0

    p0 = (start[0] + nx * d_right, start[1] + ny * d_right)
    p1 = (end[0] + nx * d_right, end[1] + ny * d_right)
    p2 = (end[0] + nx * d_left, end[1] + ny * d_left)
    p3 = (start[0] + nx * d_left, start[1] + ny * d_left)
    return Polygon([p0, p1, p2, p3]), length, (ux, uy), (nx, ny)


def build_geometry(model: SemanticModel, diags: DiagnosticBag) -> list[ProjectGeom]:
    projects: list[ProjectGeom] = []
    for root in model.root_entities:
        if root.kind != "project":
            continue
        pgeom = ProjectGeom(
            project_uid=root.uid,
            project_name=root.name,
            project_label=root.properties.get("label", root.name),
            units=root.properties.get("units", "mm"),
        )
        for child in root.children:
            if child.kind == "site":
                pts = child.properties.get("boundary")
                if pts:
                    poly = Polygon([_coord_to_mm(pt) for pt in pts])
                    if not poly.is_valid or poly.is_empty or poly.area <= 1e-6:
                        diags.error(
                            "E3101",
                            f"Invalid or self-intersecting site boundary polygon on '{child.name}'",
                            child.property_spans.get("boundary", child.span),
                            object_id=child.uid,
                        )
                    else:
                        pgeom.site_polygon = poly
                na = child.properties.get("north_angle")
                if isinstance(na, Quantity):
                    pgeom.north_angle_deg = na.to_deg()
                sb = child.properties.get("setbacks")
                if isinstance(sb, Quantity) and sb.kind == DimKind.LENGTH:
                    v = sb.to_mm()
                    pgeom.site_setbacks_mm = (v, v, v, v)
                elif isinstance(sb, tuple) and len(sb) == 4 and all(isinstance(x, Quantity) for x in sb):
                    pgeom.site_setbacks_mm = (sb[0].to_mm(), sb[1].to_mm(), sb[2].to_mm(), sb[3].to_mm())

            elif child.kind == "grid":
                pgeom.grids.append(_build_grid(child))

            elif child.kind == "level":
                lgeom = _build_level(child, diags)
                pgeom.levels.append(lgeom)

        projects.append(pgeom)
    return projects


def _build_level(level: ResolvedEntity, diags: DiagnosticBag) -> LevelGeom:
    elev = level.properties.get("elevation")
    h = level.properties.get("height")
    elev_mm = elev.to_mm() if isinstance(elev, Quantity) else 0.0
    height_mm = h.to_mm() if isinstance(h, Quantity) else 3000.0
    lgeom = LevelGeom(
        uid=level.uid,
        name=level.name,
        label=level.properties.get("label", level.name),
        elevation_mm=elev_mm,
        height_mm=height_mm,
    )

    all_polys: list[Polygon] = []

    for child in level.children:
        if child.kind == "grid":
            lgeom.grids.append(_build_grid(child))
        elif child.kind == "room":
            rgeom = _build_room(child, diags)
            if rgeom is not None:
                lgeom.rooms.append(rgeom)
                all_polys.append(rgeom.polygon)
        elif child.kind == "wall":
            wgeom = _build_wall(child, height_mm, diags)
            if wgeom is not None:
                lgeom.walls.append(wgeom)
                all_polys.append(wgeom.footprint)
        elif child.kind == "slab":
            sgeom = _build_slab(child, diags)
            if sgeom is not None:
                lgeom.slabs.append(sgeom)
                all_polys.append(sgeom.polygon)
        elif child.kind == "column":
            cgeom = _build_column(child, height_mm, diags)
            if cgeom is not None:
                lgeom.columns.append(cgeom)
                all_polys.append(cgeom.polygon)
        elif child.kind == "beam":
            bgeom = _build_beam(child, height_mm, diags)
            if bgeom is not None:
                lgeom.beams.append(bgeom)
                all_polys.append(bgeom.footprint)
        elif child.kind == "roof":
            rfgeom = _build_roof(child, height_mm, diags)
            if rfgeom is not None:
                lgeom.roofs.append(rfgeom)
                all_polys.append(rfgeom.polygon)
        elif child.kind == "stair":
            stgeom = _build_stair(child, diags)
            if stgeom is not None:
                lgeom.stairs.append(stgeom)
                all_polys.append(stgeom.polygon)
        elif child.kind == "furniture":
            fgeom = _build_furniture(child, diags)
            if fgeom is not None:
                lgeom.furniture.append(fgeom)
                all_polys.append(fgeom.polygon)

    # Compute exact 2D planar union of all wall footprints on this level
    if lgeom.walls:
        sum_area_mm2 = sum(w.footprint.area for w in lgeom.walls)
        union_geom = unary_union([w.footprint for w in lgeom.walls])
        lgeom.wall_union_footprint = union_geom
        overlap_mm2 = max(0.0, sum_area_mm2 - union_geom.area)
        lgeom.wall_overlap_area_m2 = overlap_mm2 / 1_000_000.0

    if all_polys:
        minx = min(p.bounds[0] for p in all_polys)
        miny = min(p.bounds[1] for p in all_polys)
        maxx = max(p.bounds[2] for p in all_polys)
        maxy = max(p.bounds[3] for p in all_polys)
        lgeom.bounds_mm = (minx, miny, maxx, maxy)

    return lgeom


def _build_room(room: ResolvedEntity, diags: DiagnosticBag) -> Optional[RoomGeom]:
    if "polygon" in room.properties:
        pts = room.properties["polygon"]
        if not pts or len(pts) < 3:
            diags.error(
                "E3101",
                f"Room '{room.name}' polygon must have at least 3 vertices",
                room.property_spans.get("polygon", room.span),
                object_id=room.uid,
            )
            return None
        poly = Polygon([_coord_to_mm(pt) for pt in pts])
    elif "origin" in room.properties and "size" in room.properties:
        ox, oy = _coord_to_mm(room.properties["origin"])
        sx, sy = _coord_to_mm(room.properties["size"])
        if sx <= 0 or sy <= 0:
            diags.error(
                "E3101",
                f"Room '{room.name}' size must be strictly positive (got {sx}mm x {sy}mm)",
                room.property_spans.get("size", room.span),
                object_id=room.uid,
            )
            return None
        poly = _make_rect_poly(ox, oy, sx, sy)
    else:
        return None

    if not poly.is_valid or poly.is_empty or poly.area <= 1e-6:
        diags.error(
            "E3101",
            f"Room '{room.name}' has an invalid or self-intersecting polygon",
            room.property_spans.get("polygon", room.span),
            object_id=room.uid,
        )
        return None

    c = poly.representative_point()
    return RoomGeom(
        uid=room.uid,
        name=room.name,
        label=room.properties.get("label", room.name.replace("_", " ").title()),
        finish=room.properties.get("finish"),
        use=room.properties.get("use"),
        polygon=poly,
        area_m2=poly.area / 1_000_000.0,
        centroid_mm=(c.x, c.y),
    )


def _build_slab(slab: ResolvedEntity, diags: DiagnosticBag) -> Optional[SlabGeom]:
    pts = slab.properties.get("boundary")
    thick = slab.properties.get("thickness")
    if not pts or not isinstance(thick, Quantity):
        return None
    holes_raw = slab.properties.get("holes") or []
    hole_rings = []
    for hr in holes_raw:
        if isinstance(hr, list) and len(hr) >= 3:
            hole_rings.append([_coord_to_mm(pt) for pt in hr])
    poly = Polygon([_coord_to_mm(pt) for pt in pts], holes=hole_rings or None)
    if not poly.is_valid or poly.is_empty or poly.area <= 1e-6:
        diags.error(
            "E3101",
            f"Slab '{slab.name}' has an invalid or self-intersecting boundary polygon (check holes)",
            slab.property_spans.get("boundary", slab.span),
            object_id=slab.uid,
        )
        return None
    return SlabGeom(
        uid=slab.uid,
        name=slab.name,
        thickness_mm=thick.to_mm(),
        material=slab.properties.get("material"),
        polygon=poly,
        area_m2=poly.area / 1_000_000.0,
    )


def _build_roof(
    roof: ResolvedEntity, default_elev_mm: float, diags: DiagnosticBag
) -> Optional[RoofGeom]:
    pts = roof.properties.get("boundary")
    thick = roof.properties.get("thickness")
    if not pts or not isinstance(thick, Quantity):
        return None
    poly = Polygon([_coord_to_mm(pt) for pt in pts])
    if not poly.is_valid or poly.is_empty or poly.area <= 1e-6:
        diags.error(
            "E3101",
            f"Roof '{roof.name}' has an invalid boundary polygon",
            roof.property_spans.get("boundary", roof.span),
            object_id=roof.uid,
        )
        return None
    overhang_q = roof.properties.get("overhang")
    overhang_mm = overhang_q.to_mm() if isinstance(overhang_q, Quantity) else 0.0
    if overhang_mm > 0:
        poly = poly.buffer(overhang_mm, join_style=2)  # mitre join for architectural eaves
    parapet_q = roof.properties.get("parapet_height")
    slope_q = roof.properties.get("slope")
    elev_q = roof.properties.get("elevation")
    return RoofGeom(
        uid=roof.uid,
        name=roof.name,
        roof_type=roof.properties.get("roof_type", "flat"),
        thickness_mm=thick.to_mm(),
        slope_deg=slope_q.to_deg() if isinstance(slope_q, Quantity) else 0.0,
        overhang_mm=overhang_mm,
        parapet_height_mm=parapet_q.to_mm() if isinstance(parapet_q, Quantity) else 0.0,
        elevation_mm=elev_q.to_mm() if isinstance(elev_q, Quantity) else default_elev_mm,
        material=roof.properties.get("material"),
        polygon=poly,
        area_m2=poly.area / 1_000_000.0,
    )


def _build_stair(stair: ResolvedEntity, diags: DiagnosticBag) -> Optional[StairGeom]:
    origin = stair.properties.get("origin")
    wq = stair.properties.get("width")
    rise_q = stair.properties.get("rise")
    run_q = stair.properties.get("run")
    steps_raw = stair.properties.get("steps")
    if not origin or not isinstance(wq, Quantity) or not isinstance(rise_q, Quantity) or not isinstance(run_q, Quantity) or steps_raw is None:
        return None
    ox, oy = _coord_to_mm(origin)
    w_mm = wq.to_mm()
    rise_mm = rise_q.to_mm()
    run_mm = run_q.to_mm()
    steps = int(steps_raw)
    if w_mm <= 0 or rise_mm <= 0 or run_mm <= 0 or steps < 2:
        diags.error(
            "E3101",
            f"Stair '{stair.name}' requires positive width/rise/run and steps >= 2",
            stair.span,
            object_id=stair.uid,
        )
        return None
    rot_q = stair.properties.get("rotation")
    rot_deg = rot_q.to_deg() if isinstance(rot_q, Quantity) else 0.0
    poly = _make_rect_poly(ox, oy, run_mm, w_mm)
    if abs(rot_deg) > 1e-6:
        from shapely.affinity import rotate as _rotate_poly

        poly = _rotate_poly(poly, rot_deg, origin=(ox, oy))
    st = StairGeom(
        uid=stair.uid,
        name=stair.name,
        origin_mm=(ox, oy),
        width_mm=w_mm,
        rise_mm=rise_mm,
        run_mm=run_mm,
        steps=steps,
        rotation_deg=rot_deg,
        material=stair.properties.get("material"),
        polygon=poly,
    )
    # NBC 2016 comfort & safety heuristic checks (conceptual warning only)
    if st.riser_mm > 190.0 or st.tread_mm < 250.0:
        diags.warning(
            "W3301",
            f"Stair '{stair.name}' riser ({st.riser_mm:.1f}mm) or tread ({st.tread_mm:.1f}mm) "
            f"outside typical residential guideline (R<=190mm, T>=250mm; verify NBC 2016)",
            stair.span,
            object_id=stair.uid,
        )
    return st


def _build_column(
    col: ResolvedEntity, default_height_mm: float, diags: DiagnosticBag
) -> Optional[ColumnGeom]:
    origin = col.properties.get("origin")
    size = col.properties.get("size")
    if not origin or not size:
        return None
    ox, oy = _coord_to_mm(origin)
    sx, sy = _coord_to_mm(size)
    if sx <= 0 or sy <= 0:
        diags.error(
            "E3101",
            f"Column '{col.name}' size must be strictly positive",
            col.property_spans.get("size", col.span),
            object_id=col.uid,
        )
        return None
    hq = col.properties.get("height")
    h_mm = hq.to_mm() if isinstance(hq, Quantity) else default_height_mm
    return ColumnGeom(
        uid=col.uid,
        name=col.name,
        origin_mm=(ox, oy),
        size_mm=(sx, sy),
        height_mm=h_mm,
        material=col.properties.get("material"),
        polygon=_make_rect_poly(ox, oy, sx, sy),
    )


def _build_beam(
    beam: ResolvedEntity, default_elev_mm: float, diags: DiagnosticBag
) -> Optional[BeamGeom]:
    start_q = beam.properties.get("start")
    end_q = beam.properties.get("end")
    wq = beam.properties.get("width")
    dq = beam.properties.get("depth")
    if not start_q or not end_q or not isinstance(wq, Quantity) or not isinstance(dq, Quantity):
        return None
    s_mm = _coord_to_mm(start_q)
    e_mm = _coord_to_mm(end_q)
    w_mm = wq.to_mm()
    d_mm = dq.to_mm()
    if w_mm <= 0 or d_mm <= 0:
        diags.error(
            "E3101",
            f"Beam '{beam.name}' width and depth must be positive",
            beam.span,
            object_id=beam.uid,
        )
        return None
    fp, length_mm, _, _ = _wall_footprint(s_mm, e_mm, w_mm, "center")
    if length_mm <= 1e-3:
        diags.error(
            "E3101",
            f"Beam '{beam.name}' has zero length",
            beam.span,
            object_id=beam.uid,
        )
        return None
    eq = beam.properties.get("elevation")
    elev_mm = eq.to_mm() if isinstance(eq, Quantity) else (default_elev_mm - d_mm)
    return BeamGeom(
        uid=beam.uid,
        name=beam.name,
        start_mm=s_mm,
        end_mm=e_mm,
        width_mm=w_mm,
        depth_mm=d_mm,
        elevation_mm=elev_mm,
        material=beam.properties.get("material"),
        footprint=fp,
    )


def _build_furniture(furn: ResolvedEntity, diags: DiagnosticBag) -> Optional[FurnitureGeom]:
    origin = furn.properties.get("origin")
    size = furn.properties.get("size")
    if not origin or not size:
        return None
    ox, oy = _coord_to_mm(origin)
    sx, sy = _coord_to_mm(size)
    if sx <= 0 or sy <= 0:
        diags.error(
            "E3101",
            f"Furniture '{furn.name}' size must be strictly positive",
            furn.property_spans.get("size", furn.span),
            object_id=furn.uid,
        )
        return None
    h = furn.properties.get("height")
    h_mm = h.to_mm() if isinstance(h, Quantity) else 750.0
    rot = furn.properties.get("rotation")
    rot_deg = rot.to_deg() if isinstance(rot, Quantity) else 0.0
    poly = _make_rect_poly(ox, oy, sx, sy)
    if abs(rot_deg) > 1e-6:
        from shapely.affinity import rotate as _rotate_poly

        cx, cy = ox + sx / 2.0, oy + sy / 2.0
        poly = _rotate_poly(poly, rot_deg, origin=(cx, cy))
    return FurnitureGeom(
        uid=furn.uid,
        name=furn.name,
        asset=furn.properties.get("asset", "box"),
        label=furn.properties.get("label", furn.name.replace("_", " ").title()),
        origin_mm=(ox, oy),
        size_mm=(sx, sy),
        height_mm=h_mm,
        rotation_deg=rot_deg,
        polygon=poly,
    )


def _build_wall(
    wall: ResolvedEntity, default_height_mm: float, diags: DiagnosticBag
) -> Optional[WallGeom]:
    start_q = wall.properties.get("start")
    end_q = wall.properties.get("end")
    thick_q = wall.properties.get("thickness")
    height_q = wall.properties.get("height")
    if not start_q or not end_q or not isinstance(thick_q, Quantity):
        return None

    start_mm = _coord_to_mm(start_q)
    end_mm = _coord_to_mm(end_q)
    thick_mm = thick_q.to_mm()
    height_mm = height_q.to_mm() if isinstance(height_q, Quantity) else default_height_mm
    alignment = wall.properties.get("alignment", "center")

    if thick_mm <= 0 or height_mm <= 0:
        diags.error(
            "E3101",
            f"Wall '{wall.name}' thickness and height must be positive",
            wall.span,
            object_id=wall.uid,
        )
        return None

    footprint, length_mm, (ux, uy), (nx, ny) = _wall_footprint(
        start_mm, end_mm, thick_mm, alignment
    )
    if length_mm <= 1e-3:
        diags.error(
            "E3101",
            f"Wall '{wall.name}' has zero length (start == end)",
            wall.span,
            object_id=wall.uid,
        )
        return None

    wgeom = WallGeom(
        uid=wall.uid,
        name=wall.name,
        qualified_path=wall.qualified_path,
        start_mm=start_mm,
        end_mm=end_mm,
        length_mm=length_mm,
        thickness_mm=thick_mm,
        height_mm=height_mm,
        alignment=alignment,
        material=wall.properties.get("material"),
        footprint=footprint,
    )

    # Validate hosted doors and windows (Spec §3.4, §4.3 E3004)
    intervals: list[tuple[float, float, str, ResolvedEntity]] = []
    for child in wall.children:
        if child.kind not in ("door", "window"):
            continue
        off_q = child.properties.get("offset")
        wid_q = child.properties.get("width")
        ht_q = child.properties.get("height")
        sill_q = child.properties.get("sill")
        if not (isinstance(off_q, Quantity) and isinstance(wid_q, Quantity) and isinstance(ht_q, Quantity)):
            continue

        off_mm = off_q.to_mm()
        wid_mm = wid_q.to_mm()
        ht_mm = ht_q.to_mm()
        sill_mm = sill_q.to_mm() if isinstance(sill_q, Quantity) else 0.0

        if wid_mm <= 0 or ht_mm <= 0:
            diags.error(
                "E3004",
                f"{child.kind.title()} '{child.name}' width and height must be positive",
                child.span,
                object_id=child.uid,
            )
            continue

        if off_mm < 0 or off_mm + wid_mm > length_mm + 1e-6:
            diags.error(
                "E3004",
                f"{child.kind.title()} '{child.name}' (offset {off_mm:.0f}mm + width {wid_mm:.0f}mm = {off_mm + wid_mm:.0f}mm) exceeds host wall '{wall.name}' length ({length_mm:.0f}mm)",
                child.property_spans.get("width", child.span),
                object_id=child.uid,
                formula=f"offset ({off_mm:.0f}mm) + width ({wid_mm:.0f}mm) <= wall.length ({length_mm:.0f}mm)",
            )
            continue

        if sill_mm < 0 or sill_mm + ht_mm > height_mm + 1e-6:
            diags.error(
                "E3004",
                f"{child.kind.title()} '{child.name}' (sill {sill_mm:.0f}mm + height {ht_mm:.0f}mm = {sill_mm + ht_mm:.0f}mm) exceeds host wall '{wall.name}' height ({height_mm:.0f}mm)",
                child.property_spans.get("height", child.span),
                object_id=child.uid,
                formula=f"sill ({sill_mm:.0f}mm) + height ({ht_mm:.0f}mm) <= wall.height ({height_mm:.0f}mm)",
            )
            continue

        # Overlap check against other openings on same host wall
        for prev_start, prev_end, prev_name, prev_ent in intervals:
            if off_mm < prev_end - 1e-6 and (off_mm + wid_mm) > prev_start + 1e-6:
                diags.error(
                    "E3004",
                    f"{child.kind.title()} '{child.name}' [{off_mm:.0f}..{off_mm+wid_mm:.0f}mm] overlaps '{prev_name}' [{prev_start:.0f}..{prev_end:.0f}mm] on wall '{wall.name}'",
                    child.span,
                    object_id=child.uid,
                    related_spans=[prev_ent.span],
                )
        intervals.append((off_mm, off_mm + wid_mm, child.name, child))

        p1 = (start_mm[0] + ux * off_mm, start_mm[1] + uy * off_mm)
        p2 = (start_mm[0] + ux * (off_mm + wid_mm), start_mm[1] + uy * (off_mm + wid_mm))
        op_poly, _, _, _ = _wall_footprint(p1, p2, thick_mm + 2.0, alignment)
        wgeom.openings.append(
            OpeningGeom(
                uid=child.uid,
                kind=child.kind,
                name=child.name,
                offset_mm=off_mm,
                width_mm=wid_mm,
                height_mm=ht_mm,
                sill_mm=sill_mm,
                swing=child.properties.get("swing", "in_left"),
                p1_mm=p1,
                p2_mm=p2,
                normal=(nx, ny),
                footprint=op_poly,
            )
        )

    wgeom.openings.sort(key=lambda o: o.offset_mm)
    return wgeom
