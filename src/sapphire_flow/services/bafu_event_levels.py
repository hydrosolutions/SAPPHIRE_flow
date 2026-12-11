"""Per-gauge event levels from the BAFU hourly archive (Plan 802 T3).

Reads the parquet archive written by `bafu_hourly`, moves the stamps from the
bulk files' interval-START convention to the end-stamp convention of Plan 804
(value stamped t is the mean over (t-1h, t]), and computes the 95th percentile
of the record strictly before a cut-off on the hourly, 3-hourly and daily grids.

The levels table has the columns `station_code, grid_hours, level_m3s,
window_start, record_end` that `scoreboard score --levels` reads, plus
`record_years, valid_share, n_values`. The long hourly truth table
(`station_code, valid_time_utc, truth`, end-stamped) can also feed
`scoreboard extract levels --truth`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import polars as pl

from sapphire_flow.services.bafu_hourly import station_year_path

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime
    from pathlib import Path

GRID_HOURS: Final = (1, 3, 24)
MIN_YEARS: Final = 5.0
MIN_VALID_SHARE: Final = 0.8
QUANTILE: Final = 0.95
HOURS_PER_YEAR: Final = 24.0 * 365.25
TS: Final = pl.Datetime("us", "UTC")

LEVEL_SCHEMA: Final = {
    "station_code": pl.String,
    "grid_hours": pl.Int64,
    "level_m3s": pl.Float64,
    "window_start": TS,
    "record_end": TS,
    "record_years": pl.Float64,
    "valid_share": pl.Float64,
    "n_values": pl.Int64,
}


@dataclass(frozen=True, kw_only=True, slots=True)
class ExcludedGauge:
    station_code: str
    reason: str
    record_years: float
    valid_share: float
    grid_hours: int | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class EventLevels:
    table: pl.DataFrame
    excluded: tuple[ExcludedGauge, ...]


def load_hourly_truth(out_dir: Path, station_nos: Iterable[int]) -> pl.DataFrame:
    """Valid hourly values, end-stamped: `station_code, valid_time_utc, truth`."""
    frames: list[pl.DataFrame] = []
    for station in sorted(set(station_nos)):
        files = sorted(station_year_path(out_dir, station, 0).parent.glob("*.parquet"))
        frames.extend(
            pl.read_parquet(f, columns=["station_no", "raw_timestamp_utc", "value_m3s"])
            for f in files
        )
    if not frames:
        return _empty_truth()
    return (
        pl.concat(frames)
        .filter(pl.col("value_m3s").is_not_null())
        .with_columns(
            pl.col("raw_timestamp_utc")
            .str.to_datetime(time_zone="UTC", time_unit="us")
            .alias("_start")
        )
        .select(
            pl.col("station_no").cast(pl.String).alias("station_code"),
            (pl.col("_start") + pl.duration(hours=1)).alias("valid_time_utc"),
            pl.col("value_m3s").alias("truth"),
        )
        .unique(subset=["station_code", "valid_time_utc"])
        .sort("station_code", "valid_time_utc")
    )


def _empty_truth() -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "station_code": pl.String,
            "valid_time_utc": TS,
            "truth": pl.Float64,
        }
    )


def regrid(truth: pl.DataFrame, step_hours: int) -> pl.DataFrame:
    """Mean over blocks of `step_hours` stamped at the block end (UTC-aligned).

    Block ending at t holds stamps t-(step-1)h ... t. A block with a missing
    hour is dropped. Same rule as the scoreboard's `regrid_truth`.
    """
    if step_hours == 1:
        return truth
    col = pl.col("valid_time_utc")
    floor = col.dt.truncate(f"{step_hours}h")
    end = (
        pl.when(col == floor)
        .then(floor)
        .otherwise(floor + pl.duration(hours=step_hours))
    )
    return (
        truth.with_columns(end.alias("_end"))
        .group_by("station_code", "_end")
        .agg(pl.col("truth").mean(), pl.len().alias("_n"))
        .filter(pl.col("_n") == step_hours)
        .rename({"_end": "valid_time_utc"})
        .sort("station_code", "valid_time_utc")
        .select("station_code", "valid_time_utc", "truth")
    )


def _record_stats(pre: pl.DataFrame) -> pl.DataFrame:
    return (
        pre.group_by("station_code")
        .agg(
            pl.len().alias("n_hours"),
            pl.col("valid_time_utc").min().alias("first"),
            pl.col("valid_time_utc").max().alias("last"),
        )
        .with_columns(
            (pl.col("n_hours") / HOURS_PER_YEAR).alias("record_years"),
            (
                pl.col("n_hours")
                / (((pl.col("last") - pl.col("first")).dt.total_hours()) + 1)
            ).alias("valid_share"),
        )
    )


def compute_event_levels(
    hourly: pl.DataFrame,
    *,
    station_codes: Iterable[str],
    cutoff: datetime,
    min_years: float = MIN_YEARS,
    min_valid_share: float = MIN_VALID_SHARE,
    grids: tuple[int, ...] = GRID_HOURS,
) -> EventLevels:
    """P95 per gauge and grid of the record strictly before `cutoff` (end stamps).

    Eligibility (once per gauge, on the hourly record): at least `min_years` of
    valid hours and a valid share of at least `min_valid_share` of the hours between
    the first and last valid stamp. Gauges failing it are listed, not scored.
    """
    pre = hourly.filter(pl.col("valid_time_utc") < cutoff)
    stats = {r["station_code"]: r for r in _record_stats(pre).iter_rows(named=True)}
    excluded: list[ExcludedGauge] = []
    eligible: list[str] = []
    for code in sorted(set(station_codes)):
        row = stats.get(code)
        if row is None:
            excluded.append(
                ExcludedGauge(
                    station_code=code,
                    reason="no valid hours before the cutoff",
                    record_years=0.0,
                    valid_share=0.0,
                )
            )
            continue
        years, share = float(row["record_years"]), float(row["valid_share"])
        reason = (
            f"record {years:.2f} y < {min_years:g} y"
            if years < min_years
            else f"valid share {share:.2f} < {min_valid_share:g}"
            if share < min_valid_share
            else None
        )
        if reason:
            excluded.append(
                ExcludedGauge(
                    station_code=code,
                    reason=reason,
                    record_years=years,
                    valid_share=share,
                )
            )
        else:
            eligible.append(code)

    parts: list[pl.DataFrame] = []
    for grid in grids:
        gridded = regrid(pre.filter(pl.col("station_code").is_in(eligible)), grid)
        found = (
            gridded.group_by("station_code")
            .agg(
                pl.col("truth").quantile(QUANTILE, "linear").alias("level_m3s"),
                pl.col("valid_time_utc").max().alias("record_end"),
                pl.len().alias("n_values"),
            )
            .with_columns(
                (pl.col("n_values") * grid / HOURS_PER_YEAR).alias("_grid_years")
            )
        )
        short = found.filter(pl.col("_grid_years") < min_years)
        short_codes = set(short["station_code"].to_list())
        excluded.extend(
            ExcludedGauge(
                station_code=code,
                reason=f"grid {grid} h covers < {min_years:g} y (complete blocks)",
                record_years=float(stats[code]["record_years"]),
                valid_share=float(stats[code]["valid_share"]),
                grid_hours=grid,
            )
            for code in sorted(
                short_codes | (set(eligible) - set(found["station_code"].to_list()))
            )
        )
        found = found.filter(pl.col("_grid_years") >= min_years).drop("_grid_years")
        parts.append(
            found.with_columns(
                pl.lit(grid, dtype=pl.Int64).alias("grid_hours"),
                pl.lit(cutoff).cast(TS).alias("window_start"),
                pl.col("station_code")
                .replace_strict(
                    {c: float(stats[c]["record_years"]) for c in eligible},
                    return_dtype=pl.Float64,
                )
                .alias("record_years"),
                pl.col("station_code")
                .replace_strict(
                    {c: float(stats[c]["valid_share"]) for c in eligible},
                    return_dtype=pl.Float64,
                )
                .alias("valid_share"),
                pl.col("n_values").cast(pl.Int64),
            )
        )
    table = (
        pl.concat(parts).select(list(LEVEL_SCHEMA)).cast(LEVEL_SCHEMA)  # type: ignore[arg-type]
        if parts
        else pl.DataFrame(schema=LEVEL_SCHEMA)
    ).sort("grid_hours", "station_code")
    return EventLevels(table=table, excluded=tuple(excluded))
