import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from sapphire_flow.store.forecast_period_codec import (
    ForecastPeriodPayload,
    parse_forecast_period,
)
from sapphire_flow.store.hindcast_period_codec import (
    HistoricalSourcePayload,
    parse_source_periods,
    source_periods_content,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.hindcast_inputs import HistoricalAvailabilityPolicy
from sapphire_flow.types.skill import SkillEvaluationContext
from sapphire_flow.types.skill_evaluation import (
    EvaluationInputPurpose,
    EvaluationKnowledge,
    EvaluationReference,
    ReferenceSupport,
    SkillEvaluation,
)

SKILL_PERIOD_FIELDS = (
    "period_definition",
    "reference_period_definition",
    "reference_displacement_seconds",
    "input_availability_policy",
    "source_periods",
    "source_periods_sha256",
    "evaluation_descriptor",
    "evaluation_key",
)

# Older readers reject persisted windows that cross this date.
LEGACY_PUBLISHED_ARCHIVE_BOUNDARY = ensure_utc(datetime(2020, 1, 1, tzinfo=UTC))


class SkillEvaluationPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: datetime
    end: datetime
    reference: EvaluationReference
    input_purpose: EvaluationInputPurpose
    knowledge: EvaluationKnowledge
    support: ReferenceSupport
    source_availability: HistoricalAvailabilityPolicy | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    reference_knowledge: EvaluationKnowledge | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    reference_time: datetime | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    event_scope_sha256: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda value: value is None
    )

    def to_domain(self) -> SkillEvaluation:
        return SkillEvaluation(
            start=ensure_utc(self.start),
            end=ensure_utc(self.end),
            reference=self.reference,
            input_purpose=self.input_purpose,
            knowledge=self.knowledge,
            support=self.support,
            source_availability=self.source_availability,
            reference_knowledge=self.reference_knowledge,
            reference_time=ensure_utc(self.reference_time)
            if self.reference_time is not None
            else None,
            event_scope_sha256=self.event_scope_sha256,
        )


class SkillPeriodPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period_definition: ForecastPeriodPayload
    reference_period_definition: ForecastPeriodPayload
    reference_displacement_seconds: int = Field(strict=True)
    input_availability_policy: Literal["recorded_only", "retrospective_closure"]
    source_periods: tuple[HistoricalSourcePayload, ...] = Field(min_length=1)
    source_periods_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    evaluation_descriptor: SkillEvaluationPayload | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    evaluation_key: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda value: value is None
    )

    @classmethod
    def from_domain(
        cls, context: SkillEvaluationContext | None
    ) -> "SkillPeriodPayload | None":
        return (
            cls.model_validate(evaluation_context_content(context))
            if context is not None
            else None
        )


def parse_evaluation_context(
    row: Mapping[str, object],
) -> SkillEvaluationContext | None:
    value = {name: row.get(name) for name in SKILL_PERIOD_FIELDS}
    if all(item is None for item in value.values()):
        return None
    payload = SkillPeriodPayload.model_validate(value)
    forecast = parse_forecast_period(payload.period_definition.model_dump())
    reference = parse_forecast_period(payload.reference_period_definition.model_dump())
    assert forecast is not None and reference is not None
    sources = parse_source_periods(
        [item.model_dump() for item in payload.source_periods]
    )
    if _source_digest(source_periods_content(sources)) != payload.source_periods_sha256:
        raise ValueError("evaluation native source digest mismatch")
    evaluation = (
        payload.evaluation_descriptor.to_domain()
        if payload.evaluation_descriptor
        else None
    )
    if (evaluation.key if evaluation else None) != payload.evaluation_key:
        raise ValueError("evaluation descriptor digest mismatch")
    return SkillEvaluationContext(
        forecast_period=forecast,
        reference_period=reference,
        reference_displacement=timedelta(
            seconds=payload.reference_displacement_seconds
        ),
        input_availability_policy=HistoricalAvailabilityPolicy(
            payload.input_availability_policy
        ),
        source_periods=sources,
        evaluation=evaluation,
    )


def _source_digest(content: list[dict[str, object]]) -> str:
    return hashlib.sha256(
        json.dumps(content, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def evaluation_context_content(
    context: SkillEvaluationContext | None,
) -> dict[str, object]:
    if context is None:
        return {
            str(name): None
            for name in SKILL_PERIOD_FIELDS
            if name not in ("evaluation_descriptor", "evaluation_key")
        }
    sources = source_periods_content(context.source_periods)
    return {
        "period_definition": context.forecast_period.content,
        "reference_period_definition": context.reference_period.content,
        "reference_displacement_seconds": int(
            context.reference_displacement.total_seconds()
        ),
        "input_availability_policy": context.input_availability_policy.value,
        "source_periods": sources,
        "source_periods_sha256": _source_digest(sources),
        **(
            {
                "evaluation_descriptor": context.evaluation.content,
                "evaluation_key": context.evaluation.key,
            }
            if context.evaluation is not None
            else {}
        ),
    }


def evaluation_contexts_content(
    contexts: tuple[SkillEvaluationContext, ...],
) -> list[dict[str, object]] | None:
    if not contexts:
        return None
    unique = {
        json.dumps(evaluation_context_content(item), sort_keys=True): item
        for item in contexts
    }
    return [evaluation_context_content(unique[key]) for key in sorted(unique)]
