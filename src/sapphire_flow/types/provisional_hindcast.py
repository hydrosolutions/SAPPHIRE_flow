from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sapphire_flow.types.datetime import UtcDatetime, ensure_utc
from sapphire_flow.types.hindcast_inputs import HistoricalAvailabilityPolicy
from sapphire_flow.types.rating_input_lineage import RatingPeriodInputLineage
from sapphire_flow.types.rating_reference import canonical_content, content_digest
from sapphire_flow.types.skill_evaluation import EvaluationKnowledge

if TYPE_CHECKING:
    from sapphire_flow.types.forecast_lineage import ForecastInputLineage
    from sapphire_flow.types.forecast_period import ForecastPeriodDefinition
    from sapphire_flow.types.ids import StationId


@dataclass(frozen=True, kw_only=True, slots=True)
class ProvisionalSampleEvidence:
    fingerprint: str
    source_available_at: UtcDatetime
    source_registered_at: UtcDatetime | None
    conversion_recorded_at: UtcDatetime

    def __post_init__(self) -> None:
        if len(self.fingerprint) != 64 or any(
            char not in "0123456789abcdef" for char in self.fingerprint
        ):
            raise ValueError("invalid provisional sample fingerprint")
        ensure_utc(self.source_available_at)
        ensure_utc(self.conversion_recorded_at)
        if self.source_registered_at is not None:
            ensure_utc(self.source_registered_at)

    @property
    def content(self) -> dict[str, str | None]:
        return {
            "fingerprint": self.fingerprint,
            "source_available_at": self.source_available_at.isoformat(),
            "source_registered_at": self.source_registered_at.isoformat()
            if self.source_registered_at is not None
            else None,
            "conversion_recorded_at": self.conversion_recorded_at.isoformat(),
        }


@dataclass(frozen=True, kw_only=True, slots=True)
class ProvisionalHindcastSummary:
    station_id: StationId
    issue_time: UtcDatetime
    knowledge: EvaluationKnowledge
    source_availability: HistoricalAvailabilityPolicy
    fingerprint: str

    def __post_init__(self) -> None:
        ensure_utc(self.issue_time)
        if len(self.fingerprint) != 64 or any(
            char not in "0123456789abcdef" for char in self.fingerprint
        ):
            raise ValueError("invalid provisional evidence digest")
        if self.knowledge not in (
            EvaluationKnowledge.STRICT_AS_OF,
            EvaluationKnowledge.REVISED_RATING,
        ):
            raise ValueError("unsupported provisional rating knowledge")


@dataclass(frozen=True, kw_only=True, slots=True)
class ProvisionalHindcastEvidence:
    station_id: StationId
    issue_time: UtcDatetime
    knowledge_time: UtcDatetime
    knowledge: EvaluationKnowledge
    samples: tuple[ProvisionalSampleEvidence, ...]
    aggregation: ForecastInputLineage
    source_availability: HistoricalAvailabilityPolicy = (
        HistoricalAvailabilityPolicy.RECORDED_ONLY
    )

    def __post_init__(self) -> None:
        ensure_utc(self.issue_time)
        ensure_utc(self.knowledge_time)
        if self.knowledge not in (
            EvaluationKnowledge.STRICT_AS_OF,
            EvaluationKnowledge.REVISED_RATING,
        ):
            raise ValueError("unsupported provisional hindcast knowledge")
        if self.knowledge_time < self.issue_time:
            raise ValueError("rating knowledge time precedes hindcast issue")
        if self.knowledge is EvaluationKnowledge.STRICT_AS_OF and (
            self.knowledge_time != self.issue_time
        ):
            raise ValueError("strict-as-of knowledge time must equal issue")
        if not self.samples or len({s.fingerprint for s in self.samples}) != len(
            self.samples
        ):
            raise ValueError("provisional evidence requires unique consumed samples")
        if any(
            sample.source_available_at > self.issue_time
            or sample.conversion_recorded_at > self.knowledge_time
            for sample in self.samples
        ):
            raise ValueError(
                "provisional sample exceeds source or rating knowledge cutoff"
            )
        if (
            self.source_availability is HistoricalAvailabilityPolicy.RECORDED_ONLY
            and any(
                sample.source_registered_at is None
                or sample.source_registered_at != sample.source_available_at
                for sample in self.samples
            )
        ):
            raise ValueError(
                "recorded source availability requires original registration time"
            )
        object.__setattr__(
            self,
            "samples",
            tuple(sorted(self.samples, key=lambda item: item.fingerprint)),
        )
        rating = self.aggregation.rating_input
        if (
            not isinstance(rating, RatingPeriodInputLineage)
            or rating.issue_time != self.knowledge_time
        ):
            raise ValueError(
                "provisional aggregation must retain rating knowledge time"
            )
        if any(
            day.day + rating.period_definition.grid.step > self.issue_time
            for day in rating.days
        ):
            raise ValueError("provisional hindcast input period is not closed at issue")
        if (
            self.source_availability
            is HistoricalAvailabilityPolicy.RETROSPECTIVE_CLOSURE
        ):
            closes = {
                fingerprint: day.day + rating.period_definition.grid.step
                for day in rating.days
                for fingerprint in day.fingerprints
            }
            if any(
                sample.source_available_at != closes.get(sample.fingerprint)
                for sample in self.samples
            ):
                raise ValueError(
                    "assumed availability must equal physical support closure"
                )
        consumed = {
            fingerprint for day in rating.days for fingerprint in day.fingerprints
        }
        if consumed != {sample.fingerprint for sample in self.samples}:
            raise ValueError("provisional samples differ from aggregation lineage")

    @property
    def content(self) -> str:
        return canonical_content(
            {
                "version": 1,
                "input_purpose": "provisional_rating",
                "station_id": str(self.station_id),
                "issue_time": self.issue_time.isoformat(),
                "knowledge_time": self.knowledge_time.isoformat(),
                "knowledge": self.knowledge.value,
                "source_availability": self.source_availability.value,
                "samples": [row.content for row in self.samples],
                "aggregation": json.loads(self.aggregation.content),
            }
        )

    @property
    def fingerprint(self) -> str:
        return content_digest(self.content)

    @property
    def summary(self) -> ProvisionalHindcastSummary:
        return ProvisionalHindcastSummary(
            station_id=self.station_id,
            issue_time=self.issue_time,
            knowledge=self.knowledge,
            source_availability=self.source_availability,
            fingerprint=self.fingerprint,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class ProvisionalSkillEvidence:
    evaluation_key: str
    hindcasts: tuple[tuple[str, ProvisionalHindcastSummary], ...]
    references: tuple[ProvisionalHindcastEvidence, ...]

    def __post_init__(self) -> None:
        if len(self.evaluation_key) != 64 or any(
            char not in "0123456789abcdef" for char in self.evaluation_key
        ):
            raise ValueError("invalid provisional evaluation key")
        if not self.hindcasts and not self.references:
            raise ValueError("provisional skill requires retained evidence")
        if len(dict(self.hindcasts)) != len(self.hindcasts):
            raise ValueError("duplicate provisional hindcast identity")
        object.__setattr__(
            self, "hindcasts", tuple(sorted(self.hindcasts, key=lambda item: item[0]))
        )
        by_digest = {item.fingerprint: item for item in self.references}
        object.__setattr__(
            self, "references", tuple(by_digest[key] for key in sorted(by_digest))
        )

    @property
    def content(self) -> str:
        return canonical_content(
            {
                "evaluation_key": self.evaluation_key,
                "hindcasts": {key: value.fingerprint for key, value in self.hindcasts},
                "references": [json.loads(value.content) for value in self.references],
            }
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class ProvisionalReference:
    station_id: StationId
    period: ForecastPeriodDefinition
    values: tuple[tuple[UtcDatetime, float], ...]
    evidence: ProvisionalHindcastEvidence

    def __post_init__(self) -> None:
        import math

        rating = self.evidence.aggregation.rating_input
        if (
            not isinstance(rating, RatingPeriodInputLineage)
            or self.period != rating.period_definition
        ):
            raise ValueError("provisional reference period differs from aggregation")
        if self.station_id != self.evidence.station_id:
            raise ValueError("provisional reference station differs from evidence")
        if not self.values or len(dict(self.values)) != len(self.values):
            raise ValueError("provisional references require unique period values")
        if any(not math.isfinite(value) for _, value in self.values):
            raise ValueError("provisional references must be finite")
        if any(
            self.period.bounds(stamp)[1] > self.evidence.issue_time
            for stamp, _ in self.values
        ):
            raise ValueError("provisional references require complete elapsed periods")
