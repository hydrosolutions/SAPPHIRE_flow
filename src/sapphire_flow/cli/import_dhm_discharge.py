from __future__ import annotations

import argparse
import hashlib
import os
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import sqlalchemy as sa
import structlog
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from sapphire_flow.adapters.dhm_files import parse_daily_flow
from sapphire_flow.config.deployment_identity import load_deployment_identity_config
from sapphire_flow.config.qc_rules import load_qc_rules
from sapphire_flow.db.engine import create_engine_from_env
from sapphire_flow.exceptions import ConfigurationError, SapphireError
from sapphire_flow.logging import configure_cli_logging
from sapphire_flow.services.dhm_discharge_delivery import (
    DischargeDeliveryFile,
    import_discharge_file,
)
from sapphire_flow.services.station_qc_overrides import resolve_configured_station_qc
from sapphire_flow.store.audit_log_store import PgAuditLogStore
from sapphire_flow.store.observation_store import PgObservationStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.tenant_store import PgTenantStore
from sapphire_flow.types.datetime import ensure_utc

log = structlog.get_logger(__name__)


class _FileInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    station_code: str
    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class _ManifestInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tenant: Literal["chwrr"]
    network: Literal["dhm"]
    delivery_id: Literal["dhm-barkhk-2026-10-04"]
    files: list[_FileInput] = Field(min_length=1, max_length=15)


def _outside_checkout(path: Path) -> None:
    if any((parent / ".git").exists() for parent in path.parents):
        raise ConfigurationError("Restricted delivery files must be outside checkout")


def load_manifest(path: Path) -> tuple[DischargeDeliveryFile, ...]:
    path = path.resolve(strict=True)
    _outside_checkout(path)
    if path.stat().st_size > 65536:
        raise ConfigurationError("Discharge manifest exceeds 64 KiB")
    manifest = _ManifestInput.model_validate_json(path.read_bytes())
    codes = [entry.station_code for entry in manifest.files]
    if len(set(codes)) != len(codes):
        raise ConfigurationError("Duplicate station in discharge manifest")
    files: list[DischargeDeliveryFile] = []
    for entry in manifest.files:
        source_path = (path.parent / entry.path).resolve(strict=True)
        _outside_checkout(source_path)
        if source_path.stat().st_size > 4 * 1024 * 1024:
            raise ConfigurationError("Discharge source exceeds 4 MiB")
        content = source_path.read_bytes()
        if hashlib.sha256(content).hexdigest() != entry.sha256:
            raise ConfigurationError("Discharge source digest mismatch")
        source = parse_daily_flow(content.decode("utf-8-sig"))
        if source.station_code != entry.station_code:
            raise ConfigurationError("Discharge source station does not match manifest")
        files.append(DischargeDeliveryFile(source=source, sha256=entry.sha256))
    return tuple(files)


def main(argv: list[str] | None = None) -> int:
    configure_cli_logging()
    parser = argparse.ArgumentParser(
        description="Append the October DHM discharge delivery"
    )
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument(
        "--config", type=Path, default=os.environ.get("SAPPHIRE_CONFIG")
    )
    parser.add_argument("--station-code", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.config is None:
            raise ConfigurationError("Explicit deployment configuration is required")
        os.environ["SAPPHIRE_CONFIG"] = str(args.config)
        identity = load_deployment_identity_config(args.config)
        rules = load_qc_rules(args.config)
        files = load_manifest(args.manifest)
        selected = [
            file for file in files if file.source.station_code == args.station_code
        ]
        if len(selected) != 1:
            raise ConfigurationError("Requested station missing from manifest")
        engine = create_engine_from_env()
        with engine.connect() as conn, conn.begin() as transaction:
            if (
                conn.execute(sa.text("SELECT session_user")).scalar_one()
                != "sapphire_operator"
            ):
                raise ConfigurationError(
                    "Discharge import requires the limited operator role"
                )
            conn.execute(sa.text("SET LOCAL lock_timeout = '10s'"))
            tenants = PgTenantStore(conn)
            stations = PgStationStore(conn)
            station = stations.fetch_station_by_code(args.station_code, "dhm")
            if station is None:
                raise ConfigurationError("Requested DHM station is not registered")
            resolution = resolve_configured_station_qc([station], rules, tenants)
            if any(
                key == ("dhm", station.code)
                for key in (
                    *resolution.rejected_station_keys,
                    *resolution.not_applicable_station_keys,
                    *resolution.pending_station_keys,
                )
            ):
                raise ConfigurationError("Station QC overrides were rejected")
            result = import_discharge_file(
                selected[0],
                identity=identity,
                tenants=tenants,
                stations=stations,
                observations=PgObservationStore(conn),
                audit=PgAuditLogStore(conn),
                rules=rules,
                overrides=list(resolution.overrides),
                now=ensure_utc(datetime.now(UTC)),
            )
            if not args.apply:
                transaction.rollback()
            log.info(
                "dhm_discharge.import_result",
                mode="apply" if args.apply else "dry_run",
                **asdict(result),
            )
        engine.dispose()
    except (
        SapphireError,
        ValueError,
        OSError,
        ValidationError,
        SQLAlchemyError,
    ) as exc:
        log.error("dhm_discharge.import_refused", cause=type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
