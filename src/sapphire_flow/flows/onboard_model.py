from __future__ import annotations

import hashlib
import os
import random
from datetime import timedelta
from typing import TYPE_CHECKING, cast
from uuid import uuid4

import structlog
from prefect import flow, task
from prefect.cache_policies import NO_CACHE
from prefect.concurrency.sync import concurrency
from prefect.utilities.annotations import unmapped

from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.flows.compute_skills import compute_skills_task
from sapphire_flow.flows.run_hindcast import run_hindcast_flow
from sapphire_flow.protocols.forecast_model import (
    GroupForecastModel,
    StationForecastModel,
)
from sapphire_flow.services.caravan_statics import (
    resolve_available_static_keys_for_stations,
)
from sapphire_flow.services.dataset_provenance import write_training_sidecar
from sapphire_flow.services.model_onboarding import (
    assert_model_conforms,
    assert_operational_floors,
    create_group_assignment,
    create_station_assignment,
    determine_onboarding_scope,
    evaluate_skill_gate,
    smoke_test_model,
    validate_compatibility_for_unit,
)
from sapphire_flow.services.model_registry import (
    build_registry_entry,
    build_station_code_resolver,
    register_models,
)
from sapphire_flow.services.training import (
    promote_artifact,
    train_group_model,
    train_station_model,
)
from sapphire_flow.services.training_data import (
    assemble_group_training_data,
    assemble_station_training_data,
)
from sapphire_flow.types.enums import (
    AuditEventType,
    ModelArtifactStatus,
    OnboardingOutcome,
)
from sapphire_flow.types.ids import ModelId, StationGroupId, StationId
from sapphire_flow.types.model_onboarding import (
    CompatibilityReport,
    ModelOnboardingResult,
    OnboardingUnitResult,
    SkillGateResult,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from sapphire_flow.protocols.stores import (
        AuditLogStore,
        HistoricalForcingStore,
        ModelArtifactStore,
        StationGroupStore,
        StationStore,
    )
    from sapphire_flow.store.audited_writer import AuditedWriter
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import ArtifactId
    from sapphire_flow.types.model import (
        GroupTrainingData,
        ModelRegistryEntry,
        StationTrainingData,
    )
    from sapphire_flow.types.training import TrainingUnit
    from sapphire_flow.types.write_principal import WritePrincipal

log = structlog.get_logger(__name__)


def _unit_shard(unit: TrainingUnit) -> str:
    return str(unit.station_id) if unit.station_id is not None else str(unit.group_id)


@task(
    name="determine-onboarding-scope",
    task_run_name="determine-onboarding-scope-{model_id}",
    cache_policy=NO_CACHE,
)
def _determine_onboarding_scope_task(
    model_id: ModelId,
    model: object,
    station_ids: frozenset[StationId] | None,
    group_ids: frozenset[StationGroupId] | None,
    station_store: object,
    group_store: object,
    training_period_start: object,
    training_period_end: object,
    time_step: timedelta,
) -> tuple[TrainingUnit, ...]:
    return determine_onboarding_scope(
        model_id=model_id,
        model=model,  # type: ignore[arg-type]
        station_ids=station_ids,
        group_ids=group_ids,
        station_store=station_store,  # type: ignore[arg-type]
        group_store=group_store,  # type: ignore[arg-type]
        training_period_start=training_period_start,  # type: ignore[arg-type]
        training_period_end=training_period_end,  # type: ignore[arg-type]
        time_step=time_step,
    )


@task(
    name="register-model-class",
    task_run_name="register-model-class-{model_id}",
    cache_policy=NO_CACHE,
)
def _register_model_class_task(
    model_id: ModelId,
    model: object,
    model_store: object,
    clock: object,
) -> ModelRegistryEntry:
    from sapphire_flow.types.model import ModelRecord

    entry = build_registry_entry(
        model_id=model_id,
        model=model,  # type: ignore[arg-type]
        registered_at=clock(),  # type: ignore[operator]
    )
    record = ModelRecord(
        id=entry.id,
        display_name=entry.display_name,
        display_name_short=entry.display_name_short,
        artifact_scope=entry.artifact_scope,
        description=entry.description,
        created_at=clock(),  # type: ignore[operator]
    )
    model_store.register_model(record)  # type: ignore[union-attr]
    return entry


def _render_validate_compat_name() -> str:
    from prefect import runtime

    params = runtime.task_run.parameters or {}
    model_id = params.get("model_id", "unknown")
    unit = params.get("unit")
    shard = _unit_shard(unit) if unit is not None else "unknown"
    return f"validate-compat-{model_id}-{shard}"


def _render_assemble_onboarding_data_name() -> str:
    from prefect import runtime

    params = runtime.task_run.parameters or {}
    unit = params.get("unit")
    shard = _unit_shard(unit) if unit is not None else "unknown"
    return f"assemble-onboarding-data-{shard}"


def _render_train_onboarding_model_name() -> str:
    from prefect import runtime

    params = runtime.task_run.parameters or {}
    unit = params.get("unit")
    shard = _unit_shard(unit) if unit is not None else "unknown"
    return f"train-onboarding-model-{shard}"


def _render_store_onboarding_artifact_name() -> str:
    from prefect import runtime

    # Same prefect.runtime stub gap as this module's other renderers (and
    # run_forecast_cycle.py:1208) — suppressed locally rather than growing
    # the pyright ratchet baseline for a diagnostic kind already accepted
    # elsewhere in this file.
    params = runtime.task_run.parameters or {}  # pyright: ignore[reportAttributeAccessIssue]
    unit = params.get("unit")
    shard = _unit_shard(unit) if unit is not None else "unknown"
    return f"store-onboarding-artifact-{shard}"


def _render_promote_artifact_name() -> str:
    from prefect import runtime

    params = runtime.task_run.parameters or {}
    unit = params.get("unit")
    artifact_id = params.get("artifact_id", "unknown")
    shard = _unit_shard(unit) if unit is not None else "unknown"
    return f"promote-artifact-{shard}-{artifact_id}"


def _render_create_assignment_name() -> str:
    from prefect import runtime

    params = runtime.task_run.parameters or {}
    model_id = params.get("model_id", "unknown")
    unit = params.get("unit")
    shard = _unit_shard(unit) if unit is not None else "unknown"
    return f"create-assignment-{model_id}-{shard}"


def _render_onboard_model_flow_name() -> str:
    from prefect import runtime

    params = runtime.flow_run.parameters or {}
    model_id = params.get("model_id", "unknown")
    period_start = params.get("period_start")
    if period_start:
        from datetime import datetime

        try:
            dt = datetime.fromisoformat(period_start)
            stamp = dt.strftime("%Y%m%d")
        except ValueError:
            stamp = str(period_start)
    else:
        scheduled = runtime.flow_run.scheduled_start_time
        stamp = scheduled.strftime("%Y%m%d") if scheduled else "unknown"
    return f"onboard-{model_id}-{stamp}"


@task(
    name="validate-compatibility",
    log_prints=False,
    task_run_name=_render_validate_compat_name,
    cache_policy=NO_CACHE,
)
def _validate_compatibility_task(
    model_id: ModelId,
    model: object,
    unit: TrainingUnit,
    station_store: object,
    group_store: object,
    basin_store: object,
    parameter_store: object,
    deployment_config: object,
) -> CompatibilityReport:
    # Plan 155 T2 (G8) + D16, round-2 review MAJOR ("test surface"): this
    # loop used to be duplicated byte-for-byte in
    # `services/model_onboarding.py::onboard_model`'s own Step 1, with no
    # single source of truth to diverge from and no direct test at either
    # boundary. `resolve_available_static_keys_for_stations` is now the
    # ONE implementation both callers share.
    if basin_store is None:
        avail_static_by_station: dict[StationId, frozenset[str]] = {
            sid: frozenset() for sid in unit.station_ids
        }
    else:
        avail_static_by_station = resolve_available_static_keys_for_stations(
            model,
            unit.station_ids,
            station_store=station_store,  # type: ignore[arg-type]
            basin_store=basin_store,  # type: ignore[arg-type]
        )

    canonical_units = {
        parameter.name: parameter.unit
        for parameter in parameter_store.fetch_all()  # type: ignore[union-attr]
    }

    return validate_compatibility_for_unit(
        model_id=model_id,
        model=model,  # type: ignore[arg-type]
        unit=unit,
        station_store=station_store,  # type: ignore[arg-type]
        group_store=group_store,  # type: ignore[arg-type]
        available_past_features=deployment_config.available_past_nwp_parameters,  # type: ignore[union-attr]
        available_future_features=deployment_config.available_nwp_parameters,  # type: ignore[union-attr]
        available_static_by_station=avail_static_by_station,
        requested_time_step=unit.time_step,
        canonical_units=canonical_units,
    )


@task(
    name="smoke-test-model",
    log_prints=False,
    task_run_name="smoke-test-model",
    cache_policy=NO_CACHE,
)
def _smoke_test_model_task(
    model: object,
    deployment_config: object,
    rng: random.Random,
) -> None:
    from sapphire_flow.adapters.forecast_interface import ForecastInterfaceAdapter

    if isinstance(model, ForecastInterfaceAdapter):
        assert_model_conforms(model, rng)
        assert_operational_floors(
            model=model,
            config=deployment_config,  # type: ignore[arg-type]
            rng=rng,
        )
        return

    smoke_test_model(model=model, rng=rng)  # type: ignore[arg-type]


@task(
    name="assemble-onboarding-data",
    log_prints=False,
    task_run_name=_render_assemble_onboarding_data_name,
    cache_policy=NO_CACHE,
)
def _assemble_onboarding_data_task(
    unit: TrainingUnit,
    model: object,
    forcing_source: object,
    obs_store: object,
    basin_store: object,
    station_store: object,
    group_store: object,
    rating_curve_store: object = None,
) -> StationTrainingData | GroupTrainingData | None:
    if unit.station_id is not None:
        return assemble_station_training_data(
            station_id=unit.station_id,
            model=model,  # type: ignore[arg-type]
            period_start=unit.training_period_start,
            period_end=unit.training_period_end,
            time_step=unit.time_step,
            forcing_source=forcing_source,
            obs_store=obs_store,
            basin_store=basin_store,
            station_store=station_store,
            rating_curve_store=rating_curve_store,  # type: ignore[arg-type]
        )
    else:
        group = group_store.fetch_group(unit.group_id)  # type: ignore[union-attr]
        if group is None:
            return None
        return assemble_group_training_data(
            group=group,
            model=model,  # type: ignore[arg-type]
            period_start=unit.training_period_start,
            period_end=unit.training_period_end,
            time_step=unit.time_step,
            forcing_source=forcing_source,
            obs_store=obs_store,
            basin_store=basin_store,
            station_store=station_store,
            rating_curve_store=rating_curve_store,  # type: ignore[arg-type]
        )


@task(
    name="train-onboarding-model",
    log_prints=False,
    task_run_name=_render_train_onboarding_model_name,
    cache_policy=NO_CACHE,
)
def _train_onboarding_model_task(
    unit: TrainingUnit,
    model: object,
    data: object,
    rng: random.Random,
) -> bytes:
    if unit.station_id is not None:
        return train_station_model(
            model=model,  # type: ignore[arg-type]
            data=data,  # type: ignore[arg-type]
            params={},
            rng=rng,
        )
    else:
        return train_group_model(
            model=model,  # type: ignore[arg-type]
            data=data,  # type: ignore[arg-type]
            params={},
            rng=rng,
        )


@task(
    name="store-onboarding-artifact",
    log_prints=False,
    task_run_name=_render_store_onboarding_artifact_name,
    cache_policy=NO_CACHE,
)
def _store_onboarding_artifact_task(
    unit: TrainingUnit,
    artifact_bytes: bytes,
    artifact_store: object,
    clock: object,
    serving_config_sha256: str | None = None,
) -> ArtifactId:
    artifact_id, sha256_hash = artifact_store.store_artifact(  # type: ignore[union-attr]
        model_id=unit.model_id,
        artifact_bytes=artifact_bytes,
        training_period_start=unit.training_period_start,
        training_period_end=unit.training_period_end,
        trained_at=clock(),  # type: ignore[operator]
        station_id=unit.station_id,
        group_id=unit.group_id,
        status=ModelArtifactStatus.TRAINING,
        serving_config_sha256=serving_config_sha256,
    )

    # SHA-256 integrity verification — a system-level integrity failure,
    # deliberately NOT wrapped by the training try/except in the flow body:
    # a store outage or hash mismatch must abort the run loudly, never be
    # downgraded to a per-unit FAILED_TRAINING outcome (Plan 130 Part B scope
    # is the training call only; see train_models.py's parallel split).
    computed_hash = hashlib.sha256(artifact_bytes).hexdigest()
    if computed_hash != sha256_hash:
        raise ValueError(
            f"SHA-256 mismatch for artifact {artifact_id}: "
            f"computed={computed_hash[:8]}... stored={sha256_hash[:8]}..."
        )

    return artifact_id


@task(
    name="record-artifact-lineage",
    log_prints=False,
    cache_policy=NO_CACHE,
)
def _record_onboarding_lineage_task(
    lineage_writer: object,
    artifact_id: object,
    trained_station_ids: object,
) -> None:
    """Plan 120 Task 2D: onboarding stores the artifact in TRAINING status
    and does NOT promote it here (promotion happens later, after the skill
    gate) — so the lineage row is written right after the store returns,
    regardless of whether the artifact is later promoted or rejected. See
    `store/model_artifact_lineage.py` docstring for the NON-ATOMIC /
    LOG-LOUD rationale; `lineage_writer is None` only in non-production
    wiring with no DB to write to."""
    if lineage_writer is None:
        return
    lineage_writer.record(artifact_id, trained_station_ids)  # type: ignore[attr-defined]


@task(
    name="evaluate-skill-gate",
    log_prints=False,
    task_run_name="evaluate-skill-gate-{model_id}-{artifact_id}",
    cache_policy=NO_CACHE,
)
def _evaluate_skill_gate_task(
    model_id: ModelId,
    artifact_id: ArtifactId,
    skill_store: object,
    deployment_config: object,
) -> SkillGateResult:
    return evaluate_skill_gate(
        model_id=model_id,
        model_artifact_id=artifact_id,
        skill_store=skill_store,  # type: ignore[arg-type]
        config=deployment_config,  # type: ignore[arg-type]
    )


@task(
    name="promote-artifact",
    log_prints=False,
    task_run_name=_render_promote_artifact_name,
    cache_policy=NO_CACHE,
)
def _promote_artifact_task(
    unit: TrainingUnit,
    artifact_id: ArtifactId,
    artifact_store: object,
    station_store: object = None,
    group_store: object = None,
    clock: object = None,
    principal: object = None,
    audit_log_store: object = None,
    audited_writer: object = None,
) -> None:

    typed_principal = cast("WritePrincipal | None", principal)
    typed_audit = cast("AuditLogStore | None", audit_log_store)
    now = cast("Callable[[], UtcDatetime]", clock)() if clock is not None else None

    target_tenant_id = None
    if typed_principal is not None and typed_principal.tenant_id is not None:
        from sapphire_flow.services.write_principal import target_tenant_id_for_unit

        target_tenant_id = target_tenant_id_for_unit(
            unit,
            cast("StationStore", station_store),
            cast("StationGroupStore", group_store),
        )

    def _run(store: object, audit: object, *, audit_rejection: bool) -> None:
        promote_artifact(
            artifact_store=cast("ModelArtifactStore", store),
            model_id=unit.model_id,
            new_id=artifact_id,
            station_id=unit.station_id,
            group_id=unit.group_id,
            principal=typed_principal,
            target_tenant_id=target_tenant_id,
            audit_log_store=cast("AuditLogStore | None", audit),
            now=now,
            audit_rejection=audit_rejection,
        )

    # Plan 147 Slice E: the SUPERSEDED/ACTIVE transitions + the MODEL_PROMOTED
    # audit row run in ONE real transaction so a failed audit insert rolls the
    # promotion back. `audited_writer is None` only in test/replay wiring —
    # keep the direct AUTOCOMMIT path there.
    writer = cast("AuditedWriter | None", audited_writer)
    if writer is None or typed_audit is None:
        _run(artifact_store, typed_audit, audit_rejection=True)
        return
    # The onboard flow (unlike the scheduled train_models flow) does NOT
    # pre-filter foreign-tenant units, so a cross-tenant promotion can be
    # rejected here. Pre-authorize on the AUTOCOMMIT audit connection BEFORE
    # the atomic txn opens, so the rejection event commits durably on its own
    # connection and is not rolled back with the (never-opened) write txn —
    # keeping the rejection path a separate, independently-committed event.
    if target_tenant_id is not None and now is not None:
        from sapphire_flow.services.write_principal import enforce_tenant_isolation

        enforce_tenant_isolation(
            principal=typed_principal,
            target_tenant_id=target_tenant_id,
            audit_log_store=typed_audit,
            event_type=AuditEventType.MODEL_REJECTED,
            target_type="model_artifact",
            target_id=str(artifact_id),
            detail={
                "model_id": str(unit.model_id),
                "station_id": str(unit.station_id) if unit.station_id else None,
                "group_id": str(unit.group_id) if unit.group_id else None,
            },
            now=now,
        )
    # Inside the atomic txn the internal check is RAISE-ONLY (no rejection row
    # written into a rollback-able txn — residual BLOCKER 3); the durable
    # pre-authorize above is the audited rejection point.
    with writer.transaction() as stores:
        _run(stores["artifact_store"], stores["audit_log_store"], audit_rejection=False)


@task(
    name="create-assignment",
    log_prints=False,
    task_run_name=_render_create_assignment_name,
    cache_policy=NO_CACHE,
)
def _create_assignment_task(
    unit: TrainingUnit,
    model_id: ModelId,
    assignment_priority: int,
    station_store: object,
    group_store: object,
    clock: object,
    principal: object = None,
    audit_log_store: object = None,
    audited_writer: object = None,
) -> None:

    typed_principal = cast("WritePrincipal | None", principal)
    typed_audit = cast("AuditLogStore | None", audit_log_store)
    typed_clock = cast("Callable[[], UtcDatetime]", clock)

    def _run(
        st_store: object, gp_store: object, audit: object, *, audit_rejection: bool
    ) -> None:
        if unit.station_id is not None:
            create_station_assignment(
                station_id=unit.station_id,
                model_id=model_id,
                time_step=unit.time_step,
                priority=assignment_priority,
                station_store=cast("StationStore", st_store),
                clock=typed_clock,
                principal=typed_principal,
                audit_log_store=cast("AuditLogStore | None", audit),
                audit_rejection=audit_rejection,
            )
        else:
            create_group_assignment(
                group_id=cast("StationGroupId", unit.group_id),
                model_id=model_id,
                time_step=unit.time_step,
                priority=assignment_priority,
                group_store=cast("StationGroupStore", gp_store),
                clock=typed_clock,
                principal=typed_principal,
                audit_log_store=cast("AuditLogStore | None", audit),
                audit_rejection=audit_rejection,
            )

    # Plan 147 Slice E: the assignment write + its MODEL_ASSIGNED audit row run
    # in ONE real transaction. `audited_writer is None` only in test/replay
    # wiring — keep the direct AUTOCOMMIT path there.
    writer = cast("AuditedWriter | None", audited_writer)
    if writer is None or typed_audit is None:
        _run(station_store, group_store, typed_audit, audit_rejection=True)
        return
    # Pre-authorize on the AUTOCOMMIT audit connection BEFORE the atomic txn
    # (the onboard flow has no foreign-tenant pre-filter), so a cross-tenant
    # rejection commits durably on its own connection rather than rolling back
    # with the write txn — mirrors create_*_assignment's own guard.
    if typed_principal is not None and typed_principal.tenant_id is not None:
        from sapphire_flow.services.write_principal import enforce_tenant_isolation

        if unit.station_id is not None:
            station = cast("StationStore", station_store).fetch_station(unit.station_id)
            if station is not None:
                enforce_tenant_isolation(
                    principal=typed_principal,
                    target_tenant_id=station.tenant_id,
                    audit_log_store=typed_audit,
                    event_type=AuditEventType.MODEL_ASSIGNED,
                    target_type="station",
                    target_id=str(unit.station_id),
                    detail={"model_id": str(model_id)},
                    now=typed_clock(),
                )
        elif unit.group_id is not None:
            group = cast("StationGroupStore", group_store).fetch_group(unit.group_id)
            if group is not None:
                enforce_tenant_isolation(
                    principal=typed_principal,
                    target_tenant_id=group.tenant_id,
                    audit_log_store=typed_audit,
                    event_type=AuditEventType.MODEL_ASSIGNED,
                    target_type="station_group",
                    target_id=str(unit.group_id),
                    detail={"model_id": str(model_id)},
                    now=typed_clock(),
                )
    # Inside the atomic txn the internal check is RAISE-ONLY (no rejection row
    # written into a rollback-able txn — residual BLOCKER 3); the durable
    # pre-authorize above is the audited rejection point.
    with writer.transaction() as stores:
        _run(
            stores["station_store"],
            stores["group_store"],
            stores["audit_log_store"],
            audit_rejection=False,
        )


@flow(
    name="onboard-model",
    log_prints=False,
    flow_run_name=_render_onboard_model_flow_name,
)
def onboard_model_flow(
    model_id: str,
    station_ids: list[str] | None = None,
    group_ids: list[str] | None = None,
    period_start: str | None = None,
    period_end: str | None = None,
    time_step_hours: int = 24,
    assignment_priority: int | None = None,
    model_store: object = None,
    station_store: object = None,
    group_store: object = None,
    obs_store: object = None,
    basin_store: object = None,
    artifact_store: object = None,
    hindcast_store: object = None,
    skill_store: object = None,
    flow_regime_store: object = None,
    parameter_store: object = None,
    forcing_store: object = None,
    forcing_source: object = None,
    lineage_writer: object = None,
    deployment_config: object = None,
    clock: object = None,
    rng: object = None,
    tenant_code: str | None = None,
    operator: str | None = None,
    tenant_store: object = None,
    audit_log_store: object = None,
) -> ModelOnboardingResult:
    from datetime import UTC, datetime
    from uuid import UUID

    import prefect.runtime

    from sapphire_flow.adapters.forecast_interface import adapt_if_fi
    from sapphire_flow.exceptions import ModelSmokeTestError
    from sapphire_flow.services.model_registry import discover_models
    from sapphire_flow.services.write_principal import resolve_flow_run_principal
    from sapphire_flow.types.datetime import ensure_utc

    structlog.contextvars.bind_contextvars(model_id=model_id)

    # --- Production setup ---
    rating_curve_store: object = None
    _conn: object = None  # noqa: F841 — GC anchor for bootstrapped DB connection
    if station_store is None:
        from sapphire_flow.flows._db import setup_production_stores

        database_url = os.environ["DATABASE_URL"]
        _conn, stores = setup_production_stores(database_url)
        model_store = stores["model_store"]
        station_store = stores["station_store"]
        group_store = stores["group_store"]
        obs_store = stores["obs_store"]
        rating_curve_store = stores.get("rating_curve_store")
        basin_store = stores["basin_store"]
        artifact_store = stores["artifact_store"]
        hindcast_store = stores["hindcast_store"]
        skill_store = stores["skill_store"]
        flow_regime_store = stores["flow_regime_store"]
        parameter_store = stores["parameter_store"]
        forcing_store = stores["forcing_store"]
        if lineage_writer is None:
            lineage_writer = stores["lineage_writer"]
        if tenant_store is None:
            tenant_store = stores.get("tenant_store")
        if audit_log_store is None:
            audit_log_store = stores.get("audit_log_store")

    # Plan 147 Slice E: the real-transaction seam for the discrete audited
    # writes (promote + assignment) — built only on the production DB-backed
    # path; None for caller-injected stores, which keep the direct AUTOCOMMIT
    # path unchanged.
    audited_writer: object = None
    if _conn is not None:
        from sapphire_flow.store.audited_writer import make_audited_writer

        audited_writer = make_audited_writer(_conn)

    # Plan 147 Slice E (G3/G6): the run's WritePrincipal — built from
    # SAPPHIRE_CONFIG's [deployment] block + an optional --tenant/--operator
    # override. None (no enforcement) only in test/replay wiring with no
    # tenant_store/SAPPHIRE_CONFIG — every production invocation enforces.
    principal = resolve_flow_run_principal(
        tenant_store=tenant_store,  # type: ignore[arg-type]
        tenant_code=tenant_code,
        operator=operator,
    )

    if deployment_config is None:
        config_path = os.environ.get("SAPPHIRE_CONFIG")
        if config_path is not None:
            from sapphire_flow.config.deployment import load_config

            deployment_config = load_config(config_path)
        else:
            from sapphire_flow.config.deployment import DeploymentConfig

            deployment_config = DeploymentConfig(max_retention_days=600)

    # Route through the single reanalysis-source factory (Plan 115a §6) so the
    # mode is a deployment decision made in exactly one place. None stays
    # allowed for empty-scope (register-only) runs, or when forcing_store is
    # unavailable — the per-unit loop only dereferences forcing_source when
    # the scope is non-empty.
    if forcing_source is None and forcing_store is not None:
        from sapphire_flow.adapters.hybrid_reanalysis_factories import (
            select_reanalysis_source,
        )
        from sapphire_flow.config.deployment import DeploymentConfig

        resolved_config = cast("DeploymentConfig", deployment_config)
        forcing_source = select_reanalysis_source(
            forcing_store=cast("HistoricalForcingStore", forcing_store),
            mode=resolved_config.reanalysis_source,
        )

    if model_store is None:
        raise ConfigurationError("model_store is required but was not provided")
    if station_store is None:
        raise ConfigurationError("station_store is required but was not provided")
    if group_store is None:
        raise ConfigurationError("group_store is required but was not provided")
    if obs_store is None:
        raise ConfigurationError("obs_store is required but was not provided")
    if basin_store is None:
        raise ConfigurationError("basin_store is required but was not provided")
    if artifact_store is None:
        raise ConfigurationError("artifact_store is required but was not provided")
    if hindcast_store is None:
        raise ConfigurationError("hindcast_store is required but was not provided")
    if skill_store is None:
        raise ConfigurationError("skill_store is required but was not provided")
    if flow_regime_store is None:
        raise ConfigurationError("flow_regime_store is required but was not provided")
    if parameter_store is None:
        raise ConfigurationError("parameter_store is required but was not provided")

    if clock is None:
        clock = lambda: ensure_utc(datetime.now(UTC))  # noqa: E731
    if rng is None:
        rng = random.Random()

    # Parse boundary
    if period_start is not None:
        parsed_start: UtcDatetime = ensure_utc(datetime.fromisoformat(period_start))
    else:
        now = clock()
        parsed_start = ensure_utc(
            datetime(now.year - 2, now.month, now.day, tzinfo=UTC)
        )

    if period_end is not None:
        parsed_end: UtcDatetime = ensure_utc(datetime.fromisoformat(period_end))
    else:
        parsed_end = clock()

    if parsed_start.year < 1900:
        raise ValueError(f"period_start year {parsed_start.year} is before 1900")
    if parsed_end > clock() + timedelta(days=1):
        raise ValueError("period_end is more than 1 day in the future")

    time_step = timedelta(hours=time_step_hours)
    typed_model_id = ModelId(model_id)
    resolved_assignment_priority = (
        assignment_priority
        if assignment_priority is not None
        else deployment_config.assignment_priority_for_model(typed_model_id)  # type: ignore[attr-defined]
    )

    typed_station_ids: frozenset[StationId] | None = None
    if station_ids is not None:
        typed_station_ids = frozenset(StationId(UUID(s)) for s in station_ids)

    typed_group_ids: frozenset[StationGroupId] | None = None
    if group_ids is not None:
        typed_group_ids = frozenset(StationGroupId(UUID(g)) for g in group_ids)

    # Discover and register model
    discovered = discover_models(
        config=cast("DeploymentConfig | None", deployment_config)
    )
    if typed_model_id not in discovered:
        raise ValueError(
            f"Model {model_id!r} not found in discovered models. "
            f"Available: {sorted(str(k) for k in discovered)}"
        )
    model_instance = discovered[typed_model_id]
    station_code_resolver = build_station_code_resolver(
        cast("StationStore", station_store)
    )
    model_instance = adapt_if_fi(
        model_instance,
        station_code_resolver=station_code_resolver,
    )
    register_models({typed_model_id: model_instance}, model_store, clock)  # type: ignore[arg-type]

    with concurrency(f"model_training:{model_id}", occupy=1):
        # M.0: Determine onboarding scope
        units = _determine_onboarding_scope_task(
            model_id=typed_model_id,
            model=model_instance,
            station_ids=typed_station_ids,
            group_ids=typed_group_ids,
            station_store=station_store,
            group_store=group_store,
            training_period_start=parsed_start,
            training_period_end=parsed_end,
            time_step=time_step,
        )

        unit_results: list[OnboardingUnitResult] = []

        for unit in units:
            sid_str = str(unit.station_id) if unit.station_id else None
            gid_str = str(unit.group_id) if unit.group_id else None

            log.info(
                "model.onboarding_unit_started",
                station_id=sid_str,
                group_id=gid_str,
            )

            # Plan 147 Slice E (BLOCKER 2): authorize this unit's tenant on the
            # DURABLE connection BEFORE any store write (compat/train/store
            # below), so a foreign-tenant unit never leaves durable artifact /
            # lineage rows and is never merely skipped at promotion. Foreign →
            # durable rejection audit + raise fail-loud. The promote/assign
            # tasks keep their own pre-authorize as defense-in-depth.
            if principal is not None and principal.tenant_id is not None:
                from sapphire_flow.services.write_principal import (
                    enforce_tenant_isolation,
                    target_tenant_id_for_unit,
                )

                _unit_tenant = target_tenant_id_for_unit(
                    unit,
                    cast("StationStore", station_store),
                    cast("StationGroupStore", group_store),
                )
                if _unit_tenant is not None:
                    enforce_tenant_isolation(
                        principal=principal,
                        target_tenant_id=_unit_tenant,
                        audit_log_store=cast("AuditLogStore | None", audit_log_store),
                        event_type=AuditEventType.MODEL_REJECTED,
                        target_type="training_unit",
                        target_id=sid_str or gid_str or model_id,
                        detail={
                            "model_id": model_id,
                            "station_id": sid_str,
                            "group_id": gid_str,
                        },
                        now=cast("Callable[[], UtcDatetime]", clock)(),
                    )

            # M.2: Compatibility check
            compat = _validate_compatibility_task(
                model_id=typed_model_id,
                model=model_instance,
                unit=unit,
                station_store=station_store,
                group_store=group_store,
                basin_store=basin_store,
                parameter_store=parameter_store,
                deployment_config=deployment_config,
            )

            if not compat.is_compatible:
                log.info(
                    "model.compatibility_failed",
                    station_id=sid_str,
                    group_id=gid_str,
                    is_compatible=False,
                )
                unit_results.append(
                    OnboardingUnitResult(
                        unit=unit,
                        outcome=OnboardingOutcome.SKIPPED_COMPAT,
                        compatibility=compat,
                        artifact_id=None,
                        hindcast_steps=(),
                        skill_gate=None,
                    )
                )
                continue

            log.info(
                "model.compatibility_completed",
                station_id=sid_str,
                group_id=gid_str,
                is_compatible=True,
            )

            # M.2b: Smoke test
            try:
                _smoke_test_model_task(
                    model=model_instance,
                    deployment_config=deployment_config,
                    rng=rng,
                )
                log.info(
                    "model.smoke_test_completed",
                    station_id=sid_str,
                    group_id=gid_str,
                    passed=True,
                )
            except ModelSmokeTestError as exc:
                log.error(
                    "model.smoke_test_failed",
                    station_id=sid_str,
                    group_id=gid_str,
                    error=str(exc),
                )
                unit_results.append(
                    OnboardingUnitResult(
                        unit=unit,
                        outcome=OnboardingOutcome.FAILED_SMOKE_TEST,
                        compatibility=compat,
                        artifact_id=None,
                        hindcast_steps=(),
                        skill_gate=None,
                        error=str(exc),
                    )
                )
                continue

            # M.3: Assemble training data
            data = _assemble_onboarding_data_task(
                unit=unit,
                model=model_instance,
                forcing_source=forcing_source,
                obs_store=obs_store,
                basin_store=basin_store,
                station_store=station_store,
                group_store=group_store,
                rating_curve_store=rating_curve_store,
            )

            if data is None:
                unit_results.append(
                    OnboardingUnitResult(
                        unit=unit,
                        outcome=OnboardingOutcome.SKIPPED_NO_DATA,
                        compatibility=compat,
                        artifact_id=None,
                        hindcast_steps=(),
                        skill_gate=None,
                    )
                )
                continue

            # M.3: Train the model artifact. Wrapped so a raise from THIS call
            # (the reanalysis-tail missing-value crash class, or the existing
            # insufficient-data ValueError) is recorded as FAILED_TRAINING and
            # onboarding continues for the remaining units, instead of
            # aborting the whole run (Plan 130 Part B; the older service path
            # model_onboarding.py already maps this failure mode to
            # FAILED_TRAINING). Deliberately scoped to the training call
            # only — storage + SHA-256 verification further down signal
            # artifact-store corruption, a system-level integrity failure
            # that must still abort the run loudly, not be swallowed
            # per-unit (mirrors train_models.py's T.3/store split).
            try:
                artifact_bytes = _train_onboarding_model_task(
                    unit=unit,
                    model=model_instance,
                    data=data,
                    rng=rng,
                )
            except Exception as exc:  # flow-level guard, see docstring above
                log.error(
                    "model.training_failed",
                    station_id=sid_str,
                    group_id=gid_str,
                    error=str(exc),
                )
                unit_results.append(
                    OnboardingUnitResult(
                        unit=unit,
                        outcome=OnboardingOutcome.FAILED_TRAINING,
                        compatibility=compat,
                        artifact_id=None,
                        hindcast_steps=(),
                        skill_gate=None,
                        error=str(exc),
                    )
                )
                continue

            # M.3 store: store the artifact in TRAINING status. Not wrapped —
            # a store failure aborts the run (see docstring above).
            artifact_id = _store_onboarding_artifact_task(
                unit=unit,
                artifact_bytes=artifact_bytes,
                artifact_store=artifact_store,
                clock=clock,
                serving_config_sha256=getattr(
                    model_instance, "serving_config_sha256", None
                ),
            )

            write_training_sidecar(
                artifact_store,  # type: ignore[arg-type]
                artifact_id,
                data,
                unit.station_id,
                getattr(deployment_config, "delivered_data_provider", None),
            )

            # Plan 120 Task 2D: lineage AFTER store ONLY; promotion is
            # untouched (happens later, post-skill-gate). Trained subset —
            # {unit.station_id} for a station-scoped unit, data.station_ids
            # (the post-skip subset) for a group-scoped one.
            trained_station_ids = (
                (unit.station_id,)
                if unit.station_id is not None
                else tuple(data.station_ids)  # type: ignore[union-attr]
            )
            _record_onboarding_lineage_task(
                lineage_writer=lineage_writer,
                artifact_id=artifact_id,
                trained_station_ids=trained_station_ids,
            )

            # Verify SHA-256 hash before deserializing artifact
            sha256_stored = artifact_store.fetch_artifact(artifact_id)
            if sha256_stored is not None:
                _, stored_bytes = sha256_stored
                computed_hash = hashlib.sha256(artifact_bytes).hexdigest()
                stored_hash = hashlib.sha256(stored_bytes).hexdigest()
                if computed_hash != stored_hash:
                    raise ValueError(
                        f"SHA-256 mismatch for artifact {artifact_id}: "
                        f"computed={computed_hash[:8]}... stored={stored_hash[:8]}..."
                    )

            # M.4: Hindcast (direct subflow from flow body)
            structlog.contextvars.bind_contextvars(
                parent_flow_run_id=str(prefect.runtime.flow_run.id)
            )
            loaded_artifact = model_instance.deserialize_artifact(artifact_bytes)
            hindcast_run_id = uuid4()

            hindcast_steps_raw = run_hindcast_flow(
                model_id=unit.model_id,
                artifact_id=artifact_id,
                station_id=unit.station_id,
                group_id=unit.group_id,
                period_start=unit.training_period_start,
                period_end=unit.training_period_end,
                time_step=unit.time_step,
                model=model_instance,
                artifact=loaded_artifact,
                forcing_source=forcing_source,
                obs_store=obs_store,
                hindcast_store=hindcast_store,
                station_store=station_store,
                group_store=group_store,
                basin_store=basin_store,
                clock=clock,
                rng=rng,
                hindcast_run_id=hindcast_run_id,
            )

            if isinstance(hindcast_steps_raw, dict):
                hindcast_steps = [
                    step for steps in hindcast_steps_raw.values() for step in steps
                ]
            else:
                hindcast_steps = list(hindcast_steps_raw)

            # M.5: Compute skills (task.map fan-out per station × parameter)
            # NOTE: task.map() with unmapped() store args requires ThreadPoolTaskRunner.
            # Stores hold SQLAlchemy connections that are not pickle-serializable.
            station_ids_for_skill: list[StationId] = (
                [unit.station_id]
                if unit.station_id is not None
                else list(unit.station_ids)
            )
            assert isinstance(
                model_instance, (StationForecastModel, GroupForecastModel)
            )
            target_parameters = model_instance.data_requirements.target_parameters
            skill_pairs = [
                (sid, param)
                for sid in station_ids_for_skill
                for param in sorted(target_parameters)
            ]
            # Plan 235 fixer round (major, D1 retry stability): see
            # `flows/train_models.py`'s identical fan-out — mint one
            # generation id per (station, parameter) pair before the
            # fan-out so a retry of any one mapped task replays with its
            # own already-bound id.
            generation_ids = [uuid4() for _ in skill_pairs]
            futures = compute_skills_task.map(
                station_id=[sid for sid, _ in skill_pairs],
                model_id=unmapped(unit.model_id),
                artifact_id=unmapped(artifact_id),
                parameter=[param for _, param in skill_pairs],
                hindcast_run_id=unmapped(hindcast_run_id),
                hindcast_store=unmapped(hindcast_store),
                obs_store=unmapped(obs_store),
                skill_store=unmapped(skill_store),
                station_store=unmapped(station_store),
                flow_regime_store=unmapped(flow_regime_store),
                deployment_config=unmapped(deployment_config),
                clock=unmapped(clock),
                generation_id=generation_ids,
            )
            [f.result() for f in futures]

            # M.5 gate: Evaluate skill gate
            skill_gate = _evaluate_skill_gate_task(
                model_id=typed_model_id,
                artifact_id=artifact_id,
                skill_store=skill_store,
                deployment_config=deployment_config,
            )

            # Insufficient evaluation data → distinguish from gate rejection
            if len(skill_gate.metric_scores) == 0 and not skill_gate.passed:
                log.warning(
                    "model.skill_gate_completed",
                    station_id=sid_str,
                    group_id=gid_str,
                    passed=False,
                    failing_metrics=list(skill_gate.failing_metrics),
                )
                unit_results.append(
                    OnboardingUnitResult(
                        unit=unit,
                        outcome=OnboardingOutcome.SKIPPED_INSUFFICIENT_EVAL,
                        compatibility=compat,
                        artifact_id=artifact_id,
                        hindcast_steps=tuple(hindcast_steps),
                        skill_gate=skill_gate,
                    )
                )
                continue

            if not skill_gate.passed:
                log.warning(
                    "model.skill_gate_completed",
                    station_id=sid_str,
                    group_id=gid_str,
                    passed=False,
                    failing_metrics=list(skill_gate.failing_metrics),
                )
                unit_results.append(
                    OnboardingUnitResult(
                        unit=unit,
                        outcome=OnboardingOutcome.GATE_REJECTED,
                        compatibility=compat,
                        artifact_id=artifact_id,
                        hindcast_steps=tuple(hindcast_steps),
                        skill_gate=skill_gate,
                    )
                )
                continue

            log.info(
                "model.skill_gate_completed",
                station_id=sid_str,
                group_id=gid_str,
                passed=True,
                failing_metrics=[],
            )

            # M.6: Promote artifact TRAINING → ACTIVE
            _promote_artifact_task(
                unit=unit,
                artifact_id=artifact_id,
                artifact_store=artifact_store,
                station_store=station_store,
                group_store=group_store,
                clock=clock,
                principal=principal,
                audit_log_store=audit_log_store,
                audited_writer=audited_writer,
            )
            log.info(
                "model.promotion_completed",
                station_id=sid_str,
                group_id=gid_str,
                artifact_id=str(artifact_id),
            )

            # M.7: Create station or group assignment
            _create_assignment_task(
                unit=unit,
                model_id=typed_model_id,
                assignment_priority=resolved_assignment_priority,
                station_store=station_store,
                group_store=group_store,
                clock=clock,
                principal=principal,
                audit_log_store=audit_log_store,
                audited_writer=audited_writer,
            )

            log.info(
                "model.onboarding_unit_completed",
                station_id=sid_str,
                group_id=gid_str,
                outcome=OnboardingOutcome.PROMOTED.value,
            )
            unit_results.append(
                OnboardingUnitResult(
                    unit=unit,
                    outcome=OnboardingOutcome.PROMOTED,
                    compatibility=compat,
                    artifact_id=artifact_id,
                    hindcast_steps=tuple(hindcast_steps),
                    skill_gate=skill_gate,
                )
            )

    result = ModelOnboardingResult(
        model_id=typed_model_id,
        units=tuple(unit_results),
    )
    for unit_result in result.units:
        log.info(
            "model.onboarding_unit_result",
            model_id=str(result.model_id),
            station_id=(
                str(unit_result.unit.station_id)
                if unit_result.unit.station_id is not None
                else None
            ),
            group_id=(
                str(unit_result.unit.group_id)
                if unit_result.unit.group_id is not None
                else None
            ),
            outcome=unit_result.outcome.value,
            artifact_id=(
                str(unit_result.artifact_id)
                if unit_result.artifact_id is not None
                else None
            ),
        )
    log.info(
        "model.onboarding_completed",
        promoted_count=result.promoted_count(),
        failed_count=result.failed_count(),
        skipped_count=result.skipped_count(),
        gate_rejected_count=result.gate_rejected_count(),
    )
    return result
