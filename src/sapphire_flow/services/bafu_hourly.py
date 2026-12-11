"""BAFU open hourly discharge bulk files: parse, clean, store, download (Plan 802 T2).

Pure and injectable: no network client, clock or disk probe is created here. The
operator script `scripts/backfill_bafu_hourly.py` supplies them. Nothing is
written to the stores or the database.

Known limit: HTTP 429 is not retried (any non-200, non-5xx status aborts the month).
A re-stored month is always rewritten for every station already recorded for it,
so a subset run never leaves stale rows under a current hash.

Stamp convention: the bulk files stamp the interval START (Plan 802 T1). The
stored parquet keeps the raw stamp untouched; `bafu_event_levels` applies the
one-hour shift to the end-stamp convention when reading.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import shutil
import zlib
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final, Protocol

import polars as pl
import structlog

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

log = structlog.get_logger(__name__)

FORECAST_GAUGES: Final[tuple[int, ...]] = (
    2009, 2011, 2016, 2018, 2020, 2024, 2029, 2030, 2034, 2044, 2056, 2063, 2085,
    2091, 2099, 2104, 2106, 2135, 2143, 2152, 2155, 2167, 2170, 2174, 2176, 2181,
    2205, 2210, 2215, 2243, 2265, 2288, 2289, 2346, 2368, 2457, 2473, 2494, 2602,
    2634,
)  # fmt: skip

STAMP_CONVENTION: Final = "start"
PREFERRED_TS_NAME: Final = "StundeMittel"
VALID_UNITS: Final = frozenset({"m3/s", "m³/s"})
MIN_FREE_BYTES: Final = 20 * 1024**3
MAX_ATTEMPTS: Final = 3
MANIFEST_NAME: Final = "manifest.json"
URL_TEMPLATE: Final = (
    "https://data.bafu.admin.ch/download/water/observations/live/data/{year}/"
    "water_observations_{year}_data_1hour_mean_{year}{month:02d}.csv.gz"
)
OUTPUT_COLUMNS: Final = (
    "station_no",
    "raw_timestamp_utc",
    "value_m3s",
    "ts_name",
    "release_state",
    "qc_flag",
    "source_file",
)
_REQUIRED_COLUMNS: Final = frozenset(
    {
        "parameter_name",
        "ts_name",
        "unit_symbol",
        "station_no",
        "timestamp",
        "value",
        "release_state",
    }
)


class BafuHourlyError(Exception):
    """Base class for expected, reportable failures."""


class CorruptFileError(BafuHourlyError):
    """The downloaded file is not a readable gzip CSV with at least one row."""


class FetchError(BafuHourlyError):
    """Transport-level failure (connection, timeout)."""


class MonthDownloadError(BafuHourlyError):
    """A month could not be fetched and verified within the retry cap."""


class DiskSpaceError(BafuHourlyError):
    """Free space on the target path is below the minimum."""


@dataclass(frozen=True, kw_only=True, slots=True)
class FetchResponse:
    status: int
    content: bytes


class Fetcher(Protocol):
    def get(self, url: str) -> FetchResponse: ...


@dataclass(frozen=True, kw_only=True, slots=True, order=True)
class Month:
    year: int
    month: int

    def __post_init__(self) -> None:
        if not 1 <= self.month <= 12:
            raise ValueError(f"month {self.month} out of range")

    @classmethod
    def parse(cls, text: str) -> Month:
        year, _, month = text.partition("-")
        if len(year) != 4 or not (year + month).isdigit():
            raise ValueError(f"expected YYYY-MM, got {text!r}")
        return cls(year=int(year), month=int(month))

    def next(self) -> Month:
        if self.month == 12:
            return Month(year=self.year + 1, month=1)
        return Month(year=self.year, month=self.month + 1)

    def previous(self) -> Month:
        if self.month == 1:
            return Month(year=self.year - 1, month=12)
        return Month(year=self.year, month=self.month - 1)

    def label(self) -> str:
        return f"{self.year}-{self.month:02d}"

    @property
    def file_name(self) -> str:
        return URL_TEMPLATE.format(year=self.year, month=self.month).rsplit("/", 1)[-1]

    @property
    def url(self) -> str:
        return URL_TEMPLATE.format(year=self.year, month=self.month)


def latest_complete_month(now: datetime) -> Month:
    """The last month before the current UTC month."""
    now_utc = now.astimezone(UTC)
    return Month(year=now_utc.year, month=now_utc.month).previous()


def month_range(start: Month, end: Month) -> list[Month]:
    if end < start:
        raise ValueError(f"end {end.label()} precedes start {start.label()}")
    months: list[Month] = []
    current = start
    while current <= end:
        months.append(current)
        current = current.next()
    return months


# ---- parsing and cleaning ---------------------------------------------------


@dataclass(frozen=True, kw_only=True, slots=True)
class ParsedMonth:
    frame: pl.DataFrame
    total_rows: int
    stations_with_q: frozenset[int]
    removed: dict[int, dict[str, int]]


def _read_gzip_csv(content: bytes) -> pl.DataFrame:
    try:
        raw = gzip.decompress(content)
    except (OSError, EOFError, zlib.error) as exc:
        raise CorruptFileError(f"gzip unreadable: {exc}") from exc
    try:
        frame = pl.read_csv(io.BytesIO(raw), infer_schema=False)
    except (pl.exceptions.PolarsError, ValueError) as exc:
        raise CorruptFileError(f"csv unreadable: {exc}") from exc
    missing = _REQUIRED_COLUMNS - set(frame.columns)
    if missing:
        raise CorruptFileError(f"missing columns {sorted(missing)}")
    if frame.height == 0:
        raise CorruptFileError("file has no rows")
    return frame


def parse_month(
    content: bytes, stations: frozenset[int], *, source_file: str
) -> ParsedMonth:
    """Discharge rows of the wanted stations, one row per (station, stamp).

    Rule (Plan 802 T1): drop NaN/empty rows, then keep one row per (station,
    timestamp) preferring `StundeMittel`, then a present `release_state`. A negative
    value or an unexpected unit becomes missing with `qc_flag`. Removed rows are
    counted per station.
    """
    frame = _read_gzip_csv(content)
    q = (
        frame.filter(pl.col("parameter_name") == "Q")
        .with_columns(pl.col("station_no").cast(pl.Int64, strict=False))
        .filter(pl.col("station_no").is_in(list(stations)))
        .with_columns(pl.col("value").cast(pl.Float64, strict=False).alias("_v"))
    )
    stations_with_q = frozenset(q["station_no"].unique().to_list())
    valid = q.filter(pl.col("_v").is_not_null() & pl.col("_v").is_not_nan())
    nan_counts = _count_by_station(q, valid)
    deduped = (
        valid.with_columns(
            (pl.col("ts_name") != PREFERRED_TS_NAME).alias("_ts_rank"),
            pl.col("release_state").is_null().alias("_rs_null"),
        )
        .sort("station_no", "timestamp", "_ts_rank", "_rs_null", "release_state")
        .unique(subset=["station_no", "timestamp"], keep="first", maintain_order=True)
    )
    dup_counts = _count_by_station(valid, deduped)
    cleaned = deduped.with_columns(
        pl.when(~pl.col("unit_symbol").is_in(sorted(VALID_UNITS)))
        .then(pl.lit("unit"))
        .when(pl.col("_v") < 0)
        .then(pl.lit("negative"))
        .otherwise(pl.lit(None, dtype=pl.String))
        .alias("qc_flag")
    ).with_columns(
        pl.when(pl.col("qc_flag").is_null())
        .then(pl.col("_v"))
        .otherwise(pl.lit(None, dtype=pl.Float64))
        .alias("value_m3s"),
        pl.lit(source_file).alias("source_file"),
        pl.col("timestamp").alias("raw_timestamp_utc"),
    )
    flagged = cleaned.filter(pl.col("qc_flag").is_not_null())
    removed: dict[int, dict[str, int]] = {}
    for station in stations_with_q:
        removed[station] = {
            "nan": nan_counts.get(station, 0),
            "duplicate": dup_counts.get(station, 0),
            "negative": 0,
            "unit": 0,
        }
    for row in flagged.group_by("station_no", "qc_flag").len().iter_rows():
        removed[int(row[0])][str(row[1])] = int(row[2])
    out = cleaned.select(
        pl.col("station_no"),
        pl.col("raw_timestamp_utc"),
        pl.col("value_m3s"),
        pl.col("ts_name"),
        pl.col("release_state"),
        pl.col("qc_flag"),
        pl.col("source_file"),
    ).sort("station_no", "raw_timestamp_utc")
    return ParsedMonth(
        frame=out,
        total_rows=frame.height,
        stations_with_q=stations_with_q,
        removed=removed,
    )


def _count_by_station(before: pl.DataFrame, after: pl.DataFrame) -> dict[int, int]:
    b = dict(before.group_by("station_no").len().iter_rows())
    a = dict(after.group_by("station_no").len().iter_rows())
    return {int(s): int(n) - int(a.get(s, 0)) for s, n in b.items()}


# ---- storage ----------------------------------------------------------------


def station_year_path(out_dir: Path, station_no: int, year: int) -> Path:
    return out_dir / "q_hourly" / str(station_no) / f"{year}.parquet"


def _atomic_write_parquet(frame: pl.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".parquet.tmp")
    frame.write_parquet(tmp)
    os.replace(tmp, path)


def store_month(
    out_dir: Path, month: Month, parsed: pl.DataFrame, stations: frozenset[int]
) -> None:
    """Replace this month's rows in each station's year file (idempotent)."""
    file_name = month.file_name
    for station in sorted(stations):
        new = parsed.filter(pl.col("station_no") == station)
        path = station_year_path(out_dir, station, month.year)
        if new.is_empty() and not path.exists():
            continue
        parts = [new]
        if path.exists():
            old = pl.read_parquet(path).filter(pl.col("source_file") != file_name)
            parts.append(old.select(new.columns).cast(new.schema))
        merged = pl.concat(parts).sort("raw_timestamp_utc")
        _atomic_write_parquet(merged, path)


# ---- manifest ---------------------------------------------------------------


@dataclass(slots=True)
class ManifestEntry:
    file: str
    month: str
    status: str  # "complete" | "missing"
    fetched_at: str
    bytes: int = 0
    sha256: str = ""
    rows: int = 0
    total_rows: int = 0
    stations: list[int] = field(default_factory=list[int])
    stations_without_q: list[int] = field(default_factory=list[int])
    removed: dict[str, dict[str, int]] = field(
        default_factory=dict[str, dict[str, int]]
    )
    previous: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])


@dataclass(slots=True)
class Manifest:
    files: dict[str, ManifestEntry] = field(default_factory=dict[str, ManifestEntry])

    def save(self, out_dir: Path) -> None:
        payload = {
            "stamp_convention": STAMP_CONVENTION,
            "files": {k: asdict(v) for k, v in sorted(self.files.items())},
        }
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / MANIFEST_NAME
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=1))
        os.replace(tmp, path)

    @classmethod
    def load(cls, out_dir: Path) -> Manifest:
        path = out_dir / MANIFEST_NAME
        if not path.exists():
            return cls()
        data = json.loads(path.read_text())
        return cls(files={k: ManifestEntry(**v) for k, v in data["files"].items()})


# ---- disk and download ------------------------------------------------------


def check_free_space(
    path: Path, free_bytes: Callable[[Path], int], minimum: int = MIN_FREE_BYTES
) -> int:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    free = free_bytes(probe)
    if free < minimum:
        raise DiskSpaceError(
            f"{free / 1024**3:.1f} GiB free on {probe}, "
            f"need {minimum / 1024**3:.0f} GiB"
        )
    return free


def disk_free_bytes(path: Path) -> int:
    return shutil.disk_usage(path).free


@dataclass(frozen=True, kw_only=True, slots=True)
class DownloadSummary:
    downloaded: tuple[str, ...]
    skipped: tuple[str, ...]
    missing: tuple[str, ...]
    changed: tuple[str, ...]
    failed: tuple[str, ...]
    stations_never_seen: tuple[int, ...]


def _fetch_verified(
    month: Month,
    stations: frozenset[int],
    fetcher: Fetcher,
    sleep: Callable[[float], None],
    backoff_seconds: float,
) -> tuple[bytes, ParsedMonth] | None:
    """Fetch and verify; None means 404. Retries 5xx, transport, corrupt files."""
    last: str = ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        if attempt > 1:
            sleep(backoff_seconds * 2 ** (attempt - 2))
        try:
            response = fetcher.get(month.url)
            if response.status == 404:
                return None
            if response.status >= 500:
                last = f"HTTP {response.status}"
            elif response.status != 200:
                raise MonthDownloadError(f"{month.label()}: HTTP {response.status}")
            else:
                parsed = parse_month(
                    response.content, stations, source_file=month.file_name
                )
                return response.content, parsed
        except (FetchError, CorruptFileError) as exc:
            last = str(exc)
        log.warning(
            "bafu_hourly.retry", month=month.label(), attempt=attempt, reason=last
        )
    raise MonthDownloadError(f"{month.label()}: {last} after {MAX_ATTEMPTS} attempts")


def download_months(
    *,
    months: list[Month],
    stations: frozenset[int],
    out_dir: Path,
    fetcher: Fetcher,
    clock: Callable[[], datetime],
    sleep: Callable[[float], None],
    free_bytes: Callable[[Path], int] = disk_free_bytes,
    delay_seconds: float = 1.0,
    backoff_seconds: float = 2.0,
    recheck: bool = False,
) -> DownloadSummary:
    latest = latest_complete_month(clock())
    late = [m.label() for m in months if m > latest]
    if late:
        raise ValueError(f"only complete months are stored; not yet complete: {late}")
    free = check_free_space(out_dir, free_bytes)
    log.info(
        "bafu_hourly.start",
        months=len(months),
        stations=len(stations),
        free_gib=free // 1024**3,
    )

    manifest = Manifest.load(out_dir)
    downloaded: list[str] = []
    skipped: list[str] = []
    missing: list[str] = []
    changed: list[str] = []
    failed: list[str] = []
    requests_made = 0

    for month in months:
        name = month.file_name
        entry = manifest.files.get(name)
        if entry and not recheck and set(stations) <= set(entry.stations):
            skipped.append(month.label())
            continue
        if requests_made:
            sleep(delay_seconds)
        requests_made += 1
        recorded: frozenset[int] = (
            frozenset(entry.stations)
            if entry and entry.status == "complete"
            else frozenset[int]()
        )
        wanted: frozenset[int] = stations | recorded
        try:
            result = _fetch_verified(month, wanted, fetcher, sleep, backoff_seconds)
        except MonthDownloadError as exc:
            log.error("bafu_hourly.month_failed", month=month.label(), error=str(exc))
            failed.append(month.label())
            continue
        fetched_at = clock().astimezone(UTC).isoformat()
        if result is None:
            if entry and entry.status == "complete":
                log.warning("bafu_hourly.now_404_keeping", month=month.label())
                continue
            manifest.files[name] = ManifestEntry(
                file=name, month=month.label(), status="missing", fetched_at=fetched_at
            )
            manifest.save(out_dir)
            missing.append(month.label())
            log.warning("bafu_hourly.month_missing", month=month.label())
            continue
        content, parsed = result
        digest = hashlib.sha256(content).hexdigest()
        previous = list(entry.previous) if entry else []
        if entry and entry.status == "complete" and entry.sha256 == digest:
            if set(stations) <= set(entry.stations):
                skipped.append(month.label())
                continue
        elif entry and entry.status == "complete":
            previous.append(
                {
                    "sha256": entry.sha256,
                    "bytes": entry.bytes,
                    "rows": entry.rows,
                    "fetched_at": entry.fetched_at,
                }
            )
            changed.append(month.label())
            log.warning(
                "bafu_hourly.file_changed",
                month=month.label(),
                old=entry.sha256,
                new=digest,
            )
        store_month(out_dir, month, parsed.frame, wanted)
        manifest.files[name] = ManifestEntry(
            file=name,
            month=month.label(),
            status="complete",
            fetched_at=fetched_at,
            bytes=len(content),
            sha256=digest,
            rows=parsed.frame.height,
            total_rows=parsed.total_rows,
            stations=sorted(wanted),
            stations_without_q=sorted(wanted - parsed.stations_with_q),
            removed={str(s): c for s, c in sorted(parsed.removed.items())},
            previous=previous,
        )
        manifest.save(out_dir)
        downloaded.append(month.label())
        log.info(
            "bafu_hourly.month_stored", month=month.label(), rows=parsed.frame.height
        )

    return DownloadSummary(
        downloaded=tuple(downloaded),
        skipped=tuple(skipped),
        missing=tuple(missing),
        changed=tuple(changed),
        failed=tuple(failed),
        stations_never_seen=tuple(sorted(stations - _stations_with_data(manifest))),
    )


def _stations_with_data(manifest: Manifest) -> set[int]:
    covered: set[int] = set()
    for entry in manifest.files.values():
        if entry.status == "complete":
            covered |= set(entry.stations) - set(entry.stations_without_q)
    return covered
