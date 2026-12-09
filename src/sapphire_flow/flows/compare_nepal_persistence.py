from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import structlog
from prefect import flow

from sapphire_flow.config.deployment import load_config
from sapphire_flow.db.engine import create_engine_from_env
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.services.hindcast_verification import (
    declared_observation_lookup,
    evaluation_context,
    verification_sources,
)
from sapphire_flow.services.provisional_station_admission import nepal_se_cmal_roster
from sapphire_flow.services.skill.service import (
    compute_skill_for_station,
    observation_fetch_bounds,
    rebind_generation_id,
    resolve_generation_id,
    store_skill_results_or_raise,
)
from sapphire_flow.store.audit_log_store import PgAuditLogStore
from sapphire_flow.store.flow_regime_config_store import PgFlowRegimeConfigStore
from sapphire_flow.store.hindcast_period_codec import parse_source_periods
from sapphire_flow.store.hindcast_store import PgHindcastStore
from sapphire_flow.store.observation_store import PgObservationStore
from sapphire_flow.store.skill_period_codec import (
    LEGACY_PUBLISHED_ARCHIVE_BOUNDARY,
    SkillEvaluationPayload,
)
from sapphire_flow.store.skill_store import PgSkillStore
from sapphire_flow.store.station_group_store import PgStationGroupStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.tenant_store import PgTenantStore
from sapphire_flow.types.auth import AuditEntry
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import AuditEventType, ForcingType, QcStatus, SkillSource
from sapphire_flow.types.ids import (
    NEPAL_SE_CMAL_MODEL_ID,
    PERSISTENCE_DAILY_GRID_MODEL_ID,
    ArtifactId,
    StationId,
)
from sapphire_flow.types.rating_reference import canonical_content, content_digest
from sapphire_flow.types.skill_evaluation import EvaluationReference

if TYPE_CHECKING:
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.forecast import HindcastForecast

log = structlog.get_logger(__name__)


def pair_complete_daily_hindcasts(
    cmal: list[HindcastForecast], persistence: list[HindcastForecast]
) -> list[tuple[HindcastForecast, HindcastForecast]]:
    if len({row.hindcast_step for row in cmal}) != len(cmal) or len(
        {row.hindcast_step for row in persistence}
    ) != len(persistence):
        raise ConfigurationError("paired hindcasts require unique issue times")
    by_issue = {row.hindcast_step: row for row in persistence}
    pairs = []
    for primary in sorted(cmal, key=lambda row: row.hindcast_step):
        fallback = by_issue.get(primary.hindcast_step)
        if fallback is None:
            continue
        first = primary.ensemble
        second = fallback.ensemble
        if (
            first.period_definition is None
            or first.period_definition != second.period_definition
            or first.forecast_horizon_steps not in (10, 15)
            or second.forecast_horizon_steps != first.forecast_horizon_steps
            or first.issued_at != primary.hindcast_step
            or second.issued_at != fallback.hindcast_step
            or not first.values["value"].is_finite().fill_null(False).all()
            or not second.values["value"].is_finite().fill_null(False).all()
        ):
            continue
        pairs.append((primary, fallback))
    if not pairs:
        raise ConfigurationError("no common complete daily hindcast issues")
    return pairs


@flow(name="compare-nepal-persistence", log_prints=False)
def compare_nepal_persistence_flow(
    station_id: StationId,
    cmal_artifact_id: ArtifactId,
    cmal_run_id: UUID,
    persistence_artifact_id: ArtifactId,
    persistence_run_id: UUID,
    evaluation_descriptor: dict[str, str],
    source_periods: list[dict[str, object]],
    reference_displacement_seconds: int,
    config_path: str,
    archive_boundary: UtcDatetime | None = None,
) -> dict[str, object]:
    """Score one gauge and publish the paired generations in one transaction."""
    evaluation = SkillEvaluationPayload.model_validate(
        evaluation_descriptor
    ).to_domain()
    evaluation.validate_archive_boundary(archive_boundary)
    evaluation.validate_archive_boundary(LEGACY_PUBLISHED_ARCHIVE_BOUNDARY)
    if evaluation.reference is not EvaluationReference.ORDINARY:
        raise ConfigurationError(
            "Nepal historical comparison requires ordinary discharge"
        )
    if evaluation.end - evaluation.start > timedelta(days=7 * 366):
        raise ConfigurationError("Nepal comparison is limited to seven years per gauge")
    config = load_config(config_path)
    if not config.enable_skill_generations:
        raise ConfigurationError("paired comparison requires enabled skill generations")
    sources = parse_source_periods(source_periods)
    displacement = timedelta(seconds=reference_displacement_seconds)
    now = ensure_utc(datetime.now(UTC))
    targets = (
        (NEPAL_SE_CMAL_MODEL_ID, cmal_artifact_id, cmal_run_id),
        (PERSISTENCE_DAILY_GRID_MODEL_ID, persistence_artifact_id, persistence_run_id),
    )
    engine = create_engine_from_env()
    try:
        with (
            engine.connect().execution_options(
                isolation_level="REPEATABLE READ"
            ) as conn,
            conn.begin(),
        ):
            stations = PgStationStore(conn)
            station = stations.fetch_station(station_id)
            tenant_id, roster = nepal_se_cmal_roster(
                PgTenantStore(conn), PgStationGroupStore(conn)
            )
            if (
                station is None
                or station_id not in roster
                or station.tenant_id != tenant_id
                or station.network != "dhm"
            ):
                raise ConfigurationError("Nepal comparison requires a CHWRR DHM gauge")

            hindcast_store = PgHindcastStore(conn)
            runs = []
            for model_id, artifact_id, run_id in targets:
                rows = hindcast_store.fetch_hindcasts(
                    station_id,
                    model_id,
                    evaluation.start,
                    evaluation.end,
                    forcing_type=ForcingType.REANALYSIS,
                    hindcast_run_id=run_id,
                    parameter="discharge",
                )
                if any(row.model_artifact_id != artifact_id for row in rows):
                    raise ConfigurationError("hindcast run contains another artifact")
                runs.append(rows)
            pairs = pair_complete_daily_hindcasts(runs[0], runs[1])
            matched = [[pair[0] for pair in pairs], [pair[1] for pair in pairs]]
            context = evaluation_context(matched[0], displacement, sources)
            reference_sources = verification_sources(matched[0], sources)
            fallback_context = evaluation_context(matched[1], displacement, sources)
            if (
                context is None
                or fallback_context is None
                or context.forecast_period != fallback_context.forecast_period
                or context.reference_period != fallback_context.reference_period
                or reference_sources != verification_sources(matched[1], sources)
            ):
                raise ConfigurationError(
                    "paired runs require the same qualified reference"
                )
            start, end = observation_fetch_bounds(
                matched[0], reference_displacement=displacement, source_periods=sources
            )
            observations = PgObservationStore(conn).fetch_observations(
                station_id,
                "discharge",
                start,
                end,
                qc_status=QcStatus.QC_PASSED,
            )
            reference_values = declared_observation_lookup(
                observations, sources=reference_sources, context=context, now=now
            )
            sample_counts: dict[int, int] = {}
            sample_rows: list[tuple[UtcDatetime, UtcDatetime, float]] = []
            for primary, _ in pairs:
                for stamp in primary.ensemble.values["valid_time"].unique().sort():
                    if stamp not in reference_values or not evaluation.contains(
                        *(
                            ensure_utc(bound + displacement)
                            for bound in context.forecast_period.bounds(stamp)
                        )
                    ):
                        continue
                    sample_rows.append(
                        (primary.hindcast_step, stamp, reference_values[stamp])
                    )
                    lead = (stamp - primary.hindcast_step) // timedelta(hours=1)
                    sample_counts[lead] = sample_counts.get(lead, 0) + 1
            if not sample_rows:
                raise ConfigurationError("no common QC-passed discharge references")
            digest = content_digest(canonical_content(sample_rows))
            thresholds = stations.fetch_thresholds(station_id)
            regimes = PgFlowRegimeConfigStore(conn).fetch_latest(
                station_id, "discharge"
            )
            skills = PgSkillStore(conn)
            generations: dict[str, str] = {}
            paired_counts: set[tuple[int, int]] | None = None
            for (model_id, artifact_id, run_id), hindcasts in zip(
                targets, matched, strict=True
            ):
                invocation_id = uuid5(
                    NAMESPACE_URL,
                    f"nepal-persistence:{station_id}:{cmal_run_id}:{persistence_run_id}:"
                    f"{run_id}:{digest}",
                )
                scores, diagrams = compute_skill_for_station(
                    station_id,
                    model_id,
                    artifact_id,
                    hindcasts,
                    observations,
                    thresholds,
                    regimes,
                    config.get_season_definitions(),
                    SkillSource.HINDCAST_REANALYSIS,
                    ForcingType.REANALYSIS,
                    lambda: now,
                    uuid4,
                    parameter="discharge",
                    generation_id=invocation_id,
                    reference_displacement=displacement,
                    source_periods=sources,
                    evaluation=evaluation,
                )
                overall = {
                    (score.lead_time_hours, score.sample_size)
                    for score in scores
                    if score.season is None
                    and score.flow_regime is None
                    and score.metric == "mae"
                }
                if (
                    not overall
                    or any(sample_counts.get(lead) != count for lead, count in overall)
                    or (paired_counts is not None and overall != paired_counts)
                ):
                    raise ConfigurationError(
                        "skill scores differ from paired reference support"
                    )
                paired_counts = overall
                generation_id = resolve_generation_id(invocation_id, scores, diagrams)
                scores, diagrams = rebind_generation_id(scores, diagrams, generation_id)
                store_skill_results_or_raise(skills, generation_id, scores, diagrams)
                skills.publish_generation(
                    generation_id=generation_id,
                    station_id=station_id,
                    model_id=model_id,
                    model_artifact_id=artifact_id,
                    parameter="discharge",
                    skill_source=SkillSource.HINDCAST_REANALYSIS,
                    forcing_type=ForcingType.REANALYSIS,
                    computation_version=scores[0].computation_version,
                    published_at=now,
                    score_count=len(scores),
                    diagram_count=len(diagrams),
                    evaluation_contexts=tuple(
                        {
                            score.evaluation_context
                            for score in scores
                            if score.evaluation_context is not None
                        }
                    ),
                )
                generations[str(model_id)] = str(generation_id)
            receipt: dict[str, object] = {
                "station": station.code,
                "sample_digest": digest,
                "samples_by_lead_hours": sample_counts,
                "cmal_artifact_id": str(cmal_artifact_id),
                "cmal_run_id": str(cmal_run_id),
                "persistence_artifact_id": str(persistence_artifact_id),
                "persistence_run_id": str(persistence_run_id),
                "generations": generations,
            }
            PgAuditLogStore(conn).append_entry(
                AuditEntry.system(
                    event_type=AuditEventType.SKILL_COMPARISON_PUBLISHED,
                    target_type="station",
                    target_id=str(station_id),
                    detail=receipt,
                    ip_address=None,
                    created_at=now,
                )
            )
    finally:
        engine.dispose()
    log.info("nepal_persistence.paired_skill_published", **receipt)
    return receipt
