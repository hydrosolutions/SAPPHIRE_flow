from __future__ import annotations

from dataclasses import asdict, replace
from datetime import timedelta
from typing import TYPE_CHECKING
from uuid import uuid4

import polars as pl
import pytest

from sapphire_flow.config.deployment import DeploymentConfig
from sapphire_flow.config.operational_weather import (
    OperationalPastWeatherRoute,
    OperationalWeatherConfig,
)
from sapphire_flow.flows.run_forecast_cycle import run_forecast_cycle_flow
from sapphire_flow.models.persistence_daily_grid import (
    DailyGridPersistenceModel,
    DailyPersistenceArtifact,
    daily_grid_persistence,
)
from sapphire_flow.services.rating_derived import derive_rating_sample
from sapphire_flow.services.rating_inputs import NativeRatingInputs
from sapphire_flow.store.hindcast_period_codec import HistoricalSourcePayload
from sapphire_flow.types.domain import ForecastQcRuleSet
from sapphire_flow.types.enums import (
    ForecastDataUse,
    ModelArtifactStatus,
    ModelAssignmentStatus,
    NwpCycleSource,
    StationStatus,
    TrainingProvenance,
)
from sapphire_flow.types.forecast_lineage import ForecastInputLineage
from sapphire_flow.types.ids import (
    NEPAL_SE_CMAL_MODEL_ID,
    PERSISTENCE_DAILY_GRID_MODEL_ID,
    StationGroupId,
    StationId,
)
from sapphire_flow.types.rating_derived import NativeFeedCustody
from sapphire_flow.types.rating_reference import canonical_content
from sapphire_flow.types.station import (
    GroupModelAssignment,
    ModelAssignment,
    StationGroup,
)
from tests.conftest import make_observation
from tests.fakes.fake_stores import (
    FakeBasinStore,
    FakeClimBaselineStore,
    FakeForecastStore,
    FakeModelArtifactStore,
    FakeModelStateStore,
    FakeObservationStore,
    FakeStationGroupStore,
    FakeStationStore,
    FakeTenantStore,
)
from tests.unit.services.test_provisional_discharge import NOW, inputs
from tests.unit.services.test_provisional_station_admission import admission_fixture
from tests.unit.types.test_rating_reference import assumed_reference

if TYPE_CHECKING:
    from sapphire_flow.config.dhm import DhmConfig
    from sapphire_flow.config.provisional_rating import NativeRatingBinding
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.rating_derived import RatingDerivedDischarge


@pytest.mark.parametrize(
    ("late", "accepted_only"), [(False, False), (True, False), (False, True)]
)
def test_persistence_uses_discharge_known_at_issue(
    late: bool, accepted_only: bool
) -> None:
    observation, curve, feed, proof = inputs()
    reference = assumed_reference(proof)
    issue = NOW + timedelta(days=1)
    record = derive_rating_sample(
        observation,
        curve,
        file_id=uuid4(),
        file_sha256="a" * 64,
        delivered_on="2026-09-08",
        reference=reference,
        feed=NativeFeedCustody(
            station_id=feed.station_id,
            tenant_id=feed.tenant_id,
            endpoint=feed.endpoint,
            api_station_id=feed.api_station_id,
            evidence_reference="fixture",
            start=NOW - timedelta(days=1),
            end=NOW + timedelta(days=2),
        ),
        at=issue,
    )
    record = replace(record, recorded_at=issue + timedelta(minutes=1) if late else NOW)
    station, opt, dhm = admission_fixture()
    station = replace(
        station,
        id=record.station_id,
        tenant_id=record.tenant_id,
        station_status=StationStatus.OPERATIONAL,
    )
    mid = PERSISTENCE_DAILY_GRID_MODEL_ID
    opt = opt.model_copy(
        update={
            "tenant_id": station.tenant_id,
            "station_id": station.id,
            "model_ids": (mid,),
            "reference_content": canonical_content(asdict(reference)),
            "reconciliation_days": 2,
            "station_admission": "operational_only",
        }
    )
    observations = FakeObservationStore()
    if accepted_only:
        measured = replace(
            make_observation(
                station_id=station.id,
                value=44.0,
                timestamp=NOW - timedelta(hours=6),
            ),
            created_at=NOW,
        )
        observations.store_observations([measured])
        source = HistoricalSourcePayload.model_validate(
            {
                "station_id": station.id,
                "source": measured.source.value,
                "parameter": "discharge",
                "evidence": "accepted fixture support",
                "period": {
                    "step_seconds": 86400,
                    "origin_seconds": 64800,
                    "label": "start",
                    "aggregation": "mean",
                },
            }
        )
        opt = opt.model_copy(
            update={
                "dated_selection": True,
                "native_level_step_minutes": 60,
                "accepted_source_periods": (source,),
            }
        )

    class Reader:
        def read_current(
            self,
            binding: NativeRatingBinding,
            dhm: DhmConfig,
            *,
            start: UtcDatetime,
            end: UtcDatetime,
            at: UtcDatetime,
        ) -> tuple[RatingDerivedDischarge, ...]:
            if accepted_only:
                pytest.fail("accepted discharge already covers the requested support")
            return (record,) if start <= record.timestamp < end else ()

    stations = FakeStationStore()
    stations.store_station(station)
    unassigned = replace(station, id=StationId(uuid4()), code="999")
    stations.store_station(unassigned)
    tenants = FakeTenantStore()
    tenants.ensure_tenant(tenant_id=station.tenant_id, code="chwrr", name="CHWRR")
    groups = FakeStationGroupStore()
    group_id = StationGroupId(uuid4())
    groups.store_group(
        StationGroup(
            id=group_id,
            name="SE CMAL",
            station_ids=frozenset({station.id, unassigned.id}),
            tenant_id=station.tenant_id,
            created_at=NOW,
        )
    )
    groups.store_group_model_assignment(
        GroupModelAssignment(
            group_id=group_id,
            model_id=NEPAL_SE_CMAL_MODEL_ID,
            status=ModelAssignmentStatus.ACTIVE,
            time_step=timedelta(days=1),
            priority=50,
            created_at=NOW,
        )
    )
    stations.store_model_assignment(
        ModelAssignment(
            station_id=station.id,
            model_id=mid,
            status=ModelAssignmentStatus.ACTIVE,
            priority=90,
            time_step=timedelta(days=1),
            created_at=NOW,
        )
    )
    artifacts = FakeModelArtifactStore()
    artifacts.store_artifact(
        mid,
        DailyGridPersistenceModel().serialize_artifact(DailyPersistenceArtifact()),
        None,
        None,
        None,
        station_id=station.id,
        status=ModelArtifactStatus.ACTIVE,
        training_provenance=TrainingProvenance.UNKNOWN,
    )
    forecasts = FakeForecastStore(data_use=ForecastDataUse.PROVISIONAL_RATING)
    standard = FakeForecastStore(data_use=ForecastDataUse.STANDARD)

    result = run_forecast_cycle_flow.fn(
        station_store=stations,
        group_store=groups,
        tenant_store=tenants,
        obs_store=observations,
        forecast_store=forecasts,
        standard_forecast_store=standard,
        model_state_store=FakeModelStateStore(),
        artifact_store=artifacts,
        baseline_store=FakeClimBaselineStore(),
        basin_store=FakeBasinStore(),
        models={mid: daily_grid_persistence()},
        qc_rules=ForecastQcRuleSet(version="1.0", rules=()),
        config=DeploymentConfig(
            max_retention_days=600,
            provisional_ratings=(opt,),
            operational_weather=OperationalWeatherConfig(
                route=OperationalPastWeatherRoute.RECAP_COMBINED
            ),
        ),
        clock=lambda: issue + timedelta(hours=1),
        data_use=ForecastDataUse.PROVISIONAL_RATING,
        rating_inputs=NativeRatingInputs(
            reader=Reader(), dhm=dhm, bindings=(opt.to_domain(),)
        ),
        model_ids=[mid],
    )

    forecast = forecasts.fetch_latest_forecast(station.id, model_id=mid)
    assert result.stations_attempted == 2
    assert any(
        "Station 999" in error and "assignment" in error for error in result.errors
    )
    if accepted_only:
        assert forecast is None
        ordinary = standard.fetch_latest_forecast(station.id, model_id=mid)
        assert ordinary is not None and ordinary.data_use is ForecastDataUse.STANDARD
        assert ordinary.input_lineage is None
        assert (
            ordinary.ensemble.values.filter(pl.col("quantile") == 0.5)[
                "value"
            ].to_list()
            == [44.0] * 10
        )
        assert result.forecasts_stored == 1
        return
    if late:
        assert result.forecasts_stored == 0
        assert any("no eligible prior discharge" in error for error in result.errors)
        assert forecast is None
        return
    assert result.forecasts_stored == 1
    assert result.stations_failed == 1
    assert forecast is not None and forecast.issued_at == issue
    assert forecast.nwp_cycle_source is NwpCycleSource.RUNOFF_ONLY
    assert forecast.nwp_cycle_reference_time is None
    assert forecast.ensemble.forecast_horizon_steps == 10
    assert (
        forecast.ensemble.values.filter(pl.col("quantile") == 0.5)["value"].to_list()
        == [record.discharge] * 10
    )
    assert forecast.input_lineage is not None
    assert forecast.input_lineage.rating_input is not None
    assert forecast.input_lineage.rating_input.weather_cycle_time is None
    assert (
        ForecastInputLineage.from_content(forecast.input_lineage.content)
        == forecast.input_lineage
    )
