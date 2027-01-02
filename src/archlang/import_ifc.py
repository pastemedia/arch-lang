"""Pure-Python ISO-10303-21 IFC4 / IFC4.3 importer (`arch import-ifc`).

Parses IFC STEP spatial hierarchies (`IFCPROJECT`, `IFCBUILDINGSTOREY`),
placements (`IFCLOCALPLACEMENT`, `IFCAXIS2PLACEMENT3D`), swept-solid geometry
(`IFCEXTRUDEDAREASOLID`, `IFCRECTANGLEPROFILEDEF`, `IFCARBITRARYCLOSEDPROFILEDEF`,
`IFCARBITRARYPROFILEDEFWITHVOIDS`), boolean wall openings (`IFCRELVOIDSELEMENT`,
`IFCOPENINGELEMENT`, `IFCRELFILLSELEMENT`), and structural/architectural elements
(`IFCWALL`/`IFCWALLSTANDARDCASE`, `IFCDOOR`, `IFCWINDOW`, `IFCSLAB`, `IFCCOLUMN`,
`IFCBEAM`, `IFCSPACE`, `IFCSTAIR`, `IFCFOOTING`) into valid, compilable `.arch` source.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from .validate_ifc import split_step_top_args


def _ref_id(tok: str) -> int | None:
    m = re.match(r"^#(\d+)$", tok.strip())
    return int(m.group(1)) if m else None


def _ref_list(tok: str) -> list[int]:
    return [int(x) for x in re.findall(r"#(\d+)", tok)]


def _unquote(tok: str, default: str = "") -> str:
    s = tok.strip()
    if len(s) >= 2 and s.startswith("'") and s.endswith("'"):
        return s[1:-1].replace("''", "'")
    return default


def _float_tuple(tok: str) -> tuple[float, ...]:
    s = tok.strip()
    if s.startswith("(") and s.endswith(")"):
        s = s[1:-1]
    out: list[float] = []
    for part in s.split(","):
        p = part.strip()
        if p:
            try:
                out.append(float(p))
            except ValueError:
                pass
    return tuple(out)


def _safe_ident(raw: str, prefix: str, idx: int) -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in raw).strip("_")
    if not cleaned:
        return f"{prefix}{idx:02d}"
    if cleaned[0].isdigit():
        cleaned = f"{prefix}_{cleaned}"
    return cleaned


def import_ifc_to_arch(ifc_text: str, project_name: str | None = None) -> str:
    """Convert an ISO-10303-21 IFC4 / IFC4.3 STEP string into compilable ArchLang v0.3 source."""
    ent_re = re.compile(r"^#(\d+)\s*=\s*([A-Z0-9_]+)\((.*)\);$")
    ents: dict[int, tuple[str, list[str]]] = {}
    in_data = False
    for raw in ifc_text.splitlines():
        line = raw.strip()
        if line == "DATA;":
            in_data = True
            continue
        if line == "ENDSEC;" and in_data:
            break
        if not in_data or not line:
            continue
        m = ent_re.match(line)
        if m:
            ents[int(m.group(1))] = (m.group(2), split_step_top_args(m.group(3)))

    # Detect length unit scale to mm (MILLI + METRE = 1.0, METRE = 1000.0)
    unit_scale_mm = 1.0
    for etype, args in ents.values():
        if etype == "IFCSIUNIT" and len(args) >= 4 and ".LENGTHUNIT." in args[1]:
            if ".MILLI." in args[2]:
                unit_scale_mm = 1.0
            elif ".CENTI." in args[2]:
                unit_scale_mm = 10.0
            elif ".METRE." in args[3]:
                unit_scale_mm = 1000.0

    def pt_coords(pid: int | None) -> tuple[float, float, float]:
        if pid is None or pid not in ents:
            return (0.0, 0.0, 0.0)
        _, a = ents[pid]
        vals = _float_tuple(a[0]) if a else ()
        x = (vals[0] if len(vals) > 0 else 0.0) * unit_scale_mm
        y = (vals[1] if len(vals) > 1 else 0.0) * unit_scale_mm
        z = (vals[2] if len(vals) > 2 else 0.0) * unit_scale_mm
        return (x, y, z)

    def dir_vec(did: int | None, default: tuple[float, float, float] = (1.0, 0.0, 0.0)) -> tuple[float, float, float]:
        if did is None or did not in ents:
            return default
        _, a = ents[did]
        vals = _float_tuple(a[0]) if a else ()
        if len(vals) >= 2:
            vx, vy = vals[0], vals[1]
            vz = vals[2] if len(vals) > 2 else 0.0
            n = math.hypot(vx, vy)
            if n > 1e-9 and abs(vz) < 1e-6:
                return (vx / n, vy / n, 0.0)
            return (vx, vy, vz)
        return default

    def axis3d(aid: int | None) -> tuple[tuple[float, float, float], tuple[float, float]]:
        if aid is None or aid not in ents:
            return (0.0, 0.0, 0.0), (1.0, 0.0)
        _, a = ents[aid]
        loc = pt_coords(_ref_id(a[0])) if len(a) > 0 else (0.0, 0.0, 0.0)
        ref_d = dir_vec(_ref_id(a[2]), (1.0, 0.0, 0.0)) if len(a) > 2 else (1.0, 0.0, 0.0)
        return loc, (ref_d[0], ref_d[1])

    def local_placement_rel(lpid: int | None) -> tuple[int | None, tuple[float, float, float], tuple[float, float]]:
        if lpid is None or lpid not in ents or ents[lpid][0] != "IFCLOCALPLACEMENT":
            return None, (0.0, 0.0, 0.0), (1.0, 0.0)
        _, a = ents[lpid]
        parent_lp = _ref_id(a[0]) if len(a) > 0 else None
        loc, ux_uy = axis3d(_ref_id(a[1]) if len(a) > 1 else None)
        return parent_lp, loc, ux_uy

    def extruded_solid(prod_rep_id: int | None) -> tuple[str, dict[str, Any], float] | None:
        if prod_rep_id is None or prod_rep_id not in ents:
            return None
        _, pargs = ents[prod_rep_id]
        if len(pargs) < 3:
            return None
        for srep_id in _ref_list(pargs[2]):
            if srep_id not in ents:
                continue
            _, sargs = ents[srep_id]
            if len(sargs) < 4:
                continue
            for item_id in _ref_list(sargs[3]):
                if item_id not in ents:
                    continue
                itype, iargs = ents[item_id]
                if itype == "IFCEXTRUDEDAREASOLID" and len(iargs) >= 4:
                    prof_id = _ref_id(iargs[0])
                    depth = float(iargs[3]) * unit_scale_mm
                    if prof_id and prof_id in ents:
                        ptype, pr_args = ents[prof_id]
                        if ptype == "IFCRECTANGLEPROFILEDEF" and len(pr_args) >= 5:
                            xdim = float(pr_args[3]) * unit_scale_mm
                            ydim = float(pr_args[4]) * unit_scale_mm
                            ax2_id = _ref_id(pr_args[2])
                            ox2, oy2 = 0.0, 0.0
                            if ax2_id and ax2_id in ents and ents[ax2_id][0] == "IFCAXIS2PLACEMENT2D":
                                p2 = pt_coords(_ref_id(ents[ax2_id][1][0]))
                                ox2, oy2 = p2[0], p2[1]
                            return "RECT", {"xdim": xdim, "ydim": ydim, "cx": ox2, "cy": oy2}, depth
                        if ptype in ("IFCARBITRARYCLOSEDPROFILEDEF", "IFCARBITRARYPROFILEDEFWITHVOIDS") and len(pr_args) >= 3:
                            pl_id = _ref_id(pr_args[2])
                            pts = _polyline_points(pl_id)
                            holes: list[list[tuple[float, float]]] = []
                            if ptype == "IFCARBITRARYPROFILEDEFWITHVOIDS" and len(pr_args) >= 4:
                                for hid in _ref_list(pr_args[3]):
                                    hpts = _polyline_points(hid)
                                    if len(hpts) >= 3:
                                        holes.append(hpts)
                            return "POLY", {"points": pts, "holes": holes}, depth
        return None

    def _polyline_points(pl_id: int | None) -> list[tuple[float, float]]:
        if pl_id is None or pl_id not in ents or ents[pl_id][0] != "IFCPOLYLINE":
            return []
        pids = _ref_list(ents[pl_id][1][0])
        coords = [(pt_coords(pid)[0], pt_coords(pid)[1]) for pid in pids]
        if len(coords) >= 4 and math.hypot(coords[0][0] - coords[-1][0], coords[0][1] - coords[-1][1]) < 1.0:
            coords = coords[:-1]
        return coords

    # Project name/label
    proj_label = "Imported IFC Project"
    for etype, args in ents.values():
        if etype == "IFCPROJECT" and len(args) >= 3:
            proj_label = _unquote(args[2], proj_label) or proj_label
            break
    pname = _safe_ident(project_name or proj_label.lower(), "ifc_project", 1)

    # Storeys, spatial containment, aggregates, voids, fills
    storeys: list[tuple[int, str, str, float]] = []  # (id, ident, label, elev_mm)
    for eid, (etype, args) in ents.items():
        if etype == "IFCBUILDINGSTOREY" and len(args) >= 10:
            lbl = _unquote(args[2], f"level_{len(storeys) + 1}")
            try:
                elev = float(args[9]) * unit_scale_mm
            except ValueError:
                _, loc, _ = local_placement_rel(_ref_id(args[5]))
                elev = loc[2]
            storeys.append((eid, _safe_ident(lbl.lower(), "level", len(storeys) + 1), lbl, elev))
    storeys.sort(key=lambda s: s[3])
    if not storeys:
        storeys.append((0, "ground", "Ground Floor", 0.0))

    # Deduplicate storey identifiers
    used_lvl_names: set[str] = set()
    norm_storeys: list[tuple[int, str, str, float]] = []
    for idx, (sid, sident, slbl, selev) in enumerate(storeys, start=1):
        if sident in used_lvl_names:
            sident = f"{sident}_{idx}"
        used_lvl_names.add(sident)
        norm_storeys.append((sid, sident, slbl, selev))

    contained_by_storey: dict[int, list[int]] = {s[0]: [] for s in norm_storeys}
    spaces_by_storey: dict[int, list[int]] = {s[0]: [] for s in norm_storeys}
    voids_by_host: dict[int, list[int]] = {}
    fill_by_opening: dict[int, int] = {}

    for etype, args in ents.values():
        if etype == "IFCRELCONTAINEDINSPATIALSTRUCTURE" and len(args) >= 6:
            st_id = _ref_id(args[5])
            if st_id in contained_by_storey:
                contained_by_storey[st_id].extend(_ref_list(args[4]))
        elif etype == "IFCRELAGGREGATES" and len(args) >= 6:
            parent_id = _ref_id(args[4])
            if parent_id in spaces_by_storey:
                for cid in _ref_list(args[5]):
                    if cid in ents and ents[cid][0] == "IFCSPACE":
                        spaces_by_storey[parent_id].append(cid)
        elif etype == "IFCRELVOIDSELEMENT" and len(args) >= 6:
            hid = _ref_id(args[4])
            oid = _ref_id(args[5])
            if hid and oid:
                voids_by_host.setdefault(hid, []).append(oid)
        elif etype == "IFCRELFILLSELEMENT" and len(args) >= 6:
            oid = _ref_id(args[4])
            fid = _ref_id(args[5])
            if oid and fid:
                fill_by_opening[oid] = fid

    lines: list[str] = [
        "@version 0.3;",
        f"project {pname} {{",
        f'  label: "{proj_label.replace(chr(34), chr(39))}";',
        "  units: mm;",
    ]

    for s_idx, (sid, sident, slbl, selev) in enumerate(norm_storeys):
        if s_idx + 1 < len(norm_storeys):
            sh = max(2400.0, norm_storeys[s_idx + 1][3] - selev)
        else:
            sh = 3000.0
        lines.append(f"\n  level {sident} {{")
        lines.append(f'    label: "{slbl.replace(chr(34), chr(39))}";')
        lines.append(f"    elevation: {round(selev)}mm;")
        lines.append(f"    height: {round(sh)}mm;")

        lvl_used: set[str] = set()

        def uniq(raw_nm: str, pfx: str, k: int) -> str:
            cand = _safe_ident(raw_nm, pfx, k)
            if cand in lvl_used:
                cand = f"{cand}_{k}"
            lvl_used.add(cand)
            return cand

        # Spaces -> rooms
        for k, sp_id in enumerate(spaces_by_storey.get(sid, []), start=1):
            _, sargs = ents[sp_id]
            rname = uniq(_unquote(sargs[2], f"room_{k}"), "room", k)
            rlbl = _unquote(sargs[3], rname)
            _, loc, _ = local_placement_rel(_ref_id(sargs[5]))
            geom = extruded_solid(_ref_id(sargs[6]))
            if geom and geom[0] == "POLY" and len(geom[1]["points"]) >= 3:
                pts_s = ", ".join(f"({round(loc[0] + px)}mm, {round(loc[1] + py)}mm)" for px, py in geom[1]["points"])
                lines.append(f'    room {rname} {{ label: "{rlbl}"; polygon: [{pts_s}]; use: other; }}')
            elif geom and geom[0] == "RECT":
                w, d = geom[1]["xdim"], geom[1]["ydim"]
                ox = loc[0] + geom[1]["cx"] - w * 0.5
                oy = loc[1] + geom[1]["cy"] - d * 0.5
                lines.append(
                    f'    room {rname} {{ label: "{rlbl}"; origin: ({round(ox)}mm, {round(oy)}mm); size: ({round(w)}mm, {round(d)}mm); use: other; }}'
                )

        # Contained elements
        for k, cid in enumerate(contained_by_storey.get(sid, []), start=1):
            if cid not in ents:
                continue
            ctype, cargs = ents[cid]
            if ctype in ("IFCDOOR", "IFCWINDOW"):
                continue  # emitted inside host wall
            raw_nm = _unquote(cargs[2], f"{ctype.lower()}_{k}") if len(cargs) > 2 else f"e_{k}"
            _, loc, (ux, uy) = local_placement_rel(_ref_id(cargs[5]) if len(cargs) > 5 else None)
            geom = extruded_solid(_ref_id(cargs[6]) if len(cargs) > 6 else None)

            if ctype == "IFCSLAB" and geom and geom[0] == "POLY" and len(geom[1]["points"]) >= 3:
                nm = uniq(raw_nm, "slab", k)
                pts_s = ", ".join(f"({round(loc[0] + px)}mm, {round(loc[1] + py)}mm)" for px, py in geom[1]["points"])
                holes_part = ""
                if geom[1]["holes"]:
                    h_strs = [
                        "[" + ", ".join(f"({round(loc[0] + hx)}mm, {round(loc[1] + hy)}mm)" for hx, hy in h) + "]"
                        for h in geom[1]["holes"]
                    ]
                    holes_part = f" holes: [{', '.join(h_strs)}];"
                lines.append(f"    slab {nm} {{ boundary: [{pts_s}]; thickness: {max(50, round(geom[2]))}mm;{holes_part} }}")

            elif ctype == "IFCCOLUMN" and geom and geom[0] == "RECT":
                nm = uniq(raw_nm, "col", k)
                w, d = geom[1]["xdim"], geom[1]["ydim"]
                ox = loc[0] - w * 0.5
                oy = loc[1] - d * 0.5
                lines.append(
                    f"    column {nm} {{ origin: ({round(ox)}mm, {round(oy)}mm); size: ({round(w)}mm, {round(d)}mm); height: {max(100, round(geom[2]))}mm; }}"
                )

            elif ctype == "IFCFOOTING" and geom and geom[0] == "RECT":
                nm = uniq(raw_nm, "ftn", k)
                w, d = geom[1]["xdim"], geom[1]["ydim"]
                ox = loc[0] - w * 0.5
                oy = loc[1] - d * 0.5
                lines.append(
                    f"    footing {nm} {{ origin: ({round(ox)}mm, {round(oy)}mm); size: ({round(w)}mm, {round(d)}mm); depth: {max(100, round(geom[2]))}mm; }}"
                )

            elif ctype == "IFCBEAM" and geom and geom[0] == "RECT":
                nm = uniq(raw_nm, "beam", k)
                blen, bwid = geom[1]["xdim"], geom[1]["ydim"]
                ex = loc[0] + ux * blen
                ey = loc[1] + uy * blen
                lines.append(
                    f"    beam {nm} {{ start: ({round(loc[0])}mm, {round(loc[1])}mm); end: ({round(ex)}mm, {round(ey)}mm); "
                    f"width: {max(50, round(bwid))}mm; depth: {max(100, round(geom[2]))}mm; elevation: {round(loc[2])}mm; }}"
                )

            elif ctype in ("IFCWALL", "IFCWALLSTANDARDCASE") and geom and geom[0] == "RECT":
                nm = uniq(raw_nm, "wall", k)
                wlen = geom[1]["xdim"]
                wthk = max(50.0, geom[1]["ydim"])
                whgt = max(200.0, geom[2])
                y_off = geom[1]["cy"]
                if abs(y_off - wthk * 0.5) < 2.0:
                    align_str = " alignment: left;"
                elif abs(y_off + wthk * 0.5) < 2.0:
                    align_str = " alignment: right;"
                else:
                    align_str = ""
                ex = loc[0] + ux * wlen
                ey = loc[1] + uy * wlen

                op_lines: list[str] = []
                for op_idx, oid in enumerate(voids_by_host.get(cid, []), start=1):
                    if oid not in ents:
                        continue
                    _, oargs = ents[oid]
                    _, oloc, _ = local_placement_rel(_ref_id(oargs[5]) if len(oargs) > 5 else None)
                    ogeom = extruded_solid(_ref_id(oargs[6]) if len(oargs) > 6 else None)
                    fid = fill_by_opening.get(oid)
                    if fid and fid in ents:
                        ftype, fargs = ents[fid]
                        onm = _safe_ident(_unquote(fargs[2], f"op_{op_idx}"), "op", op_idx)
                        ow = float(fargs[9]) * unit_scale_mm if len(fargs) > 9 and fargs[9] != "$" else (ogeom[1]["xdim"] if ogeom else 900.0)
                        oh = float(fargs[8]) * unit_scale_mm if len(fargs) > 8 and fargs[8] != "$" else (ogeom[2] if ogeom else 2100.0)
                        off = max(0.0, min(wlen - ow, oloc[0] - ow * 0.5))
                        sill = max(0.0, oloc[2])
                        if ftype == "IFCDOOR":
                            op_lines.append(f"      door {onm} {{ offset: {round(off)}mm; width: {round(ow)}mm; height: {round(min(whgt, oh))}mm; }}")
                        elif ftype == "IFCWINDOW":
                            op_lines.append(
                                f"      window {onm} {{ offset: {round(off)}mm; width: {round(ow)}mm; height: {round(min(whgt - sill, oh))}mm; sill: {round(sill)}mm; }}"
                            )
                if op_lines:
                    lines.append(f"    wall {nm} {{")
                    lines.append(
                        f"      start: ({round(loc[0])}mm, {round(loc[1])}mm); end: ({round(ex)}mm, {round(ey)}mm); "
                        f"thickness: {round(wthk)}mm; height: {round(whgt)}mm;{align_str}"
                    )
                    lines.extend(op_lines)
                    lines.append("    }")
                else:
                    lines.append(
                        f"    wall {nm} {{ start: ({round(loc[0])}mm, {round(loc[1])}mm); end: ({round(ex)}mm, {round(ey)}mm); "
                        f"thickness: {round(wthk)}mm; height: {round(whgt)}mm;{align_str} }}"
                    )

        lines.append("  }")

    lines.append("}\n")
    return "\n".join(lines)


def import_ifc_file(ifc_path: Path, project_name: str | None = None) -> str:
    return import_ifc_to_arch(ifc_path.read_text(encoding="utf-8", errors="replace"), project_name or ifc_path.stem)


ifc_to_arch = import_ifc_to_arch
