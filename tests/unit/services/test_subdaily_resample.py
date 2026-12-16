"""Plan 805 A4a: the sub-daily helpers equal the M3 script functions (the oracle)."""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import polars as pl
import pytest

from sapphire_flow.services.subdaily_resample import (
    CET_DAY_GRID,
    ICON_3H_RULE,
    ICON_CET_DAY_RULE,
    THREE_HOUR_GRID,
    BucketRule,
    complete_bucket_resample,
    end_to_start,
    stitch_past_leg,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import AggregationMethod, SpatialRepresentation
from sapphire_flow.types.ids import StationId
from sapphire_flow.types.weather import WeatherForecastRecord

_PATH = Path(__file__).resolve().parents[3] / "scripts" / "m3_core.py"
_spec = importlib.util.spec_from_file_location("m3_core", _PATH)
assert _spec and _spec.loader
core = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("m3_core", core)
_spec.loader.exec_module(core)

H = timedelta(hours=1)
TS = pl.Datetime("us", "UTC")
RENAME = {"precipitation": "precip", "temperature": "t2m"}


def t(day: int, hour: int) -> datetime:
    return datetime(2026, 3, day, hour, tzinfo=UTC)


def hourly_end_stamped(
    start: datetime, hours: int, *, skip: tuple[datetime, ...] = ()
) -> pl.DataFrame:
    """End-stamped hourly frame; values vary so a wrong bin shows."""
    stamps = [start + H * k for k in range(1, hours + 1)]
    rows = [
        {
            "timestamp": s,
            "precipitation": 0.1 * (i % 7) + 0.3,
            "temperature": 5.0 + (i % 11),
        }
        for i, s in enumerate(stamps)
        if s not in skip
    ]
    return pl.DataFrame(
        rows,
        schema={
            "timestamp": TS,
            "precipitation": pl.Float64,
            "temperature": pl.Float64,
        },
    )


def as_script_frame(frame: pl.DataFrame) -> pl.DataFrame:
    return frame.rename(
        {
            "timestamp": "valid_time",
            **{k: v for k, v in RENAME.items() if k in frame.columns},
        }
    )


def helper_3h(frame: pl.DataFrame) -> pl.DataFrame:
    return complete_bucket_resample(
        end_to_start(frame),
        THREE_HOUR_GRID.step,
        phase=THREE_HOUR_GRID.phase,
        rule=ICON_3H_RULE,
    )


def helper_cet(frame: pl.DataFrame) -> pl.DataFrame:
    return complete_bucket_resample(
        end_to_start(frame),
        CET_DAY_GRID.step,
        phase=CET_DAY_GRID.phase,
        rule=ICON_CET_DAY_RULE,
    )


class TestThreeHourBins:
    def test_equals_script_on_complete_frame(self) -> None:
        frame = hourly_end_stamped(t(1, 0), 30)
        want = core.bin_hourly_to_3h(as_script_frame(frame), [])
        got = helper_3h(frame)
        assert got["timestamp"].to_list() == want["start"].to_list()
        assert got["precipitation"].to_list() == pytest.approx(want["precip"].to_list())
        assert got["temperature"].to_list() == pytest.approx(want["t2m"].to_list())

    def test_bin_start_holds_the_next_three_hours(self) -> None:
        frame = hourly_end_stamped(t(1, 0), 3)
        got = helper_3h(frame)
        assert got["timestamp"].to_list() == [t(1, 0)]
        assert got["precipitation"].to_list() == pytest.approx(
            [frame["precipitation"].sum()]
        )

    def test_bin_with_one_missing_hour_is_absent(self) -> None:
        frame = hourly_end_stamped(t(1, 0), 12, skip=(t(1, 5),))
        want = core.bin_hourly_to_3h(as_script_frame(frame), [])
        got = helper_3h(frame)
        assert t(1, 3) not in got["timestamp"].to_list()
        assert got["timestamp"].to_list() == want["start"].to_list()

    def test_null_precip_hour_nulls_only_that_column(self) -> None:
        frame = hourly_end_stamped(t(1, 0), 6).with_columns(
            pl.when(pl.col("timestamp") == t(1, 2))
            .then(None)
            .otherwise(pl.col("precipitation"))
            .alias("precipitation")
        )
        want = core.bin_hourly_to_3h(as_script_frame(frame), [])
        got = helper_3h(frame)
        assert got["precipitation"].to_list() == want["precip"].to_list()
        assert got["precipitation"][0] is None
        assert got["temperature"].to_list() == pytest.approx(want["t2m"].to_list())


class TestCetDays:
    def test_equals_script_on_synthetic_days(self) -> None:
        frame = hourly_end_stamped(t(1, 0), 24 * 3 + 5)
        want = core.bin_to_cet_days(as_script_frame(frame), [])
        got = helper_cet(frame)
        # the script labels CET day D as "D 00:00 UTC"; the helper stamps the start
        assert [ts + H for ts in got["timestamp"].to_list()] == want["day"].to_list()
        assert got["precipitation"].to_list() == pytest.approx(want["precip"].to_list())
        assert got["temperature"].to_list() == pytest.approx(want["t2m"].to_list())

    def test_day_runs_from_2300_utc_to_2300_utc(self) -> None:
        frame = hourly_end_stamped(t(1, 0) - H, 24 * 2)
        got = helper_cet(frame)
        assert got["timestamp"].to_list() == [t(1, 0) - H, t(2, 0) - H]
        assert CET_DAY_GRID.floor(ensure_utc(t(1, 22))) == ensure_utc(t(1, 0) - H)
        assert CET_DAY_GRID.floor(ensure_utc(t(1, 23))) == ensure_utc(t(1, 23))

    def test_sum_day_with_one_missing_slot_is_absent(self) -> None:
        frame = hourly_end_stamped(t(1, 0) - H, 24 * 3, skip=(t(2, 9),))
        want = core.bin_to_cet_days(as_script_frame(frame), [])
        got = helper_cet(frame)
        assert got["timestamp"].to_list() == [t(1, 0) - H, t(3, 0) - H]
        assert [ts + H for ts in got["timestamp"].to_list()] == want["day"].to_list()

    def test_sum_stays_null_when_mean_minimum_allows_the_day(self) -> None:
        frame = hourly_end_stamped(t(1, 0) - H, 24 * 3, skip=(t(2, 9),))
        rule = {
            "precipitation": ICON_CET_DAY_RULE["precipitation"],
            "temperature": BucketRule(method=AggregationMethod.MEAN, min_slots=23),
        }
        got = complete_bucket_resample(
            end_to_start(frame),
            CET_DAY_GRID.step,
            phase=CET_DAY_GRID.phase,
            rule=rule,
        )
        want = core.bin_to_cet_days(as_script_frame(frame), [], min_hours=23)
        assert got["precipitation"].to_list() == want["precip"].to_list()
        assert got["precipitation"][1] is None
        assert got["temperature"].to_list() == pytest.approx(want["t2m"].to_list())


class TestStampConversion:
    def test_end_to_start_moves_one_native_step_back(self) -> None:
        frame = hourly_end_stamped(t(1, 0), 2)
        assert end_to_start(frame)["timestamp"].to_list() == [t(1, 0), t(1, 1)]


class TestBucketRule:
    def test_sum_rule_rejects_a_minimum(self) -> None:
        with pytest.raises(ValueError, match="every native slot"):
            BucketRule(method=AggregationMethod.SUM, min_slots=2)

    def test_mean_rule_needs_a_minimum(self) -> None:
        with pytest.raises(ValueError, match="min_slots"):
            BucketRule(method=AggregationMethod.MEAN)

    def test_step_must_be_whole_native_steps(self) -> None:
        with pytest.raises(ValueError, match="native"):
            complete_bucket_resample(
                hourly_end_stamped(t(1, 0), 3),
                timedelta(minutes=90),
                phase=timedelta(0),
                rule=ICON_3H_RULE,
            )


def record(
    cycle: datetime, valid: datetime, param: str, value: float, member: int | None = 0
) -> WeatherForecastRecord:
    return WeatherForecastRecord(
        id=uuid4(),
        station_id=StationId(uuid4()),
        nwp_source="icon_ch2_eps",
        cycle_time=ensure_utc(cycle),
        valid_time=ensure_utc(valid),
        parameter=param,
        spatial_type=SpatialRepresentation.BASIN_AVERAGE,
        band_id=None,
        member_id=member,
        value=value,
        created_at=ensure_utc(t(1, 0)),
    )


def cycles_frame_and_records() -> tuple[pl.DataFrame, list[WeatherForecastRecord]]:
    """Cycles 00, 06, 12, 18Z with leads 0..20 h; the value encodes cycle and lead."""
    rows: list[dict[str, object]] = []
    recs: list[WeatherForecastRecord] = []
    for cycle_hour in (0, 6, 12, 18):
        cycle = t(1, cycle_hour)
        for lead in range(0, 21):
            valid = cycle + H * lead
            precip = 0.0 if lead == 0 else cycle_hour + lead / 100
            temp = 10.0 + cycle_hour + lead / 10
            rows.append(
                {
                    "cycle_time": cycle,
                    "valid_time": valid,
                    "precip": precip,
                    "t2m": temp,
                }
            )
            recs.append(record(cycle, valid, "precipitation", precip))
            recs.append(record(cycle, valid, "temperature", temp))
            recs.append(
                record(cycle, valid, "precipitation", 99.0, member=7)
            )  # not control
    frame = pl.DataFrame(
        rows,
        schema={
            "cycle_time": TS,
            "valid_time": TS,
            "precip": pl.Float64,
            "t2m": pl.Float64,
        },
    )
    return frame, recs


class TestStitchPastLeg:
    def test_equals_script_stitch(self) -> None:
        frame, recs = cycles_frame_and_records()
        want = core.stitch_past_hourly(frame)
        got = stitch_past_leg(recs)
        assert got["timestamp"].to_list() == want["valid_time"].to_list()
        assert got["precipitation"].to_list() == pytest.approx(want["precip"].to_list())
        assert got["temperature"].to_list() == pytest.approx(want["t2m"].to_list())

    def test_lead_zero_is_never_used(self) -> None:
        _, recs = cycles_frame_and_records()
        got = stitch_past_leg([r for r in recs if r.cycle_time == ensure_utc(t(1, 0))])
        assert ensure_utc(t(1, 0)) not in got["timestamp"].to_list()

    def test_lead_above_cap_stays_a_gap(self) -> None:
        _, recs = cycles_frame_and_records()
        got = stitch_past_leg([r for r in recs if r.cycle_time == ensure_utc(t(1, 0))])
        assert max(got["timestamp"].to_list()) == t(1, 12)

    def test_freshest_covering_cycle_wins(self) -> None:
        _, recs = cycles_frame_and_records()
        got = stitch_past_leg(recs).filter(pl.col("timestamp") == t(1, 8))
        # cycles 00 (lead 8) and 06 (lead 2) cover 08Z: 06Z is the freshest
        assert got["precipitation"].to_list() == pytest.approx([6 + 2 / 100])

    def test_empty_records_give_empty_frame(self) -> None:
        assert stitch_past_leg([]).is_empty()


class TestChainAndValidation:
    def test_empty_stitch_has_typed_columns_and_chains(self) -> None:
        past = stitch_past_leg([])
        assert past.schema == pl.Schema(
            {"timestamp": TS, "precipitation": pl.Float64, "temperature": pl.Float64}
        )
        binned = complete_bucket_resample(
            end_to_start(past),
            THREE_HOUR_GRID.step,
            phase=THREE_HOUR_GRID.phase,
            rule=ICON_3H_RULE,
        )
        assert binned.is_empty()

    def test_stitch_without_temperature_chains_to_empty_not_error(self) -> None:
        _, recs = cycles_frame_and_records()
        past = stitch_past_leg([r for r in recs if r.parameter == "precipitation"])
        assert past["temperature"].null_count() == past.height
        binned = complete_bucket_resample(
            end_to_start(past),
            THREE_HOUR_GRID.step,
            phase=THREE_HOUR_GRID.phase,
            rule=ICON_3H_RULE,
        )
        assert binned["precipitation"].null_count() == 0
        assert binned["temperature"].null_count() == binned.height

    def test_duplicate_timestamps_do_not_double_count_in_a_sum(self) -> None:
        frame = hourly_end_stamped(t(1, 0), 3)
        doubled = pl.concat([frame, frame.head(1)])
        got = helper_3h(doubled)
        assert got["precipitation"].to_list() == pytest.approx(
            helper_3h(frame)["precipitation"].to_list()
        )
        short = pl.concat([frame.head(2), frame.head(1)])  # 3 rows, only 2 slots
        assert helper_3h(short).is_empty()

    def test_min_slots_above_slot_count_is_rejected(self) -> None:
        rule = {"temperature": BucketRule(method=AggregationMethod.MEAN, min_slots=4)}
        with pytest.raises(ValueError, match="min_slots"):
            complete_bucket_resample(
                hourly_end_stamped(t(1, 0), 3),
                THREE_HOUR_GRID.step,
                phase=THREE_HOUR_GRID.phase,
                rule=rule,
            )

    def test_phase_must_be_a_whole_number_of_native_steps(self) -> None:
        with pytest.raises(ValueError, match="phase"):
            complete_bucket_resample(
                hourly_end_stamped(t(1, 0), 3),
                THREE_HOUR_GRID.step,
                phase=timedelta(minutes=30),
                rule=ICON_3H_RULE,
            )
