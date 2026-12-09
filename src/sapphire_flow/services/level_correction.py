# pyright: reportUnknownMemberType=false
"""Add, end and change level-correction records (Plan 545 M1).

Operator-run (developer and test CLI): a SYSTEM actor, with the operator handle in
the audit detail. `requested_by` on a record is free text, NOT a verified person.
Nothing here applies a record."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.services.write_principal import (
    enforce_tenant_isolation,
    resolve_run_principal,
)
from sapphire_flow.types.auth import AuditEntry
from sapphire_flow.types.enums import AuditEventType

if TYPE_CHECKING:
    from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig
    from sapphire_flow.protocols.level_correction import LevelCorrectionStore
    from sapphire_flow.protocols.stores import AuditLogStore, StationStore, TenantStore
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import LevelCorrectionId
    from sapphire_flow.types.level_correction import LevelCorrection
    from sapphire_flow.types.station import StationConfig


@dataclass(frozen=True, kw_only=True, slots=True)
class LevelCorrectionContext:
    identity: DeploymentIdentityConfig
    tenant_code: str
    network: str
    station_code: str
    operator: str
    now: UtcDatetime


def _require_operator(operator: str) -> None:
    if not operator.strip():
        raise ConfigurationError("a non-empty operator handle is required")


def _guarded_station(
    ctx: LevelCorrectionContext,
    tenants: TenantStore,
    stations: StationStore,
    store: LevelCorrectionStore,
) -> StationConfig:
    _require_operator(ctx.operator)
    principal = resolve_run_principal(
        tenants, ctx.identity, tenant_code=ctx.tenant_code, operator=ctx.operator
    )
    station = stations.fetch_station_by_code(ctx.station_code, ctx.network)
    if station is None:
        raise ConfigurationError("Level correction requires a registered station")
    enforce_tenant_isolation(
        principal=principal,
        target_tenant_id=station.tenant_id,
        audit_log_store=None,
        event_type=AuditEventType.LEVEL_CORRECTION_ADDED,
        target_type="station",
        target_id=str(station.id),
        detail={},
        now=ctx.now,
    )
    store.lock_station(station.id)
    return station


def _audit(
    audit: AuditLogStore,
    ctx: LevelCorrectionContext,
    event: AuditEventType,
    record: LevelCorrection,
    detail: dict[str, str],
) -> None:
    audit.append_entry(
        AuditEntry.system(
            event_type=event,
            target_type="level_correction",
            target_id=str(record.id),
            detail={
                "operator": ctx.operator,
                "station_id": str(record.station_id),
                "station_code": ctx.station_code,
                "method": record.method,
                "basis": record.basis,
                "valid_from": record.valid_from.isoformat(),
                **detail,
            },
            ip_address=None,
            created_at=ctx.now,
        )
    )


def _add(
    ctx: LevelCorrectionContext,
    store: LevelCorrectionStore,
    audit: AuditLogStore,
    record: LevelCorrection,
) -> None:
    store.add(record)
    _audit(
        audit,
        ctx,
        AuditEventType.LEVEL_CORRECTION_ADDED,
        record,
        {
            "requested_by": record.requested_by,
            "requested_by_verified": "false",
            "reason": record.reason,
        },
    )


def _end(
    ctx: LevelCorrectionContext,
    store: LevelCorrectionStore,
    audit: AuditLogStore,
    record_id: LevelCorrectionId,
    *,
    valid_to: UtcDatetime,
    reason: str,
) -> None:
    record = store.fetch(record_id)
    if record is None:
        raise ConfigurationError("Unknown level correction")
    store.end(
        record_id,
        valid_to=valid_to,
        ended_by=ctx.operator,
        ended_at=ctx.now,
        end_reason=reason,
    )
    _audit(
        audit,
        ctx,
        AuditEventType.LEVEL_CORRECTION_ENDED,
        record,
        {"valid_to": valid_to.isoformat(), "reason": reason},
    )


def add_level_correction(
    ctx: LevelCorrectionContext,
    *,
    tenants: TenantStore,
    stations: StationStore,
    store: LevelCorrectionStore,
    audit: AuditLogStore,
    record: LevelCorrection,
) -> None:
    station = _guarded_station(ctx, tenants, stations, store)
    if record.station_id != station.id:
        raise ConfigurationError("The record belongs to a different station")
    _add(ctx, store, audit, record)


def end_level_correction(
    ctx: LevelCorrectionContext,
    *,
    tenants: TenantStore,
    stations: StationStore,
    store: LevelCorrectionStore,
    audit: AuditLogStore,
    record_id: LevelCorrectionId,
    valid_to: UtcDatetime,
    reason: str,
) -> None:
    station = _guarded_station(ctx, tenants, stations, store)
    record = store.fetch(record_id)
    if record is None or record.station_id != station.id:
        raise ConfigurationError("Unknown level correction for this station")
    _end(ctx, store, audit, record_id, valid_to=valid_to, reason=reason)


def change_level_correction(
    ctx: LevelCorrectionContext,
    *,
    tenants: TenantStore,
    stations: StationStore,
    store: LevelCorrectionStore,
    audit: AuditLogStore,
    ending: LevelCorrectionId,
    replacement: LevelCorrection,
) -> None:
    """End `ending` where `replacement` begins, then add it: one transaction
    (the caller's), one station lock."""
    station = _guarded_station(ctx, tenants, stations, store)
    old = store.fetch(ending)
    if old is None or old.station_id != station.id:
        raise ConfigurationError("Unknown level correction for this station")
    if replacement.station_id != station.id:
        raise ConfigurationError("The record belongs to a different station")
    _end(
        ctx,
        store,
        audit,
        ending,
        valid_to=replacement.valid_from,
        reason=f"changed: {replacement.reason}",
    )
    _add(ctx, store, audit, replacement)
