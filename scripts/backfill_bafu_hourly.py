#!/usr/bin/env python3
"""BAFU open hourly discharge history and per-gauge event levels (Plan 802).

Operator script; writes only under --out-dir (default /data/bafu_hourly), never
the database or the stores. Pure logic lives in
`sapphire_flow.services.bafu_hourly` and `bafu_event_levels`.

    uv run python scripts/backfill_bafu_hourly.py download --start 1974-01
    uv run python scripts/backfill_bafu_hourly.py levels --cutoff 2026-07-01

`download` skips months already in the manifest (use --recheck to re-fetch and
detect changed files; the old hash is kept). `levels` writes event_levels.parquet
(columns station_code, grid_hours, level_m3s, window_start, record_end, ...,
directly readable by `scoreboard score --levels`), event_levels_excluded.json and
optionally --truth-out (any path, may be outside --out-dir), an end-stamped
hourly table for `scoreboard extract levels`.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import structlog

from sapphire_flow.logging import configure_cli_logging
from sapphire_flow.services.bafu_event_levels import (
    compute_event_levels,
    load_hourly_truth,
)
from sapphire_flow.services.bafu_hourly import (
    FORECAST_GAUGES,
    BafuHourlyError,
    FetchError,
    FetchResponse,
    Month,
    download_months,
    latest_complete_month,
    month_range,
)

log = structlog.get_logger(__name__)

DEFAULT_OUT_DIR = Path("/data/bafu_hourly")
DEFAULT_CUTOFF = "2026-07-01"


class HttpxFetcher:
    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    def get(self, url: str) -> FetchResponse:
        try:
            response = self._client.get(url)
        except httpx.TransportError as exc:
            raise FetchError(str(exc)) from exc
        return FetchResponse(status=response.status_code, content=response.content)


def _utc_clock() -> datetime:
    return datetime.now(UTC)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    p.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    sub = p.add_subparsers(dest="command", required=True)
    d = sub.add_parser("download")
    d.add_argument("--start", required=True, type=Month.parse, metavar="YYYY-MM")
    d.add_argument("--end", type=Month.parse, default=None, metavar="YYYY-MM")
    d.add_argument("--station", type=int, action="append", default=[])
    d.add_argument("--recheck", action="store_true")
    d.add_argument("--delay", type=float, default=1.0)
    lv = sub.add_parser("levels")
    lv.add_argument("--cutoff", default=DEFAULT_CUTOFF)
    lv.add_argument("--station", type=int, action="append", default=[])
    lv.add_argument("--truth-out", type=Path, default=None)
    return p


def _run_download(args: argparse.Namespace) -> int:
    end: Month = args.end or latest_complete_month(_utc_clock())
    stations = frozenset(args.station or FORECAST_GAUGES)
    with httpx.Client(timeout=60.0, follow_redirects=True) as client:
        summary = download_months(
            months=month_range(args.start, end),
            stations=stations,
            out_dir=args.out_dir,
            fetcher=HttpxFetcher(client),
            clock=_utc_clock,
            sleep=time.sleep,
            delay_seconds=args.delay,
            recheck=args.recheck,
        )
    print(json.dumps(asdict(summary), indent=1))
    return 1 if summary.failed else 0


def parse_cutoff(text: str) -> datetime:
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    if parsed.utcoffset() != timedelta(0):
        raise ValueError(f"cutoff must be UTC or naive, got offset in {text!r}")
    return parsed.astimezone(UTC)


def _run_levels(args: argparse.Namespace) -> int:
    cutoff = parse_cutoff(args.cutoff)
    stations = sorted(set(args.station or FORECAST_GAUGES))
    hourly = load_hourly_truth(args.out_dir, stations)
    result = compute_event_levels(
        hourly, station_codes=[str(s) for s in stations], cutoff=cutoff
    )
    args.out_dir.mkdir(parents=True, exist_ok=True)
    result.table.write_parquet(args.out_dir / "event_levels.parquet")
    (args.out_dir / "event_levels_excluded.json").write_text(
        json.dumps([asdict(e) for e in result.excluded], indent=1)
    )
    if args.truth_out:
        hourly.write_parquet(args.truth_out)
    for e in result.excluded:
        log.warning("bafu_levels.excluded", **asdict(e))
    log.info(
        "bafu_levels.written",
        rows=result.table.height,
        excluded=len(result.excluded),
        cutoff=cutoff.isoformat(),
    )
    print(result.table.filter(result.table["grid_hours"] == 1))
    return 0


def main(argv: list[str] | None = None) -> int:
    configure_cli_logging()
    args = _build_parser().parse_args(argv)
    try:
        return _run_download(args) if args.command == "download" else _run_levels(args)
    except (BafuHourlyError, ValueError) as exc:
        log.error("bafu_hourly.aborted", error=str(exc))
        return 2


if __name__ == "__main__":
    sys.exit(main())
