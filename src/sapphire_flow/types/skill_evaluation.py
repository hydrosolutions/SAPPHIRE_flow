from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from sapphire_flow.types.datetime import UtcDatetime, ensure_utc

if TYPE_CHECKING:
    from sapphire_flow.types.hindcast_inputs import HistoricalAvailabilityPolicy


class EvaluationReference(StrEnum):
    ORDINARY = "ordinary_discharge"
    WATER_LEVEL = "ordinary_water_level"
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
    source_availability: HistoricalAvailabilityPolicy | None = None
    reference_knowledge: EvaluationKnowledge | None = None
    reference_time: UtcDatetime | None = None
    event_scope_sha256: str | None = None

    def __post_init__(self) -> None:
        ensure_utc(self.start)
        ensure_utc(self.end)
        if (
            self.input_purpose is EvaluationInputPurpose.PROVISIONAL
            and self.source_availability is None
        ):
            raise ValueError(
                "provisional inputs require explicit source availability policy"
            )
        if self.reference is EvaluationReference.PROVISIONAL:
            if (
                self.reference_knowledge is not EvaluationKnowledge.STRICT_AS_OF
                or self.reference_time is None
            ):
                raise ValueError(
                    "provisional reference requires strict knowledge at explicit cutoff"
                )
            ensure_utc(self.reference_time)
            if self.reference_time < self.end:
                raise ValueError(
                    "reference cutoff must cover the entire evaluation window"
                )
        elif self.reference_knowledge is not None or self.reference_time is not None:
            raise ValueError(
                "reference knowledge options require provisional reference"
            )
        if self.start >= self.end:
            raise ValueError("evaluation start must precede its end")
        if self.event_scope_sha256 is not None and (
            self.provisional
            or re.fullmatch(r"[0-9a-f]{64}", self.event_scope_sha256) is None
        ):
            raise ValueError(
                "threshold events require an ordinary reference and valid scope digest"
            )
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
            **(
                {"source_availability": self.source_availability.value}
                if self.source_availability is not None
                else {}
            ),
            **(
                {"reference_knowledge": self.reference_knowledge.value}
                if self.reference_knowledge is not None
                else {}
            ),
            **(
                {"reference_time": self.reference_time.isoformat()}
                if self.reference_time is not None
                else {}
            ),
            **(
                {"event_scope_sha256": self.event_scope_sha256}
                if self.event_scope_sha256 is not None
                else {}
            ),
        }

    @property
    def key(self) -> str:
        return hashlib.sha256(
            json.dumps(self.content, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    def contains(self, start: UtcDatetime, end: UtcDatetime) -> bool:
        return self.start <= start < end <= self.end

    def validate_archive_boundary(self, boundary: UtcDatetime | None) -> None:
        if boundary is not None and self.start < ensure_utc(boundary) < self.end:
            raise ValueError("evaluation must fit wholly in one archive era")
