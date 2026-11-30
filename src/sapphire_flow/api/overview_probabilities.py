# ruff: noqa: TC001, TC003 -- Pydantic resolves response annotations at runtime.
from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

from sapphire_flow.api.event_review_schemas import ReviewThresholdResponse
from sapphire_flow.api.forecast_probabilities import forecast_probabilities

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sapphire_flow.types.domain import StationThreshold
    from sapphire_flow.types.forecast import OperationalForecast


class ThresholdMaximumResponse(BaseModel):
    threshold: ReviewThresholdResponse
    probability: float | None
    lower: float | None
    upper: float | None
    valid_time: datetime | None
    support_start: datetime | None
    support_end: datetime | None
    reason: str | None
    period_count: int
    unavailable_count: int
    methods: tuple[str, ...]


class OverviewProbabilitiesResponse(BaseModel):
    availability: Literal[
        "available", "partial", "unavailable", "thresholds_not_configured"
    ]
    reason: str | None
    temporal_support: Literal["declared_period", "unknown"]
    definition: str = (
        "Maximum marginal P(stored forecast value > threshold) over remaining "
        "forecast periods; not probability of any event across the horizon. "
        "Bounds are maxima of marginal bounds. Unknown tails have no point value."
    )
    thresholds: tuple[ThresholdMaximumResponse, ...]


def overview_probabilities(
    forecast: OperationalForecast,
    thresholds: Sequence[StationThreshold],
    as_of: datetime,
) -> OverviewProbabilitiesResponse:
    source = forecast_probabilities(forecast, thresholds)
    points = [
        p
        for p in source.points
        if (p.support_end or p.valid_time + forecast.ensemble.time_step) > as_of
    ]
    missing_periods = max(
        0, forecast.ensemble.forecast_horizon_steps - len(source.points)
    )
    maxima: list[ThresholdMaximumResponse] = []
    for threshold in source.thresholds:
        values = [p.threshold_probabilities[threshold.key] for p in points]
        lows = [p.lower for p in values if p.lower is not None]
        highs = [p.upper for p in values if p.upper is not None]
        estimates = [p.probability for p in values if p.probability is not None]
        incomplete = missing_periods + sum(
            p.lower is None or p.upper is None for p in values
        )
        resolved = bool(values) and not incomplete and len(estimates) == len(values)
        winner = None
        if resolved:
            maximum = max(estimates)
            winners = [i for i, p in enumerate(values) if p.probability == maximum]
            if len(winners) == 1:
                winner = points[winners[0]]
        maxima.append(
            ThresholdMaximumResponse(
                threshold=threshold,
                probability=max(estimates) if resolved else None,
                lower=max(lows) if lows else None,
                upper=max(highs) if highs and not incomplete else None,
                valid_time=winner.valid_time if winner else None,
                support_start=winner.support_start if winner else None,
                support_end=winner.support_end if winner else None,
                reason="no_remaining_periods"
                if not values
                else "incomplete_probabilities"
                if incomplete
                else "unresolved_quantile_bounds"
                if not resolved
                else "tied_maximum"
                if winner is None
                else None,
                period_count=len(points),
                unavailable_count=incomplete,
                methods=tuple(sorted({p.method.value for p in values})),
            )
        )
    return OverviewProbabilitiesResponse(
        availability="thresholds_not_configured"
        if source.availability == "thresholds_not_configured"
        else "partial"
        if missing_periods and points
        else source.availability
        if points
        else "unavailable",
        reason=source.reason
        if points or source.availability == "thresholds_not_configured"
        else source.reason or "no_remaining_periods",
        temporal_support=source.temporal_support,
        thresholds=tuple(maxima),
    )
