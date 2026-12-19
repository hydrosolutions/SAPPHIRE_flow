# ruff: noqa: TC001, TC003 -- FastAPI/Pydantic resolve annotations at runtime.
"""Read-time `level_forecast` block (plan 2026-12-19, M5-lite, Phase 1).

level = R^-1(Q) - e on the SENSOR scale, from the stored discharge quantiles, with
the table and `e` from the matching configured provisional-rating binding. The
model input is not corrected yet, so the correction is information only.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal

import polars as pl
from fastapi import Depends
from pydantic import BaseModel, Field

from sapphire_flow.api.deps import get_deployment_config, get_stores
from sapphire_flow.api.forecast_peak_comparison import (
    ComparisonCurveStore,
    ComparisonReason,
    binding_reason,
    matching_bindings,
)
from sapphire_flow.config.deployment import DeploymentConfig
from sapphire_flow.config.provisional_rating import NativeRatingBinding
from sapphire_flow.services.level_chain import (
    AnyCorrection,
    ExtrapolationLimits,
    ForecastLevel,
    InputCorrection,
    correction_in_force,
    forecast_level,
)
from sapphire_flow.types.enums import EnsembleRepresentation, LevelForecastMode
from sapphire_flow.types.forecast import OperationalForecast
from sapphire_flow.types.rating_curve import RatingCurve
from sapphire_flow.types.rating_reference import OwnerAssumedZeroReference

DEFAULT_LEVEL_LIMITS = ExtrapolationLimits(
    above_top_m=50.0, below_bottom_discharge_fraction=0.5
)

LevelUnavailableReason = (
    ComparisonReason
    | Literal["dated_selection", "curve_expired_at_issue", "member_forecast"]
)
LevelPointStatus = Literal[
    "in_range",
    "extrapolated_above",
    "extrapolated_below",
    "beyond_limit",
    "ambiguous_plateau",
    "table_expired",
    "not_convertible",
    "member_not_available",
]
EXTRAPOLATED_NOTICE = (
    "EXTRAPOLATED: this level is above or below the rating table and is not "
    "measured; treat it with very low confidence."
)
BEYOND_LIMIT_NOTICE = "outside the configured range"
MEMBER_NOTICE = "level not available for member forecasts"


class LevelPointResponse(BaseModel):
    level_m: float | None
    status: LevelPointStatus
    metres_above_table_top: float | None = None
    above_paired_range: bool = False


class LevelTableResponse(BaseModel):
    id: str
    version: int
    valid_from: datetime
    valid_to: datetime | None


class LevelCorrectionInfoResponse(BaseModel):
    id: str
    method: str
    offset_m: float
    checked_range_top_m: float | None
    confirmed_at: datetime | None
    used_for_model_input: Literal[False] = False


class LevelForecastResponse(BaseModel):
    availability: Literal["available", "unavailable"]
    unavailable_reason: LevelUnavailableReason | None = None
    basis: Literal["daily_mean_discharge_equivalent"] = (
        "daily_mean_discharge_equivalent"
    )
    input_correction: Literal["not_corrected_yet"] = "not_corrected_yet"
    level_scale: Literal["sensor"] = "sensor"
    scale_accuracy: Literal["up_to_correction_size"] = "up_to_correction_size"
    use: Literal["not_for_warning_decisions"] = "not_for_warning_decisions"
    notice: str | None = None
    level_unit: Literal["m"] = "m"
    extrapolated: bool = Field(
        default=False, description="Any shown level is above or below the table."
    )
    extrapolated_notice: str = EXTRAPOLATED_NOTICE
    beyond_limit_notice: str = BEYOND_LIMIT_NOTICE
    table: LevelTableResponse | None = None
    gauge_offset_m: float | None = None
    correction: LevelCorrectionInfoResponse | None = None
    extrapolation_above_top_m: float
    extrapolation_below_bottom_discharge_fraction: float
    valid_times: list[datetime] = []
    levels: dict[str, list[LevelPointResponse]] = {}


def _unavailable(
    reason: LevelUnavailableReason,
    *,
    limits: ExtrapolationLimits,
    curve: RatingCurve | None = None,
) -> LevelForecastResponse:
    return LevelForecastResponse(
        availability="unavailable",
        unavailable_reason=reason,
        notice=MEMBER_NOTICE if reason == "member_forecast" else None,
        table=_table(curve),
        extrapolation_above_top_m=limits.above_top_m,
        extrapolation_below_bottom_discharge_fraction=(
            limits.below_bottom_discharge_fraction
        ),
    )


def _table(curve: RatingCurve | None) -> LevelTableResponse | None:
    return (
        None
        if curve is None
        else LevelTableResponse(
            id=str(curve.id),
            version=curve.version,
            valid_from=curve.valid_from,
            valid_to=curve.valid_to,
        )
    )


def _point(
    discharge: float,
    *,
    curve: RatingCurve,
    gauge_offset_m: float,
    correction: AnyCorrection | None,
    at: datetime,
    limits: ExtrapolationLimits,
) -> LevelPointResponse:
    if not math.isfinite(discharge):
        return LevelPointResponse(level_m=None, status="not_convertible")
    result: ForecastLevel = forecast_level(
        discharge,
        curve=curve,
        gauge_offset_m=gauge_offset_m,
        correction=correction,
        at=at,
        input_correction=InputCorrection.NOT_CORRECTED,
        limits=limits,
    )
    level = result.level_m
    if level is not None and not math.isfinite(level):
        return LevelPointResponse(level_m=None, status="not_convertible")
    return LevelPointResponse(
        level_m=level,
        status=result.status.value,  # pyright: ignore[reportArgumentType]
        metres_above_table_top=result.metres_above_table_top,
        above_paired_range=result.above_paired_range,
    )


def _correction_info(
    record: AnyCorrection | None,
) -> LevelCorrectionInfoResponse | None:
    if record is None:
        return None
    return LevelCorrectionInfoResponse(
        id=str(record.id),
        method=record.method,
        offset_m=record.offset_m,
        checked_range_top_m=record.range_max_m,
        confirmed_at=getattr(record, "confirmed_at", None),
    )


def _quantile_series(
    values: pl.DataFrame,
) -> tuple[list[datetime], dict[str, list[float]]]:
    valid_times = sorted(values["valid_time"].unique().to_list())
    series = {
        str(q): values.filter(pl.col("quantile") == q)
        .sort("valid_time")["value"]
        .to_list()
        for q in sorted(values["quantile"].unique().to_list())
    }
    return valid_times, series


class ForecastLevelReader:
    def __init__(
        self,
        *,
        mode: LevelForecastMode,
        stores: dict[str, Any],
        bindings: Sequence[NativeRatingBinding],
        limits: ExtrapolationLimits = DEFAULT_LEVEL_LIMITS,
    ) -> None:
        self.mode, self.stores, self.bindings, self.limits = (
            mode,
            stores,
            bindings,
            limits,
        )

    def read(self, forecast: OperationalForecast) -> LevelForecastResponse | None:
        if (
            self.mode is not LevelForecastMode.ON
            or forecast.ensemble.parameter != "discharge"
        ):
            return None
        station = self.stores["station_store"].fetch_station(forecast.station_id)
        matches = matching_bindings(self.bindings, station, forecast)
        if not matches:
            return None
        if len(matches) > 1:
            return _unavailable("reference_ambiguous", limits=self.limits)
        binding = matches[0]
        limits = (
            self.limits
            if binding.level_extrapolation_above_m is None
            else ExtrapolationLimits(
                above_top_m=binding.level_extrapolation_above_m,
                below_bottom_discharge_fraction=(
                    self.limits.below_bottom_discharge_fraction
                ),
            )
        )
        if binding.dated_selection:
            return _unavailable("dated_selection", limits=limits)
        if forecast.representation is not EnsembleRepresentation.QUANTILES:
            return _unavailable("member_forecast", limits=limits)
        reference = binding.reference
        store: ComparisonCurveStore = self.stores["rating_curve_store"]
        curve = store.fetch_curve_by_id(forecast.station_id, reference.rating_curve_id)
        at = forecast.issued_at
        reason: LevelUnavailableReason | None = binding_reason(
            binding, station, forecast, curve, at
        )
        if (
            reason is None
            and curve is not None
            and (curve.valid_to is not None and at >= curve.valid_to)
        ):
            reason = "curve_expired_at_issue"
        if reason is not None or curve is None:
            return _unavailable(reason or "curve_missing", limits=limits, curve=curve)
        gauge_offset = (
            0.0
            if isinstance(reference, OwnerAssumedZeroReference)
            else reference.offset_m
        )
        correction = self._correction_in_force(forecast)
        valid_times, series = _quantile_series(forecast.ensemble.values)
        levels = {
            key: [
                _point(
                    discharge,
                    curve=curve,
                    gauge_offset_m=gauge_offset,
                    correction=correction,
                    at=at,
                    limits=limits,
                )
                for discharge in discharges
            ]
            for key, discharges in series.items()
        }
        extrapolated = any(
            point.status in {"extrapolated_above", "extrapolated_below"}
            for points in levels.values()
            for point in points
        )
        return LevelForecastResponse(
            availability="available",
            extrapolated=extrapolated,
            table=_table(curve),
            gauge_offset_m=gauge_offset,
            correction=_correction_info(correction),
            extrapolation_above_top_m=limits.above_top_m,
            extrapolation_below_bottom_discharge_fraction=(
                limits.below_bottom_discharge_fraction
            ),
            valid_times=valid_times,
            levels=levels,
        )

    def _correction_in_force(
        self, forecast: OperationalForecast
    ) -> AnyCorrection | None:
        store = self.stores.get("level_correction_store")
        if store is None:
            return None
        try:
            return correction_in_force(
                store.fetch_for_station(forecast.station_id), forecast.issued_at
            )
        except ValueError:
            return None


def get_forecast_level_reader(
    stores: dict[str, Any] = Depends(get_stores),
    config: DeploymentConfig | None = Depends(get_deployment_config),
) -> ForecastLevelReader:
    on = config is not None and config.level_forecast_mode is LevelForecastMode.ON
    return ForecastLevelReader(
        mode=LevelForecastMode.ON if on else LevelForecastMode.OFF,
        stores=stores,
        bindings=tuple(c.to_domain() for c in config.provisional_ratings)
        if on and config
        else (),
        limits=ExtrapolationLimits(
            above_top_m=config.level_extrapolation_above_m,
            below_bottom_discharge_fraction=config.level_extrapolation_below_fraction,
        )
        if config
        else DEFAULT_LEVEL_LIMITS,
    )
