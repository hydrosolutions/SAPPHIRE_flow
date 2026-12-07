"""Preliminary runoff return levels from qualified daily-discharge records."""

from __future__ import annotations

import calendar
import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

import numpy as np

from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import AggregationMethod, QcStatus
from sapphire_flow.types.hindcast_inputs import HistoricalSampling

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date
    from zoneinfo import ZoneInfo

    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.hindcast_inputs import HistoricalSourcePeriod
    from sapphire_flow.types.observation import Observation


@dataclass(frozen=True, kw_only=True, slots=True)
class FiveYearRunoff:
    discharge_m3s: float
    years: tuple[int, ...]


def estimate_five_year_runoff(
    annual_maxima: Mapping[int, float],
) -> FiveYearRunoff:
    """Estimate the 20% annual exceedance level with Weibull plotting positions.

    The caller supplies one maximum daily mean per qualified calendar year.
    Four values are the mathematical minimum for this plotting position.
    Operational record-length and coverage decisions belong to qualification.
    """
    if len(annual_maxima) < 4:
        raise ValueError(
            "five-year runoff estimation requires at least four annual maxima"
        )
    if any(not math.isfinite(value) or value < 0 for value in annual_maxima.values()):
        raise ValueError("annual runoff maxima must be finite and non-negative")
    return FiveYearRunoff(
        discharge_m3s=float(
            np.quantile(list(annual_maxima.values()), 0.8, method="weibull")
        ),
        years=tuple(sorted(annual_maxima)),
    )


def complete_daily_annual_maxima(
    observations: Sequence[Observation],
    source: HistoricalSourcePeriod,
    calendar_timezone: ZoneInfo,
    now: UtcDatetime,
) -> dict[int, float]:
    if (
        source.parameter != "discharge"
        or source.sampling is not HistoricalSampling.INTERVAL
        or source.period.grid.step != timedelta(days=1)
        or source.period.aggregation is not AggregationMethod.MEAN
    ):
        raise ValueError("runoff archive requires declared daily mean discharge")

    days_by_year: dict[int, dict[date, set[float]]] = defaultdict(dict)
    for observation in observations:
        value = observation.value
        if (
            (observation.station_id, observation.source.value, observation.parameter)
            != source.key
            or observation.qc_status is not QcStatus.QC_PASSED
            or value is None
            or not math.isfinite(value)
            or value < 0
        ):
            continue
        label = ensure_utc(observation.timestamp + source.stored_label_shift)
        if source.period.grid.floor(label) != label:
            continue
        start, end = source.period.bounds(label)
        if end <= now:
            day = start.astimezone(calendar_timezone).date()
            days_by_year[day.year].setdefault(day, set()).add(value)

    return {
        year: max(max(values) for values in days.values())
        for year, days in days_by_year.items()
        if len(days) == 365 + calendar.isleap(year)
        and all(len(values) == 1 for values in days.values())
    }
