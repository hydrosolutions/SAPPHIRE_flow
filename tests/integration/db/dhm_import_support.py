"""Shared helpers for the Plan 510 real-Postgres tests: the three DHM import
commands driven through their service functions on any connection."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from sapphire_flow.adapters.dhm_files import (
    DailyFlowFile,
    RatingTableFile,
    parse_daily_flow,
    parse_rating_tables,
)
from sapphire_flow.cli.import_dhm_delivery import (
    load_station_metadata,
    register_stations,
    replace_delivery,
    run_delivery_qc,
)
from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig
from sapphire_flow.store.audit_log_store import PgAuditLogStore
from sapphire_flow.store.observation_store import PgObservationStore
from sapphire_flow.store.rating_curve_store import PgRatingCurveStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.tenant_store import PgTenantStore
from sapphire_flow.types.datetime import ensure_utc

if TYPE_CHECKING:
    import sqlalchemy as sa

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURES = REPO_ROOT / "tests/fixtures/dhm"
CONFIG = REPO_ROOT / "config.toml"
NOW = ensure_utc(datetime(2026, 9, 28, tzinfo=UTC))
CHWRR = DeploymentIdentityConfig(
    writable_tenants=frozenset({"chwrr"}), global_admin=False
)


def files() -> dict[str, tuple[DailyFlowFile, RatingTableFile]]:
    metadata = load_station_metadata(FIXTURES / "stations.toml")
    daily = parse_daily_flow((FIXTURES / "synthetic_daily_flow.txt").read_text())
    rating = parse_rating_tables((FIXTURES / "synthetic_rating_tables.txt").read_text())
    return {
        spec.code: (
            replace(daily, station_code=spec.code),
            replace(rating, station_code=spec.code),
        )
        for spec in metadata.stations
    }


def run_stations(conn: sa.Connection) -> None:
    register_stations(
        PgTenantStore(conn),
        PgStationStore(conn),
        CHWRR,
        load_station_metadata(FIXTURES / "stations.toml"),
        audit_log_store=PgAuditLogStore(conn),
        now=NOW,
    )


def run_replace(conn: sa.Connection) -> None:
    replace_delivery(
        PgTenantStore(conn),
        PgStationStore(conn),
        PgRatingCurveStore(conn),
        PgObservationStore(conn),
        CHWRR,
        files(),
        audit_log_store=PgAuditLogStore(conn),
        now=NOW,
    )


def run_qc(conn: sa.Connection) -> None:
    run_delivery_qc(
        PgTenantStore(conn),
        PgStationStore(conn),
        PgObservationStore(conn),
        CHWRR,
        CONFIG,
        audit_log_store=PgAuditLogStore(conn),
        now=NOW,
    )


_STAFF_HEAD = "Staff Gauge Readings of Station: 447 in m\n2024\n"


def run_manual_stage(conn: sa.Connection) -> None:
    """Plan 545 M0: import, then a superseding delivery, as one command."""
    from sapphire_flow.adapters.dhm_files import parse_staff_gauge
    from sapphire_flow.services.manual_stage_import import (
        ManualStageRequest,
        import_manual_stage,
    )
    from sapphire_flow.store.manual_stage_store import PgManualStageStore

    for delivery_id, stage, supersede in (
        ("m0-a", "0.05", False),
        ("m0-b", "0.06", True),
    ):
        import_manual_stage(
            ManualStageRequest(
                file=parse_staff_gauge(_STAFF_HEAD + f"01/Jan/2024,08:00,{stage}\n"),
                sha256="c" * 64,
                source_file="GHT_447.txt",
                delivery_id=delivery_id,
                stage_reference="assumed_same_as_rating",
                supersede=supersede,
                tenant_code="chwrr",
                network="dhm",
                operator="op",
            ),
            identity=CHWRR,
            tenants=PgTenantStore(conn),
            stations=PgStationStore(conn),
            ratings=PgRatingCurveStore(conn),
            manual=PgManualStageStore(conn),
            audit=PgAuditLogStore(conn),
            now=NOW,
        )


_DFL_HEAD = "Daily Flow of Station: 447 in m3/s\n2024\n"


def run_reference_discharge(conn: sa.Connection) -> None:
    """Plan 545 M0b: import, then an overlapping delivery, as one command."""
    from sapphire_flow.adapters.dhm_files import parse_daily_flow
    from sapphire_flow.services.reference_discharge_import import (
        ReferenceDischargeRequest,
        import_reference_discharge,
    )
    from sapphire_flow.store.reference_discharge_store import (
        PgReferenceDischargeStore,
    )

    rows = "01/Jan/2024,5\n02/Jan/2024,6\n"
    for delivery_id, text, digest in (
        ("m0b-a", _DFL_HEAD + rows, "c" * 64),
        ("m0b-b", _DFL_HEAD + rows + "03/Jan/2024,7\n", "d" * 64),
    ):
        import_reference_discharge(
            ReferenceDischargeRequest(
                file=parse_daily_flow(text),
                sha256=digest,
                source_file="DFL_447.txt",
                delivery_id=delivery_id,
                tenant_code="chwrr",
                network="dhm",
                operator="op",
            ),
            identity=CHWRR,
            tenants=PgTenantStore(conn),
            stations=PgStationStore(conn),
            reference=PgReferenceDischargeStore(conn),
            audit=PgAuditLogStore(conn),
            now=NOW,
        )


def run_level_correction(conn: sa.Connection) -> None:
    """Plan 545 M1: add a record, then end it, as one command."""
    from uuid import uuid4

    from sapphire_flow.services.level_correction import (
        LevelCorrectionContext,
        add_level_correction,
        end_level_correction,
    )
    from sapphire_flow.store.level_correction_store import PgLevelCorrectionStore
    from sapphire_flow.types.ids import LevelCorrectionId
    from sapphire_flow.types.level_correction import LevelCorrection

    tenants, stations = PgTenantStore(conn), PgStationStore(conn)
    assert tenants.fetch_tenant_by_code("chwrr") is not None
    station = stations.fetch_station_by_code("447", "dhm")
    assert station is not None
    start = ensure_utc(datetime(2026, 1, 1, tzinfo=UTC))
    record = LevelCorrection(
        id=LevelCorrectionId(uuid4()),
        station_id=station.id,
        method="constant",
        offset_m=0.1,
        slope=0.0,
        pivot_stage_m=None,
        range_min_m=1.0,
        range_max_m=3.0,
        valid_from=start,
        valid_to=None,
        basis="estimated_from_pairs",
        reason="pairs",
        requested_by="free text",
        created_at=NOW,
        fit_start=ensure_utc(datetime(2025, 1, 1, tzinfo=UTC)),
        fit_end=ensure_utc(datetime(2025, 6, 1, tzinfo=UTC)),
    )
    ctx = LevelCorrectionContext(
        identity=CHWRR,
        tenant_code="chwrr",
        network="dhm",
        station_code="447",
        operator="op",
        now=NOW,
    )
    store, audit = PgLevelCorrectionStore(conn), PgAuditLogStore(conn)
    add_level_correction(
        ctx, tenants=tenants, stations=stations, store=store, audit=audit, record=record
    )
    end_level_correction(
        ctx,
        tenants=tenants,
        stations=stations,
        store=store,
        audit=audit,
        record_id=record.id,
        valid_to=ensure_utc(datetime(2026, 6, 1, tzinfo=UTC)),
        reason="ended",
    )


def run_gauge_zero_point(conn: sa.Connection) -> None:
    """Gauge-link M2a: create the location and row, then confirm it (an UPDATE)."""
    from sapphire_flow.services.gauge_zero_points import (
        GaugeZeroPointContext,
        ZeroPointRequest,
        set_zero_point,
    )
    from sapphire_flow.store.gauge_link_store import PgGaugeLinkStore, PgGaugeLinkWriter

    ctx = GaugeZeroPointContext(
        identity=CHWRR,
        tenant_code="chwrr",
        network="dhm",
        station_code="447",
        operator="op",
        now=NOW,
    )
    wiring = {
        "tenants": PgTenantStore(conn),
        "stations": PgStationStore(conn),
        "reader": PgGaugeLinkStore(conn),
        "writer": PgGaugeLinkWriter(conn),
        "audit": PgAuditLogStore(conn),
    }
    first = ZeroPointRequest(gauge_kind="manual", zero_point_masl=1200.0)
    second = ZeroPointRequest(gauge_kind="manual", datum_status="confirmed")
    for request in (first, second):
        set_zero_point(ctx, **wiring, request=request, apply=True)  # type: ignore[arg-type]
