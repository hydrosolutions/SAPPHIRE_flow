"""Developer and test CLI for level-correction records (Plan 545 M1).

add, end, change (end plus add in one transaction). Dry run by default; `--apply`
commits. Runs as the limited operator role. The actor is the SYSTEM with the
`--operator` handle in the audit detail; `--requested-by` is free text and is NOT
a verified person. Nothing applies a record in Stage 1."""

from __future__ import annotations

import argparse
import os
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, get_args
from uuid import UUID, uuid4

import sqlalchemy as sa
import structlog
from sqlalchemy.exc import SQLAlchemyError

from sapphire_flow.config.deployment_identity import load_deployment_identity_config
from sapphire_flow.db.engine import create_engine_from_env
from sapphire_flow.exceptions import ConfigurationError, SapphireError
from sapphire_flow.logging import configure_cli_logging
from sapphire_flow.services.level_correction import (
    LevelCorrectionContext,
    add_level_correction,
    change_level_correction,
    end_level_correction,
)
from sapphire_flow.store.audit_log_store import PgAuditLogStore
from sapphire_flow.store.level_correction_store import PgLevelCorrectionStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.tenant_store import PgTenantStore
from sapphire_flow.types.datetime import UtcDatetime, ensure_utc
from sapphire_flow.types.ids import LevelCorrectionId, StationId
from sapphire_flow.types.level_correction import (
    CorrectionBasis,
    CorrectionMethod,
    LevelCorrection,
)

if TYPE_CHECKING:
    from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig

log = structlog.get_logger(__name__)


def _utc(text: str) -> UtcDatetime:
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError(f"{text!r} needs a UTC offset")
    return ensure_utc(parsed)


def _record(
    args: argparse.Namespace, station_id: StationId, now: UtcDatetime
) -> LevelCorrection:
    return LevelCorrection(
        id=LevelCorrectionId(uuid4()),
        station_id=station_id,
        method=args.method,
        offset_m=args.offset_m,
        offset_end_m=args.offset_end_m,
        slope=args.slope,
        pivot_stage_m=args.pivot_stage_m,
        range_min_m=args.range_min_m,
        range_max_m=args.range_max_m,
        valid_from=args.valid_from,
        valid_to=args.valid_to,
        basis=args.basis,
        reason=args.reason,
        requested_by=args.requested_by,
        created_at=now,
        surveyed_by=args.surveyed_by,
        survey_date=args.survey_date,
        stacks_on_proof_offset=args.stacks_on_proof_offset,
        fit_start=args.fit_start,
        fit_end=args.fit_end,
    )


def run_command(
    args: argparse.Namespace,
    *,
    identity: DeploymentIdentityConfig,
    engine: sa.Engine,
    apply: bool,
    now: UtcDatetime,
) -> None:
    """One transaction; a dry run executes the real command and rolls it back."""
    ctx = LevelCorrectionContext(
        identity=identity,
        tenant_code=args.tenant,
        network=args.network,
        station_code=args.station,
        operator=args.operator,
        now=now,
    )
    with engine.connect() as conn, conn.begin() as transaction:
        if (
            conn.execute(sa.text("SELECT session_user")).scalar_one()
            != "sapphire_operator"
        ):
            raise ConfigurationError(
                "Level corrections require the limited operator role"
            )
        conn.execute(sa.text("SET LOCAL lock_timeout = '10s'"))
        tenants, stations = PgTenantStore(conn), PgStationStore(conn)
        store, audit = PgLevelCorrectionStore(conn), PgAuditLogStore(conn)
        if args.command == "end":
            end_level_correction(
                ctx,
                tenants=tenants,
                stations=stations,
                store=store,
                audit=audit,
                record_id=LevelCorrectionId(args.id),
                valid_to=args.valid_to,
                reason=args.reason,
            )
        else:
            station = stations.fetch_station_by_code(args.station, args.network)
            if station is None:
                raise ConfigurationError("Level correction requires a station")
            record = _record(args, station.id, now)
            if args.command == "add":
                add_level_correction(
                    ctx,
                    tenants=tenants,
                    stations=stations,
                    store=store,
                    audit=audit,
                    record=record,
                )
            else:
                change_level_correction(
                    ctx,
                    tenants=tenants,
                    stations=stations,
                    store=store,
                    audit=audit,
                    ending=LevelCorrectionId(args.id),
                    replacement=record,
                )
        if not apply:
            transaction.rollback()


def _record_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--method", required=True, choices=get_args(CorrectionMethod))
    parser.add_argument("--basis", required=True, choices=get_args(CorrectionBasis))
    parser.add_argument("--offset-m", required=True, type=float)
    parser.add_argument(
        "--offset-end-m",
        type=float,
        help="linear_time only: the offset at --valid-to (--offset-m is the one "
        "at --valid-from)",
    )
    parser.add_argument("--slope", type=float, default=0.0)
    parser.add_argument("--pivot-stage-m", type=float)
    parser.add_argument("--range-min-m", type=float)
    parser.add_argument("--range-max-m", type=float)
    parser.add_argument("--valid-from", required=True, type=_utc)
    parser.add_argument("--valid-to", type=_utc)
    parser.add_argument("--reason", required=True)
    parser.add_argument(
        "--requested-by",
        required=True,
        help="free text; recorded as given and NOT a verified person",
    )
    parser.add_argument("--surveyed-by")
    parser.add_argument("--survey-date", type=date.fromisoformat)
    parser.add_argument("--fit-start", type=_utc)
    parser.add_argument("--fit-end", type=_utc)
    parser.add_argument(
        "--stacks-on-proof-offset",
        action="store_true",
        help="record the acknowledgement that the record sits on a non-zero proof "
        "offset; Stage 1 only stores it, enforcement is Stage 2 (M2/M4a)",
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--network", default="dhm")
    parser.add_argument("--station", required=True, help="station code")
    parser.add_argument("--operator", required=True, help="host operator handle")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--config", type=Path, default=os.environ.get("SAPPHIRE_CONFIG")
    )
    commands = parser.add_subparsers(dest="command", required=True)
    _record_arguments(commands.add_parser("add"))
    change = commands.add_parser("change", help="end --id where the new record starts")
    change.add_argument("--id", required=True, type=UUID)
    _record_arguments(change)
    end = commands.add_parser("end")
    end.add_argument("--id", required=True, type=UUID)
    end.add_argument("--valid-to", required=True, type=_utc)
    end.add_argument("--reason", required=True)
    return parser


def _safe_reason(exc: Exception) -> str:
    if isinstance(exc, (ConfigurationError, ValueError)):
        return str(exc)
    if isinstance(exc, SQLAlchemyError):
        diag = getattr(getattr(exc, "orig", None), "diag", None)
        return (
            f"{type(exc).__name__}; constraint={getattr(diag, 'constraint_name', None)}"
        )
    return type(exc).__name__


def main(argv: list[str] | None = None) -> int:
    configure_cli_logging()
    args = _parser().parse_args(argv)
    try:
        if args.config is None:
            raise ConfigurationError("Explicit deployment configuration is required")
        identity = load_deployment_identity_config(args.config)
        engine = create_engine_from_env()
        try:
            run_command(
                args,
                identity=identity,
                engine=engine,
                apply=args.apply,
                now=ensure_utc(datetime.now(UTC)),
            )
        finally:
            engine.dispose()
        log.info(
            "level_correction.command_done",
            command=args.command,
            mode="apply" if args.apply else "dry_run",
        )
    except (SapphireError, ValueError, OSError, SQLAlchemyError) as exc:
        log.error("level_correction.command_refused", reason=_safe_reason(exc))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
