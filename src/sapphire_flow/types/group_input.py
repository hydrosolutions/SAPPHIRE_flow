from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from sapphire_flow.types.ids import StationId

# Plan 805 A4b: the failure category the shadow scoreboard needs for a
# two-branch sub-daily model; `None` on every other (daily) path.
InputFailureDetail = Literal[
    "past_discharge", "past_weather", "future_weather", "statics", "late_icon_cycle"
]


class GroupMemberInputReason(Enum):
    CADENCE_MISMATCH = "cadence_mismatch"
    MISSING_DECLARED_STATIC = "missing_declared_static"
    MISSING_REQUIRED_TARGET = "missing_required_target"
    DECLARED_STATIC_NOT_REPRESENTABLE = "declared_static_not_representable"
    INSUFFICIENT_FUTURE = "insufficient_future"
    NAN_TOLERANCE_EXCEEDED = "nan_tolerance_exceeded"
    INPUTS_UNAVAILABLE = "inputs_unavailable"
    WEATHER_EXPIRED = "weather_expired"
    ISSUE_DAY_MISMATCH = "issue_day_mismatch"
    MISSING_FORECAST_BINDING = "missing_forecast_binding"


@dataclass(frozen=True, kw_only=True, slots=True)
class GroupMemberInputIssue:
    station_id: StationId
    reason: GroupMemberInputReason
    detail: InputFailureDetail | None = None
