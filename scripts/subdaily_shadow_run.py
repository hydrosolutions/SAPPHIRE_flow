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
the same issue is refused (exit 3, nothing written) unless `--replace` is given.
Any manual run is a replay (`run_mode = replay` in its heartbeat; only `--auto`
writes `live`); a replay of an issue with rows merges per gauge and never reduces
what the issue has (exit 3 and nothing written if it forecast nothing). A manual
run that cannot take the lock exits 4. An issue older than 12 h at start is
recorded `missed` and not run (`--allow-missed` runs old issues, for tests);
`missed` never overwrites rows.
"""

from __future__ import annotations

import argparse
import fcntl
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
EXIT_REFUSED = 3  # manual run refused, or a replay that would only reduce the rows
EXIT_LOCKED = 4  # manual run could not take the lock (--auto exits 0 on lock)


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
        return run_issue(
            fi, model, artifact, grid, issue, bundle, statics, require_all_members=True
        )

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


NO_OUTPUT_DETAIL = (
    "model returned no forecast for the gauge (empty result, or fewer member "
    "outputs than the 21 inputs)"
)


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
        failures.update(
            {
                c: sc.GaugeFailure(
                    reason=sc.Reason.MODEL_FAILURE, detail=NO_OUTPUT_DETAIL
                )
                for c in ready
                if c not in failures
            }
        )
        return None, failures
    table = pl.concat(tables).filter(pl.col("model") == MODEL)
    got = set(table["station_code"].unique().to_list())
    for code in ready:
        if code not in got and code not in failures:
            failures[code] = sc.GaugeFailure(
                reason=sc.Reason.MODEL_FAILURE, detail=NO_OUTPUT_DETAIL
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
    replace: bool = False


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
    run_mode: str = sc.RUN_LIVE,
    kept_failures: pl.DataFrame | None = None,
) -> None:
    """The only writes of the run; every path is under `out`."""
    sc.append_for_issue(
        out / "forecasts.parquet",
        sc.empty_forecasts() if forecasts is None else forecasts,
        issue,
    )
    failure_table = sc.failure_rows(issue, failures, finished)
    if kept_failures is not None:
        failure_table = pl.concat([failure_table, kept_failures])
    sc.append_for_issue(out / "failures.parquet", failure_table, issue)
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
                "n_failed_gauges": failure_table["station_code"].n_unique(),
                "checkpoint_sha256": checkpoint_sha,
                "run_mode": run_mode,
            }
        ],
        schema=sc.HEARTBEAT_SCHEMA,
    )
    sc.append_for_issue(out / "heartbeat.parquet", beat, issue)


def rerun_hint(issue: datetime) -> str:
    return (
        f"rerun by hand with: subdaily_shadow_run.py --issue "
        f"{issue:%Y-%m-%dT%H:%MZ} --replace --allow-missed (see the runbook)"
    )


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
    """One issue, under an exclusive lock on `<out>/.lock` (a second concurrent run
    returns `locked` and does nothing)."""
    cfg.out.mkdir(parents=True, exist_ok=True)
    with (cfg.out / ".lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log.warning("shadow.locked_by_another_run", auto=cfg.auto)
            return RunResult(
                issue=cfg.issue or sc.latest_nominal_cycle(clock()),
                status="locked",
                forecasts=None,
                failures={},
            )
        return _run_locked(
            cfg, clock=clock, connect=connect, make_predict=make_predict, sleep=sleep
        )


def _run_locked(
    cfg: RunConfig,
    *,
    clock: Callable[[], datetime],
    connect: Callable[[], Any],
    make_predict: Callable[[], tuple[Predict, str]],
    sleep: Callable[[float], None],
) -> RunResult:
    started = clock()
    issue = cfg.issue or (
        sc.latest_due_issue(started) if cfg.auto else sc.latest_nominal_cycle(started)
    )
    if cfg.auto and already_produced(cfg.out, issue):
        log.info("shadow.already_produced", issue=issue.isoformat())
        return RunResult(issue=issue, status="skipped", forecasts=None, failures={})
    codes = cfg.gauges
    existing = sc.issue_has_rows(cfg.out, issue)
    refused = RunResult(issue=issue, status="refused", forecasts=None, failures={})
    if existing and not cfg.replace and not cfg.auto:
        # `--auto` may heal forecast rows left without a heartbeat by a crash;
        # a manual run never touches an issue that already has rows
        log.error(
            "shadow.issue_has_rows_use_replace",
            issue=issue.isoformat(),
            fix=rerun_hint(issue),
        )
        return refused
    # only the scheduled `--auto` path writes live; any manual run is a replay
    run_mode = sc.RUN_LIVE if cfg.auto else sc.RUN_REPLAY

    def finish(
        status: str,
        forecasts: pl.DataFrame | None,
        failures: dict[str, sc.GaugeFailure],
        sha: str = "",
    ) -> RunResult:
        n_forecast = 0 if forecasts is None else forecasts["station_code"].n_unique()
        if sc.is_infrastructure_failure(codes, n_forecast, failures):
            status = "infrastructure_failure"
            if (run_mode == sc.RUN_REPLAY and existing) or not sc.is_missed(
                issue, clock(), cfg.missed_after
            ):
                # no heartbeat: the scheduled mode must retry this issue; a failed
                # replay never overwrites the rows it was meant to replace
                log.error("shadow.infrastructure_failure_will_retry")
                return RunResult(
                    issue=issue, status=status, forecasts=None, failures=failures
                )
        kept_failures: pl.DataFrame | None = None
        if run_mode == sc.RUN_REPLAY and existing:
            if n_forecast == 0 or forecasts is None:
                log.error(
                    "shadow.replay_forecast_nothing_nothing_written",
                    issue=issue.isoformat(),
                )
                return RunResult(
                    issue=issue, status="refused", forecasts=None, failures=failures
                )
            forecasts, failures, kept_failures = sc.merge_replay(
                cfg.out, issue, forecasts, failures, codes
            )
            n_forecast = forecasts["station_code"].n_unique()
        write_outputs(
            cfg.out,
            issue,
            forecasts,
            failures,
            started,
            clock(),
            status,
            sha,
            run_mode,
            kept_failures,
        )
        log.info(
            "shadow.issue_done",
            issue=issue.isoformat(),
            status=status,
            forecast_gauges=n_forecast,
            failed_gauges=len(failures),
        )
        return RunResult(
            issue=issue, status=status, forecasts=forecasts, failures=failures
        )

    def database_down(exc: Exception) -> RunResult:
        failure = sc.GaugeFailure(
            reason=sc.Reason.INTERNAL_ERROR, detail=f"database: {str(exc)[:200]}"
        )
        return finish("infrastructure_failure", None, dict.fromkeys(codes, failure))

    if sc.is_missed(issue, started, cfg.missed_after) and not cfg.allow_missed:
        if existing:
            # `missed` carries no forecasts: it must never replace existing rows
            log.error(
                "shadow.missed_would_overwrite",
                issue=issue.isoformat(),
                fix=rerun_hint(issue),
            )
            return refused
        failure = sc.GaugeFailure(
            reason=sc.Reason.MISSED,
            detail=f"cycle older than {cfg.missed_after} at {started}",
        )
        return finish("missed", None, dict.fromkeys(codes, failure))

    try:
        if cfg.wait_icon > timedelta(0):
            wait_for_cycle(connect, codes, issue, cfg.wait_icon, sleep, clock)
        with connect() as conn:
            session = ReadOnlySession(conn)
            ready, statics_rows, failures = gather(session, cfg, codes, issue)
    except sa.exc.SQLAlchemyError as exc:
        log.exception("shadow.database_error")
        return database_down(exc)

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
        except sa.exc.SQLAlchemyError:
            raise  # database trouble: the whole run is routed as infrastructure
        except Exception as exc:  # noqa: BLE001 - one gauge must not stop the rest
            log.exception("shadow.statics_failed", gauge=code)
            failures[code] = sc.GaugeFailure(
                reason=sc.Reason.INTERNAL_ERROR,
                detail=f"{type(exc).__name__}: {str(exc)[:200]}",
            )
    for code, station in stations.items():
        try:
            raw = fetch_raw(session, station, code, issue, cfg.hourly_dir, cfg.live_dir)
            result = sc.assemble_gauge(code, raw, issue)
        except sa.exc.SQLAlchemyError:
            raise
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


def stations_with_full_cycle(
    session: ReadOnlySession, codes: list[str], issue: datetime
) -> int:
    """How many of the gauges have all 21 members of the issuing cycle stored."""
    return int(
        session.execute(
            sa.text(
                """SELECT count(*) FROM (
                    SELECT w.station_id FROM weather_forecasts w
                    JOIN stations s ON s.id = w.station_id
                    JOIN basins b ON b.id = s.basin_id
                    WHERE b.network = 'bafu' AND s.code IN :codes
                      AND w.nwp_source = :src AND w.spatial_type = 'basin_average'
                      AND w.cycle_time = :c
                    GROUP BY w.station_id
                    HAVING count(DISTINCT w.member_id) >= :n) t"""
            ).bindparams(sa.bindparam("codes", expanding=True)),
            {"codes": codes, "src": NWP_SOURCE, "c": issue, "n": sc.N_MEMBERS},
        ).scalar_one()
    )


def wait_for_cycle(
    connect: Callable[[], Any],
    codes: list[str],
    issue: datetime,
    wait: timedelta,
    sleep: Callable[[float], None],
    clock: Callable[[], datetime],
) -> None:
    """Poll until every gauge has the issuing cycle, or `wait` has passed. Each
    poll is its own short read-only transaction; none is open while sleeping."""
    deadline = clock() + wait
    while True:
        with connect() as conn:
            done = stations_with_full_cycle(ReadOnlySession(conn), codes, issue)
        if done >= len(codes) or clock() >= deadline:
            return
        log.info("shadow.waiting_for_icon_cycle", issue=issue.isoformat(), ready=done)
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
        "--replace",
        action="store_true",
        help="allow a run for an issue that already has rows. Any manual run is a "
        "replay (heartbeat run_mode replay: excluded from the scoreboard, ignored by "
        "the dead-man's freshness check); a replay keeps the rows of gauges it does "
        "not forecast again. Without it such a run is refused.",
    )
    ap.add_argument(
        "--missed-after-hours",
        type=float,
        default=sc.MISSED_AFTER.total_seconds() / 3600,
        help="an issue older than this at start is recorded missed",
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
        replace=a.replace,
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
    result = run(
        cfg,
        clock=lambda: datetime.now(UTC),
        connect=_connect,
        make_predict=lambda: make_predictor(cfg.model_dir, cfg.out, cfg.device),
    )
    print(
        result.status,
        result.issue.isoformat(),
        "forecast gauges:",
        0 if result.forecasts is None else result.forecasts["station_code"].n_unique(),
        "failed:",
        len(result.failures),
    )
    for code, f in sorted(result.failures.items()):
        print(f"  {code}: {f.reason.value}: {f.detail}")
    print(CAVEAT)
    if result.status == "refused":
        print(
            "refused, nothing written: the issue already has rows and --replace was "
            "not given, or the replay forecast nothing (see the log)"
        )
        return EXIT_REFUSED
    if result.status == "locked" and not cfg.auto:
        print("locked: the scheduled job is running, nothing was done; retry later")
        return EXIT_LOCKED
    return 1 if result.status == "infrastructure_failure" else 0


def _connect() -> Any:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise sa.exc.ArgumentError("DATABASE_URL is not set")
    return sa.create_engine(url).connect()


CAVEAT = (
    "caveat: a rerun later may see revised MeteoSwiss reanalysis and late "
    "observations; past-leg ICON cycles are stored about 30 min after their "
    "nominal slot, a run is available about 7 h after its stamped time."
)


if __name__ == "__main__":
    sys.exit(main())
