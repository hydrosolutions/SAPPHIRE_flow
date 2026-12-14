"""Sub-daily shadow runner views on the scoreboard (Plan 805 B3): the split by
`icon_filled_days` and the failure counts by reason."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import polars as pl

from sapphire_flow.services.scoreboard.extract import ICON_COLUMN
from sapphire_flow.services.scoreboard.report import render_markdown
from sapphire_flow.services.scoreboard.schema import FORECAST_COLUMNS
from sapphire_flow.services.scoreboard.score import ScoreConfig, score_grid

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

LATENCY_CAVEAT = (
    "Caveat: a shadow forecast is available about 7 h after its stamped issue time "
    "(the ICON cycle is stored about 6.5 h after nominal); BAFU and persistence are "
    "compared at the stamped issue time, not at availability."
)
DESCRIPTIVE_NOTE = (
    "Below 10 independent events every number here is descriptive, not a ranking."
)
_KEYS = ["station_code", "issue_time_utc"]


@dataclass(frozen=True, kw_only=True, slots=True)
class IconGroup:
    label: str  # "0" or ">0"
    n_gauge_issues: int
    scores: pl.DataFrame


def _in_group(label: str) -> pl.Expr:
    col = pl.col(ICON_COLUMN)
    return col == 0 if label == "0" else col > 0


def icon_split(
    cfg: ScoreConfig,
    tables: Sequence[pl.DataFrame],
    truth_hourly: pl.DataFrame,
    levels: Mapping[str, float],
    *,
    shadow_model: str,
) -> list[IconGroup]:
    """Score once per `icon_filled_days` group (0, >0). Tables carrying the column
    are filtered per group; BAFU is then paired and persistence built from the
    remaining issue times by the normal scoring, so all sources share one sample."""
    out: list[IconGroup] = []
    for label in ("0", ">0"):
        subset = [
            t.filter(_in_group(label)).select(list(FORECAST_COLUMNS))
            if ICON_COLUMN in t.columns
            else t
            for t in tables
        ]
        n = sum(
            t.filter(pl.col("model") == shadow_model).select(_KEYS).unique().height
            for t in subset
            if t.height and "shadow" in t["source"].unique().to_list()
        )
        scores = (
            score_grid(cfg, subset, truth_hourly, levels).scores
            if n
            else pl.DataFrame()
        )
        out.append(IconGroup(label=label, n_gauge_issues=n, scores=scores))
    return out


def failure_counts(failures: pl.DataFrame) -> pl.DataFrame:
    return (
        failures.group_by("reason")
        .agg(
            pl.len().alias("gauge_issues"),
            pl.col("issue_time_utc").n_unique().alias("issues"),
        )
        .sort("gauge_issues", descending=True)
    )


def render_shadow_report(
    sections: Sequence[tuple[int, Sequence[IconGroup]]],
    failures: pl.DataFrame,
    *,
    n_issues: int,
) -> str:
    """`sections`: (grid hours, icon groups) for each grid with a shadow sample."""
    lines = [
        "# Sub-daily shadow runner: scoreboard (descriptive)",
        "",
        LATENCY_CAVEAT,
        DESCRIPTIVE_NOTE,
        "",
    ]
    for grid, groups in sections:
        for g in groups:
            cmp = "= 0" if g.label == "0" else "> 0"
            lines.append(
                f"## Grid {grid} h, icon_filled_days {cmp} "
                f"({g.n_gauge_issues} shadow gauge-issues)"
            )
            lines.append("")
            lines.append(
                render_markdown(g.scores)
                if not g.scores.is_empty()
                else "No shadow gauge-issues in this group.\n"
            )
    lines.append(f"## Failures by reason ({n_issues} issues with a shadow forecast)")
    lines.append("")
    lines.append("| reason | gauge-issues | issues |")
    lines.append("|---|---|---|")
    lines += [
        f"| {r['reason']} | {r['gauge_issues']} | {r['issues']} |"
        for r in failures.iter_rows(named=True)
    ]
    return "\n".join(lines) + "\n"
