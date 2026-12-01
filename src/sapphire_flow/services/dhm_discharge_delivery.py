from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Literal

from sapphire_flow.adapters.nepal_local_day import nepal_day_start, nepal_local_date
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.services.qc import Stage1QualityChecker, resolve_selection
from sapphire_flow.services.qc_datum import obs_qc_rule_version
from sapphire_flow.services.write_principal import (
    enforce_tenant_isolation,
    resolve_run_principal,
)
from sapphire_flow.types.auth import AuditEntry
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.dhm_delivery import (
    OCTOBER_DELIVERY_ID,
    OCTOBER_DISCHARGE_CODES,
)
from sapphire_flow.types.domain import aggregate_qc_status
from sapphire_flow.types.enums import AuditEventType, ObservationSource, QcStatus
from sapphire_flow.types.observation import RawObservation

if TYPE_CHECKING:
    from sapphire_flow.adapters.dhm_files import DailyFlowFile
    from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig
    from sapphire_flow.protocols.stores import (
        AuditLogStore,
        ObservationStore,
        StationStore,
        TenantStore,
    )
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.domain import QcRuleSet, StationQcOverride
    from sapphire_flow.types.observation import Observation


@dataclass(frozen=True, kw_only=True, slots=True)
class DischargeDeliveryFile:
    source: DailyFlowFile
    sha256: str

    def __post_init__(self) -> None:
        if self.source.station_code not in OCTOBER_DISCHARGE_CODES:
            raise ConfigurationError("Station outside October discharge scope")
        if len(self.sha256) != 64 or any(
            c not in "0123456789abcdef" for c in self.sha256
        ):
            raise ConfigurationError("Invalid delivery content digest")


@dataclass(frozen=True, kw_only=True, slots=True)
class DischargeImportResult:
    code: str
    source_rows: int
    inserted: int
    qc_counts: dict[str, int]
    range_qc_basis: Literal["station_override", "network_defaults"]
    qc_rules: tuple[dict[str, object], ...]
    skipped_rule_ids: tuple[str, ...]
    isolated_days: int


def daily_segments(rows: list[Observation]) -> list[list[Observation]]:
    segments: list[list[Observation]] = []
    for row in sorted(rows, key=lambda item: item.timestamp):
        if (
            not segments
            or (
                nepal_local_date(row.timestamp)
                - nepal_local_date(segments[-1][-1].timestamp)
            ).days
            != 1
        ):
            segments.append([])
        segments[-1].append(row)
    return segments


def import_discharge_file(
    file: DischargeDeliveryFile,
    *,
    identity: DeploymentIdentityConfig,
    tenants: TenantStore,
    stations: StationStore,
    observations: ObservationStore,
    audit: AuditLogStore,
    rules: QcRuleSet,
    overrides: list[StationQcOverride],
    now: UtcDatetime,
) -> DischargeImportResult:
    if identity.global_admin or identity.writable_tenants != frozenset({"chwrr"}):
        raise ConfigurationError("Discharge import requires CHWRR-only identity")
    station = stations.fetch_station_by_code(file.source.station_code, "dhm")
    if station is None:
        raise ConfigurationError("Discharge import requires an existing DHM station")
    principal = resolve_run_principal(tenants, identity, tenant_code="chwrr")
    enforce_tenant_isolation(
        principal=principal,
        target_tenant_id=station.tenant_id,
        audit_log_store=None,
        event_type=AuditEventType.DELIVERY_IMPORTED,
        target_type="station",
        target_id=str(station.id),
        detail={"delivery_id": OCTOBER_DELIVERY_ID},
        now=now,
    )
    tenants.lock_tenant(station.tenant_id)
    daily_rules = rules.rules_for("discharge", timedelta(days=1), network="dhm")
    if not any(rule.rule_id == "range_check" for rule in daily_rules):
        raise ConfigurationError("Configured daily discharge range QC is required")
    raws = [
        RawObservation(
            station_id=station.id,
            timestamp=nepal_day_start(value.day),
            parameter="discharge",
            value=value.discharge_m3s,
            source=ObservationSource.MANUAL_IMPORT,
            delivery_id=OCTOBER_DELIVERY_ID,
        )
        for value in file.source.values
    ]
    if not raws or raws[-1].timestamp >= now:
        raise ConfigurationError("Discharge delivery must contain historical values")
    existing = observations.fetch_observations(
        station.id,
        "discharge",
        raws[0].timestamp,
        ensure_utc(raws[-1].timestamp + timedelta(microseconds=1)),
    )
    requested_times = {raw.timestamp for raw in raws}
    if any(
        row.timestamp in requested_times
        and row.source is not ObservationSource.MANUAL_IMPORT
        for row in existing
    ):
        raise ConfigurationError("Other discharge source overlaps delivered days")
    by_time = {row.timestamp: row for row in existing}
    missing: list[RawObservation] = []
    for raw in raws:
        previous = by_time.get(raw.timestamp)
        if previous is None:
            missing.append(raw)
        elif (
            previous.delivery_id != OCTOBER_DELIVERY_ID
            or previous.value != raw.value
            or previous.rating_curve_id is not None
            or previous.rating_curve_correction_version is not None
        ):
            raise ConfigurationError(
                "Delivery collides with retained discharge evidence"
            )
    observations.store_raw_observations(missing)
    retained = observations.fetch_delivery_observations(
        OCTOBER_DELIVERY_ID, [station.id]
    )
    expected = {raw.timestamp: raw.value for raw in raws}
    if len(retained) != len(raws) or any(
        row.parameter != "discharge"
        or row.source is not ObservationSource.MANUAL_IMPORT
        or row.rating_curve_id is not None
        or row.rating_curve_correction_version is not None
        or row.timestamp not in expected
        or row.value != expected[row.timestamp]
        for row in retained
    ):
        raise ConfigurationError(
            "Discharge import read-back differs from original file"
        )
    changed = len(missing)
    network_map = {station.id: "dhm"}
    skipped = frozenset({"gross_outlier"})
    checker = Stage1QualityChecker()
    segments = daily_segments(retained)
    for segment in segments:
        runnable = (
            resolve_selection(
                segment, rules, station_networks=network_map, skipped_rule_ids=skipped
            )[(station.id, "discharge")][1]
            > 0
        )
        flags = checker.check(
            segment,
            rules,
            overrides,
            [],
            station_networks=network_map,
            skipped_rule_ids=skipped,
        )
        for row in segment:
            if row.qc_status is not QcStatus.RAW:
                continue
            status = (
                aggregate_qc_status(flags[row.id])
                if runnable
                else QcStatus.QC_UNCHECKED
            )
            if not observations.update_delivery_qc(
                row.id,
                OCTOBER_DELIVERY_ID,
                status,
                flags[row.id],
                obs_qc_rule_version("discharge", None),
            ):
                raise ConfigurationError("Discharge changed during scoped QC")
            changed += 1
    verified = observations.fetch_delivery_observations(
        OCTOBER_DELIVERY_ID, [station.id]
    )
    counts = dict(Counter(row.qc_status.value for row in verified))
    if len(verified) != len(raws) or counts.get(QcStatus.RAW.value, 0):
        raise ConfigurationError("Discharge QC read-back is incomplete")
    ceiling = any(
        override.station_id == station.id
        and override.rule_id == "range_check"
        and override.parameter == "discharge"
        for override in overrides
    )
    rule_evidence: tuple[dict[str, object], ...] = tuple(
        {
            "rule_id": rule.rule_id,
            "version": rule.rule_version,
            "time_step_seconds": int(rule.time_step.total_seconds()),
            "network": rule.network,
            "thresholds": {
                **rule.thresholds,
                **{
                    key: value
                    for override in overrides
                    if override.station_id == station.id
                    and override.rule_id == rule.rule_id
                    and override.parameter == "discharge"
                    and override.time_step == rule.time_step
                    for key, value in override.thresholds.items()
                },
            },
        }
        for rule in daily_rules
        if rule.rule_id not in skipped
    )
    isolated_days = sum(len(segment) == 1 for segment in segments)
    if changed:
        audit.append_entry(
            AuditEntry.system(  # pyright: ignore[reportUnknownMemberType]
                event_type=AuditEventType.DELIVERY_IMPORTED,
                target_type="station",
                target_id=str(station.id),
                detail={
                    "delivery_id": OCTOBER_DELIVERY_ID,
                    "source_sha256": file.sha256,
                    "operator": principal.id,
                    "code": station.code,
                    "rows": len(raws),
                    "inserted": len(missing),
                    "qc_counts": counts,
                    "range_qc_basis": "station_override"
                    if ceiling
                    else "network_defaults",
                    "skipped_rule_ids": sorted(skipped),
                    "qc_rules": rule_evidence,
                    "isolated_days": isolated_days,
                },
                ip_address=None,
                created_at=now,
            )
        )
    return DischargeImportResult(
        code=station.code,
        source_rows=len(raws),
        inserted=len(missing),
        qc_counts=counts,
        range_qc_basis="station_override" if ceiling else "network_defaults",
        qc_rules=rule_evidence,
        skipped_rule_ids=tuple(sorted(skipped)),
        isolated_days=isolated_days,
    )
