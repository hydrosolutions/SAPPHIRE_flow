from __future__ import annotations

from datetime import UTC, datetime, timedelta

import polars as pl
import pytest

from sapphire_flow.services.scoreboard import align
from sapphire_flow.services.scoreboard.schema import native_step_hours
from tests.unit.services.scoreboard.frames import at, forecast, truth


def _readings(minutes: list[int], value: float = 2.0) -> pl.DataFrame:
    base = datetime(2026, 8, 1, 10, 0, tzinfo=UTC)
    return pl.DataFrame(
        {
            "station_code": "A",
            "timestamp": [base + timedelta(minutes=m) for m in minutes],
            "value": value,
        }
    )


class TestHourlyTruth:
    def test_interval_end_stamping_with_six_readings(self) -> None:
        # 10:10 .. 11:00 belong to the hour stamped 11:00
        out = align.hourly_truth(_readings([10, 20, 30, 40, 50, 60]))
        assert out["valid_time_utc"].to_list() == [datetime(2026, 8, 1, 11, tzinfo=UTC)]
        assert out["truth"].to_list() == [2.0]

    def test_reading_on_the_hour_closes_the_previous_hour(self) -> None:
        # 10:00 closes the hour ending 10:00 (1 reading, dropped); 10:10-10:50 -> 11:00
        out = align.hourly_truth(_readings([0, 10, 20, 30, 40, 50]))
        assert out["valid_time_utc"].to_list() == [datetime(2026, 8, 1, 11, tzinfo=UTC)]

    def test_five_of_six_kept_four_dropped(self) -> None:
        assert align.hourly_truth(_readings([10, 20, 30, 40, 50])).height == 1
        assert align.hourly_truth(_readings([10, 20, 30, 40])).is_empty()


class TestRegrid:
    def test_truth_block_mean_and_incomplete_block_dropped(self) -> None:
        # hours 1,2,3 -> block ending 3 (mean 2); hours 4,5 -> incomplete block
        out = align.regrid_truth(truth([1.0, 2.0, 3.0, 4.0, 5.0]), 3)
        assert out["valid_time_utc"].to_list() == [at(3)]
        assert out["truth"].to_list() == [2.0]

    def test_forecast_blocks_are_averaged_and_lead_recomputed(self) -> None:
        fc = forecast([1.0, 2.0, 3.0, 4.0, 5.0, 6.0], issue_h=0)
        out = align.regrid_forecast(fc, 3)
        assert out["valid_time_utc"].to_list() == [at(3), at(6)]
        assert out["q50"].to_list() == [2.0, 5.0]
        assert out["lead_hours"].to_list() == [3.0, 6.0]

    def test_block_that_starts_before_the_issue_time_is_dropped(self) -> None:
        # issue 01:00, hourly 02:00..: block (0,3] needs hour 1 which is the issue stamp
        fc = forecast([1.0, 2.0, 3.0, 4.0, 5.0, 6.0], issue_h=1)
        out = align.regrid_forecast(fc, 3)
        assert (
            out["valid_time_utc"].to_list() == [at(7)]
            or at(3) not in out["valid_time_utc"].to_list()
        )
        assert at(3) not in out["valid_time_utc"].to_list()

    def test_truth_blocks_follow_the_grid_origin(self) -> None:
        # origin -1 h with a 24 h grid: blocks end 23:00 UTC (a fixed-CET day)
        out = align.regrid_truth(truth([1.0] * 24, first_h=24), 24, origin_hours=-1)
        assert out["valid_time_utc"].to_list() == [at(47)]
        assert out["truth"].to_list() == [1.0]

    def test_a_table_on_its_own_step_is_placed_not_averaged(self) -> None:
        # daily labels at 00:00 UTC for CET days: +23 h lands on the 23:00 block ends
        fc = forecast([1.0, 2.0], issue_h=0, first_lead_h=24, step_h=24)
        out = align.place_on_grid(fc, 24, origin_hours=-1, shift_hours=23.0)
        assert out["valid_time_utc"].to_list() == [at(47), at(71)]
        assert out["lead_hours"].to_list() == [47.0, 71.0]
        assert out["q50"].to_list() == [1.0, 2.0]

    def test_ceil_hours_boundaries_with_an_origin(self) -> None:
        stamps = pl.DataFrame({"t": [at(23), at(24), at(46), at(47)]})
        out = stamps.select(align.ceil_hours("t", 24, -1).alias("c"))["c"].to_list()
        assert out == [at(23), at(47), at(47), at(47)]

    def test_hourly_forecast_blocks_follow_the_grid_origin(self) -> None:
        fc = forecast([1.0] * 48, issue_h=0, first_lead_h=1)
        out = align.regrid_forecast(fc, 24, origin_hours=-1)
        # the block ending h23 would need hour 0 (not forecast); only h24..h47 is whole
        assert out["valid_time_utc"].to_list() == [at(47)]

    def test_a_block_that_starts_before_the_issue_time_is_not_placed(self) -> None:
        # label h0 + 23 h is a block (-1, 23]: it began one hour before the issue
        fc = forecast([1.0, 2.0], issue_h=0, first_lead_h=0, step_h=24)
        out = align.place_on_grid(fc, 24, origin_hours=-1, shift_hours=23.0)
        assert out["valid_time_utc"].to_list() == [at(47)]

    def test_an_hourly_table_is_left_as_it_is(self) -> None:
        fc = forecast([1.0, 2.0], issue_h=0, first_lead_h=0.5, step_h=1.0)
        assert align.place_on_grid(fc, 1).equals(fc)

    def test_a_table_off_the_grid_is_refused_with_the_missing_setting_named(
        self,
    ) -> None:
        fc = forecast([1.0, 2.0], issue_h=0, first_lead_h=24, step_h=24)
        with pytest.raises(ValueError, match="stamp_shift_hours"):
            align.place_on_grid(fc, 24, origin_hours=-1)

    def test_native_step_is_detected(self) -> None:
        assert native_step_hours(forecast([1.0, 2.0, 3.0], step_h=3.0)) == 3.0


class TestPersistence:
    def test_uses_last_truth_ended_two_hours_before_issue(self) -> None:
        tr = truth([10.0, 11.0, 12.0, 13.0])  # stamps 1,2,3,4
        issues = forecast([0.0, 0.0], issue_h=5)  # cut-off = 3 -> value 12
        out = align.persistence_forecast(issues, tr)
        assert out["q50"].to_list() == [12.0, 12.0]
        assert out["source"].unique().to_list() == ["persistence"]

    def test_issue_without_recent_truth_is_dropped(self) -> None:
        tr = truth([10.0])  # stamp 1
        issues = forecast([0.0], issue_h=100)
        assert align.persistence_forecast(issues, tr).is_empty()


class TestPairBafu:
    def _bafu(self) -> pl.DataFrame:
        runs = [
            forecast([float(i) for i in range(1, 13)], source="bafu", issue_h=h)
            for h in (3, 9)
        ]
        return pl.concat(runs)

    def _anchors(self, hours: list[float]) -> pl.DataFrame:
        return pl.concat([forecast([0.0], issue_h=h) for h in hours]).select(
            "station_code", "issue_time_utc"
        )

    def test_pairs_newest_run_at_or_before_within_six_hours(self) -> None:
        out = align.pair_bafu(self._bafu(), self._anchors([10, 16, 9]))
        ages = (
            out.select("issue_time_utc", "age_hours", "bafu_issue_time_utc")
            .unique()
            .sort("issue_time_utc")
        )
        assert ages["issue_time_utc"].to_list() == [at(9), at(10)]
        assert ages["age_hours"].to_list() == [0.0, 1.0]
        # anchor 16 is 7 h after the newest run (09) -> dropped

    def test_leads_count_from_the_model_issue_time(self) -> None:
        out = align.pair_bafu(self._bafu(), self._anchors([10]))
        first = out.sort("valid_time_utc").row(0, named=True)
        assert first["valid_time_utc"] == at(11)  # BAFU's first stamp after 10:00
        assert first["lead_hours"] == 1.0

    def test_anchor_before_any_run_is_dropped(self) -> None:
        assert align.pair_bafu(self._bafu(), self._anchors([1])).is_empty()


class TestHorizonAndSample:
    def test_common_horizon_is_the_shortest(self) -> None:
        frames = {"a": forecast([1.0] * 72), "b": forecast([1.0] * 117)}
        assert align.common_horizon_hours(frames) == 72.0

    def test_same_sample_keeps_intersection_and_counts_drops(self) -> None:
        a = forecast([1.0, 2.0, 3.0, 4.0], source="a")
        b = forecast([1.0, 2.0], source="b")  # issue/mid-day shorter horizon
        c = forecast([1.0, 2.0, 3.0], source="c", issue_h=0)
        out, dropped = align.same_sample({"a": a, "b": b, "c": c})
        assert out["a"].height == out["b"].height == out["c"].height == 2
        assert dropped == {"a": 2, "b": 0, "c": 1}

    def test_run_starting_mid_day_only_matches_its_own_keys(self) -> None:
        a = pl.concat(
            [
                forecast([1.0, 2.0], source="a", issue_h=0),
                forecast([1.0, 2.0], source="a", issue_h=13),
            ]
        )
        b = forecast([1.0, 2.0], source="b", issue_h=13)
        out, dropped = align.same_sample({"a": a, "b": b})
        assert out["a"]["issue_time_utc"].unique().to_list() == [at(13)]
        assert dropped["a"] == 2

    def test_restrict_horizon_drops_non_positive_and_long_leads(self) -> None:
        fc = forecast([1.0, 2.0, 3.0], first_lead_h=0.0)
        assert align.restrict_horizon(fc, 1.0)["lead_hours"].to_list() == [1.0]

    def test_attach_truth_drops_rows_without_truth(self) -> None:
        out = align.attach_truth(forecast([1.0, 2.0, 3.0]), truth([5.0, 6.0]))
        assert out["truth"].to_list() == [5.0, 6.0]

    def test_empty_frames_rejected(self) -> None:
        with pytest.raises(ValueError, match="no sources"):
            align.common_horizon_hours({})
