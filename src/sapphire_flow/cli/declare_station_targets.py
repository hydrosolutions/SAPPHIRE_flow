"""Declare the forecast target of an ONBOARDING station.

``python -m sapphire_flow.cli.declare_station_targets --tenant T --network N
--code C --target discharge|water_level --operator O [--apply]``. Dry run by
default; ``--apply`` writes ``forecast_targets`` and one
``STATION_TARGETS_DECLARED`` audit row in one transaction. It never changes the
station status: activation stays ``promote_station``. Exit codes: 0 ok
(including no change), 2 usage, 3 refused.
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import structlog
from sqlalchemy.exc import SQLAlchemyError

from sapphire_flow.config.deployment_identity import load_deployment_identity_config
from sapphire_flow.db.engine import create_engine_from_env
from sapphire_flow.exceptions import ConfigurationError, TenantIsolationError
from sapphire_flow.logging import configure_cli_logging
from sapphire_flow.services.station_promotion import PROMOTION_TARGETS
from sapphire_flow.services.write_principal import (
    TENANT_REFUSAL_FOR_CLI,
    enforce_tenant_isolation,
    resolve_run_principal,
)
from sapphire_flow.store.audit_log_store import PgAuditLogStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.tenant_store import PgTenantStore
from sapphire_flow.types.auth import AuditEntry
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import AuditEventType, StationStatus

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig
    from sapphire_flow.protocols.stores import AuditLogStore, StationStore, TenantStore
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.station import StationConfig

log = structlog.get_logger(__name__)

EXIT_OK, EXIT_USAGE, EXIT_REFUSED = 0, 2, 3


def _out(text: str) -> None:
    sys.stdout.write(text + "\n")


def _refusal(station: StationConfig, target: str) -> str | None:
    if station.station_status is not StationStatus.ONBOARDING:
        return (
            f"status is {station.station_status.value}; targets are declared only "
            "while onboarding"
        )
    measured = station.measured_parameters
    derivable = target == "discharge" and "water_level" in measured
    if target not in measured and not derivable:
        return (
            f"{target!r} is neither measured ({sorted(measured)}) nor derivable "
            "from a measured water_level"
        )
    return None


def _sorted(targets: frozenset[str] | None) -> list[str] | None:
    return None if targets is None else sorted(targets)


def run_declare(
    args: argparse.Namespace,
    *,
    identity: DeploymentIdentityConfig,
    tenants: TenantStore,
    stations: StationStore,
    audit: AuditLogStore,
    clock: Callable[[], UtcDatetime],
) -> int:
    station = stations.fetch_station_by_code(args.code, args.network)
    if station is None:
        log.error("declare_station_targets_invalid", code=args.code)
        _out(f"no station ({args.code!r}, {args.network!r})")
        return EXIT_USAGE
    try:
        principal = resolve_run_principal(
            tenants, identity, tenant_code=args.tenant, operator=args.operator
        )
        enforce_tenant_isolation(
            principal=principal,
            target_tenant_id=station.tenant_id,
            audit_log_store=audit,
            event_type=AuditEventType.STATION_TARGETS_DECLARED,
            target_type="station",
            target_id=str(station.id),
            detail={"code": station.code, "target": args.target},
            now=clock(),
        )
    except TenantIsolationError as exc:
        log.error("declare_station_targets_refused", error=str(exc))
        _out(f"REFUSED: {TENANT_REFUSAL_FOR_CLI}")
        return EXIT_REFUSED
    except ConfigurationError as exc:
        log.error("declare_station_targets_invalid", error=str(exc))
        return EXIT_USAGE
    header = f"  station {station.code} ({station.network}) [{station.id}]"
    reason = _refusal(station, args.target)
    if reason is not None:
        _out(f"REFUSED\n{header}\n  {reason}")
        return EXIT_REFUSED
    new = frozenset({args.target})
    if station.forecast_targets == new:
        _out(f"NO CHANGE\n{header}\n  forecast_targets already {{{args.target!r}}}")
        return EXIT_OK
    previous = _sorted(station.forecast_targets)
    if not args.apply:
        _out(
            f"DRY RUN (nothing written)\n{header}\n"
            f"  would set forecast_targets {previous} -> [{args.target!r}]\n"
            "\nRe-run with --apply to write."
        )
        return EXIT_OK
    now = clock()
    stations.update_station(replace(station, forecast_targets=new, updated_at=now))
    audit.append_entry(
        AuditEntry.system(  # pyright: ignore[reportUnknownMemberType]
            event_type=AuditEventType.STATION_TARGETS_DECLARED,
            target_type="station",
            target_id=str(station.id),
            detail={
                "code": station.code,
                "network": station.network,
                "previous_targets": previous,
                "targets": _sorted(new),
                "operator": principal.id,
            },
            ip_address=None,
            created_at=now,
        )
    )
    _out(f"APPLIED\n{header}\n  forecast_targets {previous} -> [{args.target!r}]")
    return EXIT_OK


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Declare the forecast target of an onboarding station. "
        "Dry run unless --apply."
    )
    parser.add_argument("--config", default=None, help="overrides SAPPHIRE_CONFIG")
    parser.add_argument("--tenant", required=True, metavar="CODE")
    parser.add_argument("--network", required=True)
    parser.add_argument("--code", required=True)
    parser.add_argument("--target", required=True, choices=PROMOTION_TARGETS)
    parser.add_argument("--operator", required=True)
    parser.add_argument("--apply", action="store_true")
    return parser


def _config_path(override: str | None) -> str:
    path = override or os.environ.get("SAPPHIRE_CONFIG")
    if not path:
        raise ConfigurationError("SAPPHIRE_CONFIG is not set (or pass --config)")
    return path


def main(argv: Sequence[str] | None = None) -> int:
    configure_cli_logging()
    try:
        args = _build_parser().parse_args(list(sys.argv[1:] if argv is None else argv))
        config_path = _config_path(args.config)
        os.environ["SAPPHIRE_CONFIG"] = config_path
        identity = load_deployment_identity_config(config_path)
        with create_engine_from_env().begin() as conn:
            return run_declare(
                args,
                identity=identity,
                tenants=PgTenantStore(conn),
                stations=PgStationStore(conn),
                audit=PgAuditLogStore(conn),
                clock=lambda: ensure_utc(datetime.now(UTC)),
            )
    except ConfigurationError as exc:
        log.error("declare_station_targets_invalid", error=str(exc))
        return EXIT_USAGE
    except SQLAlchemyError as exc:
        log.error("declare_station_targets_failed", cause=type(exc).__name__)
        return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
