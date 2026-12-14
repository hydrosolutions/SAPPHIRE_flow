# ruff: noqa: TC001, TC003 -- FastAPI/Pydantic resolve annotations at runtime.
"""On-demand offset suggestion (Stage 2 M4a). Advisory: computed from the existing
overlap pairs, nothing is stored or activated."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sapphire_flow.api.level_correction_diagnosis import (
    ASSUMPTION_FEED_OFFSET_ZERO,
    RATING_FRAME_NOTE,
    DiagnosisBase,
    Gap,
    check_window,
    shift_to_rating_frame,
    unchecked_inputs_gap,
)
from sapphire_flow.services import level_correction_diagnosis as core
from sapphire_flow.services import level_correction_suggestion as rule
from sapphire_flow.services.gauge_link_datum import (
    applied_feed_offset,
    zero_point_difference_m,
    zero_points_unexplained,
)
from sapphire_flow.types.datetime import UtcDatetime
from sapphire_flow.types.level_correction import StageCorrectionMethod

if TYPE_CHECKING:
    from sapphire_flow.api.level_correction_diagnosis import DiagnosisReader
    from sapphire_flow.types.ids import StationId
    from sapphire_flow.types.level_correction import LevelCorrection

SUGGESTION_NOTICE = (
    "Advisory only: computed on request, nothing is stored and nothing is applied."
)


class OffsetEstimateOut(DiagnosisBase):
    offset_m: float | None
    standard_error_m: float | None
    pair_count: int


class WindowOut(OffsetEstimateOut):
    period_start: datetime
    period_end: datetime
    insufficient: bool
    """True: fewer than the minimum pairs; excluded from the agreement check."""


class ProposedRecord(DiagnosisBase):
    method: StageCorrectionMethod
    offset_m: float
    slope: float
    pivot_stage_m: float | None
    range_min_m: float | None
    range_max_m: float | None
    valid_from: datetime
    fit_start: datetime | None
    fit_end: datetime | None
    basis: str


class SuggestionInputs(DiagnosisBase):
    automatic_readings: int
    automatic_by_qc_status: dict[str, int]
    manual_readings: int
    manual_stage_references: list[str]
    pairs: int


class LevelCorrectionSuggestion(DiagnosisBase):
    station_id: str
    window_from: datetime
    window_to: datetime
    notice: str
    bucket: rule.Bucket
    reason: str
    pooled: OffsetEstimateOut
    windows: list[WindowOut]
    proposal: ProposedRecord | None
    pairs_missing: int | None
    provisional: bool
    assumptions: list[str]
    inputs: SuggestionInputs
    gaps: list[Gap]


def _proposed(record: LevelCorrection) -> ProposedRecord:
    method = record.method
    if method == "linear_time":
        raise ValueError("a suggestion never proposes a time-linear correction")
    return ProposedRecord(
        method=method,
        offset_m=record.offset_m,
        slope=record.slope,
        pivot_stage_m=record.pivot_stage_m,
        range_min_m=record.range_min_m,
        range_max_m=record.range_max_m,
        valid_from=record.valid_from,
        fit_start=record.fit_start,
        fit_end=record.fit_end,
        basis=record.basis,
    )


def build_suggestion(
    reader: DiagnosisReader,
    station_id: StationId,
    *,
    start: UtcDatetime,
    end: UtcDatetime,
    now: UtcDatetime,
) -> LevelCorrectionSuggestion:
    check_window(start, end)
    automatic, by_status, automatic_nonfinite = reader.automatic(station_id, start, end)
    manual, references, manual_nonfinite = reader.manual(station_id, start, end)
    link = reader.gauge_link(station_id)
    automatic = shift_to_rating_frame(automatic, applied_feed_offset(link))
    unexplained = zero_points_unexplained(link)
    mixed_datums = len(references) > 1 or unexplained
    pairing = core.pair_readings(manual, automatic, window=core.DEFAULT_WINDOW)
    suggestion = rule.suggest(
        pairing.pairs,
        automatic,
        station_id=station_id,
        start=start,
        end=end,
        created_at=now,
        mixed_datums=mixed_datums,
    )
    record = suggestion.proposal

    gaps: list[Gap] = []
    if not automatic:
        gaps.append(
            Gap(
                code="no_automatic_readings",
                detail="No measured water-level readings (QC passed, raw or "
                "unchecked) in the window.",
            )
        )
    if not manual:
        gaps.append(
            Gap(code="no_manual_readings", detail="No manual stage readings imported.")
        )
    if automatic_nonfinite or manual_nonfinite:
        gaps.append(
            Gap(
                code="non_finite_readings_excluded",
                detail=f"{automatic_nonfinite} automatic and {manual_nonfinite} "
                "manual readings with a NaN or infinite value were excluded.",
            )
        )
    if mixed_datums:
        reasons: list[str] = []
        if len(references) > 1:
            reasons.append(
                "Manual readings use several stage references "
                f"({', '.join(references)})"
            )
        if unexplained:
            reasons.append(
                "The automatic and manual gauge zero points differ by "
                f"{zero_point_difference_m(link):.3f} m and no confirmed feed offset "
                "explains it"
            )
        gaps.append(
            Gap(
                code="mixed_manual_datums",
                detail="; ".join(reasons) + "; no record is proposed.",
            )
        )
    if (unchecked := unchecked_inputs_gap(by_status)) is not None:
        gaps.append(unchecked)
    gaps.append(Gap(code="binding_not_read", detail=RATING_FRAME_NOTE))

    return LevelCorrectionSuggestion(
        station_id=str(station_id),
        window_from=start,
        window_to=end,
        notice=SUGGESTION_NOTICE,
        bucket=suggestion.bucket,
        reason=suggestion.reason,
        pooled=OffsetEstimateOut(
            offset_m=suggestion.pooled.offset_m,
            standard_error_m=suggestion.pooled.standard_error_m,
            pair_count=suggestion.pooled.pair_count,
        ),
        windows=[
            WindowOut(
                offset_m=w.estimate.offset_m,
                standard_error_m=w.estimate.standard_error_m,
                pair_count=w.estimate.pair_count,
                period_start=w.period_start,
                period_end=w.period_end,
                insufficient=w.insufficient,
            )
            for w in suggestion.windows
        ],
        proposal=(None if record is None else _proposed(record)),
        pairs_missing=suggestion.pairs_missing,
        provisional=True,
        assumptions=[ASSUMPTION_FEED_OFFSET_ZERO],
        inputs=SuggestionInputs(
            automatic_readings=len(automatic),
            automatic_by_qc_status=dict(sorted(by_status.items())),
            manual_readings=len(manual),
            manual_stage_references=references,
            pairs=len(pairing.pairs),
        ),
        gaps=gaps,
    )
