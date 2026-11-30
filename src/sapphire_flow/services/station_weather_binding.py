"""Forecast-source bindings a station can be given outside the full weather setup.

``FORECAST_BINDING_BUILDERS`` maps a ``--nwp-source`` to the exact FORECAST
binding the existing writers produce, so a binding written early is identical
to the one the later full setup would write (that setup refuses a differing
one). ``plan_forecast_binding`` is the read-only conflict pre-check.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
from types import MappingProxyType
from typing import TYPE_CHECKING

from sapphire_flow.types.enums import (
    SpatialRepresentation,
    WeatherSourceRole,
    WeatherSourceStatus,
)
from sapphire_flow.types.station import StationWeatherSource

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from sapphire_flow.types.ids import StationId


def _icon_ch2_eps(station_id: StationId) -> StationWeatherSource:
    return StationWeatherSource(
        station_id=station_id,
        nwp_source="icon_ch2_eps",
        extraction_type=SpatialRepresentation.BASIN_AVERAGE,
        status=WeatherSourceStatus.ACTIVE,
        role=WeatherSourceRole.FORECAST,
    )


def _ifs_ecmwf(station_id: StationId) -> StationWeatherSource:
    from sapphire_flow.services.nepal_onboarding import forecast_binding

    return forecast_binding(station_id)


FORECAST_BINDING_BUILDERS: Mapping[str, Callable[[StationId], StationWeatherSource]] = (
    MappingProxyType({"icon_ch2_eps": _icon_ch2_eps, "ifs_ecmwf": _ifs_ecmwf})
)


class BindingAction(Enum):
    ADD = auto()
    NO_CHANGE = auto()
    REFUSED = auto()


@dataclass(frozen=True, kw_only=True, slots=True)
class BindingPlan:
    action: BindingAction
    binding: StationWeatherSource
    reason: str = ""


def plan_forecast_binding(
    wanted: StationWeatherSource, existing: list[StationWeatherSource]
) -> BindingPlan:
    forecast = [s for s in existing if s.role is WeatherSourceRole.FORECAST]
    if forecast == [wanted]:
        return BindingPlan(action=BindingAction.NO_CHANGE, binding=wanted)
    if forecast:
        found = [
            f"{s.nwp_source}/{s.extraction_type.value}/{s.status.value}"
            for s in forecast
        ]
        return BindingPlan(
            action=BindingAction.REFUSED,
            binding=wanted,
            reason=f"station already has FORECAST binding(s) {found}, which differ "
            f"from {wanted.nwp_source}/{wanted.extraction_type.value}/"
            f"{wanted.status.value}; no command removes a binding",
        )
    other_role = [
        s
        for s in existing
        if s.nwp_source == wanted.nwp_source and s.role is not wanted.role
    ]
    if other_role:
        return BindingPlan(
            action=BindingAction.REFUSED,
            binding=wanted,
            reason=f"{wanted.nwp_source!r} is already bound as "
            f"{other_role[0].role.value}; one source serves one role per station",
        )
    return BindingPlan(action=BindingAction.ADD, binding=wanted)
