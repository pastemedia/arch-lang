"""IS-1200 / CPWD-aligned multi-scenario BOQ cost comparator (Spec §7.2)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .cost import QuantityReport

DEFAULT_RATES_PATH = (
    Path(__file__).resolve().parent.parent.parent / "libraries" / "india_cpwd_rates.json"
)


def compare_cost_scenarios(
    qrep: QuantityReport,
    rates_path: Path | None = None,
) -> dict[str, Any]:
    """Compare net wall masonry cost across alternative materials with explicit wastage, labour, GST, and contingency."""
    data = json.loads((rates_path or DEFAULT_RATES_PATH).read_text(encoding="utf-8"))
    net_m3 = qrep.total_wall_net_m3
    comparisons: list[dict[str, Any]] = []
    for sc in data.get("scenarios", []):
        rate = float(sc["wall_rate_inr_per_m3"])
        base = net_m3 * rate
        wastage = base * (float(sc.get("wastage_pct", 0.0)) / 100.0)
        labour = base * (float(sc.get("labour_pct", 0.0)) / 100.0)
        subtotal = base + wastage + labour
        gst = subtotal * (float(sc.get("gst_pct", 0.0)) / 100.0)
        contingency = (subtotal + gst) * (float(sc.get("contingency_pct", 0.0)) / 100.0)
        grand_total = subtotal + gst + contingency
        comparisons.append(
            {
                "id": sc["id"],
                "label": sc["label"],
                "wall_net_m3": round(net_m3, 4),
                "rate_inr_per_m3": rate,
                "base_material_inr": round(base, 2),
                "wastage_inr": round(wastage, 2),
                "labour_inr": round(labour, 2),
                "gst_inr": round(gst, 2),
                "contingency_inr": round(contingency, 2),
                "grand_total_inr": round(grand_total, 2),
                "provenance": sc.get("provenance", ""),
            }
        )
    return {
        "schema": "archscenarios/0.1",
        "region": data.get("region", ""),
        "standard": data.get("standard", ""),
        "disclaimer": data.get("disclaimer", ""),
        "scenarios": comparisons,
    }
