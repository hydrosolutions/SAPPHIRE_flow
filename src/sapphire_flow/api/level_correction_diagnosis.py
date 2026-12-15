# ruff: noqa: TC001, TC003 -- FastAPI/Pydantic resolve annotations at runtime.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false
"""Read-only level-correction diagnosis (Plan 545 M3). The only reader of
`manual_stage_readings` and `reference_daily_discharge`. A preview: nothing is
stored, no forecast changes, and no record is applied anywhere."""

from __future__ import annotations

import math
from dataclasses import asdict
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Literal

import sqlalchemy as sa
from pydantic import BaseModel

from sapphire_flow.adapters.nepal_local_day import nepal_day_start, nepal_local_date
from sapphire_flow.db.metadata import (
    manual_stage_readings,
    observations,
    reference_daily_discharge,
    reference_discharge_deliveries,
)
from sapphire_flow.services import level_correction_diagnosis as core
from sapphire_flow.services.gauge_link_datum import applied_feed_offset
from sapphire_flow.store.bafu_unit_read_filter import unit_read_predicate
from sapphire_flow.store.gauge_link_store import PgGaugeLinkStore
from sapphire_flow.store.rating_curve_store import PgRatingCurveStore
from sapphire_flow.types.datetime import UtcDatetime, ensure_utc
from sapphire_flow.types.enums import ObservationSource, QcStatus
from sapphire_flow.types.level_correction import StageCorrectionMethod

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sapphire_flow.types.gauge_link import GaugeLink
    from sapphire_flow.types.ids import StationId
    from sapphire_flow.types.rating_curve import RatingCurve

MAX_WINDOW = timedelta(days=400)
DEFAULT_WINDOW_DAYS = 90
MAX_AUTOMATIC_READINGS = 200_000
MAX_MANUAL_READINGS = core.MAX_PAIRS
MIN_PAIRING_MINUTES = 5
MAX_PAIRING_MINUTES = 120
_NEGATIVE_INFINITY = float("-inf")
_POSITIVE_INFINITY = float("inf")
_ACCEPTED_AUTOMATIC = (QcStatus.QC_PASSED, QcStatus.RAW, QcStatus.QC_UNCHECKED)
PREVIEW_NOTICE = "Preview only: nothing is stored and no forecast changes."
RATING_FRAME_NOTE = (
    "Stage is read as stored (raw stage plus an effective offset of 0). The "
    "feed-to-curve binding evidence is restricted and is not read by this preview, "
    "so a nonzero rating-reference offset is not applied."
)
RATING_FRAME_NOTE_CONFIRMED_OFFSET = (
    "Stage is read as stored plus the confirmed feed offset of the gauge link "
    "(rating-frame stage = stored stage + offset). The feed-to-curve binding "
    "evidence is restricted and is not read by this preview."
)


ASSUMPTION_FEED_OFFSET_ZERO = "feed_offset_assumed_zero"
"""The one assumption every automatic-series result depends on: the rating-reference
offset of the feed is unreadable here, so it is taken as 0."""


class DiagnosisBase(BaseModel):
    model_config = {"extra": "forbid"}


class Gap(DiagnosisBase):
    code: str
    detail: str


class InputsOut(DiagnosisBase):
    automatic_readings: int
    automatic_by_qc_status: dict[str, int]
    manual_readings: int
    manual_stage_references: list[str]
    reference_days: int
    rating_curves: int


class PairsDroppedOut(DiagnosisBase):
    no_automatic_in_window: int
    automatic_already_paired: int
    fast_change: int
    rate_unassessed_kept: int


class TheilSenOut(DiagnosisBase):
    slope: float
    offset_at_pivot_m: float
    pivot_stage_m: float
    pairs_used: int
    subsampled: bool


class CandidateOut(DiagnosisBase):
    method: StageCorrectionMethod
    offset_m: float
    slope: float
    pivot_stage_m: float | None
    residual_mad_m: float
    within_bounds: bool
    bounds_note: str | None


class StageOut(DiagnosisBase):
    pair_count: int
    period_start: datetime | None
    period_end: datetime | None
    median_difference_m: float | None
    mean_difference_m: float | None
    spread_mad_m: float | None
    spread_iqr_m: float | None
    stage_min_m: float | None
    stage_max_m: float | None
    theil_sen: TheilSenOut | None
    constant: CandidateOut | None
    linear: CandidateOut | None
    linear_unavailable_reason: str | None
    recommended: StageCorrectionMethod | None
    recommendation_note: str
    share_recent_above_range: float | None
    share_recent_below_range: float | None
    recent_readings: int
    pairs_dropped: PairsDroppedOut
    provisional: bool
    """True: the proposed record rests on `assumptions`; not a confirmed value."""


class DifferingDayOut(DiagnosisBase):
    day: date
    converted_m3s: float
    reference_m3s: float
    difference_pct: float


class SectionOut(DiagnosisBase):
    curve_id: str
    curve_version: int
    valid_from: datetime
    valid_to: datetime | None
    rating_type_label: str | None
    days_compared: int
    days_differing: int
    share_within_tolerance: float | None
    median_difference_pct: float | None
    mean_difference_pct: float | None
    max_abs_difference_pct: float | None
    differing: list[DifferingDayOut]


class SeriesOut(DiagnosisBase):
    series: Literal["manual", "automatic_raw", "automatic_corrected"]
    readings: int
    gaps: dict[str, int]
    days_without_reference: int
    sections: list[SectionOut]
    provisional: bool
    """True for the automatic series (they depend on the feed offset assumption);
    False for the manual series, which uses the rating directly."""


class EffectRowOut(DiagnosisBase):
    label: Literal["low", "median", "high"]
    stage_m: float
    corrected_stage_m: float
    raw_m3s: float | None
    corrected_m3s: float | None
    difference_m3s: float | None
    difference_pct: float | None
    gap: str | None


class SectionEffectOut(DiagnosisBase):
    curve_id: str
    curve_version: int
    rows: list[EffectRowOut]
    provisional: bool


class DischargeOut(DiagnosisBase):
    reference: Literal["chwrr_daily_discharge"]
    tolerance_pct: float
    rating_frame: str
    series: list[SeriesOut]
    effect: list[SectionEffectOut]


class GaugeZeroPointOut(DiagnosisBase):
    zero_point_masl: float | None
    datum_status: Literal["assumed", "confirmed"]
    feed_offset_m: float | None


class GaugeLinkOut(DiagnosisBase):
    """Read-only; a confirmed automatic feed offset is applied in the rating frame."""

    location_id: str
    automatic: GaugeZeroPointOut | None
    manual: GaugeZeroPointOut | None


def _gauge_link_out(link: GaugeLink | None) -> GaugeLinkOut | None:
    if link is None:
        return None
    return GaugeLinkOut(
        location_id=str(link.location_id),
        automatic=None
        if link.automatic is None
        else GaugeZeroPointOut(
            **{k: getattr(link.automatic, k) for k in GaugeZeroPointOut.model_fields}
        ),
        manual=None
        if link.manual is None
        else GaugeZeroPointOut(
            **{k: getattr(link.manual, k) for k in GaugeZeroPointOut.model_fields}
        ),
    )


class LevelCorrectionDiagnosis(DiagnosisBase):
    station_id: str
    window_from: datetime
    window_to: datetime
    pairing_window_minutes: int
    preview: str
    assumptions: list[str]
    """Assumptions the provisional results rest on (see the `provisional` fields)."""
    inputs: InputsOut
    stage: StageOut
    discharge: DischargeOut
    gaps: list[Gap]
    gauge_link: GaugeLinkOut | None


def _stage_points(rows: list[tuple[datetime, float]]) -> list[core.StagePoint]:
    return [core.StagePoint(timestamp=ensure_utc(ts), stage_m=v) for ts, v in rows]


class DiagnosisReader:
    """Bounded reads for one station and window. Nothing here writes."""

    def __init__(self, conn: sa.Connection) -> None:
        self._conn = conn

    def automatic(
        self, station_id: StationId, start: UtcDatetime, end: UtcDatetime
    ) -> tuple[list[core.StagePoint], dict[str, int], int]:
        o = observations
        rows = self._conn.execute(
            sa.select(o.c.timestamp, o.c.value, o.c.qc_status)
            .where(
                o.c.station_id == station_id,
                o.c.parameter == "water_level",
                o.c.source == ObservationSource.MEASURED.value,
                o.c.timestamp >= start,
                o.c.timestamp < end,
                o.c.value.is_not(None),
                o.c.qc_status.in_([s.value for s in _ACCEPTED_AUTOMATIC]),
                unit_read_predicate(o),
            )
            .order_by(o.c.timestamp)
            .limit(MAX_AUTOMATIC_READINGS + 1)
        ).all()
        if len(rows) > MAX_AUTOMATIC_READINGS:
            raise core.DiagnosisLimitError(
                f"more than {MAX_AUTOMATIC_READINGS} automatic readings in the window; "
                "narrow `from` and `to`"
            )
        finite = [(ts, float(v), st) for ts, v, st in rows if math.isfinite(v)]
        by_status: dict[str, int] = {}
        for _, _, status in finite:
            by_status[status] = by_status.get(status, 0) + 1
        return (
            _stage_points([(ts, v) for ts, v, _ in finite]),
            by_status,
            len(rows) - len(finite),
        )

    def manual(
        self, station_id: StationId, start: UtcDatetime, end: UtcDatetime
    ) -> tuple[list[core.StagePoint], list[str], int]:
        m = manual_stage_readings
        rows = self._conn.execute(
            sa.select(m.c.timestamp, m.c.stage_m, m.c.stage_reference)
            .where(
                m.c.station_id == station_id,
                m.c.superseded_at.is_(None),
                m.c.timestamp >= start,
                m.c.timestamp < end,
            )
            .order_by(m.c.timestamp)
            .limit(MAX_MANUAL_READINGS + 1)
        ).all()
        if len(rows) > MAX_MANUAL_READINGS:
            raise core.DiagnosisLimitError(
                f"more than {MAX_MANUAL_READINGS} manual readings in the window; "
                "narrow `from` and `to`"
            )
        finite = [(ts, float(v), ref) for ts, v, ref in rows if math.isfinite(v)]
        return (
            _stage_points([(ts, v) for ts, v, _ in finite]),
            sorted({ref for _, _, ref in finite}),
            len(rows) - len(finite),
        )

    def digest_automatic(
        self,
        station_id: StationId,
        start: UtcDatetime,
        end: UtcDatetime,
        stage_range: tuple[float, float] | None,
    ) -> Iterator[tuple[datetime, float, str]]:
        """The exact accepted automatic rows of a fit window, in order, streamed
        (the preview digest hashes them one by one)."""
        o = observations
        where = [
            o.c.station_id == station_id,
            o.c.parameter == "water_level",
            o.c.source == ObservationSource.MEASURED.value,
            o.c.timestamp >= start,
            o.c.timestamp < end,
            o.c.value.is_not(None),
            o.c.qc_status.in_([s.value for s in _ACCEPTED_AUTOMATIC]),
            unit_read_predicate(o),
        ]
        if stage_range is not None:
            where += [o.c.value >= stage_range[0], o.c.value <= stage_range[1]]
        result = self._conn.execute(
            sa.select(o.c.timestamp, o.c.value, o.c.qc_status)
            .where(*where)
            .order_by(o.c.timestamp, o.c.id)
            .execution_options(yield_per=10_000)
        )
        for count, (ts, value, status) in enumerate(result, start=1):
            if count > MAX_AUTOMATIC_READINGS:
                raise core.DiagnosisLimitError(
                    f"more than {MAX_AUTOMATIC_READINGS} automatic readings in the "
                    "fit window; narrow it"
                )
            yield ts, float(value), status

    def digest_manual(
        self,
        station_id: StationId,
        start: UtcDatetime,
        end: UtcDatetime,
        stage_range: tuple[float, float] | None,
    ) -> Iterator[tuple[datetime, float, str]]:
        m = manual_stage_readings
        where = [
            m.c.station_id == station_id,
            m.c.superseded_at.is_(None),
            m.c.timestamp >= start,
            m.c.timestamp < end,
        ]
        if stage_range is not None:
            where += [m.c.stage_m >= stage_range[0], m.c.stage_m <= stage_range[1]]
        result = self._conn.execute(
            sa.select(m.c.timestamp, m.c.stage_m, m.c.stage_reference)
            .where(*where)
            .order_by(m.c.timestamp, m.c.id)
            .execution_options(yield_per=10_000)
        )
        for count, (ts, value, reference) in enumerate(result, start=1):
            if count > MAX_MANUAL_READINGS:
                raise core.DiagnosisLimitError(
                    f"more than {MAX_MANUAL_READINGS} manual readings in the fit "
                    "window; narrow it"
                )
            yield ts, float(value), reference

    def reference_deliveries(self, station_id: StationId) -> list[tuple[str, str]]:
        d = reference_discharge_deliveries
        return [
            (delivery_id, sha)
            for delivery_id, sha in self._conn.execute(
                sa.select(d.c.delivery_id, d.c.source_sha256)
                .where(d.c.station_id == station_id)
                .order_by(d.c.delivery_id)
            )
        ]

    def overlap(self, station_id: StationId) -> tuple[UtcDatetime, UtcDatetime] | None:
        """The span both the manual and the automatic series cover, as a half-open
        window, or None. Four edge lookups (first and last row of each
        series) that walk the station/timestamp index and filter per row, so a
        series with few acceptable rows scans more. Bounded by the route's
        statement timeout; not measured at production size."""
        o, m = observations, manual_stage_readings
        automatic_filter = (
            o.c.station_id == station_id,
            o.c.parameter == "water_level",
            o.c.source == ObservationSource.MEASURED.value,
            o.c.value.is_not(None),
            o.c.value > _NEGATIVE_INFINITY,
            o.c.value < _POSITIVE_INFINITY,
            o.c.qc_status.in_([s.value for s in _ACCEPTED_AUTOMATIC]),
            unit_read_predicate(o),
        )
        manual_filter = (
            m.c.station_id == station_id,
            m.c.superseded_at.is_(None),
            m.c.stage_m > _NEGATIVE_INFINITY,
            m.c.stage_m < _POSITIVE_INFINITY,
        )

        def edge(
            column: sa.ColumnElement[datetime],
            where: tuple[sa.ColumnElement[bool], ...],
            *,
            last: bool,
        ) -> datetime | None:
            ordering = column.desc() if last else column.asc()
            return self._conn.execute(
                sa.select(column).where(*where).order_by(ordering).limit(1)
            ).scalar()

        first_auto = edge(o.c.timestamp, automatic_filter, last=False)
        last_auto = edge(o.c.timestamp, automatic_filter, last=True)
        first_manual = edge(m.c.timestamp, manual_filter, last=False)
        last_manual = edge(m.c.timestamp, manual_filter, last=True)
        if None in (first_auto, last_auto, first_manual, last_manual):
            return None
        assert first_auto and last_auto and first_manual and last_manual
        first_auto, last_auto = ensure_utc(first_auto), ensure_utc(last_auto)
        first_manual, last_manual = ensure_utc(first_manual), ensure_utc(last_manual)
        start, last = max(first_auto, first_manual), min(last_auto, last_manual)
        if start > last:
            return None
        return start, ensure_utc(last + timedelta(microseconds=1))

    def reference(
        self, station_id: StationId, first: date, last: date
    ) -> dict[date, float]:
        r = reference_daily_discharge
        rows = self._conn.execute(
            sa.select(r.c.day, r.c.discharge_m3s).where(
                r.c.station_id == station_id, r.c.day >= first, r.c.day <= last
            )
        )
        return {day: float(v) for day, v in rows}

    def gauge_link(self, station_id: StationId) -> GaugeLink | None:
        return PgGaugeLinkStore(self._conn).fetch_for_station(station_id)

    def curves(self, station_id: StationId) -> list[RatingCurve]:
        return PgRatingCurveStore(self._conn).fetch_all_curves_for_station(station_id)


def _complete_days(start: UtcDatetime, end: UtcDatetime) -> set[date]:
    day = nepal_local_date(start)
    out: set[date] = set()
    while True:
        following = day + timedelta(days=1)
        if nepal_day_start(following) > end:
            return out
        if nepal_day_start(day) >= start:
            out.add(day)
        day = following


def _only_days(series: list[core.StagePoint], days: set[date]) -> list[core.StagePoint]:
    return [p for p in series if nepal_local_date(p.timestamp) in days]


def _unchecked_counts(by_status: dict[str, int]) -> str:
    return ", ".join(
        f"{by_status[status.value]} {status.value}"
        for status in (QcStatus.RAW, QcStatus.QC_UNCHECKED)
        if status.value in by_status
    )


def unchecked_inputs_gap(by_status: dict[str, int]) -> Gap | None:
    if not {QcStatus.RAW.value, QcStatus.QC_UNCHECKED.value} & by_status.keys():
        return None
    return Gap(
        code="unchecked_inputs",
        detail="Some automatic readings have not been quality-checked "
        f"({_unchecked_counts(by_status)}); the result rests on them.",
    )


def check_window(start: UtcDatetime, end: UtcDatetime) -> None:
    if not start < end:
        raise core.DiagnosisLimitError("`from` must be before `to`")
    if end - start > MAX_WINDOW:
        raise core.DiagnosisLimitError(
            f"the window may not exceed {MAX_WINDOW.days} days"
        )


def shift_to_rating_frame(
    series: list[core.StagePoint], feed_offset: float | None
) -> list[core.StagePoint]:
    if feed_offset is None:
        return series
    return [
        core.StagePoint(timestamp=p.timestamp, stage_m=p.stage_m + feed_offset)
        for p in series
    ]


def build_diagnosis(
    reader: DiagnosisReader,
    station_id: StationId,
    *,
    start: UtcDatetime,
    end: UtcDatetime,
    pairing_window_minutes: int,
    now: UtcDatetime,
    tolerance_pct: float = core.DEFAULT_TOLERANCE_PCT,
) -> LevelCorrectionDiagnosis:
    check_window(start, end)
    if not MIN_PAIRING_MINUTES <= pairing_window_minutes <= MAX_PAIRING_MINUTES:
        raise core.DiagnosisLimitError(
            f"`window` must be {MIN_PAIRING_MINUTES}-{MAX_PAIRING_MINUTES} minutes"
        )
    automatic, by_status, automatic_nonfinite = reader.automatic(station_id, start, end)
    link = reader.gauge_link(station_id)
    feed_offset = applied_feed_offset(link)
    automatic = shift_to_rating_frame(automatic, feed_offset)
    frame_note = (
        RATING_FRAME_NOTE if feed_offset is None else RATING_FRAME_NOTE_CONFIRMED_OFFSET
    )
    manual, references, manual_nonfinite = reader.manual(station_id, start, end)
    curves = reader.curves(station_id)
    days = _complete_days(start, end)
    reference_days = reader.reference(
        station_id, nepal_local_date(start), nepal_local_date(ensure_utc(end))
    )
    reference = {day: v for day, v in reference_days.items() if day in days}

    pairing = core.pair_readings(
        manual, automatic, window=timedelta(minutes=pairing_window_minutes)
    )
    diagnosis = core.diagnose_stage(pairing.pairs, automatic)
    record = core.preview_record(
        diagnosis, station_id=station_id, valid_from=start, created_at=now
    )
    corrected = core.correct_series(automatic, record) if record is not None else []

    series = [
        core.compare_with_reference(
            "manual",
            _only_days(manual, days),
            curves,
            reference,
            tolerance_pct=tolerance_pct,
        ),
        core.compare_with_reference(
            "automatic_raw",
            _only_days(automatic, days),
            curves,
            reference,
            tolerance_pct=tolerance_pct,
        ),
    ]
    if record is not None:
        series.append(
            core.compare_with_reference(
                "automatic_corrected",
                _only_days(corrected, days),
                curves,
                reference,
                tolerance_pct=tolerance_pct,
            )
        )
    effect = core.effect_table(automatic, record, curves)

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
    if not curves:
        gaps.append(Gap(code="no_rating_curves", detail="The station has no rating."))
    if not reference:
        gaps.append(
            Gap(
                code="no_reference_discharge",
                detail="No CHWRR daily discharge on complete days of the window.",
            )
        )
    if automatic_nonfinite or manual_nonfinite:
        gaps.append(
            Gap(
                code="non_finite_readings_excluded",
                detail=f"{automatic_nonfinite} automatic and {manual_nonfinite} "
                "manual readings with a NaN or infinite value were excluded.",
            )
        )
    if (unchecked := unchecked_inputs_gap(by_status)) is not None:
        gaps.append(unchecked)
    gaps.append(Gap(code="binding_not_read", detail=frame_note))

    provisional = feed_offset is None
    stage = StageOut.model_validate(
        asdict(diagnosis)
        | {
            "pairs_dropped": {
                "no_automatic_in_window": pairing.dropped_no_automatic,
                "automatic_already_paired": pairing.dropped_automatic_taken,
                "fast_change": pairing.dropped_fast_change,
                "rate_unassessed_kept": pairing.rate_unassessed,
            },
            "provisional": provisional,
        }
    )
    return LevelCorrectionDiagnosis(
        station_id=str(station_id),
        window_from=start,
        window_to=end,
        pairing_window_minutes=pairing_window_minutes,
        preview=PREVIEW_NOTICE,
        assumptions=[ASSUMPTION_FEED_OFFSET_ZERO] if provisional else [],
        inputs=InputsOut(
            automatic_readings=len(automatic),
            automatic_by_qc_status=dict(sorted(by_status.items())),
            manual_readings=len(manual),
            manual_stage_references=references,
            reference_days=len(reference),
            rating_curves=len(curves),
        ),
        stage=stage,
        discharge=DischargeOut(
            reference="chwrr_daily_discharge",
            tolerance_pct=tolerance_pct,
            rating_frame=frame_note,
            series=[
                SeriesOut.model_validate(
                    asdict(s) | {"provisional": provisional and s.series != "manual"}
                )
                for s in series
            ],
            effect=[
                SectionEffectOut.model_validate(
                    asdict(e) | {"provisional": provisional}
                )
                for e in effect
            ],
        ),
        gaps=gaps,
        gauge_link=_gauge_link_out(link),
    )
