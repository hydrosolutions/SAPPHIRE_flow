"""Pure logic for the Plan 800 M3 offline sub-daily evaluation.

Only numpy and polars, so the same file runs in the SAP3 worker image (extractor)
and in the aquacast venv (runner). Time stamps follow the repository convention:
hourly ICON and BAFU values are stamped at the END of their interval, aquacast
3-hourly steps at their START (bin starting ``t`` holds hourly values ``t+1h``,
``t+2h``, ``t+3h``), and the scoreboard long table at the END (``start + 3 h``).
A daily value belongs to the day of its end stamp (``D 00:00`` to ``D 23:00``
is fixed-CET day ``D``, which aquacast stamps ``D 00:00 UTC``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum

import numpy as np
import polars as pl

TS = pl.Datetime("us", "UTC")
STEP_H = 3
STEP = timedelta(hours=STEP_H)
PAST_STEPS = 56
FUTURE_STEPS = 24
PAST_DAYS = 210
FUTURE_DAYS = 4
CYCLE_H = 6
MAX_STITCH_LEAD_H = 12
MM_TO_M3S_DIVISOR = 3.6 * STEP_H  # x[mm/step] * A[km2] / 10.8 = Q[m3/s]

STATIC_FEATURES: list[str] = [
    "area",
    "slope",
    "stream_gradient",
    "lake_fraction",
    "air_temperature",
    "precip_annual",
    "pet_annual",
    "aet_annual",
    "aridity_index",
    "climate_moisture_index",
    "snow_cover",
    "snow_cover_max",
    "glacier_fraction",
    "cropland_fraction",
    "pasture_fraction",
    "clay_fraction",
    "silt_fraction",
    "sand_fraction",
    "soil_organic_carbon",
    "soil_water_content",
    "karst_fraction",
    "irrigated_fraction",
    "p_mean",
    "frac_snow",
    "high_prec_freq",
    "high_prec_dur",
    "low_prec_freq",
    "low_prec_dur",
] + [f"glc_pc_s{i:02d}" for i in range(1, 23)]


class DropReason(Enum):
    OK = "ok"
    LOOKBACK_BEFORE_ARCHIVE = "lookback_before_archive"
    ISSUING_CYCLE_MISSING = "issuing_cycle_missing"
    PAST_WEATHER_GAP = "past_weather_gap"
    PAST_TRUTH_GAP = "past_truth_gap"
    DAILY_PAST_WEATHER_GAP = "daily_past_weather_gap"
    DAILY_PAST_TRUTH_GAP = "daily_past_truth_gap"
    FUTURE_GAP = "future_gap"
    DAILY_FUTURE_GAP = "daily_future_gap"


def mm_per_step_to_m3s(mm: np.ndarray, area_km2: float) -> np.ndarray:
    """3-hourly depth (mm per step) to mean discharge in m3/s over the step."""
    return mm * area_km2 / MM_TO_M3S_DIVISOR


def m3s_to_mm_per_step(q: np.ndarray, area_km2: float) -> np.ndarray:
    return q * MM_TO_M3S_DIVISOR / area_km2


def m3s_to_mm_per_day(q: np.ndarray, area_km2: float) -> np.ndarray:
    return q * 86.4 / area_km2


def bin_starts_before(issue: datetime, n: int = PAST_STEPS) -> list[datetime]:
    """Start stamps of the ``n`` past steps: the last one ends at the issue."""
    return [issue - STEP * k for k in range(n, 0, -1)]


def bin_starts_from(issue: datetime, n: int = FUTURE_STEPS) -> list[datetime]:
    """Horizon 1 starts at the issue stamp."""
    return [issue + STEP * k for k in range(n)]


def stitch_past_hourly(
    hourly: pl.DataFrame, max_lead_h: int = MAX_STITCH_LEAD_H
) -> pl.DataFrame:
    """Keep, per valid hour, the value of the freshest earlier cycle that covers it.

    ``hourly``: columns ``cycle_time``, ``valid_time`` (end stamp), ``precip``,
    ``t2m``. Lead 0 is never used (precipitation there is zero by construction).
    Leads above ``max_lead_h`` are not used: an hour with no cycle inside that
    reach stays a gap and is never filled. Output keeps the cycle for the audit.
    """
    lead_s = (pl.col("valid_time") - pl.col("cycle_time")).dt.total_seconds()
    return (
        hourly.filter((lead_s >= 3600) & (lead_s <= max_lead_h * 3600))
        .sort("valid_time", "cycle_time")
        .group_by("valid_time", maintain_order=True)
        .last()
        .select("cycle_time", "valid_time", "precip", "t2m")
        .sort("valid_time")
    )


def bin_hourly_to_3h(frame: pl.DataFrame, by: list[str]) -> pl.DataFrame:
    """End-stamped hourly ``valid_time``/``precip``/``t2m`` to 3-hourly start stamps.

    Precipitation is summed, T2m averaged; a bin with any missing hour is null in
    that column (never partial). Output columns: ``by``, ``start``, ``precip``, ``t2m``.
    """
    start = (pl.col("valid_time") - pl.duration(hours=1)).dt.truncate(f"{STEP_H}h")
    return (
        frame.with_columns(start.alias("start"))
        .group_by([*by, "start"])
        .agg(
            pl.when(pl.col("precip").is_not_null().sum() == STEP_H)
            .then(pl.col("precip").sum())
            .alias("precip"),
            pl.when(pl.col("t2m").is_not_null().sum() == STEP_H)
            .then(pl.col("t2m").mean())
            .alias("t2m"),
            pl.len().alias("_n"),
        )
        .filter(pl.col("_n") == STEP_H)
        .drop("_n")
        .sort([*by, "start"])
    )


def bin_truth_to_3h(truth: pl.DataFrame) -> pl.DataFrame:
    """End-stamped hourly truth (``station_code``, ``valid_time_utc``, ``truth``)
    to start-stamped 3-hourly means; incomplete blocks are dropped."""
    start = (pl.col("valid_time_utc") - pl.duration(hours=1)).dt.truncate(f"{STEP_H}h")
    return (
        truth.filter(pl.col("truth").is_not_null() & pl.col("truth").is_finite())
        .with_columns(start.alias("start"))
        .group_by("station_code", "start")
        .agg(pl.col("truth").mean().alias("q_m3s"), pl.len().alias("_n"))
        .filter(pl.col("_n") == STEP_H)
        .drop("_n")
        .sort("station_code", "start")
    )


def bin_to_cet_days(
    frame: pl.DataFrame,
    by: list[str],
    *,
    time_col: str = "valid_time",
    min_hours: int = 24,
) -> pl.DataFrame:
    """Hourly end-stamped values to fixed-CET days stamped ``D 00:00 UTC``.

    ``frame`` columns: ``by``, ``time_col``, plus any of ``precip`` (summed),
    ``t2m`` and ``q`` (averaged). Precipitation needs all 24 hours (a short sum is
    biased low); the averaged columns need ``min_hours`` non-null hours, else null.
    """
    day = pl.col(time_col).dt.truncate("1d").alias("day")
    aggs: list[pl.Expr] = []
    if "precip" in frame.columns:
        aggs.append(
            pl.when(pl.col("precip").is_not_null().sum() == 24)
            .then(pl.col("precip").sum())
            .alias("precip")
        )
    for col in ("t2m", "q"):
        if col in frame.columns:
            aggs.append(
                pl.when(pl.col(col).is_not_null().sum() >= min_hours)
                .then(pl.col(col).mean())
                .alias(col)
            )
    return (
        frame.with_columns(day)
        .group_by([*by, "day"])
        .agg(*aggs, pl.len().alias("_n"))
        .filter(pl.col("_n") >= min_hours)
        .drop("_n")
        .sort([*by, "day"])
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class IssueCoverage:
    lookback_in_archive: bool
    issuing_cycle: bool
    past_weather: bool
    past_truth: bool
    daily_past_weather: bool
    daily_past_truth: bool
    future: bool
    daily_future: bool


def drop_reason(cov: IssueCoverage) -> DropReason:
    """First failing requirement, in a fixed order (the log names one reason)."""
    checks = (
        (cov.lookback_in_archive, DropReason.LOOKBACK_BEFORE_ARCHIVE),
        (cov.issuing_cycle, DropReason.ISSUING_CYCLE_MISSING),
        (cov.past_weather, DropReason.PAST_WEATHER_GAP),
        (cov.past_truth, DropReason.PAST_TRUTH_GAP),
        (cov.daily_past_weather, DropReason.DAILY_PAST_WEATHER_GAP),
        (cov.daily_past_truth, DropReason.DAILY_PAST_TRUTH_GAP),
        (cov.future, DropReason.FUTURE_GAP),
        (cov.daily_future, DropReason.DAILY_FUTURE_GAP),
    )
    return next((reason for ok, reason in checks if not ok), DropReason.OK)


def covers(have: set[datetime], needed: list[datetime]) -> bool:
    return all(t in have for t in needed)


def day_starts_before(issue: datetime, n: int = PAST_DAYS) -> list[datetime]:
    """Days ``D-n`` .. ``D-1`` (UTC-midnight stamps) before the issue date ``D``."""
    day0 = issue.replace(hour=0, minute=0, second=0, microsecond=0)
    return [day0 - timedelta(days=k) for k in range(n, 0, -1)]


def day_starts_from(issue: datetime, n: int = FUTURE_DAYS) -> list[datetime]:
    day0 = issue.replace(hour=0, minute=0, second=0, microsecond=0)
    return [day0 + timedelta(days=k) for k in range(n)]


def pool_member_quantiles(member_q: np.ndarray, levels: np.ndarray) -> np.ndarray:
    """Equal-weight mixture of member predictive distributions.

    ``member_q``: ``(members, steps, K)`` quantiles on a dense, equal-spaced grid;
    every member contributes K equally likely points, so pooling the points and
    taking empirical quantiles at ``levels`` is the mixture quantile function.
    Returns ``(steps, len(levels))``."""
    members, steps, k = member_q.shape
    pooled = np.moveaxis(member_q, 0, 1).reshape(steps, members * k)
    return np.quantile(pooled, levels, axis=1).T


def quantile_at(
    q: np.ndarray, grid: np.ndarray, levels: tuple[float, ...]
) -> np.ndarray:
    """Interpolate quantile curves ``q`` (``(..., K)`` on ``grid``) at ``levels``."""
    flat = q.reshape(-1, q.shape[-1])
    out = np.stack([np.interp(levels, grid, row) for row in flat])
    return out.reshape(*q.shape[:-1], len(levels))


def dense_levels(k: int = 99) -> np.ndarray:
    """Equal-spaced probability grid 0.01 .. 0.99 for ``k`` = 99."""
    return np.linspace(0.01, 0.99, k)


def long_rows(
    *,
    model: str,
    station_code: str,
    issue: datetime,
    start_stamps: list[datetime],
    q25: np.ndarray,
    q50: np.ndarray,
    q75: np.ndarray,
    q_min: np.ndarray,
    q_max: np.ndarray,
    source: str = "m3",
) -> pl.DataFrame:
    """Scoreboard long-table rows (Plan 804 schema); valid time = end stamp."""
    valid = [t + STEP for t in start_stamps]
    return pl.DataFrame(
        {
            "source": source,
            "model": model,
            "station_code": station_code,
            "issue_time_utc": [issue] * len(valid),
            "valid_time_utc": valid,
            "q25": q25,
            "q50": q50,
            "q75": q75,
            "q_min": q_min,
            "q_max": q_max,
        }
    ).with_columns(
        pl.col("issue_time_utc").cast(TS),
        pl.col("valid_time_utc").cast(TS),
        (
            (pl.col("valid_time_utc") - pl.col("issue_time_utc")).dt.total_seconds()
            / 3600.0
        ).alias("lead_hours"),
    )


def seam_diagnostics(hourly: pl.DataFrame, issue: datetime) -> dict[str, float | None]:
    """Train/serve diagnostic at the seam: how much the stitched past (cycle
    ``issue-6h``, leads 1 to 6) differs from the next older cycle (``issue-12h``,
    leads 7 to 12) over the same six hours ``(issue-6h, issue]``.

    ``hourly``: ``cycle_time``, ``valid_time`` (end), ``precip``, ``t2m`` (control
    member). Returns summed precipitation of each and the mean T2m difference
    (fresh minus older); ``None`` where either cycle is absent."""
    six = timedelta(hours=6)
    hours = (pl.col("valid_time") > issue - six) & (pl.col("valid_time") <= issue)

    def _cycle(cycle: datetime) -> pl.DataFrame:
        return hourly.filter((pl.col("cycle_time") == cycle) & hours).sort("valid_time")

    fresh, older = _cycle(issue - six), _cycle(issue - 2 * six)
    if fresh.height != 6 or older.height != 6:
        return {"precip_fresh_mm": None, "precip_older_mm": None, "t2m_diff_c": None}
    return {
        "precip_fresh_mm": float(fresh["precip"].sum()),
        "precip_older_mm": float(older["precip"].sum()),
        "t2m_diff_c": float((fresh["t2m"] - older["t2m"]).mean()),  # type: ignore[arg-type]
    }
