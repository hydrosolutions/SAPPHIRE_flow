"""Level-correction records and the pure apply function (Plan 545 M1).

A record corrects the AUTOMATIC water-level series in stage space. The stage it
sees is the rating frame: raw stage plus the effective offset (0 for an
owner-assumed same-zero reference, the proof's `offset_m` otherwise); the
caller supplies that frame stage. In Stage 1 nothing applies a record."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ids import LevelCorrectionId, RatingCurveId, StationId

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date

    from sapphire_flow.types.datetime import UtcDatetime

CorrectionMethod = Literal["constant", "linear", "linear_time"]
StageCorrectionMethod = Literal["constant", "linear"]
"""The stage-based methods: what diagnosis and suggestion can propose. `linear` is
linear in STAGE; `linear_time` drifts over TIME and is never proposed."""
CorrectionBasis = Literal["estimated_from_pairs", "surveyed_datum"]

MAX_OFFSET_M = 4.0
"""Limit of a stored or hand-entered record. The suggestion keeps its own cap
(`MAX_SUGGESTED_OFFSET_M`)."""
MAX_SUGGESTED_OFFSET_M = 1.0
WARN_OFFSET_M = 1.0
"""Above this a preview cautions that the shift is probably a datum problem."""
MAX_SLOPE = 0.2
MAX_RESIDUAL_M = MAX_OFFSET_M
"""The correction (residual) never exceeds the record limit, whatever the slope gives.
Mirrors `level_correction_apply` (migration 0114)."""
MIN_NONZERO = 1e-12
MAX_STAGE_M = 1e6
"""Conversion and evidence limits, enforced when a record is FROZEN (applied), not
when a stored row is loaded: migration 0104 permits any finite pivot/range and any
|slope| <= 0.2, and listing records must keep working for every such row.

A non-zero slope is at least MIN_NONZERO, and a stage distance from the pivot below
it is zero; pivot and range are within MAX_STAGE_M. The stored-row checks in the
database (0108) apply the same rules, because Postgres raises when a product
underflows to zero or a difference overflows."""


class RangeFlag(Enum):
    WITHIN = "within"
    ABOVE = "above"
    BELOW = "below"


class LevelCorrectionOverlapError(ValueError):
    """A record would overlap another record of the same station and series."""


def _finite(*values: float | None) -> bool:
    return all(v is None or math.isfinite(v) for v in values)


def _residual(
    *,
    offset_m: float,
    slope: float,
    pivot_stage_m: float | None,
    range_min_m: float | None,
    range_max_m: float | None,
    stage_m: float,
    at: datetime,
    valid_from: datetime,
    valid_to: datetime | None,
    offset_end_m: float | None,
) -> tuple[float, RangeFlag]:
    if offset_end_m is not None:
        if valid_to is None or not valid_from <= at < valid_to:
            raise ValueError(
                "a time-linear correction needs its instant inside its period"
            )
        fraction = (at - valid_from).total_seconds() / (
            valid_to - valid_from
        ).total_seconds()
        drift = offset_m + (offset_end_m - offset_m) * fraction
        return max(-MAX_RESIDUAL_M, min(MAX_RESIDUAL_M, drift)), RangeFlag.WITHIN
    flag = RangeFlag.WITHIN
    held = stage_m
    if range_min_m is not None and range_max_m is not None:
        if stage_m < range_min_m:
            held, flag = range_min_m, RangeFlag.BELOW
        elif stage_m > range_max_m:
            held, flag = range_max_m, RangeFlag.ABOVE
    pivot = 0.0 if pivot_stage_m is None else pivot_stage_m
    distance = held - pivot
    residual = offset_m + slope * (0.0 if abs(distance) < MIN_NONZERO else distance)
    return max(-MAX_RESIDUAL_M, min(MAX_RESIDUAL_M, residual)), flag


def _check_shape(
    *,
    method: CorrectionMethod,
    slope: float,
    pivot_stage_m: float | None,
    offset_end_m: float | None,
    valid_to: datetime | None,
) -> None:
    match method:
        case "constant":
            if slope != 0.0 or pivot_stage_m is not None:
                raise ValueError("a constant correction has no slope or pivot")
        case "linear":
            if pivot_stage_m is None:
                raise ValueError("a linear correction needs a pivot stage")
        case "linear_time":
            if slope != 0.0 or pivot_stage_m is not None:
                raise ValueError("a time-linear correction has no slope or pivot")
            if offset_end_m is None:
                raise ValueError("a time-linear correction needs offset_end_m")
            if valid_to is None:
                raise ValueError("a time-linear correction needs an end date")
    if offset_end_m is not None and method != "linear_time":
        raise ValueError("offset_end_m belongs to a time-linear correction only")


@dataclass(frozen=True, kw_only=True, slots=True)
class LevelCorrection:
    id: LevelCorrectionId
    station_id: StationId
    method: CorrectionMethod
    offset_m: float
    slope: float
    pivot_stage_m: float | None
    range_min_m: float | None
    range_max_m: float | None
    valid_from: UtcDatetime
    valid_to: UtcDatetime | None
    basis: CorrectionBasis
    reason: str
    requested_by: str
    """Free text typed by the operator. NOT a verified person."""
    created_at: UtcDatetime
    surveyed_by: str | None = None
    survey_date: date | None = None
    stacks_on_proof_offset: bool = False
    confirmed_by: str | None = None
    confirmed_at: UtcDatetime | None = None
    fit_start: UtcDatetime | None = None
    fit_end: UtcDatetime | None = None
    ended_by: str | None = None
    ended_at: UtcDatetime | None = None
    end_reason: str | None = None
    offset_end_m: float | None = None
    """`linear_time` only: the offset at `valid_to` (`offset_m` is the one at
    `valid_from`)."""
    rating_curve_id: RatingCurveId | None = None
    """The station's active rating table when the record was added (server-set)."""

    def __post_init__(self) -> None:
        if not _finite(
            self.offset_m,
            self.slope,
            self.pivot_stage_m,
            self.range_min_m,
            self.range_max_m,
            self.offset_end_m,
        ):
            raise ValueError("level correction numbers must be finite")
        if abs(self.offset_m) > MAX_OFFSET_M or (
            self.offset_end_m is not None and abs(self.offset_end_m) > MAX_OFFSET_M
        ):
            raise ValueError(f"|offset| must be at most {MAX_OFFSET_M} m")
        if abs(self.slope) > MAX_SLOPE or self.slope <= -1.0:
            raise ValueError(f"|slope| must be at most {MAX_SLOPE} (and above -1)")
        _check_shape(
            method=self.method,
            slope=self.slope,
            pivot_stage_m=self.pivot_stage_m,
            offset_end_m=self.offset_end_m,
            valid_to=self.valid_to,
        )
        has_range = self.range_min_m is not None or self.range_max_m is not None
        if self.method == "linear_time" and has_range:
            raise ValueError("a time-linear correction has no stage range")
        if self.basis == "surveyed_datum":
            if self.method == "constant" and has_range:
                raise ValueError("a surveyed constant correction has no range")
            if not (self.surveyed_by and self.survey_date):
                raise ValueError("a surveyed datum needs surveyed_by and survey_date")
        else:
            if self.surveyed_by is not None or self.survey_date is not None:
                raise ValueError("survey fields belong to a surveyed datum only")
            if self.fit_start is None or self.fit_end is None:
                raise ValueError("an estimated correction needs its fit period")
            if self.fit_start >= self.fit_end:
                raise ValueError("fit period must start before it ends")
        if (
            self.method != "linear_time"
            and (self.basis == "estimated_from_pairs" or self.method == "linear")
            and (self.range_min_m is None or self.range_max_m is None)
        ):
            raise ValueError("this correction needs a checked range")
        if (
            self.range_min_m is not None
            and self.range_max_m is not None
            and self.range_min_m > self.range_max_m
        ):
            raise ValueError("checked range minimum exceeds its maximum")
        if (self.range_min_m is None) != (self.range_max_m is None):
            raise ValueError("checked range needs both bounds or neither")
        if self.valid_to is not None and self.valid_to <= self.valid_from:
            raise ValueError("valid_to must be after valid_from")
        if not self.reason.strip() or not self.requested_by.strip():
            raise ValueError("reason and requested_by must not be blank")
        if (self.confirmed_by is None) != (self.confirmed_at is None):
            raise ValueError("confirmed_by and confirmed_at are set together")
        if not (
            (self.ended_by is None)
            == (self.ended_at is None)
            == (self.end_reason is None)
        ):
            raise ValueError("ended_by, ended_at and end_reason are set together")
        if self.ended_at is not None and self.valid_to is None:
            raise ValueError("an ended record has a valid_to")

    def covers(self, at: datetime) -> bool:
        """Half-open validity: valid_from <= at < valid_to."""
        return self.valid_from <= at and (self.valid_to is None or at < self.valid_to)

    def residual_at(self, stage_m: float, at: datetime) -> tuple[float, RangeFlag]:
        return _residual(
            offset_m=self.offset_m,
            slope=self.slope,
            pivot_stage_m=self.pivot_stage_m,
            range_min_m=self.range_min_m,
            range_max_m=self.range_max_m,
            stage_m=stage_m,
            at=at,
            valid_from=self.valid_from,
            valid_to=self.valid_to,
            offset_end_m=self.offset_end_m,
        )

    def freeze(self, effective_offset_m: float) -> FrozenLevelCorrection:
        return FrozenLevelCorrection(
            id=self.id,
            station_id=self.station_id,
            method=self.method,
            offset_m=self.offset_m,
            slope=self.slope,
            pivot_stage_m=self.pivot_stage_m,
            range_min_m=self.range_min_m,
            range_max_m=self.range_max_m,
            valid_from=self.valid_from,
            valid_to=self.valid_to,
            effective_offset_m=effective_offset_m,
            offset_end_m=self.offset_end_m,
        )


EVIDENCE_KEY = "level_correction"
"""Top-level key of frozen derived-discharge evidence (Plan 545 M6a)."""

_EVIDENCE_FIELDS = frozenset(
    {
        "record_id",
        "station_id",
        "method",
        "offset_m",
        "slope",
        "pivot_stage_m",
        "range_min_m",
        "range_max_m",
        "valid_from",
        "valid_to",
        "effective_offset_m",
    }
)
_TIME_LINEAR_EVIDENCE_FIELDS = _EVIDENCE_FIELDS | {"offset_end_m"}
"""Only `linear_time` evidence carries the 12th field, so every frozen row and
fingerprint written for `constant` and `linear` stays byte-identical."""


@dataclass(frozen=True, kw_only=True, slots=True)
class FrozenLevelCorrection:
    """The record as it was when a value was issued: numbers only, no free text.

    Later ending or changing of the live record cannot alter it, so a frozen
    inverse (peak water level) stays the exact inverse of what was applied."""

    id: LevelCorrectionId
    station_id: StationId
    method: CorrectionMethod
    offset_m: float
    slope: float
    pivot_stage_m: float | None
    range_min_m: float | None
    range_max_m: float | None
    valid_from: UtcDatetime
    valid_to: UtcDatetime | None
    effective_offset_m: float
    offset_end_m: float | None = None

    def __post_init__(self) -> None:
        if not _finite(
            self.offset_m,
            self.slope,
            self.pivot_stage_m,
            self.range_min_m,
            self.range_max_m,
            self.effective_offset_m,
            self.offset_end_m,
        ):
            raise ValueError("level correction numbers must be finite")
        if abs(self.offset_m) > MAX_OFFSET_M or (
            self.offset_end_m is not None and abs(self.offset_end_m) > MAX_OFFSET_M
        ):
            raise ValueError(f"|offset| must be at most {MAX_OFFSET_M} m")
        if abs(self.slope) > MAX_SLOPE or self.slope <= -1.0:
            raise ValueError(f"|slope| must be at most {MAX_SLOPE} (and above -1)")
        if self.slope != 0.0 and abs(self.slope) < MIN_NONZERO:
            raise ValueError(f"a non-zero |slope| must be at least {MIN_NONZERO}")
        if any(
            v is not None and abs(v) > MAX_STAGE_M
            for v in (self.pivot_stage_m, self.range_min_m, self.range_max_m)
        ):
            raise ValueError(f"pivot and range must be within {MAX_STAGE_M} m")
        _check_shape(
            method=self.method,
            slope=self.slope,
            pivot_stage_m=self.pivot_stage_m,
            offset_end_m=self.offset_end_m,
            valid_to=self.valid_to,
        )
        if self.method == "linear" and self.range_min_m is None:
            raise ValueError("a linear correction needs a checked range")
        if self.method == "linear_time" and (
            self.range_min_m is not None or self.range_max_m is not None
        ):
            raise ValueError("a time-linear correction has no stage range")
        if (self.range_min_m is None) != (self.range_max_m is None):
            raise ValueError("checked range needs both bounds or neither")
        if (
            self.range_min_m is not None
            and self.range_max_m is not None
            and self.range_min_m > self.range_max_m
        ):
            raise ValueError("checked range minimum exceeds its maximum")
        if self.valid_to is not None and self.valid_to <= self.valid_from:
            raise ValueError("valid_to must be after valid_from")

    def covers(self, at: datetime) -> bool:
        return self.valid_from <= at and (self.valid_to is None or at < self.valid_to)

    def residual_at(self, stage_m: float, at: datetime) -> tuple[float, RangeFlag]:
        return _residual(
            offset_m=self.offset_m,
            slope=self.slope,
            pivot_stage_m=self.pivot_stage_m,
            range_min_m=self.range_min_m,
            range_max_m=self.range_max_m,
            stage_m=stage_m,
            at=at,
            valid_from=self.valid_from,
            valid_to=self.valid_to,
            offset_end_m=self.offset_end_m,
        )

    def to_evidence(self) -> dict[str, object]:
        document: dict[str, object] = {
            "record_id": str(self.id),
            "station_id": str(self.station_id),
            "method": self.method,
            "offset_m": self.offset_m,
            "slope": self.slope,
            "pivot_stage_m": self.pivot_stage_m,
            "range_min_m": self.range_min_m,
            "range_max_m": self.range_max_m,
            "valid_from": self.valid_from.astimezone(UTC).isoformat(),
            "valid_to": None
            if self.valid_to is None
            else self.valid_to.astimezone(UTC).isoformat(),
            "effective_offset_m": self.effective_offset_m,
        }
        if self.method == "linear_time":
            document["offset_end_m"] = self.offset_end_m
        return document

    @classmethod
    def from_evidence(cls, document: Mapping[str, object]) -> FrozenLevelCorrection:
        method = document.get("method")
        if method not in ("constant", "linear", "linear_time"):
            raise ValueError("level correction evidence method is unknown")
        expected = (
            _TIME_LINEAR_EVIDENCE_FIELDS
            if method == "linear_time"
            else _EVIDENCE_FIELDS
        )
        if frozenset(document) != expected:
            raise ValueError("level correction evidence fields are not as expected")
        valid_to = document["valid_to"]
        return cls(
            id=LevelCorrectionId(UUID(str(document["record_id"]))),
            station_id=StationId(UUID(str(document["station_id"]))),
            method=method,
            offset_m=_number(document["offset_m"]),
            slope=_number(document["slope"]),
            pivot_stage_m=_optional_number(document["pivot_stage_m"]),
            range_min_m=_optional_number(document["range_min_m"]),
            range_max_m=_optional_number(document["range_max_m"]),
            valid_from=ensure_utc(_parse_time(document["valid_from"])),
            valid_to=None if valid_to is None else ensure_utc(_parse_time(valid_to)),
            effective_offset_m=_number(document["effective_offset_m"]),
            offset_end_m=(
                _number(document["offset_end_m"]) if method == "linear_time" else None
            ),
        )


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError("level correction evidence number expected")
    return float(value)


def _optional_number(value: object) -> float | None:
    return None if value is None else _number(value)


def _parse_time(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("level correction evidence time expected")
    return datetime.fromisoformat(value)


@dataclass(frozen=True, kw_only=True, slots=True)
class AppliedLevelCorrection:
    value_m: float
    record_id: LevelCorrectionId | None
    range_flag: RangeFlag


def apply_level_correction(
    stage_m: float,
    at: datetime,
    records: Sequence[LevelCorrection | FrozenLevelCorrection],
) -> AppliedLevelCorrection:
    """Correct a frame stage with the record valid at `at`; no record, no change.

    Outside a checked range the residual holds its edge value (no slope
    extrapolation). A surveyed datum has no range, so it never holds."""
    covering = [r for r in records if r.covers(at)]
    if len(covering) > 1:
        raise ValueError("more than one level correction covers the instant")
    if not covering:
        return AppliedLevelCorrection(
            value_m=stage_m, record_id=None, range_flag=RangeFlag.WITHIN
        )
    record = covering[0]
    residual, flag = record.residual_at(stage_m, at)
    return AppliedLevelCorrection(
        value_m=stage_m + residual, record_id=record.id, range_flag=flag
    )


def remove_level_correction(
    corrected_m: float,
    at: datetime,
    records: Sequence[LevelCorrection | FrozenLevelCorrection],
) -> float:
    """Inverse of `apply_level_correction`: the frame stage that maps to
    `corrected_m`. The corrected value is strictly increasing in stage (slope
    above -1, residual clamped), so bisection finds it."""
    covering = [r for r in records if r.covers(at)]
    if len(covering) > 1:
        raise ValueError("more than one level correction covers the instant")
    if not covering:
        return corrected_m
    record = covering[0]
    low, high = corrected_m - MAX_RESIDUAL_M, corrected_m + MAX_RESIDUAL_M
    for _ in range(80):
        mid = (low + high) / 2.0
        if mid + record.residual_at(mid, at)[0] < corrected_m:
            low = mid
        else:
            high = mid
    return (low + high) / 2.0
