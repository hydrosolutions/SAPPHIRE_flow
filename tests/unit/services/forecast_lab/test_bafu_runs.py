"""Plan 808 — archived BAFU runs by period and by the as-of rule."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import polars as pl
import pytest

from sapphire_flow.services.forecast_lab.bafu_archive import (
    BafuArchiveRun,
    BafuRunUnavailable,
)
from sapphire_flow.services.forecast_lab.bafu_runs import (
    BafuRunQueryError,
    read_bafu_run_as_of,
    read_bafu_runs,
)
from sapphire_flow.types.datetime import ensure_utc
from tests.fakes.bafu_archive import write_raw_evidence
from tests.unit.services.forecast_lab.test_bafu_archive import (
    _rows_from_fixture,
    _write_run,
)

if TYPE_CHECKING:
    from pathlib import Path

    from sapphire_flow.types.datetime import UtcDatetime

_CODE = "2210"


def _utc(
    year: int, month: int, day: int, hour: int = 0, minute: int = 0
) -> UtcDatetime:
    return ensure_utc(datetime(year, month, day, hour, minute, tzinfo=UTC))


def write_valid_run(
    base: Path, issued_at: datetime, code: str = _CODE, unit: str | None = None
) -> None:
    rows = _rows_from_fixture(
        code, issued_at=issued_at, produced_at=issued_at + timedelta(hours=1)
    )
    if unit is not None:
        rows = [{**row, "unit": unit} for row in rows]
    _write_run(base, code, issued_at, rows)
    write_raw_evidence(base, code, issued_at, rows)


def _stamp_path(base: Path, issued_at: datetime, code: str = _CODE) -> Path:
    parsed = base / "parsed"
    parsed.mkdir(parents=True, exist_ok=True)
    return parsed / f"{code}_q_forecast_{issued_at.strftime('%Y%m%dT%H%M%SZ')}.parquet"


class TestReadBafuRuns:
    def test_closed_bounds_ascending_and_other_stations_ignored(
        self, tmp_path: Path
    ) -> None:
        times = [_utc(2026, 11, 23, h) for h in (21, 13, 17, 15)]
        for t in times:
            write_valid_run(tmp_path, t)
        write_valid_run(tmp_path, _utc(2026, 11, 23, 12))
        write_valid_run(tmp_path, _utc(2026, 11, 23, 15), code="22100")

        result = read_bafu_runs(
            tmp_path, _CODE, start=_utc(2026, 11, 23, 13), end=_utc(2026, 11, 23, 21)
        )

        assert [r.issued_at for r in result.runs] == sorted(times)
        assert result.unavailable == ()

    def test_empty_archive_is_empty(self, tmp_path: Path) -> None:
        result = read_bafu_runs(
            tmp_path, _CODE, start=_utc(2026, 11, 23), end=_utc(2026, 11, 24)
        )
        assert result.runs == () and result.unavailable == ()

    def test_seven_days_is_allowed(self, tmp_path: Path) -> None:
        start = _utc(2026, 11, 17)
        read_bafu_runs(tmp_path, _CODE, start=start, end=start + timedelta(days=7))

    @pytest.mark.parametrize(
        "end_offset", [timedelta(days=7, seconds=1), timedelta(seconds=-1)]
    )
    def test_period_limits(self, tmp_path: Path, end_offset: timedelta) -> None:
        start = _utc(2026, 11, 17)
        with pytest.raises(BafuRunQueryError, match="at most 7 days"):
            read_bafu_runs(tmp_path, _CODE, start=start, end=start + end_offset)

    def test_more_than_sixty_runs_is_refused_before_parsing(
        self, tmp_path: Path
    ) -> None:
        start = _utc(2026, 11, 20)
        for i in range(61):
            _stamp_path(tmp_path, start + timedelta(hours=i)).write_bytes(b"x")
        with pytest.raises(BafuRunQueryError, match="narrow the range"):
            read_bafu_runs(tmp_path, _CODE, start=start, end=start + timedelta(days=3))

    def test_unreadable_file_goes_to_unavailable(self, tmp_path: Path) -> None:
        good, bad = _utc(2026, 11, 23, 13), _utc(2026, 11, 23, 15)
        write_valid_run(tmp_path, good)
        _stamp_path(tmp_path, bad).write_bytes(b"corrupt")

        result = read_bafu_runs(tmp_path, _CODE, start=good, end=bad)

        assert [r.issued_at for r in result.runs] == [good]
        assert [(g.issued_at, g.reason) for g in result.unavailable] == [
            (bad, "unreadable_archive_file")
        ]

    def test_schema_broken_file_goes_to_unavailable(self, tmp_path: Path) -> None:
        issued = _utc(2026, 11, 23, 13)
        rows = _rows_from_fixture(
            _CODE, issued_at=issued, produced_at=issued + timedelta(hours=1)
        )
        write_raw_evidence(tmp_path, _CODE, issued, rows)
        _write_run(tmp_path, _CODE, issued, rows)
        path = _stamp_path(tmp_path, issued)
        pl.read_parquet(path).drop("trace_name").write_parquet(path)

        result = read_bafu_runs(tmp_path, _CODE, start=issued, end=issued)

        assert result.runs == ()
        assert [(g.issued_at, g.reason) for g in result.unavailable] == [
            (issued, "unparseable_archive_file")
        ]

    def test_unit_failure_goes_to_unavailable(self, tmp_path: Path) -> None:
        issued = _utc(2026, 11, 23, 13)
        write_valid_run(tmp_path, issued, unit="cm")

        result = read_bafu_runs(tmp_path, _CODE, start=issued, end=issued)

        assert result.runs == ()
        assert [g.reason for g in result.unavailable] == ["unverified_unit"]

    def test_missing_raw_evidence_goes_to_unavailable(self, tmp_path: Path) -> None:
        issued = _utc(2026, 11, 23, 13)
        rows = _rows_from_fixture(
            _CODE, issued_at=issued, produced_at=issued + timedelta(hours=1)
        )
        _write_run(tmp_path, _CODE, issued, rows)

        result = read_bafu_runs(tmp_path, _CODE, start=issued, end=issued)

        assert [g.reason for g in result.unavailable] == ["unverified_raw_source"]


class TestReadBafuRunAsOf:
    def test_exact_hit(self, tmp_path: Path) -> None:
        target = _utc(2026, 11, 23, 15)
        write_valid_run(tmp_path, target)

        result = read_bafu_run_as_of(
            tmp_path, _CODE, target=target, max_offset=timedelta(hours=6)
        )

        assert result.selected_issued_at == target
        assert isinstance(result.result, BafuArchiveRun)

    def test_newest_at_or_before_wins_and_later_run_is_never_chosen(
        self, tmp_path: Path
    ) -> None:
        for t in (_utc(2026, 11, 23, 10), _utc(2026, 11, 23, 13)):
            write_valid_run(tmp_path, t)
        write_valid_run(tmp_path, _utc(2026, 11, 23, 15, 30))

        result = read_bafu_run_as_of(
            tmp_path,
            _CODE,
            target=_utc(2026, 11, 23, 15),
            max_offset=timedelta(hours=6),
        )

        assert result.selected_issued_at == _utc(2026, 11, 23, 13)

    def test_tolerance_exceeded_is_no_matching_run(self, tmp_path: Path) -> None:
        write_valid_run(tmp_path, _utc(2026, 11, 23, 8, 59))
        write_valid_run(tmp_path, _utc(2026, 11, 23, 15, 1))

        result = read_bafu_run_as_of(
            tmp_path,
            _CODE,
            target=_utc(2026, 11, 23, 15),
            max_offset=timedelta(hours=6),
        )

        assert result.selected_issued_at is None
        assert result.result == BafuRunUnavailable(reason="no_matching_run")

    def test_unreadable_selected_run_never_falls_back(self, tmp_path: Path) -> None:
        older, newest = _utc(2026, 11, 23, 10), _utc(2026, 11, 23, 13)
        write_valid_run(tmp_path, older)
        _stamp_path(tmp_path, newest).write_bytes(b"corrupt")

        result = read_bafu_run_as_of(
            tmp_path,
            _CODE,
            target=_utc(2026, 11, 23, 15),
            max_offset=timedelta(hours=6),
        )

        assert result.selected_issued_at == newest
        assert isinstance(result.result, BafuRunUnavailable)
        assert result.result.reason == "unreadable_archive_file"


def _ocourt_archive(base: Path) -> None:
    # Every 3 h until 2026-11-22 06:00, a 20 h gap, then every 3 h again.
    first = [_utc(2026, 11, 20) + timedelta(hours=3 * i) for i in range(19)]
    second = [_utc(2026, 11, 23, 2) + timedelta(hours=3 * i) for i in range(12)]
    assert first[-1] == _utc(2026, 11, 22, 6) and second[-1] == _utc(2026, 11, 24, 11)
    for t in first + second:
        write_valid_run(base, t)


class TestOcourtShapedEvent:
    @pytest.mark.parametrize(
        ("hours_before", "selected", "offset_hours"),
        [
            (24, _utc(2026, 11, 23, 11), -1),
            (48, _utc(2026, 11, 22, 6), -6),
            (72, _utc(2026, 11, 21, 12), 0),
            (38, None, None),
        ],
    )
    def test_documented_runs_and_offsets(
        self,
        tmp_path: Path,
        hours_before: int,
        selected: UtcDatetime | None,
        offset_hours: int | None,
    ) -> None:
        _ocourt_archive(tmp_path)
        target = ensure_utc(_utc(2026, 11, 24, 12) - timedelta(hours=hours_before))

        result = read_bafu_run_as_of(
            tmp_path, _CODE, target=target, max_offset=timedelta(hours=6)
        )

        assert result.selected_issued_at == selected
        if selected is None:
            assert result.result == BafuRunUnavailable(reason="no_matching_run")
        else:
            assert isinstance(result.result, BafuArchiveRun)
            assert result.selected_issued_at is not None
            assert result.selected_issued_at - target == timedelta(
                hours=offset_hours or 0
            )

    def test_period_lists_every_run_across_the_gap(self, tmp_path: Path) -> None:
        _ocourt_archive(tmp_path)
        result = read_bafu_runs(
            tmp_path, _CODE, start=_utc(2026, 11, 22), end=_utc(2026, 11, 23, 8)
        )
        assert [r.issued_at for r in result.runs] == [
            _utc(2026, 11, 22, 0),
            _utc(2026, 11, 22, 3),
            _utc(2026, 11, 22, 6),
            _utc(2026, 11, 23, 2),
            _utc(2026, 11, 23, 5),
            _utc(2026, 11, 23, 8),
        ]
