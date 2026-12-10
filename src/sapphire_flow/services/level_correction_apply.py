"""The M6a seam: apply one level-correction record to a rating-frame stage.

Nothing in the live paths passes a record yet (Plan 545 M6b). With no record, or
a record that does not cover the instant, the stage is returned unchanged and no
evidence is produced, so stored rows stay byte-identical to the pre-seam ones."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, cast

from sapphire_flow.types.level_correction import (
    EVIDENCE_KEY,
    FrozenLevelCorrection,
    LevelCorrection,
    apply_level_correction,
)

if TYPE_CHECKING:
    from datetime import datetime


class StacksOnProofOffsetError(ValueError):
    """A correction cannot be switched on over an unacknowledged proof offset."""


def correct_frame_level(
    frame_level_m: float,
    at: datetime,
    correction: LevelCorrection | FrozenLevelCorrection | None,
    *,
    effective_offset_m: float,
) -> tuple[float, FrozenLevelCorrection | None]:
    """Return the corrected frame stage and the frozen state that was applied.

    `at` is the measurement instant (a record applies where it covers it)."""
    if correction is None or not correction.covers(at):
        return frame_level_m, None
    applied = apply_level_correction(frame_level_m, at, [correction])
    frozen = (
        correction
        if isinstance(correction, FrozenLevelCorrection)
        else correction.freeze(effective_offset_m)
    )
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
    if effective_offset_m is None:
        raise StacksOnProofOffsetError(
            f"feed offset of level correction {record.id} is unresolved"
        )
    if effective_offset_m != 0.0 and not acknowledged:
        raise StacksOnProofOffsetError(
            f"level correction {record.id} stacks on a proof offset of "
            f"{effective_offset_m} m that was not acknowledged"
        )
