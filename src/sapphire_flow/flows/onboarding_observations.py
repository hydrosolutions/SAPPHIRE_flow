from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from sapphire_flow.adapters.dhm import validate_dhm_station_binding
from sapphire_flow.config.provisional_rating import RatingStationAdmission
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.services.provisional_station_admission import (
    admitted_onboarding_bindings,
)
from sapphire_flow.types.enums import (
    FetchOutcomeCause,
    ObservationSource,
    StationKind,
    StationStatus,
)
from sapphire_flow.types.historical_ingest import NativeCaptureScope
from sapphire_flow.types.native_capture import (
    CanonicalProviderIdentity,
    CapturedLevelReference,
)
from sapphire_flow.types.observation import HydroScraperBatchResult

if TYPE_CHECKING:
    from sapphire_flow.config.dhm import DhmConfig
    from sapphire_flow.config.provisional_rating import NativeRatingBinding
    from sapphire_flow.types.ids import StationId
    from sapphire_flow.types.station import StationConfig


def onboarding_capture_scopes(
    config: DhmConfig | None,
    stations: list[StationConfig],
    rating_station_ids: frozenset[StationId],
    *,
    rating_bindings: tuple[NativeRatingBinding, ...] = (),
) -> tuple[NativeCaptureScope, ...]:
    if config is None:
        return ()
    by_id = {station.id: station for station in stations}
    evaluation_ids = {
        binding.station_id
        for binding in rating_bindings
        if binding.station_admission is RatingStationAdmission.ONBOARDING_EVALUATION
    }
    admitted_ids = {
        binding.station_id
        for binding in admitted_onboarding_bindings(stations, rating_bindings, config)
    }
    scopes: list[NativeCaptureScope] = []
    for binding in config.bindings:
        if binding.onboarding_station_id is None:
            continue
        station = by_id.get(binding.onboarding_station_id)
        if station is None or (station.network, station.code) != (
            binding.network,
            binding.station_code,
        ):
            raise ConfigurationError("DHM onboarding station identity mismatch")
        if station.id in evaluation_ids and station.station_status in (
            StationStatus.SUSPENDED,
            StationStatus.DECOMMISSIONED,
        ):
            continue
        if station.id in rating_station_ids and station.id not in admitted_ids:
            raise ConfigurationError(
                "DHM onboarding capture conflicts with rating binding"
            )
        if station.station_status is not StationStatus.ONBOARDING:
            continue
        if station.station_kind is not StationKind.RIVER:
            raise ConfigurationError("DHM onboarding capture requires a river station")
        if not station.ingest_paused:
            validate_dhm_station_binding(config, station)
        scopes.append(
            NativeCaptureScope(
                tenant_id=station.tenant_id,
                station_id=station.id,
                station_code=station.code,
                network=station.network,
                provider=CanonicalProviderIdentity.parse(
                    config.endpoint, binding.api_station_id
                ),
                level_reference=CapturedLevelReference.UNKNOWN,
            )
        )
    return tuple(scopes)


def restrict_onboarding_rows(
    batch: HydroScraperBatchResult, station_ids: frozenset[StationId]
) -> HydroScraperBatchResult:
    return HydroScraperBatchResult(
        outcomes=tuple(
            replace(
                outcome,
                observations=(),
                source_captures=(),
                failure_cause=FetchOutcomeCause.CONFIGURATION_ERROR,
                failure_detail="Onboarding capture requires measured water levels",
            )
            if outcome.station_id in station_ids
            and (
                outcome.source_captures
                or any(
                    row.station_id != outcome.station_id
                    or row.parameter != "water_level"
                    or row.source is not ObservationSource.MEASURED
                    for row in outcome.observations
                )
            )
            else outcome
            for outcome in batch.outcomes
        )
    )
