from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import numpy as np
import polars as pl
import pytest

from sapphire_flow.services.bafu_event_levels import (
    compute_event_levels,
    load_hourly_truth,
    regrid,
)

if TYPE_CHECKING:
    from pathlib import Path

T0 = datetime(2018, 1, 1, tzinfo=UTC)  # first end stamp
CUTOFF = datetime(2026, 7, 1, tzinfo=UTC)


def hourly(code: str, start: datetime, values: list[float | None]) -> pl.DataFrame:
    rows = [
        (code, start + timedelta(hours=i), v)
        for i, v in enumerate(values)
        if v is not None
    ]
    return pl.DataFrame(
        rows,
        schema={
            "station_code": pl.String,
            "valid_time_utc": pl.Datetime("us", "UTC"),
            "truth": pl.Float64,
        },
        orient="row",
    )


def years(n: float) -> int:
    return int(n * 24 * 365.25)


def level(res, code: str, grid: int) -> float:
    t = res.table.filter(
        (pl.col("station_code") == code) & (pl.col("grid_hours") == grid)
    )
    return t["level_m3s"].item()


class TestComputeEventLevels:
    def test_hourly_p95_of_known_series(self) -> None:
        n = years(6)
        values = [float(i % 100) for i in range(n)]
        res = compute_event_levels(
            hourly("1", T0, values), station_codes=["1"], cutoff=CUTOFF
        )
        assert level(res, "1", 1) == pytest.approx(float(np.quantile(values, 0.95)))
        assert res.excluded == ()

    def test_table_has_scoreboard_columns(self) -> None:
        res = compute_event_levels(
            hourly("1", T0, [1.0] * years(6)), station_codes=["1"], cutoff=CUTOFF
        )
        assert {
            "station_code",
            "grid_hours",
            "level_m3s",
            "window_start",
            "record_end",
        } <= set(res.table.columns)
        assert sorted(res.table["grid_hours"].unique().to_list()) == [1, 3, 24]

    def test_too_short_record_excluded_with_reason(self) -> None:
        res = compute_event_levels(
            hourly("1", T0, [1.0] * years(3)), station_codes=["1"], cutoff=CUTOFF
        )
        assert res.table.is_empty()
        assert [e.station_code for e in res.excluded] == ["1"]
        assert "5 y" in res.excluded[0].reason

    def test_eighty_percent_rule(self) -> None:
        n = years(8)
        values: list[float | None] = [1.0] * n
        for i in range(0, n, 5):  # 20% gaps -> 80% valid exactly passes
            values[i] = None
        ok = compute_event_levels(
            hourly("1", T0, values), station_codes=["1"], cutoff=CUTOFF
        )
        assert 1 not in {e.grid_hours for e in ok.excluded}
        assert {e.station_code for e in ok.excluded if e.grid_hours is None} == set()
        for i in range(1, n, 10):  # 30% missing in total
            values[i] = None
        bad = compute_event_levels(
            hourly("1", T0, values), station_codes=["1"], cutoff=CUTOFF
        )
        assert "valid share" in bad.excluded[0].reason

    def test_gauge_without_data_is_listed(self) -> None:
        res = compute_event_levels(
            hourly("1", T0, [1.0] * years(6)), station_codes=["1", "2"], cutoff=CUTOFF
        )
        assert [e.station_code for e in res.excluded] == ["2"]

    def test_cutoff_inside_the_data_ignores_later_values(self) -> None:
        n = years(6)
        cutoff = T0 + timedelta(hours=n // 2 + 10)  # only ~3 y before: too short
        short = compute_event_levels(
            hourly("1", T0, [1.0] * n), station_codes=["1"], cutoff=cutoff
        )
        assert len(short.excluded) == 1
        values = [1.0] * n + [1000.0] * years(1)
        res = compute_event_levels(
            hourly("1", T0, values), station_codes=["1"], cutoff=T0 + timedelta(hours=n)
        )
        assert level(res, "1", 1) == 1.0
        last = res.table.filter(pl.col("grid_hours") == 1)["record_end"].item()
        assert last < T0 + timedelta(hours=n)

    def test_record_end_precedes_cutoff_on_every_grid(self) -> None:
        res = compute_event_levels(
            hourly("1", T0, [1.0] * years(9)), station_codes=["1"], cutoff=CUTOFF
        )
        assert (res.table["record_end"] < CUTOFF).all()

    def test_grid_levels_use_block_means(self) -> None:
        n = years(6) // 24 * 24
        values = [
            float(i % 24) for i in range(n)
        ]  # daily mean constant per aligned day
        res = compute_event_levels(
            hourly("1", T0, values), station_codes=["1"], cutoff=CUTOFF
        )
        assert level(res, "1", 24) == pytest.approx(11.5)
        assert level(res, "1", 1) > level(res, "1", 24)


class TestRegrid:
    def test_day_holds_stamps_01_to_next_00(self) -> None:
        # stamps Jan 1 01:00 .. Jan 2 00:00 are day Jan 1 (end-stamp convention)
        day = hourly(
            "1", datetime(2020, 1, 1, 1, tzinfo=UTC), [float(i) for i in range(24)]
        )
        out = regrid(day, 24)
        assert out["valid_time_utc"].to_list() == [datetime(2020, 1, 2, tzinfo=UTC)]
        assert out["truth"].to_list() == [11.5]

    def test_incomplete_day_dropped(self) -> None:
        part = hourly("1", datetime(2020, 1, 1, 1, tzinfo=UTC), [1.0] * 23)
        assert regrid(part, 24).is_empty()

    def test_three_hour_block_ending_at_03(self) -> None:
        h = hourly("1", datetime(2020, 1, 1, 1, tzinfo=UTC), [3.0, 6.0, 9.0])
        out = regrid(h, 3)
        assert out["valid_time_utc"].to_list() == [datetime(2020, 1, 1, 3, tzinfo=UTC)]
        assert out["truth"].to_list() == [6.0]

    def test_day_spanning_month_boundary_is_complete(self) -> None:
        # end-stamp day Jan 31 = Jan 31 01:00 .. Feb 1 00:00 crosses the month end
        day = hourly("1", datetime(2020, 1, 31, 1, tzinfo=UTC), [2.0] * 24)
        out = regrid(day, 24)
        assert out["valid_time_utc"].to_list() == [datetime(2020, 2, 1, tzinfo=UTC)]


class TestLoadHourlyTruth:
    def write(
        self, out: Path, station: int, year: int, rows: list[tuple[str, float | None]]
    ) -> None:
        path = out / "q_hourly" / str(station) / f"{year}.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        pl.DataFrame(
            {
                "station_no": [station] * len(rows),
                "raw_timestamp_utc": [r[0] for r in rows],
                "value_m3s": [r[1] for r in rows],
            }
        ).write_parquet(path)

    def test_start_stamps_shift_one_hour_and_missing_dropped(
        self, tmp_path: Path
    ) -> None:
        self.write(
            tmp_path,
            2016,
            2025,
            [("2025-01-01T00:00:00Z", 5.0), ("2025-01-01T01:00:00Z", None)],
        )
        got = load_hourly_truth(tmp_path, [2016])
        assert got["station_code"].to_list() == ["2016"]
        assert got["valid_time_utc"].to_list() == [datetime(2025, 1, 1, 1, tzinfo=UTC)]

    def test_reads_across_year_files(self, tmp_path: Path) -> None:
        self.write(tmp_path, 2016, 2024, [("2024-12-31T23:00:00Z", 1.0)])
        self.write(tmp_path, 2016, 2025, [("2025-01-01T00:00:00Z", 2.0)])
        got = load_hourly_truth(tmp_path, [2016])
        assert got["valid_time_utc"].to_list() == [
            datetime(2025, 1, 1, 0, tzinfo=UTC),
            datetime(2025, 1, 1, 1, tzinfo=UTC),
        ]

    def test_no_files_gives_empty_frame(self, tmp_path: Path) -> None:
        assert load_hourly_truth(tmp_path, [2016]).is_empty()


class TestPerGridYears:
    def test_grid_with_under_five_years_of_complete_blocks_excluded(self) -> None:
        n = years(8)
        values: list[float | None] = [1.0] * n
        for i in range(0, n, 6):  # half the 3 h blocks and every day lose an hour
            values[i] = None
        res = compute_event_levels(
            hourly("1", T0, values), station_codes=["1"], cutoff=CUTOFF
        )
        assert sorted(res.table["grid_hours"].unique().to_list()) == [1]
        reasons = {e.grid_hours for e in res.excluded}
        assert reasons == {3, 24}
