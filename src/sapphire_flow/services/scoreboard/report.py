"""Markdown table from the tidy scores table (Plan 804 T5)."""

from __future__ import annotations

import polars as pl

_HEADLINE = (
    "csi_q50",
    "pod_q50",
    "far_q50",
    "csi_q75",
    "pod_q75",
    "far_q75",
    "peak_timing_mae_h_q50",
    "peak_size_mae_pct_q50",
    "mae",
    "nse",
    "pinball_q50",
    "skill_vs_persistence",
)


def _fmt(v: float | None) -> str:
    return "" if v is None else f"{v:.3f}"


def render_markdown(scores: pl.DataFrame) -> str:
    """One table per (grid, data status), lead bucket ``all``.

    The rank column is filled only for clean, ranked samples."""
    if scores.is_empty():
        return "No scores: no comparable sample.\n"
    lines: list[str] = []
    allrows = scores.filter(pl.col("lead_bucket") == "all")
    for (grid, origin, status), part in allrows.group_by(
        "grid_hours", "grid_origin_hours", "data_status", maintain_order=True
    ):
        first = part.row(0, named=True)
        origin_text = f" (block ends {origin:+d} h from UTC grid)" if origin else ""
        lines.append(
            f"## Grid {grid} h{origin_text}, {status} ({first['label']}, "
            f"{first['n_independent_events']} independent events)"
        )
        if first["label"] == "descriptive":
            lines.append(
                "Descriptive only: fewer than 10 independent events, no ranking."
            )
        age = first["median_bafu_age_h"]
        if age is not None:
            lines.append(
                "BAFU runs are paired to the newest run issued at or before the model "
                f"issue time (median age {age:.1f} h); BAFU leads count from the model "
                "issue time, so its own lead is longer by the age."
            )
        lines.append("")
        lines.append("| source | n | rank | " + " | ".join(_HEADLINE) + " |")
        lines.append("|---|---|---|" + "---|" * len(_HEADLINE))
        for src, model in (
            part.select("source", "model").unique(maintain_order=True).rows()
        ):
            sub = part.filter((pl.col("source") == src) & (pl.col("model") == model))
            by = {r["metric"]: r for r in sub.iter_rows(named=True)}
            n = by["mae"]["n"] if "mae" in by else ""
            rank = (
                by["csi_q50"]["rank"]
                if "csi_q50" in by and by["csi_q50"]["rank"] is not None
                else ""
            )
            cells = [_fmt(by[m]["value"]) if m in by else "" for m in _HEADLINE]
            name = src if src == model else f"{src}/{model}"
            lines.append(f"| {name} | {n} | {rank} | " + " | ".join(cells) + " |")
        lines.append("")
    return "\n".join(lines)
