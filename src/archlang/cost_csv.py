"""Per-line BOQ CSV exporter for ArchLang (`arch boq-csv`): one row per quantity line with its category."""

from __future__ import annotations

import csv
import io

from .cost import QuantityReport


def export_boq_csv(qrep: QuantityReport) -> str:
    """Format QuantityReport line items as a spreadsheet-ready CSV string."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "level",
        "category",
        "name",
        "material",
        "unit",
        "gross_qty",
        "net_qty",
        "unit_rate_inr",
        "total_inr",
        "rate_status",
    ])
    for line in qrep.lines:
        writer.writerow([
            line.level,
            line.category,
            line.name,
            line.material or "",
            line.unit,
            f"{line.gross_qty:.4f}",
            f"{line.net_qty:.4f}",
            f"{line.unit_rate_inr:.2f}" if line.unit_rate_inr is not None else "",
            f"{line.total_inr:.2f}" if line.total_inr is not None else "",
            line.rate_status,
        ])
    writer.writerow([])
    unknown_count = sum(1 for ln in qrep.lines if ln.rate_status != "KNOWN")
    writer.writerow(["SUMMARY", "known_cost_inr", "", "", "", "", "", "", f"{qrep.known_cost_inr:.2f}", ""])
    writer.writerow(["SUMMARY", "unknown_rate_lines", "", "", "", "", "", "", "", str(unknown_count)])
    return buf.getvalue()
