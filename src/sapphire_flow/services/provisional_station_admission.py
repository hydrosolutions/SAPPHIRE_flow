from __future__ import annotations

from typing import TYPE_CHECKING

from sapphire_flow.adapters.dhm import validate_dhm_station_binding
from sapphire_flow.config.provisional_rating import RatingStationAdmission
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.types.enums import StationKind, StationStatus
from sapphire_flow.types.ids import NEPAL_SE_CMAL_MODEL_ID
from sapphire_flow.types.native_capture import CanonicalProviderIdentity

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sapphire_flow.config.dhm import DhmConfig
    from sapphire_flow.config.provisional_rating import NativeRatingBinding
    from sapphire_flow.protocols.stores import StationGroupStore, TenantStore
    from sapphire_flow.types.ids import StationId, TenantId
    from sapphire_flow.types.station import StationConfig


def nepal_se_cmal_roster(
    tenants: TenantStore,
    groups: StationGroupStore,
) -> tuple[TenantId, frozenset[StationId]]:
    tenant = tenants.fetch_tenant_by_code("chwrr")
    if tenant is None:
        raise ConfigurationError("Nepal persistence requires the CHWRR tenant")
    roster = frozenset(
        station_id
        for group in groups.fetch_groups_for_model(NEPAL_SE_CMAL_MODEL_ID)
        if group.tenant_id == tenant.id
        for station_id in group.station_ids
    )
    if not roster:
        raise ConfigurationError("Nepal persistence requires the active SE CMAL roster")
    return tenant.id, roster


def admitted_onboarding_bindings(
    stations: Sequence[StationConfig],
    bindings: tuple[NativeRatingBinding, ...],
    dhm: DhmConfig | None,
) -> tuple[NativeRatingBinding, ...]:
    configured = tuple(
        binding
        for binding in bindings
        if binding.station_admission is RatingStationAdmission.ONBOARDING_EVALUATION
    )
    if not configured:
        return ()
    if dhm is None:
        raise ConfigurationError("onboarding evaluation requires a native feed")
    by_id = {station.id: station for station in stations}
    admitted: list[NativeRatingBinding] = []
    for binding in configured:
        if sum(b.station_id == binding.station_id for b in bindings) != 1:
            raise ConfigurationError("onboarding evaluation requires a unique binding")
        station = by_id.get(binding.station_id)
        if (
            station is None
            or station.tenant_id != binding.tenant_id
            or station.code != binding.station_code
            or station.network != "dhm"
            or station.station_kind is not StationKind.RIVER
        ):
            raise ConfigurationError("onboarding evaluation station identity mismatch")
        if station.station_status in (
            StationStatus.SUSPENDED,
            StationStatus.DECOMMISSIONED,
        ):
            continue
        if station.station_status is not StationStatus.ONBOARDING:
            raise ConfigurationError(
                "onboarding evaluation requires an onboarding station; "
                "complete the ordinary promotion handoff"
            )
        matches = [
            item
            for item in dhm.bindings
            if (item.network, item.station_code) == (station.network, station.code)
        ]
        if (
            len(matches) != 1
            or matches[0].onboarding_station_id != station.id
            or matches[0].level_reference != "unknown"
            or CanonicalProviderIdentity.parse(dhm.endpoint, matches[0].api_station_id)
            != CanonicalProviderIdentity.parse(
                binding.reference.endpoint, binding.reference.api_station_id
            )
        ):
            raise ConfigurationError("onboarding evaluation feed identity mismatch")
        validate_dhm_station_binding(dhm, station)
        admitted.append(binding)
    return tuple(admitted)
