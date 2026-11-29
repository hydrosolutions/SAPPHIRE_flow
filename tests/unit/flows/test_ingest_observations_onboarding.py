from __future__ import annotations

from dataclasses import replace

import pytest

from sapphire_flow.config.deployment import DeploymentConfig
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.flows import ingest_observations as flow
from sapphire_flow.types.enums import StationStatus
from tests.fakes.fake_stores import FakeClimBaselineStore, FakeObservationStore
from tests.unit.adapters.test_dhm import NOW, station
from tests.unit.flows.test_ingest_observations_dhm import RULES, stations
from tests.unit.flows.test_onboarding_observations import config_for


@pytest.mark.parametrize(
    "case", ["writer_missing", "metadata_missing", "paused", "suspended"]
)
def test_admission_and_pause_before_any_http(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    target = replace(station(), station_status=StationStatus.ONBOARDING)
    configured = config_for(target)
    if case == "paused":
        target = replace(target, ingest_paused=True)
    if case == "suspended":
        target = replace(target, station_status=StationStatus.SUSPENDED)
    if case == "metadata_missing":
        target = replace(target, measured_parameters=frozenset(), water_level_unit=None)
    monkeypatch.delenv("SAPPHIRE_CONFIG", raising=False)
    monkeypatch.setattr(flow, "_load_adapter_config", lambda: configured)

    def no_http(*args: object, **kwargs: object) -> None:
        pytest.fail("Admission or pause must stop before HTTP")

    monkeypatch.setattr(flow, "_fetch_configured_dhm", no_http)
    kwargs = dict(
        station_store=stations(target),
        obs_store=FakeObservationStore(),
        baseline_store=FakeClimBaselineStore(),
        qc_rules=RULES,
        clock=lambda: NOW,
        deployment_config=DeploymentConfig(max_retention_days=3650),
    )
    if case in ("writer_missing", "metadata_missing"):
        with pytest.raises(ConfigurationError, match="DHM"):
            flow.ingest_observations_flow.fn(**kwargs)
    else:
        result = flow.ingest_observations_flow.fn(**kwargs)
        assert result.stations_polled == 0
        assert result.stations_failed == 0
