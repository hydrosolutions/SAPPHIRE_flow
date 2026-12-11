#!/usr/bin/env python3
"""Plan 800 M3 stage 1: build the model input bundle from the SAP3 database.

Read-only. Runs in the SAP3 worker image (needs DATABASE_URL), writes parquet
under --out and nothing else; stage 2 (`m3_run_model.py`) is pure files.

    python m3_extract_inputs.py --out OUT --truth truth_hourly.parquet \
        --gauges 2009,2034 --first-issue 2026-10-01T00:00Z \
        --last-issue 2026-10-01T12:00Z

Past leg: freshest earlier ICON cycle (control member) at each hour, lead 1 to 12 h,
never filled. Future leg: issuing cycle, all members. 3 h precipitation is the sum
and T2m the mean of three hourly values (bin starting t holds t+1h..t+3h). Daily
branch: past from MeteoSwiss daily reanalysis (RhiresD preferred, else RprelimD;
TabsD) and BAFU hourly discharge, future days from the same hourly ICON series.
`--counts-only` fetches the control member only and writes just the drop log.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import sqlalchemy as sa
import structlog

sys.path.insert(0, str(Path(__file__).resolve().parent))
import m3_core as core  # noqa: E402

log = structlog.get_logger("m3_extract_inputs")

GAUGES = [
    "2009",
    "2011",
    "2016",
    "2018",
    "2020",
    "2024",
    "2029",
    "2030",
    "2034",
    "2044",
    "2056",
    "2063",
    "2085",
    "2091",
    "2099",
    "2104",
    "2106",
    "2135",
    "2143",
    "2152",
    "2155",
    "2167",
    "2170",
    "2174",
    "2176",
    "2181",
    "2205",
    "2210",
    "2215",
    "2243",
    "2265",
    "2288",
    "2289",
    "2346",
    "2368",
    "2457",
    "2473",
    "2494",
    "2602",
    "2634",
]
NWP_SOURCE = "icon_ch2_eps"
HOUR = timedelta(hours=1)
FUTURE_REACH_H = 96  # day D+3 ends up to 95 h after a 00 UTC issue
# BAFU hourly truth lacks the hour ending 00:00 on the 1st of Apr-Jul 2026 (all
# gauges). A day mean over 23 hours is accepted for the DAILY past discharge only.
DAILY_TRUTH_MIN_HOURS = 23
PARAMS = {"precipitation": "precip", "temperature": "t2m"}


def parse_utc(text: str) -> datetime:
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    if parsed.utcoffset() != timedelta(0):
        raise ValueError(f"not a UTC time: {text}")
    return parsed.astimezone(UTC)


def issue_range(first: datetime, last: datetime) -> list[datetime]:
    n = int((last - first) / timedelta(hours=core.CYCLE_H))
    return [first + timedelta(hours=core.CYCLE_H * k) for k in range(n + 1)]


def _pivot(rows: list[Any], keys: list[str]) -> pl.DataFrame:
    """Long rows ``(*keys, parameter, value)`` to wide ``precip``/``t2m`` columns."""
    if not rows:
        return pl.DataFrame(
            schema={
                **{k: pl.Datetime("us", "UTC") for k in keys if k != "member_id"},
                **({"member_id": pl.Int64} if "member_id" in keys else {}),
                "precip": pl.Float64,
                "t2m": pl.Float64,
            }
        )
    frame = pl.DataFrame(
        [tuple(r) for r in rows],
        schema=[*keys, "parameter", "value"],
        orient="row",
    ).with_columns(pl.col("parameter").replace(PARAMS))
    wide = frame.pivot(
        on="parameter", index=keys, values="value", aggregate_function="first"
    )
    for col in ("precip", "t2m"):
        if col not in wide.columns:
            wide = wide.with_columns(pl.lit(None, dtype=pl.Float64).alias(col))
    # De-accumulation leaves rounding noise down to about -3e-4 mm: clip at zero.
    return wide.with_columns(
        pl.col("precip").clip(lower_bound=0.0),
        *(pl.col(k).cast(pl.Datetime("us", "UTC")) for k in keys if k != "member_id"),
    )


def fetch_control_past(
    conn: sa.Connection, station_id: Any, c0: datetime, c1: datetime
) -> pl.DataFrame:
    rows = conn.execute(
        sa.text(
            """SELECT cycle_time, valid_time, parameter, value FROM weather_forecasts
            WHERE station_id = :s AND nwp_source = :src
              AND spatial_type = 'basin_average'
              AND member_id = 0 AND parameter IN ('precipitation', 'temperature')
              AND cycle_time >= :c0 AND cycle_time <= :c1
              AND valid_time > cycle_time
              AND valid_time <= cycle_time + make_interval(hours => :lead)"""
        ),
        {
            "s": station_id,
            "src": NWP_SOURCE,
            "c0": c0,
            "c1": c1,
            "lead": core.MAX_STITCH_LEAD_H,
        },
    ).fetchall()
    return _pivot(rows, ["cycle_time", "valid_time"])


def fetch_future(
    conn: sa.Connection,
    station_id: Any,
    c0: datetime,
    c1: datetime,
    *,
    all_members: bool,
) -> pl.DataFrame:
    member_sql = "" if all_members else "AND member_id = 0"
    rows = conn.execute(
        sa.text(
            f"""SELECT cycle_time, member_id, valid_time, parameter, value
            FROM weather_forecasts
            WHERE station_id = :s AND nwp_source = :src
              AND spatial_type = 'basin_average'
              AND parameter IN ('precipitation', 'temperature') {member_sql}
              AND cycle_time >= :c0 AND cycle_time <= :c1
              AND valid_time <= cycle_time + make_interval(hours => :reach)"""  # noqa: S608
        ),
        {
            "s": station_id,
            "src": NWP_SOURCE,
            "c0": c0,
            "c1": c1,
            "reach": FUTURE_REACH_H,
        },
    ).fetchall()
    return _pivot(rows, ["cycle_time", "member_id", "valid_time"])


def fetch_daily_reanalysis(
    conn: sa.Connection, station_id: Any, d0: datetime, d1: datetime
) -> pl.DataFrame:
    """Daily ``day``, ``precip`` (mm/day), ``t2m`` (degC); RhiresD over RprelimD,
    newest stored version of each value."""
    rows = conn.execute(
        sa.text(
            """SELECT source, parameter, valid_time, value, created_at
            FROM historical_forcing
            WHERE station_id = :s AND spatial_type = 'basin_average'
              AND source IN ('meteoswiss_rhiresd', 'meteoswiss_rprelimd',
                             'meteoswiss_tabsd')
              AND valid_time >= :d0 AND valid_time <= :d1"""
        ),
        {"s": station_id, "d0": d0, "d1": d1},
    ).fetchall()
    if not rows:
        return pl.DataFrame(
            schema={
                "day": pl.Datetime("us", "UTC"),
                "precip": pl.Float64,
                "t2m": pl.Float64,
            }
        )
    frame = (
        pl.DataFrame(
            [tuple(r) for r in rows],
            schema=["source", "parameter", "day", "value", "created_at"],
            orient="row",
        )
        .sort("created_at")
        .group_by("source", "parameter", "day", maintain_order=True)
        .last()
        .with_columns(pl.col("day").cast(pl.Datetime("us", "UTC")))
    )
    precip = (
        frame.filter(pl.col("parameter") == "precipitation")
        .with_columns(
            pl.when(pl.col("source") == "meteoswiss_rhiresd")
            .then(0)
            .otherwise(1)
            .alias("_p")
        )
        .sort("day", "_p")
        .group_by("day", maintain_order=True)
        .first()
        .select("day", pl.col("value").alias("precip"))
    )
    temp = frame.filter(pl.col("parameter") == "temperature").select(
        "day", pl.col("value").alias("t2m")
    )
    return precip.join(temp, on="day", how="full", coalesce=True).sort("day")


def build_future_3h(future: pl.DataFrame) -> pl.DataFrame:
    """Per (cycle, member) 3-hourly bins over leads 1..72 (complete bins only)."""
    hourly = future.filter(
        (pl.col("valid_time") > pl.col("cycle_time"))
        & (pl.col("valid_time") <= pl.col("cycle_time") + pl.duration(hours=72))
    ).rename({"cycle_time": "issue"})
    return core.bin_hourly_to_3h(hourly, ["issue", "member_id"]).drop_nulls()


def build_future_daily(
    future: pl.DataFrame, stitched: pl.DataFrame, issues: list[datetime]
) -> pl.DataFrame:
    """Per (issue, member) CET days D..D+3: stitched past hours of day D plus the
    member's hourly forecast from the issuing cycle."""
    parts: list[pl.DataFrame] = []
    by_issue = future.partition_by("cycle_time", as_dict=True)
    for issue in issues:
        member_hours = by_issue.get((issue,))
        if member_hours is None:
            continue
        day0 = issue.replace(hour=0, minute=0, second=0, microsecond=0)
        fut = member_hours.filter(pl.col("valid_time") > issue).select(
            "member_id", "valid_time", "precip", "t2m"
        )
        members = fut.select("member_id").unique()
        prefix = stitched.filter(
            (pl.col("valid_time") >= day0) & (pl.col("valid_time") <= issue)
        ).select("valid_time", "precip", "t2m")
        both = pl.concat(
            [fut, prefix.join(members, how="cross")], how="diagonal_relaxed"
        )
        days = core.bin_to_cet_days(
            both.with_columns(pl.col("valid_time").cast(core.TS)), ["member_id"]
        )
        parts.append(
            days.filter(
                pl.col("day") < day0 + timedelta(days=core.FUTURE_DAYS)
            ).with_columns(pl.lit(issue).cast(core.TS).alias("issue"))
        )
    if not parts:
        return pl.DataFrame(
            schema={
                "member_id": pl.Int64,
                "day": core.TS,
                "precip": pl.Float64,
                "t2m": pl.Float64,
                "issue": core.TS,
            }
        )
    return pl.concat(parts)


def coverage_for(
    issue: datetime,
    *,
    archive_start: datetime | None,
    have_issuing: set[datetime],
    past3_weather: set[datetime],
    past3_truth: set[datetime],
    daily_weather: set[datetime],
    daily_truth: set[datetime],
    fut3_ok: set[datetime],
    futd_ok: set[datetime],
) -> core.IssueCoverage:
    needed3 = core.bin_starts_before(issue)
    neededd = core.day_starts_before(issue)
    return core.IssueCoverage(
        lookback_in_archive=archive_start is not None and needed3[0] >= archive_start,
        issuing_cycle=issue in have_issuing,
        past_weather=core.covers(past3_weather, needed3),
        past_truth=core.covers(past3_truth, needed3),
        daily_past_weather=core.covers(daily_weather, neededd),
        daily_past_truth=core.covers(daily_truth, neededd),
        future=issue in fut3_ok,
        daily_future=issue in futd_ok,
    )


def _set(frame: pl.DataFrame, col: str) -> set[datetime]:
    return set(frame[col].to_list())


def _present(frame: pl.DataFrame, time_col: str, *cols: str) -> set[datetime]:
    """Stamps where every named column is non-null."""
    return _set(frame.drop_nulls(list(cols)), time_col)


def process_gauge(
    conn: sa.Connection,
    code: str,
    station: dict[str, Any],
    truth: pl.DataFrame,
    issues: list[datetime],
    out: Path,
    *,
    counts_only: bool,
) -> pl.DataFrame:
    first, last = issues[0], issues[-1]
    c0 = first - timedelta(days=9)
    sid = station["id"]
    control = fetch_control_past(conn, sid, c0, last)
    stitched = core.stitch_past_hourly(control)
    archive_start = conn.execute(
        sa.text(
            "SELECT min(cycle_time) FROM weather_forecasts WHERE station_id = :s "
            "AND nwp_source = :src AND spatial_type = 'basin_average'"
        ),
        {"s": sid, "src": NWP_SOURCE},
    ).scalar_one()

    tcode = truth.filter(pl.col("station_code") == code)
    q3 = core.bin_truth_to_3h(tcode).filter(pl.col("start") >= c0)
    w3 = core.bin_hourly_to_3h(
        stitched.with_columns(pl.lit(code).alias("station_code")), ["station_code"]
    )
    past3 = w3.join(q3, on=["station_code", "start"], how="full", coalesce=True).sort(
        "start"
    )
    qd = core.bin_to_cet_days(
        tcode.select(
            pl.col("valid_time_utc").alias("valid_time"), pl.col("truth").alias("q")
        ).filter(pl.col("valid_time") >= c0 - timedelta(days=core.PAST_DAYS + 2)),
        [],
        min_hours=DAILY_TRUTH_MIN_HOURS,
    )
    reanalysis = fetch_daily_reanalysis(
        conn,
        sid,
        first - timedelta(days=core.PAST_DAYS + 2),
        last,
    )
    pastd = reanalysis.join(qd, on="day", how="full", coalesce=True).sort("day")

    future = fetch_future(conn, sid, first, last, all_members=not counts_only)
    fut3 = build_future_3h(future)
    futd = build_future_daily(future, stitched, issues)
    ok3 = (
        fut3.group_by("issue", "member_id")
        .agg(pl.len().alias("n"))
        .filter(pl.col("n") == core.FUTURE_STEPS)
    )
    okd = (
        futd.group_by("issue", "member_id")
        .agg(pl.len().alias("n"))
        .filter(pl.col("n") == core.FUTURE_DAYS)
    )
    members_ok = ok3.join(okd, on=["issue", "member_id"], how="inner").select(
        "issue", "member_id"
    )
    n_members = members_ok.group_by("issue").agg(pl.len().alias("n_members_ok"))
    control_ok = members_ok.filter(pl.col("member_id") == 0)

    have_issuing = set(control_with_cycle(future))
    rows = []
    for issue in issues:
        cov = coverage_for(
            issue,
            archive_start=archive_start,
            have_issuing=have_issuing,
            past3_weather=_present(past3, "start", "precip", "t2m"),
            past3_truth=_present(past3, "start", "q_m3s"),
            daily_weather=_present(pastd, "day", "precip", "t2m"),
            daily_truth=_present(pastd, "day", "q"),
            fut3_ok=_set(control_ok, "issue"),
            futd_ok=_set(control_ok, "issue"),
        )
        rows.append((code, issue, core.drop_reason(cov).value))
    issues_df = (
        pl.DataFrame(rows, schema=["station_code", "issue", "reason"], orient="row")
        .with_columns(pl.col("issue").cast(core.TS))
        .join(n_members, on="issue", how="left")
        .with_columns(pl.col("n_members_ok").fill_null(0))
    )
    if counts_only:
        return issues_df

    keep = issues_df.filter(pl.col("reason") == core.DropReason.OK.value)[
        "issue"
    ].to_list()
    gdir = out / "gauges" / code
    gdir.mkdir(parents=True, exist_ok=True)
    keep_set = set(keep)
    needed3 = {s for i in keep for s in core.bin_starts_before(i)}
    neededd = {d for i in keep for d in core.day_starts_before(i)}
    past3.filter(pl.col("start").is_in(sorted(needed3))).write_parquet(
        gdir / "past3h.parquet"
    )
    pastd.filter(pl.col("day").is_in(sorted(neededd))).write_parquet(
        gdir / "past_daily.parquet"
    )
    fkeep = members_ok.filter(pl.col("issue").is_in(sorted(keep_set)))
    fut3.join(fkeep, on=["issue", "member_id"]).write_parquet(gdir / "future3h.parquet")
    futd.join(fkeep, on=["issue", "member_id"]).write_parquet(
        gdir / "future_daily.parquet"
    )
    issues_df.write_parquet(gdir / "issues.parquet")
    diag_rows = []
    for issue in keep:
        seam = core.seam_diagnostics(control, issue)
        lead0 = future.filter(
            (pl.col("cycle_time") == issue)
            & (pl.col("member_id") == 0)
            & (pl.col("valid_time") == issue)
        )["t2m"]
        at_issue = stitched.filter(pl.col("valid_time") == issue)["t2m"]
        diag_rows.append(
            {
                "station_code": code,
                "issue": issue,
                **seam,
                "t2m_lead0_diff_c": (
                    float(at_issue[0] - lead0[0])
                    if lead0.len() and at_issue.len()
                    else None
                ),
            }
        )
    pl.DataFrame(diag_rows).write_parquet(gdir / "stitch_diag.parquet")
    return issues_df


def control_with_cycle(future: pl.DataFrame) -> list[datetime]:
    return (
        future.filter(pl.col("member_id") == 0)["cycle_time"].unique().to_list()
        if future.height
        else []
    )


def load_station(conn: sa.Connection, code: str) -> dict[str, Any]:
    row = conn.execute(
        sa.text(
            """SELECT s.id, b.area_km2, b.attributes FROM stations s
            JOIN basins b ON b.id = s.basin_id
            WHERE s.code = :c AND b.network = 'bafu'"""
        ),
        {"c": code},
    ).one()
    return {"id": row[0], "area_km2": float(row[1]), "attributes": row[2] or {}}


def statics_row(code: str, station: dict[str, Any]) -> dict[str, Any]:
    from sapphire_flow.services.caravan_statics import (
        available_declared_static_keys,
        project_declared_static_attributes,
    )

    attrs = station["attributes"]
    names = list(core.STATIC_FEATURES)
    present = available_declared_static_keys(attrs, names, station_code=code)
    projected = project_declared_static_attributes(attrs, names, station_code=code)
    missing = [n for n in names if n not in present]
    if missing:
        raise SystemExit(f"gauge {code}: statics missing {missing}")
    static_area = float(projected["area"])
    return {
        "station_code": code,
        "area_bafu_km2": station["area_km2"],
        "area_static_km2": static_area,
        "area_ratio": station["area_km2"] / static_area,
        **{n: float(projected[n]) for n in names},
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--truth", type=Path, required=True)
    ap.add_argument("--gauges", default=",".join(GAUGES))
    ap.add_argument("--first-issue", default="2026-07-03T06:00Z")
    ap.add_argument("--last-issue", default="2026-11-30T18:00Z")
    ap.add_argument("--counts-only", action="store_true")
    args = ap.parse_args()

    codes = args.gauges.split(",")
    issues = issue_range(parse_utc(args.first_issue), parse_utc(args.last_issue))
    args.out.mkdir(parents=True, exist_ok=True)
    truth = pl.read_parquet(args.truth).filter(pl.col("station_code").is_in(codes))
    engine = sa.create_engine(os.environ["DATABASE_URL"])
    drops: list[pl.DataFrame] = []
    statics: list[dict[str, Any]] = []
    with engine.connect() as conn:
        conn.execute(sa.text("SET TRANSACTION READ ONLY"))
        for code in codes:
            station = load_station(conn, code)
            statics.append(statics_row(code, station))
            drops.append(
                process_gauge(
                    conn,
                    code,
                    station,
                    truth,
                    issues,
                    args.out,
                    counts_only=args.counts_only,
                )
            )
            d = drops[-1]
            log.info(
                "gauge_done",
                gauge=code,
                issues=d.height,
                kept=int((d["reason"] == "ok").sum()),
            )
    all_issues = pl.concat(drops)
    all_issues.write_parquet(args.out / "issues_all.parquet")
    pl.DataFrame(statics).write_parquet(args.out / "statics.parquet")
    summary = (
        all_issues.group_by("station_code", "reason")
        .agg(pl.len().alias("n"))
        .pivot(on="reason", index="station_code", values="n")
        .fill_null(0)
        .sort("station_code")
    )
    summary.write_csv(args.out / "drop_summary.csv")
    with pl.Config(tbl_rows=100, tbl_cols=20, tbl_width_chars=200):
        print(summary)


if __name__ == "__main__":
    main()
