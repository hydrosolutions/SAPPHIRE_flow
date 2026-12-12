"""Gauge-link plan M1 migration 0109: upgrade, backfill (edge cases, idempotent),
every CHECK, grants and downgrade, on a real PostGIS container."""

from __future__ import annotations

import importlib.util
import random
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.config import Config
from testcontainers.postgres import PostgresContainer

from alembic import command
from sapphire_flow.store.gauge_link_store import PgGaugeLinkStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.tenant_store import PgTenantStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ids import StationId, TenantId
from sapphire_flow.types.tenant import Tenant
from tests.conftest import make_station_config

if TYPE_CHECKING:
    from collections.abc import Iterator

TENANT = TenantId(uuid4())
NOW = datetime(2025, 1, 1, tzinfo=UTC)


@pytest.fixture
def container(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[PostgresContainer, str]]:
    with PostgresContainer("postgis/postgis:16-3.4") as pg:
        url = pg.get_connection_url().replace("+psycopg2", "+psycopg")
        monkeypatch.setenv("DATABASE_URL", url)
        engine = sa.create_engine(url, isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            conn.execute(sa.text("CREATE ROLE sapphire_api NOLOGIN"))
        engine.dispose()
        yield pg, url


def _station(conn: sa.Connection, seed: int, datum: float | None) -> StationId:
    station = make_station_config(
        code=f"GL-{seed}", rng=random.Random(seed), tenant_id=TENANT
    )
    PgStationStore(conn).store_station(station)
    conn.execute(
        sa.text("UPDATE stations SET water_level_datum_masl = :d WHERE id = :i"),
        {"d": datum, "i": station.id},
    )
    return station.id


def _reading(
    conn: sa.Connection, sid: StationId, day: int, label: str, *, current: bool
) -> None:
    conn.execute(
        sa.text("""
        INSERT INTO manual_stage_readings (station_id, timestamp, stage_m, delivery_id,
            source_file, stage_reference, imported_by, imported_at, superseded_at,
            superseded_by_delivery_id)
        VALUES (:s, :t, 1.0, :d, 'f.csv', :r, 'op', :n, :sa, :sb)
        """),
        {
            "s": sid,
            "t": datetime(2025, 1, day, tzinfo=UTC),
            "d": f"d{day}{label[:3]}{current}",
            "r": label,
            "n": NOW,
            "sa": None if current else NOW,
            "sb": None if current else "newer",
        },
    )


def _rows(conn: sa.Connection) -> dict[str, dict[str, tuple[float | None, str]]]:
    rows = conn.execute(
        sa.text("""
        SELECT s.code, z.gauge_kind, z.zero_point_masl, z.datum_status
        FROM gauge_locations l JOIN stations s ON s.id = l.station_id
        JOIN gauge_zero_points z ON z.location_id = l.id
        """)
    )
    out: dict[str, dict[str, tuple[float | None, str]]] = {}
    for code, kind, zero, status in rows:
        out.setdefault(code, {})[kind] = (zero, status)
    return out


def test_upgrade_backfill_checks_grants_and_downgrade(
    container: tuple[PostgresContainer, str],
) -> None:
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0108")
    engine = sa.create_engine(url)
    assumed = "assumed_same_as_rating"
    confirmed = "confirmed_same_as_rating"
    with engine.begin() as conn:
        PgTenantStore(conn).store_tenant(
            Tenant(id=TENANT, code="gl", name="G", created_at=ensure_utc(NOW))
        )
        auto_only = _station(conn, 1, 100.5)
        all_confirmed = _station(conn, 2, 200.0)
        mixed = _station(conn, 3, 300.0)
        old_only = _station(conn, 4, 400.0)
        no_datum_manual = _station(conn, 5, None)
        _station(conn, 6, None)  # no datum, no manual: no location
        _reading(conn, all_confirmed, 1, confirmed, current=True)
        _reading(conn, mixed, 1, confirmed, current=True)
        _reading(conn, mixed, 2, assumed, current=True)
        _reading(conn, old_only, 1, confirmed, current=False)
        _reading(conn, no_datum_manual, 1, confirmed, current=True)
    command.upgrade(config, "0109")
    expected = {
        "GL-1": {"automatic": (100.5, "assumed")},
        "GL-2": {
            "automatic": (200.0, "assumed"),
            "manual": (200.0, "confirmed"),
        },
        "GL-3": {"automatic": (300.0, "assumed"), "manual": (300.0, "assumed")},
        "GL-4": {"automatic": (400.0, "assumed"), "manual": (400.0, "assumed")},
        "GL-5": {"manual": (None, "confirmed")},
    }
    spec = importlib.util.spec_from_file_location(
        "m0109", "alembic/versions/0109_gauge_link.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    backfill = module._BACKFILL
    with engine.begin() as conn:
        assert _rows(conn) == expected
        assert conn.scalar(sa.text("SELECT count(*) FROM gauge_locations")) == 5
        offsets = conn.scalar(
            sa.text(
                "SELECT count(*) FROM gauge_zero_points WHERE feed_offset_m IS NOT NULL"
            )
        )
        assert offsets == 0
        conn.execute(sa.text(backfill))
        assert _rows(conn) == expected
        assert conn.scalar(sa.text("SELECT count(*) FROM gauge_zero_points")) == 8
        link = PgGaugeLinkStore(conn).fetch_for_station(auto_only)
        assert link is not None
        assert link.manual is None
        assert link.automatic is not None
        assert link.automatic.zero_point_masl == 100.5
        assert PgGaugeLinkStore(conn).fetch_for_station(mixed) is not None
        grants = conn.execute(
            sa.text("""
            SELECT relname, relacl::text FROM pg_class
            WHERE relname IN ('gauge_locations', 'gauge_zero_points')
            """)
        ).all()
        # Owner only (the Docker role exists here): PUBLIC revoked, no other grant.
        assert len(grants) == 2
        assert all(acl is None or acl.count("=") == 1 for _, acl in grants)

    location = {}
    with engine.connect() as conn:
        location = conn.execute(
            sa.text("SELECT id, tenant_id FROM gauge_locations LIMIT 1")
        ).one()

    def rejected(statement: str, **params: object) -> None:
        with engine.connect() as conn, pytest.raises(sa.exc.IntegrityError):
            conn.execute(sa.text(statement), params)

    insert = (
        "INSERT INTO gauge_zero_points (location_id, gauge_kind, zero_point_masl, "
        "datum_status, feed_offset_m, updated_by, updated_at) "
        "VALUES (:l, :k, :z, :s, :f, :u, now())"
    )
    # A location with no rows yet, so the UNIQUE does not mask the other checks.
    with engine.begin() as conn:
        conn.execute(
            sa.text("DELETE FROM gauge_zero_points WHERE location_id = :l"),
            {"l": location.id},
        )
        conn.execute(
            sa.text(
                "INSERT INTO gauge_zero_points (location_id, gauge_kind, "
                "datum_status, updated_by, updated_at) "
                "VALUES (:l, 'manual', 'assumed', 'x', now())"
            ),
            {"l": location.id},
        )
    ok = {
        "l": location.id,
        "k": "automatic",
        "z": 1.0,
        "s": "assumed",
        "f": 0.5,
        "u": "x",
    }
    for bad in (
        {"k": "other"},
        {"s": "maybe"},
        {"z": float("nan")},
        {"f": float("inf")},
        {"f": 1.5},
        {"f": -1.5},
        {"u": "  "},
        {"k": "manual", "f": 0.1},  # offset on a manual row
        {"k": "manual", "f": None},  # duplicate (location, kind)
    ):
        rejected(insert, **(ok | bad))
    rejected(
        "INSERT INTO gauge_locations (tenant_id, station_id) "
        "SELECT :t, station_id FROM gauge_locations LIMIT 1",
        t=uuid4(),
    )
    with engine.connect() as conn:
        station = conn.scalar(sa.text("SELECT id FROM stations WHERE code = 'GL-6'"))
    other_tenant = uuid4()
    rejected(
        "INSERT INTO gauge_locations (tenant_id, station_id) VALUES (:t, :s)",
        t=other_tenant,
        s=station,
    )
    rejected(
        "INSERT INTO gauge_locations (tenant_id, station_id) "
        "SELECT tenant_id, station_id FROM gauge_locations LIMIT 1"
    )
    with engine.begin() as conn:
        conn.execute(sa.text(insert), ok)  # the valid row is accepted

    command.downgrade(config, "0108")
    with engine.connect() as conn:
        left = conn.scalar(
            sa.text("SELECT count(*) FROM pg_class WHERE relname LIKE 'gauge_%'")
        )
    engine.dispose()
    assert left == 0
