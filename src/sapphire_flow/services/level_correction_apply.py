"""The M6a seam: apply one level-correction record to a rating-frame stage.

Nothing in the live paths passes a record yet (Plan 545 M6b). With no record, or
a record that does not cover the instant, the stage is returned unchanged and no
evidence is produced, so stored rows stay byte-identical to the pre-seam ones."""

from __future__ import annotations

import json
import math
from typing import TYPE_CHECKING, Literal, cast

from sapphire_flow.types.level_correction import (
    EVIDENCE_KEY,
    FrozenLevelCorrection,
    LevelCorrection,
    apply_level_correction,
)

if TYPE_CHECKING:
    from datetime import datetime

    from sapphire_flow.types.ids import StationId
    from sapphire_flow.types.rating_curve import RatingCurve


class StacksOnProofOffsetError(ValueError):
    """A correction cannot be switched on over an unacknowledged proof offset."""


GapReason = Literal["no_eligible_curve", "curve_expired", "proof_not_bound_to_curve"]
CORRECTION_GAP_REJECTION = "correction_rating_gap"
"""Stored rejection code of a derived sample whose correction met a rating gap."""


class RatingGapError(ValueError):
    """A corrected level has no valid rating at its instant: a gap, never a guess."""

    def __init__(self, reason: GapReason) -> None:
        super().__init__(f"corrected level has no valid rating: {reason}")
        self.reason: GapReason = reason


def rating_gap_at(curve: RatingCurve, at: datetime) -> GapReason | None:
    if at < curve.valid_from:
        return "no_eligible_curve"
    if curve.valid_to is not None and at >= curve.valid_to:
        return "curve_expired"
    return None


def correct_frame_level(
    frame_level_m: float,
    at: datetime,
    correction: LevelCorrection | FrozenLevelCorrection | None,
    *,
    effective_offset_m: float,
    station_id: StationId,
    curve: RatingCurve,
) -> tuple[float, FrozenLevelCorrection | None]:
    """Return the corrected frame stage and the frozen state that was applied.

    `at` is the measurement instant (a record applies where it covers it). With
    no record, or one that does not cover `at`, nothing changes. An applied
    record must belong to the station, and its rating must be valid at `at`
    (expired or not yet started is a gap); a frozen record must have been
    applied in the same offset frame. A mismatched station (record or curve) raises
    ValueError: it is a caller error, not a data gap."""
    if correction is None:
        return frame_level_m, None
    # A record, or a curve, of another station is a programming error (ValueError,
    # not a gap), even when the record happens not to cover `at`.
    if correction.station_id != station_id:
        raise ValueError("level correction belongs to a different station")
    if curve.station_id != station_id:
        raise ValueError("rating curve belongs to a different station")
    if not correction.covers(at):
        return frame_level_m, None
    if (
        isinstance(correction, FrozenLevelCorrection)
        and correction.effective_offset_m != effective_offset_m
    ):
        raise ValueError("frozen level correction was applied in another offset frame")
    reason = rating_gap_at(curve, at)
    if reason is not None:
        raise RatingGapError(reason)
    # Freeze first: a record outside the conversion limits (tiny slope, huge pivot)
    # is refused with ValueError before any value is computed from it.
    frozen = (
        correction
        if isinstance(correction, FrozenLevelCorrection)
        else correction.freeze(effective_offset_m)
    )
    applied = apply_level_correction(frame_level_m, at, [correction])
    return applied.value_m, frozen


def frozen_correction_from_content(content: str) -> FrozenLevelCorrection | None:
    """The correction frozen in derived-discharge evidence; None when absent
    (every row written before the seam, and every row without a record)."""
    document = cast("dict[str, object]", json.loads(content))
    lineage = document.get(EVIDENCE_KEY)
    if lineage is None:
        return None
    return FrozenLevelCorrection.from_evidence(cast("dict[str, object]", lineage))


def check_stacks_on_proof_offset(
    record: LevelCorrection, effective_offset_m: float | None, acknowledged: bool
) -> None:
    """Refuse activation when the feed offset is unknown, or non-zero and not
    explicitly acknowledged. Pure; M6b's activation route calls it."""
    if effective_offset_m is None or not math.isfinite(effective_offset_m):
        raise StacksOnProofOffsetError(
            f"feed offset of level correction {record.id} is unresolved"
        )
    if effective_offset_m != 0.0 and not acknowledged:
        raise StacksOnProofOffsetError(
            f"level correction {record.id} stacks on a proof offset of "
            f"{effective_offset_m} m that was not acknowledged"
        )
