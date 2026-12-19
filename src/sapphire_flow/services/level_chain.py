"""Level chain core (plan 2026-12-19, M1): forecast water level on the sensor scale.

Pure: no I/O, no clock (the instant is an argument), no wiring.

Frames. The station's fixed gauge offset `e` plus the sensor level is the FRAME
stage. A correction record maps the frame stage to the corrected stage the rating
table belongs to. `InputCorrection` says whether the model input was built with
that correction:

* NOT_CORRECTED (Phase 1): level = R^-1(Q) - e; the correction is not removed.
* CORRECTED (full chain): level = remove(R^-1(Q)) - e.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from sapphire_flow.services.rating_conversion import (
    InverseRatingStatus,
    RatingConversionError,
    RatingConverter,
    RatingRange,
    convert_provisional_level,
)
from sapphire_flow.types.enums import InterpolationMethod
from sapphire_flow.types.level_correction import (
    FrozenLevelCorrection,
    LevelCorrection,
    RangeFlag,
    apply_level_correction,
    remove_level_correction,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from sapphire_flow.types.ids import LevelCorrectionId
    from sapphire_flow.types.rating_curve import RatingCurve

AnyCorrection = LevelCorrection | FrozenLevelCorrection

_EDGE_TOLERANCE = 1e-9


class InputCorrection(Enum):
    NOT_CORRECTED = "not_corrected"
    CORRECTED = "corrected"


class LevelStatus(Enum):
    IN_RANGE = "in_range"
    EXTRAPOLATED_ABOVE = "extrapolated_above"
    EXTRAPOLATED_BELOW = "extrapolated_below"
    BEYOND_LIMIT = "beyond_limit"
    AMBIGUOUS_PLATEAU = "ambiguous_plateau"
    TABLE_EXPIRED = "table_expired"
    NOT_CONVERTIBLE = "not_convertible"
    MEMBER_NOT_AVAILABLE = "member_not_available"


class CorrectionState(Enum):
    APPLIED = "applied"
    UNCORRECTED = "uncorrected"
    """No confirmed correction in force at the instant."""
    NOT_USED = "not_used"
    """Phase 1: a correction may be in force, but the model input does not use it."""


@dataclass(frozen=True, kw_only=True, slots=True)
class ExtrapolationLimits:
    """Bounds of the inverse beyond the table, in the corrected (rating) frame."""

    above_top_m: float
    below_bottom_discharge_fraction: float

    def __post_init__(self) -> None:
        if not (math.isfinite(self.above_top_m) and self.above_top_m >= 0):
            raise ValueError("above_top_m must be finite and non-negative")
        if not 0 <= self.below_bottom_discharge_fraction <= 1:
            raise ValueError("below_bottom_discharge_fraction must be within [0, 1]")


@dataclass(frozen=True, kw_only=True, slots=True)
class ForecastLevel:
    status: LevelStatus
    level_m: float | None
    """Sensor-scale level; None whenever no level may be shown."""
    correction_state: CorrectionState
    correction_id: LevelCorrectionId | None = None
    metres_above_table_top: float | None = None
    above_paired_range: bool = False

    def __post_init__(self) -> None:
        shown = self.status in _SHOWN
        if shown != (self.level_m is not None):
            raise ValueError("a level is present exactly when the status shows one")


_SHOWN = frozenset(
    {
        LevelStatus.IN_RANGE,
        LevelStatus.EXTRAPOLATED_ABOVE,
        LevelStatus.EXTRAPOLATED_BELOW,
    }
)


@dataclass(frozen=True, kw_only=True, slots=True)
class ThresholdDischarge:
    status: LevelStatus
    discharge: float | None
    """Discharge equivalent of the sensor-scale threshold; forward extrapolation
    is unbounded (as on the live path) and labelled."""


def correction_in_force(
    records: Sequence[AnyCorrection], at: datetime
) -> AnyCorrection | None:
    """The confirmed record covering `at`; None if there is none.

    A record type that carries `confirmed_at` qualifies only when it was confirmed
    at or before `at`; a frozen record (evidence of an applied correction) has no
    such field and qualifies on `covers`. Two covering records are an error."""
    covering = [r for r in records if r.covers(at) and _confirmed_by(r, at)]
    if len(covering) > 1:
        raise ValueError("more than one confirmed level correction covers the instant")
    return covering[0] if covering else None


def _confirmed_by(record: AnyCorrection, at: datetime) -> bool:
    if isinstance(record, FrozenLevelCorrection):
        return True
    return record.confirmed_at is not None and record.confirmed_at <= at


def forecast_level(
    discharge: float,
    *,
    curve: RatingCurve | None,
    gauge_offset_m: float,
    correction: AnyCorrection | None,
    at: datetime,
    input_correction: InputCorrection,
    limits: ExtrapolationLimits,
) -> ForecastLevel:
    """Sensor-scale level of a forecast discharge.

    `curve` is the table valid at issue (None: none valid, `table_expired`).
    `correction` must already be the one in force (see `correction_in_force`); one
    that does not cover `at` counts as none, never as identity."""
    in_force = correction if correction is not None and correction.covers(at) else None
    if curve is None:
        return _unavailable(LevelStatus.TABLE_EXPIRED, in_force, input_correction)
    try:
        converter = RatingConverter.from_curve(curve)
        located = _invert(converter, curve, discharge, limits)
    except RatingConversionError:
        return _unavailable(LevelStatus.NOT_CONVERTIBLE, in_force, input_correction)
    if located.level_m is None:
        return _unavailable(located.status, in_force, input_correction)
    corrected_level = located.level_m
    frame = (
        remove_level_correction(corrected_level, at, [in_force])
        if in_force is not None and input_correction is InputCorrection.CORRECTED
        else corrected_level
    )
    flag = in_force.residual_at(frame, at)[1] if in_force is not None else None
    return ForecastLevel(
        status=located.status,
        level_m=frame - gauge_offset_m,
        correction_state=_state(in_force, input_correction),
        correction_id=None if in_force is None else in_force.id,
        metres_above_table_top=located.metres_above_table_top,
        above_paired_range=flag is RangeFlag.ABOVE,
    )


def threshold_to_discharge(
    threshold_level_m: float,
    *,
    curve: RatingCurve | None,
    gauge_offset_m: float,
    correction: AnyCorrection | None,
    at: datetime,
    input_correction: InputCorrection,
) -> ThresholdDischarge:
    """Forward route (D3): sensor-scale threshold -> frame -> corrected -> rating.

    Uses the provisional conversion (the one feeding the model inputs). Failures
    (negative extrapolated discharge, LOG_LINEAR table, no table) are statuses."""
    if curve is None:
        return ThresholdDischarge(status=LevelStatus.TABLE_EXPIRED, discharge=None)
    frame = threshold_level_m + gauge_offset_m
    in_force = correction if correction is not None and correction.covers(at) else None
    corrected = (
        apply_level_correction(frame, at, [in_force]).value_m
        if in_force is not None and input_correction is InputCorrection.CORRECTED
        else frame
    )
    try:
        result = convert_provisional_level(corrected, curve)
    except RatingConversionError:
        return ThresholdDischarge(status=LevelStatus.NOT_CONVERTIBLE, discharge=None)
    status = {
        RatingRange.IN_RANGE: LevelStatus.IN_RANGE,
        RatingRange.ABOVE: LevelStatus.EXTRAPOLATED_ABOVE,
        RatingRange.BELOW: LevelStatus.EXTRAPOLATED_BELOW,
    }[result.range_flag]
    return ThresholdDischarge(status=status, discharge=result.discharge)


@dataclass(frozen=True, kw_only=True, slots=True)
class _Located:
    status: LevelStatus
    level_m: float | None = None
    metres_above_table_top: float | None = None


def _invert(
    converter: RatingConverter,
    curve: RatingCurve,
    discharge: float,
    limits: ExtrapolationLimits,
) -> _Located:
    result = converter.inverse(discharge)
    match result.status:
        case InverseRatingStatus.IN_RANGE:
            return _Located(status=LevelStatus.IN_RANGE, level_m=result.water_level)
        case InverseRatingStatus.AMBIGUOUS:
            return _Located(status=LevelStatus.AMBIGUOUS_PLATEAU)
        case InverseRatingStatus.ABOVE:
            return _extrapolate_above(converter, curve, discharge, limits)
        case InverseRatingStatus.BELOW:
            return _extrapolate_below(converter, curve, discharge, limits)


def _extrapolate_above(
    converter: RatingConverter,
    curve: RatingCurve,
    discharge: float,
    limits: ExtrapolationLimits,
) -> _Located:
    beyond = _Located(status=LevelStatus.BEYOND_LIMIT)
    if not _linear(curve) or len(converter.stages) < 2:
        return beyond
    (h0, h1), (q0, q1) = converter.stages[-2:], converter.discharges[-2:]
    if q1 <= q0:
        return beyond
    over = (discharge - q1) * (h1 - h0) / (q1 - q0)
    if over > limits.above_top_m + _EDGE_TOLERANCE:
        return beyond
    return _Located(
        status=LevelStatus.EXTRAPOLATED_ABOVE,
        level_m=h1 + over,
        metres_above_table_top=over,
    )


def _extrapolate_below(
    converter: RatingConverter,
    curve: RatingCurve,
    discharge: float,
    limits: ExtrapolationLimits,
) -> _Located:
    beyond = _Located(status=LevelStatus.BEYOND_LIMIT)
    if not _linear(curve) or len(converter.stages) < 2:
        return beyond
    (h0, h1), (q0, q1) = converter.stages[:2], converter.discharges[:2]
    floor = limits.below_bottom_discharge_fraction * q0
    if q1 <= q0 or q0 <= 0 or discharge < floor - _EDGE_TOLERANCE:
        return beyond
    return _Located(
        status=LevelStatus.EXTRAPOLATED_BELOW,
        level_m=h0 - (q0 - discharge) * (h1 - h0) / (q1 - q0),
    )


def _linear(curve: RatingCurve) -> bool:
    return curve.interpolation is InterpolationMethod.LINEAR


def _state(
    in_force: AnyCorrection | None, input_correction: InputCorrection
) -> CorrectionState:
    if input_correction is InputCorrection.NOT_CORRECTED:
        return CorrectionState.NOT_USED
    return CorrectionState.UNCORRECTED if in_force is None else CorrectionState.APPLIED


def _unavailable(
    status: LevelStatus,
    in_force: AnyCorrection | None,
    input_correction: InputCorrection,
) -> ForecastLevel:
    return ForecastLevel(
        status=status,
        level_m=None,
        correction_state=_state(in_force, input_correction),
        correction_id=None if in_force is None else in_force.id,
    )
