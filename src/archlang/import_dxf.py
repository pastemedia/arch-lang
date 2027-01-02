"""Pure-Python ASCII DXF importer with BLOCK/INSERT, ARC/CIRCLE, TEXT/MTEXT, and AIA layer mapping.

Supports:
  - HEADER `$INSUNITS` scaling (`in`, `ft`, `mm`, `cm`, `dm`, `m`)
  - `BLOCKS` section definitions + `INSERT` block expansion (translation, X/Y scale, rotation)
  - `LINE`, `LWPOLYLINE`, `ARC`, `CIRCLE`, `TEXT`, and `MTEXT` entities
  - AIA CAD layer conventions:
      * `S-COL*` / `*COLUMN*` closed rectangles -> `column`
      * `S-BEAM*` / `*BEAM*` segments -> `beam`
      * `A-ROOM*` / `A-AREA*` closed polylines (+ interior `TEXT`/`MTEXT` label) -> `room`
      * `A-DOOR*` / `*DOOR*` lines, arcs, or `INSERT` blocks -> `door` hosted on nearest `wall`
      * `A-GLAZ*` / `A-WIND*` / `*WINDOW*` lines or `INSERT` blocks -> `window` hosted on nearest `wall`
      * All other segments (`A-WALL*`, `WALLS`, `0`, etc.) -> `wall`
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from shapely.geometry import Point, Polygon

INSUNITS_TO_MM: dict[int, float] = {
    0: 1.0,
    1: 25.4,      # inches
    2: 304.8,     # feet
    4: 1.0,       # millimetres
    5: 10.0,      # centimetres
    6: 1000.0,    # metres
    14: 100.0,    # decimetres
}


def dxf_unit_scale_mm(dxf_text: str) -> float:
    """Return the mm-per-unit scale from the HEADER `$INSUNITS` variable (default 1.0)."""
    lines = [ln.strip() for ln in dxf_text.splitlines()]
    for i in range(len(lines) - 3):
        if lines[i] == "9" and lines[i + 1] == "$INSUNITS" and lines[i + 2] == "70":
            try:
                return INSUNITS_TO_MM.get(int(lines[i + 3]), 1.0)
            except ValueError:
                return 1.0
    return 1.0


def _to_pairs(dxf_text: str) -> list[tuple[str, str]]:
    raw_lines = [ln.rstrip("\r\n") for ln in dxf_text.splitlines()]
    return [(raw_lines[i].strip(), raw_lines[i + 1].strip()) for i in range(0, len(raw_lines) - 1, 2)]


def _parse_entity_record(etype: str, props: list[tuple[str, str]]) -> dict[str, Any]:
    rec: dict[str, Any] = {"type": etype, "points": [], "text": "", "layer": "0"}
    pending_x: float | None = None
    for code, val in props:
        if code == "8":
            rec["layer"] = val
        elif etype == "LINE" and code in ("10", "20", "11", "21"):
            rec[code] = float(val)
        elif etype == "LWPOLYLINE":
            if code == "10":
                pending_x = float(val)
            elif code == "20" and pending_x is not None:
                rec["points"].append((pending_x, float(val)))
                pending_x = None
            elif code == "70":
                rec["closed"] = bool(int(val) & 1)
        elif etype in ("TEXT", "MTEXT"):
            if code == "1":
                rec["text"] += val
            elif code == "3":
                rec["text"] += val
            elif code in ("10", "20"):
                rec[code] = float(val)
        elif etype in ("ARC", "CIRCLE"):
            if code in ("10", "20", "40", "50", "51"):
                rec[code] = float(val)
        elif etype == "INSERT":
            if code == "2":
                rec["block"] = val
            elif code in ("10", "20", "41", "42", "50"):
                rec[code] = float(val)
    return rec


def _transform_pt(
    pt: tuple[float, float],
    ins_xy: tuple[float, float],
    sx: float,
    sy: float,
    rot_deg: float,
) -> tuple[float, float]:
    x = pt[0] * sx
    y = pt[1] * sy
    rad = math.radians(rot_deg)
    c, s = math.cos(rad), math.sin(rad)
    return (ins_xy[0] + x * c - y * s, ins_xy[1] + x * s + y * c)


def _expand_insert(
    ins: dict[str, Any],
    blocks: dict[str, list[dict[str, Any]]],
    depth: int = 0,
) -> list[dict[str, Any]]:
    if depth > 8:
        return []
    bname = ins.get("block", "")
    bents = blocks.get(bname, [])
    ix, iy = float(ins.get("10", 0.0)), float(ins.get("20", 0.0))
    sx, sy = float(ins.get("41", 1.0)), float(ins.get("42", 1.0))
    rot = float(ins.get("50", 0.0))
    ins_layer = ins.get("layer", "0")
    out: list[dict[str, Any]] = []

    for be in bents:
        layer = ins_layer if be.get("layer", "0") == "0" else be.get("layer", ins_layer)
        bt = be["type"]
        if bt == "INSERT":
            sub_ins = dict(be)
            p = _transform_pt((float(be.get("10", 0.0)), float(be.get("20", 0.0))), (ix, iy), sx, sy, rot)
            sub_ins["10"], sub_ins["20"] = p[0], p[1]
            sub_ins["41"] = sx * float(be.get("41", 1.0))
            sub_ins["42"] = sy * float(be.get("42", 1.0))
            sub_ins["50"] = rot + float(be.get("50", 0.0))
            sub_ins["layer"] = layer
            out.extend(_expand_insert(sub_ins, blocks, depth + 1))
        elif bt == "LINE" and all(k in be for k in ("10", "20", "11", "21")):
            p1 = _transform_pt((be["10"], be["20"]), (ix, iy), sx, sy, rot)
            p2 = _transform_pt((be["11"], be["21"]), (ix, iy), sx, sy, rot)
            out.append({"type": "LINE", "layer": layer, "10": p1[0], "20": p1[1], "11": p2[0], "21": p2[1], "points": [], "text": ""})
        elif bt == "LWPOLYLINE" and be.get("points"):
            tpts = [_transform_pt(pt, (ix, iy), sx, sy, rot) for pt in be["points"]]
            out.append({"type": "LWPOLYLINE", "layer": layer, "points": tpts, "closed": be.get("closed", False), "text": ""})
        elif bt in ("ARC", "CIRCLE") and all(k in be for k in ("10", "20", "40")):
            cp = _transform_pt((be["10"], be["20"]), (ix, iy), sx, sy, rot)
            r = be["40"] * (abs(sx) + abs(sy)) * 0.5
            ne: dict[str, Any] = {"type": bt, "layer": layer, "10": cp[0], "20": cp[1], "40": r, "points": [], "text": ""}
            if bt == "ARC":
                ne["50"] = float(be.get("50", 0.0)) + rot
                ne["51"] = float(be.get("51", 360.0)) + rot
            out.append(ne)
        elif bt in ("TEXT", "MTEXT"):
            tp = _transform_pt((float(be.get("10", 0.0)), float(be.get("20", 0.0))), (ix, iy), sx, sy, rot)
            out.append({"type": "TEXT", "layer": layer, "10": tp[0], "20": tp[1], "text": be.get("text", ""), "points": []})
    return out


def parse_dxf_document(dxf_text: str) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Parse BLOCKS and ENTITIES sections from an ASCII DXF string, expanding INSERT references."""
    pairs = _to_pairs(dxf_text)
    supported = {"LINE", "LWPOLYLINE", "TEXT", "MTEXT", "ARC", "CIRCLE", "INSERT"}
    blocks: dict[str, list[dict[str, Any]]] = {}
    raw_entities: list[dict[str, Any]] = []

    section: str | None = None
    in_block_name: str | None = None
    reading_block_header = False
    cur_type: str | None = None
    cur_props: list[tuple[str, str]] = []

    def flush_entity(target_list: list[dict[str, Any]]) -> None:
        nonlocal cur_type, cur_props
        if cur_type is not None:
            target_list.append(_parse_entity_record(cur_type, cur_props))
            cur_type = None
            cur_props = []

    i = 0
    while i < len(pairs):
        code, val = pairs[i]
        if code == "0" and val == "SECTION":
            if i + 1 < len(pairs) and pairs[i + 1][0] == "2":
                section = pairs[i + 1][1]
                i += 2
                continue
        if code == "0" and val == "ENDSEC":
            if section == "ENTITIES":
                flush_entity(raw_entities)
            elif section == "BLOCKS" and in_block_name is not None:
                flush_entity(blocks.setdefault(in_block_name, []))
            section = None
            in_block_name = None
            reading_block_header = False
            i += 1
            continue

        if section == "BLOCKS":
            if code == "0" and val == "BLOCK":
                if in_block_name is not None:
                    flush_entity(blocks.setdefault(in_block_name, []))
                in_block_name = ""
                reading_block_header = True
            elif code == "0" and val == "ENDBLK":
                if in_block_name is not None:
                    flush_entity(blocks.setdefault(in_block_name, []))
                in_block_name = None
                reading_block_header = False
            elif reading_block_header:
                if code == "2" and not in_block_name:
                    in_block_name = val
                    blocks.setdefault(in_block_name, [])
                elif code == "0":
                    reading_block_header = False
                    if val in supported:
                        cur_type = val
                        cur_props = []
            elif in_block_name is not None:
                if code == "0":
                    flush_entity(blocks[in_block_name])
                    if val in supported:
                        cur_type = val
                        cur_props = []
                elif cur_type is not None:
                    cur_props.append((code, val))

        elif section == "ENTITIES":
            if code == "0":
                flush_entity(raw_entities)
                if val in supported:
                    cur_type = val
                    cur_props = []
            elif cur_type is not None:
                cur_props.append((code, val))
        i += 1

    if section == "ENTITIES":
        flush_entity(raw_entities)

    expanded: list[dict[str, Any]] = []
    for e in raw_entities:
        if e["type"] == "INSERT":
            # Preserve block metadata tag for door/window block recognition, plus expand geometry
            bname_up = e.get("block", "").upper()
            lyr_up = e.get("layer", "0").upper()
            if any(k in bname_up or k in lyr_up for k in ("DOOR", "A-DOOR", "WIND", "GLAZ", "A-GLAZ")):
                expanded.append(e)
            else:
                sub = _expand_insert(e, blocks)
                expanded.extend(sub if sub else [e])
        else:
            expanded.append(e)
    return expanded, blocks


def parse_dxf_entities(dxf_text: str) -> list[dict[str, Any]]:
    """Parse and expand entities from an ASCII DXF string."""
    ents, _ = parse_dxf_document(dxf_text)
    return ents


def _classify_layer(layer: str) -> str:
    up = layer.upper()
    if any(k in up for k in ("S-COL", "COLUMN", "A-COL")):
        return "column"
    if any(k in up for k in ("S-BEAM", "BEAM")):
        return "beam"
    if any(k in up for k in ("A-DOOR", "DOOR")):
        return "door"
    if any(k in up for k in ("A-GLAZ", "A-WIND", "WINDOW", "GLAZ")):
        return "window"
    if any(k in up for k in ("A-ROOM", "A-AREA", "ROOM", "SPACE")):
        return "room"
    return "wall"


def _infer_room_use(label: str) -> str:
    low = label.lower()
    for token, use in (
        ("bed", "bedroom"),
        ("master", "bedroom"),
        ("kitch", "kitchen"),
        ("bath", "bathroom"),
        ("wc", "toilet"),
        ("toil", "toilet"),
        ("liv", "living"),
        ("hall", "living"),
        ("din", "dining"),
        ("corr", "corridor"),
        ("lobb", "corridor"),
        ("stud", "study"),
        ("off", "office"),
        ("balc", "balcony"),
        ("gar", "garage"),
        ("park", "garage"),
        ("stor", "storage"),
        ("util", "utility"),
    ):
        if token in low:
            return use
    return "other"


def _arc_segments(cx: float, cy: float, r: float, a0_deg: float, a1_deg: float, n_seg: int = 6) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    span = (a1_deg - a0_deg) % 360.0
    if span <= 1e-6:
        span = 360.0
    steps = max(2, min(16, int(math.ceil(span / (360.0 / (n_seg * 2))))))
    pts = [
        (
            cx + r * math.cos(math.radians(a0_deg + span * k / steps)),
            cy + r * math.sin(math.radians(a0_deg + span * k / steps)),
        )
        for k in range(steps + 1)
    ]
    return [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]


def dxf_to_arch(dxf_text: str, project_name: str = "imported_dxf") -> str:
    """Convert ASCII DXF geometry (with AIA layers, BLOCK/INSERT, ARC, TEXT) into valid ArchLang source."""
    safe_name = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in project_name).strip("_") or "imported_dxf"
    if safe_name[0].isdigit():
        safe_name = f"p_{safe_name}"

    ents, blocks = parse_dxf_document(dxf_text)
    scale = dxf_unit_scale_mm(dxf_text)

    def _s(p: tuple[float, float]) -> tuple[float, float]:
        return (p[0] * scale, p[1] * scale)

    wall_segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    beam_segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    columns: list[tuple[float, float, float, float]] = []  # ox, oy, w, d
    room_polys: list[list[tuple[float, float]]] = []
    texts: list[tuple[float, float, str]] = []
    opening_hints: list[tuple[str, float, float, float]] = []  # kind ("door"|"window"), cx, cy, width_mm

    for e in ents:
        role = _classify_layer(e.get("layer", "0"))
        et = e["type"]

        if et in ("TEXT", "MTEXT") and e.get("text"):
            clean_t = re.sub(r"\\[A-Za-z][^;]*;", "", e["text"]).strip()
            if clean_t:
                pt = _s((float(e.get("10", 0.0)), float(e.get("20", 0.0))))
                texts.append((pt[0], pt[1], clean_t))
            continue

        if et == "INSERT":
            bname = e.get("block", "")
            bup = bname.upper()
            op_kind = "door" if ("DOOR" in bup or role == "door") else ("window" if ("WIND" in bup or "GLAZ" in bup or role == "window") else "")
            if op_kind:
                pt = _s((float(e.get("10", 0.0)), float(e.get("20", 0.0))))
                # Infer opening width from block bbox or X scale
                b_ents = blocks.get(bname, [])
                xs = [float(be[k]) for be in b_ents for k in ("10", "11") if k in be]
                xs.extend(px for be in b_ents for px, _ in be.get("points", []))
                raw_span = (max(xs) - min(xs)) if len(xs) >= 2 else 900.0 / scale
                sx_abs = abs(float(e.get("41", 1.0))) or 1.0
                w_mm = max(600.0, min(3000.0, raw_span * sx_abs * scale))
                opening_hints.append((op_kind, pt[0], pt[1], w_mm))
            continue

        if et == "ARC" and all(k in e for k in ("10", "20", "40")):
            cp = _s((e["10"], e["20"]))
            rad_mm = e["40"] * scale
            a0 = float(e.get("50", 0.0))
            a1 = float(e.get("51", 90.0))
            span = (a1 - a0) % 360.0 or 360.0
            # 75..105 deg arc of radius 600..1500 mm on door/wall layer -> door swing arc!
            if role == "door" or (70.0 <= span <= 110.0 and 600.0 <= rad_mm <= 1500.0):
                mid_a = math.radians(a0 + span * 0.5)
                hx = cp[0] + rad_mm * 0.5 * math.cos(mid_a)
                hy = cp[1] + rad_mm * 0.5 * math.sin(mid_a)
                opening_hints.append(("door", cp[0], cp[1], max(700.0, min(1500.0, rad_mm))))
            else:
                for p1, p2 in _arc_segments(cp[0], cp[1], rad_mm, a0, a1):
                    if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) >= 50.0:
                        wall_segments.append((p1, p2))
            continue

        if et == "CIRCLE" and all(k in e for k in ("10", "20", "40")):
            cp = _s((e["10"], e["20"]))
            d_mm = max(150.0, e["40"] * 2.0 * scale)
            if role == "column":
                columns.append((cp[0] - d_mm * 0.5, cp[1] - d_mm * 0.5, d_mm, d_mm))
            continue

        if et == "LINE" and all(k in e for k in ("10", "20", "11", "21")):
            p1 = _s((e["10"], e["20"]))
            p2 = _s((e["11"], e["21"]))
            slen = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
            if slen < 50.0:
                continue
            if role in ("door", "window"):
                opening_hints.append((role, (p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5, max(600.0, min(3000.0, slen))))
            elif role == "beam":
                beam_segments.append((p1, p2))
            else:
                wall_segments.append((p1, p2))

        elif et == "LWPOLYLINE" and len(e["points"]) >= 2:
            pts = [_s(p) for p in e["points"]]
            is_closed = bool(e.get("closed")) or (
                len(pts) >= 4 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 5.0
            )
            if is_closed and pts[0] == pts[-1]:
                pts = pts[:-1]

            if role == "column" and is_closed and len(pts) >= 3:
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                w_c, d_c = max(xs) - min(xs), max(ys) - min(ys)
                if w_c >= 100.0 and d_c >= 100.0:
                    columns.append((min(xs), min(ys), w_c, d_c))
                    continue

            if role == "room" and is_closed and len(pts) >= 3:
                poly = Polygon(pts)
                if poly.is_valid and poly.area >= 5e5:
                    room_polys.append(pts)
                    continue

            if role in ("door", "window"):
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                span = max(max(xs) - min(xs), max(ys) - min(ys))
                opening_hints.append((role, sum(xs) / len(xs), sum(ys) / len(ys), max(600.0, min(3000.0, span))))
                continue

            target_list = beam_segments if role == "beam" else wall_segments
            for i in range(len(pts) - 1):
                if math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) >= 50.0:
                    target_list.append((pts[i], pts[i + 1]))
            if is_closed and len(pts) >= 3:
                if math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) >= 50.0:
                    target_list.append((pts[-1], pts[0]))

    # Host door/window hints onto nearest wall segment (within 600 mm perpendicular tolerance)
    hosted_by_wall: dict[int, list[tuple[str, float, float]]] = {}
    for okind, ox, oy, owid in opening_hints:
        best_wi: int | None = None
        best_perp = 600.0
        best_off = 0.0
        for wi, ((x1, y1), (x2, y2)) in enumerate(wall_segments):
            dx, dy = x2 - x1, y2 - y1
            wlen = math.hypot(dx, dy)
            if wlen < owid + 100.0:
                continue
            ux, uy = dx / wlen, dy / wlen
            proj = (ox - x1) * ux + (oy - y1) * uy
            perp = abs(-(ox - x1) * uy + (oy - y1) * ux)
            if -200.0 <= proj <= wlen + 200.0 and perp < best_perp:
                clamped_off = max(50.0, min(wlen - owid - 50.0, proj - owid * 0.5))
                # Ensure no overlap with already hosted openings on this wall
                existing = hosted_by_wall.get(wi, [])
                if any(not (clamped_off + owid <= eo or clamped_off >= eo + ew) for _, eo, ew in existing):
                    continue
                best_perp = perp
                best_wi = wi
                best_off = clamped_off
        if best_wi is not None:
            hosted_by_wall.setdefault(best_wi, []).append((okind, best_off, owid))

    body_blocks: list[str] = []

    # Rooms (from A-ROOM/A-AREA polylines matched with interior TEXT labels)
    used_rnames: set[str] = set()
    for r_idx, rpts in enumerate(room_polys, start=1):
        poly = Polygon(rpts)
        label = f"Room {r_idx:02d}"
        for tx, ty, tstr in texts:
            if poly.buffer(150.0).contains(Point(tx, ty)):
                label = tstr
                break
        r_ident = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in label.lower()).strip("_") or f"room_{r_idx:02d}"
        if r_ident[0].isdigit():
            r_ident = f"r_{r_ident}"
        if r_ident in used_rnames:
            r_ident = f"{r_ident}_{r_idx}"
        used_rnames.add(r_ident)
        ruse = _infer_room_use(label)
        pts_txt = ", ".join(f"({round(x)}mm, {round(y)}mm)" for x, y in rpts)
        safe_lbl = label.replace('"', "'")
        body_blocks.append(
            f"    room {r_ident} {{\n"
            f'      label: "{safe_lbl}";\n'
            f"      polygon: [{pts_txt}];\n"
            f"      use: {ruse};\n"
            f"    }}"
        )

    for c_idx, (ox, oy, cw, cd) in enumerate(columns, start=1):
        body_blocks.append(
            f"    column C{c_idx:02d} {{\n"
            f"      origin: ({round(ox)}mm, {round(oy)}mm);\n"
            f"      size: ({round(cw)}mm, {round(cd)}mm);\n"
            f"      height: 3000mm;\n"
            f"    }}"
        )

    for b_idx, ((x1, y1), (x2, y2)) in enumerate(beam_segments, start=1):
        body_blocks.append(
            f"    beam B{b_idx:02d} {{\n"
            f"      start: ({round(x1)}mm, {round(y1)}mm);\n"
            f"      end: ({round(x2)}mm, {round(y2)}mm);\n"
            f"      width: 230mm;\n"
            f"      depth: 450mm;\n"
            f"    }}"
        )

    d_cnt = 0
    x_cnt = 0
    for idx, ((x1, y1), (x2, y2)) in enumerate(wall_segments, start=1):
        op_lines: list[str] = []
        for okind, o_off, o_wid in sorted(hosted_by_wall.get(idx - 1, []), key=lambda t: t[1]):
            if okind == "door":
                d_cnt += 1
                op_lines.append(
                    f"      door D{d_cnt:02d} {{ offset: {round(o_off)}mm; width: {round(o_wid)}mm; height: 2100mm; }}"
                )
            else:
                x_cnt += 1
                op_lines.append(
                    f"      window X{x_cnt:02d} {{ offset: {round(o_off)}mm; width: {round(o_wid)}mm; height: 1200mm; sill: 900mm; }}"
                )
        extra = ("\n" + "\n".join(op_lines)) if op_lines else ""
        body_blocks.append(
            f"    wall W{idx:02d} {{\n"
            f"      start: ({round(x1)}mm, {round(y1)}mm);\n"
            f"      end: ({round(x2)}mm, {round(y2)}mm);\n"
            f"      thickness: 230mm;\n"
            f"      height: 3000mm;\n"
            f'      material: "brick_wall";{extra}\n'
            f"    }}"
        )

    walls_str = "\n".join(body_blocks) if body_blocks else "    // No DXF geometry >= 50mm found."
    return (
        "@version 0.3;\n\n"
        f"project {safe_name} {{\n"
        f'  label: "Imported DXF ({safe_name})";\n'
        "  units: mm;\n\n"
        "  material brick_wall {\n"
        '    name: "Clay Brick Masonry";\n'
        "    unit_rate: 6500 INR;\n"
        "    rate_unit: m3;\n"
        "  }\n\n"
        "  level ground {\n"
        "    elevation: 0mm;\n"
        "    height: 3000mm;\n"
        f"{walls_str}\n"
        "  }\n"
        "}\n"
    )


def import_dxf_file(dxf_path: Path, project_name: str | None = None) -> str:
    text = dxf_path.read_text(encoding="utf-8", errors="replace")
    return dxf_to_arch(text, project_name or dxf_path.stem)
