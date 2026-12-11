from __future__ import annotations

from datetime import UTC, datetime

import polars as pl
import pytest

from sapphire_flow.services.scoreboard import align, metrics
from sapphire_flow.services.scoreboard.metrics import Outcome
from sapphire_flow.services.scoreboard.schema import DetectionQuantile, SampleLabel
from tests.unit.services.scoreboard.frames import at, forecast, truth

LEVEL = 10.0
LEVELS = {"A": LEVEL}
OBS = [1.0, 1.0, 20.0, 1.0, 1.0, 1.0]  # a single flood peaking at lead 3 h


def _last(
    value: float | None, issue_h: float = 0.0, station: str = "A"
) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "station_code": station,
            "issue_time_utc": [at(issue_h)],
            "last_truth": [value],
        },
        schema={
            "station_code": pl.String,
            "issue_time_utc": pl.Datetime("us", "UTC"),
            "last_truth": pl.Float64,
        },
    )


def _classify(
    values: list[float],
    obs: list[float] = OBS,
    *,
    last: float | None = 1.0,
    det: DetectionQuantile = DetectionQuantile.Q50,
    q75: list[float] | None = None,
) -> pl.DataFrame:
    fc = align.attach_truth(forecast(values, q75=q75), truth(obs))
    return metrics.classify_issues(fc, LEVELS, _last(last), detection=det)


class TestEventClassification:
    def test_perfect_forecast_is_a_hit_with_zero_errors(self) -> None:
        row = _classify(OBS).row(0, named=True)
        assert row["outcome"] == Outcome.HIT.value
        scores = metrics.event_scores(_classify(OBS))
        assert (scores.hits, scores.misses, scores.false_alarms) == (1, 0, 0)
        assert scores.timing_bias_h == 0.0
        assert scores.size_bias_pct == 0.0
        assert (scores.pod, scores.far, scores.csi) == (1.0, 0.0, 1.0)

    def test_forecast_three_hours_late_is_a_hit_with_plus_three_timing(self) -> None:
        late = [1.0, 1.0, 1.0, 1.0, 1.0, 20.0]
        scores = metrics.event_scores(_classify(late))
        assert scores.hits == 1
        assert scores.timing_bias_h == 3.0

    def test_peak_size_error_is_a_percentage_of_the_observed_peak(self) -> None:
        scores = metrics.event_scores(_classify([1.0, 1.0, 15.0, 1.0, 1.0, 1.0]))
        assert scores.size_bias_pct == pytest.approx(-25.0)

    def test_missed_flood_counts_a_miss(self) -> None:
        scores = metrics.event_scores(_classify([1.0] * 6))
        assert (scores.hits, scores.misses) == (0, 1)
        assert (scores.pod, scores.csi) == (0.0, 0.0)
        assert scores.far is None

    def test_alarm_without_flood_is_a_false_alarm(self) -> None:
        scores = metrics.event_scores(
            _classify([1.0, 1.0, 20.0, 1.0, 1.0, 1.0], [1.0] * 6)
        )
        assert (scores.false_alarms, scores.hits) == (1, 0)
        assert scores.far == 1.0
        assert scores.pod is None

    def test_all_zero_series_is_a_correct_negative_with_no_ratios(self) -> None:
        classified = _classify([0.0] * 6, [0.0] * 6, last=0.0)
        assert classified["outcome"].to_list() == [Outcome.CORRECT_NEGATIVE.value]
        scores = metrics.event_scores(classified)
        assert (scores.pod, scores.far, scores.csi) == (None, None, None)

    def test_ongoing_event_at_issue_time_is_excluded(self) -> None:
        assert _classify(OBS, last=15.0).is_empty()

    def test_unknown_last_truth_is_excluded(self) -> None:
        assert _classify(OBS, last=None).is_empty()

    def test_q75_detection_can_alarm_where_q50_does_not(self) -> None:
        q50 = [1.0] * 6
        q75 = [1.0, 1.0, 12.0, 1.0, 1.0, 1.0]
        assert _classify(q50, q75=q75, det=DetectionQuantile.Q50)[
            "outcome"
        ].to_list() == [Outcome.MISS.value]
        assert _classify(q50, q75=q75, det=DetectionQuantile.Q75)[
            "outcome"
        ].to_list() == [Outcome.HIT.value]

    def test_one_flood_seen_from_two_issue_times_gives_two_issue_rows(self) -> None:
        fc = pl.concat([forecast(OBS, issue_h=0), forecast(OBS[1:], issue_h=1)])
        fc = align.attach_truth(fc, truth(OBS))
        last = pl.concat([_last(1.0, 0), _last(1.0, 1)])
        classified = metrics.classify_issues(
            fc, LEVELS, last, detection=DetectionQuantile.Q50
        )
        assert classified["outcome"].to_list() == [Outcome.HIT.value, Outcome.HIT.value]
        events = metrics.observed_events(truth(OBS), LEVELS)
        assert metrics.count_independent_events(events) == 1


class TestEvents:
    def test_runs_closer_than_24h_are_merged_and_further_apart_are_not(self) -> None:
        values = [20.0] + [1.0] * 10 + [20.0] + [1.0] * 30 + [20.0]
        events = metrics.observed_events(truth(values), LEVELS)
        assert events.height == 2  # gap 11 h merged; gap 31 h separate
        assert events["start"].to_list()[0] == at(1)

    def test_one_flood_at_two_gauges_counts_once(self) -> None:
        both = pl.concat(
            [truth([1.0, 20.0], station="A"), truth([1.0, 20.0], station="B")]
        )
        events = metrics.observed_events(both, {"A": LEVEL, "B": LEVEL})
        assert events.height == 2
        assert metrics.count_independent_events(events) == 1

    def test_ten_independent_events_are_ranked_nine_are_descriptive(self) -> None:
        assert metrics.sample_label(9) is SampleLabel.DESCRIPTIVE
        assert metrics.sample_label(10) is SampleLabel.RANKED

    def test_no_events_counts_zero(self) -> None:
        events = metrics.observed_events(truth([1.0, 2.0]), LEVELS)
        assert metrics.count_independent_events(events) == 0


class TestEventLevels:
    def _record(self, years: float, station: str) -> pl.DataFrame:
        n = int(years * 365.25 * 24)
        return pl.DataFrame(
            {
                "station_code": station,
                "valid_time_utc": [at(i) for i in range(n)],
                "truth": [float(i % 100) for i in range(n)],
            }
        ).with_columns(pl.col("valid_time_utc").cast(pl.Datetime("us", "UTC")))

    def test_p95_comes_from_pre_window_record_and_short_gauges_are_listed(self) -> None:
        record = pl.concat([self._record(6, "A"), self._record(2, "B")])
        window = datetime(2035, 1, 1, tzinfo=UTC)
        found = metrics.compute_event_levels(record, window_start=window, step_hours=1)
        assert found.levels["A"] == pytest.approx(94.05, abs=0.2)
        assert found.excluded == ("B",)

    def test_record_after_the_window_start_is_ignored(self) -> None:
        record = self._record(6, "A")
        window = at(24 * 365 * 5.5)
        short = record.with_columns(
            pl.when(pl.col("valid_time_utc") >= window)
            .then(1e6)
            .otherwise(pl.col("truth"))
            .alias("truth")
        )
        found = metrics.compute_event_levels(short, window_start=window, step_hours=1)
        assert found.levels["A"] < 100


class TestErrorScores:
    def test_perfect_forecast(self) -> None:
        df = align.attach_truth(forecast([1.0, 3.0]), truth([1.0, 3.0]))
        s = metrics.error_scores(df)
        assert (s.mae, s.nse, s.pinball_q50) == (0.0, 1.0, 0.0)
        assert s.n == 2

    def test_known_values(self) -> None:
        df = align.attach_truth(
            forecast([2.0, 2.0], q25=[0.0, 0.0], q75=[4.0, 4.0]), truth([1.0, 3.0])
        )
        s = metrics.error_scores(df)
        assert s.mae == 1.0
        assert s.nse == 0.0  # forecasting the mean
        assert s.pinball_q50 == 0.5
        assert s.pinball_q25 == 0.5  # diffs 1,3 -> 0.25,0.75
        assert s.pinball_q75 == 0.5  # diffs -3,-1 -> 0.75, 0.25

    def test_constant_truth_has_no_nse(self) -> None:
        df = align.attach_truth(forecast([0.0, 0.0]), truth([0.0, 0.0]))
        assert metrics.error_scores(df).nse is None

    def test_empty_frame(self) -> None:
        assert metrics.error_scores(pl.DataFrame(schema={"truth": pl.Float64})).n == 0

    def test_skill_against_persistence(self) -> None:
        assert metrics.skill_vs_persistence(1.0, 2.0) == 0.5
        assert metrics.skill_vs_persistence(1.0, 0.0) is None
        assert metrics.skill_vs_persistence(None, 2.0) is None


class TestLeadBuckets:
    def test_buckets_below_thirty_pairs_are_not_shown(self) -> None:
        fc = forecast([1.0] * 100)  # leads 1..100
        shown = metrics.lead_bucket_frames(fc)
        assert set(shown) == {"1-3d"}  # 0-6h, 6-24h and beyond (28 pairs) are too small
        assert shown["1-3d"].height == 48


class TestNullQuantiles:
    def test_pinball_divides_by_the_non_null_count_per_quantile(self) -> None:
        df = align.attach_truth(
            forecast([2.0, 2.0], q25=[0.0, 0.0]).with_columns(
                pl.Series("q25", [0.0, None], dtype=pl.Float64)
            ),
            truth([1.0, 3.0]),
        )
        s = metrics.error_scores(df)
        assert s.pinball_q25 == 0.25  # only the first pair: diff 1 * 0.25
        assert s.pinball_q50 == 0.5


class TestCoveredTimeAndSigns:
    def test_five_years_means_covered_time_not_first_to_last_span(self) -> None:
        # 6-year span but only 2 years of steps present -> excluded
        n = int(2 * 365.25 * 24)
        early = [at(i) for i in range(n)]
        late = [at(24 * 365 * 6 + i) for i in range(5)]
        record = pl.DataFrame(
            {
                "station_code": "A",
                "valid_time_utc": early + late,
                "truth": [1.0] * (n + 5),
            }
        ).with_columns(pl.col("valid_time_utc").cast(pl.Datetime("us", "UTC")))
        found = metrics.compute_event_levels(
            record, window_start=datetime(2040, 1, 1, tzinfo=UTC), step_hours=1
        )
        assert found.excluded == ("A",)

    def test_levels_report_the_last_record_time_used(self) -> None:
        n = int(6 * 365.25 * 24)
        record = pl.DataFrame(
            {
                "station_code": "A",
                "valid_time_utc": [at(i) for i in range(n)],
                "truth": [1.0] * n,
            }
        ).with_columns(pl.col("valid_time_utc").cast(pl.Datetime("us", "UTC")))
        found = metrics.compute_event_levels(
            record, window_start=at(n - 10), step_hours=1
        )
        assert found.record_end["A"] == at(n - 11)

    def test_early_and_late_errors_do_not_cancel_in_the_absolute_columns(self) -> None:
        early = _classify([1.0, 20.0, 1.0, 1.0, 1.0, 1.0])  # peak 1 h early
        late = _classify([1.0, 1.0, 1.0, 20.0, 1.0, 1.0])  # peak 1 h late
        both = pl.concat(
            [early, late.with_columns(pl.col("issue_time_utc") + pl.duration(days=1))]
        )
        s = metrics.event_scores(both)
        assert s.timing_bias_h == 0.0
        assert s.timing_mae_h == 1.0

    def test_consecutive_days_on_a_daily_grid_are_one_event(self) -> None:
        days = pl.concat([truth([20.0], first_h=24), truth([20.0], first_h=48)])
        assert metrics.observed_events(days, LEVELS, step_hours=24.0).height == 1
        skip = pl.concat([truth([20.0], first_h=24), truth([20.0], first_h=72)])
        assert metrics.observed_events(skip, LEVELS, step_hours=24.0).height == 2

    def test_observed_events_merge_across_a_truth_gap_shorter_than_24h(self) -> None:
        gappy = pl.concat([truth([20.0], first_h=1), truth([20.0], first_h=11)])
        events = metrics.observed_events(gappy, LEVELS)
        assert events.height == 1
        assert events["end"].to_list() == [at(11)]
