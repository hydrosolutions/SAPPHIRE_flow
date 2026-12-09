# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false
"""Import delivered CHWRR daily discharge into `reference_daily_discharge`
(Plan 545 M0b). A read-only reference for the M3 comparison: nothing is written
to `observations`, and no training, QC or forecast code reads the table."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sapphire_flow.adapters.nepal_local_day import nepal_local_date
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.services.write_principal import (
    enforce_tenant_isolation,
    resolve_run_principal,
)
from sapphire_flow.types.auth import AuditEntry
from sapphire_flow.types.enums import AuditEventType

if TYPE_CHECKING:
    from sapphire_flow.adapters.dhm_files import DailyFlowFile, DailyFlowValue
    from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig
    from sapphire_flow.protocols.reference_discharge import ReferenceDischargeStore
    from sapphire_flow.protocols.stores import AuditLogStore, StationStore, TenantStore
    from sapphire_flow.types.datetime import UtcDatetime

MAX_LABEL_LENGTH = 128
MAX_PLAUSIBLE_M3S = 100_000.0
"""No Nepali gauge approaches this; a larger value is a unit or parse error."""


@dataclass(frozen=True, kw_only=True, slots=True)
class ReferenceDischargeImportResult:
    code: str
    source_rows: int
    inserted: int
    already_present: int


@dataclass(frozen=True, kw_only=True, slots=True)
class ReferenceDischargeRequest:
    file: DailyFlowFile
    sha256: str
    source_file: str
    delivery_id: str
    tenant_code: str
    network: str
    operator: str

    def __post_init__(self) -> None:
        # Refused before any database write: a failing row constraint would make
        # PostgreSQL log the whole row, including the restricted value.
        for label, value in (
            ("delivery id", self.delivery_id),
            ("operator", self.operator),
            ("source file", self.source_file),
        ):
            if not value or value != value.strip() or len(value) > MAX_LABEL_LENGTH:
                raise ConfigurationError(
                    f"Reference discharge {label} must be non-blank, trimmed and at "
                    f"most {MAX_LABEL_LENGTH} characters"
                )
        if len(self.sha256) != 64 or self.sha256 != self.sha256.lower():
            raise ConfigurationError("Reference discharge needs a lowercase sha256")


def import_reference_discharge(
    request: ReferenceDischargeRequest,
    *,
    identity: DeploymentIdentityConfig,
    tenants: TenantStore,
    stations: StationStore,
    reference: ReferenceDischargeStore,
    audit: AuditLogStore,
    now: UtcDatetime,
) -> ReferenceDischargeImportResult:
    principal = resolve_run_principal(
        tenants,
        identity,
        tenant_code=request.tenant_code,
        operator=request.operator,
    )
    station = stations.fetch_station_by_code(request.file.station_code, request.network)
    if station is None:
        raise ConfigurationError(
            "Reference discharge import requires a registered station"
        )
    enforce_tenant_isolation(
        principal=principal,
        target_tenant_id=station.tenant_id,
        audit_log_store=None,
        event_type=AuditEventType.DELIVERY_IMPORTED,
        target_type="station",
        target_id=str(station.id),
        detail={"delivery_id": request.delivery_id},
        now=now,
    )
    values = request.file.values
    if values[-1].day >= nepal_local_date(now):
        raise ConfigurationError("Reference discharge must contain past days only")
    if any(v.discharge_m3s > MAX_PLAUSIBLE_M3S for v in values):
        raise ConfigurationError(
            "Reference discharge has an implausibly large value; nothing imported"
        )
    reference.lock_station(station.id)

    known = reference.fetch_delivery_digests(station.id, request.delivery_id)
    if known - {request.sha256}:
        raise ConfigurationError(
            "Delivery id was already imported from a different file"
        )
    stored = reference.fetch_values(station.id, values[0].day, values[-1].day)
    missing: list[DailyFlowValue] = []
    conflicts = 0
    for value in values:
        existing = stored.get(value.day)
        if existing is None:
            missing.append(value)
        elif existing[0] != value.discharge_m3s:
            conflicts += 1
    if conflicts:
        raise ConfigurationError(
            f"{conflicts} day(s) differ from the stored reference value; the table "
            "is insert-only, so nothing was imported"
        )
    result = ReferenceDischargeImportResult(
        code=station.code,
        source_rows=len(values),
        inserted=len(missing),
        already_present=len(values) - len(missing),
    )
    if known and not missing:
        return result

    if missing:
        reference.insert_values(
            station.id,
            missing,
            delivery_id=request.delivery_id,
            source_file=request.source_file,
            source_sha256=request.sha256,
            imported_by=request.operator,
            imported_at=now,
        )
        after = reference.fetch_values(station.id, values[0].day, values[-1].day)
        if any(after.get(v.day, (None,))[0] != v.discharge_m3s for v in values):
            raise ConfigurationError(
                "Reference discharge read-back differs from the file"
            )
    if not known:
        # Also for a delivery whose days were all stored already: the id stays
        # bound to this file digest under the station lock.
        reference.record_delivery(
            station.id,
            delivery_id=request.delivery_id,
            source_file=request.source_file,
            source_sha256=request.sha256,
            imported_by=request.operator,
            imported_at=now,
            rows_inserted=result.inserted,
            rows_already_present=result.already_present,
        )
    audit.append_entry(
        AuditEntry.system(  # pyright: ignore[reportUnknownMemberType]
            event_type=AuditEventType.DELIVERY_IMPORTED,
            target_type="station",
            target_id=str(station.id),
            detail={
                "command": "reference_daily_discharge",
                "delivery_id": request.delivery_id,
                "source_sha256": request.sha256,
                "source_file": request.source_file,
                "operator": request.operator,
                "code": station.code,
                "rows": result.source_rows,
                "inserted": result.inserted,
                "already_present": result.already_present,
            },
            ip_address=None,
            created_at=now,
        )
    )
    return result
