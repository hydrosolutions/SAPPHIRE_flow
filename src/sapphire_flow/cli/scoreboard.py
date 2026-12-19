"""Plan 804 T5 — scoreboard CLI (module invocation, like `cli/export_forecast_lab.py`).

    M=sapphire_flow.cli.scoreboard
    python -m $M extract bafu --archive-path P --start S --end E --output a.parquet
    python -m $M extract sap3 --start S --end E --output b.parquet
    python -m $M extract observations --start S --end E --output truth.parquet
    python -m $M extract shadow --shadow-dir D --output shadow.parquet \\
        [--sap3-model-id M --switch-at T --end E --failures-output f.parquet \\
         [--sap3-valid-shift-hours 3]]
    python -m $M extract hourly-files --hourly-dir H [--hourly-dir LIVE] \\
        --start S --end E --output truth.parquet
    python -m $M extract levels --truth truth.parquet --window-start S \\
        --output levels.parquet
    python -m $M score --forecasts a.parquet --forecasts b.parquet \\
        --truth truth.parquet --levels levels.parquet --output-dir out/ \\
        [--shadow-failures D/failures.parquet]
    python -m $M report --scores out/scores.parquet

Read-only. `extract sap3` / `extract observations` and `extract shadow
--sap3-model-id` need the deployment database. With `--sap3-model-id` (Plan 805
D7) issues before `--switch-at` come from the shadow directory (Track B) and
issues from it to `--end` from SAP3; the merged failures go to
`--failures-output` (pass that to `score --shadow-failures`).
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import polars as pl
import structlog

from sapphire_flow.services.scoreboard import align, extract, metrics, sap3_shadow
from sapphire_flow.services.scoreboard import shadow as shadow_view
from sapphire_flow.services.scoreboard.report import render_markdown
from sapphire_flow.services.scoreboard.schema import (
    ModelConfig,
    load_model_configs,
    parse_forecast_table,
)
from sapphire_flow.services.scoreboard.score import (
    ScoreConfig,
    assert_levels_precede_issues,
    score_grid,
)
from sapphire_flow.types.datetime import UtcDatetime, ensure_utc

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Sequence

    import sqlalchemy as sa

    from sapphire_flow.protocols.stores import PipelineHealthStore
    from sapphire_flow.services.forecast_lab.db_sources import ForecastLabStores
    from sapphire_flow.types.pipeline import PipelineHealthRecord

log = structlog.get_logger(__name__)

_DEFAULT_GRIDS = (1, 3)


def _utc(text: str) -> UtcDatetime:
    parsed = datetime.fromisoformat(text)
    return ensure_utc(parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC))


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Plan 804 scoreboard (read-only).")
    sub = p.add_subparsers(dest="command", required=True)

    ex = sub.add_parser("extract").add_subparsers(dest="source", required=True)
    for name in ("bafu", "sap3", "observations"):
        e = ex.add_parser(name)
        e.add_argument("--start", required=True, type=_utc)
        e.add_argument("--end", required=True, type=_utc)
        e.add_argument("--station-code", action="append", default=[])
        e.add_argument("--output", required=True, type=Path)
        if name == "bafu":
            e.add_argument("--archive-path", type=Path, default=None)
        if name == "sap3":
            e.add_argument("--model-id", action="append", default=[])
    sh = ex.add_parser("shadow")
    sh.add_argument("--shadow-dir", required=True, type=Path)
    sh.add_argument("--output", required=True, type=Path)
    sh.add_argument(
        "--include-replays",
        action="store_true",
        help="keep issues whose heartbeat run_mode is replay (default: excluded)",
    )
    sh.add_argument(
        "--sap3-model-id",
        default=None,
        help="Plan 805 D7: issues from --switch-at on come from this model's "
        "stored SAP3 forecasts and SHADOW_ISSUE records (needs the database)",
    )
    sh.add_argument("--switch-at", type=_utc, default=None)
    sh.add_argument("--end", type=_utc, default=None, help="SAP3 issues before this")
    sh.add_argument(
        "--sap3-valid-shift-hours",
        type=float,
        default=None,
        help="added to SAP3 valid times (default "
        f"{sap3_shadow.SAP3_VALID_TIME_SHIFT.total_seconds() / 3600:g}: START to "
        "END stamp; 0 if A5c finds the store END-stamped)",
    )
    sh.add_argument("--failures-output", type=Path, default=None)
    hf = ex.add_parser("hourly-files")
    hf.add_argument("--hourly-dir", required=True, type=Path, action="append")
    hf.add_argument("--start", required=True, type=_utc)
    hf.add_argument("--end", required=True, type=_utc)
    hf.add_argument("--station-code", action="append", default=[])
    hf.add_argument("--output", required=True, type=Path)
    lv = ex.add_parser("levels")
    lv.add_argument("--truth", required=True, type=Path)
    lv.add_argument("--window-start", required=True, type=_utc)
    lv.add_argument("--grid-hours", type=int, action="append", default=[])
    lv.add_argument("--output", required=True, type=Path)

    sc = sub.add_parser("score")
    sc.add_argument("--forecasts", type=Path, action="append", required=True)
    sc.add_argument("--truth", type=Path, required=True)
    sc.add_argument("--levels", type=Path, required=True)
    sc.add_argument("--grid-hours", type=int, action="append", default=[])
    sc.add_argument("--config", type=Path, default=None)
    sc.add_argument("--grid-origin-hours", type=int, default=0)
    sc.add_argument("--max-bafu-age-hours", type=float, default=6.0)
    sc.add_argument("--shadow-failures", type=Path, default=None)
    sc.add_argument("--shadow-heartbeat", type=Path, default=None)
    sc.add_argument(
        "--window-start",
        type=_utc,
        default=None,
        help="first shadow issue scored (scores.parquet and the shadow report); "
        "default: first shadow or heartbeat issue",
    )
    sc.add_argument(
        "--window-end",
        type=_utc,
        default=None,
        help="last shadow issue scored; default: last shadow or heartbeat issue",
    )
    sc.add_argument("--output-dir", type=Path, required=True)

    rp = sub.add_parser("report")
    rp.add_argument("--scores", type=Path, required=True)
    rp.add_argument("--output", type=Path, default=None)
    return p.parse_args(argv)


def _db_stores(conn: sa.Connection) -> ForecastLabStores:
    from sapphire_flow.cli.export_forecast_lab import (
        _forecast_lab_stores,  # pyright: ignore[reportPrivateUsage]
    )

    return _forecast_lab_stores(conn)


def sap3_model_filter(
    wanted: Sequence[str], shadow_model_ids: Collection[str]
) -> Callable[[str], bool]:
    """Plan 805 A5e: `--model-id` names win (shadow models included); without
    one, shadow models are out (their stored times are start-stamped)."""
    if wanted:
        return frozenset(wanted).__contains__
    return lambda model_id: model_id not in shadow_model_ids


def _run_extract_db(args: argparse.Namespace) -> None:
    from sapphire_flow.db.engine import create_engine_from_env
    from sapphire_flow.services.forecast_lab.db_sources import fetch_eligible_stations
    from sapphire_flow.types.enums import ObservationSource

    engine = create_engine_from_env()
    with engine.connect() as conn:
        stores = _db_stores(conn)
        stations = [
            s
            for s in fetch_eligible_stations(stores)
            if not args.station_code or s.code in args.station_code
        ]
        by_id = {s.id: s.code for s in stations}
        if args.source == "sap3":
            from sapphire_flow.config.deployment import load_config

            keep = sap3_model_filter(args.model_id, load_config().shadow_model_ids)
            forecasts = [
                f
                for s in stations
                for f in stores.forecast_store.fetch_forecasts_in_range(
                    s.id, args.start, args.end, parameter="discharge"
                )
                if keep(f.model_id)
            ]
            table = extract.sap3_forecasts_to_long(forecasts, by_id)
            table.write_parquet(args.output)
            log.info(
                "scoreboard.extract_sap3", rows=table.height, forecasts=len(forecasts)
            )
            return
        readings = pl.concat(
            [
                extract.observations_to_readings(
                    stores.observation_store.fetch_observations(
                        s.id,
                        "discharge",
                        args.start,
                        args.end,
                        qc_status=extract.TRUTH_QC_STATUSES,
                        source=ObservationSource.MEASURED,
                    ),
                    by_id,
                )
                for s in stations
            ]
        )
        truth = align.hourly_truth(readings)
        truth.write_parquet(args.output)
        log.info(
            "scoreboard.extract_observations",
            readings=readings.height,
            hours=truth.height,
        )


def _run_extract_shadow(args: argparse.Namespace) -> None:
    frame = pl.read_parquet(args.shadow_dir / "forecasts.parquet")
    heartbeat_path = args.shadow_dir / "heartbeat.parquet"
    replays = (
        []
        if args.include_replays or not heartbeat_path.exists()
        else shadow_view.replay_issues(pl.read_parquet(heartbeat_path))
    )
    excluded = frame.filter(pl.col("issue_time_utc").is_in(replays))
    table = extract.shadow_forecasts_to_long(
        frame.filter(~pl.col("issue_time_utc").is_in(replays))
    )
    if args.sap3_model_id is not None:
        table = _merge_sap3(args, table, replays)
    elif any(
        getattr(args, name) is not None
        for name in ("switch_at", "end", "failures_output", "sap3_valid_shift_hours")
    ):
        raise SystemExit(
            "scoreboard: --switch-at/--end/--failures-output/"
            "--sap3-valid-shift-hours need --sap3-model-id"
        )
    table.write_parquet(args.output)
    n_excluded = excluded["issue_time_utc"].n_unique()
    sys.stdout.write(f"replay issues excluded: {n_excluded}\n")
    log.info(
        "scoreboard.extract_shadow",
        rows=table.height,
        issues=table["issue_time_utc"].n_unique(),
        replay_issues_excluded=n_excluded,
        models=sorted(table["model"].unique().to_list()),
    )


def _fetch_shadow_issue_records(
    store: PipelineHealthStore, limit: int = sap3_shadow.SHADOW_ISSUE_FETCH_LIMIT
) -> list[PipelineHealthRecord]:
    """The newest `limit` SHADOW_ISSUE records; refuses a full page (older
    records may be cut off: the store has no time-window read)."""
    from sapphire_flow.types.enums import PipelineCheckType

    records = store.fetch_recent(PipelineCheckType.SHADOW_ISSUE, limit=limit)
    if len(records) >= limit:
        raise SystemExit(
            f"scoreboard: {limit} SHADOW_ISSUE records read, older ones may be "
            "cut off; raise SHADOW_ISSUE_FETCH_LIMIT"
        )
    return records


def _read_sap3_shadow(
    model_id: str, start: UtcDatetime, end: UtcDatetime
) -> tuple[pl.DataFrame, list[PipelineHealthRecord]]:
    """The model's stored forecasts issued in [start, end) at every eligible
    station, and the newest `SHADOW_ISSUE_FETCH_LIMIT` SHADOW_ISSUE records."""
    from sapphire_flow.db.engine import create_engine_from_env
    from sapphire_flow.services.forecast_lab.db_sources import fetch_eligible_stations
    from sapphire_flow.store.pipeline_health_store import PgPipelineHealthStore
    from sapphire_flow.types.ids import ModelId

    engine = create_engine_from_env()
    with engine.connect() as conn:
        records = _fetch_shadow_issue_records(PgPipelineHealthStore(conn))
        stores = _db_stores(conn)
        stations = fetch_eligible_stations(stores)
        forecasts = [
            f
            for s in stations
            for f in stores.forecast_store.fetch_forecasts_in_range(
                s.id, start, end, model_id=ModelId(model_id), parameter="discharge"
            )
        ]
    table = extract.sap3_forecasts_to_long(forecasts, {s.id: s.code for s in stations})
    return table, records


def _merge_sap3(
    args: argparse.Namespace, track_b: pl.DataFrame, replays: list[datetime]
) -> pl.DataFrame:
    """D7: Track B before `--switch-at`, SAP3 from it on; writes the merged
    failures to `--failures-output` and returns the merged forecasts."""
    if args.switch_at is None or args.end is None or args.failures_output is None:
        raise SystemExit(
            "scoreboard: --sap3-model-id needs --switch-at, --end and --failures-output"
        )
    model_id: str = args.sap3_model_id
    failures_path = args.shadow_dir / "failures.parquet"
    track_b_failures = (
        pl.read_parquet(failures_path).filter(~pl.col("issue_time_utc").is_in(replays))
        if failures_path.exists()
        else pl.DataFrame(schema=sap3_shadow.FAILURE_COLUMNS)
    )
    for name in sap3_shadow.FAILURE_COLUMNS:
        if name not in track_b_failures.columns:
            track_b_failures = track_b_failures.with_columns(
                pl.lit(None, dtype=sap3_shadow.FAILURE_COLUMNS[name]).alias(name)
            )
    sap3_long, records = _read_sap3_shadow(model_id, args.switch_at, args.end)
    selected = sap3_shadow.select_shadow_issues(
        records, model_id=model_id, start=args.switch_at, end=args.end
    )
    shift = (
        sap3_shadow.SAP3_VALID_TIME_SHIFT
        if args.sap3_valid_shift_hours is None
        else timedelta(hours=args.sap3_valid_shift_hours)
    )
    entries = sap3_shadow.issue_entries(selected)
    sap3_table, unclassified = sap3_shadow.sap3_shadow_forecasts(
        sap3_long,
        sap3_shadow.icon_days(entries),
        gaps=sap3_shadow.gap_counts(entries),
        model=model_id,
        shift=shift,
    )
    missing = sap3_shadow.issues_without_record(
        selected, start=args.switch_at, end=args.end
    )
    forecasts, failures = sap3_shadow.merge_tracks(
        track_b=track_b,
        track_b_failures=track_b_failures,
        sap3=sap3_shadow.without_degraded(sap3_table),
        sap3_failures=sap3_shadow.sap3_failures(
            sap3_shadow.latest_per_issue(selected), sap3_long
        ),
        switch_at=args.switch_at,
        model=model_id,
    )
    failures.write_parquet(args.failures_output)
    split = sap3_shadow.discharge_gap_split(sap3_table)
    sys.stdout.write(
        f"SAP3 gauge-issues without icon_filled_days, excluded: {unclassified}\n"
        + "".join(
            f"SAP3 gauge-issues {r['group']}: {r['gauge_issues']} "
            f"(with imported hourly means: {r['imported_hours_issues']})\n"
            for r in split.iter_rows(named=True)
        )
        + "SAP3 gauge-issues degraded_input are left out of the forecasts written "
        "(headline) and counted above\n"
        + f"SAP3 6 h issues without a SHADOW_ISSUE record: {len(missing)}"
        + "".join(f" {t:%Y-%m-%d %H}Z" for t in missing[:10])
        + (" ..." if len(missing) > 10 else "")
        + "\n"
    )
    log.info(
        "scoreboard.extract_shadow_merged",
        switch_at=args.switch_at.isoformat(),
        sap3_issues=len(sap3_shadow.latest_per_issue(selected)),
        sap3_rows=sap3_table.height,
        sap3_unclassified=unclassified,
        sap3_gauge_issues_by_gap_group=dict(
            split.select("group", "gauge_issues").iter_rows()
        ),
        failures=failures.height,
        sap3_issues_without_record=len(missing),
        valid_shift_hours=shift.total_seconds() / 3600,
    )
    return forecasts


def _run_extract_hourly_files(args: argparse.Namespace) -> None:
    dirs: list[Path] = args.hourly_dir
    codes = args.station_code or sorted(
        {p.name for d in dirs for p in (d / "q_hourly").iterdir() if p.is_dir()}
    )
    # end-stamped hours: the first hour of a year sits in the previous year's file
    years = range((args.start - timedelta(hours=1)).year, args.end.year + 1)
    truth = extract.hourly_files_to_truth(dirs, codes, years).filter(
        (pl.col("valid_time_utc") >= args.start)
        & (pl.col("valid_time_utc") <= args.end)
    )
    truth.write_parquet(args.output)
    log.info("scoreboard.extract_hourly_files", rows=truth.height, gauges=len(codes))


def _run_levels(args: argparse.Namespace) -> None:
    hourly = pl.read_parquet(args.truth)
    parts: list[pl.DataFrame] = []
    for g in args.grid_hours or list(_DEFAULT_GRIDS):
        found = metrics.compute_event_levels(
            align.regrid_truth(hourly, g), window_start=args.window_start, step_hours=g
        )
        parts.append(
            pl.DataFrame(
                {
                    "station_code": list(found.levels),
                    "grid_hours": g,
                    "level_m3s": list(found.levels.values()),
                    "window_start": found.window_start,
                    "record_end": [found.record_end[c] for c in found.levels],
                },
                schema={
                    "station_code": pl.String,
                    "grid_hours": pl.Int64,
                    "level_m3s": pl.Float64,
                    "window_start": pl.Datetime("us", "UTC"),
                    "record_end": pl.Datetime("us", "UTC"),
                },
            )
        )
        log.info(
            "scoreboard.levels",
            grid_hours=g,
            gauges=len(found.levels),
            excluded=list(found.excluded),
        )
    pl.concat(parts).write_parquet(args.output)


def _cut_shadow_window(table: pl.DataFrame, args: argparse.Namespace) -> pl.DataFrame:
    """An explicit `--window-start/--window-end` cuts the shadow tables only (BAFU
    runs issued before the window are still needed to pair)."""
    if extract.ICON_COLUMN not in table.columns:
        return table
    if args.window_start is not None:
        table = table.filter(pl.col("issue_time_utc") >= args.window_start)
    if args.window_end is not None:
        table = table.filter(pl.col("issue_time_utc") <= args.window_end)
    return table


def _run_score(args: argparse.Namespace) -> None:
    raw_tables = [_cut_shadow_window(pl.read_parquet(p), args) for p in args.forecasts]
    tables = [parse_forecast_table(t) for t in raw_tables]
    truth = pl.read_parquet(args.truth)
    levels = pl.read_parquet(args.levels)
    assert_levels_precede_issues(levels, tables)
    models = load_model_configs(args.config) if args.config else {}
    grids = args.grid_hours or list(_DEFAULT_GRIDS)
    if args.grid_origin_hours and any(g != 24 for g in grids):
        raise SystemExit(
            "scoreboard: --grid-origin-hours applies to the 24 h grid only; "
            "run it with --grid-hours 24 alone"
        )
    if args.grid_origin_hours:
        log.warning(
            "scoreboard.levels_on_utc_blocks",
            grid_origin_hours=args.grid_origin_hours,
            note="event levels were computed on UTC-day blocks; approximation here",
        )
    out: list[pl.DataFrame] = []
    for g in grids:
        lv = {
            r["station_code"]: r["level_m3s"]
            for r in levels.filter(pl.col("grid_hours") == g).iter_rows(named=True)
        }
        excluded = sorted(set(truth["station_code"].unique().to_list()) - set(lv))
        run = score_grid(
            ScoreConfig(
                grid_hours=g,
                grid_origin_hours=args.grid_origin_hours,
                max_bafu_age_hours=args.max_bafu_age_hours,
                models=models,
            ),
            tables,
            truth,
            lv,
        )
        for name, stages in run.dropped_rows.items():
            log.info("scoreboard.dropped", grid_hours=g, source=name, **stages)
        log.info("scoreboard.grid_scored", grid_hours=g, gauges_without_level=excluded)
        out.append(run.scores)
    scores = pl.concat(out)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    scores.write_parquet(args.output_dir / "scores.parquet")
    (args.output_dir / "scores.md").write_text(render_markdown(scores))
    _shadow_report(args, raw_tables, [int(g) for g in grids], models, truth, levels)
    log.info("scoreboard.scored", rows=scores.height, output_dir=str(args.output_dir))


def _write_empty_shadow_report(args: argparse.Namespace, why: str) -> None:
    text = f"{shadow_view.LATENCY_CAVEAT}\n\n{why}; no shadow report.\n"
    (args.output_dir / "shadow_report.md").write_text(text)
    sys.stdout.write(text)
    log.warning("scoreboard.shadow_report_empty", why=why)


def _shadow_report(
    args: argparse.Namespace,
    raw_tables: list[pl.DataFrame],
    grids: list[int],
    models: dict[str, ModelConfig],
    truth: pl.DataFrame,
    levels: pl.DataFrame,
) -> None:
    """Icon-filled split and failure counts, only when a shadow table is scored."""
    with_icon = [
        parse_forecast_table(t).with_columns(t[extract.ICON_COLUMN])
        if extract.ICON_COLUMN in t.columns
        else parse_forecast_table(t)
        for t in raw_tables
    ]
    shadow = [t for t in with_icon if extract.ICON_COLUMN in t.columns]
    if not shadow:
        return
    if not any(t.height for t in shadow):
        _write_empty_shadow_report(
            args, "No shadow forecasts in the input or the window"
        )
        return
    model = shadow_view.pick_shadow_model(shadow)
    heartbeat = (
        pl.read_parquet(args.shadow_heartbeat) if args.shadow_heartbeat else None
    )
    first, last = shadow_view.issue_window(
        [*shadow, *([heartbeat] if heartbeat is not None else [])]
    )
    start = args.window_start or first
    end = args.window_end or last
    # only the shadow tables are cut to the window; BAFU runs issued before it are
    # still needed to pair with the first shadow issues
    in_window = [
        t.filter(
            (pl.col("issue_time_utc") >= start) & (pl.col("issue_time_utc") <= end)
        )
        if extract.ICON_COLUMN in t.columns
        else t
        for t in with_icon
    ]
    shadow_in_window = [
        t for t in in_window if extract.ICON_COLUMN in t.columns and t.height
    ]
    if not shadow_in_window:
        _write_empty_shadow_report(
            args,
            "No shadow forecasts fall in the window "
            f"{start:%Y-%m-%d %H}Z to {end:%Y-%m-%d %H}Z",
        )
        return
    forecast_gauge_issues = sum(
        t.filter(pl.col("model") == model)
        .select("station_code", "issue_time_utc")
        .unique()
        .height
        for t in in_window
        if extract.ICON_COLUMN in t.columns
    )
    raw_failures = (
        pl.read_parquet(args.shadow_failures) if args.shadow_failures else None
    )
    replays = shadow_view.replay_issues(heartbeat) if heartbeat is not None else []
    if raw_failures is not None and replays:
        raw_failures = raw_failures.filter(~pl.col("issue_time_utc").is_in(replays))
    sections: list[tuple[int, list[shadow_view.IconGroup]]] = []
    for g in grids:
        lv = {
            r["station_code"]: r["level_m3s"]
            for r in levels.filter(pl.col("grid_hours") == g).iter_rows(named=True)
        }
        cfg = ScoreConfig(
            grid_hours=g,
            grid_origin_hours=args.grid_origin_hours,
            max_bafu_age_hours=args.max_bafu_age_hours,
            models=models,
        )
        sections.append(
            (g, shadow_view.icon_split(cfg, in_window, truth, lv, shadow_model=model))
        )
    text = shadow_view.render_shadow_report(
        sections,
        icon_counts=shadow_view.icon_values(in_window, model),
        failures=None
        if raw_failures is None
        else shadow_view.failure_counts(
            raw_failures, start, end, forecast_gauge_issues=forecast_gauge_issues
        ),
        denominator=0
        if raw_failures is None
        else shadow_view.failure_denominator(
            raw_failures, start, end, forecast_gauge_issues
        ),
        heartbeat_line=None
        if heartbeat is None
        else shadow_view.heartbeat_line(heartbeat, start, end),
        window=(start, end),
        n_issues=max(t["issue_time_utc"].n_unique() for t in shadow_in_window),
        replays_excluded=sum(start <= r <= end for r in replays),
    )
    (args.output_dir / "shadow_report.md").write_text(text)
    sys.stdout.write(text)


def main(argv: list[str] | None = None) -> int:
    from sapphire_flow.logging import configure_cli_logging

    configure_cli_logging()
    args = _parse_args(argv)
    match args.command:
        case "extract":
            match args.source:
                case "bafu":
                    from sapphire_flow.config.deployment import load_config

                    base = args.archive_path or load_config().bafu_forecast_archive_path
                    if base is None:
                        raise SystemExit(
                            "scoreboard: no --archive-path and none configured"
                        )
                    codes = args.station_code or _archive_codes(base)
                    result = extract.extract_bafu(
                        base, codes, start=args.start, end=args.end
                    )
                    result.table.write_parquet(args.output)
                    log.info(
                        "scoreboard.extract_bafu",
                        rows=result.table.height,
                        runs_read=result.runs_read,
                        runs_unavailable=result.runs_unavailable,
                    )
                case "levels":
                    _run_levels(args)
                case "shadow":
                    _run_extract_shadow(args)
                case "hourly-files":
                    _run_extract_hourly_files(args)
                case _:
                    _run_extract_db(args)
        case "score":
            _run_score(args)
        case "report":
            text = render_markdown(pl.read_parquet(args.scores))
            if args.output:
                args.output.write_text(text)
            else:
                sys.stdout.write(text)
        case _:
            raise SystemExit(f"scoreboard: unknown command {args.command!r}")
    return 0


def _archive_codes(base: Path) -> list[str]:
    parsed = base / "parsed"
    return sorted(
        {p.name.split("_", 1)[0] for p in parsed.glob("*_q_forecast_*.parquet")}
    )


if __name__ == "__main__":
    sys.exit(main())
