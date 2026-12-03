from __future__ import annotations

import json
from typing import Literal
from uuid import UUID  # noqa: TC003

from pydantic import AwareDatetime, BaseModel, ConfigDict

from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.forecast_lineage import ForecastInputLineage
from sapphire_flow.types.hindcast_inputs import (
    HistoricalAvailabilityPolicy,  # noqa: TC001
)
from sapphire_flow.types.ids import StationId
from sapphire_flow.types.provisional_hindcast import (
    ProvisionalHindcastEvidence,
    ProvisionalSampleEvidence,
)
from sapphire_flow.types.rating_reference import canonical_content
from sapphire_flow.types.skill_evaluation import EvaluationKnowledge  # noqa: TC001


class _SamplePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fingerprint: str
    source_available_at: AwareDatetime
    source_registered_at: AwareDatetime | None
    conversion_recorded_at: AwareDatetime


class _EvidencePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1]
    station_id: UUID
    input_purpose: Literal["provisional_rating"]
    issue_time: AwareDatetime
    knowledge_time: AwareDatetime
    knowledge: EvaluationKnowledge
    source_availability: HistoricalAvailabilityPolicy
    samples: list[_SamplePayload]
    aggregation: dict[str, object]


def parse_provisional_hindcast(value: str | None) -> ProvisionalHindcastEvidence | None:
    if value is None:
        return None
    payload = _EvidencePayload.model_validate(json.loads(value))
    return ProvisionalHindcastEvidence(
        station_id=StationId(payload.station_id),
        issue_time=ensure_utc(payload.issue_time),
        knowledge_time=ensure_utc(payload.knowledge_time),
        knowledge=payload.knowledge,
        source_availability=payload.source_availability,
        samples=tuple(
            ProvisionalSampleEvidence(
                fingerprint=sample.fingerprint,
                source_available_at=ensure_utc(sample.source_available_at),
                source_registered_at=ensure_utc(sample.source_registered_at)
                if sample.source_registered_at is not None
                else None,
                conversion_recorded_at=ensure_utc(sample.conversion_recorded_at),
            )
            for sample in payload.samples
        ),
        aggregation=ForecastInputLineage.from_content(
            canonical_content(payload.aggregation)
        ),
    )
