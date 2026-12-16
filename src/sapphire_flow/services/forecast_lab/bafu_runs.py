"""Plan 808 — archived BAFU discharge runs of one station by issue period and
by an as-of rule, read through the unchanged archive reader under
`BafuUnitPolicy.EXPLICIT_DISCHARGE`."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

import polars as pl
import structlog

from sapphire_flow.services.forecast_lab.bafu_archive import (
    BafuArchiveRun,
    BafuRunResult,
    BafuRunUnavailable,
    BafuUnitPolicy,
    find_latest_run_issued_at,
    list_run_issued_ats,
    read_bafu_run,
)

if TYPE_CHECKING:
    from pathlib import Path

    from sapphire_flow.types.datetime import UtcDatetime

log = structlog.get_logger(__name__)

MAX_RUN_PERIOD = timedelta(days=7)
MAX_RUNS = 60


class BafuRunQueryError(ValueError):
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class BafuRunGap:
    issued_at: UtcDatetime
    reason: str


@dataclass(frozen=True, kw_only=True, slots=True)
class BafuRunsInPeriod:
    runs: tuple[BafuArchiveRun, ...]
    unavailable: tuple[BafuRunGap, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class BafuRunAsOf:
    target_issued_at: UtcDatetime
    selected_issued_at: UtcDatetime | None
    result: BafuRunResult


def _read_discharge_run(
    base_path: Path, station_code: str, issued_at: UtcDatetime
) -> BafuRunResult:
    try:
        return read_bafu_run(
            base_path,
            station_code,
            issued_at=issued_at,
            unit_policy=BafuUnitPolicy.EXPLICIT_DISCHARGE,
        )
    except (ValueError, TypeError, KeyError, pl.exceptions.PolarsError) as exc:
        log.warning(
            "forecast_lab.bafu_run_parse_failed",
            station_code=station_code,
            issued_at=issued_at.isoformat(),
            error=type(exc).__name__,
        )
        return BafuRunUnavailable(reason="unparseable_archive_file")


def read_bafu_runs(
    base_path: Path,
    station_code: str,
    *,
    start: UtcDatetime,
    end: UtcDatetime,
) -> BafuRunsInPeriod:
    """Runs issued in the closed period `[start, end]`, ascending."""
    if start > end or end - start > MAX_RUN_PERIOD:
        raise BafuRunQueryError(
            "start must not follow end; the period is at most 7 days"
        )
    issued_ats = sorted(
        ts for ts in list_run_issued_ats(base_path, station_code) if start <= ts <= end
    )
    if len(issued_ats) > MAX_RUNS:
        raise BafuRunQueryError(
            f"{len(issued_ats)} runs in the period exceed {MAX_RUNS}; narrow the range"
        )
    results = [
        (ts, _read_discharge_run(base_path, station_code, ts)) for ts in issued_ats
    ]
    return BafuRunsInPeriod(
        runs=tuple(r for _, r in results if isinstance(r, BafuArchiveRun)),
        unavailable=tuple(
            BafuRunGap(issued_at=ts, reason=r.reason)
            for ts, r in results
            if isinstance(r, BafuRunUnavailable)
        ),
    )


def read_bafu_run_as_of(
    base_path: Path,
    station_code: str,
    *,
    target: UtcDatetime,
    max_offset: timedelta,
) -> BafuRunAsOf:
    """The newest run with `target - max_offset <= issued_at <= target`; never
    a later run, and never another run when the selected one is unreadable."""
    selected = find_latest_run_issued_at(
        base_path, station_code, now=target, lookback=max_offset
    )
    if selected is None:
        return BafuRunAsOf(
            target_issued_at=target,
            selected_issued_at=None,
            result=BafuRunUnavailable(reason="no_matching_run"),
        )
    return BafuRunAsOf(
        target_issued_at=target,
        selected_issued_at=selected,
        result=_read_discharge_run(base_path, station_code, selected),
    )
