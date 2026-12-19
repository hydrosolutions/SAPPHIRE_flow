from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from enum import Enum
from typing import TYPE_CHECKING, Literal, Self
from uuid import UUID  # noqa: TC003

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from sapphire_flow.store.hindcast_period_codec import (
    HistoricalSourcePayload,
    parse_source_periods,
)
from sapphire_flow.store.rating_reference_store import parse_reference_evidence
from sapphire_flow.types.datetime import UtcDatetime, ensure_utc
from sapphire_flow.types.ids import ModelId, StationId, TenantId
from sapphire_flow.types.native_capture import Sha256Digest
from sapphire_flow.types.rating_derived import NativeFeedCustody
from sapphire_flow.types.rating_evidence import (
    ApprovedLegacyRatingSegment,
    RatingEvidenceMode,
)
from sapphire_flow.types.rating_reference import (
    OwnerAssumedZeroReference,
    canonical_content,
)
from sapphire_flow.types.time_grid import TimeGrid


class RatingStationAdmission(Enum):
    OPERATIONAL_ONLY = "operational_only"
    ONBOARDING_EVALUATION = "onboarding_evaluation"


@dataclass(frozen=True, kw_only=True, slots=True)
class NativeRatingBinding:
    tenant_id: TenantId
    station_id: StationId
    station_code: str
    model_ids: frozenset[ModelId]
    reference: RatingReferenceEvidence
    custody_start: UtcDatetime | None
    custody_end: UtcDatetime | None
    custody_reference: str | None
    reconciliation_days: int
    evidence_mode: RatingEvidenceMode = RatingEvidenceMode.LEGACY_CUSTODY
    legacy_segments: tuple[ApprovedLegacyRatingSegment, ...] = ()
    station_admission: RatingStationAdmission = RatingStationAdmission.OPERATIONAL_ONLY
    dated_selection: bool = False
    native_level_step: timedelta | None = None
    native_level_phase: timedelta = timedelta(0)
    accepted_source_periods: tuple[HistoricalSourcePeriod, ...] = ()
    dated_backfill: bool = False
    level_extrapolation_above_m: float | None = None

    @property
    def native_level_grid(self) -> TimeGrid | None:
        if self.native_level_step is None:
            return None
        return TimeGrid(step=self.native_level_step, phase=self.native_level_phase)


class _LegacyFeedConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    tenant_id: UUID
    station_id: UUID
    endpoint: str
    api_station_id: int = Field(gt=0)
    evidence_reference: str = Field(min_length=1)
    start: AwareDatetime
    end: AwareDatetime


class ApprovedLegacySegmentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    feed_content: str
    feed_sha256: str
    reference_sha256: str
    fingerprints: tuple[str, ...] = Field(min_length=1)

    def to_domain(self) -> ApprovedLegacyRatingSegment:
        parsed = _LegacyFeedConfig.model_validate_json(self.feed_content)
        feed = NativeFeedCustody(
            tenant_id=TenantId(parsed.tenant_id),
            station_id=StationId(parsed.station_id),
            endpoint=parsed.endpoint,
            api_station_id=parsed.api_station_id,
            evidence_reference=parsed.evidence_reference,
            start=ensure_utc(parsed.start),
            end=ensure_utc(parsed.end),
        )
        return ApprovedLegacyRatingSegment(
            feed=feed,
            feed_content=self.feed_content,
            feed_sha256=Sha256Digest(value=self.feed_sha256),
            reference_sha256=Sha256Digest(value=self.reference_sha256),
            fingerprints=frozenset(Sha256Digest(value=f) for f in self.fingerprints),
        )


class ProvisionalRatingConfig(BaseModel):
    """Scoped opt-in with an attributed exact curve binding."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    tenant_id: UUID
    station_id: UUID
    station_code: str = Field(min_length=1)
    network: Literal["dhm"] = "dhm"
    model_ids: tuple[str, ...] = Field(min_length=1)
    reference_content: str
    reconciliation_days: int = Field(ge=1, le=366)
    custody_start: AwareDatetime | None = None
    custody_end: AwareDatetime | None = None
    custody_reference: str | None = Field(default=None, min_length=1)
    evidence_mode: Literal["legacy_custody", "native_capture"] = "legacy_custody"
    legacy_segments: tuple[ApprovedLegacySegmentConfig, ...] = ()
    dated_selection: bool = False
    native_level_step_minutes: int | None = Field(default=None, ge=1, le=1440)
    native_level_phase_minutes: int = Field(default=0, ge=0, lt=1440)
    accepted_source_periods: tuple[HistoricalSourcePayload, ...] = ()
    station_admission: Literal["operational_only", "onboarding_evaluation"] = (
        "operational_only"
    )
    level_extrapolation_above_m: float | None = Field(default=None, ge=0, le=1000)

    @model_validator(mode="after")
    def validate_binding(self) -> Self:
        self.to_domain()
        return self

    def to_domain(self) -> NativeRatingBinding:
        reference = parse_reference_evidence(self.reference_content)
        if (
            reference.tenant_id != self.tenant_id
            or reference.station_id != self.station_id
        ):
            raise ValueError("rating reference scope differs from configured opt-in")
        mode = RatingEvidenceMode(self.evidence_mode)
        if self.dated_selection and mode is not RatingEvidenceMode.NATIVE_CAPTURE:
            raise ValueError("dated rating selection requires native capture")
        if self.dated_selection and (
            self.native_level_step_minutes is None
            or 1440 % self.native_level_step_minutes
        ):
            raise ValueError(
                "dated ratings require a native sampling step that divides one day"
            )
        if self.native_level_phase_minutes and (
            self.native_level_step_minutes is None
            or self.native_level_phase_minutes >= self.native_level_step_minutes
        ):
            raise ValueError(
                "native rating phase must be shorter than the sampling step"
            )
        parsed_periods = parse_source_periods(
            [item.model_dump() for item in self.accepted_source_periods]
        )
        by_key = {item.key: item for item in parsed_periods}
        source_periods = tuple(
            by_key[StationId(item.station_id), item.source, item.parameter]
            for item in self.accepted_source_periods
        )
        if any(
            period.station_id != self.station_id
            or period.parameter != "discharge"
            or period.input_support_displacement
            for period in source_periods
        ):
            raise ValueError(
                "rating gap fill requires scoped discharge periods with exact support"
            )
        admission = RatingStationAdmission(self.station_admission)
        if admission is RatingStationAdmission.ONBOARDING_EVALUATION and (
            mode is not RatingEvidenceMode.NATIVE_CAPTURE
            or not isinstance(reference, OwnerAssumedZeroReference)
            or self.legacy_segments
        ):
            raise ValueError(
                "onboarding evaluation requires native capture and an owner-assumed "
                "reference without legacy segments"
            )
        if mode is RatingEvidenceMode.LEGACY_CUSTODY:
            if (
                self.custody_start is None
                or self.custody_end is None
                or self.custody_reference is None
                or self.custody_start >= self.custody_end
                or not self.custody_reference.strip()
                or self.legacy_segments
            ):
                raise ValueError(
                    "native rating requires bounded source custody evidence"
                )
        elif any(
            value is not None
            for value in (self.custody_start, self.custody_end, self.custody_reference)
        ):
            raise ValueError("native capture mode cannot extend static custody")
        segments = tuple(segment.to_domain() for segment in self.legacy_segments)
        from dataclasses import asdict

        reference_digest = Sha256Digest.of(canonical_content(asdict(reference)))
        for segment in segments:
            if (
                segment.feed.tenant_id != self.tenant_id
                or segment.feed.station_id != self.station_id
                or segment.feed.endpoint != reference.endpoint
                or segment.feed.api_station_id != reference.api_station_id
                or segment.reference_sha256 != reference_digest
            ):
                raise ValueError("approved legacy segment differs from exact binding")
        if any(not model.strip() for model in self.model_ids):
            raise ValueError("native rating requires model identities")
        return NativeRatingBinding(
            tenant_id=TenantId(self.tenant_id),
            station_id=StationId(self.station_id),
            station_code=self.station_code,
            model_ids=frozenset(ModelId(m) for m in self.model_ids),
            reference=reference,
            custody_start=ensure_utc(self.custody_start)
            if self.custody_start
            else None,
            custody_end=ensure_utc(self.custody_end) if self.custody_end else None,
            custody_reference=self.custody_reference,
            reconciliation_days=self.reconciliation_days,
            evidence_mode=mode,
            legacy_segments=segments,
            station_admission=admission,
            dated_selection=self.dated_selection,
            native_level_step=timedelta(minutes=self.native_level_step_minutes)
            if self.native_level_step_minutes is not None
            else None,
            native_level_phase=timedelta(minutes=self.native_level_phase_minutes),
            accepted_source_periods=source_periods,
            level_extrapolation_above_m=self.level_extrapolation_above_m,
        )


if TYPE_CHECKING:
    from sapphire_flow.types.hindcast_inputs import HistoricalSourcePeriod
    from sapphire_flow.types.rating_reference import RatingReferenceEvidence
