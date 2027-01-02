"""Reproducible §9 AI token-efficiency benchmark (ArchLang vs. JSON vs. verbose script).

Uses a deterministic whitespace/punctuation token estimator (documented explicitly
as a proxy until run against a frozen model tokenizer) to verify the §9 target:
median <= 40 tokens for a single-property patch.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def approx_tokens(text: str) -> int:
    """Deterministic BPE-like token proxy (split identifiers, numbers, and punctuation)."""
    return len(re.findall(r"[A-Za-z_][A-Za-z0-9_]*|\d+(?:\.\d+)?|[^\sA-Za-z0-9_]", text))


def main() -> None:
    patch_arch = json.dumps(
        {
            "schema": "archpatch/0.1",
            "base_revision": "r-71ffaac5b090",
            "ops": [
                {
                    "op": "set",
                    "target": "ground.W01.D01",
                    "key": "width",
                    "value": {"number": 1000, "unit": "mm"},
                }
            ],
        },
        separators=(",", ":"),
    )
    compact_room_arch = (
        '@version 0.1; project h { units: mm; level g { elevation: 0mm; height: 3000mm; '
        'room liv { origin: (0mm,0mm); size: (6000mm,4500mm); } } }'
    )
    compact_room_json = json.dumps(
        {
            "schemaVersion": "0.1",
            "project": {
                "name": "h",
                "units": "mm",
                "levels": [
                    {
                        "name": "g",
                        "elevation": {"value": 0, "unit": "mm"},
                        "height": {"value": 3000, "unit": "mm"},
                        "rooms": [
                            {
                                "name": "liv",
                                "origin": {"x": 0, "y": 0, "unit": "mm"},
                                "size": {"width": 6000, "depth": 4500, "unit": "mm"},
                            }
                        ],
                    }
                ],
            },
        },
        indent=2,
    )

    results = {
        "tokenizer_note": "Deterministic regex token proxy; re-run with frozen LLM tokenizer for publication.",
        "single_property_patch_tokens": approx_tokens(patch_arch),
        "plan_gate_single_property_patch_le_40": approx_tokens(patch_arch) <= 40,
        "room_decl_archlang_tokens": approx_tokens(compact_room_arch),
        "room_decl_structured_json_tokens": approx_tokens(compact_room_json),
        "ratio_json_over_archlang": round(
            approx_tokens(compact_room_json) / max(1, approx_tokens(compact_room_arch)), 2
        ),
    }

    out = ROOT / "benchmarks" / "ai_results.json"
    out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
