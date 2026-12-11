"""Events and error scores (Plan 804 T4). Pure functions on polars frames.

Frames carry ``station_code, issue_time_utc, valid_time_utc, lead_hours, q25, q50, q75,
truth`` (truth already attached, see ``align.attach_truth``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime  # noqa: TC003
from enum import Enum

import polars as pl

from sapphire_flow.services.scoreboard.schema import DetectionQuantile, SampleLabel

MIN_LEVEL_YEARS = 5.0
MIN_INDEPENDENT_EVENTS = 10
MIN_BUCKET_PAIRS = 30
EVENT_MERGE_GAP_HOURS = 24.0
_LEVEL_QUANTILE = 0.95

# (label, exclusive lower, inclusive upper) in hours
LEAD_BUCKETS: tuple[tuple[str, float, float], ...] = (
    ("0-6h", 0.0, 6.0),
    ("6-24h", 6.0, 24.0),
    ("1-3d", 24.0, 72.0),
    ("beyond", 72.0, float("inf")),
)


class Outcome(Enum):
    HIT = "hit"
    MISS = "miss"
    FALSE_ALARM = "false_alarm"
    CORRECT_NEGATIVE = "correct_negative"


@dataclass(frozen=True, kw_only=True, slots=True)
class EventLevels:
    levels: dict[str, float]
    excluded: tuple[str, ...]
    record_end: dict[str, datetime]
    window_start: datetime


def compute_event_levels(
    record: pl.DataFrame,
    *,
    window_start: datetime,
    step_hours: int,
    min_years: float = MIN_LEVEL_YEARS,
) -> EventLevels:
    """P95 per gauge of the record strictly before ``window_start``.

    ``record``: station_code, valid_time_utc, truth on the comparison grid. Covered
    time is the number of grid steps present times ``step_hours`` (gaps do not
    count). A gauge with less than ``min_years`` covered is excluded and listed.
    The last record time used is stored per gauge so ``score`` can refuse levels
    whose record reaches into the evaluation window.
    """
    pre = record.filter(pl.col("valid_time_utc") < window_start)
    stats = pre.group_by("station_code").agg(
        pl.col("truth").quantile(_LEVEL_QUANTILE, "linear").alias("level"),
        (pl.len() * step_hours / (24.0 * 365.25)).alias("years"),
        pl.col("valid_time_utc").max().alias("record_end"),
    )
    ok = stats.filter(pl.col("years") >= min_years)
    all_codes = set(record["station_code"].unique().to_list())
    rows = list(ok.iter_rows(named=True))
    levels = {r["station_code"]: float(r["level"]) for r in rows}
    return EventLevels(
        levels=levels,
        excluded=tuple(sorted(all_codes - set(levels))),
        record_end={r["station_code"]: r["record_end"] for r in rows},
        window_start=window_start,
    )


def observed_events(
    truth: pl.DataFrame, levels: dict[str, float], step_hours: float = 1.0
) -> pl.DataFrame:
    """Runs of grid steps above the gauge level; runs separated by less than 24 h are
    merged, and consecutive grid steps always are (on a 24 h grid, adjacent days).
    Columns: station_code, start, end.

    Accepted limitation: a stretch of missing truth longer than 24 h inside one flood
    splits it into two events (only the above-level steps present are seen).
    """
    rows: list[dict[str, object]] = []
    for code, level in levels.items():
        above = truth.filter(
            (pl.col("station_code") == code) & (pl.col("truth") > level)
        ).sort("valid_time_utc")["valid_time_utc"]
        start = prev = None
        for t in above:
            if start is None:
                start = prev = t
            elif (
                gap := (t - prev).total_seconds() / 3600.0
            ) < EVENT_MERGE_GAP_HOURS or (  # type: ignore[operator]
                gap <= step_hours
            ):
                prev = t
            else:
                rows.append({"station_code": code, "start": start, "end": prev})
                start = prev = t
        if start is not None:
            rows.append({"station_code": code, "start": start, "end": prev})
    schema = {
        "station_code": pl.String,
        "start": pl.Datetime("us", "UTC"),
        "end": pl.Datetime("us", "UTC"),
    }
    return pl.DataFrame(rows, schema=schema)


def count_independent_events(events: pl.DataFrame) -> int:
    """Distinct start days across gauges: one flood at several gauges counts once."""
    if events.is_empty():
        return 0
    return int(events["start"].dt.date().n_unique())


def sample_label(n_independent_events: int) -> SampleLabel:
    return (
        SampleLabel.RANKED
        if n_independent_events >= MIN_INDEPENDENT_EVENTS
        else SampleLabel.DESCRIPTIVE
    )


def classify_issues(
    fc: pl.DataFrame,
    levels: dict[str, float],
    last_truth: pl.DataFrame,
    *,
    detection: DetectionQuantile,
) -> pl.DataFrame:
    """One row per (station, issue time): outcome and peak comparison.

    Issue times whose last truth is already above the level (ongoing event), or
    unknown, are dropped. Gauges without a level are dropped.
    """
    col = detection.value
    lvl = pl.DataFrame(
        {"station_code": list(levels), "level": list(levels.values())},
        schema={"station_code": pl.String, "level": pl.Float64},
    )
    sorted_fc = fc.sort("valid_time_utc")
    per_issue = (
        sorted_fc.join(lvl, on="station_code")
        .join(last_truth, on=["station_code", "issue_time_utc"], how="left")
        .filter(
            pl.col("last_truth").is_not_null()
            & (pl.col("last_truth") <= pl.col("level"))
        )
        .group_by("station_code", "issue_time_utc")
        .agg(
            pl.col("level").first(),
            (pl.col("truth") > pl.col("level")).any().alias("observed"),
            (pl.col(col) > pl.col("level")).any().alias("alarm"),
            pl.col("truth").max().alias("obs_peak"),
            pl.col("valid_time_utc")
            .get(pl.col("truth").arg_max())
            .alias("obs_peak_time"),
            pl.col(col).max().alias("fc_peak"),
            pl.col("valid_time_utc").get(pl.col(col).arg_max()).alias("fc_peak_time"),
        )
    )
    return per_issue.with_columns(
        pl.when(pl.col("observed") & pl.col("alarm"))
        .then(pl.lit(Outcome.HIT.value))
        .when(pl.col("observed"))
        .then(pl.lit(Outcome.MISS.value))
        .when(pl.col("alarm"))
        .then(pl.lit(Outcome.FALSE_ALARM.value))
        .otherwise(pl.lit(Outcome.CORRECT_NEGATIVE.value))
        .alias("outcome")
    ).sort("station_code", "issue_time_utc")


@dataclass(frozen=True, kw_only=True, slots=True)
class EventScores:
    n_issues: int
    hits: int
    misses: int
    false_alarms: int
    pod: float | None
    far: float | None
    csi: float | None
    timing_bias_h: float | None
    timing_mae_h: float | None
    size_bias_pct: float | None
    size_mae_pct: float | None


def _ratio(num: int, den: int) -> float | None:
    return num / den if den else None


def _mean(values: pl.Series) -> float | None:
    return float(values.sum()) / values.len() if values.len() else None


def event_scores(classified: pl.DataFrame) -> EventScores:
    counts = classified["outcome"].value_counts()
    n = {r["outcome"]: int(r["count"]) for r in counts.iter_rows(named=True)}
    hits, misses, fas = (
        n.get(o.value, 0) for o in (Outcome.HIT, Outcome.MISS, Outcome.FALSE_ALARM)
    )
    hit_rows = classified.filter(pl.col("outcome") == Outcome.HIT.value)
    timing = pl.Series("t", [], dtype=pl.Float64)
    size = pl.Series("s", [], dtype=pl.Float64)
    if not hit_rows.is_empty():
        timing = (
            hit_rows["fc_peak_time"] - hit_rows["obs_peak_time"]
        ).dt.total_seconds() / 3600.0
        size = (
            (hit_rows["fc_peak"] - hit_rows["obs_peak"]) / hit_rows["obs_peak"] * 100.0
        )
    return EventScores(
        n_issues=classified.height,
        hits=hits,
        misses=misses,
        false_alarms=fas,
        pod=_ratio(hits, hits + misses),
        far=_ratio(fas, hits + fas),
        csi=_ratio(hits, hits + misses + fas),
        timing_bias_h=_mean(timing),
        timing_mae_h=_mean(timing.abs()),
        size_bias_pct=_mean(size),
        size_mae_pct=_mean(size.abs()),
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class ErrorScores:
    n: int
    pinball_q25: float | None
    pinball_q50: float | None
    pinball_q75: float | None
    mae: float | None
    nse: float | None


def _pinball(df: pl.DataFrame, col: str, tau: float) -> float | None:
    diff = df["truth"] - df[col]
    loss = pl.select(pl.max_horizontal(tau * diff, (tau - 1.0) * diff)).to_series()
    loss = loss.drop_nulls()
    return float(loss.sum()) / loss.len() if loss.len() else None


def error_scores(df: pl.DataFrame) -> ErrorScores:
    if df.is_empty():
        return ErrorScores(
            n=0,
            pinball_q25=None,
            pinball_q50=None,
            pinball_q75=None,
            mae=None,
            nse=None,
        )
    err = df["q50"] - df["truth"]
    denom = float(((df["truth"] - df["truth"].mean()) ** 2).sum())  # type: ignore[operator]
    nse = None if denom == 0.0 else 1.0 - float((err**2).sum()) / denom
    return ErrorScores(
        n=df.height,
        pinball_q25=_pinball(df, "q25", 0.25),
        pinball_q50=_pinball(df, "q50", 0.5),
        pinball_q75=_pinball(df, "q75", 0.75),
        mae=float(err.abs().mean()),  # type: ignore[arg-type]
        nse=nse,
    )


def skill_vs_persistence(
    model_mae: float | None, persistence_mae: float | None
) -> float | None:
    """1 - MAE_model / MAE_persistence; None when persistence is exact or missing."""
    if model_mae is None or persistence_mae is None or persistence_mae == 0.0:
        return None
    return 1.0 - model_mae / persistence_mae


def lead_bucket_frames(df: pl.DataFrame) -> dict[str, pl.DataFrame]:
    """Rows per lead bucket; buckets with fewer than 30 pairs are not shown."""
    out: dict[str, pl.DataFrame] = {}
    for label, lo, hi in LEAD_BUCKETS:
        sub = df.filter((pl.col("lead_hours") > lo) & (pl.col("lead_hours") <= hi))
        if sub.height >= MIN_BUCKET_PAIRS:
            out[label] = sub
    return out
