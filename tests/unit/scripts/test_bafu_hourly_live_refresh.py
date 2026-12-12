"""Plan 805 B1: current-month BAFU hourly refresh script."""

from __future__ import annotations

import gzip
import importlib.util
import sys
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest

from sapphire_flow.services.bafu_hourly import FetchResponse, Month

_PATH = Path(__file__).resolve().parents[3] / "scripts" / "bafu_hourly_live_refresh.py"
_spec = importlib.util.spec_from_file_location("bafu_hourly_live_refresh", _PATH)
assert _spec and _spec.loader
live = importlib.util.module_from_spec(_spec)
sys.modules["bafu_hourly_live_refresh"] = live
_spec.loader.exec_module(live)

HEADER = (
    "station_name,station_latitude,station_longitude,parameter_name,ts_name,"
    "unit_name,unit_symbol,station_no,station_id,timestamp,value,release_state"
)


def canned(rows: list[tuple[str, str, str]]) -> bytes:
    lines = [HEADER] + [
        f"x,0,0,Q,StundeMittel,Kubikmeter pro Sekunde,m3/s,{st},1,{ts},{v},"
        for st, ts, v in rows
    ]
    return gzip.compress("\n".join(lines).encode())


class FakeFetcher:
    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files
        self.urls: list[str] = []

    def get(self, url: str) -> FetchResponse:
        self.urls.append(url)
        name = url.rsplit("_", 1)[-1]
        if name in self.files:
            return FetchResponse(status=200, content=self.files[name])
        return FetchResponse(status=404, content=b"")


def at(day: int) -> datetime:
    return datetime(2026, 12, day, 9, tzinfo=UTC)


STATIONS = frozenset({2009, 2011})


def run(out: Path, fetcher: FakeFetcher, now: datetime) -> int:
    return live.refresh(
        out_dir=out,
        stations=STATIONS,
        fetcher=fetcher,
        clock=lambda: now,
        sleep=lambda _s: None,
    )


class TestMonthsToFetch:
    def test_only_the_current_month_after_three_days(self) -> None:
        assert live.months_to_fetch(at(5)) == [Month(year=2026, month=12)]

    def test_previous_month_too_while_the_current_one_is_young(self) -> None:
        assert live.months_to_fetch(at(2)) == [
            Month(year=2026, month=11),
            Month(year=2026, month=12),
        ]


class TestRefresh:
    FILE = canned(
        [
            ("2009", "2026-12-01T00:00:00Z", "10.5"),
            ("2009", "2026-12-01T01:00:00Z", "11.5"),
            ("2011", "2026-12-01T00:00:00Z", "3.0"),
            ("9999", "2026-12-01T00:00:00Z", "1.0"),
        ]
    )

    def test_writes_the_plan_802_layout_with_start_stamps(self, tmp_path: Path) -> None:
        assert run(tmp_path, FakeFetcher({"202612.csv.gz": self.FILE}), at(9)) == 0
        got = pl.read_parquet(tmp_path / "q_hourly" / "2009" / "2026.parquet")
        assert got["raw_timestamp_utc"].to_list() == [
            "2026-12-01T00:00:00Z",
            "2026-12-01T01:00:00Z",
        ]
        assert got["value_m3s"].to_list() == [10.5, 11.5]
        assert not (tmp_path / "q_hourly" / "9999").exists()

    def test_rerun_is_idempotent_and_replaces_the_month(self, tmp_path: Path) -> None:
        run(tmp_path, FakeFetcher({"202612.csv.gz": self.FILE}), at(9))
        newer = canned([("2009", "2026-12-01T00:00:00Z", "12.0")])
        run(tmp_path, FakeFetcher({"202612.csv.gz": newer}), at(9))
        got = pl.read_parquet(tmp_path / "q_hourly" / "2009" / "2026.parquet")
        assert got["value_m3s"].to_list() == [12.0]

    def test_newest_hour_is_end_stamped_in_the_summary(self, tmp_path: Path) -> None:
        run(tmp_path, FakeFetcher({"202612.csv.gz": self.FILE}), at(9))
        summary = (tmp_path / "refresh.json").read_text()
        assert "2026-12-01T02:00:00+00:00" in summary

    def test_unpublished_month_is_not_an_error(self, tmp_path: Path) -> None:
        assert run(tmp_path, FakeFetcher({}), at(9)) == 0

    def test_corrupt_download_fails_the_run_but_not_with_an_exception(
        self, tmp_path: Path
    ) -> None:
        assert run(tmp_path, FakeFetcher({"202612.csv.gz": b"nope"}), at(9)) == 1

    def test_never_writes_into_the_plan_802_store(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="Plan 802"):
            run(tmp_path / "bafu_hourly", FakeFetcher({}), at(9))
