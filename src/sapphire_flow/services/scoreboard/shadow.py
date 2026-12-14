"""Sub-daily shadow runner views on the scoreboard (Plan 805 B3): the split by
`icon_filled_days`, failure counts by reason and the heartbeat check."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

import polars as pl

from sapphire_flow.services.scoreboard.extract import ICON_COLUMN
from sapphire_flow.services.scoreboard.report import render_markdown
from sapphire_flow.services.scoreboard.schema import FORECAST_COLUMNS
from sapphire_flow.services.scoreboard.score import ScoreConfig, score_grid

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime

LATENCY_CAVEAT = (
    "Caveat: a shadow forecast is available about 7 h after its stamped issue time "
    "(the ICON cycle is stored about 6.5 h after nominal); BAFU and persistence are "
    "compared at the stamped issue time, not at availability. The shadow model also "
    "sees discharge through the hour ending at the issue time, about 2 h fresher "
    "than the persistence baseline (truth at least 2 h before issue) and than the "
    "BAFU forecast, so short-lead skill is flattered."
)
REPLAY_MODE = "replay"
DESCRIPTIVE_NOTE = (
    "Below 10 independent events every number here is descriptive, not a ranking."
)
CYCLE = timedelta(hours=6)
_KEYS = ["station_code", "issue_time_utc"]

# icon_filled_days is 1 to 3 in practice (never 0): the default split is 1 vs 2-3.
# Each band is (label, lowest value, highest value).
DEFAULT_BANDS: tuple[tuple[str, int, int], ...] = (("<=1", 0, 1), (">=2", 2, 99))


@dataclass(frozen=True, kw_only=True, slots=True)
class IconGroup:
    label: str
    n_issued: int  # shadow gauge-issues issued in the group
    n_scored_rows: int  # shadow rows that survived scoring (gauge-issue x lead)
    scores: pl.DataFrame


def replay_issues(heartbeat: pl.DataFrame) -> list[datetime]:
    """Issues whose heartbeat says `run_mode == replay` (a manual `--replace` rerun).
    Older heartbeat files have no such column: nothing is a replay."""
    if "run_mode" not in heartbeat.columns:
        return []
    return heartbeat.filter(pl.col("run_mode") == REPLAY_MODE)[
        "issue_time_utc"
    ].to_list()


def _shadow_tables(tables: Sequence[pl.DataFrame]) -> list[pl.DataFrame]:
    return [t for t in tables if ICON_COLUMN in t.columns and t.height]


def pick_shadow_model(tables: Sequence[pl.DataFrame]) -> str:
    """The model with the most gauge-issues (the pooled model; a control-only run
    covers fewer gauges), ties broken by name."""
    counts: dict[str, int] = {}
    for t in _shadow_tables(tables):
        for (model,), part in t.partition_by("model", as_dict=True).items():
            counts[str(model)] = part.select(_KEYS).unique().height
    return min(counts, key=lambda m: (-counts[m], m))


def icon_values(tables: Sequence[pl.DataFrame], model: str) -> dict[int, int]:
    """Gauge-issues per `icon_filled_days` value present for `model`."""
    out: dict[int, int] = {}
    for t in _shadow_tables(tables):
        rows = t.filter(pl.col("model") == model).select(*_KEYS, ICON_COLUMN).unique()
        counts = rows.group_by(ICON_COLUMN).len()
        for value, n in zip(
            counts[ICON_COLUMN].to_list(), counts["len"].to_list(), strict=True
        ):
            out[int(value)] = out.get(int(value), 0) + int(n)
    return dict(sorted(out.items()))


def icon_split(
    cfg: ScoreConfig,
    tables: Sequence[pl.DataFrame],
    truth_hourly: pl.DataFrame,
    levels: Mapping[str, float],
    *,
    shadow_model: str,
    bands: Sequence[tuple[str, int, int]] = DEFAULT_BANDS,
) -> list[IconGroup]:
    """Score once per band. Tables carrying the column are filtered per band; BAFU is
    then paired and persistence built from the remaining issue times by the normal
    scoring, so all sources share one sample."""
    out: list[IconGroup] = []
    for label, lo, hi in bands:
        keep = (pl.col(ICON_COLUMN) >= lo) & (pl.col(ICON_COLUMN) <= hi)
        subset = [
            t.filter(keep).select(list(FORECAST_COLUMNS))
            if ICON_COLUMN in t.columns
            else t
            for t in tables
        ]
        n_issued = sum(
            t.filter(pl.col("model") == shadow_model).select(_KEYS).unique().height
            for t, full in zip(subset, tables, strict=True)
            if ICON_COLUMN in full.columns
        )
        scores = (
            score_grid(cfg, subset, truth_hourly, levels).scores
            if n_issued
            else pl.DataFrame()
        )
        rows = (
            scores.filter(
                (pl.col("source") == "shadow")
                & (pl.col("model") == shadow_model)
                & (pl.col("metric") == "mae")
                & (pl.col("lead_bucket") == "all")
            )["n"].max()
            if not scores.is_empty()
            else None
        )
        out.append(
            IconGroup(
                label=label,
                n_issued=n_issued,
                n_scored_rows=int(rows) if isinstance(rows, int) else 0,
                scores=scores,
            )
        )
    return out


def issue_window(frames: Sequence[pl.DataFrame]) -> tuple[datetime, datetime]:
    """First and last issue time over the frames."""
    times: list[datetime] = [
        t for f in frames for t in f["issue_time_utc"].unique().to_list()
    ]
    return min(times), max(times)


def _in_window(frame: pl.DataFrame, start: datetime, end: datetime) -> pl.DataFrame:
    return frame.filter(
        (pl.col("issue_time_utc") >= start) & (pl.col("issue_time_utc") <= end)
    )


def failure_denominator(
    failures: pl.DataFrame, start: datetime, end: datetime, forecast_gauge_issues: int
) -> int:
    """Forecast gauge-issues plus failed gauge-issues inside the window."""
    return forecast_gauge_issues + _in_window(failures, start, end).height


def failure_counts(
    failures: pl.DataFrame,
    start: datetime,
    end: datetime,
    *,
    forecast_gauge_issues: int,
) -> pl.DataFrame:
    """Failures by reason inside [start, end], with the share of all gauge-issues."""
    inside = _in_window(failures, start, end)
    total = failure_denominator(failures, start, end, forecast_gauge_issues)
    return (
        inside.group_by("reason")
        .agg(
            pl.len().alias("gauge_issues"),
            pl.col("issue_time_utc").n_unique().alias("issues"),
        )
        .with_columns((pl.col("gauge_issues") / max(total, 1)).alias("share"))
        .sort("gauge_issues", "reason", descending=[True, False])
    )


def heartbeat_line(heartbeat: pl.DataFrame, start: datetime, end: datetime) -> str:
    """Expected (every 6 h from start to end) vs present nominal issues."""
    expected: list[datetime] = []
    t = start
    while t <= end:
        expected.append(t)
        t += CYCLE
    beats = _in_window(heartbeat, start, end)
    present = set(beats["issue_time_utc"].to_list())
    missing: list[datetime] = [e for e in expected if e not in present]
    status = ", ".join(
        f"{r['status']} {r['n']}"
        for r in beats.group_by("status")
        .len(name="n")
        .sort("status")
        .iter_rows(named=True)
    )
    miss = ", ".join(f"{m:%Y-%m-%d %H}Z" for m in missing) or "none"
    return (
        f"Heartbeat: expected {len(expected)}, present {len(present)}, "
        f"missing: {miss}; status {status or 'none'}"
    )


def render_shadow_report(
    sections: Sequence[tuple[int, Sequence[IconGroup]]],
    *,
    icon_counts: Mapping[int, int],
    failures: pl.DataFrame | None,
    denominator: int,
    heartbeat_line: str | None,
    window: tuple[datetime, datetime],
    n_issues: int,
    replays_excluded: int = 0,
) -> str:
    """`sections`: (grid hours, icon groups) for each grid with a shadow sample."""
    counts = ", ".join(f"{k}: {v}" for k, v in icon_counts.items())
    lines = [
        "# Sub-daily shadow runner: scoreboard (descriptive)",
        "",
        LATENCY_CAVEAT,
        DESCRIPTIVE_NOTE,
        "",
        f"Window: issues {window[0]:%Y-%m-%d %H}Z to {window[1]:%Y-%m-%d %H}Z "
        f"({n_issues} with a shadow forecast). scores.md / scores.parquet cover "
        "the shadow issues of this window; BAFU runs issued before it still pair.",
        f"Replay issues (manual --replace reruns) excluded: {replays_excluded}.",
        f"icon_filled_days values present (shadow gauge-issues issued): {counts}",
        heartbeat_line or "Heartbeat: file not given.",
        "",
    ]
    for grid, groups in sections:
        for g in groups:
            cmp = g.label.replace("=", "= ")
            lines.append(
                f"## Grid {grid} h, icon_filled_days {cmp} "
                f"({g.n_issued} gauge-issues issued, {g.n_scored_rows} scored rows)"
            )
            lines.append("")
            lines.append(
                render_markdown(g.scores)
                if not g.scores.is_empty()
                else "No shadow gauge-issues in this group.\n"
            )
    lines.append("## Failures by reason")
    lines.append("")
    if failures is None:
        lines.append("failures file not given.")
    else:
        lines.append(
            f"Share is of {denominator} gauge-issues in the window "
            "(forecast plus failed)."
        )
        lines.append("")
        lines.append("| reason | gauge-issues | issues | share |")
        lines.append("|---|---|---|---|")
        lines += [
            f"| {r['reason']} | {r['gauge_issues']} | {r['issues']} | "
            f"{r['share']:.0%} |"
            for r in failures.iter_rows(named=True)
        ]
    return "\n".join(lines) + "\n"
