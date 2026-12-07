from typing import Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    model_validator,
)

from sapphire_flow.store.skill_period_codec import (
    SkillPeriodPayload,
    parse_evaluation_context,
)

_DIGEST = r"^[0-9a-f]{64}$"


class EventReaderCompatibility(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[3]
    operator: str = Field(min_length=1)
    verified_at: AwareDatetime
    consumers: dict[Literal["api", "forecast", "scoring", "review", "rollback"], str]

    @model_validator(mode="after")
    def validate_consumers(self) -> "EventReaderCompatibility":
        if len(self.consumers) != 5 or any(
            not value.strip() for value in self.consumers.values()
        ):
            raise ValueError(
                "threshold event publication requires all five reader checks"
            )
        return self


class ThresholdEventEvaluationPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    schema_version: Literal[3] = 3
    station_id: UUID
    scope: Literal["full_record", "matched_models"]
    evaluation: SkillPeriodPayload
    result_sha256: str = Field(pattern=_DIGEST)
    compatibility: EventReaderCompatibility
    details: dict[str, JsonValue]

    @model_validator(mode="after")
    def validate_evaluation(self) -> "ThresholdEventEvaluationPayload":
        context = parse_evaluation_context(self.evaluation.model_dump(mode="json"))
        if (
            context is None
            or context.evaluation is None
            or not context.evaluation.event_scope_sha256
        ):
            raise ValueError(
                "published threshold event requires a distinct evaluation scope"
            )
        if any(item.station_id != self.station_id for item in context.source_periods):
            raise ValueError(
                "threshold event evaluation sources belong to another station"
            )
        if len(self.model_dump_json().encode()) > 2 * 1024 * 1024:
            raise ValueError("threshold event evidence exceeds 2 MiB")
        return self


class ThresholdEventEvaluationResponse(ThresholdEventEvaluationPayload):
    generation_id: UUID
