from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from math import isfinite, isnan
from typing import TYPE_CHECKING

import polars as pl
import structlog

from sapphire_flow.adapters.forecast_interface import ForecastInterfaceAdapter
from sapphire_flow.config.operational_weather import OperationalPastWeatherRoute
from sapphire_flow.exceptions import (
    ConfigurationError,
    GroupForecastError,
    InsufficientDataError,
    ModelOutputError,
    ModelPredictionFailure,
    StoreError,
)
from sapphire_flow.protocols.forecast_model import GroupInputGate
from sapphire_flow.services.artifact_config import require_matching_artifact_config
from sapphire_flow.services.forecast_evidence import capture_group_evidence
from sapphire_flow.services.hindcast import is_connection_fatal
from sapphire_flow.services.horizon_semantics import resolve_required_steps
from sapphire_flow.services.input_quality import (
    assess_input_quality,
    past_forcing_flags,
    selected_weather_quality_flags,
    source_weather_gap_fills,
)
from sapphire_flow.services.nwp_coverage import assess_future_coverage
from sapphire_flow.services.operational_inputs import (
    assemble_station_operational_inputs,
)
from sapphire_flow.services.run_station_forecast import (
    StationForecastResult,
    check_forecast_parameter,
    worst_qc_status,
)
from sapphire_flow.services.selected_weather_evidence import (
    selected_weather_issuance_refusal,
)
from sapphire_flow.services.subdaily_operational_inputs import (
    SubdailyInputFailure,
    assemble_subdaily_station_inputs,
    check_subdaily_model,
)
from sapphire_flow.services.training_data import expected_past_buckets
from sapphire_flow.services.weather_gap_fill import prepare_group_weather
from sapphire_flow.types.domain import InputQualityFlag, aggregate_input_quality
from sapphire_flow.types.enums import (
    ArtifactScope,
    ForcingRoute,
    ForecastDataUse,
    ForecastStatus,
    FutureWeatherPolicy,
    InputQualityCategory,
    InputQualityLevel,
    ModelArtifactStatus,
    ProvisionalIfsTailMode,
    QcStatus,
)
from sapphire_flow.types.forecast import OperationalForecast
from sapphire_flow.types.forecast_evidence import incomplete_evidence
from sapphire_flow.types.group_input import (
    GroupMemberInputIssue,
    GroupMemberInputReason,
)
from sapphire_flow.types.ids import ForecastId
from sapphire_flow.types.model import (
    BranchFrames,
    GroupModelInputs,
    secondary_branches_of,
)
from sapphire_flow.types.rejected_forecast import (
    RejectedAssignmentPayload,
    RejectedParameterPayload,
)

if TYPE_CHECKING:
    import random
    from collections.abc import Callable, Mapping
    from datetime import timedelta
    from uuid import UUID
    from zoneinfo import ZoneInfo

    from sapphire_flow.config.deployment import DeploymentConfig, InputQualityConfig
    from sapphire_flow.protocols.adapters import WeatherReanalysisSource
    from sapphire_flow.protocols.forecast_model import GroupForecastModel
    from sapphire_flow.protocols.stores import (
        BasinStore,
        ModelArtifactStore,
        ModelStateStore,
        ObservationStore,
        StationGroupStore,
        StationStore,
        WeatherForecastStore,
    )
    from sapphire_flow.services.forecast_qc import ForecastOutputQualityChecker
    from sapphire_flow.services.operational_inputs import OperationalInputMetadata
    from sapphire_flow.services.rating_inputs import NativeRatingInputs
    from sapphire_flow.services.selected_weather_inputs import AssignmentWeatherInputs
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.domain import (
        ClimBaseline,
        ForecastQcRuleSet,
        QcFlag,
        StationForecastQcOverride,
    )
    from sapphire_flow.types.ensemble import ForecastEnsemble
    from sapphire_flow.types.enums import NwpCycleSource
    from sapphire_flow.types.forecast_evidence import ForecastEvidence
    from sapphire_flow.types.group_input import InputFailureDetail
    from sapphire_flow.types.ids import ArtifactId, ModelId, StationId
    from sapphire_flow.types.model import ModelDataRequirements, StationModelInputs
    from sapphire_flow.types.operational_weather import WeatherUse
    from sapphire_flow.types.operational_weather_v2 import WeatherUseV2
    from sapphire_flow.types.station import GroupModelAssignment, StationGroup

log = structlog.get_logger(__name__)

_STATION_ID_COLUMN = "station_id"


@dataclass(frozen=True, kw_only=True, slots=True)
class _StationResultOutcome:
    """Exactly one passing result, QC rejection, or input refusal."""

    result: StationForecastResult | None
    rejected: RejectedAssignmentPayload | None
    issue: GroupMemberInputIssue | None = None

    def __post_init__(self) -> None:
        if (
            sum(value is not None for value in (self.result, self.rejected, self.issue))
            != 1
        ):
            raise ValueError("station result requires exactly one outcome")


class GroupStatePolicy(Enum):
    PRESERVE = "preserve"
    STATELESS_ONLY = "stateless_only"


@dataclass(frozen=True, kw_only=True, slots=True)
class GroupInputAssembly:
    expected_station_ids: tuple[StationId, ...]
    inputs: GroupModelInputs | None
    metadata_by_station: dict[StationId, OperationalInputMetadata]
    unavailable_members: tuple[GroupMemberInputIssue, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class GroupForecastOutcome:
    """Plan 404 T2 — `run_group_forecast`'s return: passing stations' results
    AND every rejected station's payload, D3 (group rejections are per
    station). `failure` retains unexpected gate/prediction faults for daily
    classification; anticipated FI failures remain missing model outputs."""

    results: dict[StationId, StationForecastResult]
    rejected: tuple[RejectedAssignmentPayload, ...] = ()
    expected_station_ids: tuple[StationId, ...] = ()
    unavailable_members: tuple[GroupMemberInputIssue, ...] = ()
    failure: Exception | None = None


def _station_id_first(df: pl.DataFrame) -> pl.DataFrame:
    return df.select(
        [_STATION_ID_COLUMN, *[col for col in df.columns if col != _STATION_ID_COLUMN]]
    )


def _with_station_id(df: pl.DataFrame, station_id: StationId) -> pl.DataFrame:
    if not df.columns:
        return pl.DataFrame(
            {
                _STATION_ID_COLUMN: pl.Series(
                    [str(station_id)] * df.height,
                    dtype=pl.Utf8,
                )
            }
        )
    return _station_id_first(
        df.with_columns(pl.lit(str(station_id)).alias(_STATION_ID_COLUMN))
    )


def _stack_station_frames(
    frames: list[tuple[StationId, pl.DataFrame]],
) -> pl.DataFrame:
    return pl.concat([_with_station_id(df, sid) for sid, df in frames])


def _stack_branch_frames(frames: list[tuple[StationId, pl.DataFrame]]) -> pl.DataFrame:
    # A station with no rows (or no columns) in this frame contributes none; a
    # zero-column frame cannot be concatenated with a full one.
    present = [(sid, df) for sid, df in frames if not df.is_empty()]
    if not present:
        return pl.DataFrame({_STATION_ID_COLUMN: pl.Series([], dtype=pl.Utf8)})
    return _stack_station_frames(present)


def _stack_secondary_frames(
    station_inputs: list[StationModelInputs],
) -> tuple[BranchFrames, ...]:
    # One stacked frame set per secondary step. A station without that step
    # simply contributes no rows; the model adapter reports it as unavailable.
    by_step: dict[timedelta, list[tuple[StationId, BranchFrames]]] = {}
    for inp in station_inputs:
        for branch in inp.data.secondary_dynamic:
            by_step.setdefault(branch.time_step, []).append((inp.station_id, branch))
    return tuple(
        BranchFrames(
            time_step=step,
            past_targets=_stack_branch_frames(
                [(sid, b.past_targets) for sid, b in members]
            ),
            past_dynamic=_stack_branch_frames(
                [(sid, b.past_dynamic) for sid, b in members]
            ),
            future_dynamic=_stack_branch_frames(
                [(sid, b.future_dynamic) for sid, b in members]
            ),
        )
        for step, members in sorted(by_step.items())
    )


def _assert_consistent_station_inputs(
    station_inputs: list[StationModelInputs],
) -> None:
    first = station_inputs[0]
    for station_input in station_inputs:
        assert station_input.issue_time == first.issue_time, (
            "Inconsistent issue_time for group operational inputs"
        )
        assert station_input.forecast_horizon_steps == first.forecast_horizon_steps, (
            "Inconsistent forecast_horizon_steps for group operational inputs"
        )
        assert station_input.time_step == first.time_step, (
            "Inconsistent time_step for group operational inputs"
        )
        if station_input.time_grid != first.time_grid:
            raise ConfigurationError(
                "Inconsistent time grid for group operational inputs"
            )


def _missing_static(static: pl.DataFrame | None, names: list[str]) -> bool:
    if static is None or static.is_empty():
        return True
    return any(
        name not in static.columns
        or static[name][0] is None
        or (isinstance(static[name][0], float) and isnan(static[name][0]))
        for name in names
    )


def _reconcile_static_numbers(
    members: list[tuple[StationModelInputs, OperationalInputMetadata]],
    skip: Callable[[StationId, GroupMemberInputReason], None],
) -> list[tuple[StationModelInputs, OperationalInputMetadata]]:
    frames = [inp.data.static for inp, _ in members if inp.data.static is not None]
    if not frames:
        return members
    mixed = [
        name
        for name in frames[0].columns
        if {frame.schema[name] for frame in frames} == {pl.Int64, pl.Float64}
    ]
    result: list[tuple[StationModelInputs, OperationalInputMetadata]] = []
    for inp, metadata in members:
        static = inp.data.static
        if static is not None and mixed:
            if any(
                static.schema[name] == pl.Int64 and abs(static[name][0]) > 2**53
                for name in mixed
            ):
                skip(
                    inp.station_id,
                    GroupMemberInputReason.DECLARED_STATIC_NOT_REPRESENTABLE,
                )
                continue
            static = static.with_columns(
                pl.col(name).cast(pl.Float64) for name in mixed
            )
            inp = replace(inp, data=replace(inp.data, static=static))
        result.append((inp, metadata))
    return result


def _conform_past_frames(
    frames: list[tuple[StationId, pl.DataFrame]],
    features: frozenset[str],
    reference: StationModelInputs,
    lookback_steps: int,
) -> list[tuple[StationId, pl.DataFrame]]:
    if not features:
        return [(sid, pl.DataFrame()) for sid, _ in frames]
    names = sorted(features)
    allowed = {"timestamp", *names}
    for _, frame in frames:
        if unexpected := set(frame.columns) - allowed:
            raise pl.exceptions.SchemaError(
                f"Unexpected group input columns: {sorted(unexpected)}"
            )
    dtypes = {
        name: next(
            (
                frame.schema[name]
                for _, frame in frames
                if name in frame.columns and frame.schema[name] != pl.Null
            ),
            pl.Float64,
        )
        for name in names
    }
    timestamp_dtype = next(
        (
            frame.schema["timestamp"]
            for _, frame in frames
            if "timestamp" in frame.columns
        ),
        pl.Datetime("us", "UTC"),
    )
    result: list[tuple[StationId, pl.DataFrame]] = []
    for sid, frame in frames:
        missing = set(names) - set(frame.columns)
        if missing or frame.is_empty():
            grid = pl.DataFrame(
                {
                    "timestamp": pl.Series(
                        list(
                            expected_past_buckets(
                                reference.issue_time,
                                reference.time_step,
                                lookback_steps,
                                grid=None
                                if reference.time_grid is None
                                else reference.time_grid.grid,
                            )
                        ),
                        dtype=timestamp_dtype,
                    )
                }
            )
            frame = (
                grid.join(frame, on="timestamp", how="full", coalesce=True).sort(
                    "timestamp"
                )
                if "timestamp" in frame.columns
                else grid
            )
            frame = frame.with_columns(
                pl.lit(None, dtype=dtypes[name]).alias(name) for name in sorted(missing)
            )
        frame = frame.with_columns(
            pl.col(name).cast(dtypes[name])
            for name in names
            if frame.schema[name] == pl.Null
        ).select("timestamp", *names)
        result.append((sid, frame))
    return result


def _future_adequate(
    future: pl.DataFrame,
    model: GroupForecastModel,
    model_id: ModelId,
    group: StationGroup,
    station_id: StationId,
    *,
    forcing_route: ForcingRoute = ForcingRoute.LEGACY_SUPERSET,
    time_step: timedelta | None = None,
    selected_weather: WeatherUse | WeatherUseV2 | None = None,
) -> bool:
    requirements = model.data_requirements
    if forcing_route is ForcingRoute.PER_TRACK and isinstance(
        model, ForecastInterfaceAdapter
    ):
        if time_step is None:
            raise ConfigurationError("per-track group coverage requires its time step")
        modes = model.future_feature_modes(time_step)
        horizons = model.future_feature_horizons(time_step)
        if selected_weather is not None:
            from sapphire_flow.types.forcing_track import FutureSteps
            from sapphire_flow.types.operational_weather import FutureWeatherUse
            from sapphire_flow.types.operational_weather_v2 import FutureWeatherUseV2

            if isinstance(
                selected_weather.future, (FutureWeatherUse, FutureWeatherUseV2)
            ):
                minima = model.future_feature_minima(time_step)
                delivered = {
                    req.parameter: len(req.valid_times)
                    for req in selected_weather.future.requirement.requirements
                }
                horizons = {
                    name: FutureSteps(
                        value=max(
                            minima[name].value, delivered.get(str(name), value.value)
                        )
                    )
                    for name, value in horizons.items()
                }
        return all(
            assess_future_coverage(
                future,
                required_features=frozenset({str(feature)}),
                required_steps=horizon.value,
                ensemble_mode=modes[feature],
            ).adequate
            for feature, horizon in horizons.items()
        )
    if not requirements.future_dynamic_features:
        return True
    required_steps = resolve_required_steps(
        model, model_id, requirements.forecast_horizon_steps
    ).steps
    coverage = assess_future_coverage(
        future,
        required_features=requirements.future_dynamic_features,
        required_steps=required_steps,
        ensemble_mode=requirements.ensemble_mode,
    )
    if not coverage.adequate:
        log.warning(
            "nwp.insufficient_coverage",
            group_id=str(group.id),
            model_id=str(model_id),
            station_id=str(station_id),
            required_steps=required_steps,
            available_steps=coverage.available_steps,
            detail=coverage.detail,
        )
    return coverage.adequate


def _select_group_members(
    inputs: GroupModelInputs, station_ids: tuple[StationId, ...]
) -> GroupModelInputs:
    ids = [str(sid) for sid in station_ids]

    def select(frame: pl.DataFrame) -> pl.DataFrame:
        return frame.filter(pl.col(_STATION_ID_COLUMN).is_in(ids))

    return replace(
        inputs,
        station_ids=station_ids,
        past_targets=select(inputs.past_targets),
        past_dynamic=select(inputs.past_dynamic),
        future_dynamic=select(inputs.future_dynamic),
        static=select(inputs.static) if inputs.static is not None else None,
        secondary_dynamic=tuple(
            BranchFrames(
                time_step=branch.time_step,
                past_targets=select(branch.past_targets),
                past_dynamic=select(branch.past_dynamic),
                future_dynamic=select(branch.future_dynamic),
            )
            for branch in inputs.secondary_dynamic
        ),
        source_evidence=tuple(
            (sid, evidence)
            for sid, evidence in inputs.source_evidence
            if sid in station_ids
        ),
    )


def assemble_group_operational_inputs(
    *,
    group: StationGroup,
    model: GroupForecastModel,
    model_id: ModelId,
    issue_time: UtcDatetime,
    cycle_time: UtcDatetime,
    nwp_source_by_station: dict[StationId, str],
    forcing_source: WeatherReanalysisSource,
    weather_forecast_store: WeatherForecastStore,
    obs_store: ObservationStore,
    station_store: StationStore,
    basin_store: BasinStore,
    model_state_store: ModelStateStore,
    clock: Callable[[], UtcDatetime],
    forecast_horizon_steps: int,
    time_step: timedelta,
    weather_policy: FutureWeatherPolicy = FutureWeatherPolicy.LEGACY,
    rating_inputs: NativeRatingInputs | None = None,
    provisional_ifs_tail_mode_by_station: dict[StationId, ProvisionalIfsTailMode]
    | None = None,
    selected_weather_by_station: Mapping[StationId, AssignmentWeatherInputs]
    | None = None,
) -> tuple[GroupModelInputs, dict[StationId, OperationalInputMetadata]] | None:
    assembly = assemble_group_operational_inputs_outcome(
        group=group,
        model=model,
        model_id=model_id,
        issue_time=issue_time,
        cycle_time=cycle_time,
        nwp_source_by_station=nwp_source_by_station,
        forcing_source=forcing_source,
        weather_forecast_store=weather_forecast_store,
        obs_store=obs_store,
        station_store=station_store,
        basin_store=basin_store,
        model_state_store=model_state_store,
        clock=clock,
        forecast_horizon_steps=forecast_horizon_steps,
        time_step=time_step,
        weather_policy=weather_policy,
        rating_inputs=rating_inputs,
        provisional_ifs_tail_mode_by_station=provisional_ifs_tail_mode_by_station,
        selected_weather_by_station=selected_weather_by_station,
    )
    if assembly.inputs is None:
        return None
    return assembly.inputs, assembly.metadata_by_station


def assemble_group_operational_inputs_outcome(
    *,
    group: StationGroup,
    model: GroupForecastModel,
    model_id: ModelId,
    issue_time: UtcDatetime,
    cycle_time: UtcDatetime,
    nwp_source_by_station: dict[StationId, str],
    forcing_source: WeatherReanalysisSource,
    weather_forecast_store: WeatherForecastStore,
    obs_store: ObservationStore,
    station_store: StationStore,
    basin_store: BasinStore,
    model_state_store: ModelStateStore,
    clock: Callable[[], UtcDatetime],
    forecast_horizon_steps: int,
    time_step: timedelta,
    weather_policy: FutureWeatherPolicy = FutureWeatherPolicy.LEGACY,
    rating_inputs: NativeRatingInputs | None = None,
    provisional_ifs_tail_mode_by_station: dict[StationId, ProvisionalIfsTailMode]
    | None = None,
    selected_weather_by_station: Mapping[StationId, AssignmentWeatherInputs]
    | None = None,
) -> GroupInputAssembly:
    expected = tuple(sorted(group.station_ids, key=str))
    unavailable: list[GroupMemberInputIssue] = []
    serviceable: list[tuple[StationModelInputs, OperationalInputMetadata]] = []
    requirements = model.data_requirements
    # Plan 805 A4b: a two-branch (3 h + daily) model has its own assembler;
    # the daily assembler below is not branched inside.
    sub_daily = bool(secondary_branches_of(model))
    if sub_daily:
        if selected_weather_by_station is not None or rating_inputs is not None:
            raise ConfigurationError(
                "sub-daily group models take neither selected weather nor rating inputs"
            )
        check_subdaily_model(model, time_step=time_step, forcing_source=forcing_source)

    def skip(
        sid: StationId,
        reason: GroupMemberInputReason,
        detail: InputFailureDetail | None = None,
    ) -> None:
        unavailable.append(
            GroupMemberInputIssue(station_id=sid, reason=reason, detail=detail)
        )
        log.warning(
            "run_group_forecast.station_inputs_unavailable",
            group_id=str(group.id),
            station_id=str(sid),
            model_id=str(model_id),
            issue_time=str(issue_time),
            reason=reason.value,
            **({} if detail is None else {"detail": detail}),
        )

    for sid in expected:
        if (
            selected_weather_by_station is not None
            and sid not in selected_weather_by_station
        ):
            skip(sid, GroupMemberInputReason.INPUTS_UNAVAILABLE)
            continue
        if sid not in nwp_source_by_station:
            skip(sid, GroupMemberInputReason.MISSING_FORECAST_BINDING)
            continue
        try:
            result = (
                assemble_subdaily_station_inputs(
                    station_id=sid,
                    model=model,
                    model_id=model_id,
                    issue_time=issue_time,
                    cycle_time=cycle_time,
                    nwp_source=nwp_source_by_station[sid],
                    forcing_source=forcing_source,
                    weather_forecast_store=weather_forecast_store,
                    obs_store=obs_store,
                    station_store=station_store,
                    basin_store=basin_store,
                    model_state_store=model_state_store,
                    clock=clock,
                    forecast_horizon_steps=forecast_horizon_steps,
                    time_step=time_step,
                )
                if sub_daily
                else assemble_station_operational_inputs(
                    station_id=sid,
                    model=model,
                    model_id=model_id,
                    issue_time=issue_time,
                    cycle_time=cycle_time,
                    nwp_source=nwp_source_by_station[sid],
                    forcing_source=forcing_source,
                    weather_forecast_store=weather_forecast_store,
                    obs_store=obs_store,
                    station_store=station_store,
                    basin_store=basin_store,
                    model_state_store=model_state_store,
                    clock=clock,
                    forecast_horizon_steps=forecast_horizon_steps,
                    time_step=time_step,
                    weather_policy=weather_policy,
                    rating_inputs=rating_inputs,
                    selected_weather=None
                    if selected_weather_by_station is None
                    else selected_weather_by_station[sid],
                    provisional_ifs_tail_mode=(
                        provisional_ifs_tail_mode_by_station or {}
                    ).get(sid, ProvisionalIfsTailMode.DISABLED),
                )
            )
        except StoreError:
            raise
        except InsufficientDataError:
            # Defensive service contract; current assemblers mostly return None
            # or empty frames for anticipated shortages.
            skip(sid, GroupMemberInputReason.INPUTS_UNAVAILABLE)
            continue
        except Exception as exc:
            _raise_store_error_if_connection_fatal(
                exc, group=group, model_id=model_id, operation="input_assembly"
            )
            raise
        if isinstance(result, SubdailyInputFailure):
            skip(sid, result.reason, result.detail)
            continue
        if result is None:
            skip(sid, GroupMemberInputReason.CADENCE_MISMATCH)
            continue
        station_input, metadata = result
        required_targets = requirements.required_past_targets
        targets = station_input.data.past_targets
        if required_targets and (
            targets.is_empty() or not required_targets.issubset(targets.columns)
        ):
            skip(sid, GroupMemberInputReason.MISSING_REQUIRED_TARGET)
            continue
        static = station_input.data.static
        names = sorted(requirements.static_features)
        if names and _missing_static(static, names):
            skip(sid, GroupMemberInputReason.MISSING_DECLARED_STATIC)
            continue
        projected = static.select(names) if names and static is not None else None
        station_input = replace(
            station_input, data=replace(station_input.data, static=projected)
        )
        if selected_weather_by_station is None and not _future_adequate(
            station_input.data.future_dynamic, model, model_id, group, sid
        ):
            skip(sid, GroupMemberInputReason.INSUFFICIENT_FUTURE)
            continue
        serviceable.append((station_input, metadata))

    serviceable = _reconcile_static_numbers(serviceable, skip)
    if not serviceable:
        log.warning(
            "run_group_forecast.no_serviceable_stations",
            group_id=str(group.id),
            model_id=str(model_id),
            issue_time=str(issue_time),
        )
        return GroupInputAssembly(
            expected_station_ids=expected,
            inputs=None,
            metadata_by_station={},
            unavailable_members=tuple(unavailable),
        )

    station_inputs = [inputs for inputs, _ in serviceable]
    _assert_consistent_station_inputs(station_inputs)
    first = station_inputs[0]
    # Output target names do not imply input history. Project only when the
    # model provides explicit past-known declarations; native legacy models
    # without that declaration retain their original target frames.
    target_names = sorted(requirements.required_past_targets or ())
    availability_names = [
        f"available_at_us:{name}"
        for name in target_names
        if any(
            f"available_at_us:{name}" in inp.data.past_targets.columns
            for inp in station_inputs
        )
    ]
    past_targets = [
        (
            inp.station_id,
            (
                inp.data.past_targets.select(
                    "timestamp",
                    *target_names,
                    *(
                        pl.col(name)
                        if name in inp.data.past_targets.columns
                        else pl.lit(None, dtype=pl.Int64).alias(name)
                        for name in availability_names
                    ),
                )
                if target_names
                else pl.DataFrame()
            )
            if requirements.required_past_targets is not None
            else inp.data.past_targets,
        )
        for inp in station_inputs
    ]
    past_dynamic = _conform_past_frames(
        [(inp.station_id, inp.data.past_dynamic) for inp in station_inputs],
        requirements.past_dynamic_features,
        first,
        requirements.lookback_steps,
    )
    metadata_by_station = {
        inp.station_id: replace(
            metadata, past_forcing_before_conformance=inp.data.past_dynamic
        )
        for inp, metadata in serviceable
    }
    static_parts = [
        (inp.station_id, inp.data.static)
        for inp in station_inputs
        if inp.data.static is not None
    ]
    inputs = GroupModelInputs(
        group_id=group.id,
        station_ids=tuple(inp.station_id for inp in station_inputs),
        past_targets=_stack_station_frames(past_targets),
        past_dynamic=_stack_station_frames(past_dynamic),
        future_dynamic=_stack_station_frames(
            [
                (
                    inp.station_id,
                    inp.data.future_dynamic.select(
                        "timestamp",
                        *sorted(set(inp.data.future_dynamic.columns) - {"timestamp"}),
                    )
                    if requirements.future_dynamic_features
                    else pl.DataFrame(),
                )
                for inp in station_inputs
            ]
        ),
        static=_stack_station_frames(static_parts) if static_parts else None,
        secondary_dynamic=_stack_secondary_frames(station_inputs),
        issue_time=first.issue_time,
        forecast_horizon_steps=first.forecast_horizon_steps,
        time_step=first.time_step,
        time_grid=first.time_grid,
        forcing_route=first.forcing_route,
        source_evidence=tuple(
            (inp.station_id, inp.source_evidence)
            for inp in station_inputs
            if inp.source_evidence is not None
        ),
    )
    return GroupInputAssembly(
        expected_station_ids=expected,
        inputs=inputs,
        metadata_by_station=metadata_by_station,
        unavailable_members=tuple(unavailable),
    )


def discover_group_runs(
    models: dict[ModelId, object],
    group_store: StationGroupStore,
) -> list[tuple[StationGroup, ModelId]]:
    return [
        (group, model_id)
        for model_id, model in models.items()
        if getattr(model, "artifact_scope", None) is ArtifactScope.GROUP
        for group in group_store.fetch_groups_for_model(model_id)
    ]


def _raise_store_error_if_connection_fatal(
    exc: Exception,
    *,
    group: StationGroup,
    model_id: ModelId,
    operation: str,
) -> None:
    if not is_connection_fatal(exc):
        return
    log.warning(
        "run_group_forecast.connection_fatal",
        group_id=str(group.id),
        model_id=str(model_id),
        operation=operation,
        error=str(exc),
    )
    msg = (
        f"Connection-fatal error during group forecast {operation} "
        f"for group {group.id} model {model_id}"
    )
    raise StoreError(msg) from exc


def _provisional_discharge_flags(
    *,
    station_id: StationId,
    group_inputs: GroupModelInputs,
    metadata: OperationalInputMetadata,
    lookback_steps: int,
    recent_steps: int,
) -> list[InputQualityFlag]:
    lineage = metadata.input_lineage
    if lookback_steps <= 0:
        return []
    frame = group_inputs.for_station(station_id).past_targets
    if "discharge" not in frame.columns:
        return []
    if (
        metadata.normalized_discharge_steps is None
        and (lineage is None or lineage.rating_input is None)
        and frame["discharge"].is_finite().any()
    ):
        return []
    lookback_steps = metadata.normalized_discharge_steps or lookback_steps
    expected = expected_past_buckets(
        group_inputs.issue_time,
        group_inputs.time_step,
        lookback_steps,
        grid=None if group_inputs.time_grid is None else group_inputs.time_grid.grid,
    )
    supplied = dict(frame.select("timestamp", "discharge").iter_rows())
    missing_cells = {
        slot
        for slot in expected
        if slot in supplied and (supplied[slot] is None or not isfinite(supplied[slot]))
    }
    absent = set(expected) - supplied.keys()
    missing = missing_cells | absent
    if not missing:
        return []
    recent: set[UtcDatetime] = (
        set(expected[-recent_steps:]) if recent_steps > 0 else set()
    )
    return [
        InputQualityFlag(
            category=InputQualityCategory.OBSERVATION,
            level=InputQualityLevel.DEGRADED
            if missing & recent
            else InputQualityLevel.PARTIAL,
            detail=(
                f"discharge unavailable in {len(missing)} of {len(expected)} "
                f"assembly slots: {len(missing_cells)} missing assembly cells "
                f"(including normalized interior omissions), "
                f"{len(absent)} undelivered edge slots; "
                f"{len(missing & recent)} within the {recent_steps} most recent steps"
            ),
        )
    ]


def _build_station_result(
    *,
    station_id: StationId,
    assignment: GroupModelAssignment,
    artifact_id: ArtifactId,
    group_inputs: GroupModelInputs,
    input_metadata: OperationalInputMetadata,
    data_requirements: ModelDataRequirements,
    ensembles: dict[str, ForecastEnsemble],
    new_state: bytes | None,
    evidence: ForecastEvidence,
    qc_checker: ForecastOutputQualityChecker,
    qc_rules: ForecastQcRuleSet,
    qc_overrides: list[StationForecastQcOverride],
    baselines: list[ClimBaseline],
    water_level_datum_masl: float | None,
    nwp_cycle_reference_time: UtcDatetime | None,
    nwp_cycle_source: NwpCycleSource,
    config: DeploymentConfig,
    clock: Callable[[], UtcDatetime],
    id_gen: Callable[[], UUID],
    automatic_issue_timezone: ZoneInfo | None = None,
) -> _StationResultOutcome:
    # Plan 404 T2 — QC runs on EVERY parameter before the verdict (mirrors
    # `run_station_forecast.py::check_forecast_parameter`'s member-path
    # restructuring). `rejected_parameters` carries every parameter's own
    # verdict + flags, for the rejected-forecast record if this station ends
    # up QC_FAILED; unused (discarded) on a passing station. Once a
    # parameter has failed, an error anywhere in a REMAINING parameter's
    # block is logged and that parameter is recorded QC_UNCHECKED — never
    # escaping this function (it never drops the whole group).
    lineage = input_metadata.input_lineage
    data_use = ForecastDataUse.STANDARD
    if lineage is not None:
        if lineage.rating_input is None:
            raise ValueError("native group received unknown input lineage")
        lineage = replace(
            lineage, rating_input=replace(lineage.rating_input, artifact_id=artifact_id)
        )
        data_use = ForecastDataUse.PROVISIONAL_RATING
    if any(e.model_id not in (None, assignment.model_id) for e in ensembles.values()):
        raise ModelOutputError("group output model identity differs from assignment")
    ensembles = {
        parameter: replace(ensemble, model_id=assignment.model_id)
        if ensemble.model_id is None
        else ensemble
        for parameter, ensemble in ensembles.items()
    }
    all_flags: dict[str, list[QcFlag]] = {}
    rejected_parameters: list[RejectedParameterPayload] = []
    failed_params: list[str] = []
    verdict_failed = False
    for param, ensemble in ensembles.items():
        datum = water_level_datum_masl if param == "water_level" else None
        if verdict_failed:
            try:
                flags = check_forecast_parameter(
                    ensemble,
                    param,
                    datum,
                    qc_checker,
                    qc_rules,
                    qc_overrides,
                    baselines,
                )
            except Exception as exc:
                log.error(
                    "run_group_forecast.qc_parameter_unchecked",
                    station_id=str(station_id),
                    model_id=str(assignment.model_id),
                    parameter=param,
                    error=str(exc),
                )
                all_flags[param] = []
                rejected_parameters.append(
                    RejectedParameterPayload(
                        ensemble=ensemble, qc_status=QcStatus.QC_UNCHECKED, qc_flags=()
                    )
                )
                continue
        else:
            flags = check_forecast_parameter(
                ensemble, param, datum, qc_checker, qc_rules, qc_overrides, baselines
            )

        all_flags[param] = flags
        worst = worst_qc_status(flags)
        rejected_parameters.append(
            RejectedParameterPayload(
                ensemble=ensemble, qc_status=worst, qc_flags=tuple(flags)
            )
        )
        if worst == QcStatus.QC_FAILED:
            verdict_failed = True
            failed_params.append(param)

    if verdict_failed:
        log.warning(
            "run_group_forecast.qc_failed",
            station_id=str(station_id),
            group_id=str(assignment.group_id),
            model_id=str(assignment.model_id),
            parameters=failed_params,
        )
        return _StationResultOutcome(
            result=None,
            rejected=RejectedAssignmentPayload(
                station_id=station_id,
                model_id=assignment.model_id,
                model_artifact_id=artifact_id,
                issued_at=group_inputs.issue_time,
                group_id=assignment.group_id,
                parameters=tuple(rejected_parameters),
                data_use=data_use,
                input_lineage=lineage,
            ),
        )

    iq_config = config.input_quality
    input_quality, input_quality_flags = assess_input_quality(
        observation_staleness_hours=input_metadata.observation_staleness_hours,
        observation_qc_coverage=input_metadata.observation_qc_coverage,
        warm_up_source=input_metadata.warm_up_source,
        warm_up_state_age_hours=input_metadata.warm_up_state_age_hours,
        nwp_cycle_source=nwp_cycle_source,
        nwp_age_hours=input_metadata.nwp_age_hours,
        obs_partial_hours=config.observation_staleness_warning_hours,
        config=iq_config,
        warmup_partial_hours=iq_config.warmup_snapshot_age_partial_hours,
        warmup_degraded_hours=iq_config.warmup_snapshot_age_degraded_hours,
    )

    # Plan 239 T1b: past-forcing gaps become an input-quality flag, never a
    # refusal (owner decision 2026-09-08). This function is already invoked
    # PER STATION, so the flags describe THIS station only — a gap at one
    # station of a group must never label its siblings.
    forcing_flags = past_forcing_flags(
        past_dynamic=(
            input_metadata.past_forcing_before_conformance
            if input_metadata.past_forcing_before_conformance is not None
            else group_inputs.for_station(station_id).past_dynamic
        ),
        features=data_requirements.past_dynamic_features,
        grid=None if group_inputs.time_grid is None else group_inputs.time_grid.grid,
        anchor=group_inputs.issue_time,
        time_step=group_inputs.time_step,
        lookback_steps=data_requirements.lookback_steps,
        recent_steps=iq_config.forcing_recent_steps,
        declared_lookbacks=dict(data_requirements.declared_lookbacks),
        filled=source_weather_gap_fills(
            dict(group_inputs.source_evidence).get(station_id)
        ),
    )
    try:
        observation_flags = _provisional_discharge_flags(
            station_id=station_id,
            group_inputs=group_inputs,
            metadata=input_metadata,
            lookback_steps=data_requirements.lookback_steps,
            recent_steps=iq_config.forcing_recent_steps,
        )
    except Exception as exc:
        log.warning(
            "run_group_forecast.discharge_coverage_diagnostic_failed",
            error_type=type(exc).__name__,
        )
        observation_flags = []
    weather_flags = selected_weather_quality_flags(
        dict(group_inputs.source_evidence).get(station_id),
        issue_time=group_inputs.issue_time,
    )
    if forcing_flags or observation_flags or weather_flags:
        input_quality_flags = (
            *input_quality_flags,
            *forcing_flags,
            *observation_flags,
            *weather_flags,
        )
        input_quality = aggregate_input_quality(list(input_quality_flags))

    forecasts: list[OperationalForecast] = []
    now = clock()
    if config.operational_weather.route is OperationalPastWeatherRoute.RECAP_COMBINED:
        refusal = selected_weather_issuance_refusal(
            dict(group_inputs.source_evidence).get(station_id),
            issue_time=group_inputs.issue_time,
            at=now,
            max_age_hours=config.nwp_max_fallback_age_hours,
            automatic_issue_timezone=automatic_issue_timezone,
        )
        if refusal is not None:
            return _StationResultOutcome(
                result=None,
                rejected=None,
                issue=GroupMemberInputIssue(
                    station_id=station_id, reason=GroupMemberInputReason(refusal.value)
                ),
            )
    for param, ensemble in ensembles.items():
        flags = all_flags[param]
        qc_status = worst_qc_status(flags)
        forecasts.append(
            OperationalForecast(
                id=ForecastId(id_gen()),
                station_id=station_id,
                model_id=assignment.model_id,
                model_artifact_id=artifact_id,
                issued_at=group_inputs.issue_time,
                nwp_cycle_reference_time=nwp_cycle_reference_time,
                nwp_cycle_source=nwp_cycle_source,
                representation=ensemble.representation,
                status=ForecastStatus.RAW,
                version=1,
                warm_up_source=input_metadata.warm_up_source,
                warm_up_state_age_hours=input_metadata.warm_up_state_age_hours,
                observation_staleness_hours=input_metadata.observation_staleness_hours,
                ensemble=ensemble,
                created_at=now,
                updated_at=now,
                qc_status=qc_status,
                qc_flags=tuple(flags),
                input_quality=input_quality,
                input_quality_flags=input_quality_flags,
                weather_evidence_version=(
                    evidence.weather_evidence_version
                    if config.operational_weather.route
                    is OperationalPastWeatherRoute.RECAP_COMBINED
                    else None
                ),
                evidence=evidence,
                data_use=data_use,
                input_lineage=lineage,
            )
        )

    return _StationResultOutcome(
        result=StationForecastResult(
            station_id=station_id,
            model_id=assignment.model_id,
            artifact_id=artifact_id,
            forecasts=forecasts,
            new_state=new_state,
            ensembles=dict(ensembles),
        ),
        rejected=None,
    )


def _group_forcing_gap_details(
    *,
    group_inputs: GroupModelInputs,
    data_requirements: ModelDataRequirements,
    iq_config: InputQualityConfig,
    metadata_by_station: dict[StationId, OperationalInputMetadata],
) -> dict[str, list[str]]:
    """Per-station past-forcing gaps, for a batch that already failed.

    Plan 239 T1b review (blocker, 2026-09-09): `predict_batch` failing returns
    ``{}`` for the WHOLE group, so no per-station result is ever built and the
    forcing flags computed in that builder never exist. The gap analysis is
    what explains a short-window refusal, so it is recomputed here — only on
    the failure path, so the happy path pays nothing.

    Stations with no gaps are omitted; an empty dict means forcing was intact
    and the batch failed for some other reason.
    """
    details: dict[str, list[str]] = {}
    declared = dict(data_requirements.declared_lookbacks)
    for station_id in group_inputs.station_ids:
        metadata = metadata_by_station.get(station_id)
        original = (
            metadata.past_forcing_before_conformance if metadata is not None else None
        )
        flags = past_forcing_flags(
            past_dynamic=original
            if original is not None
            else group_inputs.for_station(station_id).past_dynamic,
            features=data_requirements.past_dynamic_features,
            anchor=group_inputs.issue_time,
            time_step=group_inputs.time_step,
            lookback_steps=data_requirements.lookback_steps,
            recent_steps=iq_config.forcing_recent_steps,
            declared_lookbacks=declared,
            filled=source_weather_gap_fills(
                dict(group_inputs.source_evidence).get(station_id)
            ),
        )
        if flags:
            details[str(station_id)] = [flag.detail for flag in flags]
    return details


def run_group_forecast(
    *,
    group: StationGroup,
    group_inputs: GroupModelInputs,
    metadata_by_station: dict[StationId, OperationalInputMetadata],
    assignment: GroupModelAssignment,
    model: GroupForecastModel,
    artifact_store: ModelArtifactStore,
    qc_checker: ForecastOutputQualityChecker,
    qc_rules: ForecastQcRuleSet,
    qc_overrides: list[StationForecastQcOverride],
    baselines_by_station: dict[StationId, list[ClimBaseline]],
    nwp_cycle_reference_time: UtcDatetime | None,
    nwp_cycle_source: NwpCycleSource,
    config: DeploymentConfig,
    clock: Callable[[], UtcDatetime],
    id_gen: Callable[[], UUID],
    rng: random.Random,
    water_level_datums_masl: dict[StationId, float | None] | None = None,
    unavailable_members: tuple[GroupMemberInputIssue, ...] = (),
    frozen_artifact_id: ArtifactId | None = None,
    state_policy: GroupStatePolicy = GroupStatePolicy.PRESERVE,
    automatic_issue_timezone: ZoneInfo | None = None,
) -> GroupForecastOutcome:
    if (
        any(
            metadata.input_lineage is not None
            for metadata in metadata_by_station.values()
        )
        and state_policy is not GroupStatePolicy.STATELESS_ONLY
    ):
        raise ConfigurationError("provisional rating group requires STATELESS_ONLY")
    group_inputs = prepare_group_weather(
        group_inputs,
        model=model,
        model_id=assignment.model_id,
        config=config.weather_gap_fill,
    )
    expected = tuple(sorted(group.station_ids, key=str))
    unavailable = list(unavailable_members)
    serviceable_ids: list[StationId] = []
    sources = dict(group_inputs.source_evidence)
    for sid in group_inputs.station_ids:
        source = sources.get(sid)
        if _future_adequate(
            group_inputs.for_station(sid).future_dynamic,
            model,
            assignment.model_id,
            group,
            sid,
            forcing_route=group_inputs.forcing_route,
            time_step=group_inputs.time_step,
            selected_weather=None if source is None else source.weather_use,
        ):
            serviceable_ids.append(sid)
        else:
            unavailable.append(
                GroupMemberInputIssue(
                    station_id=sid, reason=GroupMemberInputReason.INSUFFICIENT_FUTURE
                )
            )
    if not serviceable_ids:
        return GroupForecastOutcome(
            results={},
            expected_station_ids=expected,
            unavailable_members=tuple(unavailable),
        )
    group_inputs = _select_group_members(group_inputs, tuple(serviceable_ids))
    if isinstance(model, GroupInputGate):
        try:
            issues = model.assess_group_inputs(group_inputs)
            excluded_ids = {issue.station_id for issue in issues}
            if len(excluded_ids) != len(issues) or not excluded_ids <= set(
                serviceable_ids
            ):
                raise ModelOutputError(
                    "group input gate returned invalid member identities"
                )
            unavailable.extend(issues)
            try:
                for issue in issues:
                    metadata = metadata_by_station.get(issue.station_id)
                    if metadata is not None:
                        coverage = _provisional_discharge_flags(
                            station_id=issue.station_id,
                            group_inputs=group_inputs,
                            metadata=metadata,
                            lookback_steps=model.data_requirements.lookback_steps,
                            recent_steps=config.input_quality.forcing_recent_steps,
                        )
                        if coverage:
                            log.warning(
                                "run_group_forecast.provisional_discharge_excluded",
                                station_id=str(issue.station_id),
                                reason=issue.reason.value,
                                coverage=[flag.detail for flag in coverage],
                            )
            except Exception as exc:
                # Diagnostics must not replace the gate's actual member decisions.
                log.warning(
                    "run_group_forecast.discharge_coverage_diagnostic_failed",
                    error_type=type(exc).__name__,
                )
            serviceable_ids = [
                sid for sid in serviceable_ids if sid not in excluded_ids
            ]
            if not serviceable_ids:
                log.warning(
                    "run_group_forecast.all_members_input_excluded",
                    group_id=str(group.id),
                    model_id=str(assignment.model_id),
                    excluded_count=len(issues),
                    forcing_gaps=_group_forcing_gap_details(
                        group_inputs=group_inputs,
                        data_requirements=model.data_requirements,
                        iq_config=config.input_quality,
                        metadata_by_station=metadata_by_station,
                    ),
                )
                return GroupForecastOutcome(
                    results={},
                    expected_station_ids=expected,
                    unavailable_members=tuple(unavailable),
                )
            group_inputs = _select_group_members(group_inputs, tuple(serviceable_ids))
        except StoreError:
            raise
        except Exception as exc:
            _raise_store_error_if_connection_fatal(
                exc,
                group=group,
                model_id=assignment.model_id,
                operation="input_gate",
            )
            log.error(
                "run_group_forecast.input_gate_failed",
                group_id=str(group.id),
                model_id=str(assignment.model_id),
                error_type=type(exc).__name__,
            )
            return GroupForecastOutcome(
                results={},
                expected_station_ids=expected,
                unavailable_members=tuple(unavailable),
                failure=exc,
            )

    try:
        if frozen_artifact_id is None:
            artifact_result = artifact_store.fetch_active_artifact(
                assignment.model_id,
                group_id=group.id,
            )
        else:
            record = artifact_store.fetch_artifact_record(frozen_artifact_id)
            if (
                record is None
                or record.model_id != assignment.model_id
                or record.group_id != group.id
                or record.status is not ModelArtifactStatus.ACTIVE
            ):
                raise ConfigurationError(
                    "frozen group artifact is no longer active or matching"
                )
            artifact_result = artifact_store.fetch_artifact(frozen_artifact_id)
            if artifact_result is None:
                raise ModelOutputError("frozen group artifact bytes are unavailable")
            if artifact_result[0] != frozen_artifact_id:
                raise StoreError("frozen group artifact returned a different identity")
    except StoreError:
        raise
    except Exception as exc:
        _raise_store_error_if_connection_fatal(
            exc,
            group=group,
            model_id=assignment.model_id,
            operation="artifact_fetch",
        )
        log.warning(
            "run_group_forecast.artifact_fetch_failed",
            group_id=str(group.id),
            model_id=str(assignment.model_id),
            error=str(exc),
        )
        return GroupForecastOutcome(
            results={},
            expected_station_ids=expected,
            unavailable_members=tuple(unavailable),
            failure=exc,
        )

    if artifact_result is None:
        log.warning(
            "run_group_forecast.no_active_artifact",
            group_id=str(group.id),
            model_id=str(assignment.model_id),
        )
        return GroupForecastOutcome(
            results={},
            expected_station_ids=expected,
            unavailable_members=tuple(unavailable),
        )

    artifact_id, artifact_bytes = artifact_result
    rng_state = rng.getstate()
    # Plan 805 A5b (D4): a shadow model's forecasts carry no evidence capture.
    evidence = (
        incomplete_evidence("shadow_model")
        if assignment.model_id in config.shadow_model_ids
        else capture_group_evidence(
            inputs=group_inputs,
            model=model,
            model_id=assignment.model_id,
            artifact_bytes=artifact_bytes,
            rng_state=rng_state,
            config=config,
            qc_rules=qc_rules,
            qc_overrides=qc_overrides,
            baselines_by_station=baselines_by_station,
            water_level_datums_masl=water_level_datums_masl or {},
        )
    )

    from sapphire_flow.services.selected_weather_evidence import (
        require_common_weather_cycle,
        validate_selected_capture,
    )

    selected_sources = dict(group_inputs.source_evidence)
    if config.operational_weather.route is OperationalPastWeatherRoute.RECAP_COMBINED:
        validate_selected_capture(
            evidence,
            sources={
                sid: selected_sources.get(sid) for sid in group_inputs.station_ids
            },
            model_id=assignment.model_id,
            issue_time=group_inputs.issue_time,
            max_bytes=config.operational_weather.max_evidence_bytes,
        )
        require_common_weather_cycle(
            source.weather_use for source in selected_sources.values()
        )

    try:
        require_matching_artifact_config(
            model, assignment.model_id, artifact_store, artifact_id
        )
        artifact = model.deserialize_artifact(artifact_bytes)
        if (
            config.operational_weather.route
            is OperationalPastWeatherRoute.RECAP_COMBINED
        ):
            checked_at = clock()
            refusals = [
                GroupMemberInputIssue(
                    station_id=sid, reason=GroupMemberInputReason(refusal.value)
                )
                for sid in group_inputs.station_ids
                if (
                    refusal := selected_weather_issuance_refusal(
                        selected_sources.get(sid),
                        issue_time=group_inputs.issue_time,
                        at=checked_at,
                        max_age_hours=config.nwp_max_fallback_age_hours,
                        automatic_issue_timezone=automatic_issue_timezone,
                    )
                )
                is not None
            ]
            if refusals:
                if len(refusals) != len(group_inputs.station_ids):
                    raise ConfigurationError(
                        "selected group issuance facts are inconsistent"
                    )
                return GroupForecastOutcome(
                    results={},
                    expected_station_ids=expected,
                    unavailable_members=tuple([*unavailable, *refusals]),
                )
        batch_result = model.predict_batch(artifact, group_inputs, rng)
    except ModelPredictionFailure as exc:
        log.warning(
            "run_group_forecast.predict_batch_failed",
            group_id=str(group.id),
            model_id=str(assignment.model_id),
            error=str(exc),
            forcing_gaps=_group_forcing_gap_details(
                group_inputs=group_inputs,
                data_requirements=model.data_requirements,
                iq_config=config.input_quality,
                metadata_by_station=metadata_by_station,
            ),
        )
        return GroupForecastOutcome(
            results={},
            expected_station_ids=expected,
            unavailable_members=tuple(unavailable),
        )
    except StoreError:
        raise
    except Exception as exc:
        _raise_store_error_if_connection_fatal(
            exc,
            group=group,
            model_id=assignment.model_id,
            operation="predict_batch",
        )
        log.warning(
            "run_group_forecast.predict_batch_failed",
            group_id=str(group.id),
            model_id=str(assignment.model_id),
            error=str(exc),
            forcing_gaps=_group_forcing_gap_details(
                group_inputs=group_inputs,
                data_requirements=model.data_requirements,
                iq_config=config.input_quality,
                metadata_by_station=metadata_by_station,
            ),
        )
        return GroupForecastOutcome(
            results={},
            expected_station_ids=expected,
            unavailable_members=tuple(unavailable),
            failure=exc,
        )

    if state_policy is GroupStatePolicy.STATELESS_ONLY and any(
        new_state is not None for _, new_state in batch_result.values()
    ):
        raise ModelOutputError(
            "stateless group execution returned unexpected post-state"
        )

    expected_station_ids = set(group_inputs.station_ids)
    if not batch_result:
        log.warning(
            "run_group_forecast.batch_empty",
            group_id=str(group.id),
            model_id=str(assignment.model_id),
            forcing_gaps=_group_forcing_gap_details(
                group_inputs=group_inputs,
                data_requirements=model.data_requirements,
                iq_config=config.input_quality,
                metadata_by_station=metadata_by_station,
            ),
        )

    missing_station_ids = sorted(expected_station_ids - set(batch_result), key=str)
    if missing_station_ids:
        # Cross-check review 2026-09-09: a batch can come back PARTIAL rather
        # than failing — the FI adapter skips a station whose variables all
        # report FAILURE and returns its successful siblings. That station gets
        # no per-station result, so the forcing flags built in the result
        # builder never exist for it. Diagnose exactly the ones that vanished.
        gaps = _group_forcing_gap_details(
            group_inputs=group_inputs,
            data_requirements=model.data_requirements,
            iq_config=config.input_quality,
            metadata_by_station=metadata_by_station,
        )
        log.warning(
            "run_group_forecast.batch_missing_station_outputs",
            group_id=str(group.id),
            model_id=str(assignment.model_id),
            station_ids=[str(station_id) for station_id in missing_station_ids],
            forcing_gaps={
                str(sid): gaps[str(sid)]
                for sid in missing_station_ids
                if str(sid) in gaps
            },
        )

    results: dict[StationId, StationForecastResult] = {}
    rejected_payloads: list[RejectedAssignmentPayload] = []
    for station_id, (ensembles, new_state) in batch_result.items():
        input_metadata = metadata_by_station.get(station_id)
        if station_id not in expected_station_ids or input_metadata is None:
            log.warning(
                "run_group_forecast.batch_unexpected_station_output",
                group_id=str(group.id),
                model_id=str(assignment.model_id),
                station_id=str(station_id),
            )
            continue
        # Plan 404 T2 — a station RAISING here (an ordinary, unanticipated
        # error, not a QC rejection — `_build_station_result` never raises
        # for a QC_FAILED parameter, only returns it) must not silently drop
        # an EARLIER station's already-collected rejection. `GroupForecastError`
        # carries `rejected_payloads` gathered so far plus the original
        # exception; the flow's handler buffers them and skips the group
        # exactly as the pre-Plan-404 generic handler did.
        try:
            outcome = _build_station_result(
                station_id=station_id,
                assignment=assignment,
                artifact_id=artifact_id,
                group_inputs=group_inputs,
                input_metadata=input_metadata,
                data_requirements=model.data_requirements,
                ensembles=ensembles,
                new_state=new_state,
                evidence=evidence,
                qc_checker=qc_checker,
                qc_rules=qc_rules,
                qc_overrides=qc_overrides,
                baselines=baselines_by_station.get(station_id, []),
                water_level_datum_masl=(water_level_datums_masl or {}).get(station_id),
                nwp_cycle_reference_time=nwp_cycle_reference_time,
                nwp_cycle_source=nwp_cycle_source,
                config=config,
                clock=clock,
                id_gen=id_gen,
                automatic_issue_timezone=automatic_issue_timezone,
            )
        except Exception as exc:
            raise GroupForecastError(
                f"station {station_id} raised while building its group result: {exc}",
                rejected=tuple(rejected_payloads),
                original=exc,
            ) from exc
        if outcome.issue is not None:
            unavailable.append(outcome.issue)
        if outcome.rejected is not None:
            rejected_payloads.append(outcome.rejected)
        if outcome.result is not None:
            results[station_id] = outcome.result

    return GroupForecastOutcome(
        results=results,
        rejected=tuple(rejected_payloads),
        expected_station_ids=expected,
        unavailable_members=tuple(unavailable),
    )
