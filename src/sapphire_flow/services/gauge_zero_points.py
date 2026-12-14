# pyright: reportUnknownMemberType=false
"""Set or confirm a gauge zero point or the feed offset (gauge-link plan M2a).

Operator-run: a SYSTEM actor, with the operator handle in the audit detail. The
station column `stations.water_level_datum_masl` stays the rating datum; this
records only gauge-specific values. Nothing reads them to change an output yet."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.services.write_principal import (
    enforce_tenant_isolation,
    resolve_run_principal,
)
from sapphire_flow.types.auth import AuditEntry
from sapphire_flow.types.enums import AuditEventType
from sapphire_flow.types.gauge_link import (
    DatumStatus,
    GaugeKind,
    GaugeZeroPoint,
)

if TYPE_CHECKING:
    from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig
    from sapphire_flow.protocols.gauge_link import GaugeLinkStore, GaugeLinkWriter
    from sapphire_flow.protocols.stores import AuditLogStore, StationStore, TenantStore
    from sapphire_flow.types.datetime import UtcDatetime

MAX_FEED_OFFSET_M = 1.0
_DATUM_TOLERANCE_M = 1e-9


@dataclass(frozen=True, kw_only=True, slots=True)
class GaugeZeroPointContext:
    identity: DeploymentIdentityConfig
    tenant_code: str
    network: str
    station_code: str
    operator: str
    now: UtcDatetime


@dataclass(frozen=True, kw_only=True, slots=True)
class ZeroPointRequest:
    """What to set; a field left None keeps the stored value (a new row starts
    `assumed` with the other values unknown)."""

    gauge_kind: GaugeKind
    zero_point_masl: float | None = None
    datum_status: DatumStatus | None = None
    feed_offset_m: float | None = None
    note: str | None = None

    def __post_init__(self) -> None:
        for name in ("zero_point_masl", "feed_offset_m"):
            value = getattr(self, name)
            if value is not None and not math.isfinite(value):
                raise ValueError(f"{name} must be finite")
        if self.feed_offset_m is not None:
            if self.gauge_kind != "automatic":
                raise ValueError("a feed offset belongs to the automatic gauge only")
            if abs(self.feed_offset_m) > MAX_FEED_OFFSET_M:
                raise ValueError(f"|feed offset| must be at most {MAX_FEED_OFFSET_M}")
        if self.note is not None and not self.note.strip():
            raise ValueError("note must not be blank")
        if (
            self.zero_point_masl is None
            and self.datum_status is None
            and self.feed_offset_m is None
        ):
            raise ValueError("nothing to set")


@dataclass(frozen=True, kw_only=True, slots=True)
class ZeroPointChange:
    station_code: str
    old: GaugeZeroPoint | None
    new: GaugeZeroPoint
    creates_location: bool
    applied: bool


def _values(point: GaugeZeroPoint | None) -> dict[str, object] | None:
    if point is None:
        return None
    return {
        "zero_point_masl": point.zero_point_masl,
        "datum_status": point.datum_status,
        "feed_offset_m": point.feed_offset_m,
    }


def _merged(old: GaugeZeroPoint | None, request: ZeroPointRequest) -> GaugeZeroPoint:
    base = old or GaugeZeroPoint(
        gauge_kind=request.gauge_kind,
        zero_point_masl=None,
        datum_status="assumed",
        feed_offset_m=None,
    )
    return replace(
        base,
        zero_point_masl=(
            base.zero_point_masl
            if request.zero_point_masl is None
            else request.zero_point_masl
        ),
        datum_status=request.datum_status or base.datum_status,
        feed_offset_m=(
            base.feed_offset_m
            if request.feed_offset_m is None
            else request.feed_offset_m
        ),
    )


def _check_rules(
    new: GaugeZeroPoint, request: ZeroPointRequest, station_datum: float | None
) -> None:
    if new.datum_status == "confirmed" and new.zero_point_masl is None:
        raise ConfigurationError("a confirmed row needs a zero point")
    differs_from_datum = new.zero_point_masl is not None and (
        station_datum is None
        or not math.isfinite(station_datum)
        or abs(new.zero_point_masl - station_datum) > _DATUM_TOLERANCE_M
    )
    if (
        new.gauge_kind == "automatic"
        and new.datum_status == "confirmed"
        and differs_from_datum
        and request.note is None
        and (request.zero_point_masl is not None or request.datum_status is not None)
    ):
        raise ConfigurationError(
            "confirming an automatic zero point that differs from the station "
            "datum needs --note (the hydrologist's written instruction)"
        )


def set_zero_point(
    ctx: GaugeZeroPointContext,
    *,
    tenants: TenantStore,
    stations: StationStore,
    reader: GaugeLinkStore,
    writer: GaugeLinkWriter,
    audit: AuditLogStore,
    request: ZeroPointRequest,
    apply: bool,
) -> ZeroPointChange:
    """Validate, then (only when `apply`) write the row and one audit row."""
    if not ctx.operator.strip():
        raise ConfigurationError("a non-empty operator handle is required")
    principal = resolve_run_principal(
        tenants, ctx.identity, tenant_code=ctx.tenant_code, operator=ctx.operator
    )
    station = stations.fetch_station_by_code(ctx.station_code, ctx.network)
    if station is None:
        raise ConfigurationError("A zero point requires a registered station")
    enforce_tenant_isolation(
        principal=principal,
        target_tenant_id=station.tenant_id,
        audit_log_store=None,
        event_type=AuditEventType.GAUGE_ZERO_POINT_SET,
        target_type="station",
        target_id=str(station.id),
        detail={},
        now=ctx.now,
    )
    writer.lock_station(station.id)
    link = reader.fetch_for_station(station.id)
    old = None if link is None else getattr(link, request.gauge_kind)
    new = _merged(old, request)
    _check_rules(new, request, station.water_level_datum_masl)
    change = ZeroPointChange(
        station_code=ctx.station_code,
        old=old,
        new=new,
        creates_location=link is None,
        applied=apply,
    )
    if not apply:
        return change
    location_id = (
        writer.create_location(tenant_id=station.tenant_id, station_id=station.id)
        if link is None
        else link.location_id
    )
    write = writer.insert_zero_point if old is None else writer.update_zero_point
    write(
        location_id,
        new,
        note=request.note,
        updated_by=ctx.operator,
        updated_at=ctx.now,
    )
    audit.append_entry(
        AuditEntry.system(
            event_type=AuditEventType.GAUGE_ZERO_POINT_SET,
            target_type="station",
            target_id=str(station.id),
            detail={
                "operator": ctx.operator,
                "station_code": ctx.station_code,
                "gauge_kind": request.gauge_kind,
                "old": _values(old),
                "new": _values(new),
                "note": request.note,
            },
            ip_address=None,
            created_at=ctx.now,
        )
    )
    return change
