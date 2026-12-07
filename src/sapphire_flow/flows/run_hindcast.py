from __future__ import annotations

import hashlib
import os
import random
from datetime import timedelta
from typing import TYPE_CHECKING, cast
from uuid import UUID, uuid4

from prefect import flow, task
from prefect.cache_policies import NO_CACHE
from pydantic import StrictInt  # noqa: TC002

from sapphire_flow.services.hindcast import (
    DEFAULT_HINDCAST_ISSUE_BATCH_SIZE,
    run_group_hindcast,
    run_station_hindcast,
)
from sapphire_flow.services.horizon_semantics import resolve_required_steps
from sapphire_flow.services.provisional_hindcast import ProvisionalHindcastInputs
from sapphire_flow.store.hindcast_period_codec import parse_source_periods
from sapphire_flow.types.datetime import UtcDatetime  # noqa: TC001
from sapphire_flow.types.hindcast_inputs import (
    HistoricalAvailabilityPolicy,
    HistoricalSourcePeriod,
)
from sapphire_flow.types.ids import (  # noqa: TC001
    ArtifactId,
    ModelId,
    StationGroupId,
    StationId,
)
from sapphire_flow.types.skill_evaluation import (
    EvaluationInputPurpose,
    EvaluationKnowledge,
)
from sapphire_flow.types.training import HindcastStepResult  # noqa: TC001

if TYPE_CHECKING:
    from collections.abc import Callable  # noqa: TC003

    from sapphire_flow.config.deployment import DeploymentConfig
    from sapphire_flow.protocols.forecast_model import ForecastModel
    from sapphire_flow.protocols.stores import StationStore


@task(
    name="run-station-hindcast-task",
    task_run_name="hindcast-station-{model_id}-{station_id}",
    cache_policy=NO_CACHE,
)
def _run_station_hindcast_task(
    model: object,
    artifact: object,
    station_id: StationId,
    model_id: ModelId,
    artifact_id: ArtifactId,
    period_start: UtcDatetime,
    period_end: UtcDatetime,
    time_step: timedelta,
    forcing_source: object,
    obs_store: object,
    hindcast_store: object,
    station_store: object,
    basin_store: object,
    clock: Callable[[], UtcDatetime],
    rng: random.Random,
    hindcast_run_id: UUID,
    source_periods: tuple[HistoricalSourcePeriod, ...] = (),
    provisional_inputs: ProvisionalHindcastInputs | None = None,
    availability_policy: HistoricalAvailabilityPolicy = (
        HistoricalAvailabilityPolicy.RECORDED_ONLY
    ),
    forecast_horizon_steps: int | None = None,
) -> list[HindcastStepResult]:
    return run_station_hindcast(
        model=model,
        artifact=artifact,
        station_id=station_id,
        model_id=model_id,
        artifact_id=artifact_id,
        period_start=period_start,
        period_end=period_end,
        time_step=time_step,
        forcing_source=forcing_source,
        obs_store=obs_store,
        hindcast_store=hindcast_store,
        station_store=station_store,
        basin_store=basin_store,
        clock=clock,
        rng=rng,
        hindcast_run_id=hindcast_run_id,
        forecast_horizon_steps=forecast_horizon_steps,
        source_periods=source_periods,
        availability_policy=availability_policy,
        provisional_inputs=provisional_inputs,
    )


@task(
    name="run-group-hindcast-task",
    task_run_name="hindcast-group-{model_id}-{group.id}",
    cache_policy=NO_CACHE,
)
def _run_group_hindcast_task(
    model: object,
    artifact: object,
    group: object,
    model_id: ModelId,
    artifact_id: ArtifactId,
    period_start: UtcDatetime,
    period_end: UtcDatetime,
    time_step: timedelta,
    forcing_source: object,
    obs_store: object,
    hindcast_store: object,
    station_store: object,
    basin_store: object,
    clock: Callable[[], UtcDatetime],
    rng: random.Random,
    hindcast_run_id: UUID,
    issue_batch_size: int = DEFAULT_HINDCAST_ISSUE_BATCH_SIZE,
    source_periods: tuple[HistoricalSourcePeriod, ...] = (),
    provisional_inputs: ProvisionalHindcastInputs | None = None,
    availability_policy: HistoricalAvailabilityPolicy = (
        HistoricalAvailabilityPolicy.RECORDED_ONLY
    ),
    forecast_horizon_steps: int | None = None,
) -> dict[StationId, list[HindcastStepResult]]:
    return run_group_hindcast(
        model=model,
        artifact=artifact,
        group=group,
        model_id=model_id,
        artifact_id=artifact_id,
        period_start=period_start,
        period_end=period_end,
        time_step=time_step,
        forcing_source=forcing_source,
        obs_store=obs_store,
        hindcast_store=hindcast_store,
        station_store=station_store,
        basin_store=basin_store,
        clock=clock,
        rng=rng,
        hindcast_run_id=hindcast_run_id,
        forecast_horizon_steps=forecast_horizon_steps,
        issue_batch_size=issue_batch_size,
        source_periods=source_periods,
        availability_policy=availability_policy,
        provisional_inputs=provisional_inputs,
    )


def _resolve_hindcast_run_name() -> str:
    from prefect import runtime

    params = runtime.flow_run.parameters or {}
    model_id = params.get("model_id")
    period_start = params.get("period_start") or runtime.flow_run.scheduled_start_time
    period_end = params.get("period_end")
    name = f"hindcast-{model_id}-{period_start:%Y%m%d}"
    if period_end is not None:
        name = f"{name}-{period_end:%Y%m%d}"
    return name


@flow(
    name="run-hindcast",
    log_prints=False,
    flow_run_name=_resolve_hindcast_run_name,
)
def run_hindcast_flow(
    model_id: ModelId,
    artifact_id: ArtifactId,
    station_id: StationId | None = None,
    group_id: StationGroupId | None = None,
    period_start: UtcDatetime | None = None,
    period_end: UtcDatetime | None = None,
    time_step: timedelta = timedelta(days=1),
    model: object = None,
    artifact: object = None,
    forcing_source: object = None,
    obs_store: object = None,
    hindcast_store: object = None,
    station_store: object = None,
    group_store: object = None,
    basin_store: object = None,
    clock: object = None,
    rng: object = None,
    hindcast_run_id: UUID | None = None,
    config: object = None,
    issue_batch_size: int = DEFAULT_HINDCAST_ISSUE_BATCH_SIZE,
    source_periods: list[dict[str, object]] | None = None,
    input_purpose: EvaluationInputPurpose = EvaluationInputPurpose.ORDINARY,
    rating_knowledge: EvaluationKnowledge | None = None,
    rating_reconstruction_time: UtcDatetime | None = None,
    rating_inputs: object = None,
    availability_policy: HistoricalAvailabilityPolicy = (
        HistoricalAvailabilityPolicy.RECORDED_ONLY
    ),
    forecast_horizon_steps: StrictInt | None = None,
) -> list[HindcastStepResult] | dict[StationId, list[HindcastStepResult]]:
    from datetime import UTC, datetime

    from sapphire_flow.types.datetime import ensure_utc

    parsed_source_periods = parse_source_periods(source_periods)

    if clock is None:
        clock = lambda: ensure_utc(datetime.now(UTC))  # noqa: E731
    if rng is None:
        rng = random.Random()
    if hindcast_run_id is None:
        hindcast_run_id = uuid4()

    if period_start is None:
        period_start = ensure_utc(datetime(2020, 1, 1, tzinfo=UTC))
    if period_end is None:
        period_end = clock()

    if station_id is None and group_id is None:
        raise ValueError("Either station_id or group_id must be provided")

    # --- Production setup ---
    _conn: object = None
    if station_store is None:
        database_url = os.environ["DATABASE_URL"]

        from sapphire_flow.flows._db import setup_production_stores

        _conn, stores = setup_production_stores(database_url)
        station_store = stores["station_store"]
        group_store = stores["group_store"]
        obs_store = stores["obs_store"]
        hindcast_store = stores["hindcast_store"]
        basin_store = stores["basin_store"]
        if (
            input_purpose is EvaluationInputPurpose.PROVISIONAL
            and rating_inputs is None
        ):
            rating_inputs = stores["rating_derived_store"]
        artifact_store = stores["artifact_store"]
        forcing_store = stores["forcing_store"]
    else:
        artifact_store = None  # not available when stores are caller-provided
        forcing_store = None

    if forcing_source is None and forcing_store is not None:
        from sapphire_flow.adapters.hybrid_reanalysis_factories import (
            select_reanalysis_source,
        )

        # Plan 115b4 §5D: mode is a deployment decision made in exactly one
        # place — DeploymentConfig.reanalysis_source (default "hybrid").
        # Absent config still resolves through DeploymentConfig's own
        # built-in default, not a hard-coded "single" bypass.
        if config is None:
            config_path = os.environ.get("SAPPHIRE_CONFIG")
            if config_path is not None:
                from sapphire_flow.config.deployment import load_config

                config = load_config(config_path)
            else:
                from sapphire_flow.config.deployment import DeploymentConfig

                config = DeploymentConfig(max_retention_days=600)
        resolved_config = cast("DeploymentConfig", config)
        forcing_source = select_reanalysis_source(
            forcing_store=forcing_store, mode=resolved_config.reanalysis_source
        )

    if model is None:
        from sapphire_flow.services.model_registry import discover_models

        all_models = discover_models(
            include_evaluation_models=True,
            config=cast("DeploymentConfig | None", config),
        )
        model = all_models.get(model_id)
        if model is None:
            raise ValueError(
                f"Model {model_id} not found in registry. "
                f"Available: {list(all_models.keys())}"
            )

    from sapphire_flow.services.model_registry import with_group_station_code_resolvers

    model = with_group_station_code_resolvers(
        {model_id: cast("ForecastModel", model)},
        cast("StationStore", station_store),
    )[model_id]

    if forecast_horizon_steps is not None:
        ceiling = model.data_requirements.forecast_horizon_steps
        floor = resolve_required_steps(model, model_id, ceiling).steps
        if (
            type(forecast_horizon_steps) is not int
            or not floor <= forecast_horizon_steps <= ceiling
        ):
            raise ValueError(
                f"forecast_horizon_steps for {model_id} must be an integer "
                f"from {floor} to {ceiling}"
            )

    if artifact is None:
        if artifact_store is None:
            raise ValueError(
                "Cannot resolve artifact: artifact_store is only available "
                "when stores self-resolve from DATABASE_URL. Either pass "
                "artifact explicitly or omit station_store to trigger "
                "full self-resolution."
            )
        result = artifact_store.fetch_artifact(artifact_id)
        if result is None:
            raise ValueError(f"Artifact {artifact_id} not found in store")
        _, artifact_bytes = result

        # SHA-256 integrity verification
        record = artifact_store.fetch_artifact_record(artifact_id)
        if record is not None:
            computed_hash = hashlib.sha256(artifact_bytes).hexdigest()
            if computed_hash != record.sha256_hash:
                raise ValueError(
                    f"SHA-256 mismatch for artifact {artifact_id}: "
                    f"computed={computed_hash[:8]}... "
                    f"stored={record.sha256_hash[:8]}..."
                )

        from sapphire_flow.services.artifact_config import (
            require_matching_artifact_config,
        )

        require_matching_artifact_config(model, model_id, artifact_store, artifact_id)
        artifact = model.deserialize_artifact(artifact_bytes)

    _required = {
        "station_store": station_store,
        "obs_store": obs_store,
        "hindcast_store": hindcast_store,
        "basin_store": basin_store,
        "forcing_source": forcing_source,
    }
    if group_id is not None:
        _required["group_store"] = group_store
    _missing = [k for k, v in _required.items() if v is None]
    if _missing:
        raise ValueError(
            f"Required dependencies are None: {_missing}. "
            "Either pass all stores explicitly or omit station_store to "
            "trigger full self-resolution from DATABASE_URL."
        )

    provisional_inputs = None
    if input_purpose is EvaluationInputPurpose.PROVISIONAL:
        from sapphire_flow.flows._native_rating import native_rating_inputs

        if rating_knowledge is None or rating_reconstruction_time is None:
            raise ValueError(
                "provisional hindcast requires explicit knowledge "
                "and reconstruction time"
            )
        if config is None:
            from sapphire_flow.config.deployment import load_config

            config = load_config(os.environ["SAPPHIRE_CONFIG"])
        provisional_inputs = ProvisionalHindcastInputs(
            native=native_rating_inputs(config, rating_inputs),
            knowledge=rating_knowledge,
            source_availability=availability_policy,
            reconstruction_time=rating_reconstruction_time,
        )
    elif rating_knowledge is not None or rating_reconstruction_time is not None:
        raise ValueError("rating knowledge options require provisional input purpose")

    if station_id is not None:
        return _run_station_hindcast_task(
            model=model,
            artifact=artifact,
            station_id=station_id,
            model_id=model_id,
            artifact_id=artifact_id,
            period_start=period_start,
            period_end=period_end,
            time_step=time_step,
            forcing_source=forcing_source,
            obs_store=obs_store,
            hindcast_store=hindcast_store,
            station_store=station_store,
            basin_store=basin_store,
            clock=clock,
            rng=rng,
            hindcast_run_id=hindcast_run_id,
            forecast_horizon_steps=forecast_horizon_steps,
            source_periods=parsed_source_periods,
            availability_policy=availability_policy,
            provisional_inputs=provisional_inputs,
        )
    elif group_id is not None:
        group = group_store.fetch_group(group_id) if group_store else None
        if group is None:
            raise ValueError(f"Group {group_id} not found")
        return _run_group_hindcast_task(
            model=model,
            artifact=artifact,
            group=group,
            model_id=model_id,
            artifact_id=artifact_id,
            period_start=period_start,
            period_end=period_end,
            time_step=time_step,
            forcing_source=forcing_source,
            obs_store=obs_store,
            hindcast_store=hindcast_store,
            station_store=station_store,
            basin_store=basin_store,
            clock=clock,
            rng=rng,
            hindcast_run_id=hindcast_run_id,
            forecast_horizon_steps=forecast_horizon_steps,
            issue_batch_size=issue_batch_size,
            source_periods=parsed_source_periods,
            availability_policy=availability_policy,
            provisional_inputs=provisional_inputs,
        )
