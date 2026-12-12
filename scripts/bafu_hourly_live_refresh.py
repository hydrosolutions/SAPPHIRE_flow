#!/usr/bin/env python3
"""Daily refresh of the CURRENT month's open BAFU hourly discharge (Plan 805 B1).

The Plan 802 store (`scripts/backfill_bafu_hourly.py`) takes complete months
only. This operator script downloads the still-growing current month (and the
previous month while the current one is younger than 3 days) for the 40
forecast gauges into a SEPARATE folder, `~/bafu_hourly_live/`, in the same
parquet layout and start-stamp convention (`q_hourly/<gauge>/<year>.parquet`),
parsed by the Plan 802 code. It never touches `~/bafu_hourly`.

    python bafu_hourly_live_refresh.py --out-dir /bafu_hourly_live

Idempotent: a month's rows are replaced wholesale on every run; files are
written atomically. Writes `refresh.json` (newest hour per gauge) beside them.
Exit 1 if a month failed to download, else 0.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import polars as pl
import structlog

from sapphire_flow.logging import configure_cli_logging
from sapphire_flow.services.bafu_hourly import (
    FORECAST_GAUGES,
    CorruptFileError,
    FetchError,
    FetchResponse,
    Month,
    MonthDownloadError,
    _fetch_verified,
    station_year_path,
    store_month,
)

log = structlog.get_logger("bafu_hourly_live_refresh")

PREVIOUS_MONTH_WITHIN = timedelta(days=3)
PROTECTED_DIR_NAME = "bafu_hourly"  # the Plan 802 store: never written here


class HttpxFetcher:
    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    def get(self, url: str) -> FetchResponse:
        try:
            response = self._client.get(url)
        except httpx.TransportError as exc:
            raise FetchError(str(exc)) from exc
        return FetchResponse(status=response.status_code, content=response.content)


def months_to_fetch(now: datetime) -> list[Month]:
    now = now.astimezone(UTC)
    current = Month(year=now.year, month=now.month)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if now - start < PREVIOUS_MONTH_WITHIN:
        return [current.previous(), current]
    return [current]


def newest_hours(out_dir: Path, stations: frozenset[int]) -> dict[str, str]:
    """Newest end-stamped hour per gauge across the live files."""
    out: dict[str, str] = {}
    for station in sorted(stations):
        files = sorted(station_year_path(out_dir, station, 0).parent.glob("*.parquet"))
        if not files:
            continue
        stamps = [
            m
            for f in files
            if (
                m := pl.read_parquet(f, columns=["raw_timestamp_utc"])[
                    "raw_timestamp_utc"
                ].max()
            )
            is not None
        ]
        if not stamps:
            continue
        newest = max(stamps)
        stamp = datetime.fromisoformat(str(newest).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        out[str(station)] = (stamp + timedelta(hours=1)).isoformat()
    return out


def refresh(
    *,
    out_dir: Path,
    stations: frozenset[int],
    fetcher: object,
    clock: object,
    sleep: object = time.sleep,
) -> int:
    if out_dir.name == PROTECTED_DIR_NAME:
        raise ValueError(f"refusing to write into the Plan 802 store: {out_dir}")
    now: datetime = clock()  # type: ignore[operator]
    failed = 0
    for month in months_to_fetch(now):
        try:
            result = _fetch_verified(month, stations, fetcher, sleep, 2.0)  # type: ignore[arg-type]
        except (MonthDownloadError, CorruptFileError) as exc:
            log.error("bafu_live.month_failed", month=month.label(), error=str(exc))
            failed += 1
            continue
        if result is None:
            log.warning("bafu_live.month_not_published", month=month.label())
            continue
        _content, parsed = result
        store_month(out_dir, month, parsed.frame, stations)
        log.info(
            "bafu_live.month_stored",
            month=month.label(),
            rows=parsed.frame.height,
            stations=len(parsed.stations_with_q),
        )
    newest = newest_hours(out_dir, stations)
    summary = {"refreshed_at": now.astimezone(UTC).isoformat(), "newest_hour": newest}
    tmp = out_dir / "refresh.json.tmp"
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp.write_text(json.dumps(summary, indent=1))
    os.replace(tmp, out_dir / "refresh.json")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    configure_cli_logging()
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--out-dir", type=Path, default=Path.home() / "bafu_hourly_live")
    args = ap.parse_args(argv)
    with httpx.Client(timeout=120.0, follow_redirects=True) as client:
        return refresh(
            out_dir=args.out_dir,
            stations=frozenset(FORECAST_GAUGES),
            fetcher=HttpxFetcher(client),
            clock=lambda: datetime.now(UTC),
        )


if __name__ == "__main__":
    sys.exit(main())
