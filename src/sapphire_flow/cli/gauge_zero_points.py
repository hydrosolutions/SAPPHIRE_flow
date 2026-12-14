"""Operator CLI: set or confirm a gauge zero point or the feed offset (gauge-link M2a).

`set`: dry run by default, `--apply` commits one transaction (the row and one SYSTEM
audit row, operator handle in the detail). Runs as the limited operator role. The
values are recorded on the hydrologist's written instruction (give it in `--note`);
nothing changes any output yet."""

from __future__ import annotations

import argparse
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, get_args

import sqlalchemy as sa
import structlog
from sqlalchemy.exc import SQLAlchemyError

from sapphire_flow.config.deployment_identity import load_deployment_identity_config
from sapphire_flow.db.engine import create_engine_from_env
from sapphire_flow.exceptions import ConfigurationError, SapphireError
from sapphire_flow.logging import configure_cli_logging
from sapphire_flow.services.gauge_zero_points import (
    GaugeZeroPointContext,
    ZeroPointChange,
    ZeroPointRequest,
    set_zero_point,
)
from sapphire_flow.store.audit_log_store import PgAuditLogStore
from sapphire_flow.store.gauge_link_store import PgGaugeLinkStore, PgGaugeLinkWriter
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.tenant_store import PgTenantStore
from sapphire_flow.types.datetime import UtcDatetime, ensure_utc
from sapphire_flow.types.gauge_link import DatumStatus, GaugeKind

if TYPE_CHECKING:
    from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig

log = structlog.get_logger(__name__)


def run_command(
    args: argparse.Namespace,
    *,
    identity: DeploymentIdentityConfig,
    engine: sa.Engine,
    apply: bool,
    now: UtcDatetime,
) -> ZeroPointChange:
    """One transaction; a dry run writes nothing and rolls back."""
    ctx = GaugeZeroPointContext(
        identity=identity,
        tenant_code=args.tenant,
        network=args.network,
        station_code=args.station,
        operator=args.operator,
        now=now,
    )
    request = ZeroPointRequest(
        gauge_kind=args.kind,
        zero_point_masl=args.zero_point_masl,
        datum_status=args.status,
        feed_offset_m=args.feed_offset_m,
        note=args.note,
    )
    with engine.connect() as conn, conn.begin() as transaction:
        if (
            conn.execute(sa.text("SELECT session_user")).scalar_one()
            != "sapphire_operator"
        ):
            raise ConfigurationError(
                "Gauge zero points require the limited operator role"
            )
        conn.execute(sa.text("SET LOCAL lock_timeout = '10s'"))
        change = set_zero_point(
            ctx,
            tenants=PgTenantStore(conn),
            stations=PgStationStore(conn),
            reader=PgGaugeLinkStore(conn),
            writer=PgGaugeLinkWriter(conn),
            audit=PgAuditLogStore(conn),
            request=request,
            apply=apply,
        )
        if not apply:
            transaction.rollback()
    return change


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
    set_ = commands.add_parser("set", help="set or confirm one gauge's values")
    set_.add_argument("--kind", required=True, choices=get_args(GaugeKind))
    set_.add_argument("--zero-point-masl", type=float)
    set_.add_argument("--status", choices=get_args(DatumStatus))
    set_.add_argument(
        "--feed-offset-m",
        type=float,
        help="automatic gauge only: sensor-to-curve offset, |x| <= 1.0",
    )
    set_.add_argument(
        "--note",
        help="the hydrologist's written instruction; required to confirm an "
        "automatic zero point that differs from the station datum",
    )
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
            change = run_command(
                args,
                identity=identity,
                engine=engine,
                apply=args.apply,
                now=ensure_utc(datetime.now(UTC)),
            )
        finally:
            engine.dispose()
        log.info(
            "gauge_zero_point.command_done",
            mode="apply" if args.apply else "dry_run",
            station=change.station_code,
            gauge_kind=args.kind,
            creates_location=change.creates_location,
            old=change.old,
            new=change.new,
        )
    except (SapphireError, ValueError, OSError, SQLAlchemyError) as exc:
        log.error("gauge_zero_point.command_refused", reason=_safe_reason(exc))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
