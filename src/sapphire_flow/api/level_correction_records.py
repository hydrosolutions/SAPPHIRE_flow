# ruff: noqa: TC001, TC003 -- FastAPI/Pydantic resolve annotations at runtime.
"""Level-correction records as the reviewer screen reads them (Stage 2, M2-read).
Read only: open and ended records of one station, free-text reasons included."""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sapphire_flow.types.level_correction import LevelCorrection
    from sapphire_flow.types.rating_curve import RatingCurve

RatingReview = Literal["current", "newer_table_stored", "not_recorded"]


def active_curve(curves: Sequence[RatingCurve]) -> RatingCurve | None:
    """The station's active rating table: the last of the curves ordered by
    `(valid_from, version)` (dated-only tables are not in the list)."""
    return max(curves, key=_order, default=None)


def _order(curve: RatingCurve) -> tuple[datetime, int]:
    return curve.valid_from, curve.version


class LevelCorrectionRecord(BaseModel):
    model_config = {"extra": "forbid"}

    id: str
    station_id: str
    method: Literal["constant", "linear", "linear_time"]
    offset_m: float
    offset_end_m: float | None
    slope: float
    pivot_stage_m: float | None
    range_min_m: float | None
    range_max_m: float | None
    valid_from: datetime
    valid_to: datetime | None
    basis: Literal["estimated_from_pairs", "surveyed_datum"]
    fit_start: datetime | None
    fit_end: datetime | None
    stacks_on_proof_offset: bool
    confirmed_by: str | None
    confirmed_at: datetime | None
    requested_by: str
    reason: str
    surveyed_by: str | None
    survey_date: date | None
    created_at: datetime
    ended_by: str | None
    ended_at: datetime | None
    end_reason: str | None
    rating_curve_id: str | None
    rating_version: int | None
    rating_valid_from: datetime | None
    rating_valid_to: datetime | None
    rating_review_needed: RatingReview
    """Computed on read: a rating table stored after the paired one. A flag only."""


class LevelCorrectionRecordList(BaseModel):
    model_config = {"extra": "forbid"}

    station_id: str
    records: list[LevelCorrectionRecord]


def _review(paired: RatingCurve | None, curves: Sequence[RatingCurve]) -> RatingReview:
    if paired is None:
        return "not_recorded"
    return (
        "newer_table_stored"
        if any(_order(c) > _order(paired) for c in curves)
        else "current"
    )


def to_record(
    record: LevelCorrection, curves: Sequence[RatingCurve]
) -> LevelCorrectionRecord:
    paired = next((c for c in curves if c.id == record.rating_curve_id), None)
    return LevelCorrectionRecord(
        id=str(record.id),
        station_id=str(record.station_id),
        method=record.method,
        offset_m=record.offset_m,
        offset_end_m=record.offset_end_m,
        slope=record.slope,
        pivot_stage_m=record.pivot_stage_m,
        range_min_m=record.range_min_m,
        range_max_m=record.range_max_m,
        valid_from=record.valid_from,
        valid_to=record.valid_to,
        basis=record.basis,
        fit_start=record.fit_start,
        fit_end=record.fit_end,
        stacks_on_proof_offset=record.stacks_on_proof_offset,
        confirmed_by=record.confirmed_by,
        confirmed_at=record.confirmed_at,
        requested_by=record.requested_by,
        reason=record.reason,
        surveyed_by=record.surveyed_by,
        survey_date=record.survey_date,
        created_at=record.created_at,
        ended_by=record.ended_by,
        ended_at=record.ended_at,
        end_reason=record.end_reason,
        rating_curve_id=(
            None if record.rating_curve_id is None else str(record.rating_curve_id)
        ),
        rating_version=None if paired is None else paired.version,
        rating_valid_from=None if paired is None else paired.valid_from,
        rating_valid_to=None if paired is None else paired.valid_to,
        rating_review_needed=_review(paired, curves),
    )
