from __future__ import annotations

import time
from itertools import batched
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import polars as pl
import psycopg
import psycopg.errors
import structlog
from sqlalchemy.exc import (
    DisconnectionError,
    InterfaceError,
    InternalError,
    OperationalError,
    PendingRollbackError,
)

from sapphire_flow.exceptions import ConfigurationError, StoreError
from sapphire_flow.protocols.forecast_model import (
    BatchGroupHindcastModel,
    GroupInputGate,
)
from sapphire_flow.services.caravan_statics import (
    declared_static_naming,
    project_declared_static_attributes,
)
from sapphire_flow.services.hindcast_inputs import (
    prepare_hindcast_inputs,
    source_fetch_bounds,
)
from sapphire_flow.services.provisional_hindcast import (
    ProvisionalHindcastInputs,
    apply_provisional_inputs,
)
from sapphire_flow.services.rating_inputs import matching_discharge_support
from sapphire_flow.services.static_frames import (
    align_null_static_types as _align_null_static_types,
)
from sapphire_flow.services.training_data import (
    aligned_lookback_bounds,
    floor_to_time_step,
    resample_to_time_step,
    resolved_aggregation_methods,
    validate_time_step_cadence,
)
from sapphire_flow.types.datetime import UtcDatetime, ensure_utc
from sapphire_flow.types.enums import (
    AggregationMethod,
    ForcingRoute,
    ForcingType,
    QcStatus,
    StaticNaming,
)
from sapphire_flow.types.forecast import HindcastForecast
from sapphire_flow.types.hindcast_inputs import (
    HistoricalAvailabilityPolicy,
    HistoricalSourcePeriod,
    PreparedHindcastInputs,
)
from sapphire_flow.types.ids import (
    ArtifactId,
    HindcastForecastId,
    ModelId,
    ObservationId,
    StationGroupId,
    StationId,
)
from sapphire_flow.types.model import (
    GroupModelInputs,
    StationInputData,
    StationModelInputs,
)
from sapphire_flow.types.skill_evaluation import (
    EvaluationInputPurpose,
    EvaluationKnowledge,
)
from sapphire_flow.types.training import HindcastStepResult

if TYPE_CHECKING:
    import random
    from collections.abc import Callable, Iterator, Mapping
    from datetime import timedelta

    from sapphire_flow.protocols.adapters import WeatherReanalysisSource
    from sapphire_flow.protocols.forecast_model import (
        GroupForecastModel,
        StationForecastModel,
    )
    from sapphire_flow.protocols.stores import (
        BasinStore,
        HindcastStore,
        ObservationStore,
        StationStore,
    )
    from sapphire_flow.types.ensemble import ForecastEnsemble
    from sapphire_flow.types.historical_forcing import RawHistoricalForcing
    from sapphire_flow.types.model import ModelArtifact, ModelDataRequirements
    from sapphire_flow.types.observation import Observation
    from sapphire_flow.types.provisional_hindcast import ProvisionalHindcastEvidence
    from sapphire_flow.types.station import (
        StationConfig,
        StationGroup,
        StationWeatherSource,
    )

log = structlog.get_logger(__name__)

DEFAULT_HINDCAST_ISSUE_BATCH_SIZE = 7


def _hindcast_observations(
    observations: list[Observation],
    source_periods: tuple[HistoricalSourcePeriod, ...],
    provisional: ProvisionalHindcastInputs | None,
    station_id: StationId,
    model_id: ModelId,
    requirements: ModelDataRequirements,
) -> list[Observation]:
    if provisional is None:
        return observations
    if not provisional.native.binding(station_id, model_id).dated_selection:
        return []
    from sapphire_flow.types.forecast_period import ForecastPeriodDefinition

    declared = requirements.time_grid
    assert declared is not None
    period = ForecastPeriodDefinition(
        grid=declared.grid,
        label=declared.label,
        aggregation=resolved_aggregation_methods(requirements)["discharge"],
    )
    exact = {
        entry.key
        for entry in source_periods
        if matching_discharge_support(entry, period)
    }
    return [
        row
        for row in observations
        if (station_id, row.source.value, row.parameter) in exact
    ]


def _validate_declared_output(
    ensemble: ForecastEnsemble,
    *,
    station_id: StationId,
    issue_time: UtcDatetime,
    requirements: ModelDataRequirements,
    forecast_horizon_steps: int,
) -> None:
    declared = requirements.time_grid
    if declared is None:
        return
    period = ensemble.period_definition
    if (
        period is None
        or period.grid != declared.grid
        or period.label != declared.label
        or ensemble.station_id != station_id
        or ensemble.issued_at != issue_time
        or ensemble.forecast_horizon_steps != forecast_horizon_steps
    ):
        raise ValueError("hindcast output differs from the requested period contract")


def resolve_hindcast_issue_batch_size(
    model: object, requested: int = DEFAULT_HINDCAST_ISSUE_BATCH_SIZE
) -> int:
    if type(requested) is not int or requested < 1:
        raise ValueError("issue_batch_size must be a positive integer")
    if isinstance(model, BatchGroupHindcastModel) and model.supports_batch_hindcast:
        return requested
    return 1


_CONNECTION_FATAL_KEYWORDS = frozenset(
    {
        "adminshutdown",
        "server closed",
        "connection reset",
        "connection refused",
        "terminating connection",
        "could not connect",
    }
)


def is_connection_fatal(exc: Exception) -> bool:
    """Return True if the exception indicates the DB connection is dead."""
    if isinstance(exc, (DisconnectionError, InterfaceError, PendingRollbackError)):
        return True
    if isinstance(exc, (OperationalError, InternalError)):
        msg = str(exc).lower()
        return any(kw in msg for kw in _CONNECTION_FATAL_KEYWORDS)
    if isinstance(exc, psycopg.Error):
        _fatal_psycopg = (
            psycopg.errors.AdminShutdown,
            psycopg.errors.CrashShutdown,
            psycopg.errors.ConnectionFailure,
            psycopg.errors.ConnectionDoesNotExist,
            psycopg.errors.CannotConnectNow,
        )
        if isinstance(exc, _fatal_psycopg):
            return True
        msg = str(exc).lower()
        return any(kw in msg for kw in _CONNECTION_FATAL_KEYWORDS)
    return False


def _issue_times(
    period_start: UtcDatetime,
    period_end: UtcDatetime,
    time_step: timedelta,
) -> list[UtcDatetime]:
    times = []
    t = period_start
    while t < period_end:
        times.append(t)
        t = ensure_utc(t + time_step)
    return times


def _raw_forcing_to_dataframe(
    raw_records: list,
    station_id: StationId,
    parameters: list[str],
) -> pl.DataFrame | None:
    rows = [
        {"timestamp": r.valid_time, r.parameter: r.value}
        for r in raw_records
        if r.station_id == station_id and r.parameter in parameters
    ]
    if not rows:
        return None
    all_timestamps = sorted({r["timestamp"] for r in rows})
    pivot: dict[object, dict] = {ts: {"timestamp": ts} for ts in all_timestamps}
    for row in rows:
        ts = row["timestamp"]
        for key, val in row.items():
            if key != "timestamp":
                pivot[ts][key] = val
    return pl.DataFrame(list(pivot.values()))


def _observations_to_dataframe(
    observations: list, parameter: str = "discharge"
) -> pl.DataFrame:
    rows = [{"timestamp": o.timestamp, parameter: o.value} for o in observations]
    return pl.DataFrame(rows)


def _assemble_hindcast_inputs(
    station_id: StationId,
    issue_time: UtcDatetime,
    lookback_steps: int,
    time_step: timedelta,
    forecast_horizon_steps: int,
    required_features: list[str],
    all_forcing: list[RawHistoricalForcing],
    all_observations: list[Observation],
    weather_sources: list[StationWeatherSource],
    static_attributes: pl.DataFrame | None,
    parameter: str = "discharge",
    declared_lookback_steps: int | None = None,
    aggregation_methods: dict[str, AggregationMethod] | None = None,
) -> StationModelInputs | None:
    # Plan 239 T1a review (blocker): forcing was selected over the NAIVE
    # `issue_time - lookback * step` window while `past_targets` used the
    # aligned one. At a 06Z daily issue that makes the oldest forcing bucket
    # partial — a fraction of a day resampled and presented as a whole one,
    # which is exactly the defect Plan 228 D4 fixed for observations.
    forcing_start = floor_to_time_step(issue_time, time_step) - (
        lookback_steps * time_step
    )
    forcing_start = ensure_utc(forcing_start)
    # +1 because the fetch end is exclusive
    horizon_end = ensure_utc(issue_time + (forecast_horizon_steps + 1) * time_step)

    station_ids = {cfg.station_id for cfg in weather_sources}
    raw_forcing = [
        r
        for r in all_forcing
        if r.station_id in station_ids
        and forcing_start <= r.valid_time < horizon_end
        and r.parameter in required_features
    ]

    # Plan 228 D4: past_targets bounds are ALIGNED to UTC-calendar bucket
    # boundaries and EXTENDED so `lookback_steps` buckets are all complete —
    # a naive `[issue_time - lookback_steps * time_step, issue_time)` window
    # has a partial bucket at both ends whenever `issue_time` is not itself a
    # boundary (a 06:00 UTC cycle for a daily model). NO-FUTURE-LEAKAGE still
    # holds: `target_bucket_end <= issue_time` by construction.
    target_lookback_start, target_bucket_end = aligned_lookback_bounds(
        issue_time, lookback_steps, time_step
    )
    observations = [
        o
        for o in all_observations
        if o.station_id == station_id
        and o.parameter == parameter
        and o.qc_status == QcStatus.QC_PASSED
        and target_lookback_start <= o.timestamp < target_bucket_end
    ]

    if not observations:
        log.warning(
            "hindcast.skip.no_observations",
            station_id=str(station_id),
            issue_time=str(issue_time),
        )
        return None

    if required_features:
        forcing_df = _raw_forcing_to_dataframe(
            raw_forcing, station_id, required_features
        )
        if forcing_df is None:
            log.warning(
                "hindcast.skip.no_forcing",
                station_id=str(station_id),
                issue_time=str(issue_time),
            )
            return None
    else:
        forcing_df = pl.DataFrame(schema={"timestamp": pl.Datetime("us", "UTC")})

    # Plan 228 P1: the operational path resamples observations to the
    # model's time_step before delivery (`operational_inputs.py`); hindcast
    # did not, so a model's `lookback_steps` count of RAW rows (~10-minute
    # cadence) was read as that many days. The FI contract keys
    # `PastKnownVariable.lookback` on the declared `time_step` (D1) — SAP3,
    # not the model, owns aggregating to it. `validate_time_step_cadence` is
    # the backstop: it fails loudly if a future change breaks this instead
    # of silently shipping raw rows again. Buckets are UTC-calendar-aligned
    # (D4) — the fetch bounds above already put `issue_time`'s own phase out
    # of the picture, so no `anchor` is passed (or exists) here.
    obs_df = _observations_to_dataframe(observations, parameter)
    obs_df = resample_to_time_step(
        obs_df, time_step, aggregation_methods=aggregation_methods
    )
    # ALSO FIX #1 (Plan 228 per-run scope): validate only the window the
    # model actually CONSUMES (`declared_lookback_steps`, the model's own
    # `data_requirements.lookback_steps`), never the runner's much larger
    # fetch window (`lookback_steps`, default 720). Without this, a single
    # stale bucket anywhere in a 720-bucket fetch — far outside what a
    # 7-step model ever reads via `.tail(7)` — suppressed the hindcast step
    # entirely. `declared_lookback_steps=None` (no model context available)
    # falls back to validating the whole delivered frame, unchanged.
    #
    # Review fixer round (major): `.tail()` trims the CHRONOLOGICAL tail, so
    # it must run against timestamp-sorted rows — `resample_to_time_step`
    # now guarantees that on every return path, but this explicit `.sort()`
    # keeps the invariant local rather than relying on a callee's contract
    # (the observation store issues no `ORDER BY`, so an unsorted frame here
    # would silently validate an arbitrary physical tail instead).
    obs_df = obs_df.sort("timestamp")
    validation_window = (
        obs_df.tail(declared_lookback_steps)
        if declared_lookback_steps is not None
        else obs_df
    )
    # Review fixer round (major): a real BAFU/SwissMetNet lookback window
    # can legitimately contain an isolated missing bucket (sensor/comms gap)
    # — the SAME real-world condition `no_observations`/`no_forcing` above
    # already treat as "insufficient data for this step", never as a bug.
    # A cadence mismatch caught here gets the identical treatment: skip this
    # ONE step (`HindcastStepResult(success=False, error="insufficient
    # data")` at the call site), not an undifferentiated exception.
    try:
        validate_time_step_cadence(
            validation_window, time_step, context="hindcast.past_targets"
        )
    except ConfigurationError as exc:
        log.warning(
            "hindcast.skip.cadence_mismatch",
            station_id=str(station_id),
            issue_time=str(issue_time),
            error=str(exc),
        )
        return None

    # Split forcing into past (≤ issue_time) and future (> issue_time).
    # Reanalysis serves as teacher forcing in hindcast (v0-scope §A13).
    # Plan 239 T1a: split on BUCKET boundaries, not on the raw instant, and
    # resample BOTH halves to the declared step. The hindcast is what every
    # skill score is computed from, so a resolution mismatch here makes the
    # score describe a model that was never run that way.
    #
    # T0's expected-set table: the past set is the buckets STRICTLY BEFORE
    # `T0 = floor(issue_time)` — `T0` itself is the bucket in progress, and a
    # `<= issue_time` split put it in the PAST half at every aligned issue
    # time (review blocker). The future set starts AT `T0` when the issue
    # instant is exactly on a boundary (the whole bucket is future data), and
    # at `T0 + step` otherwise — rows inside a partly-elapsed `T0` belong to
    # neither half and are correctly dropped.
    bucket_start = floor_to_time_step(issue_time, time_step)
    first_future = (
        bucket_start
        if ensure_utc(issue_time) == bucket_start
        else ensure_utc(bucket_start + time_step)
    )
    past_dynamic = resample_to_time_step(
        forcing_df.filter(pl.col("timestamp") < bucket_start),
        time_step,
        aggregation_methods=aggregation_methods,
    )
    # Resampled TOO: leaving it raw while the past half is daily would deliver
    # one frame at two resolutions — an inconsistency this change would have
    # introduced rather than found.
    #
    # Round-2 review (blocker): bound the END on the BUCKET as well. The fetch
    # window is `issue_time + (H+1) * step` (exclusive), which once the first
    # future bucket moved to `T0` delivered H+1 buckets, not H — an extra
    # forecast lead in every stored hindcast, since `NwpRegression` forecasts
    # every row it is given. Off-boundary it was worse: the trailing bucket was
    # built from a fraction of a day (measured: 6 hours of 24 at a 06Z issue)
    # and labelled a whole one — the same partial-bucket defect this plan
    # exists to remove, reintroduced on the future side.
    future_end = ensure_utc(first_future + forecast_horizon_steps * time_step)
    future_dynamic = resample_to_time_step(
        forcing_df.filter(
            (pl.col("timestamp") >= first_future) & (pl.col("timestamp") < future_end)
        ),
        time_step,
        aggregation_methods=aggregation_methods,
    )

    station_data = StationInputData(
        past_targets=obs_df,
        past_dynamic=past_dynamic,
        future_dynamic=future_dynamic,
        static=static_attributes,
    )

    return StationModelInputs(
        station_id=station_id,
        data=station_data,
        issue_time=issue_time,
        forecast_horizon_steps=forecast_horizon_steps,
        time_step=time_step,
    )


def _load_static_attributes(
    basin_store: BasinStore,
    station_config: StationConfig,
    declared_names: frozenset[str],
    static_naming: StaticNaming,
) -> pl.DataFrame | None:
    if station_config.basin_id is None:
        return None
    basin = basin_store.fetch_basin(station_config.basin_id)
    if basin is not None and basin.attributes:
        # Plan 155 T2 (G8) + D16: project a Caravan-DECLARING model's own
        # static names (D15's `caravan:`-namespaced resolution) alongside
        # the untouched HydroATLAS canonicals -- see
        # `services/caravan_statics.py`. A NATIVE model (the default) keeps
        # today's unprojected frame byte-for-byte.
        if static_naming is StaticNaming.CARAVAN:
            return pl.DataFrame(
                [
                    project_declared_static_attributes(
                        basin.attributes,
                        declared_names,
                        station_code=station_config.code,
                    )
                ]
            )
        return pl.DataFrame([basin.attributes])
    return None


# ---------------------------------------------------------------------------
# Preserve assembled hindcast partitions without the legacy instant-time split.
# ---------------------------------------------------------------------------


def _stack_hindcast_inputs(
    group_id: StationGroupId, inputs: dict[StationId, StationModelInputs]
) -> GroupModelInputs:
    if not inputs:
        raise ValueError("Cannot stack empty inputs dict")
    first = next(iter(inputs.values()))
    for sid, inp in inputs.items():
        if sid != inp.station_id:
            raise ValueError(f"station_id mismatch: key {sid}, input {inp.station_id}")
        if inp.forcing_route is not ForcingRoute.LEGACY_SUPERSET:
            raise ValueError(
                f"Unsupported forcing_route for station {sid}: {inp.forcing_route}"
            )
        if inp.issue_time != first.issue_time:
            raise ValueError(
                f"Inconsistent issue_time: station {sid} has {inp.issue_time}, "
                f"expected {first.issue_time}"
            )
        if inp.forecast_horizon_steps != first.forecast_horizon_steps:
            raise ValueError(
                f"Inconsistent forecast_horizon_steps: station {sid} has "
                f"{inp.forecast_horizon_steps}, expected {first.forecast_horizon_steps}"
            )
        if inp.time_step != first.time_step:
            raise ValueError(
                f"Inconsistent time_step: station {sid} has {inp.time_step}, "
                f"expected {first.time_step}"
            )
        if inp.time_grid != first.time_grid:
            raise ConfigurationError("hindcast group members have different time grids")

    def stack(frames: list[tuple[StationId, pl.DataFrame]]) -> pl.DataFrame:
        return pl.concat(
            [
                frame.with_columns(
                    pl.Series("station_id", [str(sid)] * frame.height, dtype=pl.String)
                ).select("station_id", pl.exclude("station_id"))
                for sid, frame in frames
            ]
        )

    static = [
        (sid, inp.data.static)
        for sid, inp in inputs.items()
        if inp.data.static is not None
    ]
    return GroupModelInputs(
        group_id=group_id,
        station_ids=tuple(inputs),
        past_targets=stack(
            [(sid, inp.data.past_targets) for sid, inp in inputs.items()]
        ),
        past_dynamic=stack(
            [(sid, inp.data.past_dynamic) for sid, inp in inputs.items()]
        ),
        future_dynamic=stack(
            [(sid, inp.data.future_dynamic) for sid, inp in inputs.items()]
        ),
        static=stack(_align_null_static_types(static)) if static else None,
        issue_time=first.issue_time,
        forecast_horizon_steps=first.forecast_horizon_steps,
        time_step=first.time_step,
        time_grid=first.time_grid,
        source_evidence=tuple(
            (sid, inp.source_evidence)
            for sid, inp in inputs.items()
            if inp.source_evidence is not None
        ),
    )


def run_station_hindcast(
    model: StationForecastModel,
    artifact: ModelArtifact,
    station_id: StationId,
    model_id: ModelId,
    artifact_id: ArtifactId,
    period_start: UtcDatetime,
    period_end: UtcDatetime,
    time_step: timedelta,
    forcing_source: WeatherReanalysisSource,
    obs_store: ObservationStore,
    hindcast_store: HindcastStore,
    station_store: StationStore,
    basin_store: BasinStore,
    clock: Callable[[], UtcDatetime],
    rng: random.Random,
    hindcast_run_id: UUID,
    forecast_horizon_steps: int | None = None,
    lookback_steps: int | None = None,
    source_periods: tuple[HistoricalSourcePeriod, ...] = (),
    availability_policy: HistoricalAvailabilityPolicy = (
        HistoricalAvailabilityPolicy.RECORDED_ONLY
    ),
    observed_availability: Mapping[ObservationId, UtcDatetime] | None = None,
    provisional_inputs: ProvisionalHindcastInputs | None = None,
) -> list[HindcastStepResult]:
    if lookback_steps is None:
        lookback_steps = model.data_requirements.lookback_steps
    declared = model.data_requirements.time_grid
    if (
        provisional_inputs is not None
        and provisional_inputs.reconstruction_time > clock()
    ):
        raise ConfigurationError("rating reconstruction time is in the future")
    if provisional_inputs is not None:
        if declared is None or model.data_requirements.target_parameters != frozenset(
            {"discharge"}
        ):
            raise ConfigurationError(
                "provisional hindcast requires declared discharge grid"
            )
        if provisional_inputs.source_availability is not availability_policy:
            raise ConfigurationError(
                "provisional source availability differs from run policy"
            )
        if (
            provisional_inputs.knowledge is EvaluationKnowledge.REVISED_RATING
            and provisional_inputs.reconstruction_time < period_end
        ):
            raise ConfigurationError(
                "rating reconstruction must cover the whole hindcast run"
            )
    if declared is None and (
        source_periods
        or observed_availability
        or availability_policy is not HistoricalAvailabilityPolicy.RECORDED_ONLY
    ):
        raise ConfigurationError(
            "legacy hindcasts do not accept declared input contracts"
        )
    if (
        declared is not None
        and lookback_steps != model.data_requirements.lookback_steps
    ):
        raise ConfigurationError(
            "declared hindcasts require the model's declared lookback"
        )
    if declared is not None and not source_periods:
        raise ConfigurationError(
            "declared-grid hindcasts require period-aware observation qualification"
        )
    station_config = station_store.fetch_station(station_id)
    if station_config is None:
        raise ValueError(f"Station {station_id} not found")

    if forecast_horizon_steps is None:
        forecast_horizon_steps = model.data_requirements.forecast_horizon_steps
    log.debug(
        "hindcast.horizon_resolved",
        forecast_horizon_steps=forecast_horizon_steps,
        model_id=str(model_id),
        station_id=str(station_id),
    )

    weather_sources = station_store.fetch_reanalysis_bindings(station_id)
    static_df = _load_static_attributes(
        basin_store,
        station_config,
        model.data_requirements.static_features,
        declared_static_naming(model),
    )
    # Fetch BOTH past- and future-known forcing from reanalysis: future-dynamic
    # forcing (e.g. NWP precip/temp) is teacher-forced in hindcast and must be
    # present for models whose forcing is future-known only (past set empty).
    required_features = sorted(
        model.data_requirements.past_dynamic_features
        | model.data_requirements.future_dynamic_features
    )
    targets = station_config.forecast_targets
    parameter = next(iter(targets), "discharge") if targets else "discharge"

    # Pre-fetch all data for the full period (H.2 + H.3 from architecture).
    # Plan 228 D4: aligned to the EARLIEST issue_time's own complete-bucket
    # window (never later than the naive `period_start - lookback_steps *
    # time_step`), so the per-step assembler always finds its aligned
    # lookback fully covered by this prefetch.
    full_start, _ = aligned_lookback_bounds(period_start, lookback_steps, time_step)
    full_end = ensure_utc(period_end + (forecast_horizon_steps + 1) * time_step)
    if declared is not None:
        if (
            time_step != declared.grid.step
            or lookback_steps < model.data_requirements.lookback_steps
        ):
            raise ConfigurationError(
                "hindcast cadence/lookback does not satisfy model declaration"
            )
        full_start, _ = declared.grid.lookback_bounds(period_start, lookback_steps)
        full_end = ensure_utc(
            declared.grid.floor(period_end) + forecast_horizon_steps * time_step
        )
    station_periods = tuple(
        item for item in source_periods if item.station_id == station_id
    )
    read_start, read_end = source_fetch_bounds(full_start, full_end, station_periods)

    t0 = time.perf_counter()
    if required_features:
        all_forcing = forcing_source.fetch_reanalysis(
            station_configs=weather_sources,
            start=read_start,
            end=read_end,
            parameters=required_features,
        )
    else:
        all_forcing = []
    all_observations = obs_store.fetch_observations(
        station_id=station_id,
        parameter=parameter,
        start=read_start,
        end=read_end if declared is not None else period_end,
        qc_status=QcStatus.QC_PASSED,
    )
    log.info(
        "hindcast.prefetch_completed",
        station_id=str(station_id),
        forcing_records=len(all_forcing),
        observation_records=len(all_observations),
        duration_ms=round((time.perf_counter() - t0) * 1000, 1),
    )

    rating_binding = (
        provisional_inputs.native.binding(station_id, model_id)
        if provisional_inputs is not None
        else None
    )
    prepared = (
        prepare_hindcast_inputs(
            station_id=station_id,
            requirements=model.data_requirements,
            source_periods=station_periods,
            availability_policy=availability_policy,
            observations=_hindcast_observations(
                all_observations,
                station_periods,
                provisional_inputs,
                station_id,
                model_id,
                model.data_requirements,
            ),
            forcing=all_forcing,
            start=full_start,
            end=full_end,
            static=static_df,
            observed_availability=observed_availability,
            discharge_gap_fill=rating_binding is not None
            and rating_binding.dated_selection,
            discharge_source_priority=tuple(
                source.source for source in rating_binding.accepted_source_periods
            )
            if rating_binding is not None
            else (),
        )
        if declared is not None
        else None
    )
    results: list[HindcastStepResult] = []
    for issue_time in _issue_times(period_start, period_end, time_step):
        try:
            inputs = (
                prepared.for_issue(issue_time, forecast_horizon_steps)
                if prepared is not None
                else _assemble_hindcast_inputs(
                    station_id=station_id,
                    issue_time=issue_time,
                    lookback_steps=lookback_steps,
                    time_step=time_step,
                    forecast_horizon_steps=forecast_horizon_steps,
                    required_features=required_features,
                    all_forcing=all_forcing,
                    all_observations=all_observations,
                    weather_sources=weather_sources,
                    static_attributes=static_df,
                    parameter=parameter,
                    declared_lookback_steps=model.data_requirements.lookback_steps,
                    aggregation_methods=resolved_aggregation_methods(
                        model.data_requirements
                    ),
                )
            )
            if inputs is None:
                results.append(
                    HindcastStepResult(
                        issue_time=issue_time,
                        success=False,
                        error="insufficient data",
                    )
                )
                continue

            evidence = None
            if provisional_inputs is not None:
                inputs, evidence = apply_provisional_inputs(
                    inputs, model_id, model.data_requirements, provisional_inputs
                )
            ensembles, _ = model.predict(
                artifact=artifact,
                inputs=inputs,
                rng=rng,
                prior_state=None,
            )
            for param_name, ensemble in ensembles.items():
                if ensemble.parameter != param_name:
                    raise ValueError(
                        f"Dict key '{param_name}' != ensemble.parameter "
                        f"'{ensemble.parameter}'"
                    )
                _validate_declared_output(
                    ensemble,
                    station_id=station_id,
                    issue_time=issue_time,
                    requirements=model.data_requirements,
                    forecast_horizon_steps=forecast_horizon_steps,
                )
                hindcast = HindcastForecast(
                    id=HindcastForecastId(uuid4()),
                    station_id=station_id,
                    model_id=model_id,
                    model_artifact_id=artifact_id,
                    source_periods=station_periods if declared is not None else (),
                    input_availability_policy=availability_policy
                    if declared is not None
                    else None,
                    hindcast_step=issue_time,
                    forcing_type=ForcingType.REANALYSIS,
                    representation=ensemble.representation,
                    hindcast_run_id=hindcast_run_id,
                    ensemble=ensemble,
                    created_at=clock(),
                    input_purpose=EvaluationInputPurpose.PROVISIONAL
                    if evidence is not None
                    else EvaluationInputPurpose.ORDINARY,
                    provisional_evidence=evidence,
                )
                hindcast_store.store_hindcast(hindcast)
            results.append(HindcastStepResult(issue_time=issue_time, success=True))

        except Exception as exc:
            if is_connection_fatal(exc):
                log.error(
                    "hindcast.connection_failed",
                    station_id=str(station_id),
                    issue_time=str(issue_time),
                    error_type=type(exc).__qualname__,
                    successful_steps=sum(1 for r in results if r.success),
                    remaining_steps=len(
                        _issue_times(
                            ensure_utc(issue_time + time_step), period_end, time_step
                        )
                    ),
                    exc_info=True,
                )
                raise StoreError(f"Connection-fatal: {type(exc).__qualname__}") from exc
            # Guard against DSN leakage
            if isinstance(
                exc, (OperationalError, InterfaceError, InternalError, psycopg.Error)
            ):
                error_fields: dict[str, str] = {"error_type": type(exc).__qualname__}
            else:
                error_fields = {"error": str(exc)}
            log.warning(
                "hindcast.step_failed",
                station_id=str(station_id),
                issue_time=str(issue_time),
                **error_fields,
            )
            results.append(
                HindcastStepResult(
                    issue_time=issue_time,
                    success=False,
                    error=type(exc).__qualname__
                    if isinstance(
                        exc,
                        (
                            OperationalError,
                            InterfaceError,
                            InternalError,
                            psycopg.Error,
                        ),
                    )
                    else str(exc),
                )
            )

    return results


def run_group_hindcast(
    model: GroupForecastModel,
    artifact: ModelArtifact,
    group: StationGroup,
    model_id: ModelId,
    artifact_id: ArtifactId,
    period_start: UtcDatetime,
    period_end: UtcDatetime,
    time_step: timedelta,
    forcing_source: WeatherReanalysisSource,
    obs_store: ObservationStore,
    hindcast_store: HindcastStore,
    station_store: StationStore,
    basin_store: BasinStore,
    clock: Callable[[], UtcDatetime],
    rng: random.Random,
    hindcast_run_id: UUID,
    forecast_horizon_steps: int | None = None,
    lookback_steps: int | None = None,
    issue_batch_size: int = DEFAULT_HINDCAST_ISSUE_BATCH_SIZE,
    source_periods: tuple[HistoricalSourcePeriod, ...] = (),
    availability_policy: HistoricalAvailabilityPolicy = (
        HistoricalAvailabilityPolicy.RECORDED_ONLY
    ),
    observed_availability: Mapping[ObservationId, UtcDatetime] | None = None,
    provisional_inputs: ProvisionalHindcastInputs | None = None,
) -> dict[StationId, list[HindcastStepResult]]:
    if lookback_steps is None:
        lookback_steps = model.data_requirements.lookback_steps
    declared = model.data_requirements.time_grid
    if (
        provisional_inputs is not None
        and provisional_inputs.reconstruction_time > clock()
    ):
        raise ConfigurationError("rating reconstruction time is in the future")
    if provisional_inputs is not None:
        if declared is None or model.data_requirements.target_parameters != frozenset(
            {"discharge"}
        ):
            raise ConfigurationError(
                "provisional hindcast requires declared discharge grid"
            )
        if provisional_inputs.source_availability is not availability_policy:
            raise ConfigurationError(
                "provisional source availability differs from run policy"
            )
        if (
            provisional_inputs.knowledge is EvaluationKnowledge.REVISED_RATING
            and provisional_inputs.reconstruction_time < period_end
        ):
            raise ConfigurationError(
                "rating reconstruction must cover the whole hindcast run"
            )
    if declared is None and (
        source_periods
        or observed_availability
        or availability_policy is not HistoricalAvailabilityPolicy.RECORDED_ONLY
    ):
        raise ConfigurationError(
            "legacy hindcasts do not accept declared input contracts"
        )
    if (
        declared is not None
        and lookback_steps != model.data_requirements.lookback_steps
    ):
        raise ConfigurationError(
            "declared hindcasts require the model's declared lookback"
        )
    if declared is not None and not source_periods:
        raise ConfigurationError(
            "declared-grid hindcasts require period-aware observation qualification"
        )
    size = resolve_hindcast_issue_batch_size(model, issue_batch_size)
    station_configs = {
        sid: station_store.fetch_station(sid) for sid in group.station_ids
    }
    weather_sources_map = {
        sid: station_store.fetch_reanalysis_bindings(sid) for sid in group.station_ids
    }
    static_map: dict[StationId, pl.DataFrame | None] = {
        sid: _load_static_attributes(
            basin_store,
            cfg,
            model.data_requirements.static_features,
            declared_static_naming(model),
        )
        for sid, cfg in station_configs.items()
        if cfg is not None
    }
    parameter_map: dict[StationId, str] = {
        sid: (
            next(iter(cfg.forecast_targets), "discharge")
            if cfg.forecast_targets
            else "discharge"
        )
        for sid, cfg in station_configs.items()
        if cfg is not None
    }
    # Fetch BOTH past- and future-known forcing from reanalysis (see run_station
    # _hindcast): future-dynamic forcing is teacher-forced in hindcast.
    required_features = sorted(
        model.data_requirements.past_dynamic_features
        | model.data_requirements.future_dynamic_features
    )

    if forecast_horizon_steps is None:
        forecast_horizon_steps = model.data_requirements.forecast_horizon_steps
    log.debug(
        "hindcast.horizon_resolved",
        forecast_horizon_steps=forecast_horizon_steps,
        model_id=str(model_id),
        group_id=str(group.id),
    )

    # Plan 228 D4: see `run_station_hindcast` — aligned to complete buckets.
    full_start, _ = aligned_lookback_bounds(period_start, lookback_steps, time_step)
    full_end = ensure_utc(period_end + (forecast_horizon_steps + 1) * time_step)
    if declared is not None:
        if (
            time_step != declared.grid.step
            or lookback_steps < model.data_requirements.lookback_steps
        ):
            raise ConfigurationError(
                "hindcast cadence/lookback does not satisfy model declaration"
            )
        full_start, _ = declared.grid.lookback_bounds(period_start, lookback_steps)
        full_end = ensure_utc(
            declared.grid.floor(period_end) + forecast_horizon_steps * time_step
        )
    read_start, read_end = source_fetch_bounds(full_start, full_end, source_periods)

    fetchable_sids = [
        sid for sid in group.station_ids if station_configs[sid] is not None
    ]

    # Single batch call for forcing across all stations.
    all_weather_sources = [
        ws for sid in fetchable_sids for ws in weather_sources_map[sid]
    ]
    if required_features:
        all_forcing_flat = forcing_source.fetch_reanalysis(
            station_configs=all_weather_sources,
            start=read_start,
            end=read_end,
            parameters=required_features,
        )
    else:
        all_forcing_flat = []
    # Index by station_id for per-step lookup.
    all_forcing_map: dict[StationId, list[RawHistoricalForcing]] = {
        sid: [] for sid in fetchable_sids
    }
    for r in all_forcing_flat:
        if r.station_id in all_forcing_map:
            all_forcing_map[r.station_id].append(r)

    # Per-station calls for observations (different parameters per station).
    all_obs_map: dict[StationId, list[Observation]] = {}
    for sid in fetchable_sids:
        all_obs_map[sid] = obs_store.fetch_observations(
            station_id=sid,
            parameter=parameter_map.get(sid, "discharge"),
            start=read_start,
            end=read_end if declared is not None else period_end,
            qc_status=QcStatus.QC_PASSED,
        )

    prepared_map: dict[StationId, PreparedHindcastInputs] = {}
    preparation_errors: dict[StationId, str] = {}
    if declared is not None:
        for sid in fetchable_sids:
            try:
                rating_binding = (
                    provisional_inputs.native.binding(sid, model_id)
                    if provisional_inputs is not None
                    else None
                )
                prepared_map[sid] = prepare_hindcast_inputs(
                    station_id=sid,
                    requirements=model.data_requirements,
                    source_periods=tuple(
                        item for item in source_periods if item.station_id == sid
                    ),
                    availability_policy=availability_policy,
                    observations=_hindcast_observations(
                        all_obs_map[sid],
                        source_periods,
                        provisional_inputs,
                        sid,
                        model_id,
                        model.data_requirements,
                    ),
                    forcing=all_forcing_map[sid],
                    start=full_start,
                    end=full_end,
                    static=static_map.get(sid),
                    observed_availability=observed_availability,
                    discharge_gap_fill=rating_binding is not None
                    and rating_binding.dated_selection,
                    discharge_source_priority=tuple(
                        source.source
                        for source in rating_binding.accepted_source_periods
                    )
                    if rating_binding is not None
                    else (),
                )
            except (ConfigurationError, ValueError, pl.exceptions.PolarsError) as exc:
                preparation_errors[sid] = str(exc)
                log.warning(
                    "hindcast.input_preparation_failed",
                    station_id=str(sid),
                    error=str(exc),
                )
    per_station: dict[StationId, list[HindcastStepResult]] = {
        sid: [] for sid in group.station_ids
    }

    provisional_evidence: dict[
        tuple[StationId, UtcDatetime], ProvisionalHindcastEvidence
    ] = {}

    def prepared_groups() -> Iterator[GroupModelInputs]:
        for issue_time in _issue_times(period_start, period_end, time_step):
            inputs_batch: dict[StationId, StationModelInputs] = {}
            skipped: dict[StationId, str] = {}

            for sid in group.station_ids:
                cfg = station_configs[sid]
                if cfg is None:
                    skipped[sid] = f"station {sid} not found"
                    continue
                if sid in preparation_errors:
                    skipped[sid] = preparation_errors[sid]
                    continue
                try:
                    inputs = (
                        prepared_map[sid].for_issue(issue_time, forecast_horizon_steps)
                        if declared is not None
                        else _assemble_hindcast_inputs(
                            station_id=sid,
                            issue_time=issue_time,
                            lookback_steps=lookback_steps,
                            time_step=time_step,
                            forecast_horizon_steps=forecast_horizon_steps,
                            required_features=required_features,
                            all_forcing=all_forcing_map.get(sid, []),
                            all_observations=all_obs_map.get(sid, []),
                            weather_sources=weather_sources_map[sid],
                            static_attributes=static_map.get(sid),
                            parameter=parameter_map.get(sid, "discharge"),
                            declared_lookback_steps=model.data_requirements.lookback_steps,
                            aggregation_methods=resolved_aggregation_methods(
                                model.data_requirements
                            ),
                        )
                    )
                    if inputs is None:
                        skipped[sid] = "insufficient data"
                    else:
                        if provisional_inputs is not None:
                            inputs, evidence = apply_provisional_inputs(
                                inputs,
                                model_id,
                                model.data_requirements,
                                provisional_inputs,
                            )
                            if evidence is not None:
                                provisional_evidence[sid, issue_time] = evidence
                        inputs_batch[sid] = inputs
                except Exception as exc:
                    if is_connection_fatal(exc):
                        log.error(
                            "hindcast.connection_failed",
                            station_id=str(sid),
                            issue_time=str(issue_time),
                            error_type=type(exc).__qualname__,
                            exc_info=True,
                        )
                        raise StoreError(
                            f"Connection-fatal: {type(exc).__qualname__}"
                        ) from exc
                    if isinstance(
                        exc,
                        (
                            OperationalError,
                            InterfaceError,
                            InternalError,
                            psycopg.Error,
                        ),
                    ):
                        error_fields_: dict[str, str] = {
                            "error_type": type(exc).__qualname__
                        }
                        skipped[sid] = type(exc).__qualname__
                    else:
                        error_fields_ = {"error": str(exc)}
                        skipped[sid] = str(exc)
                    log.warning(
                        "hindcast.step_failed",
                        station_id=str(sid),
                        issue_time=str(issue_time),
                        **error_fields_,
                    )

            for sid, reason in skipped.items():
                per_station[sid].append(
                    HindcastStepResult(
                        issue_time=issue_time, success=False, error=reason
                    )
                )

            if not inputs_batch:
                continue

            t0 = time.perf_counter()
            group_inputs = _stack_hindcast_inputs(group.id, inputs_batch)
            t1 = time.perf_counter()
            log.info(
                "group_inputs.stacking_completed",
                group_id=str(group.id),
                station_count=len(inputs_batch),
                issue_time=str(issue_time),
                duration_ms=round((t1 - t0) * 1000, 1),
            )

            yield group_inputs

    log.info(
        "hindcast.issue_batching",
        hindcast_run_id=str(hindcast_run_id),
        issue_batch_size=size,
    )
    for chunk in batched(prepared_groups(), size):
        try:
            if size > 1 and isinstance(model, BatchGroupHindcastModel):
                by_issue = model.hindcast_batch(artifact, chunk, rng)
            else:
                by_issue = {
                    chunk[0].issue_time: model.predict_batch(artifact, chunk[0], rng)
                }
            if set(by_issue) - {item.issue_time for item in chunk}:
                raise ValueError("hindcast returned unrequested issue dates")
        except Exception as exc:
            if is_connection_fatal(exc):
                raise StoreError(f"Connection-fatal: {type(exc).__qualname__}") from exc
            error = (
                type(exc).__qualname__
                if isinstance(
                    exc,
                    (OperationalError, InterfaceError, InternalError, psycopg.Error),
                )
                else str(exc)
            )
            log.warning(
                "hindcast.batch_predict_failed", error=error, issue_count=len(chunk)
            )
            for item in chunk:
                for sid in item.station_ids:
                    provisional_evidence.pop((sid, item.issue_time), None)
                    per_station[sid].append(
                        HindcastStepResult(
                            issue_time=item.issue_time, success=False, error=error
                        )
                    )
            continue
        for item in chunk:
            issue_time = item.issue_time
            issue_evidence = {
                sid: provisional_evidence.pop((sid, issue_time), None)
                for sid in item.station_ids
            }
            batch_results = by_issue.get(issue_time, {})
            if set(batch_results) - set(item.station_ids):
                raise ValueError("hindcast returned unrequested stations")
            missing_ids = set(item.station_ids) - set(batch_results)
            gate_reasons = (
                {
                    problem.station_id: problem.reason.value
                    for problem in model.assess_group_inputs(item)
                }
                if missing_ids and isinstance(model, GroupInputGate)
                else {}
            )
            for sid in missing_ids:
                per_station[sid].append(
                    HindcastStepResult(
                        issue_time=issue_time,
                        success=False,
                        error=gate_reasons.get(
                            sid,
                            "no usable model output; see hindcast_member_failed log",
                        ),
                    )
                )
            for sid, (ensembles, _) in batch_results.items():
                param_name: str | None = None
                try:
                    for param_name, ensemble in ensembles.items():
                        if ensemble.parameter != param_name:
                            raise ValueError(
                                f"Dict key '{param_name}' != ensemble.parameter "
                                f"'{ensemble.parameter}'"
                            )
                        _validate_declared_output(
                            ensemble,
                            station_id=sid,
                            issue_time=issue_time,
                            requirements=model.data_requirements,
                            forecast_horizon_steps=forecast_horizon_steps,
                        )
                        hindcast = HindcastForecast(
                            id=HindcastForecastId(uuid4()),
                            station_id=sid,
                            model_id=model_id,
                            model_artifact_id=artifact_id,
                            source_periods=prepared_map[sid].source_periods
                            if declared is not None
                            else (),
                            input_availability_policy=availability_policy
                            if declared is not None
                            else None,
                            hindcast_step=issue_time,
                            forcing_type=ForcingType.REANALYSIS,
                            representation=ensemble.representation,
                            hindcast_run_id=hindcast_run_id,
                            ensemble=ensemble,
                            created_at=clock(),
                            input_purpose=EvaluationInputPurpose.PROVISIONAL
                            if issue_evidence.get(sid) is not None
                            else EvaluationInputPurpose.ORDINARY,
                            provisional_evidence=issue_evidence.get(sid),
                        )
                        hindcast_store.store_hindcast(hindcast)
                    per_station[sid].append(
                        HindcastStepResult(issue_time=issue_time, success=True)
                    )
                except Exception as exc:
                    if is_connection_fatal(exc):
                        log.error(
                            "hindcast.connection_failed",
                            station_id=str(sid),
                            issue_time=str(issue_time),
                            parameter=param_name or "<unknown>",
                            error_type=type(exc).__qualname__,
                            exc_info=True,
                        )
                        raise StoreError(
                            f"Connection-fatal: {type(exc).__qualname__}"
                        ) from exc
                    if isinstance(
                        exc,
                        (
                            OperationalError,
                            InterfaceError,
                            InternalError,
                            psycopg.Error,
                        ),
                    ):
                        log.error(
                            "hindcast.store_failed",
                            station_id=str(sid),
                            issue_time=str(issue_time),
                            parameter=param_name or "<unknown>",
                            error_type=type(exc).__qualname__,
                            exc_info=True,
                        )
                        per_station[sid].append(
                            HindcastStepResult(
                                issue_time=issue_time,
                                success=False,
                                error=type(exc).__qualname__,
                            )
                        )
                    else:
                        log.error(
                            "hindcast.store_failed",
                            station_id=str(sid),
                            issue_time=str(issue_time),
                            parameter=param_name or "<unknown>",
                            exc_info=True,
                        )
                        per_station[sid].append(
                            HindcastStepResult(
                                issue_time=issue_time,
                                success=False,
                                error=str(exc),
                            )
                        )

    return per_station
