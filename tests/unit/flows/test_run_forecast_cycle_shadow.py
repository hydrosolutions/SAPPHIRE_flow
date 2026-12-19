"""Plan 805 A8a — a shadow model stays out of the daily forecast cycle.

A model listed in ``DeploymentConfig.shadow_model_ids`` is dropped from the
default cycle (ONE seam, ``_select_cycle_models``), runs only when named in
``model_ids``, and a shadow-only run never writes the daily-cycle health
records.

Plan 805 A5b — an all-shadow run is stamped with its nominal issue (the
scheduled start floored to 6 h, minus 6 h), its NWP fetch is given issue + 6 h,
a resolved issue cycle is PRIMARY, one ``SHADOW_ISSUE`` record per run covers
every expected member, and its forecasts skip evidence capture.
"""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

import pytest
from prefect.runtime import flow_run as prefect_flow_run

from sapphire_flow.config.daily_evaluation import (
    DailyEvaluationConfig,
    DailyOutputContractConfig,
)
from sapphire_flow.exceptions import ForecastCycleAbortedError, GroupForecastError
from sapphire_flow.flows import run_forecast_cycle as rfc
from sapphire_flow.flows.run_forecast_cycle import (
    _NwpFetchOutcome,
    run_forecast_cycle_flow,
)
from sapphire_flow.services.operational_inputs import DegradedInput
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import (
    EnsembleRepresentation,
    ModelCombinationStrategy,
    NwpCycleSource,
    PipelineCheckType,
    PipelineHealthStatus,
    SpatialRepresentation,
)
from sapphire_flow.types.forecast_evidence import EvidenceStatus
from sapphire_flow.types.group_input import (
    GroupMemberInputIssue,
    GroupMemberInputReason,
)
from sapphire_flow.types.ids import ModelId, StationId
from sapphire_flow.types.rejected_forecast import RejectedAssignmentPayload
from sapphire_flow.types.weather import WeatherForecastRecord
from tests.fakes.fake_adapters import FakeWeatherForecastSource
from tests.unit.flows.test_run_forecast_cycle import (
    _MODEL_ID as _DAILY_MODEL_ID,
)
from tests.unit.flows.test_run_forecast_cycle import (
    _NOW,
    _NWP_SOURCE,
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

if TYPE_CHECKING:
    from collections.abc import Callable

    from sapphire_flow.services.run_group_forecast import GroupForecastOutcome
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.pipeline import PipelineHealthRecord

_CYCLE = timedelta(hours=6)


def _run(
    stores: _Stores,
    *,
    config: object,
    models: dict[ModelId, object],
    health_store: FakePipelineHealthStore | None = None,
    adapter: object | None = None,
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
        adapter=adapter or FakeWeatherForecastSource(result={}),
        models=models,  # type: ignore[arg-type]
        config=config,  # type: ignore[arg-type]
        qc_rules=_empty_qc_rules(),
        clock=_clock,
        rng=random.Random(42),
        **kwargs,  # type: ignore[arg-type]
    )


class _Submitted:
    def __init__(self, outcome: _NwpFetchOutcome | None) -> None:
        self._outcome = outcome

    def result(self) -> _NwpFetchOutcome | None:
        return self._outcome


class _WalkBackFetch:
    """Stands in for ``_fetch_nwp_task``. Like the ICON walk-back under a
    positive minimum cycle age, the requested slot is too recent and an older
    one is resolved (``fallback_used``). ``fail`` returns the hard-failure
    ``None``."""

    def __init__(self) -> None:
        self.requested: list[UtcDatetime] = []
        self.lag = _CYCLE
        self.fail = False

    def submit(self, **kwargs: object) -> _Submitted:
        requested = cast("UtcDatetime", kwargs["cycle_time"])
        self.requested.append(requested)
        if self.fail:
            return _Submitted(None)
        return _Submitted(
            _NwpFetchOutcome(
                cycle_time=ensure_utc(requested - self.lag), fallback_used=True
            )
        )


@pytest.fixture
def walk_back(monkeypatch: pytest.MonkeyPatch) -> _WalkBackFetch:
    """A cron run scheduled 07:30 after the nominal issue ``_NOW``."""
    fetch = _WalkBackFetch()
    monkeypatch.setattr(rfc, "_fetch_nwp_task", fetch)
    _schedule(monkeypatch, _NOW)
    return fetch


def _schedule(monkeypatch: pytest.MonkeyPatch, issue: UtcDatetime) -> None:
    """The flow run's scheduled start: 07:30 after the nominal issue."""
    monkeypatch.setattr(
        prefect_flow_run,
        "scheduled_start_time",
        issue + _CYCLE + timedelta(hours=1, minutes=30),
        raising=False,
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
    def test_model_ids_shadow_runs_only_it(self, walk_back: _WalkBackFetch) -> None:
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

    def test_all_shadow_selection_does_not_require_the_daily_model(
        self, walk_back: _WalkBackFetch
    ) -> None:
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


class TestShadowEnsemblesNeverReachTheAlertStep:
    """Plan 805 A5e: an evaluation-only model is never alert-checked, in an
    all-shadow run or a mixed one; a run without shadow models is unchanged."""

    @pytest.fixture
    def alerted(self, monkeypatch: pytest.MonkeyPatch) -> list[set[ModelId]]:
        from sapphire_flow.services import alert_checker
        from sapphire_flow.types.enums import AlertEligibility

        calls: list[set[ModelId]] = []

        def record(*, all_ensembles: dict, **_: object) -> None:
            calls.append({m for per in all_ensembles.values() for m in per})

        monkeypatch.setattr(alert_checker, "check_station_alerts", record)
        monkeypatch.setattr(
            rfc,
            "_model_alert_eligibility",
            lambda *_a: AlertEligibility.SKILL_FORECAST,
        )
        return calls

    def test_all_shadow_run_skips_the_alert_step(
        self, walk_back: _WalkBackFetch, alerted: list[set[ModelId]]
    ) -> None:
        stores, *_ = _seed_shadow_and_daily()

        result = _run(
            stores,
            config=_make_config(
                shadow_model_ids=[str(_SHADOW_ID)], enable_forecast_alerts=True
            ),
            models=_both_models(),
            model_ids=[str(_SHADOW_ID)],
        )

        assert _group_rows(stores) != []
        assert alerted == []
        assert result.alerts_checked is False

    def test_mixed_run_alerts_on_the_daily_model_only(
        self, alerted: list[set[ModelId]]
    ) -> None:
        stores, *_ = _seed_shadow_and_daily()

        _run(
            stores,
            config=_make_config(
                shadow_model_ids=[str(_SHADOW_ID)], enable_forecast_alerts=True
            ),
            models=_both_models(),
            model_ids=[str(_SHADOW_ID), str(_DAILY_MODEL_ID)],
        )

        assert _group_rows(stores) != []
        assert alerted == [{_DAILY_MODEL_ID}]

    def test_run_without_shadow_models_alerts_on_every_model(
        self, alerted: list[set[ModelId]]
    ) -> None:
        stores, *_ = _seed_shadow_and_daily()

        _run(
            stores,
            config=_make_config(enable_forecast_alerts=True),
            models=_both_models(),
        )

        assert alerted == [{_DAILY_MODEL_ID, _SHADOW_ID}]


_HEARTBEATS = (
    PipelineCheckType.FORECAST_FRESHNESS,
    PipelineCheckType.FORECAST_STATION_DARK,
    PipelineCheckType.NWP_DELIVERY,
    PipelineCheckType.FLOW_RUN_HEALTH,
)


def _heartbeat_records(health: FakePipelineHealthStore) -> list[PipelineCheckType]:
    return [r.check_type for r in health._records if r.check_type in _HEARTBEATS]  # noqa: SLF001


class TestExplicitCycleTimeShadowRunWritesNoDailyHeartbeats:
    def test_group_shadow_run_writes_no_heartbeat_or_combined_forecast(
        self, walk_back: _WalkBackFetch
    ) -> None:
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


# ---------------------------------------------------------------------------
# Plan 805 A5b
# ---------------------------------------------------------------------------

_CODES = {"a": "gauge-a", "b": "gauge-b"}


def _shadow_config() -> object:
    return _make_config(shadow_model_ids=[str(_SHADOW_ID)])


def _shadow_run(
    stores: _Stores, health: FakePipelineHealthStore, **kwargs: object
) -> object:
    return _run(
        stores,
        config=_shadow_config(),
        models=_both_models(),
        health_store=health,
        model_ids=[str(_SHADOW_ID)],
        **kwargs,
    )


def _shadow_records(health: FakePipelineHealthStore) -> list[PipelineHealthRecord]:
    return [
        r
        for r in health._records  # noqa: SLF001
        if r.check_type is PipelineCheckType.SHADOW_ISSUE
    ]


def _reasons(record: PipelineHealthRecord) -> dict[str, object]:
    return {code: gauge["reason"] for code, gauge in record.detail.items()}


def _seed_nwp_cycle(
    stores: _Stores, station_ids: tuple[StationId, ...], cycle: UtcDatetime
) -> None:
    stores.nwp_store.store_weather_forecasts(
        [
            WeatherForecastRecord(
                id=uuid4(),
                station_id=sid,
                nwp_source=_NWP_SOURCE,
                cycle_time=cycle,
                valid_time=ensure_utc(cycle + timedelta(hours=step + 1)),
                parameter=param,
                spatial_type=SpatialRepresentation.POINT,
                band_id=None,
                member_id=member,
                value=float(step + member),
                created_at=_NOW,
            )
            for sid in station_ids
            for step in range(24)
            for param in ("precipitation", "temperature")
            for member in range(3)
        ]
    )


class _RecordingSource(FakeWeatherForecastSource):
    def __init__(self) -> None:
        super().__init__(result={})
        self.requested: list[UtcDatetime] = []

    def fetch_forecasts(self, station_configs: list, cycle_time: UtcDatetime):  # type: ignore[override]
        self.requested.append(cycle_time)
        return super().fetch_forecasts(station_configs, cycle_time)


class TestShadowIssueStamp:
    def test_four_cron_runs_a_day_stamp_four_nominal_issues(
        self, walk_back: _WalkBackFetch, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stores, sid_a, sid_b, _ = _seed_shadow_and_daily()
        issues = [_NOW - 3 * _CYCLE, _NOW - 2 * _CYCLE, _NOW - _CYCLE, _NOW]
        for issue in issues[:-1]:
            _seed_nwp_cycle(stores, (sid_a, sid_b), issue)
        health = FakePipelineHealthStore()

        for issue in issues:
            _schedule(monkeypatch, issue)
            _shadow_run(stores, health)

        assert walk_back.requested == [issue + _CYCLE for issue in issues]
        assert sorted({row.issued_at for row in _group_rows(stores)}) == issues
        assert len(_group_rows(stores)) == 2 * len(issues)
        records = _shadow_records(health)
        assert [r.cycle_time for r in records] == issues
        assert {r.subject for r in records} == {str(_SHADOW_ID)}
        assert all(r.status is PipelineHealthStatus.OK for r in records)

    def test_explicit_cycle_time_is_the_issue(self, walk_back: _WalkBackFetch) -> None:
        stores, *_ = _seed_shadow_and_daily()
        health = FakePipelineHealthStore()

        _shadow_run(stores, health, cycle_time=_NOW.isoformat())

        assert walk_back.requested == [_NOW + _CYCLE]
        assert {row.issued_at for row in _group_rows(stores)} == {_NOW}
        assert [r.cycle_time for r in _shadow_records(health)] == [_NOW]

    def test_explicit_cycle_time_off_the_6h_grid_is_refused(
        self, walk_back: _WalkBackFetch
    ) -> None:
        from sapphire_flow.exceptions import ConfigurationError

        stores, *_ = _seed_shadow_and_daily()

        with pytest.raises(ConfigurationError, match="6 h boundary"):
            _shadow_run(
                stores,
                FakePipelineHealthStore(),
                cycle_time=(_NOW + timedelta(hours=1)).isoformat(),
            )
        assert walk_back.requested == []

    def test_resolved_issue_cycle_is_primary(self, walk_back: _WalkBackFetch) -> None:
        stores, *_ = _seed_shadow_and_daily()

        _shadow_run(stores, FakePipelineHealthStore())

        rows = _group_rows(stores)
        assert rows
        assert {row.nwp_cycle_source for row in rows} == {NwpCycleSource.PRIMARY}
        assert {row.nwp_cycle_reference_time for row in rows} == {_NOW}

    def test_an_older_resolved_cycle_stays_fallback(
        self, walk_back: _WalkBackFetch
    ) -> None:
        stores, sid_a, sid_b, _ = _seed_shadow_and_daily()
        walk_back.lag = 2 * _CYCLE
        _seed_nwp_cycle(stores, (sid_a, sid_b), _NOW - _CYCLE)

        _shadow_run(stores, FakePipelineHealthStore())

        rows = _group_rows(stores)
        assert rows
        assert {row.nwp_cycle_source for row in rows} == {NwpCycleSource.FALLBACK}

    def test_cron_shadow_run_writes_no_nwp_staleness_record(
        self, walk_back: _WalkBackFetch
    ) -> None:
        stores, *_ = _seed_shadow_and_daily()
        stores.nwp_store.fetch_latest_cycle_time = (  # type: ignore[method-assign]
            lambda nwp_source: ensure_utc(_NOW - timedelta(hours=31))
        )
        health = FakePipelineHealthStore()

        _shadow_run(stores, health)

        assert _heartbeat_records(health) == []

    def test_daily_run_keeps_the_clock_stamp_and_writes_no_shadow_record(
        self,
    ) -> None:
        stores, *_ = _seed_shadow_and_daily()
        source = _RecordingSource()
        health = FakePipelineHealthStore()

        _run(
            stores,
            config=_shadow_config(),
            models=_both_models(),
            health_store=health,
            adapter=source,
        )

        assert source.requested == [_NOW]
        assert {f.issued_at for f in _daily_forecasts(stores)} == {_NOW}  # type: ignore[attr-defined]
        assert _shadow_records(health) == []


class TestShadowRerun:
    def test_identical_rerun_does_not_duplicate(
        self, walk_back: _WalkBackFetch
    ) -> None:
        stores, *_ = _seed_shadow_and_daily()
        health = FakePipelineHealthStore()

        _shadow_run(stores, health)
        first = {row.id for row in _group_rows(stores)}
        _shadow_run(stores, health)

        assert {row.id for row in _group_rows(stores)} == first
        assert len(first) == 2
        assert [r.status for r in _shadow_records(health)] == [
            PipelineHealthStatus.OK,
            PipelineHealthStatus.OK,
        ]


class TestShadowEvidenceSkip:
    def test_shadow_forecasts_carry_incomplete_evidence_without_capture(
        self, walk_back: _WalkBackFetch, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _never(**_: object) -> object:
            raise AssertionError("capture_group_evidence called for a shadow model")

        monkeypatch.setattr(
            "sapphire_flow.services.run_group_forecast.capture_group_evidence", _never
        )
        stores, *_ = _seed_shadow_and_daily()

        _shadow_run(stores, FakePipelineHealthStore())

        rows = _group_rows(stores)
        assert rows
        assert {row.evidence.status for row in rows} == {EvidenceStatus.INCOMPLETE}  # type: ignore[union-attr]
        assert {row.evidence.reason for row in rows} == {"shadow_model"}  # type: ignore[union-attr]

    def test_a_listed_model_in_a_default_run_is_never_reached(self) -> None:
        stores, sid_a, sid_b, _ = _seed_shadow_and_daily()

        _run(stores, config=_make_config(), models=_both_models())

        rows = _group_rows(stores)
        assert {row.station_id for row in rows} == {sid_a, sid_b}
        assert all(row.evidence.reason != "shadow_model" for row in rows)  # type: ignore[union-attr]


class TestShadowIssueRecordCoversEveryPath:
    """Expected members minus members with a stored forecast, on every path."""

    def _one_record(self, health: FakePipelineHealthStore) -> PipelineHealthRecord:
        records = _shadow_records(health)
        assert len(records) == 1
        assert records[0].subject == str(_SHADOW_ID)
        assert records[0].cycle_time == _NOW
        return records[0]

    def _wrap_forecast(
        self,
        monkeypatch: pytest.MonkeyPatch,
        change: Callable[[GroupForecastOutcome], GroupForecastOutcome],
    ) -> None:
        from sapphire_flow.services import run_group_forecast as rgf

        original = rgf.run_group_forecast

        def wrapped(**kwargs: Any) -> GroupForecastOutcome:
            return change(original(**kwargs))

        monkeypatch.setattr(rgf, "run_group_forecast", wrapped)

    def _code_of(self, stores: _Stores, sid: StationId) -> str:
        return stores.station_store.fetch_station(sid).code  # type: ignore[union-attr]

    def test_success_records_ok_and_filled_days_per_gauge(
        self, walk_back: _WalkBackFetch, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sapphire_flow.services import run_group_forecast as rgf

        original = rgf.assemble_group_operational_inputs_outcome

        def filled(**kwargs: Any) -> Any:
            out = original(**kwargs)
            return replace(
                out,
                metadata_by_station={
                    sid: replace(
                        m,
                        icon_filled_days=2,
                        discharge_missing_days=1,
                        discharge_missing_bins=2,
                        discharge_imported_hours=3,
                        degraded_input=DegradedInput.NEWEST_BIN,
                    )
                    for sid, m in out.metadata_by_station.items()
                },
            )

        monkeypatch.setattr(rgf, "assemble_group_operational_inputs_outcome", filled)
        stores, *_ = _seed_shadow_and_daily()
        health = FakePipelineHealthStore()

        _shadow_run(stores, health)

        record = self._one_record(health)
        assert record.status is PipelineHealthStatus.OK
        assert record.detail == {
            code: {
                "reason": "ok",
                "detail": None,
                "icon_filled_days": 2,
                "discharge_missing_days": 1,
                "discharge_missing_bins": 2,
                "discharge_imported_hours": 3,
                "degraded_input": True,
                "degraded_newest": "newest_bin",
            }
            for code in _CODES.values()
        }

    def test_assembly_exception_is_model_failure(
        self, walk_back: _WalkBackFetch, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(**_: object) -> object:
            raise RuntimeError("assembly bug")

        monkeypatch.setattr(
            "sapphire_flow.services.run_group_forecast."
            "assemble_group_operational_inputs_outcome",
            boom,
        )
        stores, *_ = _seed_shadow_and_daily()
        health = FakePipelineHealthStore()

        _shadow_run(stores, health)

        record = self._one_record(health)
        assert record.status is PipelineHealthStatus.WARNING
        assert _reasons(record) == dict.fromkeys(_CODES.values(), "model_failure")

    def test_no_serviceable_inputs_keeps_the_member_reasons(
        self, walk_back: _WalkBackFetch, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sapphire_flow.services import run_group_forecast as rgf

        stores, sid_a, sid_b, _ = _seed_shadow_and_daily()

        def none_inputs(**_: object) -> object:
            return rgf.GroupInputAssembly(
                expected_station_ids=(sid_a, sid_b),
                inputs=None,
                metadata_by_station={},
                unavailable_members=(
                    GroupMemberInputIssue(
                        station_id=sid_a,
                        reason=GroupMemberInputReason.WEATHER_EXPIRED,
                        detail="late_icon_cycle",
                    ),
                    GroupMemberInputIssue(
                        station_id=sid_b,
                        reason=GroupMemberInputReason.MISSING_REQUIRED_TARGET,
                        detail="past_discharge",
                    ),
                ),
            )

        monkeypatch.setattr(
            rgf, "assemble_group_operational_inputs_outcome", none_inputs
        )
        health = FakePipelineHealthStore()

        _shadow_run(stores, health)

        record = self._one_record(health)
        assert record.status is PipelineHealthStatus.WARNING
        assert record.detail[self._code_of(stores, sid_a)] == {
            "reason": "weather_expired",
            "detail": "late_icon_cycle",
            "icon_filled_days": None,
            "discharge_missing_days": None,
            "discharge_missing_bins": None,
            "discharge_imported_hours": None,
            "degraded_input": None,
            "degraded_newest": None,
        }
        assert record.detail[self._code_of(stores, sid_b)]["detail"] == (
            "past_discharge"
        )

    def test_empty_results_after_a_prediction_failure_is_model_failure(
        self, walk_back: _WalkBackFetch, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._wrap_forecast(
            monkeypatch, lambda out: replace(out, results={}, rejected=())
        )
        stores, *_ = _seed_shadow_and_daily()
        health = FakePipelineHealthStore()

        _shadow_run(stores, health)

        assert _reasons(self._one_record(health)) == dict.fromkeys(
            _CODES.values(), "model_failure"
        )

    def test_partial_batch_is_model_dropped_and_rejection_qc_rejected(
        self, walk_back: _WalkBackFetch, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stores, sid_a, sid_b, _ = _seed_shadow_and_daily()

        def change(out: GroupForecastOutcome) -> GroupForecastOutcome:
            # a dropped from the batch; b QC-rejected and not admitted.
            return replace(
                out,
                results={sid_b: out.results[sid_b]},
                rejected=(
                    RejectedAssignmentPayload(
                        station_id=sid_b,
                        model_id=_SHADOW_ID,
                        model_artifact_id=None,
                        issued_at=_NOW,
                        parameters=(),
                    ),
                ),
            )

        self._wrap_forecast(monkeypatch, change)
        monkeypatch.setattr(
            rfc,
            "_admitted_group_results",
            lambda results, model_id, *_: {
                sid: r for sid, r in results.items() if sid != sid_b
            },
        )
        health = FakePipelineHealthStore()

        _shadow_run(stores, health)

        record = self._one_record(health)
        assert record.detail[self._code_of(stores, sid_a)]["reason"] == (
            "model_dropped"
        )
        assert record.detail[self._code_of(stores, sid_b)]["reason"] == "qc_rejected"
        assert _group_rows(stores) == []

    def test_group_forecast_exception_is_model_failure(
        self, walk_back: _WalkBackFetch, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(**_: object) -> object:
            raise GroupForecastError("late raise", rejected=(), original=ValueError())

        monkeypatch.setattr(
            "sapphire_flow.services.run_group_forecast.run_group_forecast", boom
        )
        stores, *_ = _seed_shadow_and_daily()
        health = FakePipelineHealthStore()

        _shadow_run(stores, health)

        assert _reasons(self._one_record(health)) == dict.fromkeys(
            _CODES.values(), "model_failure"
        )

    def test_nwp_abort_writes_the_record_before_raising(
        self, walk_back: _WalkBackFetch
    ) -> None:
        stores, *_ = _seed_shadow_and_daily()
        walk_back.fail = True
        health = FakePipelineHealthStore()

        with pytest.raises(ForecastCycleAbortedError):
            _shadow_run(stores, health)

        record = self._one_record(health)
        assert record.status is PipelineHealthStatus.WARNING
        assert _reasons(record) == dict.fromkeys(_CODES.values(), "nwp_fetch_failed")
