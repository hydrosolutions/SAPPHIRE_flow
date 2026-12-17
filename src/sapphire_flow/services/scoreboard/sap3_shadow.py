"""SAP3 (Track A) shadow issues on the scoreboard (Plan 805 A9).

Reads the `SHADOW_ISSUE` records (A5b: subject = model id, cycle_time = nominal
issue, detail keyed by station code), turns the shadow model's stored SAP3
forecasts into the shadow long table (END stamps plus `icon_filled_days`) and
merges them with Track B under the D7 rule: one source per gauge and issue,
Track B for issues before the switch, SAP3 from the switch on."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, cast

import polars as pl

from sapphire_flow.services.scoreboard.extract import (
    DEGRADED_COLUMN,
    GAP_COLUMNS,
    ICON_COLUMN,
    shadow_forecasts_to_long,
)
from sapphire_flow.services.scoreboard.schema import TS, parse_forecast_table
from sapphire_flow.types.enums import PipelineCheckType

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from datetime import datetime

    from sapphire_flow.types.pipeline import PipelineHealthRecord

# A5b review finding (2026-12-16, expected, confirmed in A5c on the first manual
# issue): SAP3 stores the 3 h rows START-stamped (first valid_time == issued_at);
# Track B and the shadow view are END-stamped. If A5c finds the store END-stamped,
# run with `--sap3-valid-shift-hours 0`; a wrong shift is refused by the END
# assertion in `shadow_forecasts_to_long`.
SAP3_VALID_TIME_SHIFT = timedelta(hours=3)
# `pipeline_health` has no time-window read: fetch this many, filter on cycle_time.
SHADOW_ISSUE_FETCH_LIMIT = 50_000
SHADOW_SOURCE = "shadow"
SHADOW_CYCLE = timedelta(hours=6)
OK_REASON = "ok"
# The latest record says `ok` but no current forecast was found for the gauge-issue.
NOT_STORED_REASON = "not_stored"

FAILURE_COLUMNS: dict[str, pl.DataType | type[pl.DataType]] = {
    "issue_time_utc": TS,
    "station_code": pl.String,
    "reason": pl.String,
    "detail": pl.String,
    "run_at_utc": TS,
}
_ENTRY_COLUMNS: dict[str, pl.DataType | type[pl.DataType]] = {
    **FAILURE_COLUMNS,
    ICON_COLUMN: pl.Int64,
    **dict.fromkeys(GAP_COLUMNS, pl.Int64),
    DEGRADED_COLUMN: pl.Boolean,
}
_KEYS = ["station_code", "issue_time_utc"]


def select_shadow_issues(
    records: Iterable[PipelineHealthRecord],
    *,
    model_id: str,
    start: datetime,
    end: datetime,
) -> list[PipelineHealthRecord]:
    """This model's records with `start <= cycle_time < end`, newest
    `checked_at` first; ties keep the input (store) order, id DESC."""
    selected = [
        r
        for r in records
        if r.check_type is PipelineCheckType.SHADOW_ISSUE
        and r.subject == model_id
        and r.cycle_time is not None
        and start <= r.cycle_time < end
    ]
    return sorted(selected, key=lambda r: r.checked_at, reverse=True)


def latest_per_issue(
    records: Sequence[PipelineHealthRecord],
) -> list[PipelineHealthRecord]:
    """One record per `cycle_time` (a rerun leaves two): the newest by
    `checked_at`, ties to the earlier in `records`. Sorted by issue."""
    latest: dict[datetime, PipelineHealthRecord] = {}
    for r in sorted(records, key=lambda r: r.checked_at, reverse=True):
        if r.cycle_time is not None:
            latest.setdefault(r.cycle_time, r)
    return [latest[t] for t in sorted(latest)]


def _count(entry: dict[str, object], key: str) -> int | None:
    """An integer count of a SHADOW_ISSUE entry; None when absent (a record
    written before the key existed) or not an integer."""
    value = entry.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _flag(entry: dict[str, object], key: str) -> bool | None:
    """A boolean of a SHADOW_ISSUE entry; None when absent (a record written before
    the key existed) or not a boolean."""
    value = entry.get(key)
    return value if isinstance(value, bool) else None


def _entry(
    record: PipelineHealthRecord, code: object, raw: object
) -> tuple[object, ...]:
    if not isinstance(code, str) or not isinstance(raw, dict):
        raise ValueError(
            f"SHADOW_ISSUE detail of {record.subject} at {record.cycle_time} is not "
            "keyed by station code with one object per gauge"
        )
    entry = cast("dict[str, object]", raw)
    detail = entry.get("detail")
    return (
        record.cycle_time,
        code,
        str(entry.get("reason")),
        detail if isinstance(detail, str) else None,
        record.checked_at,
        _count(entry, ICON_COLUMN),
        *(_count(entry, key) for key in GAP_COLUMNS),
        _flag(entry, DEGRADED_COLUMN),
    )


def _detail(record: PipelineHealthRecord) -> dict[object, object]:
    return cast("dict[object, object]", record.detail)  # pyright: ignore[reportUnknownMemberType]


def issues_without_record(
    records: Iterable[PipelineHealthRecord], *, start: datetime, end: datetime
) -> list[datetime]:
    """Nominal 6 h issues (00/06/12/18Z) in [start, end) with no record in
    `records` (a missed or unrecorded run after the switch)."""
    seen = {r.cycle_time for r in records}
    t = start.replace(minute=0, second=0, microsecond=0)
    t -= timedelta(hours=t.hour % 6)
    if t < start:
        t += SHADOW_CYCLE
    missing: list[datetime] = []
    while t < end:
        if t not in seen:
            missing.append(t)
        t += SHADOW_CYCLE
    return missing


def issue_entries(records: Iterable[PipelineHealthRecord]) -> pl.DataFrame:
    """One row per gauge and record, in record order: issue, station, reason,
    detail category, run time (`checked_at`) and `icon_filled_days`."""
    rows = [
        _entry(record, code, raw)
        for record in records
        for code, raw in _detail(record).items()
    ]
    return pl.DataFrame(rows, schema=_ENTRY_COLUMNS, orient="row")


def icon_days(entries: pl.DataFrame) -> pl.DataFrame:
    """`icon_filled_days` per gauge-issue from the newest `ok` entry carrying it
    (`entries` newest first, as `select_shadow_issues` orders them)."""
    return (
        entries.filter(
            (pl.col("reason") == OK_REASON) & pl.col(ICON_COLUMN).is_not_null()
        )
        .unique(subset=_KEYS, keep="first", maintain_order=True)
        .select(*_KEYS, ICON_COLUMN)
    )


def gap_counts(entries: pl.DataFrame) -> pl.DataFrame:
    """The A10b discharge counts per gauge-issue from the newest `ok` entry
    (`entries` newest first); null for a record written before they existed."""
    return (
        entries.filter(pl.col("reason") == OK_REASON)
        .unique(subset=_KEYS, keep="first", maintain_order=True)
        .select(*_KEYS, *GAP_COLUMNS, DEGRADED_COLUMN)
    )


def sap3_shadow_forecasts(
    sap3_long: pl.DataFrame,
    icons: pl.DataFrame,
    *,
    gaps: pl.DataFrame | None = None,
    model: str,
    shift: timedelta,
) -> tuple[pl.DataFrame, int]:
    """Stored SAP3 rows (`sap3_forecasts_to_long`) as shadow rows: valid times
    moved by `shift` to the END convention, `icon_filled_days` joined, source
    `shadow` and one model label. The shadow view then refuses any step but 3 h
    (a daily table) and any first valid time but issue + 3 h. Gauge-issues with
    no `icon_filled_days` are left out; their count is returned. `gaps`
    (`gap_counts`) adds the A10b discharge counts, null when absent."""
    no_gaps = pl.DataFrame(
        schema={
            **{k: _ENTRY_COLUMNS[k] for k in _KEYS},
            **dict.fromkeys(GAP_COLUMNS, pl.Int64),
            DEGRADED_COLUMN: pl.Boolean,
        }
    )
    joined = (
        parse_forecast_table(
            sap3_long.with_columns(
                pl.col("valid_time_utc") + shift,
                pl.lit(SHADOW_SOURCE).alias("source"),
                pl.lit(model).alias("model"),
            )
        )
        .join(icons, on=_KEYS, how="left")
        .join(no_gaps if gaps is None else gaps, on=_KEYS, how="left")
    )
    unclassified = joined.filter(pl.col(ICON_COLUMN).is_null())
    table = shadow_forecasts_to_long(joined.filter(pl.col(ICON_COLUMN).is_not_null()))
    return table, unclassified.select(_KEYS).unique().height


def sap3_failures(
    latest: Iterable[PipelineHealthRecord], stored: pl.DataFrame
) -> pl.DataFrame:
    """A5b's definition: the expected gauges of each issue's latest record
    minus the gauge-issues with a stored forecast (`stored`, any long table).
    `reason` is the record's category (the Track B codes) when it has one, else
    its reason (`not_stored` for an `ok` without a forecast); `detail` keeps the
    record's own reason."""
    expected = issue_entries(latest)
    failed = expected.join(stored.select(_KEYS).unique(), on=_KEYS, how="anti")
    return failed.select(
        "issue_time_utc",
        "station_code",
        pl.when(pl.col("reason") == OK_REASON)
        .then(pl.lit(NOT_STORED_REASON))
        .otherwise(pl.coalesce("detail", "reason"))
        .alias("reason"),
        pl.col("reason").alias("detail"),
        "run_at_utc",
    )


def _assert_one_source(forecasts: pl.DataFrame, failures: pl.DataFrame) -> None:
    rows = forecasts.select(*_KEYS, "valid_time_utc")
    forecast_keys = forecasts.select(_KEYS).unique()
    failure_keys = failures.select(_KEYS)
    both = pl.concat([forecast_keys, failure_keys])
    if (
        rows.height != rows.unique().height
        or failure_keys.height != failure_keys.unique().height
        or both.height != both.unique().height
    ):
        raise ValueError(
            "shadow merge: a gauge-issue would be counted twice (duplicate "
            "forecast rows or failures, or both a forecast and a failure)"
        )


def merge_tracks(
    *,
    track_b: pl.DataFrame,
    track_b_failures: pl.DataFrame,
    sap3: pl.DataFrame,
    sap3_failures: pl.DataFrame,
    switch_at: datetime,
    model: str,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """D7: issues before `switch_at` from Track B, from `switch_at` on from SAP3,
    forecasts and failures alike, under one source and model label. Refuses a
    gauge-issue counted twice."""
    before = pl.col("issue_time_utc") < switch_at
    columns = list(sap3.columns)
    track_b = track_b.with_columns(
        pl.lit(None, dtype=pl.Int64).alias(c)
        for c in columns
        if c not in track_b.columns
    )
    forecasts = pl.concat(
        [
            track_b.filter(before).select(columns).cast(sap3.schema),
            sap3.filter(~before),
        ]
    ).with_columns(pl.lit(SHADOW_SOURCE).alias("source"), pl.lit(model).alias("model"))
    failures = pl.concat(
        [
            track_b_failures.filter(before)
            .select(list(FAILURE_COLUMNS))
            .cast(pl.Schema(FAILURE_COLUMNS)),
            sap3_failures.filter(~before).select(list(FAILURE_COLUMNS)),
        ]
    )
    _assert_one_source(forecasts, failures)
    return forecasts, failures


GAP_GROUPS = (
    "without_discharge_gaps",
    "with_discharge_gaps",
    "gaps_unknown",
    "degraded_input",
)


def without_degraded(sap3: pl.DataFrame) -> pl.DataFrame:
    """The SAP3 table without the gauge-issues labelled `degraded_input` (the newest
    3 h bin or CET day was absent, A10f tier 2): they stay out of the scoreboard
    headline and the Track A / Track B comparison and are counted separately by
    `discharge_gap_split`."""
    if DEGRADED_COLUMN not in sap3.columns:
        return sap3
    return sap3.filter(~pl.col(DEGRADED_COLUMN).fill_null(False))


def discharge_gap_split(sap3: pl.DataFrame) -> pl.DataFrame:
    """Gauge-issues of the SAP3 table (`sap3_shadow_forecasts`) per group:
    `without_discharge_gaps` (no NaN day or bin in the past discharge),
    `with_discharge_gaps`, `gaps_unknown` (a record without the counts) and
    `degraded_input` (the newest 3 h bin or CET day was absent, A10f tier 2; takes
    precedence over the others, whose counts then cover the older gaps only).
    `imported_hours_issues` counts the gauge-issues of the group with at least
    one imported hourly mean. Every group is present, with 0 when empty."""
    days, bins = pl.col("discharge_missing_days"), pl.col("discharge_missing_bins")
    imported = pl.col("discharge_imported_hours")
    degraded = (
        pl.col(DEGRADED_COLUMN).fill_null(False)
        if DEGRADED_COLUMN in sap3.columns
        else pl.lit(False)
    )
    grouped = (
        sap3.select(
            *_KEYS,
            *GAP_COLUMNS,
            degraded.alias(DEGRADED_COLUMN),
        )
        .unique(subset=_KEYS)
        .with_columns(
            pl.when(pl.col(DEGRADED_COLUMN))
            .then(pl.lit(GAP_GROUPS[3]))
            .when(days.is_null() | bins.is_null())
            .then(pl.lit(GAP_GROUPS[2]))
            .when(days + bins > 0)
            .then(pl.lit(GAP_GROUPS[1]))
            .otherwise(pl.lit(GAP_GROUPS[0]))
            .alias("group")
        )
        .group_by("group")
        .agg(
            pl.len().alias("gauge_issues"),
            (imported.fill_null(0) > 0).sum().alias("imported_hours_issues"),
        )
    )
    return (
        pl.DataFrame({"group": list(GAP_GROUPS)})
        .join(grouped, on="group", how="left")
        .with_columns(pl.col("gauge_issues", "imported_hours_issues").fill_null(0))
        .cast({"gauge_issues": pl.Int64, "imported_hours_issues": pl.Int64})
    )
