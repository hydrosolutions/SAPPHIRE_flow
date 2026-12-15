from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal
from uuid import UUID, uuid4

import polars as pl
import pytest
import structlog
from polars.testing import assert_frame_equal
from sqlalchemy.exc import DisconnectionError

from sapphire_flow.config.deployment import DeploymentConfig
from sapphire_flow.exceptions import (
    ConfigurationError,
    GroupForecastError,
    ModelOutputError,
    StoreError,
)
from sapphire_flow.services import run_group_forecast as service
from sapphire_flow.services.forecast_evidence import restore_frame, restore_snapshot
from sapphire_flow.services.forecast_qc import ForecastOutputQualityChecker
from sapphire_flow.services.operational_inputs import OperationalInputMetadata
from sapphire_flow.services.training_data import expected_past_buckets
from sapphire_flow.types.datetime import UtcDatetime, ensure_utc
from sapphire_flow.types.domain import ForecastQcRuleParams, ForecastQcRuleSet, QcFlag
from sapphire_flow.types.ensemble import ForecastEnsemble
from sapphire_flow.types.enums import (
    ForecastStatus,
    FutureWeatherPolicy,
    InputQualityCategory,
    InputQualityLevel,
    ModelArtifactStatus,
    ModelAssignmentStatus,
    NwpCycleSource,
    ObservationQcCoverage,
    QcStatus,
    WarmUpSource,
)
from sapphire_flow.types.ids import ArtifactId, ModelId, StationGroupId, StationId
from sapphire_flow.types.model import (
    BranchFrames,
    GroupModelInputs,
    StationInputData,
    StationModelInputs,
)
from sapphire_flow.types.station import GroupModelAssignment, StationGroup
from tests.conftest import make_observation
from tests.fakes.fake_adapters import FakeWeatherReanalysisSource
from tests.fakes.fake_models import FakeGroupForecastModel, FakeStationForecastModel
from tests.fakes.fake_stores import (
    FakeBasinStore,
    FakeModelArtifactStore,
    FakeModelStateStore,
    FakeObservationStore,
    FakeStationGroupStore,
    FakeStationStore,
    FakeWeatherForecastStore,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest import MonkeyPatch

_ISSUE = ensure_utc(datetime(2026, 1, 10, tzinfo=UTC))
_CYCLE = ensure_utc(datetime(2026, 1, 9, 18, tzinfo=UTC))
_STEP = timedelta(hours=1)
_MODEL_ID = ModelId("group-model")
_OTHER_MODEL_ID = ModelId("station-model")


def _clock() -> UtcDatetime:
    return _ISSUE


def _time_frame(data: dict[str, list[object]]) -> pl.DataFrame:
    return pl.DataFrame(data).with_columns(
        pl.col("timestamp").cast(pl.Datetime("us", "UTC"))
    )


def _complete_past_dynamic() -> pl.DataFrame:
    """Every bucket `FakeGroupForecastModel` declares, for both series — the
    contrast case that keeps the forcing-gap diagnosis honest."""
    buckets = list(expected_past_buckets(_ISSUE, _STEP, 720))
    return _time_frame(
        {
            "timestamp": buckets,
            "precipitation": [1.0] * len(buckets),
            "temperature": [5.0] * len(buckets),
        }
    )


def _make_station_inputs(
    station_id: StationId,
    base_value: float,
    static: pl.DataFrame | None = None,
    *,
    complete_past_dynamic: bool = False,
) -> StationModelInputs:
    return StationModelInputs(
        station_id=station_id,
        data=StationInputData(
            past_targets=_time_frame(
                {
                    "timestamp": [_ISSUE - _STEP, _ISSUE],
                    "discharge": [base_value, base_value + 1.0],
                }
            ),
            past_dynamic=(
                _complete_past_dynamic()
                if complete_past_dynamic
                else _time_frame(
                    {
                        "timestamp": [_ISSUE - _STEP, _ISSUE],
                        "precipitation": [base_value + 2.0, base_value + 3.0],
                    }
                )
            ),
            future_dynamic=_time_frame(
                {
                    "timestamp": [_ISSUE + _STEP, _ISSUE + 2 * _STEP],
                    "temperature": [base_value + 4.0, base_value + 5.0],
                }
            ),
            static=static,
        ),
        issue_time=_ISSUE,
        forecast_horizon_steps=2,
        time_step=_STEP,
    )


def _make_metadata(
    nwp_age_hours: float,
    observation_qc_coverage: ObservationQcCoverage = ObservationQcCoverage.ALL_CHECKED,
) -> OperationalInputMetadata:
    return OperationalInputMetadata(
        warm_up_source=WarmUpSource.FRESH,
        warm_up_state_age_hours=1.0,
        observation_staleness_hours=0.5,
        observation_qc_coverage=observation_qc_coverage,
        nwp_age_hours=nwp_age_hours,
    )


def _make_group(*station_ids: StationId) -> StationGroup:
    return StationGroup(
        id=StationGroupId(uuid4()),
        name="test-group",
        station_ids=frozenset(station_ids),
        created_at=_ISSUE,
    )


def _call_assemble_group(
    group: StationGroup,
    nwp_source_by_station: dict[StationId, str],
    model: FakeGroupForecastModel | None = None,
) -> (
    tuple[
        GroupModelInputs,
        dict[StationId, OperationalInputMetadata],
    ]
    | None
):
    return service.assemble_group_operational_inputs(
        group=group,
        model=model or FakeGroupForecastModel(),
        model_id=_MODEL_ID,
        issue_time=_ISSUE,
        cycle_time=_CYCLE,
        nwp_source_by_station=nwp_source_by_station,
        forcing_source=FakeWeatherReanalysisSource(),
        weather_forecast_store=FakeWeatherForecastStore(),
        obs_store=FakeObservationStore(),
        station_store=FakeStationStore(),
        basin_store=FakeBasinStore(),
        model_state_store=FakeModelStateStore(),
        clock=_clock,
        forecast_horizon_steps=2,
        time_step=_STEP,
    )


def _call_assemble_group_outcome(
    group: StationGroup,
    nwp_source_by_station: dict[StationId, str],
    model: FakeGroupForecastModel | None = None,
) -> service.GroupInputAssembly:
    return service.assemble_group_operational_inputs_outcome(
        group=group,
        model=model or FakeGroupForecastModel(),
        model_id=_MODEL_ID,
        issue_time=_ISSUE,
        cycle_time=_CYCLE,
        nwp_source_by_station=nwp_source_by_station,
        forcing_source=FakeWeatherReanalysisSource(),
        weather_forecast_store=FakeWeatherForecastStore(),
        obs_store=FakeObservationStore(),
        station_store=FakeStationStore(),
        basin_store=FakeBasinStore(),
        model_state_store=FakeModelStateStore(),
        clock=_clock,
        forecast_horizon_steps=2,
        time_step=_STEP,
    )


def _patch_station_assembler(
    monkeypatch: MonkeyPatch,
    results: dict[
        StationId,
        tuple[StationModelInputs, OperationalInputMetadata] | None,
    ],
    calls: list[tuple[StationId, str]],
) -> None:
    def fake_assemble_station_operational_inputs(
        station_id: StationId,
        model: object,
        model_id: ModelId,
        issue_time: UtcDatetime,
        cycle_time: UtcDatetime,
        nwp_source: str,
        forcing_source: object,
        weather_forecast_store: object,
        obs_store: object,
        station_store: object,
        basin_store: object,
        model_state_store: object,
        clock: Callable[[], UtcDatetime],
        forecast_horizon_steps: int,
        time_step: timedelta,
        weather_policy: FutureWeatherPolicy = FutureWeatherPolicy.LEGACY,
        rating_inputs: object | None = None,
        provisional_ifs_tail_mode: object = None,
        selected_weather: object | None = None,
    ) -> tuple[StationModelInputs, OperationalInputMetadata] | None:
        assert selected_weather is None
        calls.append((station_id, nwp_source))
        return results[station_id]

    monkeypatch.setattr(
        service,
        "assemble_station_operational_inputs",
        fake_assemble_station_operational_inputs,
    )


def _make_config() -> DeploymentConfig:
    return DeploymentConfig(max_retention_days=1000)


def _make_assignment(group: StationGroup) -> GroupModelAssignment:
    return GroupModelAssignment(
        group_id=group.id,
        model_id=_MODEL_ID,
        time_step=_STEP,
        status=ModelAssignmentStatus.ACTIVE,
        priority=1,
        created_at=_ISSUE,
    )


def _make_ensemble(
    station_id: StationId,
    base_value: float,
    parameter: str = "discharge",
) -> ForecastEnsemble:
    rows = [
        {
            "valid_time": _ISSUE + (step + 1) * _STEP,
            "member_id": member,
            "value": base_value + step + member,
        }
        for step in range(2)
        for member in range(2)
    ]
    values = pl.DataFrame(rows).with_columns(
        pl.col("valid_time").cast(pl.Datetime("us", "UTC")),
        pl.col("member_id").cast(pl.Int32),
    )
    return ForecastEnsemble.from_members(
        station_id=station_id,
        issued_at=_ISSUE,
        parameter=parameter,
        units="m³/s" if parameter == "discharge" else "m",
        time_step=_STEP,
        values=values,
        model_id=_MODEL_ID,
    )


def _make_group_inputs(
    group: StationGroup, *, complete_past_dynamic: bool = False
) -> GroupModelInputs:
    station_inputs = [
        _make_station_inputs(
            sid, float(index + 1), complete_past_dynamic=complete_past_dynamic
        )
        for index, sid in enumerate(sorted(group.station_ids, key=str))
    ]
    return GroupModelInputs(
        group_id=group.id,
        station_ids=tuple(station_input.station_id for station_input in station_inputs),
        past_targets=service._stack_station_frames(
            [
                (station_input.station_id, station_input.data.past_targets)
                for station_input in station_inputs
            ]
        ),
        past_dynamic=service._stack_station_frames(
            [
                (station_input.station_id, station_input.data.past_dynamic)
                for station_input in station_inputs
            ]
        ),
        future_dynamic=service._stack_station_frames(
            [
                (station_input.station_id, station_input.data.future_dynamic)
                for station_input in station_inputs
            ]
        ),
        static=None,
        issue_time=_ISSUE,
        forecast_horizon_steps=2,
        time_step=_STEP,
    )


def _make_metadata_by_station(
    station_ids: tuple[StationId, ...],
) -> dict[StationId, OperationalInputMetadata]:
    return {
        sid: _make_metadata(float(index + 1)) for index, sid in enumerate(station_ids)
    }


def _seed_group_artifact(
    artifact_store: FakeModelArtifactStore,
    group: StationGroup,
) -> ArtifactId:
    artifact_id, _ = artifact_store.store_artifact(
        model_id=_MODEL_ID,
        artifact_bytes=b"group-artifact",
        training_period_start=_ISSUE - timedelta(days=30),
        training_period_end=_ISSUE - timedelta(days=1),
        trained_at=_ISSUE - timedelta(hours=1),
        group_id=group.id,
        status=ModelArtifactStatus.ACTIVE,
    )
    return artifact_id


def _id_gen() -> Callable[[], UUID]:
    ids = [UUID(int=value) for value in range(1, 20)]
    index = 0

    def gen() -> UUID:
        nonlocal index
        value = ids[index]
        index += 1
        return value

    return gen


def _empty_qc_rules() -> ForecastQcRuleSet:
    return ForecastQcRuleSet(version="1.0", rules=())


def _water_level_qc_rules() -> ForecastQcRuleSet:
    return ForecastQcRuleSet(
        version="1.0",
        rules=(
            ForecastQcRuleParams(
                rule_id="range_check",
                rule_version="1.0",
                parameter="water_level",
                time_step=_STEP,
                thresholds={"value_min": -2.0, "value_max": 20.0},
            ),
        ),
    )


class _BatchGroupModel:
    artifact_scope = FakeGroupForecastModel.artifact_scope
    data_requirements = FakeGroupForecastModel.data_requirements

    def __init__(
        self,
        batch_result: dict[
            StationId,
            tuple[dict[str, ForecastEnsemble], bytes | None],
        ]
        | None = None,
        exc: Exception | None = None,
    ) -> None:
        self.batch_result = batch_result or {}
        self.exc = exc
        self.deserialize_calls: list[bytes] = []
        self.predict_calls = 0
        self.predict_inputs: GroupModelInputs | None = None

    def deserialize_artifact(self, raw: bytes) -> bytes:
        self.deserialize_calls.append(raw)
        return raw

    def predict_batch(
        self,
        artifact: object,
        inputs: GroupModelInputs,
        rng: random.Random,
    ) -> dict[StationId, tuple[dict[str, ForecastEnsemble], bytes | None]]:
        self.predict_calls += 1
        self.predict_inputs = inputs
        if self.exc is not None:
            raise self.exc
        return self.batch_result


class _QcChecker:
    def __init__(self, failed_station_id: StationId | None = None) -> None:
        self.failed_station_id = failed_station_id
        self.checked_station_ids: list[StationId] = []

    def check(
        self,
        ensemble: ForecastEnsemble,
        rule_set: ForecastQcRuleSet,
        qc_overrides: list[object],
        baselines: list[object],
        skipped_rule_ids: frozenset[str] = frozenset(),
    ) -> list[QcFlag]:
        self.checked_station_ids.append(ensemble.station_id)
        if ensemble.station_id == self.failed_station_id:
            return [
                QcFlag(
                    rule_id="range_check",
                    rule_version="1.0",
                    status=QcStatus.QC_FAILED,
                    detail="failed for test",
                )
            ]
        return []


def _call_run_group_forecast_outcome(
    *,
    group: StationGroup,
    group_inputs: GroupModelInputs,
    metadata_by_station: dict[StationId, OperationalInputMetadata],
    model: _BatchGroupModel,
    frozen_artifact_id: ArtifactId | None = None,
    state_policy: service.GroupStatePolicy = service.GroupStatePolicy.PRESERVE,
    artifact_store: FakeModelArtifactStore,
    qc_checker: _QcChecker | None = None,
    qc_rules: ForecastQcRuleSet | None = None,
    water_level_datums_masl: dict[StationId, float | None] | None = None,
) -> service.GroupForecastOutcome:
    """Plan 404 T2 — the FULL outcome, including `.rejected`."""
    return service.run_group_forecast(
        group=group,
        group_inputs=group_inputs,
        metadata_by_station=metadata_by_station,
        assignment=_make_assignment(group),
        model=model,
        artifact_store=artifact_store,
        frozen_artifact_id=frozen_artifact_id,
        state_policy=state_policy,
        qc_checker=qc_checker or _QcChecker(),
        qc_rules=qc_rules or _empty_qc_rules(),
        qc_overrides=[],
        baselines_by_station={sid: [] for sid in group_inputs.station_ids},
        nwp_cycle_reference_time=_CYCLE,
        nwp_cycle_source=NwpCycleSource.PRIMARY,
        config=_make_config(),
        clock=_clock,
        id_gen=_id_gen(),
        rng=random.Random(42),
        water_level_datums_masl=water_level_datums_masl,
    )


def _call_run_group_forecast(
    *,
    group: StationGroup,
    group_inputs: GroupModelInputs,
    metadata_by_station: dict[StationId, OperationalInputMetadata],
    model: _BatchGroupModel,
    artifact_store: FakeModelArtifactStore,
    qc_checker: _QcChecker | None = None,
    qc_rules: ForecastQcRuleSet | None = None,
    water_level_datums_masl: dict[StationId, float | None] | None = None,
) -> dict[StationId, service.StationForecastResult]:
    """Plan 404 T2: `run_group_forecast` now returns a `GroupForecastOutcome`
    (`.results` + `.rejected`) — unwrapped here so every pre-existing caller
    of this helper, which only ever asserted on the passing results, keeps
    working unchanged. Callers that need `.rejected` use
    `_call_run_group_forecast_outcome` instead."""
    return _call_run_group_forecast_outcome(
        group=group,
        group_inputs=group_inputs,
        metadata_by_station=metadata_by_station,
        model=model,
        artifact_store=artifact_store,
        qc_checker=qc_checker,
        qc_rules=qc_rules,
        water_level_datums_masl=water_level_datums_masl,
    ).results


def test_assembles_group_inputs_and_metadata_by_station(
    monkeypatch: MonkeyPatch,
) -> None:
    sid_a = StationId(uuid4())
    sid_b = StationId(uuid4())
    static_a = pl.DataFrame({"elevation_m": [1000.0], "area_km2": [20.0]})
    static_b = pl.DataFrame({"elevation_m": [1500.0], "area_km2": [25.0]})
    station_inputs = {
        sid_a: _make_station_inputs(sid_a, 10.0, static=static_a),
        sid_b: _make_station_inputs(sid_b, 20.0, static=static_b),
    }
    metadata = {sid_a: _make_metadata(0.5), sid_b: _make_metadata(1.0)}
    calls: list[tuple[StationId, str]] = []
    _patch_station_assembler(
        monkeypatch,
        {sid: (station_inputs[sid], metadata[sid]) for sid in (sid_a, sid_b)},
        calls,
    )

    model = FakeGroupForecastModel()
    model.data_requirements = replace(
        model.data_requirements,
        static_features=frozenset({"area_km2", "elevation_m"}),
        past_dynamic_features=frozenset({"precipitation"}),
        future_dynamic_features=frozenset({"temperature"}),
        forecast_horizon_steps=2,
    )
    result = _call_assemble_group(
        _make_group(sid_a, sid_b),
        {sid_a: "icon-a", sid_b: "icon-b"},
        model,
    )

    assert result is not None
    group_inputs, metadata_by_station = result
    assert set(group_inputs.station_ids) == {sid_a, sid_b}
    assert metadata_by_station == metadata
    assert set(calls) == {(sid_a, "icon-a"), (sid_b, "icon-b")}
    assert group_inputs.past_targets.columns[0] == "station_id"
    assert group_inputs.past_dynamic.columns[0] == "station_id"
    assert group_inputs.future_dynamic.columns[0] == "station_id"
    assert group_inputs.static is not None
    assert group_inputs.static.columns[0] == "station_id"

    for sid, expected in station_inputs.items():
        sliced = group_inputs.for_station(sid)
        assert_frame_equal(sliced.past_targets, expected.data.past_targets)
        assert_frame_equal(sliced.past_dynamic, expected.data.past_dynamic)
        assert_frame_equal(sliced.future_dynamic, expected.data.future_dynamic)
        assert sliced.static is not None
        assert expected.data.static is not None
        assert_frame_equal(
            sliced.static,
            expected.data.static.select(sorted(expected.data.static.columns)),
        )


def test_skips_station_when_station_assembly_returns_none(
    monkeypatch: MonkeyPatch,
) -> None:
    sid_a = StationId(uuid4())
    sid_b = StationId(uuid4())
    inputs_a = _make_station_inputs(sid_a, 10.0)
    metadata_a = _make_metadata(0.5)
    calls: list[tuple[StationId, str]] = []
    _patch_station_assembler(
        monkeypatch,
        {sid_a: (inputs_a, metadata_a), sid_b: None},
        calls,
    )

    result = _call_assemble_group(
        _make_group(sid_a, sid_b),
        {sid_a: "icon-a", sid_b: "icon-b"},
    )

    assert result is not None
    group_inputs, metadata_by_station = result
    assert group_inputs.station_ids == (sid_a,)
    assert metadata_by_station == {sid_a: metadata_a}
    assert set(calls) == {(sid_a, "icon-a"), (sid_b, "icon-b")}
    assert_frame_equal(
        group_inputs.for_station(sid_a).past_targets,
        inputs_a.data.past_targets,
    )


def test_all_stations_none_returns_none(monkeypatch: MonkeyPatch) -> None:
    sid_a = StationId(uuid4())
    sid_b = StationId(uuid4())
    calls: list[tuple[StationId, str]] = []
    _patch_station_assembler(monkeypatch, {sid_a: None, sid_b: None}, calls)

    result = _call_assemble_group(
        _make_group(sid_a, sid_b),
        {sid_a: "icon-a", sid_b: "icon-b"},
    )

    assert result is None
    assert set(calls) == {(sid_a, "icon-a"), (sid_b, "icon-b")}


class TestRealAssemblerWarmUpProvenance:
    """Plan 148 T3(d) — GROUP regression against the REAL, unpatched
    ``assemble_station_operational_inputs`` path. The rest of this suite
    monkeypatches the assembler out (``_patch_station_assembler``), so it has
    ZERO coverage of the warm-up-loading code this plan refactors — even
    though the GROUP call site (``assemble_group_operational_inputs`` ->
    ``assemble_station_operational_inputs``, byte-for-byte unchanged, D2) is
    exactly what this test exercises. Proves the ``load_warm_up_state``
    extraction leaves GROUP warm-up provenance unaffected: two stations with
    DIFFERENT per-station stored state (one FRESH, one absent) each get their
    own correct provenance from the single per-station assembler call.
    """

    def test_group_warm_up_provenance_matches_per_station_store_state(
        self,
    ) -> None:
        sid_a = StationId(uuid4())
        sid_b = StationId(uuid4())
        group = _make_group(sid_a, sid_b)

        state_store = FakeModelStateStore()
        state_store.store_state(
            sid_a, _MODEL_ID, ensure_utc(_ISSUE - timedelta(hours=1)), b"group-state-a"
        )
        # sid_b has NO stored state -> COLD_START.

        result = service.assemble_group_operational_inputs(
            group=group,
            model=FakeGroupForecastModel(),
            model_id=_MODEL_ID,
            issue_time=_ISSUE,
            cycle_time=_CYCLE,
            nwp_source_by_station={sid_a: "icon_ch2_eps", sid_b: "icon_ch2_eps"},
            forcing_source=FakeWeatherReanalysisSource(),
            weather_forecast_store=FakeWeatherForecastStore(),
            obs_store=FakeObservationStore(),
            station_store=FakeStationStore(),
            basin_store=FakeBasinStore(),
            model_state_store=state_store,
            clock=_clock,
            forecast_horizon_steps=2,
            time_step=_STEP,
        )

        assert result is not None
        _, metadata_by_station = result
        assert metadata_by_station[sid_a].warm_up_source == WarmUpSource.FRESH
        assert metadata_by_station[sid_a].warm_up_state_age_hours is not None
        assert metadata_by_station[sid_a].warm_up_state_age_hours < 24.0
        assert metadata_by_station[sid_b].warm_up_source == WarmUpSource.COLD_START
        assert metadata_by_station[sid_b].warm_up_state_age_hours is None


class TestRealRunGroupForecastRegression:
    """Plan 148 T3(d) — forecast-facing regression through the REAL, unpatched
    ``run_group_forecast`` path, fed by the REAL ``assemble_group_operational_inputs``
    (no monkeypatching anywhere in the chain). ``TestRealAssemblerWarmUpProvenance``
    above only asserts on the intermediate ``OperationalInputMetadata`` — it never
    calls ``run_group_forecast``, so it has zero coverage of whether that provenance
    actually reaches the resulting ``OperationalForecast`` objects. This proves it
    does: two stations with different seeded warm-up state each get correct
    per-forecast ``warm_up_source``/``warm_up_state_age_hours`` AND the
    corresponding ``input_quality_flags``.
    """

    def test_forecast_warm_up_provenance_and_input_quality_flags(self) -> None:
        sid_a = StationId(uuid4())
        sid_b = StationId(uuid4())
        group = _make_group(sid_a, sid_b)

        state_store = FakeModelStateStore()
        state_store.store_state(
            sid_a, _MODEL_ID, ensure_utc(_ISSUE - timedelta(hours=1)), b"group-state-a"
        )
        # sid_b has NO stored state -> COLD_START.

        assemble_result = service.assemble_group_operational_inputs(
            group=group,
            model=FakeGroupForecastModel(),
            model_id=_MODEL_ID,
            issue_time=_ISSUE,
            cycle_time=_CYCLE,
            nwp_source_by_station={sid_a: "icon_ch2_eps", sid_b: "icon_ch2_eps"},
            forcing_source=FakeWeatherReanalysisSource(),
            weather_forecast_store=FakeWeatherForecastStore(),
            obs_store=FakeObservationStore(),
            station_store=FakeStationStore(),
            basin_store=FakeBasinStore(),
            model_state_store=state_store,
            clock=_clock,
            forecast_horizon_steps=2,
            time_step=_STEP,
        )
        assert assemble_result is not None
        group_inputs, metadata_by_station = assemble_result

        artifact_store = FakeModelArtifactStore()
        _seed_group_artifact(artifact_store, group)
        model = _BatchGroupModel(
            {
                sid_a: ({"discharge": _make_ensemble(sid_a, 10.0)}, b"new-state-a"),
                sid_b: ({"discharge": _make_ensemble(sid_b, 20.0)}, b"new-state-b"),
            }
        )

        results = _call_run_group_forecast(
            group=group,
            group_inputs=group_inputs,
            metadata_by_station=metadata_by_station,
            model=model,
            artifact_store=artifact_store,
        )

        assert set(results) == {sid_a, sid_b}
        forecast_a = results[sid_a].forecasts[0]
        forecast_b = results[sid_b].forecasts[0]

        assert forecast_a.warm_up_source == WarmUpSource.FRESH
        assert forecast_a.warm_up_state_age_hours is not None
        assert forecast_a.warm_up_state_age_hours < 24.0
        assert not any(
            flag.category == InputQualityCategory.WARM_UP
            for flag in forecast_a.input_quality_flags
        )

        assert forecast_b.warm_up_source == WarmUpSource.COLD_START
        assert forecast_b.warm_up_state_age_hours is None
        assert any(
            flag.category == InputQualityCategory.WARM_UP
            and flag.level == InputQualityLevel.DEGRADED
            for flag in forecast_b.input_quality_flags
        )


def test_discover_group_runs_only_group_scoped_models() -> None:
    group_model_group = _make_group(StationId(uuid4()))
    station_model_group = _make_group(StationId(uuid4()))
    group_store = FakeStationGroupStore()
    group_store.store_group(group_model_group)
    group_store.store_group(station_model_group)
    group_store.store_group_model_assignment(
        GroupModelAssignment(
            group_id=group_model_group.id,
            model_id=_MODEL_ID,
            time_step=_STEP,
            status=ModelAssignmentStatus.ACTIVE,
            priority=1,
            created_at=_ISSUE,
        )
    )
    group_store.store_group_model_assignment(
        GroupModelAssignment(
            group_id=station_model_group.id,
            model_id=_OTHER_MODEL_ID,
            time_step=_STEP,
            status=ModelAssignmentStatus.ACTIVE,
            priority=1,
            created_at=_ISSUE,
        )
    )

    runs = service.discover_group_runs(
        {
            _MODEL_ID: FakeGroupForecastModel(),
            _OTHER_MODEL_ID: FakeStationForecastModel(),
        },
        group_store,
    )

    assert runs == [(group_model_group, _MODEL_ID)]


def test_run_group_forecast_returns_station_results() -> None:
    sid_a = StationId(uuid4())
    sid_b = StationId(uuid4())
    group = _make_group(sid_a, sid_b)
    group_inputs = _make_group_inputs(group)
    artifact_store = FakeModelArtifactStore()
    artifact_id = _seed_group_artifact(artifact_store, group)
    ensembles = {
        sid_a: {"discharge": _make_ensemble(sid_a, 10.0)},
        sid_b: {"discharge": _make_ensemble(sid_b, 20.0)},
    }
    model = _BatchGroupModel(
        {
            sid_a: (ensembles[sid_a], b"state-a"),
            sid_b: (ensembles[sid_b], b"state-b"),
        }
    )

    results = _call_run_group_forecast(
        group=group,
        group_inputs=group_inputs,
        metadata_by_station=_make_metadata_by_station(group_inputs.station_ids),
        model=model,
        artifact_store=artifact_store,
    )

    assert set(results) == {sid_a, sid_b}
    assert model.deserialize_calls == [b"group-artifact"]
    assert model.predict_calls == 1
    assert model.predict_inputs is not None
    evidence = results[sid_a].forecasts[0].evidence
    assert evidence is not None
    assert evidence.snapshot is not None
    captured_frames = restore_snapshot(evidence.snapshot)["frames"]
    assert restore_frame(captured_frames["past_targets"]).equals(
        model.predict_inputs.past_targets
    )
    assert restore_frame(captured_frames["future_dynamic"]).equals(
        model.predict_inputs.future_dynamic
    )
    for sid, expected_state in [(sid_a, b"state-a"), (sid_b, b"state-b")]:
        station_result = results[sid]
        assert station_result.station_id == sid
        assert station_result.model_id == _MODEL_ID
        assert station_result.artifact_id == artifact_id
        assert station_result.new_state == expected_state
        assert station_result.ensembles == ensembles[sid]
        assert len(station_result.forecasts) == 1
        forecast = station_result.forecasts[0]
        assert forecast.station_id == sid
        assert forecast.model_id == _MODEL_ID
        assert forecast.model_artifact_id == artifact_id
        assert forecast.ensemble is ensembles[sid]["discharge"]
        assert forecast.status == ForecastStatus.RAW
        assert forecast.qc_status == QcStatus.QC_PASSED
        assert forecast.issued_at == _ISSUE
        assert forecast.nwp_cycle_reference_time == _CYCLE
        assert forecast.nwp_cycle_source == NwpCycleSource.PRIMARY


def test_run_group_forecast_applies_water_level_datum() -> None:
    sid = StationId(uuid4())
    group = _make_group(sid)
    group_inputs = _make_group_inputs(group)
    artifact_store = FakeModelArtifactStore()
    _seed_group_artifact(artifact_store, group)
    model = _BatchGroupModel(
        {sid: ({"water_level": _make_ensemble(sid, 261.0, "water_level")}, None)}
    )

    results = _call_run_group_forecast(
        group=group,
        group_inputs=group_inputs,
        metadata_by_station=_make_metadata_by_station(group_inputs.station_ids),
        model=model,
        artifact_store=artifact_store,
        qc_checker=ForecastOutputQualityChecker(),
        qc_rules=_water_level_qc_rules(),
        water_level_datums_masl={sid: 260.0},
    )

    assert set(results) == {sid}
    forecast = results[sid].forecasts[0]
    assert forecast.qc_status == QcStatus.QC_PASSED
    assert forecast.ensemble.values["value"].min() == 261.0


def test_run_group_forecast_skips_water_level_range_when_datum_missing() -> None:
    sid = StationId(uuid4())
    group = _make_group(sid)
    group_inputs = _make_group_inputs(group)
    artifact_store = FakeModelArtifactStore()
    _seed_group_artifact(artifact_store, group)
    model = _BatchGroupModel(
        {sid: ({"water_level": _make_ensemble(sid, 261.0, "water_level")}, None)}
    )

    results = _call_run_group_forecast(
        group=group,
        group_inputs=group_inputs,
        metadata_by_station=_make_metadata_by_station(group_inputs.station_ids),
        model=model,
        artifact_store=artifact_store,
        qc_checker=ForecastOutputQualityChecker(),
        qc_rules=_water_level_qc_rules(),
        water_level_datums_masl={sid: None},
    )

    assert set(results) == {sid}
    assert results[sid].forecasts[0].qc_status == QcStatus.QC_PASSED


def test_run_group_forecast_no_active_artifact_returns_empty() -> None:
    sid = StationId(uuid4())
    group = _make_group(sid)
    group_inputs = _make_group_inputs(group)
    model = _BatchGroupModel({sid: ({"discharge": _make_ensemble(sid, 10.0)}, None)})

    results = _call_run_group_forecast(
        group=group,
        group_inputs=group_inputs,
        metadata_by_station=_make_metadata_by_station(group_inputs.station_ids),
        model=model,
        artifact_store=FakeModelArtifactStore(),
    )

    assert results == {}
    assert model.deserialize_calls == []
    assert model.predict_calls == 0


def test_run_group_forecast_omits_station_with_qc_failed_parameter() -> None:
    sid_a = StationId(uuid4())
    sid_b = StationId(uuid4())
    group = _make_group(sid_a, sid_b)
    group_inputs = _make_group_inputs(group)
    artifact_store = FakeModelArtifactStore()
    _seed_group_artifact(artifact_store, group)
    model = _BatchGroupModel(
        {
            sid_a: ({"discharge": _make_ensemble(sid_a, 10.0)}, b"state-a"),
            sid_b: ({"discharge": _make_ensemble(sid_b, 20.0)}, b"state-b"),
        }
    )

    results = _call_run_group_forecast(
        group=group,
        group_inputs=group_inputs,
        metadata_by_station=_make_metadata_by_station(group_inputs.station_ids),
        model=model,
        artifact_store=artifact_store,
        qc_checker=_QcChecker(failed_station_id=sid_b),
    )

    assert set(results) == {sid_a}
    assert results[sid_a].new_state == b"state-a"


def test_rejected_payload_populated_for_the_qc_failed_station_only() -> None:
    """Plan 404 T2/D3: group rejection is per station — the outcome's
    `.rejected` carries exactly the failing station's payload, with the
    group_id set, while the sibling's forecast is unaffected."""
    sid_a = StationId(uuid4())
    sid_b = StationId(uuid4())
    group = _make_group(sid_a, sid_b)
    group_inputs = _make_group_inputs(group)
    artifact_store = FakeModelArtifactStore()
    _seed_group_artifact(artifact_store, group)
    model = _BatchGroupModel(
        {
            sid_a: ({"discharge": _make_ensemble(sid_a, 10.0)}, b"state-a"),
            sid_b: ({"discharge": _make_ensemble(sid_b, 20.0)}, b"state-b"),
        }
    )

    outcome = _call_run_group_forecast_outcome(
        group=group,
        group_inputs=group_inputs,
        metadata_by_station=_make_metadata_by_station(group_inputs.station_ids),
        model=model,
        artifact_store=artifact_store,
        qc_checker=_QcChecker(failed_station_id=sid_b),
    )

    assert set(outcome.results) == {sid_a}
    assert len(outcome.rejected) == 1
    rejected = outcome.rejected[0]
    assert rejected.station_id == sid_b
    assert rejected.group_id == group.id
    assert len(rejected.parameters) == 1
    assert rejected.parameters[0].qc_status == QcStatus.QC_FAILED


def test_group_forecast_error_carries_rejected_so_far_when_a_later_station_raises() -> (
    None
):
    """Plan 404 T2: station A rejected, then station B raises an ordinary
    error — the group call raises GroupForecastError carrying A's rejection
    and the original exception; the flow skips the group exactly as today
    (proven at the flow layer; this proves the service raises the right
    thing)."""

    class _FailThenRaiseChecker:
        def __init__(self, failed_station_id: StationId, raising_station_id: StationId):
            self.failed_station_id = failed_station_id
            self.raising_station_id = raising_station_id

        def check(
            self,
            ensemble,
            rule_set,
            qc_overrides,
            baselines,
            skipped_rule_ids=frozenset(),
        ):  # noqa: ANN001
            if ensemble.station_id == self.raising_station_id:
                raise RuntimeError("boom checking station B")
            if ensemble.station_id == self.failed_station_id:
                return [
                    QcFlag(
                        rule_id="range_check",
                        rule_version="1.0",
                        status=QcStatus.QC_FAILED,
                        detail="failed for test",
                    )
                ]
            return []

    sid_a = StationId(uuid4())
    sid_b = StationId(uuid4())
    group = _make_group(sid_a, sid_b)
    group_inputs = _make_group_inputs(group)
    artifact_store = FakeModelArtifactStore()
    _seed_group_artifact(artifact_store, group)
    model = _BatchGroupModel(
        {
            sid_a: ({"discharge": _make_ensemble(sid_a, 10.0)}, b"state-a"),
            sid_b: ({"discharge": _make_ensemble(sid_b, 20.0)}, b"state-b"),
        }
    )

    with pytest.raises(GroupForecastError) as exc_info:
        _call_run_group_forecast_outcome(
            group=group,
            group_inputs=group_inputs,
            metadata_by_station=_make_metadata_by_station(group_inputs.station_ids),
            model=model,
            artifact_store=artifact_store,
            qc_checker=_FailThenRaiseChecker(
                failed_station_id=sid_a, raising_station_id=sid_b
            ),
        )

    err = exc_info.value
    assert len(err.rejected) == 1
    assert err.rejected[0].station_id == sid_a
    assert isinstance(err.original, RuntimeError)
    assert "boom checking station B" in str(err.original)


def test_run_group_forecast_logs_missing_station_output() -> None:
    import structlog.testing

    sid_a = StationId(uuid4())
    sid_b = StationId(uuid4())
    group = _make_group(sid_a, sid_b)
    group_inputs = _make_group_inputs(group)
    artifact_store = FakeModelArtifactStore()
    _seed_group_artifact(artifact_store, group)
    model = _BatchGroupModel(
        {
            sid_a: (
                {"discharge": _make_ensemble(sid_a, 10.0)},
                b"state-a",
            )
        }
    )

    with structlog.testing.capture_logs() as captured:
        results = _call_run_group_forecast(
            group=group,
            group_inputs=group_inputs,
            metadata_by_station=_make_metadata_by_station(group_inputs.station_ids),
            model=model,
            artifact_store=artifact_store,
        )

    assert set(results) == {sid_a}
    events = [
        event
        for event in captured
        if event.get("event") == "run_group_forecast.batch_missing_station_outputs"
    ]
    assert len(events) == 1
    assert events[0]["station_ids"] == [str(sid_b)]


def test_run_group_forecast_skips_unknown_station_output() -> None:
    import structlog.testing

    sid = StationId(uuid4())
    unknown_sid = StationId(uuid4())
    group = _make_group(sid)
    group_inputs = _make_group_inputs(group)
    artifact_store = FakeModelArtifactStore()
    _seed_group_artifact(artifact_store, group)
    model = _BatchGroupModel(
        {
            sid: ({"discharge": _make_ensemble(sid, 10.0)}, b"state"),
            unknown_sid: (
                {"discharge": _make_ensemble(unknown_sid, 99.0)},
                b"unknown-state",
            ),
        }
    )

    with structlog.testing.capture_logs() as captured:
        results = _call_run_group_forecast(
            group=group,
            group_inputs=group_inputs,
            metadata_by_station=_make_metadata_by_station(group_inputs.station_ids),
            model=model,
            artifact_store=artifact_store,
        )

    assert set(results) == {sid}
    events = [
        event
        for event in captured
        if event.get("event") == "run_group_forecast.batch_unexpected_station_output"
    ]
    assert len(events) == 1
    assert events[0]["station_id"] == str(unknown_sid)


def test_run_group_forecast_logs_empty_batch_output() -> None:
    import structlog.testing

    sid = StationId(uuid4())
    group = _make_group(sid)
    group_inputs = _make_group_inputs(group)
    artifact_store = FakeModelArtifactStore()
    _seed_group_artifact(artifact_store, group)

    with structlog.testing.capture_logs() as captured:
        results = _call_run_group_forecast(
            group=group,
            group_inputs=group_inputs,
            metadata_by_station=_make_metadata_by_station(group_inputs.station_ids),
            model=_BatchGroupModel({}),
            artifact_store=artifact_store,
        )

    assert results == {}
    assert any(
        event.get("event") == "run_group_forecast.batch_empty" for event in captured
    )
    assert any(
        event.get("event") == "run_group_forecast.batch_missing_station_outputs"
        for event in captured
    )


def test_run_group_forecast_model_output_error_returns_empty() -> None:
    sid = StationId(uuid4())
    group = _make_group(sid)
    group_inputs = _make_group_inputs(group)
    artifact_store = FakeModelArtifactStore()
    _seed_group_artifact(artifact_store, group)

    with structlog.testing.capture_logs() as captured:
        results = _call_run_group_forecast(
            group=group,
            group_inputs=group_inputs,
            metadata_by_station=_make_metadata_by_station(group_inputs.station_ids),
            model=_BatchGroupModel(exc=ModelOutputError("bad output")),
            artifact_store=artifact_store,
        )

    assert results == {}
    # Cross-check review 2026-09-09: this asserted only `results == {}`, so both
    # group `forcing_gaps` calls could be deleted and it stayed green. A failing
    # batch must still record WHY the forcing was short — the whole point of the
    # blocker fix. `_make_group_inputs` supplies no past forcing, so every
    # declared series is a total gap.
    failures = [
        event
        for event in captured
        if event.get("event") == "run_group_forecast.predict_batch_failed"
    ]
    assert failures, "no predict_batch_failed event was logged"
    gaps = failures[0].get("forcing_gaps")
    assert gaps, f"the failure carried no forcing diagnosis: {failures[0]}"
    assert str(sid) in gaps


def test_run_group_forecast_intact_forcing_adds_no_gap_noise() -> None:
    """The contrast case: without it, always emitting gap text would pass the
    test above and tell an operator nothing."""
    sid = StationId(uuid4())
    group = _make_group(sid)
    group_inputs = _make_group_inputs(group, complete_past_dynamic=True)
    artifact_store = FakeModelArtifactStore()
    _seed_group_artifact(artifact_store, group)

    with structlog.testing.capture_logs() as captured:
        _call_run_group_forecast(
            group=group,
            group_inputs=group_inputs,
            metadata_by_station=_make_metadata_by_station(group_inputs.station_ids),
            model=_BatchGroupModel(exc=ModelOutputError("bad output")),
            artifact_store=artifact_store,
        )

    failures = [
        event
        for event in captured
        if event.get("event") == "run_group_forecast.predict_batch_failed"
    ]
    assert failures
    assert failures[0].get("forcing_gaps") == {}


def test_run_group_forecast_connection_fatal_propagates_store_error() -> None:
    sid = StationId(uuid4())
    group = _make_group(sid)
    group_inputs = _make_group_inputs(group)
    artifact_store = FakeModelArtifactStore()
    _seed_group_artifact(artifact_store, group)

    with pytest.raises(StoreError):
        _call_run_group_forecast(
            group=group,
            group_inputs=group_inputs,
            metadata_by_station=_make_metadata_by_station(group_inputs.station_ids),
            model=_BatchGroupModel(exc=DisconnectionError("connection reset")),
            artifact_store=artifact_store,
        )


class _NwpBatchGroupModel:
    """GROUP model declaring future NWP forcing (Plan 090 Finding 2)."""

    def __init__(
        self,
        batch_result: dict[StationId, tuple[dict[str, ForecastEnsemble], bytes | None]],
    ) -> None:
        from sapphire_flow.types.enums import (
            ArtifactScope,
            EnsembleMode,
            SpatialRepresentation,
        )
        from sapphire_flow.types.model import ModelDataRequirements

        self.artifact_scope = ArtifactScope.GROUP
        self.data_requirements = ModelDataRequirements(
            target_parameters=frozenset({"discharge"}),
            past_dynamic_features=frozenset(),
            future_dynamic_features=frozenset({"precipitation"}),
            static_features=frozenset(),
            supported_time_steps=frozenset({_STEP}),
            lookback_steps=1,
            forecast_horizon_steps=2,
            spatial_input_type=SpatialRepresentation.BASIN_AVERAGE,
            ensemble_mode=EnsembleMode.SINGLE,
        )
        self.batch_result = batch_result
        self.predict_calls = 0
        self.predict_inputs: GroupModelInputs | None = None
        self.deserialize_calls: list[bytes] = []

    def deserialize_artifact(self, raw: bytes) -> bytes:
        self.deserialize_calls.append(raw)
        return raw

    def predict_batch(
        self,
        artifact: object,
        inputs: GroupModelInputs,
        rng: random.Random,
    ) -> dict[StationId, tuple[dict[str, ForecastEnsemble], bytes | None]]:
        self.predict_calls += 1
        self.predict_inputs = inputs
        return {sid: self.batch_result[sid] for sid in inputs.station_ids}


def _precip_group_inputs(group: StationGroup, future_rows: int) -> GroupModelInputs:
    station_inputs: list[StationModelInputs] = []
    for sid in sorted(group.station_ids, key=str):
        times = [_ISSUE + (i + 1) * _STEP for i in range(future_rows)]
        future_dynamic = _time_frame(
            {"timestamp": list(times), "precipitation": [1.0] * future_rows}
        )
        station_inputs.append(
            StationModelInputs(
                station_id=sid,
                data=StationInputData(
                    past_targets=_time_frame(
                        {"timestamp": [_ISSUE], "discharge": [10.0]}
                    ),
                    past_dynamic=_time_frame(
                        {"timestamp": [_ISSUE], "precipitation": [1.0]}
                    ),
                    future_dynamic=future_dynamic,
                    static=None,
                ),
                issue_time=_ISSUE,
                forecast_horizon_steps=2,
                time_step=_STEP,
            )
        )
    return GroupModelInputs(
        group_id=group.id,
        station_ids=tuple(si.station_id for si in station_inputs),
        past_targets=service._stack_station_frames(
            [(si.station_id, si.data.past_targets) for si in station_inputs]
        ),
        past_dynamic=service._stack_station_frames(
            [(si.station_id, si.data.past_dynamic) for si in station_inputs]
        ),
        future_dynamic=service._stack_station_frames(
            [(si.station_id, si.data.future_dynamic) for si in station_inputs]
        ),
        static=None,
        issue_time=_ISSUE,
        forecast_horizon_steps=2,
        time_step=_STEP,
    )


class TestGroupCoverageGuard:
    """Plan 090 Finding 2: the GROUP path enforces the same D1 coverage guard
    before ``predict_batch`` so an NWP-consuming group model cannot emit a
    truncated batch forecast when a member station's future frame is short.
    """

    def test_short_future_frame_preserves_healthy_member(self) -> None:
        sid_a = StationId(uuid4())
        sid_b = StationId(uuid4())
        group = _make_group(sid_a, sid_b)
        # Only B is short; A must still run with the same group/artifact identity.
        group_inputs = _precip_group_inputs(group, future_rows=2)
        group_inputs = replace(
            group_inputs,
            future_dynamic=group_inputs.future_dynamic.filter(
                (pl.col("station_id") != str(sid_b))
                | (pl.col("timestamp") == _ISSUE + _STEP)
            ),
        )
        artifact_store = FakeModelArtifactStore()
        _seed_group_artifact(artifact_store, group)
        model = _NwpBatchGroupModel(
            {
                sid_a: ({"discharge": _make_ensemble(sid_a, 10.0)}, None),
                sid_b: ({"discharge": _make_ensemble(sid_b, 20.0)}, None),
            }
        )

        outcome = _call_run_group_forecast_outcome(
            group=group,
            group_inputs=group_inputs,
            metadata_by_station=_make_metadata_by_station(group_inputs.station_ids),
            model=model,  # type: ignore[arg-type]
            artifact_store=artifact_store,
        )

        assert set(outcome.results) == {sid_a}
        assert set(outcome.expected_station_ids) == {sid_a, sid_b}
        assert outcome.unavailable_members == (
            service.GroupMemberInputIssue(
                station_id=sid_b,
                reason=service.GroupMemberInputReason.INSUFFICIENT_FUTURE,
            ),
        )
        assert model.predict_calls == 1
        assert model.predict_inputs is not None
        assert model.predict_inputs.station_ids == (sid_a,)
        assert model.predict_inputs.group_id == group.id
        assert group.station_ids == frozenset({sid_a, sid_b})

    def test_adequate_future_frame_runs_group_model(self) -> None:
        sid_a = StationId(uuid4())
        sid_b = StationId(uuid4())
        group = _make_group(sid_a, sid_b)
        group_inputs = _precip_group_inputs(group, future_rows=2)
        artifact_store = FakeModelArtifactStore()
        _seed_group_artifact(artifact_store, group)
        model = _NwpBatchGroupModel(
            {
                sid_a: ({"discharge": _make_ensemble(sid_a, 10.0)}, None),
                sid_b: ({"discharge": _make_ensemble(sid_b, 20.0)}, None),
            }
        )

        results = _call_run_group_forecast(
            group=group,
            group_inputs=group_inputs,
            metadata_by_station=_make_metadata_by_station(group_inputs.station_ids),
            model=model,  # type: ignore[arg-type]
            artifact_store=artifact_store,
        )

        assert set(results) == {sid_a, sid_b}
        assert model.predict_calls == 1


class TestUncheckedObservationProvenanceReachesTheGroupForecast:
    """Plan 316 T2 verification: the ``DEGRADED``/``OBSERVATION`` flag must be
    readable at GROUP level, not merely set inside the loader. Driven by the
    REAL ``assemble_group_operational_inputs`` — the per-station assembler is
    what classifies the coverage, so hand-built metadata would prove nothing
    about whether the group route carries it."""

    @staticmethod
    def _seed(
        obs_store: FakeObservationStore, sid: StationId, qc: QcStatus, seed: int
    ) -> None:
        # A distinct seed per station: `make_observation` derives the
        # observation id from the rng, so a shared one would make the second
        # station's rows collide with the first's in the fake store.
        rng = random.Random(seed)
        lookback = FakeGroupForecastModel.data_requirements.lookback_steps
        obs_store.store_observations(
            [
                make_observation(
                    station_id=sid,
                    parameter="discharge",
                    value=10.0,
                    timestamp=ensure_utc(_ISSUE - (lookback - step) * _STEP),
                    qc_status=qc,
                    rng=rng,
                )
                for step in range(lookback)
            ]
        )

    def test_only_the_unchecked_station_is_degraded_on_observation(self) -> None:
        unchecked_sid = StationId(uuid4())
        checked_sid = StationId(uuid4())
        group = _make_group(unchecked_sid, checked_sid)

        obs_store = FakeObservationStore()
        self._seed(obs_store, unchecked_sid, QcStatus.QC_UNCHECKED, seed=316)
        self._seed(obs_store, checked_sid, QcStatus.QC_PASSED, seed=317)

        state_store = FakeModelStateStore()
        for sid in (unchecked_sid, checked_sid):
            state_store.store_state(
                sid, _MODEL_ID, ensure_utc(_ISSUE - timedelta(hours=1)), b"state"
            )

        assemble_result = service.assemble_group_operational_inputs(
            group=group,
            model=FakeGroupForecastModel(),
            model_id=_MODEL_ID,
            issue_time=_ISSUE,
            cycle_time=_CYCLE,
            nwp_source_by_station={
                unchecked_sid: "icon_ch2_eps",
                checked_sid: "icon_ch2_eps",
            },
            forcing_source=FakeWeatherReanalysisSource(),
            weather_forecast_store=FakeWeatherForecastStore(),
            obs_store=obs_store,
            station_store=FakeStationStore(),
            basin_store=FakeBasinStore(),
            model_state_store=state_store,
            clock=_clock,
            forecast_horizon_steps=2,
            time_step=_STEP,
        )
        assert assemble_result is not None
        group_inputs, metadata_by_station = assemble_result

        artifact_store = FakeModelArtifactStore()
        _seed_group_artifact(artifact_store, group)
        results = _call_run_group_forecast(
            group=group,
            group_inputs=group_inputs,
            metadata_by_station=metadata_by_station,
            model=_BatchGroupModel(
                {
                    unchecked_sid: (
                        {"discharge": _make_ensemble(unchecked_sid, 10.0)},
                        None,
                    ),
                    checked_sid: (
                        {"discharge": _make_ensemble(checked_sid, 20.0)},
                        None,
                    ),
                }
            ),
            artifact_store=artifact_store,
        )

        def _observation_levels(sid: StationId) -> list[InputQualityLevel]:
            return [
                flag.level
                for flag in results[sid].forecasts[0].input_quality_flags
                if flag.category == InputQualityCategory.OBSERVATION
            ]

        assert _observation_levels(unchecked_sid) == [InputQualityLevel.DEGRADED]
        assert _observation_levels(checked_sid) == []
        assert (
            results[unchecked_sid].forecasts[0].input_quality
            is InputQualityLevel.DEGRADED
        )


class TestGroupMemberInputIsolation:
    @pytest.mark.parametrize("unused", [None, 7, "unread"])
    def test_undeclared_static_does_not_poison_group(
        self, monkeypatch: MonkeyPatch, unused: object
    ) -> None:
        a, b = StationId(UUID(int=1)), StationId(UUID(int=2))
        model = FakeGroupForecastModel()
        model.data_requirements = replace(
            model.data_requirements, static_features=frozenset({"area"})
        )
        _patch_station_assembler(
            monkeypatch,
            {
                a: (
                    _make_station_inputs(
                        a, 1.0, pl.DataFrame({"area": [1.0], "unused": [unused]})
                    ),
                    _make_metadata(1.0),
                ),
                b: (
                    _make_station_inputs(
                        b, 2.0, pl.DataFrame({"area": [2.0], "unused": [3.0]})
                    ),
                    _make_metadata(2.0),
                ),
            },
            [],
        )
        assembled = _call_assemble_group(_make_group(a, b), {a: "nwp", b: "nwp"}, model)
        assert assembled is not None
        inputs, _ = assembled
        assert inputs.station_ids == (a, b)
        assert inputs.static is not None
        assert inputs.static.columns == ["station_id", "area"]

    @pytest.mark.parametrize(
        "bad_static",
        [
            None,
            pl.DataFrame({"other": [1.0]}),
            pl.DataFrame({"area": [None]}),
            pl.DataFrame({"area": [float("nan")]}),
        ],
    )
    def test_missing_declared_static_is_member_local(
        self, monkeypatch: MonkeyPatch, bad_static: pl.DataFrame | None
    ) -> None:
        a, b = StationId(UUID(int=1)), StationId(UUID(int=2))
        model = FakeGroupForecastModel()
        model.data_requirements = replace(
            model.data_requirements, static_features=frozenset({"area"})
        )
        _patch_station_assembler(
            monkeypatch,
            {
                a: (_make_station_inputs(a, 1.0, bad_static), _make_metadata(1.0)),
                b: (
                    _make_station_inputs(b, 2.0, pl.DataFrame({"area": [2.0]})),
                    _make_metadata(2.0),
                ),
            },
            [],
        )
        with structlog.testing.capture_logs() as logs:
            assembled = _call_assemble_group(
                _make_group(a, b), {a: "nwp", b: "nwp"}, model
            )
        assert assembled is not None
        inputs, metadata = assembled
        assert inputs.station_ids == (b,)
        assert metadata[b].nwp_age_hours == 2.0
        assert any(
            row.get("station_id") == str(a)
            and row.get("reason") == "missing_declared_static"
            for row in logs
        )

    def test_empty_past_forcing_conforms_without_refusing_member(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        a, b = StationId(UUID(int=1)), StationId(UUID(int=2))
        bad = _make_station_inputs(a, 1.0)
        bad = replace(bad, data=replace(bad.data, past_dynamic=pl.DataFrame()))
        good = _make_station_inputs(b, 2.0, complete_past_dynamic=True)
        _patch_station_assembler(
            monkeypatch,
            {a: (bad, _make_metadata(1.0)), b: (good, _make_metadata(2.0))},
            [],
        )
        assembled = _call_assemble_group(_make_group(a, b), {a: "nwp", b: "nwp"})
        assert assembled is not None
        inputs, _ = assembled
        assert inputs.station_ids == (a, b)
        missing = inputs.for_station(a).past_dynamic
        assert missing.height == 720
        assert missing["precipitation"].null_count() == 720
        assert missing.schema["precipitation"] == pl.Float64
        assert_frame_equal(inputs.for_station(b).past_dynamic, good.data.past_dynamic)

    def test_anticipated_assembly_failure_preserves_sibling(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        from sapphire_flow.exceptions import InsufficientDataError

        a, b = StationId(UUID(int=1)), StationId(UUID(int=2))
        good = _make_station_inputs(b, 2.0)

        def assemble(
            **kwargs: object,
        ) -> tuple[StationModelInputs, OperationalInputMetadata]:
            if kwargs["station_id"] == a:
                raise InsufficientDataError("fixture inputs unavailable")
            return good, _make_metadata(2.0)

        monkeypatch.setattr(service, "assemble_station_operational_inputs", assemble)
        assembled = _call_assemble_group(_make_group(a, b), {a: "nwp", b: "nwp"})
        assert assembled is not None
        inputs, _ = assembled
        assert inputs.station_ids == (b,)


class TestGroupAssemblyContracts:
    @pytest.mark.parametrize(
        "values, expected_ids, dtype",
        [
            ([1, 2.0], (1, 2), pl.Float64),
            ([1.0, 2], (1, 2), pl.Float64),
            ([2**53 + 1, 2**53 + 1], (1, 2), pl.Int64),
            ([2**53 + 1, 2.0], (2,), pl.Float64),
        ],
    )
    def test_declared_static_numeric_types_are_lossless(
        self,
        monkeypatch: MonkeyPatch,
        values: list[int | float],
        expected_ids: tuple[int, ...],
        dtype: pl.DataType,
    ) -> None:
        a, b = StationId(UUID(int=1)), StationId(UUID(int=2))
        model = FakeGroupForecastModel()
        model.data_requirements = replace(
            model.data_requirements, static_features=frozenset({"area"})
        )
        _patch_station_assembler(
            monkeypatch,
            {
                sid: (
                    _make_station_inputs(sid, 1.0, pl.DataFrame({"area": [value]})),
                    _make_metadata(1.0),
                )
                for sid, value in zip((a, b), values, strict=True)
            },
            [],
        )
        assembly = _call_assemble_group_outcome(
            _make_group(a, b), {a: "nwp", b: "nwp"}, model
        )
        assert assembly.expected_station_ids == (a, b)
        assert assembly.inputs is not None
        assert assembly.inputs.station_ids == tuple(
            StationId(UUID(int=n)) for n in expected_ids
        )
        assert assembly.inputs.static is not None
        assert assembly.inputs.static.schema["area"] == dtype
        if dtype == pl.Int64:
            assert assembly.inputs.static["area"].to_list() == values
        if len(expected_ids) == 1:
            assert assembly.unavailable_members == (
                service.GroupMemberInputIssue(
                    station_id=a,
                    reason=service.GroupMemberInputReason.DECLARED_STATIC_NOT_REPRESENTABLE,
                ),
            )

    def test_model_without_static_requirements_receives_no_static_frame(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        a, b = StationId(UUID(int=1)), StationId(UUID(int=2))
        _patch_station_assembler(
            monkeypatch,
            {
                a: (
                    _make_station_inputs(a, 1.0, pl.DataFrame({"unused": [None]})),
                    _make_metadata(1.0),
                ),
                b: (
                    _make_station_inputs(b, 2.0, pl.DataFrame({"unused": [3.0]})),
                    _make_metadata(2.0),
                ),
            },
            [],
        )
        assembly = _call_assemble_group_outcome(_make_group(a, b), {a: "nwp", b: "nwp"})
        assert assembly.inputs is not None
        assert assembly.inputs.static is None
        assert assembly.inputs.station_ids == (a, b)

    def test_all_unavailable_retains_expected_roster_and_reasons(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        a, b = StationId(UUID(int=1)), StationId(UUID(int=2))
        _patch_station_assembler(monkeypatch, {a: None}, [])
        assembly = _call_assemble_group_outcome(_make_group(a, b), {a: "nwp"})
        assert assembly.inputs is None
        assert assembly.expected_station_ids == (a, b)
        assert assembly.unavailable_members == (
            service.GroupMemberInputIssue(
                station_id=a, reason=service.GroupMemberInputReason.CADENCE_MISMATCH
            ),
            service.GroupMemberInputIssue(
                station_id=b,
                reason=service.GroupMemberInputReason.MISSING_FORECAST_BINDING,
            ),
        )

    @pytest.mark.parametrize(
        "future",
        [
            pl.DataFrame(),
            _time_frame({"timestamp": [_ISSUE + _STEP], "precipitation": [1.0]}),
        ],
    )
    def test_missing_or_short_future_is_isolated_before_stack(
        self, monkeypatch: MonkeyPatch, future: pl.DataFrame
    ) -> None:
        a, b = StationId(UUID(int=1)), StationId(UUID(int=2))
        group = _make_group(a, b)
        model = FakeGroupForecastModel()
        model.data_requirements = _NwpBatchGroupModel({}).data_requirements
        inputs = _precip_group_inputs(group, future_rows=2)
        _patch_station_assembler(
            monkeypatch,
            {
                sid: (
                    StationModelInputs(
                        station_id=sid,
                        data=replace(inputs.for_station(sid), future_dynamic=future)
                        if sid == a
                        else inputs.for_station(sid),
                        issue_time=_ISSUE,
                        forecast_horizon_steps=2,
                        time_step=_STEP,
                    ),
                    _make_metadata(float(n)),
                )
                for n, sid in enumerate((a, b), 1)
            },
            [],
        )
        assembly = _call_assemble_group_outcome(group, {a: "nwp", b: "nwp"}, model)
        assert assembly.inputs is not None
        assert assembly.inputs.station_ids == (b,)
        assert assembly.expected_station_ids == (a, b)
        assert (
            assembly.unavailable_members[0].reason
            is service.GroupMemberInputReason.INSUFFICIENT_FUTURE
        )
        assert assembly.metadata_by_station[b].nwp_age_hours == 2.0

    @pytest.mark.parametrize(
        "exc",
        [
            RuntimeError("unexpected"),
            StoreError("store failed"),
            DisconnectionError("connection lost"),
        ],
    )
    def test_assembly_does_not_swallow_unexpected_or_store_errors(
        self, monkeypatch: MonkeyPatch, exc: Exception
    ) -> None:
        a = StationId(UUID(int=1))

        def fail(**kwargs: object) -> None:
            raise exc

        monkeypatch.setattr(service, "assemble_station_operational_inputs", fail)
        expected = StoreError if isinstance(exc, DisconnectionError) else type(exc)
        message = (
            "Connection-fatal" if isinstance(exc, DisconnectionError) else str(exc)
        )
        with pytest.raises(expected, match=message):
            _call_assemble_group_outcome(_make_group(a), {a: "nwp"})

    def test_configuration_failure_is_not_assumed_member_local(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        from sapphire_flow.exceptions import ConfigurationError

        a = StationId(UUID(int=1))

        def fail(**kwargs: object) -> None:
            raise ConfigurationError("invalid global declaration")

        monkeypatch.setattr(service, "assemble_station_operational_inputs", fail)
        with pytest.raises(ConfigurationError, match="global declaration"):
            _call_assemble_group_outcome(_make_group(a), {a: "nwp"})

    def test_declared_static_string_numeric_mismatch_is_not_coerced(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        a, b = StationId(UUID(int=1)), StationId(UUID(int=2))
        model = FakeGroupForecastModel()
        model.data_requirements = replace(
            model.data_requirements, static_features=frozenset({"area"})
        )
        _patch_station_assembler(
            monkeypatch,
            {
                a: (
                    _make_station_inputs(a, 1.0, pl.DataFrame({"area": ["bad"]})),
                    _make_metadata(1.0),
                ),
                b: (
                    _make_station_inputs(b, 2.0, pl.DataFrame({"area": [2.0]})),
                    _make_metadata(2.0),
                ),
            },
            [],
        )
        with pytest.raises(pl.exceptions.SchemaError, match="incompatible"):
            _call_assemble_group_outcome(_make_group(a, b), {a: "nwp", b: "nwp"}, model)

    @pytest.mark.parametrize(
        "mode", ["empty", "partial", "order", "null", "empty_schema", "targets"]
    )
    def test_declared_past_schema_conformance(
        self, monkeypatch: MonkeyPatch, mode: str
    ) -> None:
        a, b = StationId(UUID(int=1)), StationId(UUID(int=2))
        good = _make_station_inputs(b, 2.0, complete_past_dynamic=True)
        data = good.data
        frame = data.past_dynamic
        if mode == "empty":
            frame = pl.DataFrame()
        elif mode == "partial":
            frame = frame.drop("temperature")
        elif mode == "order":
            frame = frame.select("temperature", "precipitation", "timestamp")
        elif mode == "null":
            frame = frame.with_columns(pl.lit(None).alias("temperature"))
        elif mode == "empty_schema":
            frame = frame.head(0)
        data = replace(
            data,
            past_dynamic=frame,
            past_targets=pl.DataFrame() if mode == "targets" else data.past_targets,
        )
        bad = replace(good, station_id=a, data=data)
        _patch_station_assembler(
            monkeypatch,
            {a: (bad, _make_metadata(1.0)), b: (good, _make_metadata(2.0))},
            [],
        )
        model = FakeGroupForecastModel()
        model.data_requirements = replace(
            model.data_requirements,
            required_past_targets=frozenset({"discharge"}),
        )
        assembly = _call_assemble_group_outcome(
            _make_group(a, b), {a: "nwp", b: "nwp"}, model
        )
        assert assembly.inputs is not None
        if mode == "targets":
            assert assembly.inputs.station_ids == (b,)
            assert (
                assembly.unavailable_members[0].reason.value
                == "missing_required_target"
            )
        else:
            assert assembly.inputs.station_ids == (a, b)
            actual = assembly.inputs.for_station(a)
            assert actual.past_dynamic.columns == [
                "timestamp",
                "precipitation",
                "temperature",
            ]
            assert actual.past_dynamic.height == 720
            assert actual.past_dynamic.schema["temperature"] == pl.Float64
        assert_frame_equal(
            assembly.inputs.for_station(b).past_dynamic, good.data.past_dynamic
        )

    def test_unexpected_past_column_remains_an_assembly_error(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        a = StationId(UUID(int=1))
        inp = _make_station_inputs(a, 1.0)
        inp = replace(
            inp,
            data=replace(
                inp.data,
                past_dynamic=inp.data.past_dynamic.with_columns(
                    pl.lit(1.0).alias("misnamed")
                ),
            ),
        )
        _patch_station_assembler(monkeypatch, {a: (inp, _make_metadata(1.0))}, [])
        with pytest.raises(
            pl.exceptions.SchemaError, match="Unexpected group input columns"
        ):
            _call_assemble_group_outcome(_make_group(a), {a: "nwp"})

    @pytest.mark.parametrize("fails", [False, True])
    def test_prefill_gap_quality_survives_success_and_failure(
        self, monkeypatch: MonkeyPatch, fails: bool
    ) -> None:
        a, b = StationId(UUID(int=1)), StationId(UUID(int=2))
        group = _make_group(a, b)
        bad = _make_station_inputs(a, 1.0)
        bad = replace(bad, data=replace(bad.data, past_dynamic=pl.DataFrame()))
        good = _make_station_inputs(b, 2.0, complete_past_dynamic=True)
        _patch_station_assembler(
            monkeypatch,
            {a: (bad, _make_metadata(1.0)), b: (good, _make_metadata(2.0))},
            [],
        )
        assembly = _call_assemble_group_outcome(group, {a: "nwp", b: "nwp"})
        assert assembly.inputs is not None
        store = FakeModelArtifactStore()
        _seed_group_artifact(store, group)
        model = _BatchGroupModel(
            {sid: ({"discharge": _make_ensemble(sid, 1.0)}, None) for sid in (a, b)},
            exc=ModelOutputError("fixture refusal") if fails else None,
        )
        with structlog.testing.capture_logs() as logs:
            result = _call_run_group_forecast_outcome(
                group=group,
                group_inputs=assembly.inputs,
                metadata_by_station=assembly.metadata_by_station,
                model=model,
                artifact_store=store,
            )
        if fails:
            failed = next(
                row
                for row in logs
                if row["event"] == "run_group_forecast.predict_batch_failed"
            )
            assert set(failed["forcing_gaps"]) == {str(a)}
        else:
            flags_a = result.results[a].forecasts[0].input_quality_flags
            flags_b = result.results[b].forecasts[0].input_quality_flags
            assert any(
                flag.category is InputQualityCategory.FORCING for flag in flags_a
            )
            assert not any(
                flag.category is InputQualityCategory.FORCING for flag in flags_b
            )

    @pytest.mark.parametrize("tolerance, served", [(0, (2,)), (3, (1, 2))])
    def test_real_fi_max_nan_decides_null_filled_member(
        self, monkeypatch: MonkeyPatch, tolerance: int, served: tuple[int, ...]
    ) -> None:
        from sapphire_flow.adapters import forecast_interface as fi
        from tests.unit.flows.test_run_forecast_cycle_group_fi_resolver import (
            SyntheticGroupFIModel,
        )

        a, b = StationId(UUID(int=1)), StationId(UUID(int=2))
        group = _make_group(a, b)
        raw = SyntheticGroupFIModel()
        spec = raw.input_requirement.dynamic[_STEP].data[
            fi.FISpatialRepresentation.POINT
        ]
        spec.past_known["obs"]["precipitation"] = fi.PastKnownVariable(
            lookback=3, max_nan=tolerance, unit=fi.Unit.MM
        )
        adapter = fi.ForecastInterfaceAdapter(
            raw, station_code_resolver=lambda sid: {a: "gauge-a", b: "gauge-b"}[sid]
        )
        good = _make_station_inputs(b, 2.0)
        good = replace(
            good,
            data=replace(
                good.data,
                past_dynamic=_complete_past_dynamic().select(
                    "timestamp", "precipitation"
                ),
                future_dynamic=_time_frame(
                    {
                        "timestamp": [_ISSUE + n * _STEP for n in range(1, 4)],
                        "precipitation": [1.0] * 3,
                        "temperature": [5.0] * 3,
                    }
                ),
            ),
        )
        bad = replace(
            good, station_id=a, data=replace(good.data, past_dynamic=pl.DataFrame())
        )
        _patch_station_assembler(
            monkeypatch,
            {a: (bad, _make_metadata(1.0)), b: (good, _make_metadata(2.0))},
            [],
        )
        assembly = _call_assemble_group_outcome(group, {a: "nwp", b: "nwp"}, adapter)  # type: ignore[arg-type]
        assert assembly.inputs is not None
        assert assembly.inputs.station_ids == (a, b)
        assert (
            assembly.inputs.for_station(a).past_dynamic["precipitation"].null_count()
            == 3
        )
        store = FakeModelArtifactStore()
        _seed_group_artifact(store, group)
        outcome = _call_run_group_forecast_outcome(
            group=group,
            group_inputs=assembly.inputs,
            metadata_by_station=assembly.metadata_by_station,
            model=adapter,
            artifact_store=store,
        )  # type: ignore[arg-type]
        assert set(outcome.results) == {StationId(UUID(int=n)) for n in served}
        assert outcome.expected_station_ids == (a, b)

    def test_sparse_nonempty_history_keeps_rows_and_model_owned_shortfall(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        from sapphire_flow.adapters import forecast_interface as fi
        from tests.unit.flows.test_run_forecast_cycle_group_fi_resolver import (
            SyntheticGroupFIModel,
        )

        received_lengths: dict[str, int] = {}

        class ShortHistoryGroupModel(SyntheticGroupFIModel):
            def predict(
                self,
                artifact: bytes,
                *,
                inputs: fi.ModelInputs,
                issue_datetime: datetime,
                rng: random.Random,
            ) -> fi.ModelResult:
                result = super().predict(
                    artifact, inputs=inputs, issue_datetime=issue_datetime, rng=rng
                )
                assert isinstance(result, fi.ModelSuccess)
                for code, station in inputs.stations.items():
                    dynamic = station.dynamic[_STEP].data[
                        fi.FISpatialRepresentation.POINT
                    ]
                    length = dynamic.past_known["obs"]["precipitation"].data.height
                    received_lengths[code] = length
                    if length < 3:
                        output = result.output.variables[code]["discharge"]
                        result.output.variables[code]["discharge"] = fi.VariableOutput(
                            metadata=output.metadata,
                            status=fi.VariableStatus.FAILURE,
                            flags=frozenset({fi.ForecastFlag.DATA_AVAILABILITY}),
                        )
                return result

        a, b = StationId(UUID(int=1)), StationId(UUID(int=2))
        group = _make_group(a, b)
        raw = ShortHistoryGroupModel()
        spec = raw.input_requirement.dynamic[_STEP].data[
            fi.FISpatialRepresentation.POINT
        ]
        spec.past_known["obs"]["precipitation"] = fi.PastKnownVariable(
            lookback=3, max_nan=0, unit=fi.Unit.MM
        )
        adapter = fi.ForecastInterfaceAdapter(
            raw, station_code_resolver=lambda sid: {a: "gauge-a", b: "gauge-b"}[sid]
        )
        complete = _time_frame(
            {
                "timestamp": [_ISSUE - n * _STEP for n in (3, 2, 1)],
                "precipitation": [1.0, 2.0, 3.0],
            }
        )
        sparse = complete.filter(pl.col("timestamp") != _ISSUE - 2 * _STEP)
        good = _make_station_inputs(b, 2.0)
        good = replace(
            good,
            data=replace(
                good.data,
                past_dynamic=complete,
                future_dynamic=_time_frame(
                    {
                        "timestamp": [_ISSUE + n * _STEP for n in range(1, 4)],
                        "precipitation": [1.0] * 3,
                        "temperature": [5.0] * 3,
                    }
                ),
            ),
        )
        bad = replace(good, station_id=a, data=replace(good.data, past_dynamic=sparse))
        _patch_station_assembler(
            monkeypatch,
            {
                a: (bad, _make_metadata(1.0)),
                b: (good, _make_metadata(2.0)),
            },
            [],
        )
        assembly = _call_assemble_group_outcome(group, {a: "nwp", b: "nwp"}, adapter)  # type: ignore[arg-type]
        assert assembly.inputs is not None
        assert_frame_equal(assembly.inputs.for_station(a).past_dynamic, sparse)
        store = FakeModelArtifactStore()
        _seed_group_artifact(store, group)
        with structlog.testing.capture_logs() as logs:
            outcome = _call_run_group_forecast_outcome(
                group=group,
                group_inputs=assembly.inputs,
                metadata_by_station=assembly.metadata_by_station,
                model=adapter,
                artifact_store=store,  # type: ignore[arg-type]
            )
        assert received_lengths == {"gauge-a": 2, "gauge-b": 3}
        assert set(outcome.results) == {b}
        gaps = next(
            row["forcing_gaps"]
            for row in logs
            if row["event"] == "run_group_forecast.batch_missing_station_outputs"
        )
        assert set(gaps) == {str(a)}
        assert "1 of 3 missing overall" in gaps[str(a)][0]
        assert not any(
            row["event"] == "forecast_interface.station_input_nan_tolerance_exceeded"
            for row in logs
        )

    @pytest.mark.parametrize("requires_target", [True, False])
    @pytest.mark.parametrize(
        "target_frame",
        [
            pl.DataFrame(),
            _time_frame({"timestamp": [_ISSUE - _STEP], "unrelated": [1.0]}),
        ],
    )
    def test_absent_required_target_is_not_synthetic_tolerable_history(
        self,
        monkeypatch: MonkeyPatch,
        requires_target: bool,
        target_frame: pl.DataFrame,
    ) -> None:
        from sapphire_flow.adapters import forecast_interface as fi
        from tests.unit.flows.test_run_forecast_cycle_group_fi_resolver import (
            SyntheticGroupFIModel,
        )

        a, b = StationId(UUID(int=1)), StationId(UUID(int=2))
        group = _make_group(a, b)
        raw = SyntheticGroupFIModel()
        spec = raw.input_requirement.dynamic[_STEP].data[
            fi.FISpatialRepresentation.POINT
        ]
        spec.past_known["obs"]["precipitation"] = fi.PastKnownVariable(
            lookback=3, max_nan=0, unit=fi.Unit.MM
        )
        if requires_target:
            spec.past_known["obs"]["discharge"] = fi.PastKnownVariable(
                lookback=3, max_nan=3, unit=fi.Unit.M3_PER_S
            )
        else:
            del spec.past_known["obs"]["discharge"]
        adapter = fi.ForecastInterfaceAdapter(
            raw, station_code_resolver=lambda sid: {a: "gauge-a", b: "gauge-b"}[sid]
        )
        good = _make_station_inputs(b, 2.0)
        good = replace(
            good,
            data=replace(
                good.data,
                past_dynamic=_time_frame(
                    {
                        "timestamp": [_ISSUE - n * _STEP for n in (3, 2, 1)],
                        "precipitation": [1.0] * 3,
                    }
                ),
                future_dynamic=_time_frame(
                    {
                        "timestamp": [_ISSUE + n * _STEP for n in range(1, 4)],
                        "precipitation": [1.0] * 3,
                        "temperature": [5.0] * 3,
                    }
                ),
            ),
        )
        bad = replace(
            good, station_id=a, data=replace(good.data, past_targets=target_frame)
        )
        _patch_station_assembler(
            monkeypatch,
            {a: (bad, _make_metadata(1.0)), b: (good, _make_metadata(2.0))},
            [],
        )
        assembly = _call_assemble_group_outcome(group, {a: "nwp", b: "nwp"}, adapter)  # type: ignore[arg-type]
        assert assembly.inputs is not None
        expected = (b,) if requires_target else (a, b)
        assert assembly.inputs.station_ids == expected
        assert assembly.expected_station_ids == (a, b)
        if requires_target:
            assert (
                assembly.unavailable_members[0].reason.value
                == "missing_required_target"
            )
        store = FakeModelArtifactStore()
        _seed_group_artifact(store, group)
        outcome = _call_run_group_forecast_outcome(
            group=group,
            group_inputs=assembly.inputs,
            metadata_by_station=assembly.metadata_by_station,
            model=adapter,
            artifact_store=store,
        )  # type: ignore[arg-type]
        assert set(outcome.results) == set(expected)

    def test_raw_driver_connection_failure_is_fatal(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        import psycopg

        a = StationId(UUID(int=1))

        def fail(**kwargs: object) -> None:
            raise psycopg.errors.AdminShutdown("fixture shutdown")

        monkeypatch.setattr(service, "assemble_station_operational_inputs", fail)
        with pytest.raises(StoreError, match="Connection-fatal"):
            _call_assemble_group_outcome(_make_group(a), {a: "nwp"})

    def test_nonconnection_sql_error_is_not_mislabeled_fatal_or_shortage(
        self, monkeypatch: MonkeyPatch
    ) -> None:
        from sqlalchemy.exc import IntegrityError

        a = StationId(UUID(int=1))

        def fail(**kwargs: object) -> None:
            raise IntegrityError(
                "fixture statement", {}, ValueError("fixture constraint")
            )

        monkeypatch.setattr(service, "assemble_station_operational_inputs", fail)
        with pytest.raises(IntegrityError, match="fixture constraint"):
            _call_assemble_group_outcome(_make_group(a), {a: "nwp"})


class TestFrozenGroupArtifact:
    @pytest.mark.parametrize("case", ["matching", "missing", "foreign", "superseded"])
    def test_never_substitutes_another_active_artifact(self, case: str) -> None:
        sid = StationId(uuid4())
        group = _make_group(sid)
        inputs = _make_group_inputs(group)
        store = FakeModelArtifactStore()
        frozen_id = _seed_group_artifact(store, group)
        if case == "missing":
            frozen_id = ArtifactId(uuid4())
        elif case == "foreign":
            frozen_id = _seed_group_artifact(store, _make_group(StationId(uuid4())))
        elif case == "superseded":
            store.transition_artifact_status(frozen_id, ModelArtifactStatus.SUPERSEDED)
            _seed_group_artifact(store, group)
        model = _BatchGroupModel(
            {sid: ({"discharge": _make_ensemble(sid, 10.0)}, None)}
        )
        outcome = _call_run_group_forecast_outcome(
            group=group,
            group_inputs=inputs,
            metadata_by_station=_make_metadata_by_station(inputs.station_ids),
            model=model,
            artifact_store=store,
            frozen_artifact_id=frozen_id,
        )
        if case == "matching":
            assert outcome.results[sid].artifact_id == frozen_id
            assert model.predict_calls == 1
        else:
            assert outcome.results == {}
            assert model.predict_calls == 0


class TestStatelessGroupExecution:
    @pytest.mark.parametrize("new_state", [b"state", b""])
    def test_rejects_whole_batch_before_qc(self, new_state: bytes) -> None:
        first, second = StationId(uuid4()), StationId(uuid4())
        group = _make_group(first, second)
        inputs = _make_group_inputs(group)
        store = FakeModelArtifactStore()
        artifact_id = _seed_group_artifact(store, group)
        checker = _QcChecker(failed_station_id=second)
        model = _BatchGroupModel(
            {
                first: ({"discharge": _make_ensemble(first, 10.0)}, None),
                second: ({"discharge": _make_ensemble(second, 20.0)}, new_state),
            }
        )
        with pytest.raises(ModelOutputError, match="stateless.*post-state"):
            _call_run_group_forecast_outcome(
                group=group,
                group_inputs=inputs,
                metadata_by_station=_make_metadata_by_station(inputs.station_ids),
                model=model,
                artifact_store=store,
                qc_checker=checker,
                frozen_artifact_id=artifact_id,
                state_policy=service.GroupStatePolicy.STATELESS_ONLY,
            )
        assert checker.checked_station_ids == []

    def test_accepts_stateless_results_without_dropping_qc_rejections(self) -> None:
        first, second = StationId(uuid4()), StationId(uuid4())
        group = _make_group(first, second)
        inputs = _make_group_inputs(group)
        store = FakeModelArtifactStore()
        artifact_id = _seed_group_artifact(store, group)
        model = _BatchGroupModel(
            {
                first: ({"discharge": _make_ensemble(first, 10.0)}, None),
                second: ({"discharge": _make_ensemble(second, 20.0)}, None),
            }
        )
        outcome = _call_run_group_forecast_outcome(
            group=group,
            group_inputs=inputs,
            metadata_by_station=_make_metadata_by_station(inputs.station_ids),
            model=model,
            artifact_store=store,
            qc_checker=_QcChecker(second),
            frozen_artifact_id=artifact_id,
            state_policy=service.GroupStatePolicy.STATELESS_ONLY,
        )
        assert set(outcome.results) == {first}
        assert outcome.results[first].new_state is None
        assert len(outcome.rejected) == 1
        assert outcome.rejected[0].station_id == second


@pytest.mark.parametrize("failed", [False, True])
def test_missing_model_identity_bound_before_qc(failed: bool) -> None:
    sid = StationId(uuid4())
    group = _make_group(sid)
    inputs = _make_group_inputs(group)
    store = FakeModelArtifactStore()
    _seed_group_artifact(store, group)
    ensemble = replace(_make_ensemble(sid, 10.0), model_id=None)
    outcome = _call_run_group_forecast_outcome(
        group=group,
        group_inputs=inputs,
        metadata_by_station=_make_metadata_by_station(inputs.station_ids),
        model=_BatchGroupModel({sid: ({"discharge": ensemble}, None)}),
        artifact_store=store,
        qc_checker=_QcChecker(sid if failed else None),
    )
    actual = (
        outcome.rejected[0].parameters[0].ensemble
        if failed
        else outcome.results[sid].forecasts[0].ensemble
    )
    assert actual.model_id == _MODEL_ID
    assert ensemble.model_id is None


def test_present_wrong_model_identity_is_rejected() -> None:
    sid = StationId(uuid4())
    group = _make_group(sid)
    inputs = _make_group_inputs(group)
    store = FakeModelArtifactStore()
    _seed_group_artifact(store, group)
    ensemble = replace(_make_ensemble(sid, 10.0), model_id=_OTHER_MODEL_ID)
    with pytest.raises(GroupForecastError, match="model identity"):
        _call_run_group_forecast_outcome(
            group=group,
            group_inputs=inputs,
            metadata_by_station=_make_metadata_by_station(inputs.station_ids),
            model=_BatchGroupModel({sid: ({"discharge": ensemble}, None)}),
            artifact_store=store,
        )


@pytest.mark.parametrize("all_gated", [False, True])
def test_group_gate_preserves_exclusions_even_when_model_fails(all_gated: bool) -> None:
    sid_a, sid_b = StationId(uuid4()), StationId(uuid4())
    group = _make_group(sid_a, sid_b)
    inputs = _make_group_inputs(group)
    store = FakeModelArtifactStore()
    _seed_group_artifact(store, group)

    class GatedModel(_BatchGroupModel):
        def assess_group_inputs(
            self, inputs: GroupModelInputs
        ) -> tuple[service.GroupMemberInputIssue, ...]:
            return tuple(
                service.GroupMemberInputIssue(
                    station_id=sid,
                    reason=service.GroupMemberInputReason.INPUTS_UNAVAILABLE,
                )
                for sid in ((sid_a, sid_b) if all_gated else (sid_a,))
            )

    model = GatedModel(exc=ModelOutputError("returned model failure"))
    outcome = _call_run_group_forecast_outcome(
        group=group,
        group_inputs=inputs,
        metadata_by_station=_make_metadata_by_station(inputs.station_ids),
        model=model,
        artifact_store=store,
    )
    assert {i.station_id for i in outcome.unavailable_members} == (
        {sid_a, sid_b} if all_gated else {sid_a}
    )
    assert model.predict_calls == (0 if all_gated else 1)
    if not all_gated:
        assert model.predict_inputs is not None
        assert model.predict_inputs.station_ids == (sid_b,)


@pytest.mark.parametrize("state_policy", list(service.GroupStatePolicy))
@pytest.mark.parametrize("error_kind", ["configuration", "invalid_identity", "store"])
def test_group_input_gate_fault_is_contained_and_typed(
    state_policy: service.GroupStatePolicy, error_kind: str
) -> None:
    from sapphire_flow.exceptions import ConfigurationError

    sid = StationId(uuid4())
    group = _make_group(sid)
    inputs = _make_group_inputs(group)
    error = (
        StoreError("gate store failure")
        if error_kind == "store"
        else ConfigurationError("unsupported branch")
    )

    class BrokenGate(_BatchGroupModel):
        def assess_group_inputs(
            self, inputs: GroupModelInputs
        ) -> tuple[service.GroupMemberInputIssue, ...]:
            if error_kind == "invalid_identity":
                return (
                    service.GroupMemberInputIssue(
                        station_id=StationId(uuid4()),
                        reason=service.GroupMemberInputReason.INPUTS_UNAVAILABLE,
                    ),
                )
            raise error

    model = BrokenGate()
    with structlog.testing.capture_logs() as logs:
        if error_kind == "store":
            with pytest.raises(StoreError, match="gate store failure"):
                _call_run_group_forecast_outcome(
                    group=group,
                    group_inputs=inputs,
                    metadata_by_station=_make_metadata_by_station((sid,)),
                    model=model,
                    artifact_store=FakeModelArtifactStore(),
                    state_policy=state_policy,
                )
            return
        outcome = _call_run_group_forecast_outcome(
            group=group,
            group_inputs=inputs,
            metadata_by_station=_make_metadata_by_station((sid,)),
            model=model,
            artifact_store=FakeModelArtifactStore(),
            state_policy=state_policy,
        )
    assert outcome.results == {}
    assert outcome.unavailable_members == ()
    assert outcome.expected_station_ids == (sid,)
    assert isinstance(
        outcome.failure,
        ModelOutputError if error_kind == "invalid_identity" else ConfigurationError,
    )
    assert model.predict_calls == 0
    assert any(
        row["event"] == "run_group_forecast.input_gate_failed"
        and row["log_level"] == "error"
        for row in logs
    )


@pytest.mark.parametrize("state_policy", list(service.GroupStatePolicy))
@pytest.mark.parametrize("all_gated", [False, True])
def test_real_fi_gate_logs_and_mixed_batch_preserves_healthy_output(
    state_policy: service.GroupStatePolicy, all_gated: bool
) -> None:
    from sapphire_flow.adapters import forecast_interface as fi
    from tests.unit.flows.test_run_forecast_cycle_group_fi_resolver import (
        SyntheticGroupFIModel,
    )

    received: list[set[str]] = []

    class MixedModel(SyntheticGroupFIModel):
        def predict(
            self,
            artifact: bytes,
            *,
            inputs: fi.ModelInputs,
            issue_datetime: datetime,
            rng: random.Random,
        ) -> fi.ModelResult:
            received.append(set(inputs.stations))
            result = super().predict(
                artifact, inputs=inputs, issue_datetime=issue_datetime, rng=rng
            )
            assert isinstance(result, fi.ModelSuccess)
            if "gauge-a" in result.output.variables:
                output = result.output.variables["gauge-a"]["discharge"]
                result.output.variables["gauge-a"]["discharge"] = fi.VariableOutput(
                    metadata=output.metadata,
                    status=fi.VariableStatus.FAILURE,
                    flags=frozenset({fi.ForecastFlag.DATA_AVAILABILITY}),
                )
            return result

    gated, failed, healthy = (StationId(UUID(int=n)) for n in (1, 2, 3))
    codes = {gated: "gauge-gated", failed: "gauge-a", healthy: "gauge-b"}
    group = _make_group(gated, failed, healthy)
    inputs = _make_group_inputs(group)
    inputs = replace(
        inputs,
        past_targets=inputs.past_targets.with_columns(
            pl.when(pl.lit(all_gated) | (pl.col("station_id") == str(gated)))
            .then(float("nan"))
            .otherwise(pl.col("discharge"))
            .alias("discharge")
        ),
    )
    raw = MixedModel()
    spec = raw.input_requirement.dynamic[_STEP].data[fi.FISpatialRepresentation.POINT]
    spec.future_known["nwp"] = {
        "temperature": fi.FutureKnownVariable(
            unit=fi.Unit.DEG_C,
            future_steps=2,
            max_nan=0,
        )
    }
    adapter = fi.ForecastInterfaceAdapter(raw, station_code_resolver=codes.__getitem__)
    store = FakeModelArtifactStore()
    _seed_group_artifact(store, group)
    metadata = _make_metadata_by_station(inputs.station_ids)
    with structlog.testing.capture_logs() as logs:
        outcome = _call_run_group_forecast_outcome(
            group=group,
            group_inputs=inputs,
            metadata_by_station=metadata,
            model=adapter,
            artifact_store=store,
            state_policy=state_policy,
        )
    exclusions = [
        row
        for row in logs
        if row["event"] == "forecast_interface.station_input_nan_tolerance_exceeded"
    ]
    assert len(exclusions) == (3 if all_gated else 1)
    assert all("past_known.discharge" in row["variables"] for row in exclusions)
    assert outcome.failure is None
    assert {issue.station_id for issue in outcome.unavailable_members} == (
        set(codes) if all_gated else {gated}
    )
    assert all(
        issue.reason is service.GroupMemberInputReason.NAN_TOLERANCE_EXCEEDED
        for issue in outcome.unavailable_members
    )
    assert outcome.expected_station_ids == (gated, failed, healthy)
    if all_gated:
        assert received == []
        assert outcome.results == {}
        assert any(
            row["event"] == "run_group_forecast.all_members_input_excluded"
            for row in logs
        )
        assert not any(
            row["event"] == "run_group_forecast.predict_batch_failed" for row in logs
        )
        return
    assert received == [{"gauge-a", "gauge-b"}]
    assert set(outcome.results) == {healthy}
    alone_inputs = replace(
        inputs,
        station_ids=(healthy,),
        **{
            name: getattr(inputs, name).filter(pl.col("station_id") == str(healthy))
            for name in ("past_targets", "past_dynamic", "future_dynamic")
        },
    )
    alone = _call_run_group_forecast_outcome(
        group=replace(group, station_ids=frozenset({healthy})),
        group_inputs=alone_inputs,
        metadata_by_station={healthy: metadata[healthy]},
        model=adapter,
        artifact_store=store,
        state_policy=state_policy,
    )
    actual = outcome.results[healthy].forecasts[0]
    control = alone.results[healthy].forecasts[0]
    assert actual.ensemble.model_id == _MODEL_ID
    assert_frame_equal(actual.ensemble.values, control.ensemble.values)
    assert actual.input_quality_flags == control.input_quality_flags
    assert actual.qc_status == control.qc_status


@pytest.mark.parametrize("state_policy", list(service.GroupStatePolicy))
def test_actual_fi_multibranch_gate_configuration_failure_is_contained(
    state_policy: service.GroupStatePolicy,
) -> None:
    from sapphire_flow.adapters import forecast_interface as fi
    from sapphire_flow.exceptions import UnsupportedModelRequirementError
    from tests.unit.flows.test_run_forecast_cycle_group_fi_resolver import (
        SyntheticGroupFIModel,
    )

    raw = SyntheticGroupFIModel()
    spec = raw.input_requirement.dynamic[_STEP].data[fi.FISpatialRepresentation.POINT]
    spec.future_known["nwp"] = {
        "temperature": fi.FutureKnownVariable(
            unit=fi.Unit.DEG_C,
            future_steps=2,
            max_nan=0,
        )
    }
    raw.input_requirement.dynamic[timedelta(days=1)] = fi.SpatialInputSpec(
        data={
            fi.FISpatialRepresentation.POINT: fi.DynamicInputSpec(
                past_known={
                    "obs": {
                        "precipitation": fi.PastKnownVariable(
                            unit=fi.Unit.MM,
                            lookback=1,
                            max_nan=0,
                        )
                    },
                }
            ),
        }
    )
    adapter = fi.ForecastInterfaceAdapter(
        raw, station_code_resolver=lambda _: "gauge-a"
    )
    sid = StationId(uuid4())
    group = _make_group(sid)
    outcome = _call_run_group_forecast_outcome(
        group=group,
        group_inputs=_make_group_inputs(group),
        metadata_by_station=_make_metadata_by_station((sid,)),
        model=adapter,
        artifact_store=FakeModelArtifactStore(),
        state_policy=state_policy,
    )
    assert isinstance(outcome.failure, UnsupportedModelRequirementError)
    assert outcome.results == {}
    assert outcome.unavailable_members == ()


@pytest.mark.parametrize("state_policy", list(service.GroupStatePolicy))
@pytest.mark.parametrize("stage", ["deserialize", "predict"])
@pytest.mark.parametrize(
    "error_type", [ConfigurationError, ModelOutputError, RuntimeError]
)
def test_actual_fi_fault_retains_type_and_input_exclusions(
    state_policy: service.GroupStatePolicy,
    stage: str,
    error_type: type[Exception],
) -> None:
    _assert_actual_fi_failure_boundary(state_policy, stage, error_type("typed fault"))


@pytest.mark.parametrize("state_policy", list(service.GroupStatePolicy))
@pytest.mark.parametrize("result_kind", ["native_failure", "failed_variables"])
def test_actual_fi_returned_failure_remains_anticipated(
    state_policy: service.GroupStatePolicy, result_kind: str
) -> None:
    _assert_actual_fi_failure_boundary(state_policy, result_kind, None)


def _assert_actual_fi_failure_boundary(
    state_policy: service.GroupStatePolicy,
    stage: str,
    error: Exception | None,
) -> None:
    from forecast_interface.interface.failure import FailureCause

    from sapphire_flow.adapters import forecast_interface as fi
    from tests.unit.flows.test_run_forecast_cycle_group_fi_resolver import (
        SyntheticGroupFIModel,
    )

    class FailingModel(SyntheticGroupFIModel):
        def deserialize_artifact(self, data: bytes) -> bytes:
            if stage == "deserialize":
                assert error is not None
                raise error
            return data

        def predict(
            self,
            artifact: bytes,
            *,
            inputs: fi.ModelInputs,
            issue_datetime: datetime,
            rng: random.Random,
        ) -> fi.ModelResult:
            if stage == "predict":
                assert error is not None
                raise error
            if stage == "native_failure":
                return fi.ModelFailure(
                    model_name="synthetic",
                    issue_datetime=issue_datetime,
                    cause=FailureCause.INPUT_DATA,
                    message="anticipated shortfall",
                )
            result = super().predict(
                artifact, inputs=inputs, issue_datetime=issue_datetime, rng=rng
            )
            assert isinstance(result, fi.ModelSuccess)
            for variables in result.output.variables.values():
                for name, output in variables.items():
                    variables[name] = fi.VariableOutput(
                        metadata=output.metadata,
                        status=fi.VariableStatus.FAILURE,
                        flags=frozenset({fi.ForecastFlag.DATA_AVAILABILITY}),
                    )
            return result

    gated, serviceable = (StationId(UUID(int=n)) for n in (1, 2))
    group = _make_group(gated, serviceable)
    inputs = _make_group_inputs(group)
    inputs = replace(
        inputs,
        past_targets=inputs.past_targets.with_columns(
            pl.when(pl.col("station_id") == str(gated))
            .then(float("nan"))
            .otherwise(pl.col("discharge"))
            .alias("discharge")
        ),
    )
    raw = FailingModel()
    spec = raw.input_requirement.dynamic[_STEP].data[fi.FISpatialRepresentation.POINT]
    spec.future_known["nwp"] = {
        "temperature": fi.FutureKnownVariable(
            unit=fi.Unit.DEG_C, future_steps=2, max_nan=0
        )
    }
    codes = {gated: "gauge-a", serviceable: "gauge-b"}
    adapter = fi.ForecastInterfaceAdapter(raw, station_code_resolver=codes.__getitem__)
    store = FakeModelArtifactStore()
    _seed_group_artifact(store, group)
    outcome = _call_run_group_forecast_outcome(
        group=group,
        group_inputs=inputs,
        metadata_by_station=_make_metadata_by_station(inputs.station_ids),
        model=adapter,
        artifact_store=store,
        state_policy=state_policy,
    )
    assert outcome.failure is error
    assert outcome.results == {}
    assert outcome.rejected == ()
    assert outcome.expected_station_ids == (gated, serviceable)
    assert outcome.unavailable_members == (
        service.GroupMemberInputIssue(
            station_id=gated,
            reason=service.GroupMemberInputReason.NAN_TOLERANCE_EXCEEDED,
        ),
    )


@pytest.mark.parametrize("stage", ["deserialize", "predict"])
@pytest.mark.parametrize("error_type", [StoreError, DisconnectionError])
def test_actual_fi_store_fault_still_propagates(
    stage: str, error_type: type[Exception]
) -> None:
    with pytest.raises(StoreError, match="store failure|Connection-fatal"):
        _assert_actual_fi_failure_boundary(
            service.GroupStatePolicy.STATELESS_ONLY, stage, error_type("store failure")
        )


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "inactive",
        "model",
        "group",
        "bytes",
        "unknown",
        "store",
        "connection",
        "identity",
    ],
)
def test_frozen_artifact_lookup_retains_failure_without_inference(
    case: str,
    monkeypatch: MonkeyPatch,
) -> None:
    sid = StationId(uuid4())
    group = _make_group(sid)
    store = FakeModelArtifactStore()
    artifact_id = _seed_group_artifact(store, group)
    # A replacement is available, but frozen execution must not select it.
    _seed_group_artifact(store, group)
    record = store.fetch_artifact_record(artifact_id)
    assert record is not None
    error = {
        "unknown": RuntimeError,
        "store": StoreError,
        "connection": DisconnectionError,
    }.get(case, RuntimeError)("lookup fault")

    def lookup(_: ArtifactId) -> object:
        if case in ("unknown", "store", "connection"):
            raise error
        if case == "missing":
            return None
        if case == "inactive":
            return replace(record, status=ModelArtifactStatus.SUPERSEDED)
        if case == "model":
            return replace(record, model_id=_OTHER_MODEL_ID)
        if case == "group":
            return replace(record, group_id=StationGroupId(uuid4()))
        return record

    monkeypatch.setattr(store, "fetch_artifact_record", lookup)

    def bytes_lookup(_: ArtifactId) -> tuple[ArtifactId, bytes] | None:
        return None if case == "bytes" else (ArtifactId(uuid4()), b"wrong")

    if case in ("bytes", "identity"):
        monkeypatch.setattr(store, "fetch_artifact", bytes_lookup)
    model = _BatchGroupModel()

    def run() -> service.GroupForecastOutcome:
        return _call_run_group_forecast_outcome(
            group=group,
            group_inputs=_make_group_inputs(group),
            metadata_by_station=_make_metadata_by_station((sid,)),
            model=model,
            artifact_store=store,
            frozen_artifact_id=artifact_id,
        )

    if case in ("store", "connection", "identity"):
        with pytest.raises(
            StoreError, match="lookup fault|Connection-fatal|different identity"
        ):
            run()
    else:
        outcome = run()
        assert outcome.results == {}
        assert outcome.expected_station_ids == (sid,)
        if case == "unknown":
            assert outcome.failure is error
        else:
            assert isinstance(
                outcome.failure,
                ModelOutputError if case == "bytes" else ConfigurationError,
            )
    assert model.deserialize_calls == []
    assert model.predict_calls == 0


def test_unfrozen_missing_artifact_remains_an_ordinary_empty_result() -> None:
    sid = StationId(uuid4())
    group = _make_group(sid)
    model = _BatchGroupModel()
    outcome = _call_run_group_forecast_outcome(
        group=group,
        group_inputs=_make_group_inputs(group),
        metadata_by_station=_make_metadata_by_station((sid,)),
        model=model,
        artifact_store=FakeModelArtifactStore(),
    )
    assert outcome.results == {}
    assert outcome.failure is None
    assert model.predict_calls == 0


class TestNativeRatingGroupPurpose:
    @pytest.mark.parametrize("failed", [False, True])
    def test_native_dispatch_keeps_purpose_and_actual_artifact(
        self, failed: bool
    ) -> None:
        from sapphire_flow.types.enums import ForecastDataUse
        from sapphire_flow.types.forecast_lineage import ForecastInputLineage
        from sapphire_flow.types.rating_input_lineage import (
            RatingDaySupport,
            RatingInputLineage,
        )

        sid = StationId(uuid4())
        group = _make_group(sid)
        inputs = _make_group_inputs(group)
        store = FakeModelArtifactStore()
        artifact_id = _seed_group_artifact(store, group)
        day = _ISSUE - timedelta(days=1)
        lineage = ForecastInputLineage(
            transformation_versions=("native-rating-linear-endpoints-v1",),
            rating_input=RatingInputLineage(
                issue_time=_ISSUE,
                weather_cycle_time=_CYCLE,
                days=(
                    RatingDaySupport(
                        day=day,
                        fingerprints=("a" * 64,),
                        accepted=1,
                        rejected=0,
                        extrapolated=1,
                        assessed=0,
                        unassessed=1,
                        first=day,
                        last=day,
                        warnings=("qc_unassessed", "extrapolated_above"),
                    ),
                ),
            ),
        )
        metadata = {
            sid: replace(
                _make_metadata(1.0),
                input_lineage=lineage,
                warm_up_source=WarmUpSource.COLD_START,
                warm_up_state_age_hours=None,
                observation_qc_coverage=ObservationQcCoverage.CONTAINS_UNCHECKED,
            )
        }
        model = _BatchGroupModel(
            {sid: ({"discharge": _make_ensemble(sid, 10.0)}, None)}
        )
        outcome = _call_run_group_forecast_outcome(
            group=group,
            group_inputs=inputs,
            metadata_by_station=metadata,
            model=model,
            artifact_store=store,
            qc_checker=_QcChecker(sid if failed else None),
            state_policy=service.GroupStatePolicy.STATELESS_ONLY,
        )
        result = outcome.rejected[0] if failed else outcome.results[sid].forecasts[0]
        assert result.data_use is ForecastDataUse.PROVISIONAL_RATING
        assert result.input_lineage.rating_input.artifact_id == artifact_id
        assert result.input_lineage.rating_input.days == lineage.rating_input.days
        assert model.predict_calls == 1
        if not failed:
            assert outcome.results[sid].new_state is None
            assert result.rating_curve_id is None


class TestStationResultExclusivity:
    @pytest.mark.parametrize("case", ["empty", "conflicting"])
    def test_invalid_member_outcome_is_rejected(
        self, case: Literal["empty", "conflicting"]
    ) -> None:
        from sapphire_flow.types.group_input import (
            GroupMemberInputIssue,
            GroupMemberInputReason,
        )
        from tests.unit.flows.test_run_forecast_cycle_rejected_capture import _payload

        payload = _payload() if case == "conflicting" else None
        issue = (
            GroupMemberInputIssue(
                station_id=payload.station_id,
                reason=GroupMemberInputReason.WEATHER_EXPIRED,
            )
            if payload is not None
            else None
        )
        with pytest.raises(ValueError, match="exactly one outcome"):
            service._StationResultOutcome(result=None, rejected=payload, issue=issue)


def test_unselected_at_most_group_keeps_strict_track_admission() -> None:
    from forecast_interface.input.variable import HorizonSemantics

    from sapphire_flow.adapters import forecast_interface as fi
    from sapphire_flow.types.enums import ForcingRoute
    from sapphire_flow.types.group_input import GroupMemberInputReason
    from tests.unit.adapters.test_forecast_interface_adapter_nan_gate import (
        RecordingFIForecastModel,
    )

    group = _make_group(StationId(uuid4()))
    inputs = replace(_make_group_inputs(group), forcing_route=ForcingRoute.PER_TRACK)
    requirement = fi.InputRequirement(
        targets={
            "discharge": fi.TargetSpec(
                unit=fi.Unit.M3_PER_S,
                representations=frozenset({fi.OutputRepresentation.DETERMINISTIC}),
            )
        },
        dynamic={
            _STEP: fi.SpatialInputSpec(
                data={
                    fi.FISpatialRepresentation.BASIN_AVERAGE: fi.DynamicInputSpec(
                        future_known={
                            "nwp": {
                                "precipitation": fi.FutureKnownVariable(
                                    future_steps=3,
                                    min_future_steps=1,
                                    horizon_semantics=HorizonSemantics.AT_MOST,
                                    max_nan=0,
                                    unit=fi.Unit.MM,
                                    ensemble_mode=fi.FIEnsembleMode.ENSEMBLE,
                                )
                            }
                        }
                    )
                }
            )
        },
    )
    recording = RecordingFIForecastModel(
        fi.ModelFailure(
            model_name="fixture",
            issue_datetime=_ISSUE,
            cause=fi.FailureCause.INPUT_DATA,
            message="must not predict",
        ),
        artifact_scope=fi.FIArtifactScope.GROUP,
        requirement=requirement,
    )
    outcome = service.run_group_forecast(
        group=group,
        group_inputs=inputs,
        metadata_by_station=_make_metadata_by_station(inputs.station_ids),
        assignment=_make_assignment(group),
        model=fi.ForecastInterfaceAdapter(recording),
        artifact_store=FakeModelArtifactStore(),
        qc_checker=_QcChecker(),
        qc_rules=_empty_qc_rules(),
        qc_overrides=[],
        baselines_by_station={},
        nwp_cycle_reference_time=_CYCLE,
        nwp_cycle_source=NwpCycleSource.PRIMARY,
        config=_make_config(),
        clock=_clock,
        id_gen=_id_gen(),
        rng=random.Random(42),
    )
    assert outcome.results == {}
    assert {item.reason for item in outcome.unavailable_members} == {
        GroupMemberInputReason.INSUFFICIENT_FUTURE
    }
    assert recording.predict_inputs is None


def test_group_target_projection_preserves_mixed_availability(
    monkeypatch: MonkeyPatch,
) -> None:
    first, second = StationId(uuid4()), StationId(uuid4())
    known = _make_station_inputs(first, 10.0)
    unknown = _make_station_inputs(second, 20.0)
    column = "available_at_us:discharge"
    known = replace(
        known,
        data=replace(
            known.data,
            past_targets=known.data.past_targets.with_columns(
                pl.Series(column, [100, None], dtype=pl.Int64)
            ),
        ),
    )
    model = FakeGroupForecastModel()
    model.data_requirements = replace(
        model.data_requirements,
        required_past_targets=frozenset({"discharge"}),
        static_features=frozenset(),
    )
    _patch_station_assembler(
        monkeypatch,
        {first: (known, _make_metadata(1)), second: (unknown, _make_metadata(1))},
        [],
    )
    result = _call_assemble_group_outcome(
        _make_group(first, second), {first: "fixture", second: "fixture"}, model
    )
    assert result.inputs is not None
    assert result.inputs.for_station(first).past_targets[column].to_list() == [
        100,
        None,
    ]
    assert result.inputs.for_station(second).past_targets[column].to_list() == [
        None,
        None,
    ]
    assert result.inputs.for_station(second).past_targets.schema[column] == pl.Int64


_DAY = timedelta(days=1)


def _daily_branch(sids: list[StationId]) -> list[tuple[StationId, BranchFrames]]:
    return [
        (
            sid,
            BranchFrames(
                time_step=_DAY,
                past_targets=_time_frame(
                    {"timestamp": [_ISSUE - _DAY], "discharge": [float(index)]}
                ),
                past_dynamic=_time_frame(
                    {"timestamp": [_ISSUE - _DAY], "precipitation": [1.0]}
                ),
                future_dynamic=_time_frame(
                    {"timestamp": [_ISSUE], "precipitation": [2.0]}
                ),
            ),
        )
        for index, sid in enumerate(sids)
    ]


def _with_secondary(
    group_inputs: GroupModelInputs, per_station: list[tuple[StationId, BranchFrames]]
) -> GroupModelInputs:
    stacked = service._stack_secondary_frames(
        [
            StationModelInputs(
                station_id=sid,
                data=StationInputData(
                    past_targets=pl.DataFrame(),
                    past_dynamic=pl.DataFrame(),
                    future_dynamic=pl.DataFrame(),
                    static=None,
                    secondary_dynamic=(branch,),
                ),
                issue_time=_ISSUE,
                forecast_horizon_steps=2,
                time_step=_STEP,
            )
            for sid, branch in per_station
        ]
    )
    return replace(group_inputs, secondary_dynamic=stacked)


class TestSecondaryBranchesFollowTheGroupMembers:
    """Plan 805 A2b: a station dropped from the group is dropped from every
    secondary branch too, so no model sees a branch row for a station whose
    primary row is gone."""

    def test_stacking_keeps_one_frame_per_step_with_station_ids(self) -> None:
        sid_a, sid_b = sorted([StationId(uuid4()), StationId(uuid4())], key=str)
        inputs = _with_secondary(
            _precip_group_inputs(_make_group(sid_a, sid_b), future_rows=2),
            _daily_branch([sid_a, sid_b]),
        )

        (branch,) = inputs.secondary_dynamic
        assert branch.time_step == _DAY
        assert branch.past_targets.columns[0] == "station_id"
        assert set(branch.past_targets["station_id"]) == {str(sid_a), str(sid_b)}

    def test_selecting_members_filters_secondary_frames(self) -> None:
        sid_a, sid_b = sorted([StationId(uuid4()), StationId(uuid4())], key=str)
        inputs = _with_secondary(
            _precip_group_inputs(_make_group(sid_a, sid_b), future_rows=2),
            _daily_branch([sid_a, sid_b]),
        )

        selected = service._select_group_members(inputs, (sid_a,))

        (branch,) = selected.secondary_dynamic
        for frame in (branch.past_targets, branch.past_dynamic, branch.future_dynamic):
            assert set(frame["station_id"]) == {str(sid_a)}

    def test_zero_column_frame_of_one_station_does_not_break_stacking(self) -> None:
        sid_a, sid_b = sorted([StationId(uuid4()), StationId(uuid4())], key=str)
        (_, full), (_, other) = _daily_branch([sid_a, sid_b])
        gap = replace(other, future_dynamic=pl.DataFrame())

        inputs = _with_secondary(
            _precip_group_inputs(_make_group(sid_a, sid_b), future_rows=2),
            [(sid_a, full), (sid_b, gap)],
        )

        (branch,) = inputs.secondary_dynamic
        assert set(branch.future_dynamic["station_id"]) == {str(sid_a)}
        assert set(branch.past_targets["station_id"]) == {str(sid_a), str(sid_b)}
        assert inputs.for_station(sid_b).secondary_dynamic[0].future_dynamic.is_empty()

    def test_no_secondary_frames_stays_empty(self) -> None:
        sid_a, sid_b = sorted([StationId(uuid4()), StationId(uuid4())], key=str)
        inputs = _precip_group_inputs(_make_group(sid_a, sid_b), future_rows=2)

        assert service._select_group_members(inputs, (sid_a,)).secondary_dynamic == ()

    def test_member_dropped_by_the_coverage_guard_loses_its_secondary_rows(
        self,
    ) -> None:
        sid_a, sid_b = sorted([StationId(uuid4()), StationId(uuid4())], key=str)
        group = _make_group(sid_a, sid_b)
        group_inputs = _with_secondary(
            _precip_group_inputs(group, future_rows=2),
            _daily_branch([sid_a, sid_b]),
        )
        group_inputs = replace(
            group_inputs,
            future_dynamic=group_inputs.future_dynamic.filter(
                (pl.col("station_id") != str(sid_b))
                | (pl.col("timestamp") == _ISSUE + _STEP)
            ),
        )
        artifact_store = FakeModelArtifactStore()
        _seed_group_artifact(artifact_store, group)
        model = _NwpBatchGroupModel(
            {
                sid_a: ({"discharge": _make_ensemble(sid_a, 10.0)}, None),
                sid_b: ({"discharge": _make_ensemble(sid_b, 20.0)}, None),
            }
        )

        _call_run_group_forecast(
            group=group,
            group_inputs=group_inputs,
            metadata_by_station=_make_metadata_by_station(group_inputs.station_ids),
            model=model,  # type: ignore[arg-type]
            artifact_store=artifact_store,
        )

        assert model.predict_inputs is not None
        assert model.predict_inputs.station_ids == (sid_a,)
        (branch,) = model.predict_inputs.secondary_dynamic
        assert set(branch.past_targets["station_id"]) == {str(sid_a)}
