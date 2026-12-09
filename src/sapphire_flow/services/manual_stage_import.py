# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false
"""Import a delivered manual staff-gauge stage file into `manual_stage_readings`
(Plan 545 M0). No stage transformation; nothing is written to `observations`."""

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
    from sapphire_flow.adapters.dhm_files import StaffGaugeFile, StaffGaugeReading
    from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig
    from sapphire_flow.protocols.manual_stage import ManualStageStore
    from sapphire_flow.protocols.stores import (
        AuditLogStore,
        RatingCurveStore,
        StationStore,
        TenantStore,
    )
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import StationId
    from sapphire_flow.types.manual_stage import StageReference

MAX_LABEL_LENGTH = 128
STAGE_MARGIN_M = 2.0
"""A stage may lie this far outside the station's rating-table stage span."""


@dataclass(frozen=True, kw_only=True, slots=True)
class ManualStageImportResult:
    code: str
    source_rows: int
    inserted: int
    superseded: int
    replayed: int
    redundant: int


@dataclass(frozen=True, kw_only=True, slots=True)
class ManualStageRequest:
    file: StaffGaugeFile
    sha256: str
    source_file: str
    delivery_id: str
    stage_reference: StageReference
    supersede: bool
    tenant_code: str
    network: str
    operator: str

    def __post_init__(self) -> None:
        # Refused before any database write: a failing row constraint would make
        # PostgreSQL log the whole row, including the restricted stage value.
        for label, value in (
            ("delivery id", self.delivery_id),
            ("operator", self.operator),
            ("source file", self.source_file),
        ):
            if not value or value != value.strip() or len(value) > MAX_LABEL_LENGTH:
                raise ConfigurationError(
                    f"Manual stage {label} must be non-blank, trimmed and at most "
                    f"{MAX_LABEL_LENGTH} characters"
                )


def _rating_stage_span(
    ratings: RatingCurveStore, station_id: StationId
) -> tuple[float, float]:
    levels = [
        float(point["water_level"])
        for curve in ratings.fetch_all_curves_for_station(station_id)
        for point in curve.points
    ]
    if not levels:
        raise ConfigurationError(
            "Stage plausibility needs the station's rating tables; import them first"
        )
    return min(levels), max(levels)


def import_manual_stage(
    request: ManualStageRequest,
    *,
    identity: DeploymentIdentityConfig,
    tenants: TenantStore,
    stations: StationStore,
    ratings: RatingCurveStore,
    manual: ManualStageStore,
    audit: AuditLogStore,
    now: UtcDatetime,
) -> ManualStageImportResult:
    principal = resolve_run_principal(
        tenants,
        identity,
        tenant_code=request.tenant_code,
        operator=request.operator,
    )
    station = stations.fetch_station_by_code(request.file.station_code, request.network)
    if station is None:
        raise ConfigurationError("Manual stage import requires a registered station")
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
    manual.lock_station(station.id)

    readings = request.file.readings
    own = manual.fetch_delivery_values(station.id, request.delivery_id)
    if own:
        # A delivery id is immutable: only an exact replay is accepted, judged
        # against this delivery's own history and never against the current row.
        if own.keys() != {r.timestamp for r in readings} or any(
            own[r.timestamp] != r.stage_m for r in readings
        ):
            raise ConfigurationError(
                "Delivery id was already imported with different content"
            )
        if manual.fetch_delivery_stage_references(station.id, request.delivery_id) != {
            request.stage_reference
        }:
            raise ConfigurationError(
                "Delivery id was already imported with a different stage reference"
            )
        return ManualStageImportResult(
            code=station.code,
            source_rows=len(readings),
            inserted=0,
            superseded=0,
            replayed=len(readings),
            redundant=0,
        )

    current = manual.fetch_current_values(
        station.id, readings[0].timestamp, readings[-1].timestamp
    )
    to_insert: list[StaffGaugeReading] = []
    to_supersede: list[StaffGaugeReading] = []
    redundant: dict[UtcDatetime, str] = {}
    conflicts = 0
    for reading in readings:
        existing = current.get(reading.timestamp)
        if existing is None:
            to_insert.append(reading)
        elif existing[0] == reading.stage_m:
            redundant[reading.timestamp] = existing[1]
        elif request.supersede:
            to_supersede.append(reading)
            to_insert.append(reading)
        else:
            conflicts += 1
    if conflicts:
        raise ConfigurationError(
            f"{conflicts} reading(s) differ from the current stored value; "
            "re-run with --supersede to replace them (old rows are kept)"
        )

    low, high = _rating_stage_span(ratings, station.id)
    implausible = [
        r
        for r in readings
        if not (low - STAGE_MARGIN_M <= r.stage_m <= high + STAGE_MARGIN_M)
    ]
    if implausible:
        raise ConfigurationError(
            f"{len(implausible)} stage reading(s) lie outside the plausible range "
            "for the station's rating; nothing imported"
        )
    if readings[-1].timestamp >= now:
        raise ConfigurationError("Manual stage delivery must contain past readings")

    if to_supersede:
        manual.supersede_current(
            station.id,
            [r.timestamp for r in to_supersede],
            superseded_by_delivery_id=request.delivery_id,
            superseded_at=now,
        )
    manual.insert_readings(
        station.id,
        readings,
        delivery_id=request.delivery_id,
        source_file=request.source_file,
        stage_reference=request.stage_reference,
        imported_by=request.operator,
        imported_at=now,
        history_only=redundant,
    )
    stored = manual.fetch_delivery_values(station.id, request.delivery_id)
    if any(stored.get(r.timestamp) != r.stage_m for r in readings):
        raise ConfigurationError("Manual stage read-back differs from the file")
    result = ManualStageImportResult(
        code=station.code,
        source_rows=len(readings),
        inserted=len(to_insert),
        superseded=len(to_supersede),
        replayed=0,
        redundant=len(redundant),
    )
    audit.append_entry(
        AuditEntry.system(  # pyright: ignore[reportUnknownMemberType]
            event_type=AuditEventType.DELIVERY_IMPORTED,
            target_type="station",
            target_id=str(station.id),
            detail={
                "command": "manual_stage",
                "delivery_id": request.delivery_id,
                "source_sha256": request.sha256,
                "source_file": request.source_file,
                "stage_reference": request.stage_reference,
                "operator": request.operator,
                "code": station.code,
                "rows": result.source_rows,
                "inserted": result.inserted,
                "superseded": result.superseded,
                "redundant": result.redundant,
            },
            ip_address=None,
            created_at=now,
        )
    )
    return result
