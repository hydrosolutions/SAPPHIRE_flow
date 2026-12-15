import random
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import numpy as np
import pytest

from sapphire_flow.services import level_correction_diagnosis as d
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import InterpolationMethod
from sapphire_flow.types.ids import LevelCorrectionId, RatingCurveId, StationId
from sapphire_flow.types.level_correction import LevelCorrection
from sapphire_flow.types.rating_curve import RatingCurve

T0 = ensure_utc(datetime(2025, 1, 1, 0, 0, tzinfo=UTC))
STATION = StationId(uuid4())


def at(minutes: float) -> datetime:
    return ensure_utc(T0 + timedelta(minutes=minutes))


def point(minutes: float, stage: float) -> d.StagePoint:
    return d.StagePoint(timestamp=at(minutes), stage_m=stage)


def curve(
    valid_from: datetime,
    valid_to: datetime | None = None,
    *,
    version: int = 1,
    scale: float = 1.0,
) -> RatingCurve:
    return RatingCurve(
        id=RatingCurveId(uuid4()),
        station_id=STATION,
        version=version,
        valid_from=ensure_utc(valid_from),
        valid_to=None if valid_to is None else ensure_utc(valid_to),
        points=[
            {"water_level": 0.0, "discharge": 0.0},
            {"water_level": 1.0, "discharge": 10.0 * scale},
            {"water_level": 2.0, "discharge": 40.0 * scale},
            {"water_level": 4.0, "discharge": 160.0 * scale},
        ],
        interpolation=InterpolationMethod.LINEAR,
        uploaded_by=None,
        created_at=T0,
    )


class TestPairing:
    def test_pairs_each_manual_reading_with_the_nearest_automatic_one(self) -> None:
        automatic = [point(m, 1.0 + m / 10_000) for m in range(0, 120, 10)]
        result = d.pair_readings([point(42, 1.5)], automatic)
        (pair,) = result.pairs
        assert pair.automatic_m == pytest.approx(1.0 + 40 / 10_000)
        assert pair.manual_m == 1.5

    def test_an_automatic_reading_is_used_at_most_once(self) -> None:
        automatic = [point(0, 1.0), point(10, 1.0), point(20, 1.0)]
        manual = [point(9, 1.1), point(11, 1.2)]
        result = d.pair_readings(manual, automatic)
        assert len(result.pairs) == 2
        used = {p.manual_m for p in result.pairs}
        assert used == {1.1, 1.2}

    def test_one_automatic_reading_for_two_manual_readings_drops_the_farther(
        self,
    ) -> None:
        result = d.pair_readings([point(9, 1.1), point(12, 1.2)], [point(10, 1.0)])
        assert [p.manual_m for p in result.pairs] == [1.1]
        assert result.dropped_automatic_taken == 1

    def test_ties_go_to_the_earliest_automatic_reading(self) -> None:
        automatic = [point(0, 1.0), point(20, 1.01)]
        (pair,) = d.pair_readings([point(10, 1.5)], automatic).pairs
        assert pair.automatic_m == 1.0

    def test_a_manual_reading_without_a_nearby_automatic_one_is_dropped(self) -> None:
        result = d.pair_readings([point(500, 1.0)], [point(0, 1.0)])
        assert result.pairs == ()
        assert result.dropped_no_automatic == 1

    def test_a_fast_changing_stage_drops_the_pair(self) -> None:
        # 0.2 m in 60 minutes across the window: 0.2 m/h, above 0.05 m/h.
        automatic = [point(m, 1.0 + 0.2 * (m + 30) / 60) for m in range(-30, 31, 10)]
        result = d.pair_readings([point(0, 1.0)], automatic)
        assert result.pairs == ()
        assert result.dropped_fast_change == 1

    def test_a_slowly_changing_stage_is_kept(self) -> None:
        automatic = [point(m, 1.0 + 0.02 * (m + 30) / 60) for m in range(-30, 31, 10)]
        assert len(d.pair_readings([point(0, 1.0)], automatic).pairs) == 1

    def test_a_single_automatic_reading_is_kept_and_counted_unassessed(self) -> None:
        result = d.pair_readings([point(0, 1.0)], [point(5, 1.0)])
        assert (len(result.pairs), result.rate_unassessed) == (1, 1)

    def test_the_window_is_inclusive_and_configurable(self) -> None:
        automatic = [point(60, 1.0)]
        assert d.pair_readings([point(0, 1.0)], automatic).pairs == ()
        wide = d.pair_readings([point(0, 1.0)], automatic, window=timedelta(minutes=60))
        assert len(wide.pairs) == 1

    def test_pairing_is_deterministic_for_unsorted_input(self) -> None:
        automatic = [point(m, 1.0) for m in range(0, 200, 10)]
        manual = [point(m + 3, 1.2) for m in range(0, 200, 40)]
        shuffled = random.Random(1).sample(automatic, len(automatic))
        assert d.pair_readings(manual, automatic) == d.pair_readings(manual, shuffled)


def synthetic_pairs(
    n: int,
    *,
    offset: float = 0.08,
    slope: float = 0.0,
    lo: float = 0.5,
    hi: float = 3.0,
) -> tuple[list[d.StagePair], list[d.StagePoint]]:
    rng = random.Random(7)
    pairs: list[d.StagePair] = []
    autos: list[d.StagePoint] = []
    for i in range(n):
        stage = lo + (hi - lo) * i / max(n - 1, 1)
        noise = rng.uniform(-0.002, 0.002)
        manual = stage + offset + slope * (stage - 1.5) + noise
        pairs.append(
            d.StagePair(timestamp=at(i * 480), manual_m=manual, automatic_m=stage)
        )
        autos.append(point(i * 480, stage))
    return pairs, autos


class TestDiagnoseStage:
    def test_median_recovers_a_known_constant_offset(self) -> None:
        pairs, autos = synthetic_pairs(30)
        result = d.diagnose_stage(pairs, autos)
        assert result.median_difference_m == pytest.approx(0.08, abs=0.003)
        assert result.constant is not None
        assert result.constant.offset_m == pytest.approx(0.08, abs=0.003)
        assert result.pair_count == 30
        assert result.period_start == pairs[0].timestamp

    def test_theil_sen_recovers_a_known_slope_and_offset(self) -> None:
        pairs, autos = synthetic_pairs(40, offset=0.05, slope=0.04)
        result = d.diagnose_stage(pairs, autos)
        assert result.linear is not None
        assert result.linear.slope == pytest.approx(0.04, abs=0.003)
        assert result.theil_sen is not None
        assert result.theil_sen.pivot_stage_m == pytest.approx(1.75, abs=0.05)
        assert result.recommended == "linear"

    def test_a_pure_offset_recommends_constant(self) -> None:
        pairs, autos = synthetic_pairs(40)
        assert d.diagnose_stage(pairs, autos).recommended == "constant"

    def test_too_few_pairs_propose_nothing_and_say_why(self) -> None:
        pairs, autos = synthetic_pairs(9)
        result = d.diagnose_stage(pairs, autos)
        assert result.constant is None
        assert result.recommended is None
        assert "Too few pairs" in result.recommendation_note
        assert result.linear_unavailable_reason == "fewer than 10 pairs"

    def test_between_ten_and_nineteen_pairs_only_constant_is_available(self) -> None:
        pairs, autos = synthetic_pairs(15)
        result = d.diagnose_stage(pairs, autos)
        assert result.constant is not None
        assert result.linear is None
        assert result.linear_unavailable_reason == "fewer than 20 pairs"

    def test_a_narrow_stage_span_blocks_linear(self) -> None:
        pairs, autos = synthetic_pairs(30, lo=1.0, hi=1.3)
        result = d.diagnose_stage(pairs, autos)
        assert result.linear is None
        assert "span" in (result.linear_unavailable_reason or "")
        assert result.recommended == "constant"

    @pytest.mark.parametrize("offset", [1.4, 3.1])
    def test_an_offset_beyond_the_bound_is_not_storable(self, offset: float) -> None:
        """The suggestion keeps its own 1 m cap (a stored record may hold 4 m)."""
        pairs, autos = synthetic_pairs(30, offset=offset)
        result = d.diagnose_stage(pairs, autos)
        assert result.constant is not None
        assert not result.constant.within_bounds
        assert result.recommended is None

    def test_recent_readings_above_the_checked_range_are_reported(self) -> None:
        pairs, autos = synthetic_pairs(30, lo=0.5, hi=2.0)
        end = max(p.timestamp for p in autos)
        high = [
            d.StagePoint(timestamp=ensure_utc(end + timedelta(hours=h)), stage_m=3.0)
            for h in range(1, 5)
        ]
        result = d.diagnose_stage(pairs, [*autos, *high])
        assert result.share_recent_above_range is not None
        assert result.share_recent_above_range == pytest.approx(4 / 25)

    def test_no_pairs(self) -> None:
        result = d.diagnose_stage([], [])
        assert (result.pair_count, result.constant, result.recommended) == (
            0,
            None,
            None,
        )


class TestTheilSenBounds:
    def test_large_inputs_are_subsampled_deterministically(self) -> None:
        n = 30_000
        stages = np.linspace(0.5, 3.0, n)
        diffs = 0.05 + 0.03 * (stages - 1.5)
        first = d.theil_sen(stages, diffs)
        second = d.theil_sen(stages, diffs)
        assert first == second
        assert first is not None
        assert first.subsampled
        assert first.pairs_used <= d.MAX_THEIL_SEN_PAIRS
        assert first.slope == pytest.approx(0.03, abs=1e-6)

    def test_constant_stage_has_no_slope(self) -> None:
        assert d.theil_sen(np.full(30, 1.0), np.linspace(0, 1, 30)) is None

    def test_the_manual_reading_cap_is_enforced(self) -> None:
        many = [point(i, 1.0) for i in range(d.MAX_PAIRS + 1)]
        with pytest.raises(d.DiagnosisLimitError):
            d.pair_readings(many, [point(0, 1.0)])


class TestRatingResolution:
    def test_selects_the_curve_valid_at_the_instant(self) -> None:
        old = curve(T0 - timedelta(days=100), T0 + timedelta(days=10))
        new = curve(T0 + timedelta(days=10), None, version=2)
        assert d.resolve_curve([old, new], at(0))[0] is old
        assert d.resolve_curve([old, new], at(60 * 24 * 10))[0] is new

    def test_an_expired_curve_is_a_gap_never_used(self) -> None:
        old = curve(T0 - timedelta(days=100), T0 - timedelta(days=1))
        assert d.resolve_curve([old], at(0)) == (None, "rating_expired")

    def test_before_the_first_curve_is_a_gap(self) -> None:
        later = curve(T0 + timedelta(days=5))
        assert d.resolve_curve([later], at(0)) == (None, "no_rating_yet")

    def test_tied_curves_are_ambiguous(self) -> None:
        a, b = curve(T0 - timedelta(days=1)), curve(T0 - timedelta(days=1))
        assert d.resolve_curve([a, b], at(0)) == (None, "ambiguous_rating")


def day_points(day: int, stage: float, *, hours: int = 24) -> list[d.StagePoint]:
    # Nepal civil day `day` of January 2025 starts at 18:15 UTC the day before.
    start = datetime(2024, 12, 31, 18, 15, tzinfo=UTC) + timedelta(days=day - 1)
    return [
        d.StagePoint(
            timestamp=ensure_utc(start + timedelta(hours=h, minutes=5)), stage_m=stage
        )
        for h in range(hours)
    ]


class TestCompareWithReference:
    def test_percent_difference_against_a_known_curve(self) -> None:
        rating = curve(T0 - timedelta(days=30))
        series = day_points(2, 2.0)  # 40 m3/s
        result = d.compare_with_reference(
            "automatic_raw", series, [rating], {date(2025, 1, 2): 50.0}
        )
        (section,) = result.sections
        assert section.days_compared == 1
        assert section.mean_difference_pct == pytest.approx(-20.0)
        assert section.days_differing == 1
        assert section.differing[0].day == date(2025, 1, 2)

    def test_days_within_tolerance_do_not_differ(self) -> None:
        rating = curve(T0 - timedelta(days=30))
        result = d.compare_with_reference(
            "automatic_raw", day_points(2, 2.0), [rating], {date(2025, 1, 2): 40.4}
        )
        (section,) = result.sections
        assert (section.days_differing, section.share_within_tolerance) == (0, 1.0)

    def test_sections_are_reported_per_rating_curve(self) -> None:
        first = curve(T0 - timedelta(days=30), datetime(2025, 1, 3, tzinfo=UTC))
        second = curve(datetime(2025, 1, 3, tzinfo=UTC), None, version=2, scale=1.1)
        series = [*day_points(2, 2.0), *day_points(5, 2.0)]
        reference = {date(2025, 1, 2): 40.0, date(2025, 1, 5): 40.0}
        result = d.compare_with_reference(
            "automatic_raw", series, [first, second], reference
        )
        assert [s.curve_version for s in result.sections] == [1, 2]
        assert result.sections[0].mean_difference_pct == pytest.approx(0.0)
        assert result.sections[1].mean_difference_pct == pytest.approx(10.0)

    def test_readings_with_no_valid_rating_are_gaps_not_guesses(self) -> None:
        expired = curve(T0 - timedelta(days=30), T0 - timedelta(days=1))
        result = d.compare_with_reference(
            "automatic_raw", day_points(2, 2.0), [expired], {date(2025, 1, 2): 40.0}
        )
        assert result.sections == ()
        assert result.gaps == {"rating_expired": 24}

    def test_stage_beyond_the_rating_is_excluded_and_counted(self) -> None:
        rating = curve(T0 - timedelta(days=30))
        result = d.compare_with_reference(
            "automatic_raw", day_points(2, 9.0), [rating], {date(2025, 1, 2): 40.0}
        )
        assert result.sections == ()
        assert result.gaps["outside_rating_stage_range"] == 24

    def test_a_sparse_automatic_day_is_skipped(self) -> None:
        rating = curve(T0 - timedelta(days=30))
        result = d.compare_with_reference(
            "automatic_raw",
            day_points(2, 2.0, hours=6),
            [rating],
            {date(2025, 1, 2): 40.0},
        )
        assert result.sections == ()
        assert result.gaps == {"day_has_too_few_readings": 1}

    def test_a_manual_day_needs_two_readings(self) -> None:
        rating = curve(T0 - timedelta(days=30))
        one = day_points(2, 2.0, hours=1)
        three = [day_points(3, 2.0, hours=1)[0], *day_points(3, 2.0)[5:7]]
        result = d.compare_with_reference(
            "manual",
            [*one, *three],
            [rating],
            {date(2025, 1, 2): 40.0, date(2025, 1, 3): 40.0},
        )
        assert result.sections[0].days_compared == 1

    def test_days_without_a_reference_value_are_counted(self) -> None:
        rating = curve(T0 - timedelta(days=30))
        result = d.compare_with_reference(
            "automatic_raw", day_points(2, 2.0), [rating], {}
        )
        assert result.days_without_reference == 1

    def test_a_day_spanning_two_ratings_is_excluded(self) -> None:
        # The rating changes at 12:00 Nepal time on 2 January (06:15 UTC).
        change = datetime(2025, 1, 2, 6, 15, tzinfo=UTC)
        first = curve(T0 - timedelta(days=30), change)
        second = curve(change, None, version=2)
        result = d.compare_with_reference(
            "automatic_raw",
            day_points(2, 2.0),
            [first, second],
            {date(2025, 1, 2): 40.0},
        )
        assert result.sections == ()
        assert result.gaps == {"day_spans_two_ratings": 1}

    def test_the_listed_differing_days_are_capped_and_largest_first(self) -> None:
        rating = curve(T0 - timedelta(days=30))
        series = [p for day in range(1, 61) for p in day_points(day, 2.0)]
        reference = {
            date(2025, 1, 1) + timedelta(days=i): 40.0 + i + 5 for i in range(60)
        }
        (section,) = d.compare_with_reference(
            "automatic_raw", series, [rating], reference
        ).sections
        assert section.days_differing == 60
        assert len(section.differing) == d.MAX_LISTED_DAYS
        pcts = [abs(x.difference_pct) for x in section.differing]
        assert pcts == sorted(pcts, reverse=True)


class TestPreviewAndEffect:
    def test_the_preview_record_applies_the_recommended_offset(self) -> None:
        pairs, autos = synthetic_pairs(30)
        diagnosis = d.diagnose_stage(pairs, autos)
        record = d.preview_record(
            diagnosis, station_id=STATION, valid_from=T0, created_at=T0
        )
        assert record is not None
        corrected = d.correct_series([point(0, 1.0)], record)
        assert corrected[0].stage_m == pytest.approx(1.08, abs=0.003)

    def test_no_preview_record_without_a_storable_proposal(self) -> None:
        pairs, autos = synthetic_pairs(5)
        diagnosis = d.diagnose_stage(pairs, autos)
        assert (
            d.preview_record(
                diagnosis, station_id=STATION, valid_from=T0, created_at=T0
            )
            is None
        )

    def test_effect_table_on_a_known_curve(self) -> None:
        rating = curve(T0 - timedelta(days=30))
        pairs, _ = synthetic_pairs(30, offset=0.5)
        autos = [point(i, 1.0 + i / 100) for i in range(101)]  # 1.0 .. 2.0 m
        diagnosis = d.diagnose_stage(pairs, autos)
        record = d.preview_record(
            diagnosis, station_id=STATION, valid_from=T0, created_at=T0
        )
        (section,) = d.effect_table(autos, record, [rating])
        low, median, high = section.rows
        assert (low.label, median.label, high.label) == ("low", "median", "high")
        assert median.stage_m == pytest.approx(1.5)
        assert median.raw_m3s == pytest.approx(25.0)
        assert median.corrected_stage_m == pytest.approx(2.0, abs=0.01)
        assert median.corrected_m3s == pytest.approx(40.0, abs=0.5)
        assert median.difference_pct == pytest.approx(60.0, abs=2.0)

    def test_effect_table_is_empty_without_a_record(self) -> None:
        assert (
            d.effect_table([point(0, 1.0)], None, [curve(T0 - timedelta(days=1))]) == []
        )


class TestReviewFixes:
    def test_dense_candidate_pairs_beyond_the_edge_cap_are_refused_before_building(
        self,
    ) -> None:
        # 3,000 manual and 1,000 automatic readings, all inside one window:
        # both row caps hold but 3,000,000 candidate pairs exceed the edge cap.
        automatic = [
            d.StagePoint(timestamp=at(i / 60), stage_m=1.0) for i in range(1000)
        ]
        manual = [d.StagePoint(timestamp=at(i / 60), stage_m=1.1) for i in range(3000)]
        with pytest.raises(d.DiagnosisLimitError, match="candidate pairs"):
            d.pair_readings(manual, automatic)

    def test_an_excursion_that_returns_to_its_start_is_a_fast_change(self) -> None:
        automatic = [point(-30, 1.0), point(0, 1.2), point(30, 1.0)]
        result = d.pair_readings([point(0, 1.1)], automatic)
        assert result.pairs == ()
        assert result.dropped_fast_change == 1

    def test_duplicate_instants_leave_the_rate_unassessed_not_a_division(self) -> None:
        automatic = [point(0, 1.0), point(0, 1.0)]
        result = d.pair_readings([point(0, 1.1)], automatic)
        assert (len(result.pairs), result.rate_unassessed) == (1, 1)

    def test_a_day_split_across_ratings_is_detected_even_when_one_side_is_out_of_range(
        self,
    ) -> None:
        change = datetime(2025, 1, 2, 6, 15, tzinfo=UTC)
        first = curve(T0 - timedelta(days=30), change)
        second = curve(change, None, version=2)
        morning = [p for p in day_points(2, 2.0) if p.timestamp < change]
        afternoon = [p for p in day_points(2, 9.0) if p.timestamp >= change]
        result = d.compare_with_reference(
            "automatic_raw",
            [*morning, *afternoon],
            [first, second],
            {date(2025, 1, 2): 40.0},
        )
        assert result.sections == ()
        assert result.gaps["day_spans_two_ratings"] == 1

    def test_an_effect_beyond_the_rating_is_a_gap_not_a_clamped_discharge(self) -> None:
        rating = curve(T0 - timedelta(days=30))
        pairs, _ = synthetic_pairs(30, offset=0.5, lo=3.0, hi=3.9)
        autos = [point(i, 3.8 + i / 1000) for i in range(101)]  # up to 3.9 m
        diagnosis = d.diagnose_stage(pairs, autos)
        record = d.preview_record(
            diagnosis, station_id=STATION, valid_from=T0, created_at=T0
        )
        (section,) = d.effect_table(autos, record, [rating])
        high = section.rows[2]
        assert high.corrected_stage_m > 4.0
        assert high.gap == "stage_outside_rating"
        assert high.corrected_m3s is None and high.difference_m3s is None

    def test_linear_is_judged_even_when_the_constant_offset_is_not_storable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pairs, autos = synthetic_pairs(40, offset=0.05, slope=0.04)
        monkeypatch.setattr(
            d,
            "_bounds",
            lambda offset, slope: (slope != 0.0, None if slope else "constant barred"),
        )
        result = d.diagnose_stage(pairs, autos)
        assert result.constant is not None and not result.constant.within_bounds
        assert result.recommended == "linear"
        assert "Constant not storable" in result.recommendation_note

    def test_three_percent_tolerance_is_judged_at_four_decimals_of_the_ratio(
        self,
    ) -> None:
        rating = curve(T0 - timedelta(days=30))
        # 1.96 m converts to 38.8 m3/s: exactly 0.97 of the reference 40.
        result = d.compare_with_reference(
            "automatic_raw", day_points(2, 1.96), [rating], {date(2025, 1, 2): 40.0}
        )
        (section,) = result.sections
        assert section.days_differing == 0
        assert section.mean_difference_pct == pytest.approx(-3.0)


class TestOffsetCautions:
    @pytest.mark.parametrize(
        ("offset", "end", "cautioned"),
        [(0.9, None, False), (1.0, None, False), (-3.1, None, True),
         (0.2, -1.5, True), (0.2, 0.9, False)],
    )  # fmt: skip
    def test_only_an_offset_above_one_metre_is_cautioned(
        self, offset: float, end: float | None, cautioned: bool
    ) -> None:
        rec = LevelCorrection(
            id=LevelCorrectionId(uuid4()),
            station_id=StationId(uuid4()),
            method="constant" if end is None else "linear_time",
            offset_m=offset,
            offset_end_m=end,
            slope=0.0,
            pivot_stage_m=None,
            range_min_m=None,
            range_max_m=None,
            valid_from=at(0),
            valid_to=None if end is None else at(60),
            basis="surveyed_datum",
            surveyed_by="s",
            survey_date=date(2026, 1, 1),
            reason="r",
            requested_by="p",
            created_at=at(0),
        )
        assert bool(d.offset_cautions(rec)) is cautioned
