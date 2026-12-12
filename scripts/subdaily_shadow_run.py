#!/usr/bin/env python3
"""Plan 805 Track B1: issue one shadow forecast of `cmal_global_subdaily_PT`.

For ONE nominal issue time (00/06/12/18Z) build the inputs live for the 40 BAFU
forecast gauges and run the checkpoint. Evaluation only, outside SAP3. Runs on
the mini in the aquacast worker image (needs DATABASE_URL, torch, aquacast):

    python subdaily_shadow_run.py --out /out --hourly-dir /bafu_hourly \
        --model-dir /model [--issue 2026-12-12T12:00Z] [--wait-icon-minutes 45]

Discharge precedence per hour: Plan 802 files, then the current-month live files
(`--live-dir`), then hourly means of the stored 10-minute readings; no gap filling.
`--auto` is the scheduled mode (see `scripts/launchd/`).
Reads: the database in ONE read-only transaction (`SET TRANSACTION READ ONLY`, a
session flag: the repo has no read-only role), the Plan 802 hourly files and the
checkpoint. Writes only under --out: `forecasts.parquet` (Plan 804 long table,
valid time = step END, plus `icon_filled_days`), `failures.parquet` (one row per
gauge without a forecast, with a reason code) and `heartbeat.parquet` (one row
per run). Anticipated problems are failure rows, never exceptions. A rerun of
the same issue replaces that issue's rows. An issue older than 12 h at start is
recorded `missed` and not run (`--allow-missed` replays old issues, for tests).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import polars as pl
import sqlalchemy as sa
import structlog

sys.path.insert(0, str(Path(__file__).resolve().parent))
import m3_core as core  # noqa: E402
import subdaily_shadow_core as sc  # noqa: E402
from m3_extract_inputs import (  # noqa: E402
    GAUGES,
    NWP_SOURCE,
    fetch_control_past,
    fetch_daily_reanalysis,
    fetch_future,
    load_station,
    statics_row,
)
from m3_run_model import MODEL  # noqa: E402

log = structlog.get_logger("subdaily_shadow_run")

TRUTH_QC = ("qc_passed", "qc_suspect", "qc_unchecked")
PAST_FETCH_DAYS = core.PAST_DAYS + 5
DEFAULT_HOME = Path.home() / "subdaily_shadow"


class ReadOnlyViolationError(Exception):
    pass


class _Connection(Protocol):
    def execute(self, statement: Any, parameters: Any = None) -> Any: ...


class ReadOnlySession:
    """Wraps a connection: opens with `SET TRANSACTION READ ONLY`, then lets only
    SELECT/WITH statements through. Every database access of the run goes here."""

    def __init__(self, conn: _Connection) -> None:
        self._conn = conn
        conn.execute(sa.text("SET TRANSACTION READ ONLY"))

    def execute(self, statement: Any, parameters: Any = None) -> Any:
        head = str(statement).lstrip().upper()
        if not head.startswith(("SELECT", "WITH")):
            raise ReadOnlyViolationError(f"only SELECT is allowed, got: {head[:40]}")
        return self._conn.execute(statement, parameters)


# ------------------------------------------------------------------- fetching


def fetch_readings(
    session: ReadOnlySession,
    station_id: Any,
    code: str,
    since: datetime,
    issue: datetime,
) -> pl.DataFrame:
    rows = session.execute(
        sa.text(
            """SELECT timestamp, value FROM observations
            WHERE station_id = :s AND parameter = 'discharge'
              AND source = 'measured' AND qc_status IN :qc
              AND value IS NOT NULL
              AND timestamp > :since AND timestamp <= :issue"""
        ).bindparams(sa.bindparam("qc", expanding=True)),
        {"s": station_id, "qc": list(TRUTH_QC), "since": since, "issue": issue},
    ).fetchall()
    return pl.DataFrame(
        [(code, r[0], float(r[1])) for r in rows],
        schema={
            "station_code": pl.String,
            "timestamp": core.TS,
            "value": pl.Float64,
        },
        orient="row",
    )


def fetch_raw(
    session: ReadOnlySession,
    station: dict[str, Any],
    code: str,
    issue: datetime,
    hourly_dir: Path,
    live_dir: Path | None = None,
) -> sc.RawGaugeData:
    sid = station["id"]
    first = issue - timedelta(days=PAST_FETCH_DAYS)
    p802 = sc.load_plan802_hourly(
        hourly_dir, code, sorted({first.year, issue.year, issue.year - 1})
    )
    years = sorted({first.year, issue.year, issue.year - 1})
    live = (
        sc.load_plan802_hourly(live_dir, code, years)
        if live_dir is not None
        else sc.empty_hourly()
    )
    newest = max(
        (f["valid_time_utc"].max() for f in (p802, live) if f.height), default=first
    )
    readings = fetch_readings(session, sid, code, newest - timedelta(days=1), issue)
    day0 = issue.replace(hour=0, minute=0, second=0, microsecond=0)
    return sc.RawGaugeData(
        hourly_q=sc.merge_layers(
            [p802, live, sc.hourly_from_readings(readings)], issue
        ),
        control_past=fetch_control_past(session, sid, issue - timedelta(days=9), issue),
        future=fetch_future(session, sid, issue, issue, all_members=True),
        reanalysis=fetch_daily_reanalysis(
            session, sid, day0 - timedelta(days=core.PAST_DAYS + 2), day0
        ),
    )


def issuing_cycle_members(
    session: ReadOnlySession, station_id: Any, issue: datetime
) -> int:
    return int(
        session.execute(
            sa.text(
                """SELECT count(DISTINCT member_id) FROM weather_forecasts
                WHERE station_id = :s AND nwp_source = :src
                  AND spatial_type = 'basin_average' AND cycle_time = :c"""
            ),
            {"s": station_id, "src": NWP_SOURCE, "c": issue},
        ).scalar_one()
    )


# ---------------------------------------------------------------------- model

Predict = Callable[
    [dict[str, dict[str, pl.DataFrame]], pl.DataFrame, datetime],
    tuple[list[pl.DataFrame], str | None],
]


def make_predictor(model_dir: Path, out: Path, device: str) -> tuple[Predict, str]:
    import forecast_interface as fi
    from m3_run_model import load_model, run_issue

    model, artifact, grid = load_model(model_dir, out, device)
    sha = hashlib.sha256((model_dir / "checkpoints/best.pt").read_bytes()).hexdigest()

    def predict(
        bundle: dict[str, dict[str, pl.DataFrame]],
        statics: pl.DataFrame,
        issue: datetime,
    ) -> tuple[list[pl.DataFrame], str | None]:
        return run_issue(fi, model, artifact, grid, issue, bundle, statics)

    return predict, sha


def to_bundle(
    ready: dict[str, sc.GaugeInputs], issue: datetime
) -> dict[str, dict[str, pl.DataFrame]]:
    issues = pl.DataFrame({"issue": [issue], "reason": ["ok"]}).with_columns(
        pl.col("issue").cast(core.TS)
    )
    return {
        code: {
            "issues": issues,
            "past3h": g.past3h,
            "past_daily": g.past_daily,
            "future3h": g.future3h,
            "future_daily": g.future_daily,
        }
        for code, g in ready.items()
    }


def forecast_gauges(
    ready: dict[str, sc.GaugeInputs],
    statics: pl.DataFrame,
    issue: datetime,
    predict: Predict,
) -> tuple[pl.DataFrame | None, dict[str, sc.GaugeFailure]]:
    """Batch call first; if the model refuses the batch, one call per gauge so one
    bad gauge cannot take the others down."""
    failures: dict[str, sc.GaugeFailure] = {}
    tables: list[pl.DataFrame] = []

    def attempt(codes: list[str]) -> str | None:
        try:
            got, error = predict(
                to_bundle({c: ready[c] for c in codes}, issue), statics, issue
            )
        except Exception as exc:  # noqa: BLE001 - torch/aquacast raise many types
            log.exception("shadow.predict_raised", gauges=len(codes))
            return f"{type(exc).__name__}: {str(exc)[:300]}"
        if error is None:
            tables.extend(got)
        return error

    error = attempt(list(ready))
    if error is not None and len(ready) > 1:
        error = None
        for code in ready:
            one = attempt([code])
            if one is not None:
                failures[code] = sc.GaugeFailure(
                    reason=sc.Reason.MODEL_FAILURE, detail=one
                )
    elif error is not None:
        failures = {
            c: sc.GaugeFailure(reason=sc.Reason.MODEL_FAILURE, detail=error)
            for c in ready
        }
    if not tables:
        return None, failures
    table = pl.concat(tables).filter(pl.col("model") == MODEL)
    got = set(table["station_code"].unique().to_list())
    for code in ready:
        if code not in got and code not in failures:
            failures[code] = sc.GaugeFailure(
                reason=sc.Reason.MODEL_FAILURE, detail="model returned no output"
            )
    filled = pl.DataFrame(
        {
            "station_code": list(ready),
            "icon_filled_days": [g.icon_filled_days for g in ready.values()],
        },
        schema={"station_code": pl.String, "icon_filled_days": pl.Int64},
    )
    return (
        table.with_columns(pl.lit("shadow").alias("source"))
        .join(filled, on="station_code", how="left")
        .select(sc.FORECAST_COLUMNS),
        failures,
    )


# ------------------------------------------------------------------------ run


@dataclass(frozen=True, kw_only=True, slots=True)
class RunConfig:
    out: Path
    hourly_dir: Path
    live_dir: Path | None
    auto: bool
    model_dir: Path
    gauges: list[str]
    issue: datetime | None
    wait_icon: timedelta
    allow_missed: bool
    missed_after: timedelta
    device: str


@dataclass(frozen=True, kw_only=True, slots=True)
class RunResult:
    issue: datetime
    status: str
    forecasts: pl.DataFrame | None
    failures: dict[str, sc.GaugeFailure]


def write_outputs(
    out: Path,
    issue: datetime,
    forecasts: pl.DataFrame | None,
    failures: dict[str, sc.GaugeFailure],
    started: datetime,
    finished: datetime,
    status: str,
    checkpoint_sha: str,
) -> None:
    """The only writes of the run; every path is under `out`."""
    if forecasts is not None and forecasts.height:
        sc.append_for_issue(out / "forecasts.parquet", forecasts, issue)
    sc.append_for_issue(
        out / "failures.parquet", sc.failure_rows(issue, failures, finished), issue
    )
    beat = pl.DataFrame(
        [
            {
                "issue_time_utc": issue,
                "run_started_utc": started,
                "run_finished_utc": finished,
                "status": status,
                "n_forecast_gauges": (
                    forecasts["station_code"].n_unique() if forecasts is not None else 0
                ),
                "n_failed_gauges": len(failures),
                "checkpoint_sha256": checkpoint_sha,
            }
        ],
        schema=sc.HEARTBEAT_SCHEMA,
    )
    sc.append_for_issue(out / "heartbeat.parquet", beat, issue)


def already_produced(out: Path, issue: datetime) -> bool:
    path = out / "heartbeat.parquet"
    return (
        path.exists()
        and (
            pl.read_parquet(path, columns=["issue_time_utc"])["issue_time_utc"] == issue
        ).any()
    )


def run(
    cfg: RunConfig,
    *,
    clock: Callable[[], datetime],
    connect: Callable[[], Any],
    make_predict: Callable[[], tuple[Predict, str]],
    sleep: Callable[[float], None] = time.sleep,
) -> RunResult:
    started = clock()
    cfg.out.mkdir(parents=True, exist_ok=True)
    issue = cfg.issue or (
        sc.latest_due_issue(started) if cfg.auto else sc.latest_nominal_cycle(started)
    )
    if cfg.auto and already_produced(cfg.out, issue):
        log.info("shadow.already_produced", issue=issue.isoformat())
        return RunResult(issue=issue, status="skipped", forecasts=None, failures={})
    codes = cfg.gauges

    def finish(
        status: str,
        forecasts: pl.DataFrame | None,
        failures: dict[str, sc.GaugeFailure],
        sha: str = "",
    ) -> RunResult:
        write_outputs(
            cfg.out, issue, forecasts, failures, started, clock(), status, sha
        )
        log.info(
            "shadow.issue_done",
            issue=issue.isoformat(),
            status=status,
            forecast_gauges=0
            if forecasts is None
            else forecasts["station_code"].n_unique(),
            failed_gauges=len(failures),
        )
        return RunResult(
            issue=issue, status=status, forecasts=forecasts, failures=failures
        )

    if sc.is_missed(issue, started, cfg.missed_after) and not cfg.allow_missed:
        failure = sc.GaugeFailure(
            reason=sc.Reason.MISSED, detail=f"cycle older than 6 h at {started}"
        )
        return finish("missed", None, dict.fromkeys(codes, failure))

    try:
        conn_cm = connect()
        conn = conn_cm.__enter__()
    except sa.exc.SQLAlchemyError as exc:
        failure = sc.GaugeFailure(
            reason=sc.Reason.INTERNAL_ERROR, detail=f"database: {str(exc)[:200]}"
        )
        return finish("database_unavailable", None, dict.fromkeys(codes, failure))
    try:
        session = ReadOnlySession(conn)
        ready, statics_rows, failures = gather(
            session, cfg, codes, issue, sleep=sleep, clock=clock
        )
    finally:
        conn_cm.__exit__(None, None, None)

    forecasts = None
    sha = ""
    if ready:
        statics = pl.DataFrame(statics_rows)
        try:
            predict, sha = make_predict()
        except Exception as exc:  # noqa: BLE001 - model load: torch/yaml/aquacast
            log.exception("shadow.model_load_failed")
            failure = sc.GaugeFailure(
                reason=sc.Reason.MODEL_FAILURE, detail=f"model load: {str(exc)[:300]}"
            )
            failures.update(dict.fromkeys(ready, failure))
        else:
            forecasts, model_failures = forecast_gauges(ready, statics, issue, predict)
            failures.update(model_failures)
    return finish("ok", forecasts, failures, sha)


def gather(
    session: ReadOnlySession,
    cfg: RunConfig,
    codes: list[str],
    issue: datetime,
    *,
    sleep: Callable[[float], None],
    clock: Callable[[], datetime],
) -> tuple[dict[str, sc.GaugeInputs], list[dict[str, Any]], dict[str, sc.GaugeFailure]]:
    ready: dict[str, sc.GaugeInputs] = {}
    statics_rows: list[dict[str, Any]] = []
    failures: dict[str, sc.GaugeFailure] = {}
    stations: dict[str, dict[str, Any]] = {}
    for code in codes:
        try:
            station = load_station(session, code)
            statics_rows.append(statics_row(code, station))
            stations[code] = station
        except (SystemExit, sa.exc.NoResultFound, KeyError, ValueError) as exc:
            failures[code] = sc.GaugeFailure(
                reason=sc.Reason.STATICS, detail=str(exc)[:200]
            )
    if stations and cfg.wait_icon > timedelta(0):
        wait_for_cycle(
            session, next(iter(stations.values()))["id"], issue, cfg, sleep, clock
        )
    for code, station in stations.items():
        try:
            raw = fetch_raw(session, station, code, issue, cfg.hourly_dir, cfg.live_dir)
            result = sc.assemble_gauge(code, raw, issue)
        except Exception as exc:  # noqa: BLE001 - one gauge must not stop the rest
            log.exception("shadow.gauge_failed", gauge=code)
            result = sc.GaugeFailure(
                reason=sc.Reason.INTERNAL_ERROR,
                detail=f"{type(exc).__name__}: {str(exc)[:200]}",
            )
        if isinstance(result, sc.GaugeFailure):
            failures[code] = result
        else:
            ready[code] = result
    statics_rows = [r for r in statics_rows if r["station_code"] in ready]
    return ready, statics_rows, failures


def wait_for_cycle(
    session: ReadOnlySession,
    station_id: Any,
    issue: datetime,
    cfg: RunConfig,
    sleep: Callable[[float], None],
    clock: Callable[[], datetime],
) -> None:
    deadline = clock() + cfg.wait_icon
    while (
        issuing_cycle_members(session, station_id, issue) < sc.N_MEMBERS
        and clock() < deadline
    ):
        log.info("shadow.waiting_for_icon_cycle", issue=issue.isoformat())
        sleep(60.0)


# ------------------------------------------------------------------------ CLI


def _parse_args(argv: list[str] | None) -> RunConfig:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--issue", default=None, help="nominal cycle, default: latest")
    ap.add_argument("--out", type=Path, default=DEFAULT_HOME)
    ap.add_argument("--hourly-dir", type=Path, default=Path.home() / "bafu_hourly")
    ap.add_argument(
        "--live-dir",
        type=Path,
        default=Path.home() / "bafu_hourly_live",
        help="current-month BAFU hourly files (scripts/bafu_hourly_live_refresh.py)",
    )
    ap.add_argument(
        "--auto",
        action="store_true",
        help="scheduled mode: act only on the newest cycle at least 7 h old, "
        "and only if no heartbeat for it exists yet (idempotent)",
    )
    ap.add_argument("--model-dir", type=Path, default=DEFAULT_HOME / "model")
    ap.add_argument("--gauges", default=",".join(GAUGES))
    ap.add_argument("--wait-icon-minutes", type=float, default=0.0)
    ap.add_argument("--allow-missed", action="store_true")
    ap.add_argument(
        "--missed-after-hours",
        type=float,
        default=sc.MISSED_AFTER.total_seconds() / 3600,
        help="an issue older than this at start is recorded missed (plan: 6)",
    )
    ap.add_argument("--device", default="cpu")
    a = ap.parse_args(argv)
    return RunConfig(
        out=a.out,
        hourly_dir=a.hourly_dir,
        live_dir=a.live_dir if a.live_dir.exists() else None,
        auto=a.auto,
        model_dir=a.model_dir,
        gauges=a.gauges.split(","),
        issue=sc.parse_issue(a.issue) if a.issue else None,
        wait_icon=timedelta(minutes=a.wait_icon_minutes),
        allow_missed=a.allow_missed,
        missed_after=timedelta(hours=a.missed_after_hours),
        device=a.device,
    )


def main(argv: list[str] | None = None) -> int:
    from sapphire_flow.logging import configure_cli_logging

    configure_cli_logging()
    try:
        cfg = _parse_args(argv)
    except ValueError as exc:
        log.error("shadow.bad_arguments", error=str(exc))
        return 2
    engine = sa.create_engine(os.environ["DATABASE_URL"])
    result = run(
        cfg,
        clock=lambda: datetime.now(UTC),
        connect=engine.connect,
        make_predict=lambda: make_predictor(cfg.model_dir, cfg.out, cfg.device),
    )
    with pl.Config(tbl_rows=60, tbl_width_chars=160):
        print(
            result.status,
            result.issue.isoformat(),
            "forecast gauges:",
            0
            if result.forecasts is None
            else result.forecasts["station_code"].n_unique(),
            "failed:",
            len(result.failures),
        )
        for code, f in sorted(result.failures.items()):
            print(f"  {code}: {f.reason.value}: {f.detail}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
