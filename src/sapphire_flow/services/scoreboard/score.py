"""Orchestration: from long tables to one tidy scores table (Plan 804 T4/T5)."""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import TYPE_CHECKING

import polars as pl
import structlog

from sapphire_flow.services.scoreboard import align, metrics
from sapphire_flow.services.scoreboard.schema import (
    BAFU_SOURCE,
    PERSISTENCE_SOURCE,
    DataStatus,
    DetectionQuantile,
    ModelConfig,
    native_step_hours,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

log = structlog.get_logger(__name__)

SCORE_SCHEMA = {
    "grid_hours": pl.Int64,
    "source": pl.String,
    "data_status": pl.String,
    "lead_bucket": pl.String,
    "metric": pl.String,
    "value": pl.Float64,
    "n": pl.Int64,
    "n_independent_events": pl.Int64,
    "label": pl.String,
    "median_bafu_age_h": pl.Float64,
    "rank": pl.Int64,
}


@dataclass(frozen=True, kw_only=True, slots=True)
class ScoreConfig:
    grid_hours: int
    max_bafu_age_hours: float = 6.0
    persistence_lag_hours: float = 2.0
    models: Mapping[str, ModelConfig] | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class ScoreRun:
    scores: pl.DataFrame
    dropped_rows: dict[str, int]


def _contaminated_issue_keys(
    frames: Mapping[str, pl.DataFrame], models: Mapping[str, ModelConfig]
) -> pl.DataFrame:
    """(station, issue) keys where any compared model issued before its training end."""
    parts: list[pl.DataFrame] = []
    for frame in frames.values():
        for model in frame["model"].unique().to_list():
            cfg = models.get(model)
            cutoff = cfg.contaminated_before() if cfg else None
            if cutoff is None:
                continue
            parts.append(
                frame.filter(
                    (pl.col("model") == model) & (pl.col("issue_time_utc") < cutoff)
                ).select("station_code", "issue_time_utc")
            )
    if not parts:
        return pl.DataFrame(
            schema={
                "station_code": pl.String,
                "issue_time_utc": pl.Datetime("us", "UTC"),
            }
        )
    return pl.concat(parts).unique()


def _rows(
    cfg: ScoreConfig,
    source: str,
    status: DataStatus,
    bucket: str,
    metric: str,
    value: float | None,
    n: int,
    n_events: int,
    median_age: float | None,
) -> dict[str, object]:
    return {
        "grid_hours": cfg.grid_hours,
        "source": source,
        "data_status": status.value,
        "lead_bucket": bucket,
        "metric": metric,
        "value": value,
        "n": n,
        "n_independent_events": n_events,
        "label": metrics.sample_label(n_events).value,
        "median_bafu_age_h": median_age,
    }


def _score_group(
    cfg: ScoreConfig,
    status: DataStatus,
    frames: Mapping[str, pl.DataFrame],
    median_age: float | None,
    n_events: int,
) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    pers = frames.get(PERSISTENCE_SOURCE)
    pers_buckets = (
        {"all": pers, **metrics.lead_bucket_frames(pers)} if pers is not None else {}
    )
    for src, frame in frames.items():
        buckets = {"all": frame, **metrics.lead_bucket_frames(frame)}
        for bucket, sub in buckets.items():
            es = metrics.error_scores(sub)
            for name, val in (
                ("pinball_q25", es.pinball_q25),
                ("pinball_q50", es.pinball_q50),
                ("pinball_q75", es.pinball_q75),
                ("mae", es.mae),
                ("nse", es.nse),
            ):
                out.append(
                    _rows(
                        cfg, src, status, bucket, name, val, es.n, n_events, median_age
                    )
                )
            if src != PERSISTENCE_SOURCE and bucket in pers_buckets:
                pmae = metrics.error_scores(pers_buckets[bucket]).mae
                out.append(
                    _rows(
                        cfg,
                        src,
                        status,
                        bucket,
                        "skill_vs_persistence",
                        metrics.skill_vs_persistence(es.mae, pmae),
                        es.n,
                        n_events,
                        median_age,
                    )
                )
    return out


def _event_rows(
    cfg: ScoreConfig,
    status: DataStatus,
    frames: Mapping[str, pl.DataFrame],
    truth: pl.DataFrame,
    levels: Mapping[str, float],
    median_age: float | None,
    n_events: int,
) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for src, frame in frames.items():
        last = align.last_truth_at_issue(
            frame, truth, lag_hours=cfg.persistence_lag_hours
        )
        for det in DetectionQuantile:
            sc = metrics.event_scores(
                metrics.classify_issues(frame, dict(levels), last, detection=det)
            )
            name = f"{{}}_{det.value}"
            for key, val in (
                ("pod", sc.pod),
                ("far", sc.far),
                ("csi", sc.csi),
                ("peak_timing_error_h", sc.mean_timing_error_h),
                ("peak_size_error_pct", sc.mean_size_error_pct),
                ("hits", float(sc.hits)),
                ("misses", float(sc.misses)),
                ("false_alarms", float(sc.false_alarms)),
            ):
                out.append(
                    _rows(
                        cfg,
                        src,
                        status,
                        "all",
                        name.format(key),
                        val,
                        sc.n_issues,
                        n_events,
                        median_age,
                    )
                )
    return out


def _add_ranks(scores: pl.DataFrame) -> pl.DataFrame:
    """Rank by CSI at q50 (higher is better), only clean, labelled-ranked rows."""
    csi = scores.filter(
        (pl.col("metric") == "csi_q50")
        & (pl.col("data_status") == DataStatus.CLEAN.value)
        & (pl.col("label") == "ranked")
        & pl.col("value").is_not_null()
        & (pl.col("source") != PERSISTENCE_SOURCE)
    ).with_columns(
        pl.col("value")
        .rank("min", descending=True)
        .over("grid_hours")
        .cast(pl.Int64)
        .alias("_rank")
    )
    return (
        scores.join(
            csi.select("grid_hours", "source", "metric", "data_status", "_rank"),
            on=["grid_hours", "source", "metric", "data_status"],
            how="left",
        )
        .with_columns(pl.col("_rank").alias("rank"))
        .drop("_rank")
    )


def score_grid(
    cfg: ScoreConfig,
    forecasts: Sequence[pl.DataFrame],
    truth_hourly: pl.DataFrame,
    levels: Mapping[str, float],
) -> ScoreRun:
    """Score every source whose native step fits ``cfg.grid_hours`` on one grid."""
    models = cfg.models or {}
    truth = align.regrid_truth(truth_hourly, cfg.grid_hours)
    usable: list[pl.DataFrame] = []
    for table in forecasts:
        if table.is_empty():
            continue
        step = native_step_hours(table)
        name = table["source"][0]
        if step > cfg.grid_hours:
            log.info(
                "scoreboard.source_skipped_coarser_than_grid", source=name, step=step
            )
            continue
        usable.append(align.regrid_forecast(table, cfg.grid_hours))
    non_bafu = [t for t in usable if t["source"][0] != BAFU_SOURCE]
    bafu = [t for t in usable if t["source"][0] == BAFU_SOURCE]
    if not usable:
        return ScoreRun(
            scores=pl.DataFrame(schema=SCORE_SCHEMA),
            dropped_rows={},
        )

    # Anchors: issue times every non-BAFU model has (BAFU's own issue times if alone).
    ref = non_bafu or bafu
    anchors = ref[0].select("station_code", "issue_time_utc").unique()
    for t in ref[1:]:
        anchors = anchors.join(
            t.select("station_code", "issue_time_utc").unique(),
            on=["station_code", "issue_time_utc"],
        )
    frames: dict[str, pl.DataFrame] = {t["source"][0]: t for t in non_bafu}
    median_age: float | None = None
    if bafu:
        paired = align.pair_bafu(
            bafu[0],
            anchors,
            max_age_hours=cfg.max_bafu_age_hours,
        )
        if not paired.is_empty():
            ages = paired.select("issue_time_utc", "station_code", "age_hours").unique()
            median_age = statistics.median(ages["age_hours"].to_list())
        frames[BAFU_SOURCE] = paired.drop("age_hours", "bafu_issue_time_utc")
    keys = next(iter(frames.values()))
    frames[PERSISTENCE_SOURCE] = align.persistence_forecast(
        keys, truth_hourly, lag_hours=cfg.persistence_lag_hours
    )
    if keys.is_empty():
        return ScoreRun(
            scores=pl.DataFrame(schema=SCORE_SCHEMA),
            dropped_rows={},
        )
    horizon = align.common_horizon_hours(
        {k: v for k, v in frames.items() if not v.is_empty()}
    )
    frames = {
        k: align.attach_truth(align.restrict_horizon(v, horizon), truth)
        for k, v in frames.items()
    }
    frames, dropped = align.same_sample(frames)
    if any(f.is_empty() for f in frames.values()):
        return ScoreRun(scores=pl.DataFrame(schema=SCORE_SCHEMA), dropped_rows=dropped)

    bad = _contaminated_issue_keys(frames, models)
    rows: list[dict[str, object]] = []
    for status in DataStatus:
        group = {
            k: (
                v.join(
                    bad,
                    on=["station_code", "issue_time_utc"],
                    how="semi" if status is DataStatus.CONTAMINATED else "anti",
                )
            )
            for k, v in frames.items()
        }
        if any(f.is_empty() for f in group.values()):
            continue
        n_events = 0
        if not next(iter(group.values())).is_empty():
            sample_truth = truth.join(
                next(iter(group.values()))
                .select("station_code", "valid_time_utc")
                .unique(),
                on=["station_code", "valid_time_utc"],
            )
            n_events = metrics.count_independent_events(
                metrics.observed_events(
                    sample_truth, dict(levels), step_hours=cfg.grid_hours
                )
            )
        rows += _score_group(cfg, status, group, median_age, n_events)
        rows += _event_rows(
            cfg, status, group, truth_hourly, levels, median_age, n_events
        )
    scores = pl.DataFrame(
        rows, schema={k: v for k, v in SCORE_SCHEMA.items() if k != "rank"}
    )
    scores = (
        _add_ranks(scores)
        if not scores.is_empty()
        else scores.with_columns(pl.lit(None, dtype=pl.Int64).alias("rank"))
    )
    return ScoreRun(scores=scores, dropped_rows=dropped)
