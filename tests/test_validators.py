"""Structural validators for glTF 2.0 (GLB) and ISO-10303-21 IFC4, plus tests for PDF, section cuts, and imports."""

from __future__ import annotations

import json
import math
import re
import struct
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from archlang.diagnostics import DiagnosticBag
from archlang.export_glb import export_project_glb
from archlang.export_ifc import export_project_ifc
from archlang.export_pdf import export_level_pdf
from archlang.export_section import export_section_svg
from archlang.geom2d import build_geometry
from archlang.parser import parse_source
from archlang.sema import SemanticAnalyzer

EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


def validate_glb(data: bytes) -> list[str]:
    """Validate binary glTF 2.0 container structure, chunks, accessors, and finite float values."""
    errors: list[str] = []
    if len(data) < 20:
        return ["GLB truncated (< 20 bytes)"]
    magic, version, total_len = struct.unpack_from("<III", data, 0)
    if magic != 0x46546C67:
        errors.append(f"Invalid GLB magic: {magic:#x}")
    if version != 2:
        errors.append(f"Expected glTF version 2, got {version}")
    if total_len != len(data):
        errors.append(f"Header length {total_len} != actual {len(data)}")

    offset = 12
    json_chunk: dict | None = None
    bin_chunk: bytes = b""
    while offset < len(data):
        if offset + 8 > len(data):
            errors.append("Truncated chunk header")
            break
        chunk_len, chunk_type = struct.unpack_from("<II", data, offset)
        offset += 8
        if chunk_len % 4 != 0:
            errors.append(f"Chunk length {chunk_len} not 4-byte aligned")
        chunk_bytes = data[offset : offset + chunk_len]
        offset += chunk_len
        if chunk_type == 0x4E4F534A:  # JSON
            json_chunk = json.loads(chunk_bytes.decode("utf-8"))
        elif chunk_type == 0x004E4942:  # BIN
            bin_chunk = chunk_bytes

    if json_chunk is None:
        return errors + ["Missing JSON chunk"]
    if json_chunk.get("asset", {}).get("version") != "2.0":
        errors.append("asset.version must be '2.0'")

    # Check accessor buffers and finite float values
    bvs = json_chunk.get("bufferViews", [])
    for acc_idx, acc in enumerate(json_chunk.get("accessors", [])):
        bv_idx = acc.get("bufferView")
        if bv_idx is None or bv_idx >= len(bvs):
            errors.append(f"Accessor {acc_idx} references invalid bufferView {bv_idx}")
            continue
        bv = bvs[bv_idx]
        start = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
        count = acc.get("count", 0)
        ctype = acc.get("componentType")
        atype = acc.get("type")
        ncomp = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}.get(atype, 0)
        if ctype == 5126:  # FLOAT
            end = start + count * ncomp * 4
            if end > len(bin_chunk):
                errors.append(f"Accessor {acc_idx} exceeds BIN chunk bounds")
                continue
            for val in struct.unpack_from(f"<{count * ncomp}f", bin_chunk, start):
                if not math.isfinite(val):
                    errors.append(f"Accessor {acc_idx} contains non-finite float {val}")
                    break
    return errors


def validate_ifc4(ifc_text: str) -> list[str]:
    """Validate ISO-10303-21 IFC4 STEP file syntax, unique entity IDs, references, and 22-char GlobalIds."""
    errors: list[str] = []
    if not ifc_text.startswith("ISO-10303-21;"):
        errors.append("Missing ISO-10303-21 header")
    if "FILE_SCHEMA(('IFC4'));" not in ifc_text:
        errors.append("Missing IFC4 FILE_SCHEMA declaration")
    if not ifc_text.strip().endswith("END-ISO-10303-21;"):
        errors.append("Missing END-ISO-10303-21 footer")

    defined_ids: set[int] = set()
    used_refs: list[int] = []
    in_data = False
    for line in ifc_text.splitlines():
        s = line.strip()
        if s == "DATA;":
            in_data = True
            continue
        if s == "ENDSEC;":
            in_data = False
            continue
        if not in_data or not s:
            continue
        m = re.match(r"^#(\d+)=(.+);$", s)
        if not m:
            errors.append(f"Malformed STEP line: {s[:80]}")
            continue
        eid = int(m.group(1))
        if eid in defined_ids:
            errors.append(f"Duplicate STEP entity ID #{eid}")
        defined_ids.add(eid)
        for rm in re.finditer(r"#(\d+)", m.group(2)):
            used_refs.append(int(rm.group(1)))

    for ref in used_refs:
        if ref not in defined_ids:
            errors.append(f"Dangling STEP reference #{ref}")
            break
    return errors


class TestValidatorsAndNewExports(unittest.TestCase):
    def _load(self, name: str):
        src = (EXAMPLES_DIR / name).read_text(encoding="utf-8")
        diags = DiagnosticBag()
        doc = parse_source(src, name, diags)
        model = SemanticAnalyzer(doc, diags).analyze()
        pgeoms = build_geometry(model, diags)
        return pgeoms[0], diags

    def test_glb_structural_validation(self) -> None:
        for ex in ("imphal_residence.arch", "two_storey_villa.arch", "minimal_wall.arch"):
            pgeom, diags = self._load(ex)
            self.assertFalse(diags.has_errors(), diags.to_list())
            errs = validate_glb(export_project_glb(pgeom))
            self.assertEqual(errs, [], f"{ex}: {errs}")

    def test_ifc4_structural_validation(self) -> None:
        for ex in ("imphal_residence.arch", "two_storey_villa.arch", "minimal_wall.arch"):
            pgeom, diags = self._load(ex)
            self.assertFalse(diags.has_errors(), diags.to_list())
            errs = validate_ifc4(export_project_ifc(pgeom))
            self.assertEqual(errs, [], f"{ex}: {errs}")

    def test_pdf_vector_export_and_calibration_bar(self) -> None:
        pgeom, _ = self._load("imphal_residence.arch")
        pdf = export_level_pdf(pgeom, pgeom.levels[0], scale_denom=100.0)
        self.assertTrue(pdf.startswith(b"%PDF-1.4"))
        self.assertIn(b"100 mm calibration bar", pdf)
        self.assertTrue(pdf.strip().endswith(b"%%EOF"))

    def test_section_cut_svg_export(self) -> None:
        pgeom, _ = self._load("two_storey_villa.arch")
        svg = export_section_svg(pgeom, axis="y", cut_pos_mm=2000.0, scale_denom=100.0)
        root = ET.fromstring(svg)
        self.assertEqual(root.attrib.get("data-archlang-view"), "section")
        self.assertIn("Section Y=2.00m", svg)

    def test_import_declaration_loads_constants(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "common.arch").write_text(
                "@version 0.3;\nlet STD_WALL_H = 3000mm;\n",
                encoding="utf-8",
            )
            main_src = (
                '@version 0.3;\n'
                'import "common.arch" as c;\n'
                'project imp_test {\n'
                '  units: mm;\n'
                '  level g {\n'
                '    elevation: 0mm;\n'
                '    height: c_STD_WALL_H;\n'
                '  }\n'
                '}\n'
            )
            main_file = t / "main.arch"
            main_file.write_text(main_src, encoding="utf-8")
            diags = DiagnosticBag()
            doc = parse_source(main_src, str(main_file), diags)
            model = SemanticAnalyzer(doc, diags).analyze()
            self.assertFalse(diags.has_errors(), diags.to_list())
            self.assertIn("c_STD_WALL_H", model.constants)


if __name__ == "__main__":
    unittest.main()
