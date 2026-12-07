from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING, Literal, TypedDict, cast
from uuid import NAMESPACE_URL, UUID, uuid5

from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.services.skill.service import store_skill_results_or_raise
from sapphire_flow.store.skill_period_codec import (
    LEGACY_PUBLISHED_ARCHIVE_BOUNDARY,
    evaluation_context_content,
    parse_evaluation_context,
)
from sapphire_flow.store.skill_store import PgSkillStore
from sapphire_flow.store.threshold_event_codec import ThresholdEventEvaluationPayload
from sapphire_flow.types.enums import ForcingType, SkillFreshness, SkillSource
from sapphire_flow.types.ids import ArtifactId, ModelId, StationId
from sapphire_flow.types.rating_reference import canonical_content, content_digest
from sapphire_flow.types.skill import SkillDiagram, SkillScore

if TYPE_CHECKING:
    from collections import Counter
    from collections.abc import Mapping

    import sqlalchemy as sa

    from sapphire_flow.services.skill.threshold_comparison import ThresholdComparison
    from sapphire_flow.store.threshold_event_codec import EventReaderCompatibility
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.skill import SkillEvaluationContext

_EVENT_COMPUTATION_VERSION = 5


class ThresholdPreviewRow(TypedDict):
    threshold: str
    lead_seconds: float
    exclusions: dict[ModelId, Counter[str]]
    score: ThresholdComparison


class _SkillFields(TypedDict):
    station_id: StationId
    model_id: ModelId
    parameter: str
    model_artifact_id: ArtifactId
    skill_source: SkillSource
    computation_version: int
    lead_time_hours: int
    season: None
    flow_regime: None
    flow_regime_config_id: None
    eval_period_start: UtcDatetime
    eval_period_end: UtcDatetime
    created_at: UtcDatetime
    time_step_seconds: int
    phase_offset_seconds: int
    generation_id: UUID
    evaluation_context: SkillEvaluationContext


def publish_threshold_events(
    conn: sa.Connection,
    report: Mapping[str, object],
    compatibility: EventReaderCompatibility,
    now: UtcDatetime,
) -> dict[str, object]:
    if compatibility.verified_at > now:
        raise ConfigurationError(
            "threshold event reader checks must already be complete"
        )
    context = parse_evaluation_context(
        cast("Mapping[str, object]", report["evaluation"])
    )
    if (
        context is None
        or context.evaluation is None
        or context.evaluation.event_scope_sha256 is not None
    ):
        raise ConfigurationError("threshold publication requires an ordinary preview")
    evaluation = context.evaluation
    evaluation.validate_archive_boundary(LEGACY_PUBLISHED_ARCHIVE_BOUNDARY)
    station_id = StationId(cast("UUID", report["station_id"]))
    forcing = cast("ForcingType", report["forcing_type"])
    source = (
        SkillSource.HINDCAST_REANALYSIS
        if forcing is ForcingType.REANALYSIS
        else SkillSource.HINDCAST_NWP_ARCHIVE
    )
    targets = sorted(
        cast("list[dict[str, str]]", report["hindcasts"]),
        key=lambda target: target["model_id"],
    )
    rows = cast("list[ThresholdPreviewRow]", report["threshold_results"])
    scope = "matched_models" if len(targets) > 1 else "full_record"
    comparison_digest = content_digest(
        canonical_content(
            {
                "scope": scope,
                "hindcasts": targets,
                "forcing_type": forcing,
                "issue_start": report["issue_start"],
                "issue_end": report["issue_end"],
                "reference_context": evaluation_context_content(context),
                "reported_thresholds": report["reported_threshold_manifest_sha256"],
                "runoff_threshold": report["runoff_threshold"],
            },
            dataclass_values=True,
        )
    )
    evaluation = replace(evaluation, event_scope_sha256=comparison_digest)
    context = replace(context, evaluation=evaluation)
    result_sha256 = content_digest(canonical_content(report, dataclass_values=True))
    diagnostic = {
        key: value
        for key, value in report.items()
        if key not in {"evaluation", "threshold_results"}
    }
    diagnostic["threshold_results"] = [
        {
            "threshold": row["threshold"],
            "lead_seconds": row["lead_seconds"],
            "exclusions": row["exclusions"],
            "paired_count": row["score"].paired_count,
            "paired_event_count": row["score"].paired_event_count,
            "probabilities": row["score"].probabilities,
            "decisions": row["score"].decisions,
            "undefined_metrics": {
                item.model_id: [
                    name for name, value in item.metrics.items() if value is None
                ]
                for item in row["score"].skills
            },
        }
        for row in rows
    ]
    evidence = ThresholdEventEvaluationPayload.model_validate(
        {
            "station_id": station_id,
            "scope": scope,
            "evaluation": evaluation_context_content(context),
            "result_sha256": result_sha256,
            "compatibility": compatibility,
            "details": json.loads(canonical_content(diagnostic, dataclass_values=True)),
        }
    )
    evidence_sha256 = content_digest(
        canonical_content(evidence.model_dump(mode="json"))
    )

    store = PgSkillStore(conn)
    generations: dict[str, object] = {}
    for target in targets:
        model_id = ModelId(target["model_id"])
        artifact_id = ArtifactId(UUID(target["artifact_id"]))
        generation = uuid5(
            NAMESPACE_URL,
            f"threshold-event:{station_id}:{model_id}:{evaluation.key}:{evidence_sha256}",
        )
        scores: list[SkillScore] = []
        diagrams: list[SkillDiagram] = []
        for row in rows:
            if row["lead_seconds"] % 3600:
                raise ConfigurationError(
                    "stored threshold skill requires whole-hour leads"
                )
            lead = int(row["lead_seconds"] // 3600)
            level = row["threshold"]
            skill = next(
                (entry for entry in row["score"].skills if entry.model_id == model_id),
                None,
            )
            if skill is None:
                continue
            common: _SkillFields = {
                "station_id": station_id,
                "model_id": model_id,
                "parameter": "discharge",
                "model_artifact_id": artifact_id,
                "skill_source": source,
                "computation_version": _EVENT_COMPUTATION_VERSION,
                "lead_time_hours": lead,
                "season": None,
                "flow_regime": None,
                "flow_regime_config_id": None,
                "eval_period_start": evaluation.start,
                "eval_period_end": evaluation.end,
                "created_at": now,
                "time_step_seconds": int(
                    context.forecast_period.grid.step.total_seconds()
                ),
                "phase_offset_seconds": int(
                    context.forecast_period.grid.phase.total_seconds()
                ),
                "generation_id": generation,
                "evaluation_context": context,
            }
            for metric, value in skill.metrics.items():
                if value is None:
                    continue
                samples = (
                    row["score"].probabilities
                    if metric in {"brier", "bss"}
                    else row["score"].decisions
                )
                scores.append(
                    SkillScore(
                        **common,
                        id=uuid5(generation, f"score:{lead}:{level}:{metric}"),
                        forcing_type=forcing,
                        computed_at=now,
                        metric=f"{metric}_{level.replace(':', '_')}",
                        score=value,
                        sample_size=samples.sample_count,
                        freshness=SkillFreshness.CURRENT,
                    )
                )
            for kind, data in (("reliability", skill.reliability), ("roc", skill.roc)):
                if data is not None:
                    diagrams.append(
                        SkillDiagram(
                            **common,
                            id=uuid5(generation, f"diagram:{lead}:{level}:{kind}"),
                            diagram_type=cast("Literal['reliability', 'roc']", kind),
                            threshold_level=level,
                            data=data,
                        )
                    )
        store_skill_results_or_raise(store, generation, scores, diagrams)
        store.publish_generation(
            generation_id=generation,
            station_id=station_id,
            model_id=model_id,
            model_artifact_id=artifact_id,
            parameter="discharge",
            skill_source=source,
            forcing_type=forcing,
            computation_version=_EVENT_COMPUTATION_VERSION,
            published_at=now,
            score_count=len(scores),
            diagram_count=len(diagrams),
            evaluation_contexts=(context,),
            event_threshold_evidence=evidence,
        )
        generations[model_id] = {
            "generation_id": generation,
            "scores": len(scores),
            "diagrams": len(diagrams),
            "availability": "scores_available" if scores else "context_only",
        }
    return {
        "station_id": station_id,
        "evaluation_key": evaluation.key,
        "generations": generations,
    }
