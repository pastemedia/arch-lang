"""Differential conformance tests verifying Python compiler and native Rust `arch-rs` agree."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from archlang.diagnostics import DiagnosticBag
from archlang.geom2d import build_geometry
from archlang.parser import parse_source
from archlang.sema import SemanticAnalyzer

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"


def _find_arch_rs() -> Path | None:
    for cand in (
        ROOT / "rust" / "target" / "release" / "arch-rs",
        ROOT / "rust" / "target" / "release" / "arch-rs.exe",
        ROOT / "rust" / "target" / "debug" / "arch-rs",
        ROOT / "rust" / "target" / "debug" / "arch-rs.exe",
    ):
        if cand.is_file():
            return cand
    found = shutil.which("arch-rs")
    return Path(found) if found else None


def _py_ok(src: str, filename: str) -> bool:
    diags = DiagnosticBag()
    doc = parse_source(src, filename, diags)
    model = SemanticAnalyzer(doc, diags).analyze()
    build_geometry(model, diags)
    return not diags.has_errors()


class TestDifferentialPythonVsRust(unittest.TestCase):
    def setUp(self) -> None:
        self.arch_rs = _find_arch_rs()
        if self.arch_rs is None:
            self.skipTest("arch-rs binary not built in this environment")

    def _run_rs(self, path: Path) -> subprocess.CompletedProcess[str]:
        assert self.arch_rs is not None
        return subprocess.run(
            [str(self.arch_rs), "check", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_valid_examples_agree(self) -> None:
        for ex in ("minimal_wall.arch", "imphal_residence.arch", "two_storey_villa.arch", "compact_home_v02.arch"):
            path = EXAMPLES / ex
            py_valid = _py_ok(path.read_text(encoding="utf-8"), ex)
            rs_proc = self._run_rs(path)
            self.assertEqual(
                py_valid,
                rs_proc.returncode == 0,
                f"Disagreement on {ex}: py={py_valid}, rs_rc={rs_proc.returncode}, rs_err={rs_proc.stderr}",
            )

    def test_invalid_fixtures_agree(self) -> None:
        cases = {
            "bare_length.arch": "@version 0.3;\nproject p { units: mm; level g { elevation: 0; height: 3000mm; } }\n",
            "bowtie_poly.arch": "@version 0.3;\nproject p { units: mm; level g { elevation: 0mm; height: 3000mm; room r { polygon: [(0m,0m),(4m,4m),(4m,0m),(0m,4m)]; } } }\n",
            "door_exceeds_wall.arch": "@version 0.3;\nproject p { units: mm; level g { elevation: 0mm; height: 3000mm; wall W1 { start: (0mm,0mm); end: (3000mm,0mm); thickness: 200mm; height: 3000mm; door D1 { offset: 1000mm; width: 2500mm; height: 2100mm; } } } }\n",
            "unsupported_version.arch": "@version 9.9;\nproject p { units: mm; }\n",
            "dup_entity.arch": "@version 0.3;\nproject p { units: mm; level g { elevation: 0mm; height: 3000mm; } level g { elevation: 3m; height: 3m; } }\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, src in cases.items():
                p = Path(tmp) / name
                p.write_text(src, encoding="utf-8")
                py_valid = _py_ok(src, name)
                rs_proc = self._run_rs(p)
                self.assertFalse(py_valid, f"Python unexpectedly accepted {name}")
                self.assertNotEqual(rs_proc.returncode, 0, f"arch-rs unexpectedly accepted {name}")


if __name__ == "__main__":
    unittest.main()
