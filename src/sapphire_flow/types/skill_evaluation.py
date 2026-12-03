from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from sapphire_flow.types.datetime import UtcDatetime, ensure_utc


class EvaluationReference(StrEnum):
    ORDINARY = "ordinary_discharge"
    PROVISIONAL = "provisional_rating_discharge"


class EvaluationInputPurpose(StrEnum):
    ORDINARY = "ordinary"
    PROVISIONAL = "provisional_rating"


class EvaluationKnowledge(StrEnum):
    STRICT_AS_OF = "strict_as_of"
    RETROSPECTIVE_CLOSURE = "retrospective_closure"
    REVISED_RATING = "retrospective_revised_rating"


class ReferenceSupport(StrEnum):
    MANUAL_DAILY = "manual_daily_archive"
    NATIVE_AGGREGATE = "native_period_aggregate"


@dataclass(frozen=True, kw_only=True, slots=True)
class SkillEvaluation:
    start: UtcDatetime
    end: UtcDatetime
    reference: EvaluationReference
    input_purpose: EvaluationInputPurpose
    knowledge: EvaluationKnowledge
    support: ReferenceSupport

    def __post_init__(self) -> None:
        ensure_utc(self.start)
        ensure_utc(self.end)
        boundary = datetime(2020, 1, 1, tzinfo=UTC)
        if self.start >= self.end or self.start < boundary < self.end:
            raise ValueError("evaluation must fit wholly in one era")
        if (
            self.reference is EvaluationReference.PROVISIONAL
            and self.support is not ReferenceSupport.NATIVE_AGGREGATE
        ):
            raise ValueError("provisional discharge requires native period support")
        if (
            self.knowledge is EvaluationKnowledge.REVISED_RATING
            and self.input_purpose is not EvaluationInputPurpose.PROVISIONAL
        ):
            raise ValueError("revised-rating knowledge requires provisional inputs")

    @property
    def provisional(self) -> bool:
        return (
            self.reference is EvaluationReference.PROVISIONAL
            or self.input_purpose is EvaluationInputPurpose.PROVISIONAL
        )

    @property
    def content(self) -> dict[str, str]:
        return {
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "reference": self.reference.value,
            "input_purpose": self.input_purpose.value,
            "knowledge": self.knowledge.value,
            "support": self.support.value,
        }

    @property
    def key(self) -> str:
        return hashlib.sha256(
            json.dumps(self.content, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    def contains(self, start: UtcDatetime, end: UtcDatetime) -> bool:
        return self.start <= start < end <= self.end
