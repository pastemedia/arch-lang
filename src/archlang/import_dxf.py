"""Minimal pure-Python ASCII DXF importer to generate starter `.arch` files.

Reads `LINE`, `LWPOLYLINE`, and `TEXT` entities from ASCII DXF group-code pairs
and emits a valid, formatted ArchLang v0.3 skeleton with walls and level metadata.
Coordinates are scaled to mm using the HEADER `$INSUNITS` variable (in/ft/mm/cm/dm/m;
missing or unitless is treated as mm). Binary DXF, blocks/INSERTs, arcs and layers-to-
entity mapping are not supported.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

# DXF $INSUNITS code -> millimetres per drawing unit (0 = unitless, treated as mm).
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


def parse_dxf_entities(dxf_text: str) -> list[dict[str, Any]]:
    """Parse LINE and LWPOLYLINE records from an ASCII DXF string."""
    raw_lines = [ln.rstrip("\r\n") for ln in dxf_text.splitlines()]
    pairs: list[tuple[str, str]] = []
    for i in range(0, len(raw_lines) - 1, 2):
        pairs.append((raw_lines[i].strip(), raw_lines[i + 1].strip()))

    entities: list[dict[str, Any]] = []
    in_entities = False
    cur: dict[str, Any] | None = None

    def flush() -> None:
        nonlocal cur
        if cur is not None:
            entities.append(cur)
            cur = None

    for code, val in pairs:
        if code == "0" and val == "SECTION":
            continue
        if code == "2" and val == "ENTITIES":
            in_entities = True
            continue
        if code == "0" and val == "ENDSEC" and in_entities:
            flush()
            break
        if not in_entities:
            continue

        if code == "0":
            flush()
            if val in ("LINE", "LWPOLYLINE", "TEXT"):
                cur = {"type": val, "points": [], "text": "", "layer": "0"}
            continue
        if cur is None:
            continue
        if code == "8":
            cur["layer"] = val
        elif cur["type"] == "LINE":
            if code in ("10", "20", "11", "21"):
                cur[code] = float(val)
        elif cur["type"] == "LWPOLYLINE":
            if code == "10":
                cur["_pending_x"] = float(val)
            elif code == "20" and "_pending_x" in cur:
                cur["points"].append((cur.pop("_pending_x"), float(val)))
            elif code == "70":
                cur["closed"] = bool(int(val) & 1)
        elif cur["type"] == "TEXT":
            if code == "1":
                cur["text"] = val
            elif code in ("10", "20"):
                cur[code] = float(val)
    flush()
    return entities


def dxf_to_arch(dxf_text: str, project_name: str = "imported_dxf") -> str:
    """Convert ASCII DXF LINE/LWPOLYLINE geometry into a valid starter ArchLang model."""
    safe_name = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in project_name).strip("_") or "imported_dxf"
    if safe_name[0].isdigit():
        safe_name = f"p_{safe_name}"

    ents = parse_dxf_entities(dxf_text)
    scale = dxf_unit_scale_mm(dxf_text)
    segments: list[tuple[tuple[float, float], tuple[float, float]]] = []

    def _s(p: tuple[float, float]) -> tuple[float, float]:
        return (p[0] * scale, p[1] * scale)

    for e in ents:
        if e["type"] == "LINE" and all(k in e for k in ("10", "20", "11", "21")):
            p1 = _s((e["10"], e["20"]))
            p2 = _s((e["11"], e["21"]))
            if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) >= 50.0:
                segments.append((p1, p2))
        elif e["type"] == "LWPOLYLINE" and len(e["points"]) >= 2:
            pts = [_s(p) for p in e["points"]]
            for i in range(len(pts) - 1):
                if math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) >= 50.0:
                    segments.append((pts[i], pts[i + 1]))
            if e.get("closed") and len(pts) >= 3:
                if math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) >= 50.0:
                    segments.append((pts[-1], pts[0]))

    wall_blocks: list[str] = []
    for idx, ((x1, y1), (x2, y2)) in enumerate(segments, start=1):
        wall_blocks.append(
            f"    wall W{idx:02d} {{\n"
            f"      start: ({round(x1)}mm, {round(y1)}mm);\n"
            f"      end: ({round(x2)}mm, {round(y2)}mm);\n"
            f"      thickness: 230mm;\n"
            f"      height: 3000mm;\n"
            f'      material: "brick_wall";\n'
            f"    }}"
        )

    walls_str = "\n".join(wall_blocks) if wall_blocks else "    // No LINE/LWPOLYLINE segments >= 50mm found."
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
