"""Performance benchmark harness checking proposed §14 gates (Master Plan §14).

Measures p50/p95 timings and peak RSS on:
1. Parse + semantic check of a 1,000-element explicit building fixture (target p95 < 1000 ms)
2. Small-home (imphal_residence) plan + SVG export (target p95 < 3000 ms)
3. Single-property patch preview/validation edit (target p95 < 300 ms)
4. 8-room orthogonal CP-SAT solve (target budget 2000 ms)
5. Small-home 3D GLB export (target p95 < 10000 ms)
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path

try:
    import resource  # Unix-only
except ImportError:
    resource = None  # type: ignore[assignment]


def _get_peak_rss_mb() -> float | None:
    if resource is not None:
        raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # macOS reports bytes; Linux reports kilobytes
        return round(raw / (1024.0 * 1024.0) if sys.platform == "darwin" else raw / 1024.0, 2)
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        handle = ctypes.windll.kernel32.GetCurrentProcess()
        if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return round(counters.PeakWorkingSetSize / (1024.0 * 1024.0), 2)
    return None

from archlang.diagnostics import DiagnosticBag
from archlang.export_glb import export_project_glb
from archlang.export_svg import export_level_svg
from archlang.geom2d import build_geometry
from archlang.ir import build_ir
from archlang.parser import parse_source
from archlang.patch import preview_patch
from archlang.sema import SemanticAnalyzer
from archlang.spatial import solve_layout

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"


def _make_1000_element_source() -> str:
    lines = [
        "@version 0.3;",
        "project bench_1000 {",
        "  units: mm;",
        "  level ground {",
        "    elevation: 0mm;",
        "    height: 3000mm;",
    ]
    # 500 walls + 500 rooms = 1,000 explicit elements
    for i in range(500):
        x = (i % 25) * 5000
        y = (i // 25) * 5000
        lines.append(
            f"    room R{i:03d} {{ origin: ({x}mm, {y}mm); size: (4000mm, 4000mm); use: other; }}"
        )
        lines.append(
            f"    wall W{i:03d} {{ start: ({x}mm, {y}mm); end: ({x+4000}mm, {y}mm); thickness: 200mm; height: 3000mm; }}"
        )
    lines.extend(["  }", "}"])
    return "\n".join(lines) + "\n"


def _make_8_room_solver_source() -> str:
    return """@version 0.2;
project bench_8rooms {
  units: mm;
  site S { boundary: [(0m, 0m), (16m, 0m), (16m, 14m), (0m, 14m)]; }
  level ground {
    elevation: 0m; height: 3m;
    space living { usage: living; target_area: 24m2; min_width: 4m; }
    space dining { usage: dining; target_area: 16m2; min_width: 3m; }
    space kitchen { usage: kitchen; target_area: 12m2; min_width: 2.8m; }
    space bed1 { usage: bedroom; target_area: 16m2; min_width: 3m; }
    space bed2 { usage: bedroom; target_area: 14m2; min_width: 3m; }
    space bath1 { usage: bathroom; target_area: 6m2; min_width: 2m; }
    space bath2 { usage: bathroom; target_area: 6m2; min_width: 2m; }
    space study { usage: study; target_area: 10m2; min_width: 2.5m; }
    layout L {
      boundary: @S.boundary;
      require nonoverlap([@living, @dining, @kitchen, @bed1, @bed2, @bath1, @bath2, @study]);
      require adjacent(@living, @dining, 1200mm);
      require adjacent(@dining, @kitchen, 1000mm);
      seed: 42;
      max_time_ms: 2000;
      grid_step: 400mm;
    }
  }
}
"""


def _bench(fn, runs: int = 5) -> dict[str, float]:
    times_ms: list[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        times_ms.append((time.perf_counter() - t0) * 1000.0)
    times_ms.sort()
    p50 = statistics.median(times_ms)
    p95 = times_ms[int(min(len(times_ms) - 1, round(0.95 * (len(times_ms) - 1))))]
    return {"p50_ms": round(p50, 2), "p95_ms": round(p95, 2), "runs": runs}


def main() -> None:
    src_1000 = _make_1000_element_source()
    src_home = (EXAMPLES / "imphal_residence.arch").read_text(encoding="utf-8")
    src_min = (EXAMPLES / "minimal_wall.arch").read_text(encoding="utf-8")
    src_8 = _make_8_room_solver_source()

    # Precompute base revision for patch benchmark
    diags = DiagnosticBag()
    doc_min = parse_source(src_min, "minimal_wall.arch", diags)
    mod_min = SemanticAnalyzer(doc_min, diags).analyze()
    rev_min = build_ir(mod_min)["revision_id"]
    patch_obj = {
        "schema": "archpatch/0.1",
        "base_revision": rev_min,
        "ops": [{"op": "set", "target": "ground.W01.D01", "key": "width", "value": {"number": 1000, "unit": "mm"}}],
    }

    def run_1000():
        d = DiagnosticBag()
        doc = parse_source(src_1000, "bench_1000.arch", d)
        SemanticAnalyzer(doc, d).analyze()
        assert not d.has_errors()

    def run_home_svg():
        d = DiagnosticBag()
        doc = parse_source(src_home, "imphal_residence.arch", d)
        mod = SemanticAnalyzer(doc, d).analyze()
        pg = build_geometry(mod, d)[0]
        export_level_svg(pg, pg.levels[0])

    def run_patch():
        res = preview_patch(src_min, "minimal_wall.arch", patch_obj)
        assert res.ok

    def run_home_glb():
        d = DiagnosticBag()
        doc = parse_source(src_home, "imphal_residence.arch", d)
        mod = SemanticAnalyzer(doc, d).analyze()
        pg = build_geometry(mod, d)[0]
        export_project_glb(pg)

    d8 = DiagnosticBag()
    m8 = SemanticAnalyzer(parse_source(src_8, "bench_8.arch", d8), d8).analyze()
    t0 = time.perf_counter()
    s8 = solve_layout(m8, DiagnosticBag(), seed_override=42, timeout_ms_override=2000)
    solve_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    peak_mb = _get_peak_rss_mb()

    results = {
        "parse_check_1000_elements": {**_bench(run_1000, 5), "target_p95_ms": 1000},
        "small_home_plan_svg": {**_bench(run_home_svg, 5), "target_p95_ms": 3000},
        "single_property_patch": {**_bench(run_patch, 5), "target_p95_ms": 300},
        "small_home_glb": {**_bench(run_home_glb, 5), "target_p95_ms": 10000},
        "solve_8_rooms": {"status": s8.status, "elapsed_ms": solve_ms, "budget_ms": 2000},
        "peak_rss_mb": peak_mb,
        "target_peak_rss_mb": 1024,
    }

    out = Path(__file__).resolve().parent / "results.json"
    out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
