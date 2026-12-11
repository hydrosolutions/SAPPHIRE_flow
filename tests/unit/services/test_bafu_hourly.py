from __future__ import annotations

import gzip
import hashlib
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import polars as pl
import pytest

from sapphire_flow.services.bafu_hourly import (
    CorruptFileError,
    DiskSpaceError,
    FetchError,
    FetchResponse,
    Manifest,
    Month,
    check_free_space,
    download_months,
    latest_complete_month,
    month_range,
    parse_month,
    station_year_path,
)

if TYPE_CHECKING:
    from pathlib import Path

HEADER = (
    "station_name,station_latitude,station_longitude,parameter_name,ts_name,"
    "unit_name,unit_symbol,station_no,station_id,timestamp,value,release_state"
)
GIB = 1024**3


def row(
    station: int = 2016,
    stamp: str = "2025-06-01T00:00:00Z",
    value: str = "10.5",
    *,
    param: str = "Q",
    ts: str = "StundeMittel",
    unit: str = "m3/s",
    state: str = "3",
) -> str:
    head = f"X,46.0,7.0,{param},{ts},Abfluss,{unit},{station},{station}"
    return f"{head},{stamp},{value},{state}"


def gz(*rows: str) -> bytes:
    return gzip.compress(("\n".join([HEADER, *rows]) + "\n").encode())


class FakeFetcher:
    def __init__(
        self, files: dict[str, FetchResponse | list[FetchResponse | Exception]]
    ):
        self.files = files
        self.calls: list[str] = []

    def get(self, url: str) -> FetchResponse:
        self.calls.append(url)
        item = self.files.get(
            url.rsplit("_", 1)[-1][:6], FetchResponse(status=404, content=b"")
        )
        if isinstance(item, list):
            nxt = item.pop(0) if len(item) > 1 else item[0]
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        return item


def ok(content: bytes) -> FetchResponse:
    return FetchResponse(status=200, content=content)


NOW = datetime(2026, 12, 11, tzinfo=UTC)
ROOMY = lambda _p: 100 * GIB  # noqa: E731


def run(tmp_path: Path, fetcher: FakeFetcher, months: list[str], **kw: object):
    sleeps: list[float] = []
    summary = download_months(
        months=[Month.parse(m) for m in months],
        stations=frozenset(kw.pop("stations", {2016})),  # type: ignore[arg-type]
        out_dir=tmp_path,
        fetcher=fetcher,
        clock=lambda: NOW,
        sleep=sleeps.append,
        free_bytes=kw.pop("free_bytes", ROOMY),  # type: ignore[arg-type]
        **kw,  # type: ignore[arg-type]
    )
    return summary, sleeps


class TestMonth:
    def test_range_crosses_year(self) -> None:
        got = [
            m.label()
            for m in month_range(Month.parse("2024-11"), Month.parse("2025-02"))
        ]
        assert got == ["2024-11", "2024-12", "2025-01", "2025-02"]

    def test_latest_complete_month_is_previous_utc_month(self) -> None:
        assert latest_complete_month(NOW).label() == "2026-11"
        assert (
            latest_complete_month(datetime(2027, 1, 1, tzinfo=UTC)).label() == "2026-12"
        )

    def test_url_matches_bulk_layout(self) -> None:
        assert Month.parse("2025-06").url.endswith(
            "/2025/water_observations_2025_data_1hour_mean_202506.csv.gz"
        )


class TestParseMonth:
    def parse(self, *rows: str, stations: set[int] | None = None):
        return parse_month(gz(*rows), frozenset(stations or {2016}), source_file="f")

    def test_keeps_only_q_of_wanted_stations(self) -> None:
        p = self.parse(row(), row(param="W"), row(param="WT"), row(station=9999))
        assert p.frame["station_no"].to_list() == [2016]
        assert p.frame["value_m3s"].to_list() == [10.5]

    def test_two_series_one_row_per_stamp_prefers_stundemittel(self) -> None:
        p = self.parse(row(ts="StundeMittel_01", value="11"), row(ts="StundeMittel"))
        assert p.frame["value_m3s"].to_list() == [10.5]
        assert p.removed[2016]["duplicate"] == 1

    def test_nan_twin_dropped_and_counted(self) -> None:
        p = self.parse(
            row(value=""),
            row(value="7"),
            row(value="NaN", stamp="2025-06-01T01:00:00Z"),
        )
        assert p.frame["value_m3s"].to_list() == [7.0]
        assert p.removed[2016]["nan"] == 2

    def test_negative_becomes_missing_with_flag(self) -> None:
        p = self.parse(row(value="-3.2"))
        assert p.frame["value_m3s"].to_list() == [None]
        assert p.frame["qc_flag"].to_list() == ["negative"]
        assert p.removed[2016]["negative"] == 1

    def test_zero_is_valid(self) -> None:
        p = self.parse(row(value="0"))
        assert p.frame["value_m3s"].to_list() == [0.0]
        assert p.frame["qc_flag"].to_list() == [None]

    def test_both_unit_spellings_accepted(self) -> None:
        p = self.parse(row(unit="m3/s"), row(unit="m³/s", stamp="2025-06-01T01:00:00Z"))
        assert p.frame["value_m3s"].to_list() == [10.5, 10.5]

    def test_unexpected_unit_is_flagged_not_trusted(self) -> None:
        p = self.parse(row(unit="l/s"))
        assert p.frame["value_m3s"].to_list() == [None]
        assert p.frame["qc_flag"].to_list() == ["unit"]

    def test_raw_stamp_is_kept_untouched(self) -> None:
        p = self.parse(row(stamp="2025-06-01T00:00:00Z"))
        assert p.frame["raw_timestamp_utc"].to_list() == ["2025-06-01T00:00:00Z"]

    def test_station_without_q_is_reported(self) -> None:
        p = self.parse(row(param="W"), stations={2016})
        assert p.frame.is_empty()
        assert p.stations_with_q == frozenset()

    def test_truncated_gzip_rejected(self) -> None:
        with pytest.raises(CorruptFileError, match="gzip"):
            parse_month(gz(row())[:-12], frozenset({2016}), source_file="f")

    def test_header_only_file_rejected(self) -> None:
        with pytest.raises(CorruptFileError, match="no rows"):
            parse_month(gz(), frozenset({2016}), source_file="f")


class TestDownload:
    def test_stores_year_file_and_manifest(self, tmp_path: Path) -> None:
        content = gz(row(), row(stamp="2025-06-01T01:00:00Z", value="12"))
        summary, _ = run(tmp_path, FakeFetcher({"202506": ok(content)}), ["2025-06"])
        assert summary.downloaded == ("2025-06",)
        stored = pl.read_parquet(station_year_path(tmp_path, 2016, 2025))
        assert stored["value_m3s"].to_list() == [10.5, 12.0]
        entry = next(iter(Manifest.load(tmp_path).files.values()))
        assert (entry.status, entry.rows, entry.bytes) == ("complete", 2, len(content))
        assert entry.sha256 == hashlib.sha256(content).hexdigest()

    def test_missing_month_recorded_as_missing(self, tmp_path: Path) -> None:
        summary, _ = run(tmp_path, FakeFetcher({}), ["2025-06"])
        assert summary.missing == ("2025-06",)
        entry = next(iter(Manifest.load(tmp_path).files.values()))
        assert entry.status == "missing"
        assert not station_year_path(tmp_path, 2016, 2025).exists()

    def test_rerun_skips_complete_months(self, tmp_path: Path) -> None:
        f = FakeFetcher({"202506": ok(gz(row()))})
        run(tmp_path, f, ["2025-06"])
        summary, _ = run(tmp_path, f, ["2025-06"])
        assert summary.skipped == ("2025-06",)
        assert len(f.calls) == 1

    def test_recheck_replaces_changed_file_and_keeps_old_hash(
        self, tmp_path: Path
    ) -> None:
        old, new = gz(row(value="10")), gz(row(value="20"))
        run(tmp_path, FakeFetcher({"202506": ok(old)}), ["2025-06"])
        summary, _ = run(
            tmp_path, FakeFetcher({"202506": ok(new)}), ["2025-06"], recheck=True
        )
        assert summary.changed == ("2025-06",)
        entry = next(iter(Manifest.load(tmp_path).files.values()))
        assert entry.sha256 == hashlib.sha256(new).hexdigest()
        assert [p["sha256"] for p in entry.previous] == [
            hashlib.sha256(old).hexdigest()
        ]
        stored = pl.read_parquet(station_year_path(tmp_path, 2016, 2025))
        assert stored["value_m3s"].to_list() == [20.0]

    def test_recheck_unchanged_file_is_not_reported_changed(
        self, tmp_path: Path
    ) -> None:
        f = FakeFetcher({"202506": ok(gz(row()))})
        run(tmp_path, f, ["2025-06"])
        summary, _ = run(tmp_path, f, ["2025-06"], recheck=True)
        assert summary.changed == ()
        assert summary.skipped == ("2025-06",)

    def test_second_month_in_same_year_appends(self, tmp_path: Path) -> None:
        f = FakeFetcher(
            {
                "202506": ok(gz(row(stamp="2025-06-01T00:00:00Z"))),
                "202507": ok(gz(row(stamp="2025-07-01T00:00:00Z", value="3"))),
            }
        )
        run(tmp_path, f, ["2025-06", "2025-07"])
        stored = pl.read_parquet(station_year_path(tmp_path, 2016, 2025))
        assert stored["raw_timestamp_utc"].to_list() == [
            "2025-06-01T00:00:00Z",
            "2025-07-01T00:00:00Z",
        ]

    def test_station_with_no_q_listed_and_never_seen(self, tmp_path: Path) -> None:
        f = FakeFetcher({"202506": ok(gz(row(), row(station=2018, param="W")))})
        summary, _ = run(tmp_path, f, ["2025-06"], stations={2016, 2018})
        entry = next(iter(Manifest.load(tmp_path).files.values()))
        assert entry.stations_without_q == [2018]
        assert summary.stations_never_seen == (2018,)

    def test_new_station_triggers_fetch_of_complete_month(self, tmp_path: Path) -> None:
        f = FakeFetcher({"202506": ok(gz(row(), row(station=2018)))})
        run(tmp_path, f, ["2025-06"])
        run(tmp_path, f, ["2025-06"], stations={2016, 2018})
        assert len(f.calls) == 2
        assert station_year_path(tmp_path, 2018, 2025).exists()

    def test_truncated_gzip_retried_then_recovers(self, tmp_path: Path) -> None:
        good = gz(row())
        f = FakeFetcher({"202506": [ok(good[:-10]), ok(good)]})
        summary, sleeps = run(tmp_path, f, ["2025-06"])
        assert summary.downloaded == ("2025-06",)
        assert sleeps == [2.0]

    def test_retry_cap_three_then_month_fails_without_manifest_entry(
        self, tmp_path: Path
    ) -> None:
        f = FakeFetcher({"202506": [FetchResponse(status=503, content=b"")]})
        summary, sleeps = run(tmp_path, f, ["2025-06"])
        assert summary.failed == ("2025-06",)
        assert len(f.calls) == 3
        assert sleeps == [2.0, 4.0]
        assert Manifest.load(tmp_path).files == {}

    def test_transport_error_is_retried(self, tmp_path: Path) -> None:
        f = FakeFetcher({"202506": [FetchError("reset"), ok(gz(row()))]})
        summary, _ = run(tmp_path, f, ["2025-06"])
        assert summary.downloaded == ("2025-06",)

    def test_delay_between_requests_not_before_first(self, tmp_path: Path) -> None:
        f = FakeFetcher({"202506": ok(gz(row())), "202507": ok(gz(row()))})
        _, sleeps = run(tmp_path, f, ["2025-06", "2025-07"])
        assert sleeps == [1.0]

    def test_current_month_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="complete"):
            run(tmp_path, FakeFetcher({}), ["2026-12"])


class TestDiskCheck:
    def test_aborts_below_minimum_before_any_download(self, tmp_path: Path) -> None:
        f = FakeFetcher({"202506": ok(gz(row()))})
        with pytest.raises(DiskSpaceError, match="GiB"):
            run(tmp_path, f, ["2025-06"], free_bytes=lambda _p: 5 * GIB)
        assert f.calls == []

    def test_probes_nearest_existing_parent_of_target(self, tmp_path: Path) -> None:
        seen: list[Path] = []
        check_free_space(tmp_path / "a" / "b", lambda p: seen.append(p) or 50 * GIB)
        assert seen == [tmp_path]


class TestRecheckSubset:
    def test_subset_recheck_rewrites_all_recorded_stations(
        self, tmp_path: Path
    ) -> None:
        old = gz(row(value="1"), row(station=2018, value="1"))
        new = gz(row(value="2"), row(station=2018, value="2"))
        run(
            tmp_path,
            FakeFetcher({"202506": ok(old)}),
            ["2025-06"],
            stations={2016, 2018},
        )
        run(tmp_path, FakeFetcher({"202506": ok(new)}), ["2025-06"], recheck=True)
        for s in (2016, 2018):
            stored = pl.read_parquet(station_year_path(tmp_path, s, 2025))
            assert stored["value_m3s"].to_list() == [2.0]
        entry = next(iter(Manifest.load(tmp_path).files.values()))
        assert entry.stations == [2016, 2018]
        assert set(entry.removed) == {"2016", "2018"}

    def test_recheck_adding_station_to_stored_month_keeps_others(
        self, tmp_path: Path
    ) -> None:
        f = FakeFetcher({"202506": ok(gz(row(), row(station=2018)))})
        run(tmp_path, f, ["2025-06"])
        run(tmp_path, f, ["2025-06"], stations={2018}, recheck=True)
        entry = next(iter(Manifest.load(tmp_path).files.values()))
        assert entry.stations == [2016, 2018]
        assert entry.rows == 2
        assert entry.total_rows == 2
        assert station_year_path(tmp_path, 2018, 2025).exists()
