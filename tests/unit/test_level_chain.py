from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

import pytest

from sapphire_flow.services.level_chain import (
    CorrectionState,
    ExtrapolationLimits,
    InputCorrection,
    LevelStatus,
    correction_in_force,
    forecast_level,
    threshold_to_discharge,
)
from sapphire_flow.services.rating_conversion import RatingConverter
from sapphire_flow.types.datetime import UtcDatetime
from sapphire_flow.types.enums import InterpolationMethod
from sapphire_flow.types.ids import LevelCorrectionId, RatingCurveId, StationId
from sapphire_flow.types.level_correction import (
    FrozenLevelCorrection,
    LevelCorrection,
    apply_level_correction,
)
from sapphire_flow.types.rating_curve import RatingCurve

T0 = UtcDatetime(datetime(2026, 12, 1, tzinfo=UTC))
AT = UtcDatetime(datetime(2026, 12, 10, tzinfo=UTC))
STATION = StationId(uuid4())
LIMITS = ExtrapolationLimits(above_top_m=1.0, below_bottom_discharge_fraction=0.5)
CORRECTED = InputCorrection.CORRECTED
PLAIN = InputCorrection.NOT_CORRECTED


def curve(
    points: list[tuple[float, float]],
    interpolation: InterpolationMethod = InterpolationMethod.LINEAR,
) -> RatingCurve:
    return RatingCurve(
        id=RatingCurveId(uuid4()),
        station_id=STATION,
        version=1,
        valid_from=T0,
        valid_to=None,
        points=[{"water_level": h, "discharge": q} for h, q in points],
        interpolation=interpolation,
        uploaded_by=None,
        created_at=T0,
    )


WORKED = curve([(2.0, 100.0), (2.5, 160.0)])
WIDE = curve([(0.0, 5.0), (5.0, 100.0), (20.0, 600.0)])


def record(
    method: str = "constant",
    *,
    offset: float = 0.03,
    slope: float = 0.0,
    pivot: float | None = None,
    stage_range: tuple[float, float] | None = (0.0, 20.0),
    valid_from: datetime = T0,
    valid_to: datetime | None = None,
    offset_end: float | None = None,
    confirmed: bool = True,
    confirmed_at: datetime | None = T0,
) -> LevelCorrection:
    time_linear = method == "linear_time"
    return LevelCorrection(
        id=LevelCorrectionId(uuid4()),
        station_id=STATION,
        method=cast("Any", method),
        offset_m=offset,
        slope=slope,
        pivot_stage_m=pivot,
        range_min_m=None if time_linear or stage_range is None else stage_range[0],
        range_max_m=None if time_linear or stage_range is None else stage_range[1],
        valid_from=UtcDatetime(valid_from),
        valid_to=None if valid_to is None else UtcDatetime(valid_to),
        basis="estimated_from_pairs",
        reason="test",
        requested_by="a",
        created_at=T0,
        confirmed_by="b" if confirmed else None,
        confirmed_at=UtcDatetime(confirmed_at) if confirmed and confirmed_at else None,
        fit_start=T0,
        fit_end=T0 + timedelta(days=1),
        offset_end_m=offset_end,
    )


def level(
    q: float,
    table: RatingCurve | None = WORKED,
    *,
    e: float = 0.05,
    correction: LevelCorrection | None = None,
    mode: InputCorrection = PLAIN,
    at: datetime = AT,
    limits: ExtrapolationLimits = LIMITS,
):
    return forecast_level(
        q,
        curve=table,
        gauge_offset_m=e,
        correction=correction,
        at=at,
        input_correction=mode,
        limits=limits,
    )


CORRECTIONS = {
    "constant": record("constant", offset=0.03),
    "constant_big": record("constant", offset=3.9),
    "linear_up": record("linear", offset=0.1, slope=0.2, pivot=2.0),
    "linear_down": record("linear", offset=-0.1, slope=-0.2, pivot=2.0),
    "linear_clamp": record("linear", offset=3.9, slope=0.2, pivot=0.0),
    "linear_narrow_range": record(
        "linear", offset=0.1, slope=0.2, pivot=2.0, stage_range=(1.0, 3.0)
    ),
    "time_linear": record(
        "linear_time",
        offset=0.02,
        offset_end=0.3,
        valid_from=AT - timedelta(days=5),
        valid_to=AT + timedelta(days=5),
    ),
}


class TestWorkedExample:
    def test_phase1_does_not_remove_the_correction(self) -> None:
        corr = record("constant", offset=0.03)
        result = level(130.0, correction=corr, mode=PLAIN)
        assert result.level_m == pytest.approx(2.20)
        assert result.correction_state is CorrectionState.NOT_USED
        assert result.correction_id == corr.id

    def test_full_chain_removes_the_correction(self) -> None:
        corr = record("constant", offset=0.03)
        result = level(133.6, correction=corr, mode=CORRECTED)
        assert result.level_m == pytest.approx(2.20)
        assert result.correction_state is CorrectionState.APPLIED

    def test_input_numbers_of_the_example(self) -> None:
        converter = RatingConverter.from_curve(WORKED)
        assert converter.convert(2.15).discharge == pytest.approx(118.0)
        assert converter.convert(2.18).discharge == pytest.approx(121.6)

    def test_phase1_level_ignores_the_correction_size(self) -> None:
        small = level(130.0, correction=record(offset=0.03))
        large = level(130.0, correction=record(offset=0.5))
        assert small.level_m == large.level_m == pytest.approx(2.20)

    def test_no_correction_full_chain_is_uncorrected(self) -> None:
        result = level(130.0, correction=None, mode=CORRECTED)
        assert result.level_m == pytest.approx(2.20)
        assert result.correction_state is CorrectionState.UNCORRECTED


class TestRoundTrip:
    @pytest.mark.parametrize("name", list(CORRECTIONS))
    @pytest.mark.parametrize("raw", [0.4, 1.0, 2.0, 3.5, 4.9, 7.0])
    def test_corrected_input_returns_to_the_sensor_level(
        self, name: str, raw: float
    ) -> None:
        corr, e = CORRECTIONS[name], 0.05
        corrected = apply_level_correction(raw + e, AT, [corr]).value_m
        q = RatingConverter.from_curve(WIDE).convert(corrected).discharge
        result = level(q, WIDE, e=e, correction=corr, mode=CORRECTED)
        assert result.status is LevelStatus.IN_RANGE
        assert result.level_m == pytest.approx(raw, abs=1e-9)

    @pytest.mark.parametrize("name", list(CORRECTIONS))
    def test_uncorrected_input_returns_to_the_sensor_level(self, name: str) -> None:
        q = RatingConverter.from_curve(WIDE).convert(3.05).discharge
        result = level(q, WIDE, e=0.05, correction=CORRECTIONS[name], mode=PLAIN)
        assert result.level_m == pytest.approx(3.0, abs=1e-9)

    def test_frozen_record_is_accepted(self) -> None:
        corr = CORRECTIONS["linear_up"].freeze(0.05)
        assert isinstance(corr, FrozenLevelCorrection)
        raw = 2.0
        corrected = apply_level_correction(raw + 0.05, AT, [corr]).value_m
        q = RatingConverter.from_curve(WIDE).convert(corrected).discharge
        result = level(q, WIDE, correction=corr, mode=CORRECTED)
        assert result.level_m == pytest.approx(raw, abs=1e-9)


class TestMonotonicity:
    @pytest.mark.parametrize("name", list(CORRECTIONS))
    @pytest.mark.parametrize("mode", [PLAIN, CORRECTED])
    def test_level_never_falls_as_discharge_rises(
        self, name: str, mode: InputCorrection
    ) -> None:
        levels = [
            level(q, WIDE, correction=CORRECTIONS[name], mode=mode).level_m
            for q in range(6, 590, 7)
        ]
        shown = [v for v in levels if v is not None]
        assert len(shown) == len(levels)
        assert all(b >= a - 1e-12 for a, b in zip(shown, shown[1:], strict=False))


class TestTimeLinearEnd:
    def test_after_the_end_is_uncorrected_not_identity_of_the_record(self) -> None:
        corr = CORRECTIONS["time_linear"]
        after = corr.valid_to + timedelta(hours=1)  # type: ignore[operator]
        assert correction_in_force([corr], after) is None
        result = level(130.0, correction=corr, mode=CORRECTED, at=after)
        assert result.correction_state is CorrectionState.UNCORRECTED
        assert result.correction_id is None
        assert result.level_m == level(130.0, mode=CORRECTED, at=after).level_m

    def test_last_instant_before_the_end_still_applies(self) -> None:
        corr = CORRECTIONS["time_linear"]
        before = corr.valid_to - timedelta(seconds=1)  # type: ignore[operator]
        result = level(130.0, correction=corr, mode=CORRECTED, at=before)
        assert result.correction_state is CorrectionState.APPLIED


class TestTables:
    def test_no_table_is_expired(self) -> None:
        result = level(130.0, None)
        assert result.status is LevelStatus.TABLE_EXPIRED
        assert result.level_m is None

    def test_nonfinite_discharge_is_not_convertible(self) -> None:
        assert level(float("nan")).status is LevelStatus.NOT_CONVERTIBLE

    def test_plateau_is_ambiguous(self) -> None:
        plateau = curve([(1.0, 10.0), (2.0, 10.0), (3.0, 50.0)])
        assert level(10.0, plateau).status is LevelStatus.AMBIGUOUS_PLATEAU
        assert level(30.0, plateau).level_m == pytest.approx(2.5 - 0.05)

    def test_exact_table_hit(self) -> None:
        result = level(160.0)
        assert result.status is LevelStatus.IN_RANGE
        assert result.level_m == pytest.approx(2.45)


class TestExtrapolationAbove:
    def test_labelled_with_metres_over_the_top(self) -> None:
        result = level(190.0)
        assert result.status is LevelStatus.EXTRAPOLATED_ABOVE
        assert result.metres_above_table_top == pytest.approx(0.25)
        assert result.level_m == pytest.approx(2.75 - 0.05)

    def test_exactly_at_the_limit_is_shown(self) -> None:
        result = level(280.0)
        assert result.status is LevelStatus.EXTRAPOLATED_ABOVE
        assert result.metres_above_table_top == pytest.approx(1.0)

    def test_just_beyond_the_limit_shows_no_level(self) -> None:
        result = level(280.5)
        assert result.status is LevelStatus.BEYOND_LIMIT
        assert result.level_m is None

    def test_limit_is_a_parameter(self) -> None:
        wide = ExtrapolationLimits(above_top_m=2.0, below_bottom_discharge_fraction=0.5)
        assert level(280.5, limits=wide).status is LevelStatus.EXTRAPOLATED_ABOVE

    def test_plateau_top_segment_is_beyond_limit(self) -> None:
        top_plateau = curve([(1.0, 10.0), (2.0, 50.0), (3.0, 50.0)])
        assert level(60.0, top_plateau).status is LevelStatus.BEYOND_LIMIT

    def test_log_linear_table_is_not_extrapolated(self) -> None:
        log_table = curve([(1.0, 10.0), (2.0, 100.0)], InterpolationMethod.LOG_LINEAR)
        assert level(100.0, log_table).status is LevelStatus.IN_RANGE
        assert level(101.0, log_table).status is LevelStatus.BEYOND_LIMIT

    def test_extrapolated_level_still_has_the_correction_removed(self) -> None:
        corr = record(offset=0.03, stage_range=(0.0, 10.0))
        result = level(190.0, correction=corr, mode=CORRECTED)
        assert result.level_m == pytest.approx(2.75 - 0.03 - 0.05)


class TestExtrapolationBelow:
    def test_down_to_half_the_bottom_discharge(self) -> None:
        result = level(50.0)
        assert result.status is LevelStatus.EXTRAPOLATED_BELOW
        assert result.level_m == pytest.approx(2.0 - 50 * 0.5 / 60 - 0.05)

    def test_under_the_floor_is_beyond_limit(self) -> None:
        assert level(49.0).status is LevelStatus.BEYOND_LIMIT

    def test_bottom_discharge_zero_is_beyond_limit(self) -> None:
        zero = curve([(1.0, 0.0), (2.0, 50.0)])
        assert level(-1.0, zero).status is LevelStatus.BEYOND_LIMIT

    def test_log_linear_table_below_is_beyond_limit(self) -> None:
        log_table = curve([(1.0, 10.0), (2.0, 100.0)], InterpolationMethod.LOG_LINEAR)
        assert level(9.0, log_table).status is LevelStatus.BEYOND_LIMIT


class TestAbovePairedRange:
    def test_flagged_when_the_frame_level_exceeds_the_checked_range(self) -> None:
        corr = record(offset=0.03, stage_range=(0.0, 2.1))
        result = level(130.0, correction=corr, mode=PLAIN)
        assert result.above_paired_range is True
        assert result.level_m == pytest.approx(2.20)

    def test_not_flagged_inside_the_range(self) -> None:
        corr = record(offset=0.03, stage_range=(0.0, 3.0))
        assert level(130.0, correction=corr).above_paired_range is False

    def test_time_linear_has_no_range_to_exceed(self) -> None:
        corr = CORRECTIONS["time_linear"]
        assert level(130.0, correction=corr).above_paired_range is False


class TestThresholds:
    def test_worked_example_forward(self) -> None:
        result = threshold_to_discharge(
            2.10,
            curve=WORKED,
            gauge_offset_m=0.05,
            correction=record(),
            at=AT,
            input_correction=PLAIN,
        )
        assert result.discharge == pytest.approx(118.0)
        corrected = threshold_to_discharge(
            2.10,
            curve=WORKED,
            gauge_offset_m=0.05,
            correction=record(),
            at=AT,
            input_correction=CORRECTED,
        )
        assert corrected.discharge == pytest.approx(121.6)

    @pytest.mark.parametrize("name", list(CORRECTIONS))
    @pytest.mark.parametrize("mode", [PLAIN, CORRECTED])
    def test_discharge_comparison_equals_level_comparison(
        self, name: str, mode: InputCorrection
    ) -> None:
        corr = CORRECTIONS[name]
        mismatches = []
        for threshold in (0.5, 1.5, 3.0, 4.5, 6.0):
            qt = threshold_to_discharge(
                threshold,
                curve=WIDE,
                gauge_offset_m=0.05,
                correction=corr,
                at=AT,
                input_correction=mode,
            ).discharge
            assert qt is not None
            for q in range(10, 590, 13):
                lv = level(q, WIDE, correction=corr, mode=mode).level_m
                assert lv is not None
                if (q > qt) != (lv > threshold) and abs(q - qt) > 1e-6:
                    mismatches.append((threshold, q))
        assert mismatches == []

    def test_above_the_table_is_labelled_extrapolated(self) -> None:
        result = threshold_to_discharge(
            3.5,
            curve=WORKED,
            gauge_offset_m=0.0,
            correction=None,
            at=AT,
            input_correction=PLAIN,
        )
        assert result.status is LevelStatus.EXTRAPOLATED_ABOVE

    def test_log_linear_is_not_convertible(self) -> None:
        log_table = curve([(1.0, 10.0), (2.0, 100.0)], InterpolationMethod.LOG_LINEAR)
        result = threshold_to_discharge(
            1.5,
            curve=log_table,
            gauge_offset_m=0.0,
            correction=None,
            at=AT,
            input_correction=PLAIN,
        )
        assert result.status is LevelStatus.NOT_CONVERTIBLE
        assert result.discharge is None

    def test_negative_extrapolated_discharge_is_not_convertible(self) -> None:
        result = threshold_to_discharge(
            0.0,
            curve=curve([(1.0, 1.0), (2.0, 50.0)]),
            gauge_offset_m=0.0,
            correction=None,
            at=AT,
            input_correction=PLAIN,
        )
        assert result.status is LevelStatus.NOT_CONVERTIBLE

    def test_no_table_is_expired(self) -> None:
        result = threshold_to_discharge(
            1.0,
            curve=None,
            gauge_offset_m=0.0,
            correction=None,
            at=AT,
            input_correction=PLAIN,
        )
        assert result.status is LevelStatus.TABLE_EXPIRED

    def test_plateau_is_the_documented_exception(self) -> None:
        plateau = curve([(1.0, 10.0), (2.0, 10.0), (3.0, 50.0)])
        qt = threshold_to_discharge(
            1.5,
            curve=plateau,
            gauge_offset_m=0.0,
            correction=None,
            at=AT,
            input_correction=PLAIN,
        ).discharge
        assert qt == 10.0
        assert level(10.0, plateau, e=0.0).status is LevelStatus.AMBIGUOUS_PLATEAU


class TestCorrectionInForce:
    def test_open_ended_confirmed_record_applies_until_replaced(self) -> None:
        corr = record(valid_from=T0)
        assert correction_in_force([corr], AT + timedelta(days=400)) is corr

    def test_unconfirmed_record_is_ignored(self) -> None:
        assert correction_in_force([record(confirmed=False)], AT) is None

    def test_confirmed_after_the_instant_is_ignored(self) -> None:
        late = record(confirmed_at=AT + timedelta(hours=1))
        assert correction_in_force([late], AT) is None

    def test_ended_record_is_not_in_force_after_its_end(self) -> None:
        ended = record(valid_to=AT)
        assert correction_in_force([ended], AT) is None
        assert correction_in_force([ended], AT - timedelta(seconds=1)) is ended

    def test_record_not_yet_started_is_ignored(self) -> None:
        future = record(valid_from=AT + timedelta(days=1))
        assert correction_in_force([future], AT) is None

    def test_picks_the_covering_one_of_a_succession(self) -> None:
        old = record(valid_from=T0, valid_to=AT)
        new = record(valid_from=AT, offset=0.1)
        assert correction_in_force([old, new], AT) is new
        assert correction_in_force([old, new], AT - timedelta(hours=1)) is old

    def test_frozen_record_qualifies_on_coverage(self) -> None:
        frozen = record().freeze(0.05)
        assert correction_in_force([frozen], AT) is frozen

    def test_two_covering_records_are_an_error(self) -> None:
        with pytest.raises(ValueError, match="more than one"):
            correction_in_force([record(), record(offset=0.1)], AT)

    def test_empty_means_none(self) -> None:
        assert correction_in_force([], AT) is None
