"""Advisory offset suggestion from the existing manual/automatic pairs (Stage 2
M4a). Pure and stateless: nothing is stored, nothing is activated. The constants
are provisional and owner-tunable; they are read at call time."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Final, Literal

import numpy as np

from sapphire_flow.services import level_correction_diagnosis as core
from sapphire_flow.services.level_correction_diagnosis import (
    _mad,  # pyright: ignore[reportPrivateUsage]
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import StationId
    from sapphire_flow.types.level_correction import LevelCorrection

SUBWINDOW_COUNT: Final = 4
MIN_OFFSET_M: Final = 0.001
MIN_PAIRS_PER_WINDOW: Final = core.MIN_PAIRS_CONSTANT
AGREEMENT_SE_FACTOR: Final = 2.0
NOISE_SE_FACTOR: Final = 2.0
MAD_TO_SIGMA: Final = 1.4826
MIN_WINDOW_WIDTH: Final = timedelta(seconds=1)
MIXED_DATUMS_NOTE: Final = (
    "Manual readings mix several stage references (mixed manual datums); one "
    "offset across them is not meaningful, so no record is proposed. "
)

Bucket = Literal[
    "insufficient_data",
    "no_correction_justified",
    "consistent_sign_unstable_size",
    "inconsistent_sign",
    "constant",
    "linear",
]


@dataclass(frozen=True, kw_only=True, slots=True)
class OffsetEstimate:
    offset_m: float | None
    standard_error_m: float | None
    pair_count: int


@dataclass(frozen=True, kw_only=True, slots=True)
class WindowEstimate:
    estimate: OffsetEstimate
    period_start: UtcDatetime
    period_end: UtcDatetime
    insufficient: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class Suggestion:
    bucket: Bucket
    pooled: OffsetEstimate
    windows: tuple[WindowEstimate, ...]
    proposal: LevelCorrection | None
    pairs_missing: int | None
    reason: str


def estimate(differences: Sequence[float]) -> OffsetEstimate:
    count = len(differences)
    if count == 0:
        return OffsetEstimate(offset_m=None, standard_error_m=None, pair_count=0)
    values = np.asarray(differences, dtype=float)
    return OffsetEstimate(
        offset_m=float(np.median(values)),
        standard_error_m=MAD_TO_SIGMA * _mad(values) / math.sqrt(count),
        pair_count=count,
    )


def _windows(
    pairs: Sequence[core.StagePair], start: UtcDatetime, end: UtcDatetime
) -> tuple[WindowEstimate, ...]:
    width = (end - start) / SUBWINDOW_COUNT
    groups: list[list[float]] = [[] for _ in range(SUBWINDOW_COUNT)]
    for pair in pairs:
        index = min(int((pair.timestamp - start) / width), SUBWINDOW_COUNT - 1)
        groups[max(index, 0)].append(pair.difference_m)
    return tuple(
        WindowEstimate(
            estimate=estimate(group),
            period_start=start + width * index,
            period_end=start + width * (index + 1),
            insufficient=len(group) < MIN_PAIRS_PER_WINDOW,
        )
        for index, group in enumerate(groups)
    )


def _shortfall(windows: Sequence[WindowEstimate]) -> int:
    """Fewest extra pairs that would give two windows the minimum: the two fullest
    windows are topped up."""
    fullest = sorted((w.estimate.pair_count for w in windows), reverse=True)[:2]
    return sum(max(0, MIN_PAIRS_PER_WINDOW - n) for n in fullest)


def _within_noise(pooled: OffsetEstimate) -> bool:
    assert pooled.offset_m is not None and pooled.standard_error_m is not None
    if pooled.standard_error_m == 0.0:
        return abs(pooled.offset_m) <= MIN_OFFSET_M
    return abs(pooled.offset_m) <= NOISE_SE_FACTOR * pooled.standard_error_m


def suggest(
    pairs: Sequence[core.StagePair],
    automatic: Sequence[core.StagePoint],
    *,
    station_id: StationId,
    start: UtcDatetime,
    end: UtcDatetime,
    created_at: UtcDatetime,
    mixed_datums: bool = False,
) -> Suggestion:
    if (end - start) / SUBWINDOW_COUNT < MIN_WINDOW_WIDTH:
        raise core.DiagnosisLimitError(
            f"the window is too short to cut into {SUBWINDOW_COUNT} sub-windows; "
            "widen `from` and `to`"
        )
    pooled = estimate([p.difference_m for p in pairs])
    windows = _windows(pairs, start, end)

    def result(
        bucket: Bucket,
        reason: str,
        *,
        proposal: LevelCorrection | None = None,
        missing: int | None = None,
    ) -> Suggestion:
        if mixed_datums:
            reason = MIXED_DATUMS_NOTE + reason
            proposal = None
        return Suggestion(
            bucket=bucket,
            pooled=pooled,
            windows=windows,
            proposal=proposal,
            pairs_missing=missing,
            reason=reason,
        )

    enough = [w for w in windows if not w.insufficient]
    if len(enough) < 2:
        missing = _shortfall(windows)
        return result(
            "insufficient_data",
            f"Fewer than 2 of {SUBWINDOW_COUNT} sub-windows have "
            f"{MIN_PAIRS_PER_WINDOW} pairs; {missing} more pairs are needed.",
            missing=missing,
        )
    assert pooled.offset_m is not None and pooled.standard_error_m is not None
    if _within_noise(pooled):
        return result(
            "no_correction_justified",
            "The pooled offset is within the noise of the pairs; no correction "
            "is suggested.",
        )
    band = AGREEMENT_SE_FACTOR * pooled.standard_error_m
    offsets = [w.estimate.offset_m for w in enough]
    assert all(o is not None for o in offsets)
    beyond = any(abs(o - pooled.offset_m) > band for o in offsets if o is not None)
    same_sign = all(
        o is not None and math.copysign(1.0, o) == math.copysign(1.0, pooled.offset_m)
        for o in offsets
    )
    if beyond and same_sign:
        return result(
            "consistent_sign_unstable_size",
            "Every sub-window has the same sign but the size varies beyond the "
            "agreement band; the offset may be real but is not a single constant. "
            "No record is proposed.",
        )
    if beyond:
        return result(
            "inconsistent_sign",
            "The sub-windows disagree beyond the agreement band and not all share "
            "the pooled sign. No record is proposed.",
        )
    diagnosis = core.diagnose_stage(pairs, automatic)
    proposal = core.preview_record(
        diagnosis, station_id=station_id, valid_from=start, created_at=created_at
    )
    if proposal is None:
        return result(
            "constant",
            "The sub-windows agree on a constant offset, but it cannot be "
            f"proposed: {diagnosis.recommendation_note}",
        )
    if proposal.method == "linear":
        return result(
            "linear",
            "The sub-windows agree and a linear correction reduces the residual "
            "spread more than a constant one.",
            proposal=proposal,
        )
    return result(
        "constant",
        "The sub-windows agree on a stable constant offset.",
        proposal=proposal,
    )
