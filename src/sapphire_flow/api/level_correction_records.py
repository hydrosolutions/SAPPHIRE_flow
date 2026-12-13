# ruff: noqa: TC001, TC003 -- FastAPI/Pydantic resolve annotations at runtime.
"""Level-correction records as the reviewer screen reads them (Stage 2, M2-read).
Read only: open and ended records of one station, free-text reasons included."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel

from sapphire_flow.types.level_correction import LevelCorrection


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


class LevelCorrectionRecordList(BaseModel):
    model_config = {"extra": "forbid"}

    station_id: str
    records: list[LevelCorrectionRecord]


def to_record(record: LevelCorrection) -> LevelCorrectionRecord:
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
    )
