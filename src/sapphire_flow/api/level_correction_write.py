# ruff: noqa: TC001, TC003 -- FastAPI/Pydantic resolve annotations at runtime.
"""Request and response models for the level-correction write routes (Stage 2
M2-write). The person recorded as `requested_by` is the signed-in person; the
request never names one."""

from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Literal
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, Field, field_validator

from sapphire_flow.api.level_correction_records import LevelCorrectionRecord
from sapphire_flow.types.datetime import UtcDatetime, ensure_utc
from sapphire_flow.types.ids import LevelCorrectionId, StationId
from sapphire_flow.types.level_correction import LevelCorrection


class CorrectionProposal(BaseModel):
    model_config = {"extra": "forbid"}

    method: Literal["constant", "linear", "linear_time"]
    basis: Literal["estimated_from_pairs", "surveyed_datum"]
    offset_m: float
    offset_end_m: float | None = None
    slope: float = 0.0
    pivot_stage_m: float | None = None
    range_min_m: float | None = None
    range_max_m: float | None = None
    valid_from: AwareDatetime
    valid_to: AwareDatetime | None = None
    reason: str = Field(min_length=1)
    surveyed_by: str | None = None
    survey_date: date | None = None
    fit_start: AwareDatetime | None = None
    fit_end: AwareDatetime | None = None
    stacks_on_proof_offset: bool = False

    def to_record(
        self, station_id: StationId, *, requested_by: str, now: UtcDatetime
    ) -> LevelCorrection:
        def utc(value: AwareDatetime | None) -> UtcDatetime | None:
            return None if value is None else ensure_utc(value)

        return LevelCorrection(
            id=LevelCorrectionId(uuid4()),
            station_id=station_id,
            method=self.method,
            offset_m=self.offset_m,
            offset_end_m=self.offset_end_m,
            slope=self.slope,
            pivot_stage_m=self.pivot_stage_m,
            range_min_m=self.range_min_m,
            range_max_m=self.range_max_m,
            valid_from=ensure_utc(self.valid_from),
            valid_to=utc(self.valid_to),
            basis=self.basis,
            reason=self.reason,
            requested_by=requested_by,
            created_at=now,
            surveyed_by=self.surveyed_by,
            survey_date=self.survey_date,
            fit_start=utc(self.fit_start),
            fit_end=utc(self.fit_end),
            stacks_on_proof_offset=self.stacks_on_proof_offset,
        )


class PreviewDigest(BaseModel):
    model_config = {"extra": "forbid"}

    digest: str
    assumptions: list[str]
    """Cautions about the proposal (for example a large offset); never blocking."""
    rating_curve_id: str | None
    rating_version: int | None
    rating_valid_from: datetime | None
    rating_valid_to: datetime | None
    """The rating table the correction would be paired with if saved now."""


class ConfirmMode(Enum):
    CONFIRMED_NOW = "confirmed_now"


class AddCorrectionRequest(CorrectionProposal):
    confirm_mode: ConfirmMode = ConfirmMode.CONFIRMED_NOW
    """The record is written already confirmed (confirmed_by = the signed-in
    person, confirmed_at = the server clock). Not part of the preview digest."""
    preview_digest: str = Field(min_length=64, max_length=64)
    acknowledge_offset_zero: bool
    """Required. True says the feed offset of the station is zero although no
    confirmed offset is recorded for it. Only a person with Correct data may send
    it (every write route already requires that)."""


class EndCorrectionRequest(BaseModel):
    model_config = {"extra": "forbid"}

    valid_to: AwareDatetime
    reason: str = Field(min_length=1)

    @field_validator("reason")
    @classmethod
    def _nonblank_reason(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("an end reason is required")
        return value.strip()


class ChangeResult(BaseModel):
    model_config = {"extra": "forbid"}

    ended: LevelCorrectionRecord
    created: LevelCorrectionRecord
