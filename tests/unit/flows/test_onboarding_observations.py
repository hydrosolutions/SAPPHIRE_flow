from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from sapphire_flow.config.dhm import parse_dhm_config
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.flows.onboarding_observations import (
    onboarding_capture_scopes,
    restrict_onboarding_rows,
)
from sapphire_flow.types.enums import ObservationSource, StationStatus
from sapphire_flow.types.native_capture import CapturedLevelReference
from sapphire_flow.types.observation import HydroScraperBatchResult, StationFetchOutcome
from tests.unit.adapters.test_dhm import settings, station
from tests.unit.flows.test_ingest_observations_dhm import observation

if TYPE_CHECKING:
    from sapphire_flow.config.dhm import DhmConfig
    from sapphire_flow.types.station import StationConfig


def config_for(*stations: StationConfig) -> DhmConfig:
    return parse_dhm_config(
        settings(
            bindings=[
                {
                    "network": s.network,
                    "station_code": s.code,
                    "api_station_id": i + 25,
                    "level_reference": "unknown",
                    **(
                        {"onboarding_station_id": str(s.id)}
                        if s.station_status is StationStatus.ONBOARDING
                        else {}
                    ),
                }
                for i, s in enumerate(stations)
            ]
        )
    )


class TestOnboardingCaptureScopes:
    def test_requires_explicit_opt_in_and_keeps_unknown_reference(self) -> None:
        target = replace(station(), station_status=StationStatus.ONBOARDING)
        assert onboarding_capture_scopes(None, [target], frozenset()) == ()
        assert (
            onboarding_capture_scopes(
                parse_dhm_config(settings()), [target], frozenset()
            )
            == ()
        )
        [scope] = onboarding_capture_scopes(config_for(target), [target], frozenset())
        assert (scope.station_id, scope.tenant_id) == (target.id, target.tenant_id)
        assert scope.level_reference is CapturedLevelReference.UNKNOWN

    @pytest.mark.parametrize("change", ["uuid", "code", "network", "metadata"])
    def test_bad_identity_or_unprepared_metadata_is_held(self, change: str) -> None:
        target = replace(station(), station_status=StationStatus.ONBOARDING)
        configured = config_for(target)
        changed = {
            "uuid": replace(target, id=station("other").id),
            "code": replace(target, code="other"),
            "network": replace(target, network="bafu"),
            "metadata": replace(target, measured_parameters=frozenset()),
        }[change]
        with pytest.raises(ConfigurationError, match="DHM"):
            onboarding_capture_scopes(configured, [changed], frozenset())

    @pytest.mark.parametrize(
        "status", [StationStatus.ONBOARDING, StationStatus.OPERATIONAL]
    )
    def test_rating_handoff_requires_removing_raw_opt_in(
        self, status: StationStatus
    ) -> None:
        target = replace(station(), station_status=StationStatus.ONBOARDING)
        configured = config_for(target)
        with pytest.raises(ConfigurationError, match="conflicts with rating"):
            onboarding_capture_scopes(
                configured,
                [replace(target, station_status=status)],
                frozenset({target.id}),
            )
        cleared = replace(
            configured,
            bindings=(replace(configured.bindings[0], onboarding_station_id=None),),
        )
        assert (
            onboarding_capture_scopes(cleared, [target], frozenset({target.id})) == ()
        )

    @pytest.mark.parametrize(
        "status", [StationStatus.SUSPENDED, StationStatus.DECOMMISSIONED]
    )
    def test_inactive_lifecycle_is_not_admitted(self, status: StationStatus) -> None:
        target = replace(station(), station_status=StationStatus.ONBOARDING)
        assert (
            onboarding_capture_scopes(
                config_for(target),
                [replace(target, station_status=status)],
                frozenset(),
            )
            == ()
        )


class TestRestrictOnboardingRows:
    @pytest.mark.parametrize("change", ["discharge", "source", "identity"])
    def test_unexpected_rows_hold_only_onboarding_station(self, change: str) -> None:
        target, live = station(), station("live")
        row = observation(target, 5)
        bad = {
            "discharge": replace(row, parameter="discharge"),
            "source": replace(row, source=ObservationSource.COMPONENT_DERIVED),
            "identity": replace(row, station_id=live.id),
        }[change]
        batch = HydroScraperBatchResult(
            outcomes=tuple(
                StationFetchOutcome(
                    station_id=s.id,
                    observations=rows,
                    failure_cause=None,
                    failure_detail=None,
                )
                for s, rows in [(target, (row, bad)), (live, (observation(live, 5),))]
            )
        )
        result = restrict_onboarding_rows(batch, frozenset({target.id}))
        assert result.failed[0].station_id == target.id
        assert result.outcomes[0].observations == ()
        assert result.outcomes[1] == batch.outcomes[1]
