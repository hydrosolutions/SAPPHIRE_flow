"""Plan 800 M3: pure logic of the offline sub-daily evaluation (scripts/m3_core.py)."""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest

_PATH = Path(__file__).resolve().parents[3] / "scripts" / "m3_core.py"
_spec = importlib.util.spec_from_file_location("m3_core", _PATH)
assert _spec and _spec.loader
core = importlib.util.module_from_spec(_spec)
sys.modules["m3_core"] = core
_spec.loader.exec_module(core)

H = timedelta(hours=1)


def t(day: int, hour: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, tzinfo=UTC)


def hourly(start: datetime, n: int, precip: float = 1.0, t2m: float = 5.0):
    """``n`` hourly end-stamped rows beginning with the hour ending ``start + 1h``."""
    return pl.DataFrame(
        {
            "valid_time": [start + H * (k + 1) for k in range(n)],
            "precip": [precip + k for k in range(n)],
            "t2m": [t2m + k for k in range(n)],
        }
    ).with_columns(pl.col("valid_time").cast(core.TS))


class TestUnits:
    def test_mm_per_step_round_trip(self) -> None:
        q = np.array([10.0, 250.0])
        mm = core.m3s_to_mm_per_step(q, 500.0)
        assert core.mm_per_step_to_m3s(mm, 500.0) == pytest.approx(q)

    def test_known_value(self) -> None:
        # 1 mm over 100 km2 in 3 h = 1e5 m3 / 10800 s
        assert core.mm_per_step_to_m3s(np.array([1.0]), 100.0)[0] == pytest.approx(
            1e5 / 10800
        )

    def test_daily_conversion(self) -> None:
        # 1 m3/s over 86.4 km2 for one day = 1 mm
        assert core.m3s_to_mm_per_day(np.array([1.0]), 86.4)[0] == pytest.approx(1.0)


class TestBinHourlyTo3h:
    def test_start_stamp_holds_the_next_three_end_stamped_hours(self) -> None:
        frame = hourly(t(1, 0), 6, precip=1.0, t2m=10.0)  # ends 01..06
        out = core.bin_hourly_to_3h(frame, [])
        assert out["start"].to_list() == [t(1, 0), t(1, 3)]
        assert out["precip"].to_list() == [1 + 2 + 3, 4 + 5 + 6]
        assert out["t2m"].to_list() == [11.0, 14.0]

    def test_incomplete_bin_is_dropped_not_filled(self) -> None:
        frame = hourly(t(1, 0), 5)
        out = core.bin_hourly_to_3h(frame, [])
        assert out["start"].to_list() == [t(1, 0)]

    def test_null_hour_makes_bin_null(self) -> None:
        frame = hourly(t(1, 0), 3).with_columns(
            pl.when(pl.col("valid_time") == t(1, 2))
            .then(None)
            .otherwise(pl.col("precip"))
            .alias("precip")
        )
        out = core.bin_hourly_to_3h(frame, [])
        assert out["precip"].to_list() == [None]
        assert out["t2m"].to_list() == [pytest.approx(6.0)]


class TestBinTruth:
    def test_end_stamped_mean_per_start_bin(self) -> None:
        truth = pl.DataFrame(
            {
                "station_code": "2009",
                "valid_time_utc": [t(1, 1), t(1, 2), t(1, 3), t(1, 4)],
                "truth": [3.0, 6.0, 9.0, 100.0],
            }
        ).with_columns(pl.col("valid_time_utc").cast(core.TS))
        out = core.bin_truth_to_3h(truth)
        assert out["start"].to_list() == [t(1, 0)]
        assert out["q_m3s"].to_list() == [6.0]


class TestStitch:
    def test_freshest_earlier_cycle_wins_and_lead_zero_is_unused(self) -> None:
        rows = []
        for cycle in (t(1, 0), t(1, 6)):
            for lead in range(0, 13):
                rows.append((cycle, cycle + H * lead, float(cycle.hour), 0.0))
        frame = pl.DataFrame(
            rows, schema=["cycle_time", "valid_time", "precip", "t2m"], orient="row"
        ).with_columns(
            pl.col("cycle_time").cast(core.TS), pl.col("valid_time").cast(core.TS)
        )
        out = core.stitch_past_hourly(frame)
        by_valid = dict(zip(out["valid_time"], out["precip"], strict=True))
        assert by_valid[t(1, 6)] == 0.0  # cycle 00 lead 6, not cycle 06 lead 0
        assert by_valid[t(1, 7)] == 6.0  # cycle 06 lead 1 beats cycle 00 lead 7
        assert t(1, 0) not in by_valid

    def test_missing_cycle_falls_back_within_reach_only(self) -> None:
        frame = pl.DataFrame(
            [(t(1, 0), t(1, 0) + H * k, 1.0, 1.0) for k in range(1, 20)],
            schema=["cycle_time", "valid_time", "precip", "t2m"],
            orient="row",
        ).with_columns(
            pl.col("cycle_time").cast(core.TS), pl.col("valid_time").cast(core.TS)
        )
        out = core.stitch_past_hourly(frame)
        assert out["valid_time"].max() == t(1, 12)


class TestCetDays:
    def test_day_is_the_date_of_the_end_stamp(self) -> None:
        frame = pl.DataFrame(
            {
                "valid_time": [t(2, 0) + H * k for k in range(24)],
                "q": [1.0] * 24,
            }
        ).with_columns(pl.col("valid_time").cast(core.TS))
        out = core.bin_to_cet_days(frame, [])
        assert out["day"].to_list() == [t(2, 0)]

    def test_short_day_needs_min_hours(self) -> None:
        frame = pl.DataFrame(
            {"valid_time": [t(2, 1) + H * k for k in range(22)], "q": [2.0] * 22}
        ).with_columns(pl.col("valid_time").cast(core.TS))
        assert core.bin_to_cet_days(frame, []).is_empty()
        assert core.bin_to_cet_days(frame, [], min_hours=22).height == 1

    def test_precipitation_needs_all_24_hours(self) -> None:
        frame = pl.DataFrame(
            {"valid_time": [t(2, 1) + H * k for k in range(23)], "precip": [1.0] * 23}
        ).with_columns(pl.col("valid_time").cast(core.TS))
        out = core.bin_to_cet_days(frame, [], min_hours=23)
        assert out["precip"].to_list() == [None]


class TestStamps:
    def test_past_ends_at_issue_and_future_starts_at_issue(self) -> None:
        past = core.bin_starts_before(t(5, 6))
        fut = core.bin_starts_from(t(5, 6))
        assert len(past) == 56 and len(fut) == 24
        assert past[-1] + core.STEP == t(5, 6)
        assert fut[0] == t(5, 6)

    def test_daily_windows(self) -> None:
        past = core.day_starts_before(t(5, 18))
        fut = core.day_starts_from(t(5, 18))
        assert len(past) == 210 and past[-1] == t(4, 0)
        assert fut[0] == t(5, 0) and len(fut) == 4


class TestDropReason:
    def _cov(self, **over: bool) -> object:
        base = dict.fromkeys(
            (
                "lookback_in_archive",
                "issuing_cycle",
                "past_weather",
                "past_truth",
                "daily_past_weather",
                "daily_past_truth",
                "future",
                "daily_future",
            ),
            True,
        )
        base.update(over)
        return core.IssueCoverage(**base)

    def test_all_covered_is_ok(self) -> None:
        assert core.drop_reason(self._cov()) is core.DropReason.OK

    def test_first_failing_requirement_is_named(self) -> None:
        cov = self._cov(past_truth=False, future=False)
        assert core.drop_reason(cov) is core.DropReason.PAST_TRUTH_GAP

    def test_archive_start_comes_first(self) -> None:
        cov = self._cov(lookback_in_archive=False, issuing_cycle=False)
        assert core.drop_reason(cov) is core.DropReason.LOOKBACK_BEFORE_ARCHIVE

    def test_covers_requires_every_stamp(self) -> None:
        needed = core.bin_starts_before(t(5, 6))
        assert core.covers(set(needed), needed)
        assert not core.covers(set(needed[1:]), needed)


class TestPooling:
    def test_identical_members_pool_to_the_member(self) -> None:
        grid = core.dense_levels(99)
        one = np.linspace(0.0, 10.0, 99)
        member_q = np.tile(one, (21, 2, 1))
        out = core.pool_member_quantiles(member_q, np.array([0.05, 0.5, 0.95]))
        # point-pooling of a 99-point grid is accurate to about one grid cell (0.1 here)
        assert out[0] == pytest.approx(np.quantile(one, [0.05, 0.5, 0.95]), abs=0.15)
        assert grid.shape == (99,)

    def test_two_separated_members_give_a_mixture_not_an_average(self) -> None:
        low = np.linspace(0.0, 1.0, 99)
        high = low + 100.0
        member_q = np.stack([low[None, :], high[None, :]])  # (2, 1, 99)
        out = core.pool_member_quantiles(member_q, np.array([0.25, 0.75]))[0]
        assert out[0] < 1.0
        assert out[1] > 100.0

    def test_quantile_at_interpolates_on_the_grid(self) -> None:
        grid = core.dense_levels(99)
        q = (grid * 100.0)[None, :]
        out = core.quantile_at(q, grid, (0.05, 0.5))
        assert out[0] == pytest.approx([5.0, 50.0])


class TestLongRows:
    def test_valid_time_is_end_stamp_and_lead_follows(self) -> None:
        starts = core.bin_starts_from(t(5, 6), 2)
        z = np.array([1.0, 2.0])
        out = core.long_rows(
            model="m",
            station_code="2009",
            issue=t(5, 6),
            start_stamps=starts,
            q25=z,
            q50=z,
            q75=z,
            q_min=z,
            q_max=z,
        )
        assert out["valid_time_utc"].to_list() == [t(5, 9), t(5, 12)]
        assert out["lead_hours"].to_list() == [3.0, 6.0]
        assert set(out["source"]) == {"m3"}


class TestSeamDiagnostics:
    def _frame(self, fresh: float, older: float) -> pl.DataFrame:
        rows = []
        for cycle, lead_range, p in (
            (t(1, 6), range(1, 7), fresh),
            (t(1, 0), range(7, 13), older),
        ):
            rows += [
                (cycle, cycle + H * k, p, 4.0 if p == fresh else 2.0)
                for k in lead_range
            ]
        return pl.DataFrame(
            rows, schema=["cycle_time", "valid_time", "precip", "t2m"], orient="row"
        ).with_columns(
            pl.col("cycle_time").cast(core.TS), pl.col("valid_time").cast(core.TS)
        )

    def test_compares_fresh_and_older_cycle_over_the_same_six_hours(self) -> None:
        out = core.seam_diagnostics(self._frame(2.0, 1.0), t(1, 12))
        assert out["precip_fresh_mm"] == 12.0
        assert out["precip_older_mm"] == 6.0
        assert out["t2m_diff_c"] == pytest.approx(2.0)

    def test_missing_cycle_gives_none(self) -> None:
        frame = self._frame(2.0, 1.0).filter(pl.col("cycle_time") == t(1, 6))
        out = core.seam_diagnostics(frame, t(1, 12))
        assert out["precip_older_mm"] is None
