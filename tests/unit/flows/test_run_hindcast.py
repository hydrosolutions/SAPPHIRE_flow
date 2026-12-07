from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import uuid4

import pytest
from prefect.exceptions import ParameterTypeError

from sapphire_flow.flows.run_hindcast import run_hindcast_flow
from sapphire_flow.types.datetime import UtcDatetime, ensure_utc
from sapphire_flow.types.enums import (
    SpatialRepresentation,
    WeatherSourceRole,
    WeatherSourceStatus,
)
from sapphire_flow.types.ids import ArtifactId, ModelId, StationGroupId, StationId
from sapphire_flow.types.station import StationGroup, StationWeatherSource
from tests.conftest import (
    make_observations,
    make_raw_historical_forcing,
    make_station_config,
)
from tests.fakes.fake_adapters import FakeWeatherReanalysisSource
from tests.fakes.fake_models import FakeGroupForecastModel, FakeStationForecastModel
from tests.fakes.fake_stores import (
    FakeBasinStore,
    FakeHindcastStore,
    FakeHistoricalForcingStore,
    FakeModelArtifactStore,
    FakeObservationStore,
    FakeStationGroupStore,
    FakeStationStore,
)

_STEP = timedelta(hours=24)
_PERIOD_START = ensure_utc(datetime(2022, 1, 1, tzinfo=UTC))
_PERIOD_END = ensure_utc(datetime(2022, 1, 4, tzinfo=UTC))  # 3 issue times
_MODEL_ID = ModelId("test_model")


def _utc(year: int, month: int, day: int) -> UtcDatetime:
    return ensure_utc(datetime(year, month, day, tzinfo=UTC))


def _fixed_clock() -> UtcDatetime:
    return _utc(2022, 6, 1)


def _make_weather_source(station_id: StationId) -> StationWeatherSource:
    return StationWeatherSource(
        station_id=station_id,
        nwp_source="smn",
        extraction_type=SpatialRepresentation.POINT,
        status=WeatherSourceStatus.ACTIVE,
        role=WeatherSourceRole.REANALYSIS,
    )


def _seed_data(
    obs_store: FakeObservationStore,
    forcing_source: FakeWeatherReanalysisSource,
    station_id: StationId,
    n_days: int = 400,
) -> None:
    data_start = ensure_utc(datetime(2021, 1, 1, tzinfo=UTC))
    obs = make_observations(
        n=n_days * 24,
        station_id=station_id,
        start=data_start,
        interval=timedelta(hours=1),
    )
    obs_store.store_observations(obs)
    records = []
    for i in range(n_days * 24):
        ts = ensure_utc(
            datetime.fromtimestamp(data_start.timestamp() + i * 3600, tz=UTC)
        )
        for param in ("precipitation", "temperature"):
            records.append(
                make_raw_historical_forcing(
                    station_id=station_id,
                    parameter=param,
                    valid_time=ts,
                    value=float(i % 20),
                )
            )
    forcing_source.set_records(forcing_source.records() + records)


def _build_station_stores(
    station_id: StationId,
) -> tuple[
    FakeStationStore,
    FakeObservationStore,
    FakeWeatherReanalysisSource,
    FakeHindcastStore,
    FakeBasinStore,
]:
    station_store = FakeStationStore()
    obs_store = FakeObservationStore()
    forcing_source = FakeWeatherReanalysisSource()
    hindcast_store = FakeHindcastStore()
    basin_store = FakeBasinStore()

    station = make_station_config(station_id=station_id)
    station_store.store_station(station)
    station_store.store_weather_source(_make_weather_source(station_id))
    _seed_data(obs_store, forcing_source, station_id)

    return station_store, obs_store, forcing_source, hindcast_store, basin_store


class TestRunHindcastFlowStationPath:
    @pytest.mark.parametrize("requested_horizon", [None, 3])
    def test_station_hindcast_stores_results(
        self, requested_horizon: int | None
    ) -> None:
        rng = random.Random(0)
        sid = StationId(uuid4())
        artifact_id = ArtifactId(uuid4())
        run_id = uuid4()

        station_store, obs_store, forcing_source, hindcast_store, basin_store = (
            _build_station_stores(sid)
        )
        model = FakeStationForecastModel()
        model.data_requirements = replace(
            model.data_requirements,
            declared_horizon_semantics="at_most",
            declared_min_future_steps=3,
        )

        results = run_hindcast_flow.fn(
            model_id=_MODEL_ID,
            artifact_id=artifact_id,
            station_id=sid,
            period_start=_PERIOD_START,
            period_end=_PERIOD_END,
            time_step=_STEP,
            model=model,
            artifact=b"fake_artifact",
            forcing_source=forcing_source,
            obs_store=obs_store,
            hindcast_store=hindcast_store,
            station_store=station_store,
            basin_store=basin_store,
            clock=_fixed_clock,
            rng=rng,
            hindcast_run_id=run_id,
            forecast_horizon_steps=requested_horizon,
        )

        assert isinstance(results, list)
        assert len(results) == 3
        assert all(r.success for r in results)
        assert len(hindcast_store._hindcasts) > 0
        for h in hindcast_store._hindcasts.values():
            assert h.model_id == _MODEL_ID
            assert h.model_artifact_id == artifact_id
            assert h.hindcast_run_id == run_id
            assert h.ensemble.forecast_horizon_steps == (requested_horizon or 5)

    def test_model_resolved_from_registry(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rng = random.Random(0)
        sid = StationId(uuid4())
        artifact_id = ArtifactId(uuid4())
        run_id = uuid4()

        station_store, obs_store, forcing_source, hindcast_store, basin_store = (
            _build_station_stores(sid)
        )
        monkeypatch.setattr(
            "sapphire_flow.services.model_registry.discover_models",
            lambda *, include_evaluation_models, config=None: {
                _MODEL_ID: FakeStationForecastModel()
            },
        )

        results = run_hindcast_flow.fn(
            model_id=_MODEL_ID,
            artifact_id=artifact_id,
            station_id=sid,
            period_start=_PERIOD_START,
            period_end=_PERIOD_END,
            time_step=_STEP,
            model=None,
            artifact=b"fake_artifact",
            forcing_source=forcing_source,
            obs_store=obs_store,
            hindcast_store=hindcast_store,
            station_store=station_store,
            basin_store=basin_store,
            clock=_fixed_clock,
            rng=rng,
            hindcast_run_id=run_id,
        )

        assert isinstance(results, list)
        assert len(results) == 3

    def test_model_not_in_registry_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sid = StationId(uuid4())
        artifact_id = ArtifactId(uuid4())

        station_store, obs_store, forcing_source, hindcast_store, basin_store = (
            _build_station_stores(sid)
        )
        monkeypatch.setattr(
            "sapphire_flow.services.model_registry.discover_models",
            lambda *, include_evaluation_models, config=None: {},
        )

        with pytest.raises(ValueError, match="not found in registry"):
            run_hindcast_flow.fn(
                model_id=_MODEL_ID,
                artifact_id=artifact_id,
                station_id=sid,
                period_start=_PERIOD_START,
                period_end=_PERIOD_END,
                time_step=_STEP,
                model=None,
                artifact=b"fake_artifact",
                forcing_source=forcing_source,
                obs_store=obs_store,
                hindcast_store=hindcast_store,
                station_store=station_store,
                basin_store=basin_store,
                clock=_fixed_clock,
                rng=random.Random(0),
            )

    def test_artifact_resolved_from_store(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rng = random.Random(0)
        sid = StationId(uuid4())
        run_id = uuid4()

        station_store, obs_store, forcing_source_fake, hindcast_store, basin_store = (
            _build_station_stores(sid)
        )

        artifact_store = FakeModelArtifactStore()
        aid, _ = artifact_store.store_artifact(
            model_id=_MODEL_ID,
            artifact_bytes=b"fake_artifact",
            training_period_start=_PERIOD_START,
            training_period_end=_PERIOD_END,
            trained_at=_utc(2022, 6, 1),
            station_id=sid,
        )

        forcing_hist_store = FakeHistoricalForcingStore()
        records = []
        data_start = ensure_utc(datetime(2021, 1, 1, tzinfo=UTC))
        n_days = 400
        for i in range(n_days * 24):
            ts = ensure_utc(
                datetime.fromtimestamp(data_start.timestamp() + i * 3600, tz=UTC)
            )
            for param in ("precipitation", "temperature"):
                records.append(
                    make_raw_historical_forcing(
                        station_id=sid,
                        parameter=param,
                        valid_time=ts,
                        value=float(i % 20),
                    )
                )
        forcing_hist_store.store_forcing(records)

        stores_dict = {
            "station_store": station_store,
            "group_store": FakeStationGroupStore(),
            "obs_store": obs_store,
            "hindcast_store": hindcast_store,
            "basin_store": basin_store,
            "artifact_store": artifact_store,
            "forcing_store": forcing_hist_store,
        }
        monkeypatch.setenv("DATABASE_URL", "sqlite://")
        monkeypatch.setattr(
            "sapphire_flow.flows._db.setup_production_stores",
            lambda _url: (None, stores_dict),
        )
        monkeypatch.setattr(
            "sapphire_flow.services.model_registry.discover_models",
            lambda *, include_evaluation_models, config=None: {
                _MODEL_ID: FakeStationForecastModel()
            },
        )

        results = run_hindcast_flow.fn(
            model_id=_MODEL_ID,
            artifact_id=aid,
            station_id=sid,
            period_start=_PERIOD_START,
            period_end=_PERIOD_END,
            time_step=_STEP,
            clock=_fixed_clock,
            rng=rng,
            hindcast_run_id=run_id,
        )

        assert isinstance(results, list)
        assert len(results) == 3

    def test_artifact_not_found_in_store_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sid = StationId(uuid4())
        run_id = uuid4()

        station_store, obs_store, _, hindcast_store, basin_store = (
            _build_station_stores(sid)
        )

        artifact_store = FakeModelArtifactStore()  # empty — no artifact stored
        forcing_hist_store = FakeHistoricalForcingStore()

        stores_dict = {
            "station_store": station_store,
            "group_store": FakeStationGroupStore(),
            "obs_store": obs_store,
            "hindcast_store": hindcast_store,
            "basin_store": basin_store,
            "artifact_store": artifact_store,
            "forcing_store": forcing_hist_store,
        }
        monkeypatch.setenv("DATABASE_URL", "sqlite://")
        monkeypatch.setattr(
            "sapphire_flow.flows._db.setup_production_stores",
            lambda _url: (None, stores_dict),
        )
        monkeypatch.setattr(
            "sapphire_flow.services.model_registry.discover_models",
            lambda *, include_evaluation_models, config=None: {
                _MODEL_ID: FakeStationForecastModel()
            },
        )

        with pytest.raises(ValueError, match="not found in store"):
            run_hindcast_flow.fn(
                model_id=_MODEL_ID,
                artifact_id=ArtifactId(uuid4()),
                station_id=sid,
                period_start=_PERIOD_START,
                period_end=_PERIOD_END,
                time_step=_STEP,
                clock=_fixed_clock,
                rng=random.Random(0),
                hindcast_run_id=run_id,
            )

    def test_artifact_resolution_without_store_resolution_raises(self) -> None:
        sid = StationId(uuid4())
        artifact_id = ArtifactId(uuid4())

        station_store, obs_store, forcing_source, hindcast_store, basin_store = (
            _build_station_stores(sid)
        )

        with pytest.raises(ValueError, match="Cannot resolve artifact"):
            run_hindcast_flow.fn(
                model_id=_MODEL_ID,
                artifact_id=artifact_id,
                station_id=sid,
                period_start=_PERIOD_START,
                period_end=_PERIOD_END,
                time_step=_STEP,
                model=FakeStationForecastModel(),
                artifact=None,
                forcing_source=forcing_source,
                obs_store=obs_store,
                hindcast_store=hindcast_store,
                station_store=station_store,
                basin_store=basin_store,
                clock=_fixed_clock,
                rng=random.Random(0),
            )

    def test_explicit_model_not_overridden_by_discovery(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rng = random.Random(0)
        sid = StationId(uuid4())
        artifact_id = ArtifactId(uuid4())
        run_id = uuid4()

        station_store, obs_store, forcing_source, hindcast_store, basin_store = (
            _build_station_stores(sid)
        )
        monkeypatch.setattr(
            "sapphire_flow.services.model_registry.discover_models",
            lambda *, include_evaluation_models, config=None: (_ for _ in ()).throw(
                RuntimeError("should not be called")
            ),
        )

        results = run_hindcast_flow.fn(
            model_id=_MODEL_ID,
            artifact_id=artifact_id,
            station_id=sid,
            period_start=_PERIOD_START,
            period_end=_PERIOD_END,
            time_step=_STEP,
            model=FakeStationForecastModel(),
            artifact=b"fake_artifact",
            forcing_source=forcing_source,
            obs_store=obs_store,
            hindcast_store=hindcast_store,
            station_store=station_store,
            basin_store=basin_store,
            clock=_fixed_clock,
            rng=rng,
            hindcast_run_id=run_id,
        )

        assert isinstance(results, list)


class _CombinedStationGroupStore(FakeStationStore, FakeStationGroupStore):
    """Fake store supporting both station and group operations."""

    def __init__(self) -> None:
        FakeStationStore.__init__(self)
        FakeStationGroupStore.__init__(self)


class TestRunHindcastFlowGroupPath:
    def _build_group_stores(
        self, station_ids: list[StationId]
    ) -> tuple[
        _CombinedStationGroupStore,
        FakeObservationStore,
        FakeWeatherReanalysisSource,
        FakeHindcastStore,
        FakeBasinStore,
        StationGroupId,
    ]:
        group_id = StationGroupId(uuid4())
        group = StationGroup(
            id=group_id,
            name="test-group",
            station_ids=frozenset(station_ids),
            created_at=_utc(2022, 1, 1),
        )

        combined_store = _CombinedStationGroupStore()
        combined_obs_store = FakeObservationStore()
        combined_forcing = FakeWeatherReanalysisSource()
        combined_hindcast_store = FakeHindcastStore()
        combined_basin_store = FakeBasinStore()

        for sid in station_ids:
            station = make_station_config(station_id=sid)
            combined_store.store_station(station)
            combined_store.store_weather_source(_make_weather_source(sid))
            _seed_data(combined_obs_store, combined_forcing, sid)

        combined_store.store_group(group)

        return (
            combined_store,
            combined_obs_store,
            combined_forcing,
            combined_hindcast_store,
            combined_basin_store,
            group_id,
        )

    @pytest.mark.parametrize("requested_horizon", [None, 3])
    def test_group_hindcast_produces_per_station_results(
        self, requested_horizon: int | None
    ) -> None:
        rng = random.Random(1)
        sid1 = StationId(uuid4())
        sid2 = StationId(uuid4())
        artifact_id = ArtifactId(uuid4())
        run_id = uuid4()

        (
            combined_store,
            obs_store,
            forcing_source,
            hindcast_store,
            basin_store,
            group_id,
        ) = self._build_group_stores([sid1, sid2])

        model = FakeGroupForecastModel()
        model.data_requirements = replace(
            model.data_requirements,
            declared_horizon_semantics="at_most",
            declared_min_future_steps=3,
        )

        results = run_hindcast_flow.fn(
            model_id=_MODEL_ID,
            artifact_id=artifact_id,
            group_id=group_id,
            period_start=_PERIOD_START,
            period_end=_PERIOD_END,
            time_step=_STEP,
            model=model,
            artifact=b"fake_group_artifact",
            forcing_source=forcing_source,
            obs_store=obs_store,
            hindcast_store=hindcast_store,
            station_store=combined_store,
            group_store=combined_store,
            basin_store=basin_store,
            clock=_fixed_clock,
            rng=rng,
            hindcast_run_id=run_id,
            forecast_horizon_steps=requested_horizon,
        )

        assert isinstance(results, dict)
        assert sid1 in results
        assert sid2 in results
        stored = [
            item
            for sid in results
            for item in hindcast_store.fetch_hindcasts(
                sid, _MODEL_ID, _PERIOD_START, _PERIOD_END, hindcast_run_id=run_id
            )
        ]
        assert stored
        assert len(stored) == sum(
            step.success for steps in results.values() for step in steps
        )
        assert all(
            item.ensemble.forecast_horizon_steps == (requested_horizon or 5)
            for item in stored
        )

    def test_group_not_found_raises(self) -> None:
        group_id = StationGroupId(uuid4())
        artifact_id = ArtifactId(uuid4())
        model = FakeGroupForecastModel()

        combined_store = _CombinedStationGroupStore()  # empty — group_id not registered

        with pytest.raises(ValueError, match=f"Group {group_id} not found"):
            run_hindcast_flow.fn(
                model_id=_MODEL_ID,
                artifact_id=artifact_id,
                group_id=group_id,
                period_start=_PERIOD_START,
                period_end=_PERIOD_END,
                time_step=_STEP,
                model=model,
                artifact=b"fake_artifact",
                forcing_source=FakeWeatherReanalysisSource(),
                obs_store=FakeObservationStore(),
                hindcast_store=FakeHindcastStore(),
                station_store=combined_store,
                group_store=combined_store,
                basin_store=FakeBasinStore(),
                clock=_fixed_clock,
                rng=random.Random(0),
            )

    def test_group_model_not_in_registry_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rng = random.Random(1)
        sid1 = StationId(uuid4())
        sid2 = StationId(uuid4())
        artifact_id = ArtifactId(uuid4())
        run_id = uuid4()

        (
            combined_store,
            obs_store,
            forcing_source,
            hindcast_store,
            basin_store,
            group_id,
        ) = self._build_group_stores([sid1, sid2])

        monkeypatch.setattr(
            "sapphire_flow.services.model_registry.discover_models",
            lambda *, include_evaluation_models, config=None: {},
        )

        with pytest.raises(ValueError, match="not found in registry"):
            run_hindcast_flow.fn(
                model_id=_MODEL_ID,
                artifact_id=artifact_id,
                group_id=group_id,
                period_start=_PERIOD_START,
                period_end=_PERIOD_END,
                time_step=_STEP,
                model=None,
                artifact=b"fake_group_artifact",
                forcing_source=forcing_source,
                obs_store=obs_store,
                hindcast_store=hindcast_store,
                station_store=combined_store,
                group_store=combined_store,
                basin_store=basin_store,
                clock=_fixed_clock,
                rng=rng,
                hindcast_run_id=run_id,
            )

    def test_group_artifact_resolution_without_store_resolution_raises(self) -> None:
        rng = random.Random(1)
        sid1 = StationId(uuid4())
        artifact_id = ArtifactId(uuid4())

        (
            combined_store,
            obs_store,
            forcing_source,
            hindcast_store,
            basin_store,
            group_id,
        ) = self._build_group_stores([sid1])

        with pytest.raises(ValueError, match="Cannot resolve artifact"):
            run_hindcast_flow.fn(
                model_id=_MODEL_ID,
                artifact_id=artifact_id,
                group_id=group_id,
                period_start=_PERIOD_START,
                period_end=_PERIOD_END,
                time_step=_STEP,
                model=FakeGroupForecastModel(),
                artifact=None,
                forcing_source=forcing_source,
                obs_store=obs_store,
                hindcast_store=hindcast_store,
                station_store=combined_store,
                group_store=combined_store,
                basin_store=basin_store,
                clock=_fixed_clock,
                rng=rng,
            )

    def test_group_path_self_resolution(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rng = random.Random(1)
        sid1 = StationId(uuid4())
        sid2 = StationId(uuid4())
        run_id = uuid4()

        (
            combined_store,
            obs_store,
            forcing_source_fake,
            hindcast_store,
            basin_store,
            group_id,
        ) = self._build_group_stores([sid1, sid2])

        artifact_store = FakeModelArtifactStore()
        aid, _ = artifact_store.store_artifact(
            model_id=_MODEL_ID,
            artifact_bytes=b"fake_group_artifact",
            training_period_start=_PERIOD_START,
            training_period_end=_PERIOD_END,
            trained_at=_utc(2022, 6, 1),
            group_id=group_id,
        )

        forcing_hist_store = FakeHistoricalForcingStore()

        stores_dict = {
            "station_store": combined_store,
            "group_store": combined_store,
            "obs_store": obs_store,
            "hindcast_store": hindcast_store,
            "basin_store": basin_store,
            "artifact_store": artifact_store,
            "forcing_store": forcing_hist_store,
        }
        monkeypatch.setenv("DATABASE_URL", "sqlite://")
        monkeypatch.setattr(
            "sapphire_flow.flows._db.setup_production_stores",
            lambda _url: (None, stores_dict),
        )
        monkeypatch.setattr(
            "sapphire_flow.services.model_registry.discover_models",
            lambda *, include_evaluation_models, config=None: {
                _MODEL_ID: FakeGroupForecastModel()
            },
        )

        results = run_hindcast_flow.fn(
            model_id=_MODEL_ID,
            artifact_id=aid,
            group_id=group_id,
            period_start=_PERIOD_START,
            period_end=_PERIOD_END,
            time_step=_STEP,
            forcing_source=forcing_source_fake,
            clock=_fixed_clock,
            rng=rng,
            hindcast_run_id=run_id,
        )

        assert isinstance(results, dict)


class TestRunHindcastFlowSelfResolution:
    def test_full_self_resolution_from_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rng = random.Random(0)
        sid = StationId(uuid4())
        run_id = uuid4()

        station_store, obs_store, forcing_source_fake, hindcast_store, basin_store = (
            _build_station_stores(sid)
        )

        artifact_store = FakeModelArtifactStore()
        aid, _ = artifact_store.store_artifact(
            model_id=_MODEL_ID,
            artifact_bytes=b"fake_artifact",
            training_period_start=_PERIOD_START,
            training_period_end=_PERIOD_END,
            trained_at=_utc(2022, 6, 1),
            station_id=sid,
        )

        forcing_hist_store = FakeHistoricalForcingStore()
        records = []
        data_start = ensure_utc(datetime(2021, 1, 1, tzinfo=UTC))
        n_days = 400
        for i in range(n_days * 24):
            ts = ensure_utc(
                datetime.fromtimestamp(data_start.timestamp() + i * 3600, tz=UTC)
            )
            for param in ("precipitation", "temperature"):
                records.append(
                    make_raw_historical_forcing(
                        station_id=sid,
                        parameter=param,
                        valid_time=ts,
                        value=float(i % 20),
                    )
                )
        forcing_hist_store.store_forcing(records)

        stores_dict = {
            "station_store": station_store,
            "group_store": FakeStationGroupStore(),
            "obs_store": obs_store,
            "hindcast_store": hindcast_store,
            "basin_store": basin_store,
            "artifact_store": artifact_store,
            "forcing_store": forcing_hist_store,
        }
        monkeypatch.setenv("DATABASE_URL", "sqlite://")
        monkeypatch.setattr(
            "sapphire_flow.flows._db.setup_production_stores",
            lambda _url: (None, stores_dict),
        )
        monkeypatch.setattr(
            "sapphire_flow.services.model_registry.discover_models",
            lambda *, include_evaluation_models, config=None: {
                _MODEL_ID: FakeStationForecastModel()
            },
        )

        results = run_hindcast_flow.fn(
            model_id=_MODEL_ID,
            artifact_id=aid,
            station_id=sid,
            period_start=_PERIOD_START,
            period_end=_PERIOD_END,
            time_step=_STEP,
            clock=_fixed_clock,
            rng=rng,
            hindcast_run_id=run_id,
        )

        assert isinstance(results, list)
        assert len(results) == 3

    def test_full_self_resolution_no_config_defaults_to_hybrid(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Plan 115b4 §5D: the bootstrap path (no ``config`` argument, no
        ``SAPPHIRE_CONFIG`` env var) must still resolve
        ``DeploymentConfig.reanalysis_source`` via its own built-in default
        ("hybrid"), not a hard-coded "single" bypass that reintroduces the
        double-dark regression on this documented default path.
        """
        from unittest.mock import patch

        rng = random.Random(0)
        sid = StationId(uuid4())
        run_id = uuid4()

        station_store, obs_store, forcing_source_fake, hindcast_store, basin_store = (
            _build_station_stores(sid)
        )

        artifact_store = FakeModelArtifactStore()
        aid, _ = artifact_store.store_artifact(
            model_id=_MODEL_ID,
            artifact_bytes=b"fake_artifact",
            training_period_start=_PERIOD_START,
            training_period_end=_PERIOD_END,
            trained_at=_utc(2022, 6, 1),
            station_id=sid,
        )

        forcing_hist_store = FakeHistoricalForcingStore()
        records = []
        data_start = ensure_utc(datetime(2021, 1, 1, tzinfo=UTC))
        n_days = 400
        for i in range(n_days * 24):
            ts = ensure_utc(
                datetime.fromtimestamp(data_start.timestamp() + i * 3600, tz=UTC)
            )
            for param in ("precipitation", "temperature"):
                records.append(
                    make_raw_historical_forcing(
                        station_id=sid,
                        parameter=param,
                        valid_time=ts,
                        value=float(i % 20),
                    )
                )
        forcing_hist_store.store_forcing(records)

        stores_dict = {
            "station_store": station_store,
            "group_store": FakeStationGroupStore(),
            "obs_store": obs_store,
            "hindcast_store": hindcast_store,
            "basin_store": basin_store,
            "artifact_store": artifact_store,
            "forcing_store": forcing_hist_store,
        }
        monkeypatch.setenv("DATABASE_URL", "sqlite://")
        monkeypatch.delenv("SAPPHIRE_CONFIG", raising=False)
        monkeypatch.setattr(
            "sapphire_flow.flows._db.setup_production_stores",
            lambda _url: (None, stores_dict),
        )
        monkeypatch.setattr(
            "sapphire_flow.services.model_registry.discover_models",
            lambda *, include_evaluation_models, config=None: {
                _MODEL_ID: FakeStationForecastModel()
            },
        )

        from sapphire_flow.adapters.hybrid_reanalysis_factories import (
            select_reanalysis_source as real_select_reanalysis_source,
        )

        reanalysis_calls: list[dict[str, object]] = []

        def spy_select_reanalysis_source(
            *, forcing_store: object, mode: object
        ) -> object:
            source = real_select_reanalysis_source(
                forcing_store=forcing_store,
                mode=mode,  # type: ignore[arg-type]
            )
            reanalysis_calls.append({"mode": mode, "source": source})
            return source

        with patch(
            "sapphire_flow.adapters.hybrid_reanalysis_factories.select_reanalysis_source",
            spy_select_reanalysis_source,
        ):
            results = run_hindcast_flow.fn(
                model_id=_MODEL_ID,
                artifact_id=aid,
                station_id=sid,
                period_start=_PERIOD_START,
                period_end=_PERIOD_END,
                time_step=_STEP,
                clock=_fixed_clock,
                rng=rng,
                hindcast_run_id=run_id,
            )

        assert isinstance(results, list)
        assert len(reanalysis_calls) == 1
        assert reanalysis_calls[0]["mode"] == "hybrid"
        from sapphire_flow.adapters.hybrid_reanalysis import HybridForcingSource

        assert isinstance(reanalysis_calls[0]["source"], HybridForcingSource)

    def test_self_resolution_skipped_when_stores_provided(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rng = random.Random(0)
        sid = StationId(uuid4())
        artifact_id = ArtifactId(uuid4())
        run_id = uuid4()

        station_store, obs_store, forcing_source, hindcast_store, basin_store = (
            _build_station_stores(sid)
        )
        monkeypatch.delenv("DATABASE_URL", raising=False)

        results = run_hindcast_flow.fn(
            model_id=_MODEL_ID,
            artifact_id=artifact_id,
            station_id=sid,
            period_start=_PERIOD_START,
            period_end=_PERIOD_END,
            time_step=_STEP,
            model=FakeStationForecastModel(),
            artifact=b"fake_artifact",
            forcing_source=forcing_source,
            obs_store=obs_store,
            hindcast_store=hindcast_store,
            station_store=station_store,
            basin_store=basin_store,
            clock=_fixed_clock,
            rng=rng,
            hindcast_run_id=run_id,
        )

        assert isinstance(results, list)

    def test_missing_database_url_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sid = StationId(uuid4())
        monkeypatch.delenv("DATABASE_URL", raising=False)

        with pytest.raises(KeyError):
            run_hindcast_flow.fn(
                model_id=_MODEL_ID,
                artifact_id=ArtifactId(uuid4()),
                station_id=sid,
                station_store=None,
            )


class TestRunHindcastFlowValidation:
    @pytest.mark.parametrize("invalid", [True, 3.0, "3"])
    def test_registered_flow_horizon_requires_a_strict_integer(
        self, invalid: object
    ) -> None:
        with pytest.raises(ParameterTypeError, match="forecast_horizon_steps"):
            run_hindcast_flow.validate_parameters(
                {
                    "model_id": _MODEL_ID,
                    "artifact_id": ArtifactId(uuid4()),
                    "forecast_horizon_steps": invalid,
                }
            )

    @pytest.mark.parametrize(
        ("semantics", "minimum", "requested", "bounds"),
        [
            ("at_most", 3, 2, "3 to 5"),
            ("at_most", 3, 6, "3 to 5"),
            ("exact", None, 4, "5 to 5"),
            (None, None, 4, "5 to 5"),
        ],
    )
    def test_explicit_horizon_respects_model_limits(
        self,
        semantics: str | None,
        minimum: int | None,
        requested: int,
        bounds: str,
    ) -> None:
        model = FakeStationForecastModel()
        model.data_requirements = replace(
            model.data_requirements,
            declared_horizon_semantics=semantics,
            declared_min_future_steps=minimum,
        )
        with pytest.raises(ValueError, match=bounds):
            run_hindcast_flow.fn(
                model_id=_MODEL_ID,
                artifact_id=ArtifactId(uuid4()),
                station_id=StationId(uuid4()),
                model=model,
                artifact=b"fake_artifact",
                station_store=FakeStationStore(),
                forecast_horizon_steps=requested,
            )

    def test_neither_station_nor_group_raises(self) -> None:
        artifact_id = ArtifactId(uuid4())
        model = FakeStationForecastModel()

        with pytest.raises(
            ValueError, match="Either station_id or group_id must be provided"
        ):
            run_hindcast_flow.fn(
                model_id=_MODEL_ID,
                artifact_id=artifact_id,
                model=model,
                artifact=b"fake_artifact",
            )

    def test_partial_stores_raises(self) -> None:
        sid = StationId(uuid4())
        artifact_id = ArtifactId(uuid4())

        station_store = FakeStationStore()
        station = make_station_config(station_id=sid)
        station_store.store_station(station)
        station_store.store_weather_source(_make_weather_source(sid))

        with pytest.raises(ValueError, match="Required dependencies are None"):
            run_hindcast_flow.fn(
                model_id=_MODEL_ID,
                artifact_id=artifact_id,
                station_id=sid,
                period_start=_PERIOD_START,
                period_end=_PERIOD_END,
                time_step=_STEP,
                model=FakeStationForecastModel(),
                artifact=b"fake_artifact",
                forcing_source=FakeWeatherReanalysisSource(),
                obs_store=None,  # missing
                hindcast_store=FakeHindcastStore(),
                station_store=station_store,
                basin_store=FakeBasinStore(),
                clock=_fixed_clock,
                rng=random.Random(0),
            )

    def test_group_partial_stores_missing_group_store_raises(self) -> None:
        rng = random.Random(1)
        sid1 = StationId(uuid4())
        group_id = StationGroupId(uuid4())

        station_store = FakeStationStore()
        obs_store = FakeObservationStore()
        forcing_source = FakeWeatherReanalysisSource()
        hindcast_store = FakeHindcastStore()
        basin_store = FakeBasinStore()

        station = make_station_config(station_id=sid1)
        station_store.store_station(station)
        station_store.store_weather_source(_make_weather_source(sid1))

        with pytest.raises(ValueError, match="Required dependencies are None"):
            run_hindcast_flow.fn(
                model_id=_MODEL_ID,
                artifact_id=ArtifactId(uuid4()),
                group_id=group_id,
                period_start=_PERIOD_START,
                period_end=_PERIOD_END,
                time_step=_STEP,
                model=FakeGroupForecastModel(),
                artifact=b"fake_artifact",
                forcing_source=forcing_source,
                obs_store=obs_store,
                hindcast_store=hindcast_store,
                station_store=station_store,
                group_store=None,  # missing
                basin_store=basin_store,
                clock=_fixed_clock,
                rng=rng,
            )


class TestHindcastGroupFIStationCodes:
    @pytest.mark.parametrize("source", ["raw", "wrapped", "discovered", "existing"])
    def test_preserves_station_identity_through_group_prediction(
        self,
        monkeypatch: pytest.MonkeyPatch,
        source: Literal["raw", "wrapped", "discovered", "existing"],
    ) -> None:
        from sapphire_flow.adapters.forecast_interface import adapt_if_fi
        from tests.unit.flows.test_run_forecast_cycle_group_fi_resolver import (
            SyntheticGroupFIModel,
        )

        issue = _utc(2022, 1, 1)
        step = timedelta(hours=1)
        stations = FakeStationStore()
        groups = FakeStationGroupStore()
        observations = FakeObservationStore()
        forcing = FakeWeatherReanalysisSource()
        outputs = FakeHindcastStore()
        codes = {StationId(uuid4()): "gauge-a", StationId(uuid4()): "gauge-b"}
        records = []
        for index, (sid, code) in enumerate(codes.items()):
            stations.store_station(make_station_config(station_id=sid, code=code))
            stations.store_weather_source(_make_weather_source(sid))
            observations.store_observations(
                make_observations(
                    n=3,
                    station_id=sid,
                    start=ensure_utc(issue - 3 * step),
                    interval=step,
                    rng=random.Random(index),
                )
            )
            records.extend(
                make_raw_historical_forcing(
                    station_id=sid,
                    parameter=parameter,
                    valid_time=ensure_utc(issue + offset * step),
                    value=5.0,
                )
                for offset in range(3)
                for parameter in ("precipitation", "temperature")
            )
        forcing.set_records(records)
        group = StationGroup(
            id=StationGroupId(uuid4()),
            name="portable-fi-test",
            station_ids=frozenset(codes),
            created_at=issue,
        )
        groups.store_group(group)
        expected_codes = codes
        model = SyntheticGroupFIModel()
        if source == "existing":
            # A deliberate alternative mapping proves the caller's resolver wins.
            expected_codes = {
                sid: "gauge-b" if code == "gauge-a" else "gauge-a"
                for sid, code in codes.items()
            }
            model = adapt_if_fi(model, station_code_resolver=expected_codes.__getitem__)
        elif source in ("wrapped", "discovered"):
            model = adapt_if_fi(model)
        if source == "discovered":
            monkeypatch.setattr(
                "sapphire_flow.services.model_registry.discover_models",
                lambda *, include_evaluation_models, config=None: {_MODEL_ID: model},
            )
        run_id = uuid4()
        results = run_hindcast_flow.fn(
            model_id=_MODEL_ID,
            artifact_id=ArtifactId(uuid4()),
            group_id=group.id,
            period_start=issue,
            period_end=ensure_utc(issue + step),
            time_step=step,
            model=None if source == "discovered" else model,
            artifact=b"artifact",
            forcing_source=forcing,
            obs_store=observations,
            hindcast_store=outputs,
            station_store=stations,
            group_store=groups,
            basin_store=FakeBasinStore(),
            clock=_fixed_clock,
            rng=random.Random(0),
            hindcast_run_id=run_id,
        )
        assert isinstance(results, dict)
        assert set(results) == set(codes)
        for sid, code in expected_codes.items():
            assert len(results[sid]) == 1 and results[sid][0].success
            stored = outputs.fetch_hindcasts(
                station_id=sid,
                model_id=_MODEL_ID,
                start=issue,
                end=ensure_utc(issue + step),
                hindcast_run_id=run_id,
            )
            assert len(stored) == 1
            base = 100.0 if code == "gauge-a" else 200.0
            assert stored[0].ensemble.values.sort("valid_time")["value"].to_list() == [
                base,
                base + 1,
                base + 2,
            ]
