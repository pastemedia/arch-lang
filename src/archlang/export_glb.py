"""Spec-compliant binary glTF 2.0 (.glb) 3D exporter (Spec §5.2, §10).

Converts ArchLang world coordinates (X east, Y north, Z up, mm) into glTF 2.0
metres right-handed Y-up (x_gltf = x_m, y_gltf = z_m, z_gltf = -y_m).
Walls are extruded with exact door and window cutouts (piers, sills, lintels).
"""

from __future__ import annotations

import json
import math
import struct
from typing import Any

from .geom2d import ProjectGeom, WallGeom


def _to_gltf(x_mm: float, y_mm: float, z_mm: float) -> tuple[float, float, float]:
    return (x_mm / 1000.0, z_mm / 1000.0, -y_mm / 1000.0)


def _sub3(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross3(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _norm3(v: tuple[float, float, float]) -> tuple[float, float, float]:
    m = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if m <= 1e-12:
        return (0.0, 1.0, 0.0)
    return (v[0] / m, v[1] / m, v[2] / m)


class _MeshBuilder:
    def __init__(self) -> None:
        self.positions: list[float] = []
        self.normals: list[float] = []
        self.indices: list[int] = []

    def add_quad(
        self,
        p0: tuple[float, float, float],
        p1: tuple[float, float, float],
        p2: tuple[float, float, float],
        p3: tuple[float, float, float],
    ) -> None:
        n = _norm3(_cross3(_sub3(p1, p0), _sub3(p2, p0)))
        base = len(self.positions) // 3
        for p in (p0, p1, p2, p3):
            self.positions.extend(p)
            self.normals.extend(n)
        self.indices.extend([base, base + 1, base + 2, base, base + 2, base + 3])

    def add_prism_box(
        self,
        corners_xy_mm: list[tuple[float, float]],
        z0_mm: float,
        z1_mm: float,
    ) -> None:
        """Add an extruded 4-corner CCW prism in ArchLang Z-up mm."""
        if len(corners_xy_mm) != 4 or z1_mm <= z0_mm:
            return
        b = [_to_gltf(x, y, z0_mm) for x, y in corners_xy_mm]
        t = [_to_gltf(x, y, z1_mm) for x, y in corners_xy_mm]
        # Top (+Y in glTF)
        self.add_quad(t[0], t[1], t[2], t[3])
        # Bottom (-Y in glTF)
        self.add_quad(b[3], b[2], b[1], b[0])
        # 4 side faces
        for i in range(4):
            j = (i + 1) % 4
            self.add_quad(b[i], b[j], t[j], t[i])


def _wall_segment_corners(
    w: WallGeom, s0_mm: float, s1_mm: float
) -> list[tuple[float, float]]:
    dx = w.end_mm[0] - w.start_mm[0]
    dy = w.end_mm[1] - w.start_mm[1]
    L = w.length_mm
    ux, uy = dx / L, dy / L
    nx, ny = -uy, ux
    if w.alignment == "left":
        dl, dr = w.thickness_mm, 0.0
    elif w.alignment == "right":
        dl, dr = 0.0, -w.thickness_mm
    else:
        dl, dr = w.thickness_mm / 2.0, -w.thickness_mm / 2.0

    a = (w.start_mm[0] + ux * s0_mm, w.start_mm[1] + uy * s0_mm)
    b = (w.start_mm[0] + ux * s1_mm, w.start_mm[1] + uy * s1_mm)
    return [
        (a[0] + nx * dr, a[1] + ny * dr),
        (b[0] + nx * dr, b[1] + ny * dr),
        (b[0] + nx * dl, b[1] + ny * dl),
        (a[0] + nx * dl, a[1] + ny * dl),
    ]


def _extrude_wall_with_openings(
    mb: _MeshBuilder, w: WallGeom, base_z_mm: float
) -> None:
    cursor = 0.0
    for o in w.openings:
        # Solid pier before opening
        if o.offset_mm > cursor + 1e-3:
            corners = _wall_segment_corners(w, cursor, o.offset_mm)
            mb.add_prism_box(corners, base_z_mm, base_z_mm + w.height_mm)

        op_end = o.offset_mm + o.width_mm
        op_corners = _wall_segment_corners(w, o.offset_mm, op_end)
        # Sill wall below opening (for windows)
        if o.sill_mm > 1e-3:
            mb.add_prism_box(op_corners, base_z_mm, base_z_mm + o.sill_mm)
        # Lintel wall above opening
        op_top = o.sill_mm + o.height_mm
        if op_top < w.height_mm - 1e-3:
            mb.add_prism_box(op_corners, base_z_mm + op_top, base_z_mm + w.height_mm)

        cursor = op_end

    # Trailing solid pier
    if cursor < w.length_mm - 1e-3:
        corners = _wall_segment_corners(w, cursor, w.length_mm)
        mb.add_prism_box(corners, base_z_mm, base_z_mm + w.height_mm)


def export_project_glb(pgeom: ProjectGeom) -> bytes:
    """Export entire project 3D model to binary glTF 2.0 (.glb)."""
    buffer_data = bytearray()
    buffer_views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []
    meshes: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []

    materials = [
        {
            "name": "WallPlaster",
            "pbrMetallicRoughness": {
                "baseColorFactor": [0.88, 0.87, 0.84, 1.0],
                "metallicFactor": 0.0,
                "roughnessFactor": 0.85,
            },
        },
        {
            "name": "FloorSlab",
            "pbrMetallicRoughness": {
                "baseColorFactor": [0.76, 0.72, 0.65, 1.0],
                "metallicFactor": 0.0,
                "roughnessFactor": 0.75,
            },
        },
        {
            "name": "FurnitureWood",
            "pbrMetallicRoughness": {
                "baseColorFactor": [0.55, 0.42, 0.30, 1.0],
                "metallicFactor": 0.0,
                "roughnessFactor": 0.65,
            },
        },
    ]

    def _pad4() -> None:
        while len(buffer_data) % 4 != 0:
            buffer_data.append(0)

    def _commit_mesh(
        name: str, mb: _MeshBuilder, material_idx: int, extras: dict[str, Any]
    ) -> None:
        if not mb.indices:
            return

        # Positions
        _pad4()
        pos_offset = len(buffer_data)
        pos_bytes = struct.pack(f"<{len(mb.positions)}f", *mb.positions)
        buffer_data.extend(pos_bytes)
        pos_bv = len(buffer_views)
        buffer_views.append(
            {
                "buffer": 0,
                "byteOffset": pos_offset,
                "byteLength": len(pos_bytes),
                "target": 34962,
            }
        )
        xs = mb.positions[0::3]
        ys = mb.positions[1::3]
        zs = mb.positions[2::3]
        pos_acc = len(accessors)
        accessors.append(
            {
                "bufferView": pos_bv,
                "componentType": 5126,
                "count": len(mb.positions) // 3,
                "type": "VEC3",
                "min": [min(xs), min(ys), min(zs)],
                "max": [max(xs), max(ys), max(zs)],
            }
        )

        # Normals
        _pad4()
        nrm_offset = len(buffer_data)
        nrm_bytes = struct.pack(f"<{len(mb.normals)}f", *mb.normals)
        buffer_data.extend(nrm_bytes)
        nrm_bv = len(buffer_views)
        buffer_views.append(
            {
                "buffer": 0,
                "byteOffset": nrm_offset,
                "byteLength": len(nrm_bytes),
                "target": 34962,
            }
        )
        nrm_acc = len(accessors)
        accessors.append(
            {
                "bufferView": nrm_bv,
                "componentType": 5126,
                "count": len(mb.normals) // 3,
                "type": "VEC3",
            }
        )

        # Indices (UNSIGNED_INT 5125)
        _pad4()
        idx_offset = len(buffer_data)
        idx_bytes = struct.pack(f"<{len(mb.indices)}I", *mb.indices)
        buffer_data.extend(idx_bytes)
        idx_bv = len(buffer_views)
        buffer_views.append(
            {
                "buffer": 0,
                "byteOffset": idx_offset,
                "byteLength": len(idx_bytes),
                "target": 34963,
            }
        )
        idx_acc = len(accessors)
        accessors.append(
            {
                "bufferView": idx_bv,
                "componentType": 5125,
                "count": len(mb.indices),
                "type": "SCALAR",
                "min": [min(mb.indices)],
                "max": [max(mb.indices)],
            }
        )

        mesh_idx = len(meshes)
        meshes.append(
            {
                "name": name,
                "primitives": [
                    {
                        "attributes": {"POSITION": pos_acc, "NORMAL": nrm_acc},
                        "indices": idx_acc,
                        "material": material_idx,
                    }
                ],
            }
        )
        nodes.append({"name": name, "mesh": mesh_idx, "extras": extras})

    for lvl in pgeom.levels:
        # Walls
        for w in lvl.walls:
            mb = _MeshBuilder()
            _extrude_wall_with_openings(mb, w, lvl.elevation_mm)
            _commit_mesh(
                f"{lvl.name}_{w.name}",
                mb,
                0,
                {"uid": w.uid, "kind": "wall", "name": w.name, "level": lvl.name},
            )

        # Room floor slabs (150mm conceptual floor plate below elevation)
        for r in lvl.rooms:
            minx, miny, maxx, maxy = r.polygon.bounds
            mb = _MeshBuilder()
            mb.add_prism_box(
                [(minx, miny), (maxx, miny), (maxx, maxy), (minx, maxy)],
                lvl.elevation_mm - 150.0,
                lvl.elevation_mm,
            )
            _commit_mesh(
                f"{lvl.name}_floor_{r.name}",
                mb,
                1,
                {"uid": r.uid, "kind": "room", "name": r.name, "level": lvl.name},
            )

        # Structural columns
        for c in lvl.columns:
            ox, oy = c.origin_mm
            sx, sy = c.size_mm
            mb = _MeshBuilder()
            mb.add_prism_box(
                [(ox, oy), (ox + sx, oy), (ox + sx, oy + sy), (ox, oy + sy)],
                lvl.elevation_mm,
                lvl.elevation_mm + c.height_mm,
            )
            _commit_mesh(
                f"{lvl.name}_col_{c.name}",
                mb,
                0,
                {"uid": c.uid, "kind": "column", "name": c.name, "level": lvl.name},
            )

        # Structural beams
        for b in lvl.beams:
            coords = list(b.footprint.exterior.coords)[:4]
            if len(coords) == 4:
                mb = _MeshBuilder()
                mb.add_prism_box(
                    [(p[0], p[1]) for p in coords],
                    lvl.elevation_mm + b.elevation_mm,
                    lvl.elevation_mm + b.elevation_mm + b.depth_mm,
                )
                _commit_mesh(
                    f"{lvl.name}_beam_{b.name}",
                    mb,
                    0,
                    {"uid": b.uid, "kind": "beam", "name": b.name, "level": lvl.name},
                )

        # Roofs (flat slab or sloped gable/shed)
        for rf in lvl.roofs:
            minx, miny, maxx, maxy = rf.polygon.bounds
            z0 = lvl.elevation_mm + rf.elevation_mm
            z1 = z0 + rf.thickness_mm
            mb = _MeshBuilder()
            if rf.roof_type == "gable" and rf.slope_deg > 0.1:
                half_span = (maxy - miny) / 2.0
                ridge_z = z1 + half_span * math.tan(math.radians(min(rf.slope_deg, 60.0)))
                mid_y = (miny + maxy) / 2.0
                e0 = _to_gltf(minx, miny, z0)
                e1 = _to_gltf(maxx, miny, z0)
                e2 = _to_gltf(maxx, maxy, z0)
                e3 = _to_gltf(minx, maxy, z0)
                r0 = _to_gltf(minx, mid_y, ridge_z)
                r1 = _to_gltf(maxx, mid_y, ridge_z)
                mb.add_quad(e0, e1, r1, r0)
                mb.add_quad(e2, e3, r0, r1)
                mb.add_quad(e3, e2, e1, e0)
            elif rf.roof_type == "shed" and rf.slope_deg > 0.1:
                rise = (maxy - miny) * math.tan(math.radians(min(rf.slope_deg, 45.0)))
                b0 = _to_gltf(minx, miny, z0)
                b1 = _to_gltf(maxx, miny, z0)
                b2 = _to_gltf(maxx, maxy, z0 + rise)
                b3 = _to_gltf(minx, maxy, z0 + rise)
                mb.add_quad(b0, b1, b2, b3)
                mb.add_quad(b3, b2, b1, b0)
            else:
                mb.add_prism_box(
                    [(minx, miny), (maxx, miny), (maxx, maxy), (minx, maxy)],
                    z0,
                    z1,
                )
            _commit_mesh(
                f"{lvl.name}_roof_{rf.name}",
                mb,
                0,
                {"uid": rf.uid, "kind": "roof", "name": rf.name, "roof_type": rf.roof_type},
            )

        # Stepped 3D stair flights
        for st in lvl.stairs:
            mb = _MeshBuilder()
            ox, oy = st.origin_mm
            rad = math.radians(st.rotation_deg)
            ux, uy = math.cos(rad), math.sin(rad)
            nx, ny = -uy, ux
            step_run = st.run_mm / max(1, st.steps)
            step_rise = st.rise_mm / max(1, st.steps)
            for k in range(st.steps):
                d0 = k * step_run
                d1 = (k + 1) * step_run
                p0 = (ox + ux * d0, oy + uy * d0)
                p1 = (ox + ux * d1, oy + uy * d1)
                p2 = (p1[0] + nx * st.width_mm, p1[1] + ny * st.width_mm)
                p3 = (p0[0] + nx * st.width_mm, p0[1] + ny * st.width_mm)
                mb.add_prism_box(
                    [p0, p1, p2, p3],
                    lvl.elevation_mm + k * step_rise,
                    lvl.elevation_mm + (k + 1) * step_rise,
                )
            _commit_mesh(
                f"{lvl.name}_stair_{st.name}",
                mb,
                2,
                {"uid": st.uid, "kind": "stair", "name": st.name, "steps": st.steps},
            )

        # Furniture boxes
        for f in lvl.furniture:
            ox, oy = f.origin_mm
            sx, sy = f.size_mm
            mb = _MeshBuilder()
            mb.add_prism_box(
                [(ox, oy), (ox + sx, oy), (ox + sx, oy + sy), (ox, oy + sy)],
                lvl.elevation_mm,
                lvl.elevation_mm + f.height_mm,
            )
            _commit_mesh(
                f"{lvl.name}_furn_{f.name}",
                mb,
                2,
                {"uid": f.uid, "kind": "furniture", "name": f.name, "asset": f.asset},
            )

    from . import __version__

    _pad4()
    gltf_doc: dict[str, Any] = {
        "asset": {
            "version": "2.0",
            "generator": f"ArchLang v{__version__}",
        },
        "scene": 0,
        "scenes": [{"name": pgeom.project_name, "nodes": list(range(len(nodes)))}],
        "nodes": nodes,
        "meshes": meshes,
        "materials": materials,
        "accessors": accessors,
        "bufferViews": buffer_views,
        "buffers": [{"byteLength": len(buffer_data)}],
    }

    json_bytes = json.dumps(gltf_doc, separators=(",", ":")).encode("utf-8")
    while len(json_bytes) % 4 != 0:
        json_bytes += b" "

    total_length = 12 + 8 + len(json_bytes) + 8 + len(buffer_data)
    header = struct.pack("<III", 0x46546C67, 2, total_length)  # 'glTF', v2
    json_chunk = struct.pack("<II", len(json_bytes), 0x4E4F534A) + json_bytes
    bin_chunk = struct.pack("<II", len(buffer_data), 0x004E4942) + bytes(buffer_data)
    return header + json_chunk + bin_chunk
