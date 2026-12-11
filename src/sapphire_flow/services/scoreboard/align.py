"""Alignment, pairing, persistence (Plan 804 T3). Pure functions on polars frames.

Truth frame columns: ``station_code, valid_time_utc, truth`` (hourly mean over
(t-1h, t], stamped t; T1 showed BAFU stamps are the interval END, so no shifting).
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, TypeVar

import polars as pl

from sapphire_flow.services.scoreboard.schema import (
    FORECAST_COLUMNS,
    PERSISTENCE_SOURCE,
    TS,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

K = TypeVar("K")
KEY = ["station_code", "issue_time_utc", "valid_time_utc"]
_QCOLS = ["q25", "q50", "q75", "q_min", "q_max"]


def ceil_hours(column: str, hours: int, origin_hours: int = 0) -> pl.Expr:
    """Smallest grid stamp at or after the value. Grid stamps are ``origin_hours``
    plus a multiple of ``hours`` since epoch (origin -1 with 24 h: 23:00 UTC every day,
    the end of a fixed-CET day)."""
    col = pl.col(column) - pl.duration(hours=origin_hours)
    floor = col.dt.truncate(f"{hours}h")
    ceil = pl.when(col == floor).then(floor).otherwise(floor + pl.duration(hours=hours))
    return ceil + pl.duration(hours=origin_hours)


def hourly_truth(readings: pl.DataFrame, *, min_readings: int = 5) -> pl.DataFrame:
    """10-minute readings (station_code, timestamp, value) to hourly means.

    A reading at ``s`` belongs to the hour ending at ``ceil(s, 1h)``. Hours with
    fewer than ``min_readings`` readings are missing and omitted, never filled.
    """
    return (
        readings.filter(pl.col("value").is_not_null() & pl.col("value").is_finite())
        .with_columns(pl.col("timestamp").cast(TS))
        .with_columns(ceil_hours("timestamp", 1).alias("valid_time_utc"))
        .group_by("station_code", "valid_time_utc")
        .agg(pl.col("value").mean().alias("truth"), pl.len().alias("n_readings"))
        .filter(pl.col("n_readings") >= min_readings)
        .sort("station_code", "valid_time_utc")
        .select("station_code", "valid_time_utc", "truth")
    )


def regrid_truth(
    truth: pl.DataFrame, step_hours: int, origin_hours: int = 0
) -> pl.DataFrame:
    """Average hourly truth into blocks of ``step_hours`` stamped at the block end.

    A block with any missing hour is dropped.
    """
    if step_hours == 1:
        return truth
    return (
        truth.with_columns(
            ceil_hours("valid_time_utc", step_hours, origin_hours).alias("_end")
        )
        .group_by("station_code", "_end")
        .agg(pl.col("truth").mean(), pl.len().alias("_n"))
        .filter(pl.col("_n") == step_hours)
        .rename({"_end": "valid_time_utc"})
        .sort("station_code", "valid_time_utc")
        .select("station_code", "valid_time_utc", "truth")
    )


def regrid_forecast(
    fc: pl.DataFrame, step_hours: int, origin_hours: int = 0
) -> pl.DataFrame:
    """Average an HOURLY forecast table into end-stamped blocks (labelled approximation:
    the mean of quantiles is not the quantile of the mean).

    A block is kept only if every hour is present and the block starts at or after
    the issue time; the lead is recomputed from the block end. Tables whose own step
    equals the grid step are not averaged: use ``place_on_grid``.
    """
    if step_hours == 1:
        return fc
    group = ["source", "model", "station_code", "issue_time_utc", "_end"]
    block = pl.duration(hours=step_hours)
    out = (
        fc.with_columns(
            ceil_hours("valid_time_utc", step_hours, origin_hours).alias("_end")
        )
        .group_by(group)
        .agg(*(pl.col(c).mean() for c in _QCOLS), pl.len().alias("_n"))
        .filter(pl.col("_n") == step_hours)
        .filter(pl.col("_end") - block >= pl.col("issue_time_utc"))
        .rename({"_end": "valid_time_utc"})
        .with_columns(
            (
                (pl.col("valid_time_utc") - pl.col("issue_time_utc")).dt.total_seconds()
                / 3600.0
            )
            .cast(pl.Float64)
            .alias("lead_hours")
        )
    )
    return out.select(list(FORECAST_COLUMNS)).sort(KEY)


def place_on_grid(
    fc: pl.DataFrame, step_hours: int, origin_hours: int = 0, shift_hours: float = 0.0
) -> pl.DataFrame:
    """Use a table whose own step equals the grid step as it is, after moving its
    valid times by ``shift_hours`` onto the grid's end stamps (a daily model that labels
    CET day D as D 00:00 UTC needs +23 h). Raises if any stamp is then off the grid;
    the lead is recomputed from the shifted stamp. A block that starts before the issue
    time is dropped, as in ``regrid_forecast``. An hourly grid needs no placement."""
    if step_hours == 1:
        return fc
    shifted = fc.with_columns(
        (pl.col("valid_time_utc") + pl.duration(seconds=int(shift_hours * 3600))).alias(
            "valid_time_utc"
        )
    )
    off = shifted.filter(
        pl.col("valid_time_utc")
        != ceil_hours("valid_time_utc", step_hours, origin_hours)
    )
    if not off.is_empty():
        raise ValueError(
            f"{off.height} valid times are not on the {step_hours} h grid with origin "
            f"{origin_hours} h after a shift of {shift_hours} h; set stamp_shift_hours "
            "for this model"
        )
    return (
        shifted.filter(
            pl.col("valid_time_utc") - pl.duration(hours=step_hours)
            >= pl.col("issue_time_utc")
        )
        .with_columns(
            (
                (pl.col("valid_time_utc") - pl.col("issue_time_utc")).dt.total_seconds()
                / 3600.0
            )
            .cast(pl.Float64)
            .alias("lead_hours")
        )
        .select(list(FORECAST_COLUMNS))
        .sort(KEY)
    )


def last_truth_at_issue(
    issues: pl.DataFrame,
    truth: pl.DataFrame,
    *,
    lag_hours: float = 2.0,
    max_staleness_hours: float = 24.0,
) -> pl.DataFrame:
    """Per (station_code, issue_time_utc): the last hourly truth ending at least
    ``lag_hours`` before the issue time, if not older than ``max_staleness_hours``
    beyond that cut-off. Columns: station_code, issue_time_utc, last_truth."""
    left = (
        issues.select("station_code", "issue_time_utc")
        .unique()
        .with_columns(
            (
                pl.col("issue_time_utc") - pl.duration(seconds=int(lag_hours * 3600))
            ).alias("_cut")
        )
        .sort("_cut")
    )
    right = truth.sort("valid_time_utc").rename({"valid_time_utc": "_truth_time"})
    joined = left.join_asof(
        right.with_columns(pl.col("_truth_time").alias("_t")),
        left_on="_cut",
        right_on="_truth_time",
        by="station_code",
        strategy="backward",
        check_sortedness=False,
    )
    stale = pl.col("_cut") - pl.col("_t") > pl.duration(
        seconds=int(max_staleness_hours * 3600)
    )
    return joined.with_columns(
        pl.when(stale).then(None).otherwise(pl.col("truth")).alias("last_truth")
    ).select("station_code", "issue_time_utc", "last_truth")


def persistence_forecast(
    keys: pl.DataFrame,
    truth: pl.DataFrame,
    *,
    lag_hours: float = 2.0,
    max_staleness_hours: float = 24.0,
) -> pl.DataFrame:
    """Flat forecast of the last lagged truth over (station, issue, valid) keys."""
    last = last_truth_at_issue(
        keys, truth, lag_hours=lag_hours, max_staleness_hours=max_staleness_hours
    )
    out = (
        keys.select(KEY)
        .join(last, on=["station_code", "issue_time_utc"], how="left")
        .filter(pl.col("last_truth").is_not_null())
        .with_columns(
            pl.lit(PERSISTENCE_SOURCE).alias("source"),
            pl.lit(PERSISTENCE_SOURCE).alias("model"),
            pl.col("last_truth").alias("q50"),
            pl.col("last_truth").alias("q25"),
            pl.col("last_truth").alias("q75"),
            pl.col("last_truth").alias("q_min"),
            pl.col("last_truth").alias("q_max"),
            (
                (pl.col("valid_time_utc") - pl.col("issue_time_utc")).dt.total_seconds()
                / 3600.0
            )
            .cast(pl.Float64)
            .alias("lead_hours"),
        )
    )
    return out.select(list(FORECAST_COLUMNS))


def pair_bafu(
    bafu: pl.DataFrame,
    anchors: pl.DataFrame,
    *,
    max_age_hours: float = 6.0,
) -> pl.DataFrame:
    """Re-label BAFU runs onto model issue times (``anchors``).

    Each anchor takes the newest BAFU run issued at or before it, at most
    ``max_age_hours`` older; otherwise the anchor is dropped. Leads count from it
    (BAFU lead is longer by the age); rows at or before the anchor are removed.
    Adds ``age_hours`` and ``bafu_issue_time_utc``.
    """
    runs = (
        bafu.select(
            "station_code", pl.col("issue_time_utc").alias("bafu_issue_time_utc")
        )
        .unique()
        .sort("bafu_issue_time_utc")
    )
    left = (
        anchors.select("station_code", "issue_time_utc").unique().sort("issue_time_utc")
    )
    matched = left.join_asof(
        runs.with_columns(pl.col("bafu_issue_time_utc").alias("_r")),
        left_on="issue_time_utc",
        right_on="bafu_issue_time_utc",
        by="station_code",
        strategy="backward",
        check_sortedness=False,
        tolerance=timedelta(hours=max_age_hours),
    ).filter(pl.col("_r").is_not_null())
    out = (
        matched.select("station_code", "issue_time_utc", "bafu_issue_time_utc")
        .join(
            bafu.rename({"issue_time_utc": "bafu_issue_time_utc"}).drop("lead_hours"),
            on=["station_code", "bafu_issue_time_utc"],
        )
        .with_columns(
            (
                (
                    pl.col("issue_time_utc") - pl.col("bafu_issue_time_utc")
                ).dt.total_seconds()
                / 3600.0
            )
            .cast(pl.Float64)
            .alias("age_hours"),
            (
                (pl.col("valid_time_utc") - pl.col("issue_time_utc")).dt.total_seconds()
                / 3600.0
            )
            .cast(pl.Float64)
            .alias("lead_hours"),
        )
        .filter(pl.col("lead_hours") > 0)
    )
    return out.select([*FORECAST_COLUMNS, "age_hours", "bafu_issue_time_utc"]).sort(KEY)


def common_horizon_hours(frames: Mapping[K, pl.DataFrame]) -> float:
    """Shortest horizon (max lead) among the compared sources."""
    if not frames:
        raise ValueError("no sources to compare")
    return min(float(f["lead_hours"].max()) for f in frames.values())  # type: ignore[arg-type]


def restrict_horizon(fc: pl.DataFrame, horizon_hours: float) -> pl.DataFrame:
    return fc.filter(
        (pl.col("lead_hours") > 0) & (pl.col("lead_hours") <= horizon_hours)
    )


def same_sample(
    frames: Mapping[K, pl.DataFrame],
) -> tuple[dict[K, pl.DataFrame], dict[K, int]]:
    """Keep only (station, issue, valid) keys present in every frame.

    Returns the restricted frames and the number of rows dropped per source.
    """
    names = list(frames)
    keys = frames[names[0]].select(KEY).unique()
    for name in names[1:]:
        keys = keys.join(frames[name].select(KEY).unique(), on=KEY, how="inner")
    out = {n: frames[n].join(keys, on=KEY, how="inner") for n in names}
    dropped = {n: frames[n].height - out[n].height for n in names}
    return out, dropped


def attach_truth(fc: pl.DataFrame, truth: pl.DataFrame) -> pl.DataFrame:
    """Inner-join truth on (station, valid time); rows without truth are dropped."""
    return fc.join(truth, on=["station_code", "valid_time_utc"], how="inner")
