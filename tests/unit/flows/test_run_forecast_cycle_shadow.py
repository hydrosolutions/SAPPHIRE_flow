"""Plan 805 A8a — a shadow model stays out of the daily forecast cycle.

A model listed in ``DeploymentConfig.shadow_model_ids`` is dropped from the
default cycle (ONE seam, ``_select_cycle_models``), runs only when named in
``model_ids``, and a shadow-only run never writes the daily-cycle health
records.
"""

from __future__ import annotations

import random
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from sapphire_flow.config.daily_evaluation import (
    DailyEvaluationConfig,
    DailyOutputContractConfig,
)
from sapphire_flow.flows.run_forecast_cycle import run_forecast_cycle_flow
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import (
    EnsembleRepresentation,
    ModelCombinationStrategy,
    PipelineCheckType,
)
from sapphire_flow.types.ids import ModelId, StationId
from tests.fakes.fake_adapters import FakeWeatherForecastSource
from tests.unit.flows.test_run_forecast_cycle import (
    _MODEL_ID as _DAILY_MODEL_ID,
)
from tests.unit.flows.test_run_forecast_cycle import (
    _NOW,
    FakePipelineHealthStore,
    _build_station_and_stores,
    _clock,
    _empty_qc_rules,
    _make_config,
    _SmallFakeModel,
)
from tests.unit.flows.test_run_forecast_cycle_group_fi_resolver import (
    _GROUP_MODEL_ID as _SHADOW_ID,
)
from tests.unit.flows.test_run_forecast_cycle_group_fi_resolver import (
    _group_rows,
    _seed_group_of_two,
    _Stores,
    _wrapped_group_adapter,
)


def _run(
    stores: _Stores,
    *,
    config: object,
    models: dict[ModelId, object],
    health_store: FakePipelineHealthStore | None = None,
    **kwargs: object,
):
    return run_forecast_cycle_flow(
        station_store=stores.station_store,
        obs_store=stores.obs_store,
        weather_forecast_store=stores.nwp_store,
        forecast_store=stores.forecast_store,
        model_state_store=stores.state_store,
        artifact_store=stores.artifact_store,
        alert_store=stores.alert_store,
        pipeline_health_store=health_store,
        baseline_store=stores.baseline_store,
        basin_store=stores.basin_store,
        group_store=stores.group_store,
        forcing_store=stores.forcing_store,
        adapter=FakeWeatherForecastSource(result={}),
        models=models,  # type: ignore[arg-type]
        config=config,  # type: ignore[arg-type]
        qc_rules=_empty_qc_rules(),
        clock=_clock,
        rng=random.Random(42),
        **kwargs,  # type: ignore[arg-type]
    )


def _seed_shadow_and_daily() -> tuple[_Stores, StationId, StationId, StationId]:
    """A shadow GROUP model with an ACTIVE assignment on two stations, plus a
    daily STATION model on a third."""
    stores, sid_a, sid_b = _seed_group_of_two()
    daily_sid = StationId(uuid4())
    _build_station_and_stores(
        daily_sid,
        _DAILY_MODEL_ID,
        stores.station_store,
        stores.obs_store,
        stores.nwp_store,
        stores.artifact_store,
        stores.forcing_store,
    )
    return stores, sid_a, sid_b, daily_sid


def _both_models() -> dict[ModelId, object]:
    return {_DAILY_MODEL_ID: _SmallFakeModel(), _SHADOW_ID: _wrapped_group_adapter()}


def _daily_forecasts(stores: _Stores) -> list[object]:
    return [
        f
        for f in stores.forecast_store._forecasts.values()  # noqa: SLF001
        if f.model_id == _DAILY_MODEL_ID
    ]


def _daily_evaluation_config() -> DailyEvaluationConfig:
    return DailyEvaluationConfig(
        tenant_id=uuid4(),
        deployment="daily",
        prefect_deployment_id=uuid4(),
        group_ids=(uuid4(),),
        output_contracts=(
            DailyOutputContractConfig(
                parameter="discharge",
                units="m3/s",
                representation=EnsembleRepresentation.MEMBERS,
                first_lead_hours=24,
                horizon_steps=2,
                series_keys=(0.0,),
            ),
        ),
    )


class TestDefaultCycleExcludesShadow:
    @pytest.mark.parametrize("route", ["legacy", "deployment_owned"])
    def test_active_shadow_assignment_is_never_loaded_and_records_no_error(
        self, route: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stores, *_ = _seed_shadow_and_daily()
        overrides: dict[str, object] = {"shadow_model_ids": [str(_SHADOW_ID)]}
        if route == "deployment_owned":
            overrides["aquacast_models"] = {}
            monkeypatch.setattr(
                "sapphire_flow.services.model_registry.installed_aquacast_model_ids",
                lambda: frozenset({_SHADOW_ID}),
            )

        result = _run(stores, config=_make_config(**overrides), models=_both_models())

        assert result.errors == ()
        assert result.stations_failed == 0
        assert _group_rows(stores) == []
        assert len(_daily_forecasts(stores)) == 1

    def test_active_shadow_station_assignment_is_not_an_error(self) -> None:
        stores, _, _, daily_sid = _seed_shadow_and_daily()
        _build_station_and_stores(
            StationId(uuid4()),
            _SHADOW_ID,
            stores.station_store,
            stores.obs_store,
            stores.nwp_store,
            stores.artifact_store,
            stores.forcing_store,
        )

        result = _run(
            stores,
            config=_make_config(shadow_model_ids=[str(_SHADOW_ID)]),
            models={_DAILY_MODEL_ID: _SmallFakeModel()},
        )

        assert result.errors == ()

    def test_empty_field_still_runs_the_group_model(self) -> None:
        stores, sid_a, sid_b, _ = _seed_shadow_and_daily()

        _run(stores, config=_make_config(), models=_both_models())

        assert {row.station_id for row in _group_rows(stores)} == {sid_a, sid_b}


class TestExplicitSelectionRunsOnlyTheShadowModel:
    def test_model_ids_shadow_runs_only_it(self) -> None:
        stores, sid_a, sid_b, _ = _seed_shadow_and_daily()

        result = _run(
            stores,
            config=_make_config(shadow_model_ids=[str(_SHADOW_ID)]),
            models=_both_models(),
            model_ids=[str(_SHADOW_ID)],
        )

        assert result.errors == ()
        assert {row.station_id for row in _group_rows(stores)} == {sid_a, sid_b}
        assert _daily_forecasts(stores) == []

    def test_all_shadow_selection_does_not_require_the_daily_model(self) -> None:
        stores, sid_a, sid_b, _ = _seed_shadow_and_daily()
        config = _make_config(
            shadow_model_ids=[str(_SHADOW_ID)],
            daily_evaluation=_daily_evaluation_config(),
        )

        result = _run(
            stores, config=config, models=_both_models(), model_ids=[str(_SHADOW_ID)]
        )

        assert result.errors == ()
        assert {row.station_id for row in _group_rows(stores)} == {sid_a, sid_b}

    def test_mixed_selection_still_requires_the_daily_model(self) -> None:
        from sapphire_flow.exceptions import ConfigurationError

        stores, *_ = _seed_shadow_and_daily()
        config = _make_config(
            shadow_model_ids=[str(_SHADOW_ID)],
            daily_evaluation=_daily_evaluation_config(),
        )

        with pytest.raises(ConfigurationError, match="daily evaluation model"):
            _run(
                stores,
                config=config,
                models=_both_models(),
                model_ids=[str(_SHADOW_ID), str(_DAILY_MODEL_ID)],
            )


_HEARTBEATS = (
    PipelineCheckType.FORECAST_FRESHNESS,
    PipelineCheckType.FORECAST_STATION_DARK,
    PipelineCheckType.NWP_DELIVERY,
    PipelineCheckType.FLOW_RUN_HEALTH,
)


def _heartbeat_records(health: FakePipelineHealthStore) -> list[PipelineCheckType]:
    return [r.check_type for r in health._records if r.check_type in _HEARTBEATS]  # noqa: SLF001


class TestExplicitCycleTimeShadowRunWritesNoDailyHeartbeats:
    def test_group_shadow_run_writes_no_heartbeat_or_combined_forecast(self) -> None:
        stores, sid_a, sid_b, _ = _seed_shadow_and_daily()
        stores.nwp_store.fetch_latest_cycle_time = (  # type: ignore[method-assign]
            lambda nwp_source: ensure_utc(_NOW - timedelta(hours=31))
        )
        health = FakePipelineHealthStore()

        _run(
            stores,
            config=_make_config(
                shadow_model_ids=[str(_SHADOW_ID)],
                forecast_combination_strategy=ModelCombinationStrategy.POOLED,
            ),
            models=_both_models(),
            health_store=health,
            model_ids=[str(_SHADOW_ID)],
            cycle_time=_NOW.isoformat(),
        )

        assert {row.station_id for row in _group_rows(stores)} == {sid_a, sid_b}
        assert _heartbeat_records(health) == []
        assert {f.model_id for f in stores.forecast_store._forecasts.values()} == {  # noqa: SLF001
            _SHADOW_ID
        }

    def test_shadow_run_without_cycle_time_writes_no_freshness_record(self) -> None:
        stores, *_ = _seed_shadow_and_daily()
        health = FakePipelineHealthStore()

        _run(
            stores,
            config=_make_config(shadow_model_ids=[str(_SHADOW_ID)]),
            models=_both_models(),
            health_store=health,
            model_ids=[str(_SHADOW_ID)],
        )

        assert _heartbeat_records(health) == []

    def test_daily_run_without_cycle_time_still_writes_freshness(self) -> None:
        stores, *_ = _seed_shadow_and_daily()
        health = FakePipelineHealthStore()

        _run(
            stores,
            config=_make_config(shadow_model_ids=[str(_SHADOW_ID)]),
            models=_both_models(),
            health_store=health,
        )

        assert PipelineCheckType.FORECAST_FRESHNESS in _heartbeat_records(health)

    def test_a_dark_shadow_station_writes_no_station_dark_record(self) -> None:
        stores = _Stores()
        sid = StationId(uuid4())
        _build_station_and_stores(
            sid,
            _SHADOW_ID,
            stores.station_store,
            stores.obs_store,
            stores.nwp_store,
            stores.artifact_store,
            stores.forcing_store,
            seed_artifact=False,
        )
        health = FakePipelineHealthStore()

        result = _run(
            stores,
            config=_make_config(shadow_model_ids=[str(_SHADOW_ID)]),
            models={_SHADOW_ID: _SmallFakeModel()},
            health_store=health,
            model_ids=[str(_SHADOW_ID)],
            cycle_time=_NOW.isoformat(),
        )

        assert any("produced zero forecasts" in err for err in result.errors)
        assert _heartbeat_records(health) == []

    def test_the_same_run_without_the_shadow_listing_still_writes_them(self) -> None:
        stores, *_ = _seed_shadow_and_daily()
        stores.nwp_store.fetch_latest_cycle_time = (  # type: ignore[method-assign]
            lambda nwp_source: ensure_utc(_NOW - timedelta(hours=31))
        )
        health = FakePipelineHealthStore()

        _run(
            stores,
            config=_make_config(),
            models=_both_models(),
            health_store=health,
            model_ids=[str(_SHADOW_ID)],
            cycle_time=_NOW.isoformat(),
        )

        assert PipelineCheckType.NWP_DELIVERY in _heartbeat_records(health)

    def test_flow_run_health_has_no_writer_in_src(self) -> None:
        src = Path(__file__).parents[3] / "src" / "sapphire_flow"
        users = sorted(
            str(path.relative_to(src))
            for path in src.rglob("*.py")
            if "FLOW_RUN_HEALTH" in path.read_text()
        )
        assert users == ["types/enums.py"]
