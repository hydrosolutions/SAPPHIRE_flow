# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false
"""Pure diagnosis of how the automatic gauge relates to the manual gauge
(Plan 545 M3). Pairing, fit, proposal and the discharge preview are functions of
their inputs only: no I/O, nothing stored, no clock. The apply function of M1 is
used here, in a read-only preview, and nowhere else in Stage 1."""

from __future__ import annotations

import bisect
import statistics
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Literal
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo

import numpy as np

from sapphire_flow.adapters.nepal_local_day import nepal_local_date
from sapphire_flow.services.rating_conversion import RatingConverter, RatingRange
from sapphire_flow.types.ids import LevelCorrectionId
from sapphire_flow.types.level_correction import (
    MAX_SLOPE,
    MAX_SUGGESTED_OFFSET_M,
    WARN_OFFSET_M,
    LevelCorrection,
    StageCorrectionMethod,
    apply_level_correction,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date

    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import StationId
    from sapphire_flow.types.rating_curve import RatingCurve

MIN_PAIRS_CONSTANT = 10
MIN_PAIRS_LINEAR = 20
MIN_SPAN_LINEAR_M = 0.5
MAX_THEIL_SEN_PAIRS = 2_000
MAX_PAIRS = 50_000
MAX_CANDIDATE_EDGES = 2_000_000
"""Manual-to-automatic candidate pairs held at once while pairing."""
DEFAULT_WINDOW = timedelta(minutes=30)
MAX_RATE_M_PER_H = 0.05
LINEAR_GAIN = 0.8
"""Linear is recommended only when its residual spread is strictly below this
share of the constant fit's spread."""
RECENT_DAYS = 7
MIN_MANUAL_READINGS_PER_DAY = 2
MIN_AUTOMATIC_HOURS_PER_DAY = 20
"""A day's automatic mean needs readings in at least this many local hours."""
DEFAULT_TOLERANCE_PCT = 3.0
MAX_LISTED_DAYS = 50
_KATHMANDU = ZoneInfo("Asia/Kathmandu")

SeriesName = Literal["manual", "automatic_raw", "automatic_corrected"]


class DiagnosisLimitError(ValueError):
    """An input exceeds a documented bound of the diagnosis."""


@dataclass(frozen=True, kw_only=True, slots=True)
class StagePoint:
    timestamp: UtcDatetime
    stage_m: float


@dataclass(frozen=True, kw_only=True, slots=True)
class StagePair:
    timestamp: UtcDatetime
    """The manual reading's instant."""
    manual_m: float
    automatic_m: float

    @property
    def difference_m(self) -> float:
        return self.manual_m - self.automatic_m


@dataclass(frozen=True, kw_only=True, slots=True)
class PairingResult:
    pairs: tuple[StagePair, ...]
    dropped_no_automatic: int
    dropped_automatic_taken: int
    dropped_fast_change: int
    rate_unassessed: int
    """Pairs kept because fewer than two automatic readings fell in the window."""


def pair_readings(
    manual: Sequence[StagePoint],
    automatic: Sequence[StagePoint],
    *,
    window: timedelta = DEFAULT_WINDOW,
    max_rate_m_per_h: float = MAX_RATE_M_PER_H,
) -> PairingResult:
    """Pair each manual reading one-to-one with the nearest automatic reading
    inside +-`window`; an automatic reading is used at most once and ties go to the
    earliest automatic reading. A pair is dropped when the automatic stage changes
    by more than `max_rate_m_per_h` across the window."""
    if len(manual) > MAX_PAIRS:
        raise DiagnosisLimitError("too many manual readings to pair")
    autos = sorted(automatic, key=lambda p: p.timestamp)
    times = [p.timestamp for p in autos]
    spans: list[tuple[int, int]] = []
    total_edges = 0
    for reading in manual:
        lo = bisect.bisect_left(times, reading.timestamp - window)
        hi = bisect.bisect_right(times, reading.timestamp + window)
        spans.append((lo, hi))
        total_edges += hi - lo
        if total_edges > MAX_CANDIDATE_EDGES:
            raise DiagnosisLimitError(
                f"more than {MAX_CANDIDATE_EDGES} candidate pairs; narrow the "
                "window or the pairing `window`"
            )
    edges: list[tuple[float, UtcDatetime, UtcDatetime, int, int]] = []
    has_candidate: set[int] = set()
    for m_index, reading in enumerate(manual):
        lo, hi = spans[m_index]
        for a_index in range(lo, hi):
            gap = abs((times[a_index] - reading.timestamp).total_seconds())
            edges.append((gap, times[a_index], reading.timestamp, a_index, m_index))
            has_candidate.add(m_index)
    edges.sort(key=lambda e: e[:3])
    used_auto: set[int] = set()
    matched: dict[int, int] = {}
    for _, _, _, a_index, m_index in edges:
        if a_index in used_auto or m_index in matched:
            continue
        used_auto.add(a_index)
        matched[m_index] = a_index

    pairs: list[StagePair] = []
    fast = 0
    unassessed = 0
    for m_index in sorted(matched):
        reading = manual[m_index]
        lo, hi = spans[m_index]
        local = autos[lo:hi]
        hours = (
            (local[-1].timestamp - local[0].timestamp).total_seconds() / 3600
            if len(local) >= 2
            else 0.0
        )
        if hours > 0:
            stages = [p.stage_m for p in local]
            # The whole range over the window, so an excursion that returns to
            # its starting level still counts as a fast change.
            if (max(stages) - min(stages)) / hours > max_rate_m_per_h:
                fast += 1
                continue
        else:
            unassessed += 1
        pairs.append(
            StagePair(
                timestamp=reading.timestamp,
                manual_m=reading.stage_m,
                automatic_m=autos[matched[m_index]].stage_m,
            )
        )
    return PairingResult(
        pairs=tuple(sorted(pairs, key=lambda p: p.timestamp)),
        dropped_no_automatic=len(manual) - len(has_candidate),
        dropped_automatic_taken=len(has_candidate) - len(matched),
        dropped_fast_change=fast,
        rate_unassessed=unassessed,
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class TheilSenFit:
    slope: float
    offset_at_pivot_m: float
    pivot_stage_m: float
    pairs_used: int
    subsampled: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class Candidate:
    method: StageCorrectionMethod
    offset_m: float
    slope: float
    pivot_stage_m: float | None
    residual_mad_m: float
    within_bounds: bool
    bounds_note: str | None


@dataclass(frozen=True, kw_only=True, slots=True)
class StageDiagnosis:
    pair_count: int
    period_start: UtcDatetime | None
    period_end: UtcDatetime | None
    median_difference_m: float | None
    mean_difference_m: float | None
    spread_mad_m: float | None
    spread_iqr_m: float | None
    stage_min_m: float | None
    stage_max_m: float | None
    theil_sen: TheilSenFit | None
    constant: Candidate | None
    linear: Candidate | None
    linear_unavailable_reason: str | None
    recommended: StageCorrectionMethod | None
    recommendation_note: str
    share_recent_above_range: float | None
    share_recent_below_range: float | None
    recent_readings: int


def _mad(values: np.ndarray) -> float:  # type: ignore[type-arg]
    return float(np.median(np.abs(values - np.median(values))))


def _subsample_indices(count: int) -> np.ndarray:  # type: ignore[type-arg]
    if count <= MAX_THEIL_SEN_PAIRS:
        return np.arange(count)
    return np.unique(np.linspace(0, count - 1, MAX_THEIL_SEN_PAIRS).round().astype(int))


def theil_sen(stages: np.ndarray, diffs: np.ndarray) -> TheilSenFit | None:  # type: ignore[type-arg]
    """Median pairwise slope of `diffs` on `stages` over at most
    `MAX_THEIL_SEN_PAIRS` points chosen by even spacing in time order, so the
    result is deterministic. The offset is the median intercept at the pivot (the
    median stage of ALL pairs)."""
    indices = _subsample_indices(len(stages))
    x, y = stages[indices], diffs[indices]
    first, second = np.triu_indices(len(x), k=1)
    dx = x[second] - x[first]
    keep = dx != 0.0
    if not keep.any():
        return None
    slope = float(np.median((y[second] - y[first])[keep] / dx[keep]))
    pivot = float(np.median(stages))
    offset = float(np.median(diffs - slope * (stages - pivot)))
    return TheilSenFit(
        slope=slope,
        offset_at_pivot_m=offset,
        pivot_stage_m=pivot,
        pairs_used=len(indices),
        subsampled=len(indices) < len(stages),
    )


OFFSET_CAUTION = (
    "A shift of this size usually means a different gauge zero or a datum change, "
    "not sensor drift: check with the surveyor. "
    "The full shift is applied to the water level."
)


def offset_cautions(record: LevelCorrection) -> list[str]:
    """Plain-language warnings for a proposed record; they never block an add."""
    offsets = (record.offset_m, record.offset_end_m)
    return (
        [OFFSET_CAUTION]
        if any(v is not None and abs(v) > WARN_OFFSET_M for v in offsets)
        else []
    )


def _bounds(offset_m: float, slope: float) -> tuple[bool, str | None]:
    if abs(offset_m) > MAX_SUGGESTED_OFFSET_M:
        return False, f"|offset| exceeds {MAX_SUGGESTED_OFFSET_M} m"
    if abs(slope) > MAX_SLOPE:
        return False, f"|slope| exceeds {MAX_SLOPE}"
    return True, None


def _recent_shares(
    automatic: Sequence[StagePoint], low: float, high: float
) -> tuple[float | None, float | None, int]:
    if not automatic:
        return None, None, 0
    end = max(p.timestamp for p in automatic)
    recent = [p for p in automatic if p.timestamp > end - timedelta(days=RECENT_DAYS)]
    above = sum(1 for p in recent if p.stage_m > high)
    below = sum(1 for p in recent if p.stage_m < low)
    return above / len(recent), below / len(recent), len(recent)


def diagnose_stage(
    pairs: Sequence[StagePair], automatic: Sequence[StagePoint]
) -> StageDiagnosis:
    count = len(pairs)
    if count == 0:
        return StageDiagnosis(
            pair_count=0,
            period_start=None,
            period_end=None,
            median_difference_m=None,
            mean_difference_m=None,
            spread_mad_m=None,
            spread_iqr_m=None,
            stage_min_m=None,
            stage_max_m=None,
            theil_sen=None,
            constant=None,
            linear=None,
            linear_unavailable_reason="no pairs",
            recommended=None,
            recommendation_note="No pairs: nothing to propose.",
            share_recent_above_range=None,
            share_recent_below_range=None,
            recent_readings=0,
        )
    ordered = sorted(pairs, key=lambda p: p.timestamp)
    stages = np.array([p.automatic_m for p in ordered])
    diffs = np.array([p.difference_m for p in ordered])
    low, high = float(stages.min()), float(stages.max())
    q1, q3 = np.percentile(diffs, [25, 75])
    median = float(np.median(diffs))
    above, below, recent = _recent_shares(automatic, low, high)

    constant: Candidate | None = None
    linear: Candidate | None = None
    fit: TheilSenFit | None = None
    reason: str | None = None
    if count < MIN_PAIRS_CONSTANT:
        reason = f"fewer than {MIN_PAIRS_CONSTANT} pairs"
        note = f"Too few pairs ({count} < {MIN_PAIRS_CONSTANT}): no record proposed."
        recommended: StageCorrectionMethod | None = None
    else:
        ok, bounds_note = _bounds(median, 0.0)
        constant = Candidate(
            method="constant",
            offset_m=median,
            slope=0.0,
            pivot_stage_m=None,
            residual_mad_m=_mad(diffs - median),
            within_bounds=ok,
            bounds_note=bounds_note,
        )
        if count < MIN_PAIRS_LINEAR:
            reason = f"fewer than {MIN_PAIRS_LINEAR} pairs"
        elif high - low < MIN_SPAN_LINEAR_M:
            reason = f"stage span below {MIN_SPAN_LINEAR_M} m"
        else:
            fit = theil_sen(stages, diffs)
            if fit is None:
                reason = "stage values do not vary"
            else:
                lok, lnote = _bounds(fit.offset_at_pivot_m, fit.slope)
                residual = diffs - (
                    fit.offset_at_pivot_m + fit.slope * (stages - fit.pivot_stage_m)
                )
                linear = Candidate(
                    method="linear",
                    offset_m=fit.offset_at_pivot_m,
                    slope=fit.slope,
                    pivot_stage_m=fit.pivot_stage_m,
                    residual_mad_m=_mad(residual),
                    within_bounds=lok,
                    bounds_note=lnote,
                )
        linear_wins = (
            linear is not None
            and linear.within_bounds
            and linear.residual_mad_m < LINEAR_GAIN * constant.residual_mad_m
        )
        if linear_wins:
            recommended = "linear"
            note = "Linear recommended: it reduces the residual spread."
            if not constant.within_bounds:
                note += f" Constant not storable: {constant.bounds_note}."
        elif constant.within_bounds:
            recommended = "constant"
            note = "Constant offset recommended."
            if linear is not None and not linear.within_bounds:
                note += f" Linear not storable: {linear.bounds_note}."
        else:
            recommended = None
            note = f"Constant offset not storable: {constant.bounds_note}."
    return StageDiagnosis(
        pair_count=count,
        period_start=ordered[0].timestamp,
        period_end=ordered[-1].timestamp,
        median_difference_m=median,
        mean_difference_m=float(np.mean(diffs)),
        spread_mad_m=_mad(diffs),
        spread_iqr_m=float(q3 - q1),
        stage_min_m=low,
        stage_max_m=high,
        theil_sen=fit,
        constant=constant,
        linear=linear,
        linear_unavailable_reason=reason if linear is None else None,
        recommended=recommended,
        recommendation_note=note,
        share_recent_above_range=above,
        share_recent_below_range=below,
        recent_readings=recent,
    )


def preview_record(
    diagnosis: StageDiagnosis,
    *,
    station_id: StationId,
    valid_from: UtcDatetime,
    created_at: UtcDatetime,
) -> LevelCorrection | None:
    """The recommended candidate as an in-memory record, used ONLY to preview the
    discharge effect. It is never stored."""
    candidate = {"constant": diagnosis.constant, "linear": diagnosis.linear}.get(
        diagnosis.recommended or ""
    )
    if (
        candidate is None
        or not candidate.within_bounds
        or diagnosis.period_start is None
        or diagnosis.period_end is None
        or diagnosis.stage_min_m is None
        or diagnosis.stage_max_m is None
        or diagnosis.period_start >= diagnosis.period_end
    ):
        return None
    return LevelCorrection(
        id=LevelCorrectionId(uuid5(NAMESPACE_URL, f"preview:{station_id}")),
        station_id=station_id,
        method=candidate.method,
        offset_m=candidate.offset_m,
        slope=candidate.slope,
        pivot_stage_m=candidate.pivot_stage_m,
        range_min_m=diagnosis.stage_min_m,
        range_max_m=diagnosis.stage_max_m,
        valid_from=valid_from,
        valid_to=None,
        basis="estimated_from_pairs",
        reason="diagnosis preview (never stored)",
        requested_by="preview",
        created_at=created_at,
        fit_start=diagnosis.period_start,
        fit_end=diagnosis.period_end,
    )


def correct_series(
    series: Sequence[StagePoint], record: LevelCorrection
) -> list[StagePoint]:
    return [
        StagePoint(
            timestamp=p.timestamp,
            stage_m=apply_level_correction(p.stage_m, p.timestamp, [record]).value_m,
        )
        for p in series
    ]


# --- discharge preview -----------------------------------------------------


@dataclass(frozen=True, kw_only=True, slots=True)
class DifferingDay:
    day: date
    converted_m3s: float
    reference_m3s: float
    difference_pct: float


@dataclass(frozen=True, kw_only=True, slots=True)
class SectionComparison:
    curve_id: str
    curve_version: int
    valid_from: UtcDatetime
    valid_to: UtcDatetime | None
    rating_type_label: str | None
    days_compared: int
    days_differing: int
    share_within_tolerance: float | None
    median_difference_pct: float | None
    mean_difference_pct: float | None
    max_abs_difference_pct: float | None
    differing: tuple[DifferingDay, ...]
    """The largest differences first, at most `MAX_LISTED_DAYS`."""


@dataclass(frozen=True, kw_only=True, slots=True)
class SeriesComparison:
    series: SeriesName
    readings: int
    gaps: dict[str, int]
    days_without_reference: int
    sections: tuple[SectionComparison, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class EffectRow:
    label: Literal["low", "median", "high"]
    stage_m: float
    corrected_stage_m: float
    raw_m3s: float | None
    corrected_m3s: float | None
    difference_m3s: float | None
    difference_pct: float | None
    gap: str | None = None
    """Set (and the discharges None) when either stage is outside the rating
    table: the converter would return a clamped boundary, which is not an effect."""


@dataclass(frozen=True, kw_only=True, slots=True)
class SectionEffect:
    curve_id: str
    curve_version: int
    rows: tuple[EffectRow, ...]


@dataclass
class _Resolved:
    curves: dict[str, RatingCurve] = field(default_factory=dict)
    converters: dict[str, RatingConverter] = field(default_factory=dict)


def resolve_curve(
    curves: Sequence[RatingCurve], at: UtcDatetime
) -> tuple[RatingCurve | None, str | None]:
    """The curve valid at `at` (half-open validity), or a gap code. An expired
    curve is never used and a tie is never broken."""
    valid = [
        c
        for c in curves
        if c.valid_from <= at and (c.valid_to is None or at < c.valid_to)
    ]
    if valid:
        newest = max(c.valid_from for c in valid)
        top = [c for c in valid if c.valid_from == newest]
        return (top[0], None) if len(top) == 1 else (None, "ambiguous_rating")
    if any(c.valid_to is not None and c.valid_to <= at for c in curves):
        return None, "rating_expired"
    return None, "no_rating_yet"


def _percent(converted: float, reference: float) -> float:
    """Percent difference from the ratio rounded to 4 decimals, so a tolerance of
    3 percent classifies 0.97 against 1.00 as within, not as a float artefact."""
    return round((round(converted / reference, 4) - 1.0) * 100.0, 6)


def compare_with_reference(
    name: SeriesName,
    series: Sequence[StagePoint],
    curves: Sequence[RatingCurve],
    reference: Mapping[date, float],
    *,
    tolerance_pct: float = DEFAULT_TOLERANCE_PCT,
) -> SeriesComparison:
    resolved = _Resolved()
    gaps: dict[str, int] = {}

    def bump(code: str) -> None:
        gaps[code] = gaps.get(code, 0) + 1

    per_day: dict[date, list[tuple[str, float, int]]] = {}
    day_curves: dict[date, set[str]] = {}
    for point in series:
        curve, gap = resolve_curve(curves, point.timestamp)
        if curve is None:
            bump(gap or "no_rating")
            continue
        key = str(curve.id)
        day_curves.setdefault(nepal_local_date(point.timestamp), set()).add(key)
        resolved.curves[key] = curve
        converter = resolved.converters.get(key)
        if converter is None:
            converter = RatingConverter.from_curve(curve)
            resolved.converters[key] = converter
        result = converter.convert(point.stage_m)
        if result.range_flag is not RatingRange.IN_RANGE:
            bump("outside_rating_stage_range")
            continue
        local = point.timestamp.astimezone(_KATHMANDU)
        per_day.setdefault(nepal_local_date(point.timestamp), []).append(
            (key, result.discharge, local.hour)
        )

    by_section: dict[str, list[tuple[date, float, float]]] = {}
    without_reference = 0
    for day, rows in sorted(per_day.items()):
        sections = {key for key, _, _ in rows}
        if len(day_curves[day]) > 1:
            bump("day_spans_two_ratings")
            continue
        hours = {hour for _, _, hour in rows}
        if name == "manual":
            if len(rows) < MIN_MANUAL_READINGS_PER_DAY:
                bump("day_has_too_few_readings")
                continue
        elif len(hours) < MIN_AUTOMATIC_HOURS_PER_DAY:
            bump("day_has_too_few_readings")
            continue
        ref = reference.get(day)
        if ref is None:
            without_reference += 1
            continue
        if ref <= 0.0:
            bump("reference_not_positive")
            continue
        mean_q = statistics.fmean(q for _, q, _ in rows)
        by_section.setdefault(next(iter(sections)), []).append((day, mean_q, ref))

    sections_out: list[SectionComparison] = []
    for key in sorted(by_section, key=lambda k: resolved.curves[k].valid_from):
        curve = resolved.curves[key]
        rows = by_section[key]
        pcts = [(_percent(q, ref), day, q, ref) for day, q, ref in rows]
        differing = sorted(
            (p for p in pcts if abs(p[0]) > tolerance_pct),
            key=lambda p: (-abs(p[0]), p[1]),
        )
        values = [p[0] for p in pcts]
        sections_out.append(
            SectionComparison(
                curve_id=key,
                curve_version=curve.version,
                valid_from=curve.valid_from,
                valid_to=curve.valid_to,
                rating_type_label=curve.rating_type_label,
                days_compared=len(rows),
                days_differing=len(differing),
                share_within_tolerance=1 - len(differing) / len(rows),
                median_difference_pct=statistics.median(values),
                mean_difference_pct=statistics.fmean(values),
                max_abs_difference_pct=max(abs(v) for v in values),
                differing=tuple(
                    DifferingDay(
                        day=day,
                        converted_m3s=q,
                        reference_m3s=ref,
                        difference_pct=pct,
                    )
                    for pct, day, q, ref in differing[:MAX_LISTED_DAYS]
                ),
            )
        )
    return SeriesComparison(
        series=name,
        readings=len(series),
        gaps=dict(sorted(gaps.items())),
        days_without_reference=without_reference,
        sections=tuple(sections_out),
    )


def effect_table(
    automatic: Sequence[StagePoint],
    record: LevelCorrection | None,
    curves: Sequence[RatingCurve],
) -> list[SectionEffect]:
    """Raw versus corrected discharge at the low (10th), median and high (90th
    percentile) automatic stage of each rating section."""
    if record is None:
        return []
    grouped: dict[str, list[float]] = {}
    chosen: dict[str, RatingCurve] = {}
    for point in automatic:
        curve, _ = resolve_curve(curves, point.timestamp)
        if curve is not None:
            grouped.setdefault(str(curve.id), []).append(point.stage_m)
            chosen[str(curve.id)] = curve
    out: list[SectionEffect] = []
    for key in sorted(grouped, key=lambda k: chosen[k].valid_from):
        converter = RatingConverter.from_curve(chosen[key])
        stages = np.array(grouped[key])
        rows: list[EffectRow] = []
        for label, q in (("low", 10), ("median", 50), ("high", 90)):
            stage = float(np.percentile(stages, q))
            corrected = apply_level_correction(
                stage, record.valid_from, [record]
            ).value_m
            raw_result = converter.convert(stage)
            new_result = converter.convert(corrected)
            if (
                raw_result.range_flag is not RatingRange.IN_RANGE
                or new_result.range_flag is not RatingRange.IN_RANGE
            ):
                rows.append(
                    EffectRow(
                        label=label,  # type: ignore[arg-type]
                        stage_m=stage,
                        corrected_stage_m=corrected,
                        raw_m3s=None,
                        corrected_m3s=None,
                        difference_m3s=None,
                        difference_pct=None,
                        gap="stage_outside_rating",
                    )
                )
                continue
            raw_q, new_q = raw_result.discharge, new_result.discharge
            rows.append(
                EffectRow(
                    label=label,  # type: ignore[arg-type]
                    stage_m=stage,
                    corrected_stage_m=corrected,
                    raw_m3s=raw_q,
                    corrected_m3s=new_q,
                    difference_m3s=new_q - raw_q,
                    difference_pct=_percent(new_q, raw_q) if raw_q > 0 else None,
                )
            )
        out.append(
            SectionEffect(
                curve_id=key, curve_version=chosen[key].version, rows=tuple(rows)
            )
        )
    return out
