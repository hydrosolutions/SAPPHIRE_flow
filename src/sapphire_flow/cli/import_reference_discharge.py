"""Operator-run import of a delivered CHWRR daily-flow file (`DFL_<station>.txt`)
into the read-only reference table (Plan 545 M0b).

Dry run by default; `--apply` commits. Restricted DHM data: the file must live
outside the checkout and no discharge value is ever logged."""

from __future__ import annotations

import argparse
import hashlib
import os
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import sqlalchemy as sa
import structlog
from sqlalchemy.exc import SQLAlchemyError

from sapphire_flow.adapters.dhm_files import DhmFileFormatError, parse_daily_flow
from sapphire_flow.config.deployment_identity import load_deployment_identity_config
from sapphire_flow.db.engine import create_engine_from_env
from sapphire_flow.exceptions import ConfigurationError, SapphireError
from sapphire_flow.logging import configure_cli_logging
from sapphire_flow.services.reference_discharge_import import (
    ReferenceDischargeImportResult,
    ReferenceDischargeRequest,
    import_reference_discharge,
)
from sapphire_flow.store.audit_log_store import PgAuditLogStore
from sapphire_flow.store.reference_discharge_store import PgReferenceDischargeStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.tenant_store import PgTenantStore
from sapphire_flow.types.datetime import ensure_utc

if TYPE_CHECKING:
    from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig
    from sapphire_flow.types.datetime import UtcDatetime

log = structlog.get_logger(__name__)
_MAX_BYTES = 8 * 1024 * 1024


def load_request(args: argparse.Namespace) -> ReferenceDischargeRequest:
    path: Path = args.file.resolve(strict=True)
    if any((parent / ".git").exists() for parent in path.parents):
        raise ConfigurationError("Restricted delivery files must be outside checkout")
    if path.stat().st_size > _MAX_BYTES:
        raise ConfigurationError("Daily-flow file exceeds 8 MiB")
    content = path.read_bytes()
    file = parse_daily_flow(content.decode("utf-8-sig"))
    if path.name != f"DFL_{file.station_code}.txt":
        raise ConfigurationError("File name must be DFL_<station>.txt of its station")
    return ReferenceDischargeRequest(
        file=file,
        sha256=hashlib.sha256(content).hexdigest(),
        source_file=path.name,
        delivery_id=args.delivery_id,
        tenant_code=args.tenant,
        network=args.network,
        operator=args.operator,
    )


def run_import(
    request: ReferenceDischargeRequest,
    *,
    identity: DeploymentIdentityConfig,
    engine: sa.Engine,
    apply: bool,
    now: UtcDatetime,
) -> ReferenceDischargeImportResult:
    """One transaction; a dry run executes the real import and rolls it back."""
    with engine.connect() as conn, conn.begin() as transaction:
        if (
            conn.execute(sa.text("SELECT session_user")).scalar_one()
            != "sapphire_operator"
        ):
            raise ConfigurationError(
                "Reference discharge import requires the limited operator role"
            )
        conn.execute(sa.text("SET LOCAL lock_timeout = '10s'"))
        result = import_reference_discharge(
            request,
            identity=identity,
            tenants=PgTenantStore(conn),
            stations=PgStationStore(conn),
            reference=PgReferenceDischargeStore(conn),
            audit=PgAuditLogStore(conn),
            now=now,
        )
        if not apply:
            transaction.rollback()
    return result


def _safe_reason(exc: Exception) -> str:
    """Never the exception text of a database error: it can carry the row."""
    if isinstance(exc, (ConfigurationError, DhmFileFormatError)):
        return str(exc)
    if isinstance(exc, SQLAlchemyError):
        diag = getattr(getattr(exc, "orig", None), "diag", None)
        constraint = getattr(diag, "constraint_name", None)
        return f"{type(exc).__name__}; constraint={constraint}"
    return type(exc).__name__


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Import a delivered CHWRR daily-flow file as a read-only reference"
    )
    parser.add_argument("--file", required=True, type=Path)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--network", default="dhm")
    parser.add_argument("--delivery-id", required=True)
    parser.add_argument("--operator", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--config", type=Path, default=os.environ.get("SAPPHIRE_CONFIG")
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_cli_logging()
    args = _parser().parse_args(argv)
    try:
        if args.config is None:
            raise ConfigurationError("Explicit deployment configuration is required")
        identity = load_deployment_identity_config(args.config)
        request = load_request(args)
        engine = create_engine_from_env()
        try:
            result = run_import(
                request,
                identity=identity,
                engine=engine,
                apply=args.apply,
                now=ensure_utc(datetime.now(UTC)),
            )
        finally:
            engine.dispose()
        log.info(
            "reference_discharge.import_result",
            mode="apply" if args.apply else "dry_run",
            **asdict(result),
        )
    except (
        SapphireError,
        DhmFileFormatError,
        ValueError,
        OSError,
        SQLAlchemyError,
    ) as exc:
        log.error("reference_discharge.import_refused", reason=_safe_reason(exc))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
