"""Pure helpers for sub-daily input assembly (Plan 805 A4a).

Stamp convention: hourly ICON and BAFU values are stamped at the END of their
interval; model grids (3 h bins, fixed-CET days) are stamped at their START.
``end_to_start`` is the single conversion. Logic mirrors ``scripts/m3_core.py``
(copied, not shared, until the Track B runner is retired).

A CET day is stamped at its bucket START (D-1 23:00 UTC), whereas the M3
script and aquacast label it "D 00:00 UTC": the caller relabels explicitly.
NaN is not null, so a NaN value counts as present (and poisons a sum).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

import polars as pl

from sapphire_flow.services.operational_inputs import (
    _freshest_control_points,  # pyright: ignore[reportPrivateUsage]
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import AggregationMethod
from sapphire_flow.types.time_grid import TimeGrid

if TYPE_CHECKING:
    from collections.abc import Mapping

    from sapphire_flow.types.weather import WeatherForecastRecord

HOUR = timedelta(hours=1)
MAX_STITCH_LEAD = timedelta(hours=12)
THREE_HOUR_GRID = TimeGrid(step=timedelta(hours=3), phase=timedelta(0))
# Fixed UTC+1 day: a CET day starts at 23:00 UTC of the previous day.
CET_DAY_GRID = TimeGrid(step=timedelta(days=1), phase=timedelta(hours=23))


@dataclass(frozen=True, kw_only=True, slots=True)
class BucketRule:
    """SUM needs every native slot of the bucket; MEAN needs ``min_slots``."""

    method: AggregationMethod
    min_slots: int | None = None

    def __post_init__(self) -> None:
        if self.method is AggregationMethod.SUM and self.min_slots is not None:
            raise ValueError("a SUM rule always needs every native slot")
        if self.method is AggregationMethod.MEAN and (
            self.min_slots is None or self.min_slots < 1
        ):
            raise ValueError("a MEAN rule needs min_slots >= 1")
        if self.method not in (AggregationMethod.SUM, AggregationMethod.MEAN):
            raise ValueError(f"unsupported bucket method {self.method}")


_PAST_SCHEMA: dict[str, pl.DataType | type[pl.DataType]] = {
    "timestamp": pl.Datetime("us", "UTC"),
    "precipitation": pl.Float64,
    "temperature": pl.Float64,
}
_SUM = BucketRule(method=AggregationMethod.SUM)
ICON_3H_RULE: dict[str, BucketRule] = {
    "precipitation": _SUM,
    "temperature": BucketRule(method=AggregationMethod.MEAN, min_slots=3),
}
ICON_CET_DAY_RULE: dict[str, BucketRule] = {
    "precipitation": _SUM,
    "temperature": BucketRule(method=AggregationMethod.MEAN, min_slots=24),
}


def end_to_start(frame: pl.DataFrame, native_step: timedelta = HOUR) -> pl.DataFrame:
    """End-stamped ``timestamp`` to the start of the native interval."""
    return frame.with_columns(pl.col("timestamp") - native_step)


def complete_bucket_resample(
    frame: pl.DataFrame,
    step: timedelta,
    *,
    phase: timedelta,
    rule: Mapping[str, BucketRule],
    native_step: timedelta = HOUR,
) -> pl.DataFrame:
    """Aggregate start-stamped native slots into buckets of ``step`` whose
    boundaries sit ``phase`` after UTC midnight; stamp = bucket start.

    A column is null in a bucket that does not satisfy its rule, and a bucket
    where every column fails is absent (never a partial sum or a short mean).
    Duplicate ``timestamp`` rows are collapsed first (the last one wins), so a
    repeated slot never counts twice in a sum.
    """
    TimeGrid(step=step, phase=phase)  # validates step and phase
    if step % native_step:
        raise ValueError("step must be a whole number of native steps")
    if phase % native_step:
        raise ValueError("phase must be a whole number of native steps")
    slots = step // native_step
    too_big = [c for c, r in rule.items() if (r.min_slots or 0) > slots]
    if too_big:
        raise ValueError(f"min_slots exceeds the {slots} slots of a bucket: {too_big}")
    frame = frame.unique(subset="timestamp", keep="last", maintain_order=True)
    every = f"{int(step.total_seconds())}s"
    shift = pl.duration(seconds=int(phase.total_seconds()))
    bucket = ((pl.col("timestamp") - shift).dt.truncate(every) + shift).alias("bucket")

    aggs: list[pl.Expr] = []
    for col, r in rule.items():
        have = pl.col("timestamp").filter(pl.col(col).is_not_null()).n_unique()
        need = slots if r.min_slots is None else r.min_slots
        value = (
            pl.col(col).sum()
            if r.method is AggregationMethod.SUM
            else pl.col(col).mean()
        )
        aggs.append(pl.when(have >= need).then(value).alias(col))

    return (
        frame.with_columns(bucket)
        .group_by("bucket")
        .agg(*aggs)
        .filter(pl.any_horizontal(*(pl.col(c).is_not_null() for c in rule)))
        .rename({"bucket": "timestamp"})
        .sort("timestamp")
        .select("timestamp", *rule)
    )


def stitch_past_leg(
    records: list[WeatherForecastRecord],
    *,
    max_lead: timedelta = MAX_STITCH_LEAD,
) -> pl.DataFrame:
    """Past leg from the freshest earlier control cycle covering each valid hour.

    ``valid_time`` is the end stamp. Lead 0 is never used (``tp`` is stored
    de-accumulated, its first step has no interval) and leads above ``max_lead``
    stay a gap. Output: end-stamped wide frame with typed ``timestamp``,
    ``precipitation`` and ``temperature`` columns (null where absent, empty frame
    when nothing is covered), so it chains into ``complete_bucket_resample``.
    """
    covered = [
        r
        for r in records
        if HOUR <= ensure_utc(r.valid_time) - ensure_utc(r.cycle_time) <= max_lead
    ]
    wide: dict[object, dict[str, object]] = {}
    for (param, valid_time), value in _freshest_control_points(covered).items():
        if param in _PAST_SCHEMA:
            wide.setdefault(valid_time, {"timestamp": valid_time})[param] = value
    return pl.DataFrame(list(wide.values()), schema=_PAST_SCHEMA).sort("timestamp")
