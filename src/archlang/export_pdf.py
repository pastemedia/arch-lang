"""Pure-Python vector PDF 1.4 exporter preserving exact physical scale (Spec §5.4).

Emits zero-dependency vector PDF drawings (lines, rectangles, text, stroke weights)
with a physical 100 mm calibration bar so printed plans can be verified with a ruler.
1 PDF point = 1/72 inch = 25.4 / 72 mm.
"""

from __future__ import annotations

from .geom2d import LevelGeom, ProjectGeom

MM_TO_PT = 72.0 / 25.4


def _pdf_escape(text: str) -> str:
    # Transliterate symbols absent from PDF Type1 Helvetica latin-1 encoding
    normalized = (
        text.replace("₹", "Rs.")
        .replace("²", "2")
        .replace("³", "3")
        .replace("—", "-")
        .replace("–", "-")
        .replace("×", "x")
        .replace("°", " deg")
    )
    return (
        normalized.replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
    )


def _assemble_pdf(page_w_pt: float, page_h_pt: float, content_ops: list[str]) -> bytes:
    """Assemble a valid single-page PDF 1.4 document with Helvetica Type1 font."""
    stream_data = ("\n".join(content_ops) + "\n").encode("latin-1", errors="replace")
    objs: list[bytes] = []

    objs.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objs.append(b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n")
    objs.append(
        (
            f"3 0 obj\n<< /Type /Page /Parent 2 0 R "
            f"/MediaBox [0 0 {page_w_pt:.2f} {page_h_pt:.2f}] "
            f"/Resources << /Font << /F1 4 0 R >> >> "
            f"/Contents 5 0 R >>\nendobj\n"
        ).encode("ascii")
    )
    objs.append(
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n"
    )
    objs.append(
        f"5 0 obj\n<< /Length {len(stream_data)} >>\nstream\n".encode("ascii")
        + stream_data
        + b"endstream\nendobj\n"
    )

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    out.extend(
        (
            f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(out)


def export_level_pdf(
    pgeom: ProjectGeom,
    lvl: LevelGeom,
    scale_denom: float = 100.0,
) -> bytes:
    """Export a floor plan level to an exact-scale vector PDF with 100 mm calibration bar."""
    minx, miny, maxx, maxy = lvl.bounds_mm
    margin_mm = 20.0
    title_block_mm = 22.0
    model_to_paper = 1.0 / scale_denom

    draw_w_mm = max(120.0, (maxx - minx) * model_to_paper)
    draw_h_mm = max(60.0, (maxy - miny) * model_to_paper)
    page_w_mm = draw_w_mm + 2 * margin_mm
    page_h_mm = draw_h_mm + 2 * margin_mm + title_block_mm

    page_w_pt = page_w_mm * MM_TO_PT
    page_h_pt = page_h_mm * MM_TO_PT

    def to_pt(x_mm: float, y_mm: float) -> tuple[float, float]:
        px_mm = margin_mm + (x_mm - minx) * model_to_paper
        py_mm = margin_mm + title_block_mm + (y_mm - miny) * model_to_paper
        return px_mm * MM_TO_PT, py_mm * MM_TO_PT

    ops: list[str] = [
        "q",
        "1 1 1 rg",
        f"0 0 {page_w_pt:.2f} {page_h_pt:.2f} re f",
        # Outer sheet border
        "0.2 0.2 0.2 RG",
        "0.75 w",
        f"{5 * MM_TO_PT:.2f} {5 * MM_TO_PT:.2f} "
        f"{(page_w_mm - 10) * MM_TO_PT:.2f} {(page_h_mm - 10) * MM_TO_PT:.2f} re S",
    ]

    # Rooms (light fill + label + area)
    for r in lvl.rooms:
        coords = list(r.polygon.exterior.coords)
        if len(coords) >= 3:
            ops.append("0.94 0.96 0.98 rg 0.6 0.65 0.7 RG 0.3 w")
            x0, y0 = to_pt(*coords[0])
            ops.append(f"{x0:.2f} {y0:.2f} m")
            for pt in coords[1:]:
                px, py = to_pt(*pt)
                ops.append(f"{px:.2f} {py:.2f} l")
            ops.append("h B")
            cx, cy = to_pt(*r.centroid_mm)
            ops.append("0.1 0.1 0.15 rg")
            ops.append(
                f"BT /F1 8 Tf {cx - 20:.2f} {cy + 2:.2f} Td ({_pdf_escape(r.label)}) Tj ET"
            )
            ops.append(
                f"BT /F1 7 Tf {cx - 16:.2f} {cy - 8:.2f} Td ({r.area_m2:.2f} m2) Tj ET"
            )

    # Walls (dark cut fill)
    ops.append("0.15 0.18 0.22 rg 0.05 0.05 0.05 RG 0.5 w")
    for w in lvl.walls:
        coords = list(w.footprint.exterior.coords)
        if len(coords) >= 3:
            x0, y0 = to_pt(*coords[0])
            ops.append(f"{x0:.2f} {y0:.2f} m")
            for pt in coords[1:]:
                px, py = to_pt(*pt)
                ops.append(f"{px:.2f} {py:.2f} l")
            ops.append("h B")

        # Openings (white cutout with colored jamb line)
        for o in w.openings:
            ocoords = list(o.footprint.exterior.coords)
            if len(ocoords) >= 3:
                color = "0.1 0.45 0.8 RG" if o.kind == "window" else "0.75 0.35 0.1 RG"
                ops.append(f"1 1 1 rg {color} 0.7 w")
                ox0, oy0 = to_pt(*ocoords[0])
                ops.append(f"{ox0:.2f} {oy0:.2f} m")
                for pt in ocoords[1:]:
                    px, py = to_pt(*pt)
                    ops.append(f"{px:.2f} {py:.2f} l")
                ops.append("h B")
        ops.append("0.15 0.18 0.22 rg 0.05 0.05 0.05 RG 0.5 w")

    # Furniture boxes
    ops.append("0.92 0.88 0.82 rg 0.45 0.38 0.28 RG 0.4 w")
    for f in lvl.furniture:
        coords = list(f.polygon.exterior.coords)
        if len(coords) >= 3:
            fx0, fy0 = to_pt(*coords[0])
            ops.append(f"{fx0:.2f} {fy0:.2f} m")
            for pt in coords[1:]:
                px, py = to_pt(*pt)
                ops.append(f"{px:.2f} {py:.2f} l")
            ops.append("h B")

    # Title block & 100 mm physical calibration bar (Spec §5.4)
    tb_y = 9 * MM_TO_PT
    bar_x = margin_mm * MM_TO_PT
    bar_w_pt = 100.0 * MM_TO_PT  # Exact 100 mm on paper regardless of drawing scale
    ops.append("0.1 0.1 0.1 rg 0.1 0.1 0.1 RG 1.0 w")
    ops.append(
        f"BT /F1 11 Tf {bar_x:.2f} {tb_y + 22:.2f} Td "
        f"({_pdf_escape(pgeom.project_label)} - {_pdf_escape(lvl.label)} (Scale 1:{int(scale_denom)})) Tj ET"
    )
    ops.append(f"{bar_x:.2f} {tb_y + 6:.2f} {bar_w_pt:.2f} 4 re S")
    ops.append(f"{bar_x:.2f} {tb_y + 6:.2f} {bar_w_pt / 2.0:.2f} 4 re f")
    ops.append(
        f"BT /F1 7 Tf {bar_x:.2f} {tb_y - 3:.2f} Td "
        f"(100 mm calibration bar - verify print scale at 100%) Tj ET"
    )
    ops.append("Q")

    return _assemble_pdf(page_w_pt, page_h_pt, ops)
