"""Plan 810 end to end: a hole in a daily station's discharge no longer
silences the station. Assignment -> assembly -> models -> store, with real
models and fake stores, on the shape of station 2433 (no discharge on one
whole day inside the 7-day window)."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import polars as pl

from sapphire_flow.adapters import forecast_interface as fi_boundary
from sapphire_flow.config.deployment import DeploymentConfig
from sapphire_flow.flows.run_forecast_cycle import (
    ForecastCycleResult,
    run_forecast_cycle_flow,
)
from sapphire_flow.models.climatology_fallback import (
    ClimatologyArtifact,
    ClimatologyFallbackModel,
)
from sapphire_flow.models.linear_regression_daily import LinearRegressionDaily
from sapphire_flow.models.nwp_regression import NwpRainfallRunoff
from sapphire_flow.models.persistence_fallback import (
    PersistenceArtifact,
    PersistenceFallbackModel,
)
from sapphire_flow.types.datetime import UtcDatetime, ensure_utc
from sapphire_flow.types.domain import ForecastQcRuleSet
from sapphire_flow.types.enums import (
    InputQualityCategory,
    InputQualityLevel,
    ModelArtifactStatus,
    ModelAssignmentStatus,
    SpatialRepresentation,
    StationKind,
    StationStatus,
    WeatherSourceRole,
    WeatherSourceStatus,
)
from sapphire_flow.types.ids import (
    CLIMATOLOGY_FALLBACK_MODEL_ID,
    LINEAR_REGRESSION_DAILY_MODEL_ID,
    NWP_RAINFALL_RUNOFF_MODEL_ID,
    PERSISTENCE_FALLBACK_MODEL_ID,
    ModelId,
    StationId,
)
from sapphire_flow.types.model import StationTrainingData
from sapphire_flow.types.station import ModelAssignment, StationWeatherSource
from sapphire_flow.types.weather import WeatherForecastRecord
from tests.conftest import make_observation, make_station_config
from tests.fakes.fake_adapters import FakeWeatherForecastSource
from tests.fakes.fake_stores import (
    FakeAlertStore,
    FakeBasinStore,
    FakeClimBaselineStore,
    FakeForecastStore,
    FakeHistoricalForcingStore,
    FakeModelArtifactStore,
    FakeModelStateStore,
    FakeObservationStore,
    FakeStationStore,
    FakeWeatherForecastStore,
)
from tests.unit.models.test_nwp_regression import _fit

_NWP_SOURCE = "icon_ch2_eps"
_DAY = timedelta(days=1)
_DAILY_AGE_MEAN = 40.0


def _midnight(year: int, month: int, day: int) -> UtcDatetime:
    return ensure_utc(datetime(year, month, day, tzinfo=UTC))


def _seed_station(
    *,
    issue: UtcDatetime,
    missing_days: set[UtcDatetime],
) -> tuple[StationId, dict[str, object], dict[ModelId, object]]:
    """A daily station with four models. Discharge has hourly readings on each
    of the 10 days before the issue day except ``missing_days``."""
    sid = StationId(uuid4())
    station_store = FakeStationStore()
    obs_store = FakeObservationStore()
    nwp_store = FakeWeatherForecastStore()
    artifact_store = FakeModelArtifactStore()
    forcing_store = FakeHistoricalForcingStore()
    station_store.store_station(
        make_station_config(
            station_id=sid,
            station_kind=StationKind.RIVER,
            station_status=StationStatus.OPERATIONAL,
            measured_parameters=frozenset({"discharge"}),
            forecast_targets=frozenset({"discharge"}),
        )
    )
    station_store.store_weather_source(
        StationWeatherSource(
            station_id=sid,
            nwp_source=_NWP_SOURCE,
            extraction_type=SpatialRepresentation.POINT,
            status=WeatherSourceStatus.ACTIVE,
            role=WeatherSourceRole.FORECAST,
        )
    )

    midnight = ensure_utc(issue.replace(hour=0, minute=0, second=0, microsecond=0))
    obs_store.store_observations(
        [
            make_observation(
                station_id=sid,
                parameter="discharge",
                timestamp=ensure_utc(day + timedelta(hours=hour)),
                value=_DAILY_AGE_MEAN + (midnight - day).days,
                rng=random.Random(f"{day}{hour}"),
            )
            for age in range(1, 11)
            if (day := ensure_utc(midnight - age * _DAY)) not in missing_days
            for hour in range(24)
        ]
    )

    # Five complete future days of hourly NWP, three members.
    nwp_store.store_weather_forecasts(
        [
            WeatherForecastRecord(
                id=uuid4(),
                station_id=sid,
                nwp_source=_NWP_SOURCE,
                cycle_time=issue,
                valid_time=ensure_utc(issue + timedelta(hours=step + 1)),
                parameter=param,
                spatial_type=SpatialRepresentation.POINT,
                band_id=None,
                member_id=member,
                value=float((step + member) % 7),
                created_at=issue,
            )
            for step in range(6 * 24)
            for param in ("precipitation", "temperature")
            for member in range(3)
        ]
    )

    adapted_runoff = fi_boundary.adapt_if_fi(
        NwpRainfallRunoff(), station_code_resolver=lambda _sid: "gauge"
    )
    training_ts = [_midnight(2025, 1, 1) + i * _DAY for i in range(60)]
    training = StationTrainingData(
        past_targets=pl.DataFrame(
            {"timestamp": training_ts, "discharge": [20.0 + i % 5 for i in range(60)]}
        ),
        past_dynamic=pl.DataFrame({"timestamp": training_ts}),
        future_dynamic=pl.DataFrame({"timestamp": training_ts[:5]}),
        static=None,
        time_step=_DAY,
        val_start=None,
    )
    linear = LinearRegressionDaily()
    persistence = PersistenceFallbackModel()
    climatology = ClimatologyFallbackModel()
    climatology_artifact = ClimatologyArtifact(
        quantiles=pl.DataFrame(
            [
                {
                    "day_of_year": (midnight + step * _DAY).timetuple().tm_yday,
                    "quantile": quantile,
                    "value": 25.0 + step,
                    "parameter": "discharge",
                }
                for step in range(1, 7)
                for quantile in (0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95)
            ]
        )
    )
    artifacts = {
        NWP_RAINFALL_RUNOFF_MODEL_ID: (
            adapted_runoff.serialize_artifact(_fit(NwpRainfallRunoff()))
        ),
        LINEAR_REGRESSION_DAILY_MODEL_ID: linear.serialize_artifact(
            linear.train(training, {}, random.Random(0))
        ),
        PERSISTENCE_FALLBACK_MODEL_ID: persistence.serialize_artifact(
            PersistenceArtifact(target_parameters=frozenset({"discharge"}))
        ),
        CLIMATOLOGY_FALLBACK_MODEL_ID: climatology.serialize_artifact(
            climatology_artifact
        ),
    }
    priorities = {
        NWP_RAINFALL_RUNOFF_MODEL_ID: 10,
        LINEAR_REGRESSION_DAILY_MODEL_ID: 30,
        PERSISTENCE_FALLBACK_MODEL_ID: 90,
        CLIMATOLOGY_FALLBACK_MODEL_ID: 100,
    }
    for model_id, priority in priorities.items():
        station_store.store_model_assignment(
            ModelAssignment(
                station_id=sid,
                model_id=model_id,
                time_step=_DAY,
                status=ModelAssignmentStatus.ACTIVE,
                priority=priority,
                created_at=issue,
            )
        )
        artifact_store.store_artifact(
            model_id=model_id,
            artifact_bytes=artifacts[model_id],
            training_period_start=_midnight(2020, 1, 1),
            training_period_end=_midnight(2025, 12, 31),
            trained_at=issue,
            station_id=sid,
            status=ModelArtifactStatus.ACTIVE,
        )
    stores: dict[str, object] = {
        "station_store": station_store,
        "obs_store": obs_store,
        "weather_forecast_store": nwp_store,
        "artifact_store": artifact_store,
        "forcing_store": forcing_store,
    }
    models: dict[ModelId, object] = {
        NWP_RAINFALL_RUNOFF_MODEL_ID: adapted_runoff,
        LINEAR_REGRESSION_DAILY_MODEL_ID: linear,
        PERSISTENCE_FALLBACK_MODEL_ID: persistence,
        CLIMATOLOGY_FALLBACK_MODEL_ID: climatology,
    }
    return sid, stores, models


def _run(
    issue: UtcDatetime, stores: dict[str, object], models: dict[ModelId, object]
) -> tuple[ForecastCycleResult, FakeForecastStore]:
    forecast_store = FakeForecastStore()
    result = run_forecast_cycle_flow(
        **stores,  # type: ignore[arg-type]
        forecast_store=forecast_store,
        model_state_store=FakeModelStateStore(),
        alert_store=FakeAlertStore(),
        baseline_store=FakeClimBaselineStore(),
        basin_store=FakeBasinStore(),
        adapter=FakeWeatherForecastSource(result={}),
        models=models,  # type: ignore[arg-type]
        config=DeploymentConfig(max_retention_days=3650),
        qc_rules=ForecastQcRuleSet(version="1.0", rules=()),
        clock=lambda: issue,
        rng=random.Random(42),
    )
    return result, forecast_store


class TestAHoleInDailyDischargeNoLongerSilencesTheStation:
    def test_an_interior_missing_day_still_gets_the_weather_only_forecast(
        self,
    ) -> None:
        # The 2433 shape: one whole day with no discharge inside the 7-day
        # window, the newest day present.
        issue = ensure_utc(datetime(2026, 12, 17, 6, tzinfo=UTC))
        sid, stores, models = _seed_station(
            issue=issue, missing_days={_midnight(2026, 12, 15)}
        )

        result, forecast_store = _run(issue, stores, models)

        assert result.stations_failed == 0
        assert result.stations_succeeded == 1
        forecasts = list(forecast_store._forecasts.values())
        assert {f.station_id for f in forecasts} == {sid}
        assert [f.model_id for f in forecasts] == [NWP_RAINFALL_RUNOFF_MODEL_ID]

    def test_a_missing_newest_day_is_forecast_and_labelled_degraded(self) -> None:
        issue = ensure_utc(datetime(2026, 12, 16, 6, tzinfo=UTC))
        _sid, stores, models = _seed_station(
            issue=issue, missing_days={_midnight(2026, 12, 15)}
        )

        result, forecast_store = _run(issue, stores, models)

        assert result.stations_failed == 0
        [forecast] = forecast_store._forecasts.values()
        assert forecast.model_id == NWP_RAINFALL_RUNOFF_MODEL_ID
        observation_gaps = [
            flag
            for flag in forecast.input_quality_flags
            if flag.category is InputQualityCategory.OBSERVATION
            and "missing" in flag.detail
        ]
        assert [flag.level for flag in observation_gaps] == [InputQualityLevel.DEGRADED]
        assert forecast.input_quality is InputQualityLevel.DEGRADED

    def test_a_gapless_window_is_unchanged(self) -> None:
        issue = ensure_utc(datetime(2026, 12, 17, 6, tzinfo=UTC))
        _sid, stores, models = _seed_station(issue=issue, missing_days=set())

        result, forecast_store = _run(issue, stores, models)

        assert result.stations_succeeded == 1
        [forecast] = forecast_store._forecasts.values()
        assert not [
            flag
            for flag in forecast.input_quality_flags
            if flag.category is InputQualityCategory.OBSERVATION
            and "missing" in flag.detail
        ]
