"""Pure logic of the Plan 805 Track B shadow runner (no database, no model).

Builds on `m3_core` (binning, stitching, long-table rows). Everything here takes
frames and returns frames or a typed failure; `subdaily_shadow_run.py` does the
database, file and model I/O. Stamp conventions are those of `m3_core`: hourly
values end-stamped, aquacast 3-hourly steps start-stamped, daily values stamped
`D 00:00 UTC` for the fixed-CET day D, long-table `valid_time_utc` = step END.

Every input is cut at the issue time inside `assemble_gauge`, whatever the caller
fetched, so a run late by hours cannot see data the nominal issue could not.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING

import polars as pl

if TYPE_CHECKING:
    from collections.abc import Collection

sys.path.insert(0, str(Path(__file__).resolve().parent))
import m3_core as core  # noqa: E402

from sapphire_flow.services.scoreboard.align import hourly_truth  # noqa: E402

N_MEMBERS = 21
NOMINAL_HOURS = (0, 6, 12, 18)
# ICON cycles are stored about 6 h 32 min after nominal; runs start at +7 h.
MISSED_AFTER = timedelta(hours=12)
RUN_DELAY = timedelta(hours=7)
MAX_ICON_FILLED_DAYS = 3
# One CET day of discharge may lack one hour (the month-seam gap of Plan 802).
DAILY_TRUTH_MIN_HOURS = 23
MIN_READINGS_PER_HOUR = 5  # of 6, the Plan 802 / Plan 804 rule


class Reason(Enum):
    PAST_DISCHARGE = "past_discharge"
    PAST_WEATHER = "past_weather"
    FUTURE_WEATHER = "future_weather"
    STATICS = "statics"
    LATE_ICON_CYCLE = "late_icon_cycle"
    MISSED = "missed"
    MODEL_FAILURE = "model_failure"  # the checkpoint refused (not in the plan list)
    INTERNAL_ERROR = "internal_error"  # unanticipated bug, one gauge only


@dataclass(frozen=True, kw_only=True, slots=True)
class GaugeFailure:
    reason: Reason
    detail: str


@dataclass(frozen=True, kw_only=True, slots=True)
class RawGaugeData:
    """What was fetched for one gauge; may extend past the issue (it is cut)."""

    hourly_q: pl.DataFrame  # station_code, valid_time_utc (end), truth (m3/s)
    control_past: pl.DataFrame  # cycle_time, valid_time, precip, t2m (control)
    future: pl.DataFrame  # cycle_time, member_id, valid_time, precip, t2m
    reanalysis: pl.DataFrame  # day, precip, t2m


@dataclass(frozen=True, kw_only=True, slots=True)
class GaugeInputs:
    past3h: pl.DataFrame  # start, precip, t2m, q_m3s (+ station_code)
    past_daily: pl.DataFrame  # day, precip, t2m, q
    future3h: pl.DataFrame  # issue, member_id, start, precip, t2m
    future_daily: pl.DataFrame  # member_id, day, precip, t2m, issue
    icon_filled_days: int


# ---------------------------------------------------------------- issue time


def parse_issue(text: str) -> datetime:
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    if parsed.utcoffset() != timedelta(0):
        raise ValueError(f"not a UTC time: {text}")
    parsed = parsed.astimezone(UTC)
    if (
        parsed.hour not in NOMINAL_HOURS
        or parsed.minute
        or parsed.second
        or parsed.microsecond
    ):
        raise ValueError(f"not a nominal cycle (00/06/12/18Z): {text}")
    return parsed


def latest_nominal_cycle(now: datetime) -> datetime:
    now = now.astimezone(UTC)
    return now.replace(
        hour=now.hour - now.hour % core.CYCLE_H, minute=0, second=0, microsecond=0
    )


def is_missed(issue: datetime, now: datetime, after: timedelta = MISSED_AFTER) -> bool:
    """Older than `after` (plan: 12 h) at run start, from the nominal cycle time."""
    return now - issue > after


# ----------------------------------------------------------------- discharge

_HOURLY_SCHEMA = {
    "station_code": pl.String,
    "valid_time_utc": core.TS,
    "truth": pl.Float64,
}


def empty_hourly() -> pl.DataFrame:
    return pl.DataFrame(schema=_HOURLY_SCHEMA)


def load_plan802_hourly(hourly_dir: Path, code: str, years: list[int]) -> pl.DataFrame:
    """Plan 802 hourly files (start-stamped) as end-stamped `truth` rows.

    Missing year files give no rows: the gap then shows as a `past_discharge`
    failure, which is how a stale file is meant to surface.
    """
    frames = [
        pl.read_parquet(p, columns=["raw_timestamp_utc", "value_m3s"])
        for y in years
        if (p := hourly_dir / "q_hourly" / code / f"{y}.parquet").exists()
    ]
    if not frames:
        return empty_hourly()
    return (
        pl.concat(frames)
        .filter(pl.col("value_m3s").is_not_null() & pl.col("value_m3s").is_finite())
        .select(
            pl.lit(code).alias("station_code"),
            (
                pl.col("raw_timestamp_utc").str.to_datetime(
                    time_zone="UTC", time_unit="us"
                )
                + pl.duration(hours=1)
            ).alias("valid_time_utc"),
            pl.col("value_m3s").alias("truth"),
        )
        .unique(subset=["valid_time_utc"], keep="last")
        .sort("valid_time_utc")
    )


def hourly_from_readings(readings: pl.DataFrame) -> pl.DataFrame:
    """10-minute readings to end-stamped hourly means; hours with fewer than 5 of 6
    readings are absent (Plan 802 / 804 rule, `scoreboard.align.hourly_truth`)."""
    if readings.is_empty():
        return empty_hourly()
    return hourly_truth(
        readings.unique(subset=["station_code", "timestamp"], keep="last"),
        min_readings=MIN_READINGS_PER_HOUR,
    )


def merge_layers(layers: list[pl.DataFrame], issue: datetime) -> pl.DataFrame:
    """Hourly series in order of precedence (first wins per hour), cut at issue.

    No filling: an hour no layer has stays absent.
    """
    cut = [
        x.filter(pl.col("valid_time_utc") <= issue).cast(_HOURLY_SCHEMA) for x in layers
    ]
    merged = cut[0]
    for layer in cut[1:]:
        extra = layer.join(
            merged.select("station_code", "valid_time_utc"),
            on=["station_code", "valid_time_utc"],
            how="anti",
        )
        merged = pl.concat([merged, extra])
    return merged.sort("valid_time_utc")


def merge_hourly(
    plan802: pl.DataFrame, readings_hourly: pl.DataFrame, issue: datetime
) -> pl.DataFrame:
    return merge_layers([plan802, readings_hourly], issue)


def latest_due_issue(now: datetime) -> datetime:
    """Newest nominal cycle that is at least `RUN_DELAY` old (the scheduled run)."""
    return latest_nominal_cycle(now - RUN_DELAY)


# ------------------------------------------------------------------- weather


def icon_days(stitched: pl.DataFrame) -> pl.DataFrame:
    """CET-day sums/means of the stitched ICON series; complete days only."""
    if stitched.is_empty():
        return pl.DataFrame(
            schema={"day": core.TS, "precip": pl.Float64, "t2m": pl.Float64}
        )
    return core.bin_to_cet_days(
        stitched.select("valid_time", "precip", "t2m").with_columns(
            pl.col("valid_time").cast(core.TS)
        ),
        [],
    ).filter(pl.col("precip").is_not_null() & pl.col("t2m").is_not_null())


def fill_recent_days(
    reanalysis: pl.DataFrame,
    icon: pl.DataFrame,
    needed: list[datetime],
    *,
    max_filled: int = MAX_ICON_FILLED_DAYS,
) -> tuple[pl.DataFrame, int] | GaugeFailure:
    """Daily weather for `needed`; the newest days without reanalysis come from ICON.

    Only a trailing run of at most `max_filled` days may be filled; a gap anywhere
    else, a longer run, or an incomplete ICON day is a `past_weather` failure.
    """
    have = reanalysis.filter(
        pl.col("precip").is_not_null() & pl.col("t2m").is_not_null()
    ).select("day", "precip", "t2m")
    present = set(have["day"].to_list())
    missing = [d for d in needed if d not in present]
    if not missing:
        return have.filter(pl.col("day").is_in(needed)).sort("day"), 0
    if missing != needed[len(needed) - len(missing) :]:
        return GaugeFailure(
            reason=Reason.PAST_WEATHER,
            detail=f"daily reanalysis gap before the newest days: {missing[0].date()}",
        )
    if len(missing) > max_filled:
        return GaugeFailure(
            reason=Reason.PAST_WEATHER,
            detail=f"{len(missing)} newest days lack reanalysis (cap {max_filled})",
        )
    fill = icon.filter(pl.col("day").is_in(missing)).select("day", "precip", "t2m")
    if fill.height != len(missing):
        return GaugeFailure(
            reason=Reason.PAST_WEATHER,
            detail="ICON stitched series incomplete for the newest days",
        )
    both = pl.concat(
        [have.filter(pl.col("day").is_in(needed)), fill.cast(have.schema)]
    ).sort("day")
    return both, len(missing)


# ------------------------------------------------------------------ assembly


def _fail(reason: Reason, detail: str) -> GaugeFailure:
    return GaugeFailure(reason=reason, detail=detail)


def cut_at_issue(raw: RawGaugeData, issue: datetime) -> RawGaugeData:
    """Drop everything the nominal issue could not have known."""
    last_cycle = issue - timedelta(hours=core.CYCLE_H)
    day0 = issue.replace(hour=0, minute=0, second=0, microsecond=0)
    return RawGaugeData(
        hourly_q=raw.hourly_q.filter(pl.col("valid_time_utc") <= issue),
        control_past=raw.control_past.filter(
            (pl.col("cycle_time") <= last_cycle) & (pl.col("valid_time") <= issue)
        ),
        future=raw.future.filter(pl.col("cycle_time") == issue),
        reanalysis=raw.reanalysis.filter(pl.col("day") < day0),
    )


def assemble_gauge(
    code: str, raw: RawGaugeData, issue: datetime
) -> GaugeInputs | GaugeFailure:
    """All model inputs for one gauge at one nominal issue, or the first failure.

    Order of checks: discharge, past weather, issuing cycle, future weather.
    """
    raw = cut_at_issue(raw, issue)
    needed3 = core.bin_starts_before(issue)
    neededd = core.day_starts_before(issue)

    # discharge: strict 56 three-hour bins, 210 CET days with >= 23 of 24 hours
    q3 = core.bin_truth_to_3h(raw.hourly_q)
    missing_q3 = sorted(set(needed3) - set(q3["start"].to_list()))
    if missing_q3:
        return _fail(
            Reason.PAST_DISCHARGE,
            f"{len(missing_q3)} of {core.PAST_STEPS} three-hour bins incomplete, "
            f"newest {missing_q3[-1].isoformat()}",
        )
    qd = core.bin_to_cet_days(
        raw.hourly_q.select(
            pl.col("valid_time_utc").alias("valid_time"), pl.col("truth").alias("q")
        ),
        [],
        min_hours=DAILY_TRUTH_MIN_HOURS,
    )
    missing_qd = sorted(set(neededd) - set(qd["day"].to_list()))
    if missing_qd:
        return _fail(
            Reason.PAST_DISCHARGE,
            f"{len(missing_qd)} of {core.PAST_DAYS} days lack 23 hourly values, "
            f"first {missing_qd[0].date()}",
        )

    # past weather
    stitched = core.stitch_past_hourly(raw.control_past)
    w3 = core.bin_hourly_to_3h(
        stitched.with_columns(pl.lit(code).alias("station_code")), ["station_code"]
    ).filter(pl.col("start").is_in(needed3))
    if w3.drop_nulls(["precip", "t2m"]).height != core.PAST_STEPS:
        return _fail(
            Reason.PAST_WEATHER,
            "stitched ICON past leg incomplete in the 56 three-hour steps",
        )
    daily = fill_recent_days(raw.reanalysis, icon_days(stitched), neededd)
    if isinstance(daily, GaugeFailure):
        return daily
    wd, n_filled = daily

    # future weather: the issuing cycle with all members, no older cycle
    members = raw.future["member_id"].unique().to_list() if raw.future.height else []
    if len(members) < N_MEMBERS:
        return _fail(
            Reason.LATE_ICON_CYCLE,
            f"issuing cycle has {len(members)} of {N_MEMBERS} members",
        )
    fut3 = core.bin_hourly_to_3h(
        raw.future.filter(
            (pl.col("valid_time") > issue)
            & (pl.col("valid_time") <= issue + timedelta(hours=72))
        )
        .rename({"cycle_time": "issue"})
        .with_columns(pl.col("valid_time").cast(core.TS)),
        ["issue", "member_id"],
    ).drop_nulls()
    futd = _future_daily(raw.future, stitched, issue)
    ok3 = (
        fut3.group_by("member_id")
        .agg(pl.len().alias("n"))
        .filter(pl.col("n") == core.FUTURE_STEPS)["member_id"]
    )
    okd = (
        futd.group_by("member_id")
        .agg(pl.len().alias("n"))
        .filter(pl.col("n") == core.FUTURE_DAYS)["member_id"]
    )
    complete = set(ok3.to_list()) & set(okd.to_list())
    if len(complete) < N_MEMBERS:
        return _fail(
            Reason.FUTURE_WEATHER,
            f"{len(complete)} of {N_MEMBERS} members have all 24 steps and 4 days",
        )

    past3 = (
        w3.join(q3, on=["station_code", "start"], how="inner")
        .sort("start")
        .select("station_code", "start", "precip", "t2m", "q_m3s")
    )
    past_daily = wd.join(
        qd.filter(pl.col("day").is_in(neededd)), on="day", how="inner"
    ).sort("day")
    return GaugeInputs(
        past3h=past3,
        past_daily=past_daily,
        future3h=fut3.filter(pl.col("member_id").is_in(sorted(complete))),
        future_daily=futd.filter(pl.col("member_id").is_in(sorted(complete))),
        icon_filled_days=n_filled,
    )


def _future_daily(
    future: pl.DataFrame, stitched: pl.DataFrame, issue: datetime
) -> pl.DataFrame:
    """CET days D..D+3 per member: stitched hours of day D up to the issue plus the
    member's issuing-cycle hours (same construction as `m3_extract_inputs`)."""
    day0 = issue.replace(hour=0, minute=0, second=0, microsecond=0)
    fut = future.filter(pl.col("valid_time") > issue).select(
        "member_id", "valid_time", "precip", "t2m"
    )
    members = fut.select("member_id").unique()
    prefix = stitched.filter(
        (pl.col("valid_time") >= day0) & (pl.col("valid_time") <= issue)
    ).select("valid_time", "precip", "t2m")
    both = pl.concat([fut, prefix.join(members, how="cross")], how="diagonal_relaxed")
    days = core.bin_to_cet_days(
        both.with_columns(pl.col("valid_time").cast(core.TS)), ["member_id"]
    )
    return days.filter(
        pl.col("day") < day0 + timedelta(days=core.FUTURE_DAYS)
    ).with_columns(pl.lit(issue).cast(core.TS).alias("issue"))


# --------------------------------------------------------------- output tables

FORECAST_COLUMNS = [
    "source",
    "model",
    "station_code",
    "issue_time_utc",
    "valid_time_utc",
    "lead_hours",
    "q25",
    "q50",
    "q75",
    "q_min",
    "q_max",
    "icon_filled_days",
]


def empty_forecasts() -> pl.DataFrame:
    """Typed empty table, so a rerun with no forecasts still replaces old rows."""
    return pl.DataFrame(
        schema={
            "source": pl.String,
            "model": pl.String,
            "station_code": pl.String,
            "issue_time_utc": core.TS,
            "valid_time_utc": core.TS,
            "lead_hours": pl.Float64,
            "q25": pl.Float64,
            "q50": pl.Float64,
            "q75": pl.Float64,
            "q_min": pl.Float64,
            "q_max": pl.Float64,
            "icon_filled_days": pl.Int64,
        }
    )


INFRASTRUCTURE_REASONS = frozenset({Reason.INTERNAL_ERROR, Reason.MODEL_FAILURE})


def is_infrastructure_failure(
    gauges: list[str], n_forecast: int, failures: dict[str, GaugeFailure]
) -> bool:
    """Nothing forecast and at least one gauge failed for a reason that is a fault
    of the run (raised exception, model refusal), not of the data. About 13 % of
    gauges fail for data reasons in a normal run, so a refused batch or an
    unloadable checkpoint marks only the ready gauges; a run where every failure is
    a data reason (an input outage) is not an infrastructure failure."""
    return (
        n_forecast == 0
        and bool(gauges)
        and any(f.reason in INFRASTRUCTURE_REASONS for f in failures.values())
    )


FAILURE_SCHEMA = {
    "issue_time_utc": core.TS,
    "station_code": pl.String,
    "reason": pl.String,
    "detail": pl.String,
    "run_at_utc": core.TS,
}
HEARTBEAT_SCHEMA = {
    "issue_time_utc": core.TS,
    "run_started_utc": core.TS,
    "run_finished_utc": core.TS,
    "status": pl.String,
    "n_forecast_gauges": pl.Int64,
    "n_failed_gauges": pl.Int64,
    "checkpoint_sha256": pl.String,
    "run_mode": pl.String,  # "live" (scheduled/first run) or "replay"; missing = live
}
RUN_LIVE = "live"
RUN_REPLAY = "replay"


def failure_rows(
    issue: datetime, failures: dict[str, GaugeFailure], run_at: datetime
) -> pl.DataFrame:
    return pl.DataFrame(
        [
            {
                "issue_time_utc": issue,
                "station_code": code,
                "reason": f.reason.value,
                "detail": f.detail,
                "run_at_utc": run_at,
            }
            for code, f in sorted(failures.items())
        ],
        schema=FAILURE_SCHEMA,
    )


def append_for_issue(path: Path, new: pl.DataFrame, issue: datetime) -> None:
    """Append `new` to the parquet table at `path`, replacing earlier rows of the
    same issue (a rerun is idempotent). Written atomically. A column the old file
    lacks (an older schema) is added to the old rows as null."""
    if path.exists():
        old = pl.read_parquet(path).filter(pl.col("issue_time_utc") != issue)
        old = old.with_columns(
            pl.lit(None, dtype=dtype).alias(name)
            for name, dtype in new.schema.items()
            if name not in old.columns
        )
        new = pl.concat([old, new.select(old.columns).cast(old.schema)])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    new.sort("issue_time_utc").write_parquet(tmp)
    tmp.replace(path)


def issue_has_rows(out: Path, issue: datetime) -> bool:
    """True if the run directory already holds a heartbeat row or forecast rows for
    `issue`."""
    for name in ("heartbeat.parquet", "forecasts.parquet"):
        path = out / name
        if (
            path.exists()
            and (
                pl.read_parquet(path, columns=["issue_time_utc"])["issue_time_utc"]
                == issue
            ).any()
        ):
            return True
    return False


def merge_replay(
    out: Path,
    issue: datetime,
    forecasts: pl.DataFrame,
    failures: dict[str, GaugeFailure],
    ran: Collection[str],
) -> tuple[pl.DataFrame, dict[str, GaugeFailure], pl.DataFrame]:
    """A replay never reduces what the issue already has, per gauge.

    Forecasts: a gauge forecast again is replaced; any other gauge keeps its old
    rows. Failures: the old failure rows of gauges the replay did not run (`ran`)
    are kept as they were (returned as the third item); a gauge that kept its old
    forecast gets no failure row; only a gauge the replay ran and that still
    fails gets the replay's failure row, replacing its old one."""
    schema = empty_forecasts().schema
    path = out / "forecasts.parquet"
    old = (
        pl.read_parquet(path).filter(pl.col("issue_time_utc") == issue)
        if path.exists()
        else empty_forecasts()
    )
    again = set(forecasts["station_code"].to_list())
    kept = old.filter(~pl.col("station_code").is_in(again))
    merged = pl.concat(
        [
            kept.select(FORECAST_COLUMNS).cast(schema),
            forecasts.select(FORECAST_COLUMNS).cast(schema),
        ]
    )
    kept_gauges = set(kept["station_code"].to_list())
    fpath = out / "failures.parquet"
    old_failures = (
        pl.read_parquet(fpath).filter(pl.col("issue_time_utc") == issue)
        if fpath.exists()
        else pl.DataFrame(schema=FAILURE_SCHEMA)
    )
    kept_failures = old_failures.filter(~pl.col("station_code").is_in(list(ran))).cast(
        FAILURE_SCHEMA
    )
    new_failures = {c: f for c, f in failures.items() if c not in kept_gauges}
    return merged, new_failures, kept_failures
