from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import uuid4

import sqlalchemy as sa

from sapphire_flow.cli import bind_station_forecast_source as cli
from sapphire_flow.config.deployment_identity import DeploymentIdentityConfig
from sapphire_flow.services.nepal_onboarding import forecast_binding
from sapphire_flow.store.audit_log_store import PgAuditLogStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.tenant_store import PgTenantStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import StationStatus
from sapphire_flow.types.ids import TenantId
from tests.conftest import make_station_config

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from sapphire_flow.types.station import StationConfig

NOW = ensure_utc(datetime(2026, 11, 30, tzinfo=UTC))
IDENTITY = DeploymentIdentityConfig(
    writable_tenants=frozenset({"sandbox"}), global_admin=False
)
ARGV = [
    "--tenant", "sandbox", "--network", "research", "--code", "00001",
    "--nwp-source", "ifs_ecmwf", "--operator", "bea", "--apply",
]  # fmt: skip


def _run(conn: sa.Connection) -> int:
    return cli.run_bind(
        cli._build_parser().parse_args(ARGV),  # pyright: ignore[reportPrivateUsage]
        identity=IDENTITY,
        tenants=PgTenantStore(conn),
        stations=PgStationStore(conn),
        audit=PgAuditLogStore(conn),
        clock=lambda: NOW,
    )


def _seed(conn: sa.Connection, *, owner: str) -> StationConfig:
    tenants = PgTenantStore(conn)
    for code in {"sandbox", owner}:
        tenants.ensure_tenant(tenant_id=TenantId(uuid4()), code=code, name=code)
    tenant = tenants.fetch_tenant_by_code(owner)
    assert tenant is not None
    station = make_station_config(
        code="00001",
        network="research",
        station_status=StationStatus.ONBOARDING,
        forecast_targets=None,
        tenant_id=tenant.id,
    )
    PgStationStore(conn).store_station(station)
    return station


def _audit_rows(conn: sa.Connection, station: StationConfig) -> int:
    return int(
        conn.scalar(
            sa.text(
                "SELECT count(*) FROM audit_log WHERE target_id = :i "
                "AND event_type = 'station_weather_source_bound'"
            ),
            {"i": str(station.id)},
        )
        or 0
    )


class TestBindStationForecastSourcePg:
    def test_apply_persists_binding_and_one_audit_row(
        self, db_connection: sa.Connection
    ) -> None:
        station = _seed(db_connection, owner="sandbox")
        assert _run(db_connection) == 0
        stations = PgStationStore(db_connection)
        assert stations.fetch_weather_sources(station.id) == [
            forecast_binding(station.id)
        ]
        stored = stations.fetch_station_by_code("00001", "research")
        assert stored is not None
        assert stored.station_status is StationStatus.ONBOARDING
        assert _audit_rows(db_connection, station) == 1

    def test_other_tenant_refusal_is_audited_and_bindings_are_unchanged(
        self, db_connection: sa.Connection
    ) -> None:
        station = _seed(db_connection, owner="other")
        assert _run(db_connection) == 3
        assert PgStationStore(db_connection).fetch_weather_sources(station.id) == []
        assert _audit_rows(db_connection, station) == 1


class TestRefusalRowIsCommitted:
    """Goes through main() on the real engine, so the audit row must survive the
    ``engine.begin()`` block; read back from a separate connection."""

    def test_refusal_row_is_visible_from_another_connection(
        self,
        db_engine: sa.Engine,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        owner = f"other_{uuid4().hex[:8]}"
        code = uuid4().hex[:10]
        with db_engine.begin() as conn:
            tenants = PgTenantStore(conn)
            tenants.ensure_tenant(tenant_id=TenantId(uuid4()), code=owner, name=owner)
            tenant = tenants.fetch_tenant_by_code(owner)
            assert tenant is not None
            station = make_station_config(
                code=code,
                network="research",
                station_status=StationStatus.ONBOARDING,
                forecast_targets=None,
                tenant_id=tenant.id,
            )
            PgStationStore(conn).store_station(station)
        config = tmp_path / "config.toml"
        config.write_text('[deployment]\nwritable_tenants = ["sapphire"]\n')
        monkeypatch.setenv("SAPPHIRE_CONFIG", str(config))
        monkeypatch.setattr(cli, "create_engine_from_env", lambda: db_engine)
        argv = [
            "--tenant", "sapphire", "--network", "research", "--code", code,
            "--nwp-source", "ifs_ecmwf", "--operator", "bea", "--apply",
        ]  # fmt: skip
        try:
            assert cli.main(argv) == 3
            with db_engine.connect() as other:
                rows = other.scalar(
                    sa.text(
                        "SELECT count(*) FROM audit_log WHERE target_id = :i "
                        "AND event_type = 'station_weather_source_bound'"
                    ),
                    {"i": str(station.id)},
                )
        finally:
            with db_engine.begin() as conn:
                conn.execute(
                    sa.text("DELETE FROM stations WHERE id = :i"), {"i": station.id}
                )
                conn.execute(
                    sa.text("DELETE FROM tenants WHERE id = :i"), {"i": tenant.id}
                )
        assert rows == 1
