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
    split_by_model,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime

log = structlog.get_logger(__name__)

FrameKey = tuple[str, str]  # (source, model)

SCORE_SCHEMA = {
    "grid_hours": pl.Int64,
    "grid_origin_hours": pl.Int64,
    "source": pl.String,
    "model": pl.String,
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
    # Grid block ends fall on this many hours past a multiple of grid_hours (UTC):
    # -1 with a 24 h grid is the fixed-CET day (blocks end 23:00 UTC).
    grid_origin_hours: int = 0
    max_bafu_age_hours: float = 6.0
    persistence_lag_hours: float = 2.0
    models: Mapping[str, ModelConfig] | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class ScoreRun:
    scores: pl.DataFrame
    # per "source/model": rows (or anchors, for `anchors_unpaired`) lost at each stage
    dropped_rows: dict[str, dict[str, int]]


def _contaminated_issue_keys(
    frames: Mapping[FrameKey, pl.DataFrame], models: Mapping[str, ModelConfig]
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
    key: FrameKey,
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
        "grid_origin_hours": cfg.grid_origin_hours,
        "source": key[0],
        "model": key[1],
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
    frames: Mapping[FrameKey, pl.DataFrame],
    median_age: float | None,
    n_events: int,
) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    pers = frames.get((PERSISTENCE_SOURCE, PERSISTENCE_SOURCE))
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
            if src[0] != PERSISTENCE_SOURCE and bucket in pers_buckets:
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
    frames: Mapping[FrameKey, pl.DataFrame],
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
                ("peak_timing_bias_h", sc.timing_bias_h),
                ("peak_timing_mae_h", sc.timing_mae_h),
                ("peak_size_bias_pct", sc.size_bias_pct),
                ("peak_size_mae_pct", sc.size_mae_pct),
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
            csi.select(
                "grid_hours", "source", "model", "metric", "data_status", "_rank"
            ),
            on=["grid_hours", "source", "model", "metric", "data_status"],
            how="left",
        )
        .with_columns(pl.col("_rank").alias("rank"))
        .drop("_rank")
    )


def _independent_events(
    cfg: ScoreConfig,
    group: Mapping[FrameKey, pl.DataFrame],
    truth: pl.DataFrame,
    truth_hourly: pl.DataFrame,
    levels: Mapping[str, float],
) -> int:
    """Independent events seen from issue times that were actually scored (not
    dropped as ongoing, unknown, or without a level)."""
    first = next(iter(group.values()))
    last = align.last_truth_at_issue(
        first, truth_hourly, lag_hours=cfg.persistence_lag_hours
    )
    scored = metrics.classify_issues(
        first, dict(levels), last, detection=DetectionQuantile.Q50
    )
    if scored.is_empty():
        return 0
    valid = (
        first.join(
            scored.select("station_code", "issue_time_utc"), on=_ISSUE, how="semi"
        )
        .select("station_code", "valid_time_utc")
        .unique()
    )
    sample_truth = truth.join(valid, on=["station_code", "valid_time_utc"])
    return metrics.count_independent_events(
        metrics.observed_events(sample_truth, dict(levels), float(cfg.grid_hours))
    )


_ISSUE = ["station_code", "issue_time_utc"]


def _empty(dropped: dict[str, dict[str, int]]) -> ScoreRun:
    return ScoreRun(scores=pl.DataFrame(schema=SCORE_SCHEMA), dropped_rows=dropped)


def _count(
    dropped: dict[str, dict[str, int]], key: FrameKey, stage: str, n: int
) -> None:
    dropped.setdefault(f"{key[0]}/{key[1]}", {})[stage] = n


def score_grid(
    cfg: ScoreConfig,
    forecasts: Sequence[pl.DataFrame],
    truth_hourly: pl.DataFrame,
    levels: Mapping[str, float],
) -> ScoreRun:
    """Score every (source, model) whose native step fits ``cfg.grid_hours``."""
    models = cfg.models or {}
    truth = align.regrid_truth(truth_hourly, cfg.grid_hours, cfg.grid_origin_hours)
    dropped: dict[str, dict[str, int]] = {}
    usable: dict[FrameKey, pl.DataFrame] = {}
    for key, table in split_by_model(list(forecasts)).items():
        step = native_step_hours(table)
        if step > cfg.grid_hours:
            log.info("scoreboard.source_skipped_coarser_than_grid", key=key, step=step)
            continue
        if step == cfg.grid_hours:
            model_cfg = models.get(key[1])
            usable[key] = align.place_on_grid(
                table,
                cfg.grid_hours,
                cfg.grid_origin_hours,
                model_cfg.stamp_shift_hours if model_cfg else 0.0,
            )
        elif step == 1:
            usable[key] = align.regrid_forecast(
                table, cfg.grid_hours, cfg.grid_origin_hours
            )
        else:
            log.info("scoreboard.source_skipped_no_regrid_path", key=key, step=step)
    non_bafu = {k: v for k, v in usable.items() if k[0] != BAFU_SOURCE}
    bafu = {k: v for k, v in usable.items() if k[0] == BAFU_SOURCE}
    if not usable:
        return _empty(dropped)

    # Anchors: issue times every non-BAFU model has (BAFU's own issue times if alone).
    ref = list((non_bafu or bafu).values())
    anchors = ref[0].select(_ISSUE).unique()
    for t in ref[1:]:
        anchors = anchors.join(t.select(_ISSUE).unique(), on=_ISSUE)
    frames: dict[FrameKey, pl.DataFrame] = dict(non_bafu)
    ages: list[float] = []
    for key, table in bafu.items():
        paired = align.pair_bafu(table, anchors, max_age_hours=cfg.max_bafu_age_hours)
        n_paired = paired.select(_ISSUE).unique().height
        _count(dropped, key, "anchors_unpaired", anchors.height - n_paired)
        ages += paired.select(*_ISSUE, "age_hours").unique()["age_hours"].to_list()
        frames[key] = paired.drop("age_hours", "bafu_issue_time_utc")
    median_age = statistics.median(ages) if ages else None
    keys = next(iter(frames.values()))
    if keys.is_empty():
        return _empty(dropped)
    frames[(PERSISTENCE_SOURCE, PERSISTENCE_SOURCE)] = align.persistence_forecast(
        keys, truth_hourly, lag_hours=cfg.persistence_lag_hours
    )
    horizon = align.common_horizon_hours(
        {k: v for k, v in frames.items() if not v.is_empty()}
    )
    staged: dict[FrameKey, pl.DataFrame] = {}
    for key, frame in frames.items():
        in_horizon = align.restrict_horizon(frame, horizon)
        _count(dropped, key, "horizon", frame.height - in_horizon.height)
        with_truth = align.attach_truth(in_horizon, truth)
        _count(dropped, key, "no_truth", in_horizon.height - with_truth.height)
        staged[key] = with_truth
    frames, same = align.same_sample(staged)
    for key, n in same.items():
        _count(dropped, key, "same_sample", n)
    if any(f.is_empty() for f in frames.values()):
        return _empty(dropped)

    bad = _contaminated_issue_keys(frames, models)
    rows: list[dict[str, object]] = []
    for status in DataStatus:
        how = "semi" if status is DataStatus.CONTAMINATED else "anti"
        group = {k: v.join(bad, on=_ISSUE, how=how) for k, v in frames.items()}
        if any(f.is_empty() for f in group.values()):
            continue
        n_events = _independent_events(cfg, group, truth, truth_hourly, levels)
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


def assert_levels_precede_issues(
    levels: pl.DataFrame, forecasts: Sequence[pl.DataFrame]
) -> None:
    """Refuse event levels whose record reaches the first forecast issue time."""
    issues: list[datetime] = [
        t["issue_time_utc"].min()  # type: ignore[misc]
        for t in forecasts
        if not t.is_empty()
    ]
    if "record_end" not in levels.columns:
        raise LevelLeakageError("levels file has no record_end: regenerate it")
    if not issues or levels.is_empty():
        return
    first_issue = min(issues)
    leaking = levels.filter(pl.col("record_end") >= first_issue)
    if not leaking.is_empty():
        raise LevelLeakageError(
            f"event levels for {leaking['station_code'].unique().to_list()} use record "
            f"up to {leaking['record_end'].max()}, not before the first issue time "
            f"{first_issue}"
        )


class LevelLeakageError(ValueError):
    pass
