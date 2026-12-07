# pyright: reportUnknownMemberType=false
from __future__ import annotations

import random as _random
import time
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast
from uuid import uuid4

import structlog

from sapphire_flow.exceptions import (
    ConfigurationError,
    SkillGenerationIncompleteError,
    TenantIsolationError,
)
from sapphire_flow.services.baselines import compute_clim_baselines
from sapphire_flow.services.flow_regime import compute_flow_regime
from sapphire_flow.services.qc import Stage1QualityChecker
from sapphire_flow.services.qc_datum import (
    SUPPORTED_WATER_LEVEL_UNITS,
    add_observation_datum_details,
    obs_qc_rule_version,
    obs_skipped_rules,
    shift_observations_for_water_level_datum,
)
from sapphire_flow.services.tenant_boundary import resolve_tenant_code
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.domain import aggregate_qc_status
from sapphire_flow.types.enums import (
    ArtifactScope,
    AuditEventType,
    ModelArtifactStatus,
    QcStatus,
    SpatialRepresentation,
    StationKind,
    StationStatus,
    WeatherSourceRole,
    WeatherSourceStatus,
)
from sapphire_flow.types.ids import CLIMATOLOGY_FALLBACK_MODEL_ID
from sapphire_flow.types.onboarding import OnboardingResult
from sapphire_flow.types.tenant import DEFAULT_TENANT_CODE, DEFAULT_TENANT_ID

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from sapphire_flow.config.deployment import DeploymentConfig
    from sapphire_flow.config.onboarding import CalculatedStationSpec
    from sapphire_flow.protocols.adapters import WeatherReanalysisSource
    from sapphire_flow.protocols.forecast_model import ForecastModel
    from sapphire_flow.protocols.stores import (
        AuditLogStore,
        BasinStore,
        ClimBaselineStore,
        FlowRegimeConfigStore,
        FormulaStore,
        HindcastStore,
        HistoricalForcingStore,
        ModelArtifactStore,
        ModelStore,
        ObservationStore,
        ParameterStore,
        SkillStore,
        StationGroupStore,
        StationStore,
        TenantStore,
    )
    from sapphire_flow.services.reanalysis_backfill import MeteoSwissBackfillAdapter
    from sapphire_flow.store.audited_writer import AuditedWriter
    from sapphire_flow.types.basin import Basin
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.domain import QcRuleSet
    from sapphire_flow.types.historical_forcing import RawHistoricalForcing
    from sapphire_flow.types.ids import ArtifactId, ModelId, StationId, TenantId
    from sapphire_flow.types.observation import RawObservation
    from sapphire_flow.types.skill import SkillDiagram, SkillScore
    from sapphire_flow.types.station import StationConfig
    from sapphire_flow.types.training import TrainingUnit
    from sapphire_flow.types.write_principal import WritePrincipal

log = structlog.get_logger(__name__)

_WIDE_START = ensure_utc(datetime(1980, 1, 1, tzinfo=UTC))
_WIDE_END = ensure_utc(datetime(2030, 1, 1, tzinfo=UTC))


def _make_hindcast_fn():  # type: ignore[no-untyped-def]
    """Build the hindcast callback for onboard_model()."""
    from uuid import UUID, uuid4

    from sapphire_flow.services.artifact_config import require_matching_artifact_config
    from sapphire_flow.services.hindcast import run_station_hindcast

    def _run_hindcast(
        *,
        unit,
        model,
        artifact_id,
        artifact_store,
        obs_store,
        hindcast_store,
        forcing_source,
        station_store,
        basin_store,
        clock,
        rng,
        hindcast_run_id: UUID | None = None,
    ):  # type: ignore[no-untyped-def]
        # Plan 235 T3 (opportunistic fix): `hindcast_run_id` is now accepted
        # from the caller (`onboard_model`, which mints ONE id shared with
        # `_compute_skill` below) rather than always minted here — the two
        # calls must agree on it so the skill leg can scope its own
        # `fetch_hindcasts` call instead of reading this station/model's
        # entire history. Defaults to a fresh id for any other caller.
        if hindcast_run_id is None:
            hindcast_run_id = uuid4()
        result = artifact_store.fetch_artifact(artifact_id)
        if result is None:
            return []
        _, artifact_bytes = result
        require_matching_artifact_config(
            model, unit.model_id, artifact_store, artifact_id
        )
        artifact = model.deserialize_artifact(artifact_bytes)
        return run_station_hindcast(
            model=model,
            artifact=artifact,
            station_id=unit.station_id,
            model_id=unit.model_id,
            artifact_id=artifact_id,
            period_start=unit.training_period_start,
            period_end=unit.training_period_end,
            time_step=unit.time_step,
            forcing_source=forcing_source,
            obs_store=obs_store,
            hindcast_store=hindcast_store,
            station_store=station_store,
            basin_store=basin_store,
            clock=clock,
            rng=rng,
            hindcast_run_id=hindcast_run_id,
        )

    return _run_hindcast


def _make_skill_fn(station_store: StationStore | None = None):  # type: ignore[no-untyped-def]
    """Build the skill computation callback for onboard_model()."""
    from uuid import UUID, uuid4

    from sapphire_flow.services.skill.service import (
        compute_skill_for_station,
        observation_fetch_bounds,
        partition_by_time_step_and_phase,
        rebind_generation_id,
        resolve_generation_id,
        store_skill_results_or_raise,
    )
    from sapphire_flow.types.enums import ForcingType

    def _compute_skill(
        *,
        unit: TrainingUnit,
        model_id: ModelId,
        artifact_id: ArtifactId,
        hindcast_store: HindcastStore,
        obs_store: ObservationStore,
        skill_store: SkillStore,
        flow_regime_store: FlowRegimeConfigStore,
        config: DeploymentConfig | None,
        hindcast_run_id: UUID | None = None,
    ) -> None:
        station_id = unit.station_id
        if station_id is None:
            return  # group-scoped: skip for now

        # Plan 235 T3 (opportunistic fix): scoped to the SAME run
        # `_run_hindcast` above just wrote, when `onboard_model` supplies
        # one — was previously always unfiltered (this station/model's
        # ENTIRE `training_period_start..end` window), reachable if an
        # earlier onboarding attempt left hindcasts at a different
        # time_step/phase in the same window. `hindcast_run_id=None`
        # preserves the old unfiltered behaviour for any other caller.
        hindcasts = hindcast_store.fetch_hindcasts(
            station_id=station_id,
            model_id=model_id,
            start=unit.training_period_start,
            end=unit.training_period_end,
            hindcast_run_id=hindcast_run_id,
        )
        if not hindcasts:
            return

        # Fetch thresholds and flow regime
        thresholds = (
            station_store.fetch_thresholds(station_id)
            if station_store is not None
            else []
        )
        flow_regime = flow_regime_store.fetch_latest(
            station_id=station_id,
            parameter="discharge",
        )

        from sapphire_flow.types.enums import QcStatus, SkillSource

        # Plan 228 fixer round (major): mirrors `compute_skills_task`
        # (`flows/compute_skills.py`) — `hindcasts` above is this
        # station/model's ENTIRE `training_period_start..end` window,
        # unfiltered by `hindcast_run_id`. `store_hindcast` has no
        # natural-key dedup (a re-run is additive, not idempotent — see
        # `docs/touchpoint-maps.md`), so a training window that still
        # contains an earlier onboarding's hindcasts at a different
        # `time_step`/phase (a model config change, or a future
        # per-cycle-anchoring change per Plan 226) would otherwise hit
        # `validate_homogeneous_time_step_and_phase`'s hard-raise inside
        # `observation_fetch_bounds` and fail the ENTIRE onboarding unit —
        # the all-or-nothing outcome the two flow tasks were fixed to avoid.
        # Partition into homogeneous cohorts first and score each
        # separately, so a mismatch degrades to "fewer cohorts scored at
        # onboarding" instead of `FAILED_SKILL` for the whole unit.
        # Plan 235 fixer round (major): station onboarding wrote baseline
        # (`generation_id=None`) scores/diagrams and never published a
        # generation for its own scope. Per `latest_generation_predicate`
        # (`store/skill_store.py`), once ANY generation is ever published
        # for a (station, model, parameter, skill_source, forcing_type)
        # scope, baseline rows for that SAME scope become permanently
        # invisible to every reader — silently, with no error. Mint and
        # publish a generation here too, exactly like `compute_skills_task`
        # does, so a re-onboarded artifact's scores are never the ones that
        # go dark.
        #
        # Plan 235 per-run scope (blocker #4, two-release rollout): while
        # `config.enable_skill_generations` is off, stay on the pre-235
        # shape entirely — baseline rows, no `skill_generations` publish —
        # so a rollback to a generation-UNAWARE image still reads exactly
        # what it always has. See `flows.compute_skills` for the identical
        # gate on the recurring recompute path.
        # Defaults to DISABLED — see the identical note in
        # `flows.compute_skills.compute_skills_task`.
        generations_enabled = bool(getattr(config, "enable_skill_generations", False))
        invocation_id = uuid4()

        # Plan 235 per-run scope (blocker #1): `rejected_count` covers
        # hindcasts silently dropped during partitioning (an internally
        # mixed-phase hindcast) — folded into the same completeness
        # accounting as `cohorts_missing` below.
        cohorts, rejected_count = partition_by_time_step_and_phase(hindcasts)

        all_scores: list[SkillScore] = []
        all_diagrams: list[SkillDiagram] = []
        cohorts_missing = 0
        for cohort in cohorts.values():
            # Fetch observations covering the cohort's own valid times (Plan
            # 228 ALSO FIX #2) — never the training period, which can end
            # before a multi-step horizon's trailing valid_time.
            obs_start, obs_end = observation_fetch_bounds(cohort)
            observations = obs_store.fetch_observations(
                station_id=station_id,
                parameter="discharge",
                start=obs_start,
                end=obs_end,
                qc_status=QcStatus.QC_PASSED,
            )

            scores, diagrams = compute_skill_for_station(
                station_id=station_id,
                model_id=model_id,
                artifact_id=artifact_id,
                hindcasts=cohort,
                observations=observations,
                thresholds=thresholds,
                flow_regime_config=flow_regime,
                seasons=[],
                skill_source=SkillSource.HINDCAST_REANALYSIS,
                forcing_type=ForcingType.REANALYSIS,
                clock=lambda: ensure_utc(datetime.now(UTC)),
                uuid_factory=uuid4,
                parameter="discharge",
                generation_id=invocation_id if generations_enabled else None,
            )
            if not scores and not diagrams:
                cohorts_missing += 1
            all_scores.extend(scores)
            all_diagrams.extend(diagrams)

        # Plan 235 per-run scope (major #1): a mismatch anywhere in the
        # whole-generation accounting must FAIL this unit — never return
        # normally and leave `onboard_model()` believing skill computation
        # succeeded. Unlike `flows.compute_skills`'s recurring recompute
        # (which degrades quietly so a previously COMPLETE generation stays
        # visible), onboarding has no earlier generation to fall back to:
        # this IS the first one, so incompleteness here must surface as
        # `FAILED_SKILL`, not silence.
        if rejected_count or cohorts_missing:
            raise SkillGenerationIncompleteError(
                f"station {station_id} model {model_id}: incomplete skill "
                f"computation — {rejected_count} hindcast(s) rejected during "
                f"partitioning, {cohorts_missing}/{len(cohorts)} cohort(s) "
                "produced nothing"
            )

        if not all_scores and not all_diagrams:
            return

        if not generations_enabled:
            # Two-release rollout, Release A: legacy shape only — rows
            # already carry `generation_id=None` (passed above), so there
            # is no generation identity to reconcile against; store
            # directly and stop, exactly like `flows.compute_skills`'s
            # identical branch.
            skill_store.store_skill_scores(all_scores)
            skill_store.store_skill_diagrams(all_diagrams)
            return

        generation_id = resolve_generation_id(invocation_id, all_scores, all_diagrams)
        all_scores, all_diagrams = rebind_generation_id(
            all_scores, all_diagrams, generation_id
        )

        store_skill_results_or_raise(
            skill_store, generation_id, all_scores, all_diagrams
        )

        computation_version: int = (
            all_scores[0].computation_version
            if all_scores
            else all_diagrams[0].computation_version
        )
        skill_store.publish_generation(
            generation_id=generation_id,
            station_id=station_id,
            model_id=model_id,
            model_artifact_id=artifact_id,
            parameter="discharge",
            skill_source=SkillSource.HINDCAST_REANALYSIS,
            forcing_type=ForcingType.REANALYSIS,
            computation_version=computation_version,
            published_at=ensure_utc(datetime.now(UTC)),
            score_count=len(all_scores),
            diagram_count=len(all_diagrams),
        )

    return _compute_skill


def _run_onboarding(
    stations: list[StationConfig],
    basins: list[Basin],
    obs_by_station: dict[StationId, list[RawObservation]],
    forcing_by_station: dict[StationId, list[RawHistoricalForcing]],
    basin_store: BasinStore,
    station_store: StationStore,
    obs_store: ObservationStore,
    forcing_store: HistoricalForcingStore,
    baseline_store: ClimBaselineStore,
    flow_regime_store: FlowRegimeConfigStore,
    qc_rules: QcRuleSet,
    clock: Callable[[], UtcDatetime],
    start_utc: UtcDatetime,
    end_utc: UtcDatetime,
    model_store: ModelStore | None = None,
    artifact_store: ModelArtifactStore | None = None,
    group_store: StationGroupStore | None = None,
    hindcast_store: HindcastStore | None = None,
    skill_store: SkillStore | None = None,
    forcing_source: WeatherReanalysisSource | None = None,
    deployment_config: DeploymentConfig | None = None,
    hindcast_days: int | None = None,
    parameter_store: ParameterStore | None = None,
    reanalysis_adapter_factory: Callable[[], MeteoSwissBackfillAdapter] | None = None,
    require_meteoswiss_backfill: bool = False,
    formula_store: FormulaStore | None = None,
    calculated_specs: Sequence[CalculatedStationSpec] = (),
    lineage_writer: object = None,
    tenant_id: TenantId = DEFAULT_TENANT_ID,
    principal: WritePrincipal | None = None,
    audit_log_store: AuditLogStore | None = None,
    audited_writer: AuditedWriter | None = None,
    threshold_importer: Callable[[StationConfig], None] | None = None,
) -> OnboardingResult:
    errors: list[str] = []
    stations_created = 0
    stations_skipped = 0
    stations_updated = 0
    basins_created = 0
    basins_skipped = 0
    observations_imported = 0
    forcing_records_imported = 0
    observations_qc_passed = 0
    observations_qc_failed = 0
    observations_qc_suspect = 0
    baselines_computed = 0
    flow_regimes_computed = 0
    model_assignments_created = 0
    models_trained = 0
    stations_marked_operational = 0

    # Build basin lookup by code for cross-referencing stations
    basin_code_to_id = {b.code: b.id for b in basins}

    # Step 1: Store basins
    for basin in basins:
        try:
            existing = basin_store.fetch_basin_by_code(basin.code, basin.network)
            if existing is not None:
                basins_skipped += 1
                basin_code_to_id[basin.code] = existing.id
                log.info("basin_already_exists", code=basin.code)
            else:
                basin_store.store_basin(basin)
                basins_created += 1
                log.info("basin_stored", code=basin.code)
        except Exception as exc:
            msg = f"Failed to store basin {basin.code}: {exc}"
            log.error("basin_store_error", code=basin.code, error=str(exc))
            errors.append(msg)

    # Step 2: Store stations; build station_map for downstream
    # Maps the original gauge_id (station.code) → StationId
    station_map: dict[str, StationId] = {}
    # Build lookup: station_id → forecast_targets parameter for QC/baseline/regime
    station_target: dict[StationId, str] = {}
    station_by_id: dict[StationId, StationConfig] = {}

    # Per-station atomic write (Plan 147 Slice E / MAJOR 4): the station-row
    # write and its STATION_ONBOARDED audit row run in ONE real transaction
    # (production `audited_writer`), so a failed audit insert rolls the station
    # write back. Each station is its OWN txn — the batch stays partial-
    # progress-resilient (a mid-batch failure keeps already-onboarded
    # stations). No writer (or no audit store) → direct AUTOCOMMIT path
    # (fake-store unit tests); the audit row is still emitted when an audit
    # store is present.
    def _write_station_with_audit(
        station_obj: StationConfig, *, is_update: bool
    ) -> None:
        from sapphire_flow.types.auth import AuditEntry

        entry = AuditEntry.system(
            event_type=AuditEventType.STATION_ONBOARDED,
            target_type="station",
            target_id=str(station_obj.id),
            detail={
                "code": station_obj.code,
                "network": station_obj.network,
                "outcome": "updated" if is_update else "onboarded",
                "operator": principal.id if principal is not None else None,
            },
            ip_address=None,
            created_at=clock(),
        )
        if audited_writer is None or audit_log_store is None:
            if is_update:
                station_store.update_station(station_obj)
            else:
                station_store.store_station(station_obj)
            if audit_log_store is not None:
                audit_log_store.append_entry(entry)
        else:
            with audited_writer.transaction() as _stores:
                _st = cast("StationStore", _stores["station_store"])
                if is_update:
                    _st.update_station(station_obj)
                else:
                    _st.store_station(station_obj)
                cast("AuditLogStore", _stores["audit_log_store"]).append_entry(entry)

    for station in stations:
        try:
            if (
                station.forecast_targets is not None
                and "water_level" in station.forecast_targets
                and station.water_level_unit not in SUPPORTED_WATER_LEVEL_UNITS
            ):
                raise ConfigurationError(
                    "water_level_unit must be one of "
                    f"{sorted(SUPPORTED_WATER_LEVEL_UNITS)}, got "
                    f"{station.water_level_unit!r} for station {station.code}"
                )
            existing = station_store.fetch_station_by_code(
                station.code, station.network
            )
            if existing is not None:
                # Plan 147 Slice E (BLOCKER 1): a station update must NEVER
                # change a row's tenant. A cross-tenant (code, network)
                # collision — an incoming batch under tenant A matching an
                # existing tenant-B station — is rejected on the DURABLE
                # connection (durable rejection audit + raise fail-loud)
                # rather than silently taking the row over. Same-tenant /
                # global-admin bypass via enforce_tenant_isolation's own no-op.
                from sapphire_flow.services.write_principal import (
                    enforce_tenant_isolation,
                )

                enforce_tenant_isolation(
                    principal=principal,
                    target_tenant_id=existing.tenant_id,
                    audit_log_store=audit_log_store,
                    event_type=AuditEventType.STATION_ONBOARDED,
                    target_type="station",
                    target_id=str(existing.id),
                    detail={
                        "code": station.code,
                        "network": station.network,
                        "reason": "cross_tenant_code_collision",
                    },
                    now=clock(),
                )
                station_to_store = replace(station, id=existing.id)
                station_map[station.code] = existing.id
                station_by_id[existing.id] = station_to_store
                if station_to_store.forecast_targets:
                    ft = station_to_store.forecast_targets
                    station_target[existing.id] = next(iter(ft), "discharge")
                t0 = time.perf_counter()
                _write_station_with_audit(station_to_store, is_update=True)
                duration_ms = round((time.perf_counter() - t0) * 1000, 1)
                stations_updated += 1
                log.info(
                    "station.metadata_updated",
                    station_id=str(existing.id),
                    code=station.code,
                    network=station.network,
                    duration_ms=duration_ms,
                )
            else:
                _write_station_with_audit(station, is_update=False)
                station_map[station.code] = station.id
                station_by_id[station.id] = station
                stations_created += 1
                if station.forecast_targets:
                    ft = station.forecast_targets
                    station_target[station.id] = next(iter(ft), "discharge")
                log.info("station_stored", code=station.code)
        except (ConfigurationError, TenantIsolationError):
            # Fail-loud on a config error or a cross-tenant takeover attempt —
            # never swallow the isolation rejection into `errors`.
            raise
        except Exception as exc:
            msg = f"Failed to store station {station.code}: {exc}"
            log.error("station_store_error", code=station.code, error=str(exc))
            errors.append(msg)

    if threshold_importer is not None:
        for resolved_station in station_by_id.values():
            threshold_importer(resolved_station)

    # Resolved StationId set for downstream steps
    resolved_station_ids = set(station_map.values())

    # Step 2.5: Calculated (component-derived) stations (Plan 015 §5.C). Runs after
    # component stations are stored; components must ALREADY be gauged+operational in
    # the DB (a prior onboarding run) — see the plan's entry-point design. On success,
    # the calc station joins the same maps so the Step 5b–8 tail (baselines,
    # flow regimes, model assignment/training, operational promotion) processes it like
    # any other station.
    if calculated_specs:
        if formula_store is None:
            errors.append(
                "calculated stations configured but no formula_store provided"
            )
        else:
            from sapphire_flow.services.calculated_station_onboarding import (
                onboard_calculated_station,
            )

            for spec in calculated_specs:
                try:
                    basin_id = (
                        basin_code_to_id.get(spec.basin_code)
                        if spec.basin_code is not None
                        else None
                    )
                    outcome = onboard_calculated_station(
                        spec,
                        basin_id,
                        station_store,
                        obs_store,
                        formula_store,
                        clock,
                        _WIDE_START,
                        end_utc,
                        tenant_id=tenant_id,
                    )
                    calc = outcome.station
                    station_map[calc.code] = calc.id
                    station_by_id[calc.id] = calc
                    station_target[calc.id] = spec.parameter
                    resolved_station_ids.add(calc.id)
                    if outcome.created:
                        stations_created += 1
                    observations_imported += outcome.observations_derived
                    log.info(
                        "onboarding.calculated_station_onboarded",
                        code=spec.code,
                        created=outcome.created,
                        derived=outcome.observations_derived,
                        missing=outcome.observations_missing,
                    )
                except (ConfigurationError, ValueError) as exc:
                    errors.append(
                        f"Failed to onboard calculated station {spec.code}: {exc}"
                    )
                    log.error(
                        "onboarding.calculated_station_error",
                        code=spec.code,
                        error=str(exc),
                    )

    # Step 3: Store observations
    for station_id, raw_obs in obs_by_station.items():
        if station_id not in resolved_station_ids:
            continue
        try:
            inserted_ids = obs_store.store_raw_observations(raw_obs)
            observations_imported += len(inserted_ids)
            skipped = len(raw_obs) - len(inserted_ids)
            if skipped:
                log.debug(
                    "observation.duplicate_skipped",
                    station_id=str(station_id),
                    skipped_count=skipped,
                )
            log.debug(
                "observations_stored",
                station_id=str(station_id),
                count=len(raw_obs),
            )
        except Exception as exc:
            msg = f"Failed to store observations for station {station_id}: {exc}"
            log.error(
                "observations_store_error", station_id=str(station_id), error=str(exc)
            )
            errors.append(msg)

    # Step 4: Store forcing
    for station_id, forcing in forcing_by_station.items():
        if station_id not in resolved_station_ids:
            continue
        try:
            forcing_store.store_forcing(forcing)
            forcing_records_imported += len(forcing)
            log.debug(
                "forcing_stored",
                station_id=str(station_id),
                count=len(forcing),
            )
        except Exception as exc:
            msg = f"Failed to store forcing for station {station_id}: {exc}"
            log.error("forcing_store_error", station_id=str(station_id), error=str(exc))
            errors.append(msg)

    # Step 4b: Create weather source mappings for stations with forcing data.
    # Plan 115b5 retires the camels-ch REANALYSIS binding (migration 0033,
    # `alembic/versions/0033_retire_camels_ch_weather_binding.py`) — onboarding
    # must never recreate it, or a one-shot migration would be undone by the
    # next onboarding run. CAMELS historical_forcing rows are still stored
    # (Step 4) as the validation reference + audit trail; only the
    # station_weather_sources BINDING for camels-ch is skipped here.
    for station_id, forcing in forcing_by_station.items():
        if station_id not in resolved_station_ids or not forcing:
            continue
        try:
            from sapphire_flow.types.station import StationWeatherSource

            source_name = forcing[0].source  # e.g. "camels-ch"
            if source_name != "camels-ch":
                ws = StationWeatherSource(
                    station_id=station_id,
                    nwp_source=source_name,
                    extraction_type=SpatialRepresentation.POINT,
                    status=WeatherSourceStatus.ACTIVE,
                    role=WeatherSourceRole.REANALYSIS,
                )
                station_store.store_weather_source(ws)

            # M3: bind non-weather river stations to the operational ICON forcing
            # path (icon_ch2_eps / BASIN_AVERAGE) regardless of the (retired)
            # camels-ch / POINT reanalysis binding. Weather stations are
            # forcing SOURCES, not forecast targets, so they get no ICON
            # binding.
            station = station_store.fetch_station(station_id)
            if station is not None and station.station_kind != StationKind.WEATHER:
                station_store.store_weather_source(
                    StationWeatherSource(
                        station_id=station_id,
                        nwp_source="icon_ch2_eps",
                        extraction_type=SpatialRepresentation.BASIN_AVERAGE,
                        status=WeatherSourceStatus.ACTIVE,
                        role=WeatherSourceRole.FORECAST,
                    )
                )
        except Exception as exc:
            log.warning(
                "weather_source_store_error",
                station_id=str(station_id),
                error=str(exc),
            )

    # Step 4c: MeteoSwiss reanalysis binding (Plan 115b2 §2B) for every
    # eligible station resolved this run (§3D — valid basin polygon; not
    # limited to stations with CAMELS forcing, unlike Step 4b), followed by a
    # per-station backfill-or-hold (§2C). A binding alone gives a station ZERO
    # rows — the same class of bug this plan exists to end — so the held-out
    # set computed here withholds a MeteoSwiss-eligible station from model
    # assignment (Step 6), training (Step 7), and OPERATIONAL promotion (Step 8)
    # until its backfill has landed at least one row.
    from sapphire_flow.services.reanalysis_backfill import (
        eligible_meteoswiss_configs,
        run_backfill,
    )

    resolved_stations = [
        station_by_id[sid] for sid in resolved_station_ids if sid in station_by_id
    ]
    meteoswiss_configs = eligible_meteoswiss_configs(resolved_stations, basin_store)
    meteoswiss_eligible_ids = {c.station_id for c in meteoswiss_configs}
    meteoswiss_backfilled: set[StationId] = set()
    for ws in meteoswiss_configs:
        try:
            station_store.store_weather_source(ws)
        except Exception as exc:
            errors.append(
                f"Failed to store MeteoSwiss weather source for {ws.station_id}: {exc}"
            )
            log.error(
                "meteoswiss_binding_error",
                station_id=str(ws.station_id),
                error=str(exc),
            )

    # The backfill fetch only runs when a factory is wired in (production
    # onboarding always supplies one via scripts/onboard.py + the deployed
    # flow; unit tests that pass no factory get Step 4c's binding write only —
    # matching how model_store/forcing_source already gate their own optional
    # steps in this same function).
    #
    # BLOCKER (ordering): the adapter is built HERE — AFTER Step 1 stored the
    # basins and Step 2 stored the stations — never before. The production
    # adapter snapshots the per-station basin map at construction, so building
    # it earlier would leave a genuinely NEW station's basin absent from that
    # snapshot and its per-station backfill would silently fetch nothing.
    if reanalysis_adapter_factory is not None and meteoswiss_configs:
        reanalysis_adapter = reanalysis_adapter_factory()
        try:
            backfill_result = run_backfill(
                adapter=reanalysis_adapter,
                forcing_store=forcing_store,
                station_configs=meteoswiss_configs,
            )
            log.info(
                "onboarding.meteoswiss_backfill_complete",
                stations=backfill_result.stations,
                rows_written=backfill_result.rows_written,
                chunks_processed=backfill_result.chunks_processed,
                chunks_skipped=backfill_result.chunks_skipped,
            )
        except Exception as exc:
            errors.append(f"MeteoSwiss backfill failed: {exc}")
            log.error("meteoswiss_backfill_error", error=str(exc))
        for ws in meteoswiss_configs:
            sources = forcing_store.fetch_available_sources(ws.station_id)
            if any(s.startswith("meteoswiss_") for s in sources):
                meteoswiss_backfilled.add(ws.station_id)

    # Plan 115b2 §2C: a held-out station is NOT operational OR trainable. The
    # hold requirement (``require_meteoswiss_backfill``) is DELIBERATELY
    # decoupled from whether the fetch actually ran — the production
    # ``--skip-meteoswiss-backfill`` path writes the binding but runs no fetch,
    # yet must still HOLD every eligible station out (never promote a live
    # binding with zero forcing rows). When the requirement is off (fake-store
    # unit tests) the held-out set is empty and nothing is withheld.
    held_out_ids: set[StationId] = set()
    if require_meteoswiss_backfill:
        held_out_ids = meteoswiss_eligible_ids - meteoswiss_backfilled
        for sid in sorted(held_out_ids, key=str):
            log.warning(
                "onboarding.station_held_out_meteoswiss_backfill",
                station_id=str(sid),
            )

    # Step 5: Run QC (per station, using the station's target parameter)
    checker = Stage1QualityChecker()
    qc_obs_store = obs_store.qc_context_reader()
    for station_id in resolved_station_ids:
        parameter = station_target.get(station_id)
        if parameter is None:
            log.warning("station_no_forecast_targets", station_id=str(station_id))
            continue
        try:
            raw_obs = qc_obs_store.fetch_observations(
                station_id, parameter, start_utc, end_utc
            )
            if not raw_obs:
                continue
            station = station_by_id.get(station_id)
            if station is None:
                raise ConfigurationError(
                    f"missing station network mapping for station {station_id}"
                )
            datum = (
                station.water_level_datum_masl if parameter == "water_level" else None
            )
            qc_obs = shift_observations_for_water_level_datum(
                raw_obs,
                parameter=parameter,
                datum=datum,
            )
            flags = checker.check(
                qc_obs,
                qc_rules,
                overrides=[],
                baselines=[],
                station_networks={station_id: station.network},
                skipped_rule_ids=obs_skipped_rules(parameter, datum),
            )
            flags = add_observation_datum_details(
                flags,
                raw_observations=raw_obs,
                shifted_observations=qc_obs,
                parameter=parameter,
                datum=datum,
            )
            qc_rule_version = obs_qc_rule_version(parameter, datum)
            # Plan 272 D5, stated rather than overlooked: this is the SECOND
            # fail-open call site, and it deliberately gets NO zero-rule
            # marking. `aggregate_qc_status([])` still yields QC_PASSED here.
            # The marking lives in the ingest flow, not in `check`, so a caller
            # that is not that flow gets none; and onboarding's window is
            # historical and wide, so the daily rules do resolve. Known
            # limitation, not an oversight — see the plan before "fixing" it.
            updates = [
                (obs, aggregate_qc_status(flags[obs.id]), flags[obs.id])
                for obs in raw_obs
                if obs.qc_status is QcStatus.RAW
            ]
            if not qc_obs_store.update_qc_batch_if_current(
                updates,
                qc_rule_version=qc_rule_version,
            ):
                log.info("onboarding.qc_stale_evaluation", count=len(updates))
                continue
            for _, status, _ in updates:
                if status == QcStatus.QC_PASSED:
                    observations_qc_passed += 1
                elif status == QcStatus.QC_FAILED:
                    observations_qc_failed += 1
                elif status == QcStatus.QC_SUSPECT:
                    observations_qc_suspect += 1
            log.debug(
                "qc_complete",
                station_id=str(station_id),
                parameter=parameter,
                count=len(raw_obs),
            )
        except ConfigurationError:
            raise
        except Exception as exc:
            msg = f"QC failed for station {station_id}: {exc}"
            log.error("qc_error", station_id=str(station_id), error=str(exc))
            errors.append(msg)

    # Step 5b: Compute climatological baselines (per station's target parameter)
    for station_id in resolved_station_ids:
        parameter = station_target.get(station_id)
        if parameter is None:
            log.warning("station_no_forecast_targets", station_id=str(station_id))
            continue
        try:
            qc_passed = obs_store.fetch_observations(
                station_id,
                parameter,
                start_utc,
                end_utc,
                qc_status=QcStatus.QC_PASSED,
            )
            station = station_by_id.get(station_id)
            datum = (
                station.water_level_datum_masl
                if station is not None and parameter == "water_level"
                else None
            )
            if parameter == "water_level" and datum is None:
                log.info(
                    "baselines_skipped_missing_water_level_datum",
                    station_id=str(station_id),
                    parameter=parameter,
                )
                continue
            baseline_obs = shift_observations_for_water_level_datum(
                qc_passed,
                parameter=parameter,
                datum=datum,
            )
            clim = compute_clim_baselines(baseline_obs, station_id, parameter)
            if clim:
                baseline_store.store_baselines(clim)
                baselines_computed += len(clim)
                log.debug(
                    "baselines_computed",
                    station_id=str(station_id),
                    parameter=parameter,
                    count=len(clim),
                )
        except Exception as exc:
            msg = f"Baseline computation failed for station {station_id}: {exc}"
            log.error("baseline_error", station_id=str(station_id), error=str(exc))
            errors.append(msg)

    # Step 5c: Compute flow regimes (per station's target parameter)
    for station_id in resolved_station_ids:
        parameter = station_target.get(station_id)
        if parameter is None:
            log.warning("station_no_forecast_targets", station_id=str(station_id))
            continue
        try:
            qc_passed = obs_store.fetch_observations(
                station_id,
                parameter,
                start_utc,
                end_utc,
                qc_status=QcStatus.QC_PASSED,
            )
            regime = compute_flow_regime(qc_passed, station_id, parameter, clock, uuid4)
            if regime is not None:
                flow_regime_store.store_config(regime)
                flow_regimes_computed += 1
                log.debug(
                    "flow_regime_computed",
                    station_id=str(station_id),
                    parameter=parameter,
                )
        except Exception as exc:
            msg = f"Flow regime computation failed for station {station_id}: {exc}"
            log.error("flow_regime_error", station_id=str(station_id), error=str(exc))
            errors.append(msg)

    # Step 6: Configure model assignments
    # Skipped if model infrastructure not wired
    discovered: dict[ModelId, ForecastModel] = {}
    if model_store is not None:
        from sapphire_flow.services.model_onboarding import (
            create_station_assignment,
            resolve_synthetic_time_step,
        )
        from sapphire_flow.services.model_registry import (
            discover_models,
            register_models,
        )

        discovered = discover_models(config=deployment_config)
        if discovered:
            register_models(discovered, model_store, clock)
        for station_id in resolved_station_ids:
            # Plan 115b2 §2C: a held-out station is not trainable — skip model
            # assignment for it too (not only OPERATIONAL promotion at Step 8).
            if station_id in held_out_ids:
                continue
            station = station_store.fetch_station(station_id)
            if station is None or station.station_kind == StationKind.WEATHER:
                continue
            from sapphire_flow.config.deployment import DEFAULT_PRIORITY
            from sapphire_flow.types.ids import (
                FALLBACK_ASSIGNMENT_PRIORITIES,
                FALLBACK_MODEL_IDS,
            )

            for model_id, model in discovered.items():
                if model.artifact_scope == ArtifactScope.GROUP:
                    continue
                try:
                    time_step = resolve_synthetic_time_step(
                        model.data_requirements,
                        context=f"model assignment for {model_id}",
                    )
                    if deployment_config is not None:
                        priority = deployment_config.assignment_priority_for_model(
                            model_id
                        )
                    elif model_id in FALLBACK_MODEL_IDS:
                        priority = FALLBACK_ASSIGNMENT_PRIORITIES[model_id]
                    else:
                        priority = DEFAULT_PRIORITY
                    # Plan 147 Slice E: the assignment write + its
                    # MODEL_ASSIGNED audit row run in ONE real transaction
                    # (production `audited_writer`) so a failed audit insert
                    # rolls the assignment back. The batch is authorized
                    # against its single tenant up front
                    # (`onboard_from_camelsch`), so this never rejects; None →
                    # direct AUTOCOMMIT path (fake-store unit tests). Each
                    # station's assignment is its own txn — the batch keeps its
                    # partial-progress-on-failure behavior.
                    if audited_writer is None or audit_log_store is None:
                        create_station_assignment(
                            station_id=station_id,
                            model_id=model_id,
                            time_step=time_step,
                            priority=priority,
                            station_store=station_store,
                            clock=clock,
                            principal=principal,
                            audit_log_store=audit_log_store,
                        )
                    else:
                        # Inside the atomic txn the internal tenant check is
                        # RAISE-ONLY (no rejection row into a rollback-able txn —
                        # residual BLOCKER 3).
                        with audited_writer.transaction() as _stores:
                            create_station_assignment(
                                station_id=station_id,
                                model_id=model_id,
                                time_step=time_step,
                                priority=priority,
                                station_store=cast(
                                    "StationStore", _stores["station_store"]
                                ),
                                clock=clock,
                                principal=principal,
                                audit_log_store=cast(
                                    "AuditLogStore | None", _stores["audit_log_store"]
                                ),
                                audit_rejection=False,
                            )
                    model_assignments_created += 1
                except TenantIsolationError:
                    # Fail-loud: a defensive TOCTOU isolation rejection in the
                    # assignment txn must propagate, never be swallowed into
                    # `errors` (Plan 147 Slice E). Unreachable given the
                    # batch's loop-top pre-authorization; defense-in-depth.
                    raise
                except Exception as exc:
                    errors.append(
                        f"Model assignment failed for {station_id}/{model_id}: {exc}"
                    )
                    log.error(
                        "onboarding.assignment_error",
                        station_id=str(station_id),
                        error=str(exc),
                    )

    # Step 7: Trigger training via onboard_model service
    # Skipped if artifact_store or forcing_source is None
    if (
        model_store is not None
        and artifact_store is not None
        and group_store is not None
        and hindcast_store is not None
        and skill_store is not None
        and forcing_source is not None
        and deployment_config is not None
    ):
        from sapphire_flow.config.deployment import DEFAULT_PRIORITY
        from sapphire_flow.services.model_onboarding import (
            determine_onboarding_scope,
            onboard_model,
            resolve_synthetic_time_step,
        )

        if not discovered:
            from sapphire_flow.services.model_registry import discover_models

            discovered = discover_models(config=deployment_config)

        # Plan 115b2 §2C: a held-out station is not trainable — exclude it from
        # the training scope alongside weather stations.
        # Plan 115b2 §2C: a held-out station is not trainable — exclude it from
        # the training scope alongside weather stations.
        non_weather_ids = frozenset(
            sid
            for sid in resolved_station_ids
            if sid not in held_out_ids
            and (s := station_store.fetch_station(sid)) is not None
            and s.station_kind != StationKind.WEATHER
        )
        for model_id, model in discovered.items():
            if model.artifact_scope == ArtifactScope.GROUP:
                continue
            if not non_weather_ids:
                continue
            all_have_active = all(
                artifact_store.fetch_active_artifact_for_station(sid, model_id)
                is not None
                for sid in non_weather_ids
            )
            if all_have_active:
                log.debug(
                    "onboarding.training_skipped",
                    model_id=str(model_id),
                    reason="all_stations_have_active_artifact",
                )
                continue
            try:
                if hindcast_days is not None and hindcast_days < 1:
                    raise ValueError(f"hindcast_days must be >= 1, got {hindcast_days}")

                if hindcast_days is not None:
                    from datetime import timedelta

                    hindcast_start = ensure_utc(
                        max(start_utc, end_utc - timedelta(days=hindcast_days))
                    )
                else:
                    hindcast_start = start_utc

                narrowed = hindcast_start > start_utc
                if narrowed:
                    log.warning(
                        "hindcast.period_narrowed",
                        hindcast_start=str(hindcast_start),
                        hindcast_end=str(end_utc),
                        hindcast_days=(end_utc - hindcast_start).days,
                        note="model trains AND evaluates on narrowed window — "
                        "skill scores not comparable to full-period training",
                    )
                elif hindcast_days is not None:
                    log.info(
                        "hindcast.period_unchanged",
                        hindcast_start=str(hindcast_start),
                        hindcast_end=str(end_utc),
                        hindcast_days_requested=hindcast_days,
                        actual_days=(end_utc - start_utc).days,
                        note="hindcast_days exceeds data range — full period",
                    )
                else:
                    log.info(
                        "hindcast.period_resolved",
                        hindcast_start=str(hindcast_start),
                        hindcast_end=str(end_utc),
                        hindcast_days=(end_utc - hindcast_start).days,
                    )

                time_step = resolve_synthetic_time_step(
                    model.data_requirements,
                    context=f"training scope for {model_id}",
                )
                units = determine_onboarding_scope(
                    model_id=model_id,
                    model=model,
                    station_ids=non_weather_ids,
                    group_ids=None,
                    station_store=station_store,
                    group_store=group_store,
                    training_period_start=hindcast_start,
                    training_period_end=end_utc,
                    time_step=time_step,
                )
                # Resolve the SAME config-driven priority Step 6 uses, so the
                # assignment written on artifact promotion does not regress to the
                # default 0 (Plan 089). The Step 7 guard ensures deployment_config
                # is not None; DEFAULT_PRIORITY is a belt-and-suspenders fallback.
                if deployment_config is not None:
                    priority = deployment_config.assignment_priority_for_model(model_id)
                elif model_id in FALLBACK_MODEL_IDS:
                    priority = FALLBACK_ASSIGNMENT_PRIORITIES[model_id]
                else:
                    priority = DEFAULT_PRIORITY
                result_mo = onboard_model(
                    model_id=model_id,
                    model=model,
                    units=units,
                    model_store=model_store,
                    station_store=station_store,
                    group_store=group_store,
                    artifact_store=artifact_store,
                    obs_store=obs_store,
                    basin_store=basin_store,
                    hindcast_store=hindcast_store,
                    skill_store=skill_store,
                    flow_regime_store=flow_regime_store,
                    forcing_source=forcing_source,
                    config=deployment_config,
                    clock=clock,
                    rng=_random.Random(42),
                    assignment_priority=priority,
                    skip_smoke_test=True,
                    run_hindcast_fn=_make_hindcast_fn(),
                    compute_skill_fn=_make_skill_fn(station_store),
                    parameter_store=parameter_store,
                    lineage_writer=lineage_writer,
                    principal=principal,
                    audit_log_store=audit_log_store,
                    audited_writer=audited_writer,
                )
                models_trained += result_mo.promoted_count()
            except TenantIsolationError:
                # Fail-loud: a cross-tenant rejection from onboard_model must
                # propagate, never be swallowed into `errors` (BLOCKER 3).
                raise
            except Exception as exc:
                errors.append(f"Training failed for model {model_id}: {exc}")
                log.error(
                    "onboarding.training_error",
                    model_id=str(model_id),
                    error=str(exc),
                )

    # Step 8: Mark stations operational
    # Weather stations: operational after QC (steps 1-5 complete).
    # Non-weather stations are promoted only once the guaranteed floor exists.
    for station_id in resolved_station_ids:
        station = station_store.fetch_station(station_id)
        if station is None:
            continue
        # Plan 115b2 §2C: a MeteoSwiss-eligible station is held out of
        # promotion until its per-station backfill has landed at least one
        # row — never promoted with a live binding and zero forcing data. The
        # held-out set was computed right after Step 4c (and already excluded
        # this station from Steps 6/7); enforce it here as the final gate.
        if station_id in held_out_ids:
            errors.append(
                f"Cannot mark station {station_id} operational: MeteoSwiss "
                "reanalysis binding exists but the per-station backfill "
                "produced zero rows (Plan 115b2 §2C — held out)"
            )
            continue
        if station.station_kind == StationKind.WEATHER:
            try:
                station_store.update_station_status(
                    station_id, StationStatus.OPERATIONAL
                )
                stations_marked_operational += 1
            except Exception as exc:
                errors.append(
                    f"Failed to mark weather station {station_id} operational: {exc}"
                )
        elif artifact_store is not None:
            active_floor = artifact_store.fetch_artifacts_by_status(
                model_id=CLIMATOLOGY_FALLBACK_MODEL_ID,
                status=ModelArtifactStatus.ACTIVE,
                station_id=station_id,
            )
            if active_floor:
                try:
                    station_store.update_station_status(
                        station_id, StationStatus.OPERATIONAL
                    )
                    stations_marked_operational += 1
                    log.info(
                        "onboarding.station_operational", station_id=str(station_id)
                    )
                except Exception as exc:
                    errors.append(
                        f"Failed to mark station {station_id} operational: {exc}"
                    )
            else:
                errors.append(
                    "Cannot mark station "
                    f"{station_id} operational: missing active "
                    f"{CLIMATOLOGY_FALLBACK_MODEL_ID} floor artifact"
                )
                log.warning(
                    "onboarding.station_missing_climatology_floor",
                    station_id=str(station_id),
                    model_id=str(CLIMATOLOGY_FALLBACK_MODEL_ID),
                )

    return OnboardingResult(
        stations_created=stations_created,
        stations_skipped=stations_skipped,
        basins_created=basins_created,
        basins_skipped=basins_skipped,
        observations_imported=observations_imported,
        forcing_records_imported=forcing_records_imported,
        observations_qc_passed=observations_qc_passed,
        observations_qc_failed=observations_qc_failed,
        observations_qc_suspect=observations_qc_suspect,
        baselines_computed=baselines_computed,
        flow_regimes_computed=flow_regimes_computed,
        errors=errors,
        model_assignments_created=model_assignments_created,
        models_trained=models_trained,
        stations_marked_operational=stations_marked_operational,
        stations_updated=stations_updated,
    )


def onboard_from_camelsch(
    data_dir: Path | str,
    basin_store: BasinStore,
    station_store: StationStore,
    obs_store: ObservationStore,
    forcing_store: HistoricalForcingStore,
    baseline_store: ClimBaselineStore,
    flow_regime_store: FlowRegimeConfigStore,
    qc_rules: QcRuleSet,
    clock: Callable[[], UtcDatetime],
    basin_ids: list[str] | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    model_store: ModelStore | None = None,
    artifact_store: ModelArtifactStore | None = None,
    group_store: StationGroupStore | None = None,
    hindcast_store: HindcastStore | None = None,
    skill_store: SkillStore | None = None,
    forcing_source: WeatherReanalysisSource | None = None,
    deployment_config: DeploymentConfig | None = None,
    hindcast_days: int | None = None,
    parameter_store: ParameterStore | None = None,
    water_level_datums_masl: dict[str, float] | None = None,
    water_level_units: dict[str, str] | None = None,
    reanalysis_adapter_factory: Callable[[], MeteoSwissBackfillAdapter] | None = None,
    require_meteoswiss_backfill: bool = False,
    formula_store: FormulaStore | None = None,
    calculated_specs: Sequence[CalculatedStationSpec] = (),
    lineage_writer: object = None,
    tenant_store: TenantStore | None = None,
    tenant_code: str = DEFAULT_TENANT_CODE,
    principal: WritePrincipal | None = None,
    audit_log_store: AuditLogStore | None = None,
    audited_writer: AuditedWriter | None = None,
    threshold_importer: Callable[[StationConfig], None] | None = None,
) -> OnboardingResult:
    from sapphire_flow.adapters.camelsch_adapter import (
        load_forcing,
        load_observations,
        load_stations,
    )

    # Plan 147 Slice A boundary: resolve the config tenant CODE to a TenantId
    # ONCE, here, before any data is loaded — an unknown code fails fast with a
    # ConfigurationError instead of silently defaulting to Swiss. Production
    # callers (flows.onboard / scripts.onboard) always pass a tenant_store; when
    # absent (unit contexts that bypass the DB), the single-tenant Swiss default
    # applies — no production path reaches that branch.
    tenant_id = (
        resolve_tenant_code(tenant_store, tenant_code)
        if tenant_store is not None
        else DEFAULT_TENANT_ID
    )

    # Plan 147 Slice E (G3/G6): the ENTIRE batch resolves to one tenant_id
    # above, so a single guard here covers every station this call would
    # store — checked BEFORE any data is loaded (no domain change on
    # rejection). principal=None (back-compat, no enforcement) only in
    # test/replay wiring; every production flow entrypoint threads a real
    # principal.
    if principal is not None and principal.tenant_id is not None:
        from sapphire_flow.services.write_principal import enforce_tenant_isolation

        enforce_tenant_isolation(
            principal=principal,
            target_tenant_id=tenant_id,
            audit_log_store=audit_log_store,
            event_type=AuditEventType.STATION_ONBOARDED,
            target_type="onboarding_run",
            target_id=tenant_code,
            detail={"basin_ids": basin_ids},
            now=clock(),
        )

    start_utc = (
        ensure_utc(datetime.fromisoformat(start_date).replace(tzinfo=UTC))
        if start_date
        else _WIDE_START
    )
    end_utc = (
        ensure_utc(datetime.fromisoformat(end_date).replace(tzinfo=UTC))
        if end_date
        else _WIDE_END
    )

    log.info(
        "onboarding_started",
        data_dir=str(data_dir),
        basin_ids=basin_ids,
        start_date=start_date,
        end_date=end_date,
    )

    stations, basins = load_stations(
        data_dir,
        clock,
        basin_ids,
        water_level_datums_masl=water_level_datums_masl,
        water_level_units=water_level_units,
        tenant_id=tenant_id,
    )

    station_map: dict[str, StationId] = {}
    for s in stations:
        existing = station_store.fetch_station_by_code(s.code, s.network)
        station_map[s.code] = existing.id if existing is not None else s.id

    obs_by_station = load_observations(
        data_dir, station_map, clock, start_date, end_date
    )
    forcing_by_station = load_forcing(data_dir, station_map, start_date, end_date)

    result = _run_onboarding(
        stations=stations,
        basins=basins,
        obs_by_station=obs_by_station,
        forcing_by_station=forcing_by_station,
        basin_store=basin_store,
        station_store=station_store,
        obs_store=obs_store,
        forcing_store=forcing_store,
        baseline_store=baseline_store,
        flow_regime_store=flow_regime_store,
        qc_rules=qc_rules,
        clock=clock,
        start_utc=start_utc,
        end_utc=end_utc,
        model_store=model_store,
        artifact_store=artifact_store,
        group_store=group_store,
        hindcast_store=hindcast_store,
        skill_store=skill_store,
        forcing_source=forcing_source,
        deployment_config=deployment_config,
        hindcast_days=hindcast_days,
        parameter_store=parameter_store,
        reanalysis_adapter_factory=reanalysis_adapter_factory,
        require_meteoswiss_backfill=require_meteoswiss_backfill,
        formula_store=formula_store,
        calculated_specs=calculated_specs,
        lineage_writer=lineage_writer,
        tenant_id=tenant_id,
        principal=principal,
        audit_log_store=audit_log_store,
        audited_writer=audited_writer,
        threshold_importer=threshold_importer,
    )

    # Plan 147 Slice E (MAJOR 4): STATION_ONBOARDED is now emitted PER STATION,
    # atomically with that station's row write inside `_run_onboarding`
    # (`_write_station_with_audit`). The old single, post-batch, AUTOCOMMIT
    # batch-summary audit row is dropped — it was best-effort and not paired
    # with any single mutation. The batch totals remain observable via the
    # structlog line below (non-audited).
    log.info(
        "onboarding_complete",
        stations_created=result.stations_created,
        stations_skipped=result.stations_skipped,
        stations_updated=result.stations_updated,
        observations_imported=result.observations_imported,
        errors=len(result.errors),
    )
    return result
