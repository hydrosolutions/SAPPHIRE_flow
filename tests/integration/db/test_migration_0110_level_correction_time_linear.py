"""Migration 0110 (time-linear level correction): old rows survive, the protected
functions round-trip exactly, the downgrade refuses before it restores anything, and
the new three-argument apply has no PUBLIC EXECUTE."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from alembic.config import Config
from testcontainers.postgres import PostgresContainer

from alembic import command
from sapphire_flow.services.provisional_discharge import convert_provisional_discharge
from sapphire_flow.store.provisional_discharge_store import PgProvisionalDischargeStore
from sapphire_flow.types.ids import StationId
from tests.integration.store.test_level_correction_evidence import record_for
from tests.integration.store.test_level_correction_time_linear import drift_for
from tests.integration.store.test_native_rating_forecasts import native_pair
from tests.integration.store.test_provisional_discharge_store import (
    NOW,
    permit_fixture,
    seed,
)
from tests.unit.services.level_correction_seam_support import (
    BEFORE_EXPIRY,
    fixed_correction,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

SIGNATURES = (
    "native_rating_capture_guard()",
    "provisional_discharge_insert()",
    "forecast_rating_input_history(uuid)",
    "station_rating_history(uuid,uuid,timestamptz,timestamptz,boolean)",
    "level_correction_validate(jsonb,text,uuid,timestamptz,jsonb,uuid)",
)
OLD_APPLY = "level_correction_apply(float8,jsonb)"
NEW_APPLY = "level_correction_apply(float8,jsonb,timestamptz)"
CHECKS = ("method", "finite", "bounds", "shape", "range", "survey")


def properties(conn: sa.Connection, signatures: tuple[str, ...]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for signature in signatures:
        row = (
            conn.execute(
                sa.text("""
        SELECT pg_get_functiondef(p.oid) AS body, p.prosecdef, p.provolatile,
               p.proconfig, p.proacl::text AS acl,
               pg_get_userbyid(p.proowner) AS owner
        FROM pg_proc p WHERE p.oid = to_regprocedure(:s)
    """),
                {"s": f"public.{signature}"},
            )
            .mappings()
            .first()
        )
        out[signature] = None if row is None else dict(row)
    return out


def constraints(conn: sa.Connection) -> dict[str, str]:
    rows = conn.execute(
        sa.text(
            "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid = 'public.level_corrections'::regclass AND contype = 'c'"
        )
    )
    return {name: definition for name, definition in rows}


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
            conn.execute(sa.text("CREATE ROLE sapphire_worker NOLOGIN"))
        engine.dispose()
        yield pg, url


def station_id(conn: sa.Connection) -> StationId:
    native_pair(conn, open_curve=True)
    return StationId(conn.scalar(sa.text("SELECT id FROM stations LIMIT 1")))


OLD_ROW = (
    "INSERT INTO level_corrections (station_id, method, offset_m, valid_from, basis, "
    "reason, requested_by, created_at, range_min_m, range_max_m, fit_start, fit_end) "
    "VALUES (:s, 'constant', 0.1, '2026-01-01', 'estimated_from_pairs', 'r', 'x', "
    "now(), 1, 3, '2025-01-01', '2025-06-01')"
)


def test_upgrade_keeps_old_rows_and_the_round_trip_restores_everything(
    container: tuple[PostgresContainer, str],
) -> None:
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0109")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            sid = station_id(conn)
            conn.execute(sa.text(OLD_ROW), {"s": sid})
        with engine.connect() as conn:
            before = properties(conn, (*SIGNATURES, OLD_APPLY, NEW_APPLY))
            checks_before = constraints(conn)
        command.upgrade(config, "0110")
        with engine.connect() as conn:
            during = properties(conn, (*SIGNATURES, OLD_APPLY, NEW_APPLY))
            kept = conn.scalar(
                sa.text("SELECT offset_end_m IS NULL FROM level_corrections")
            )
            assert constraints(conn) != checks_before
        command.downgrade(config, "0109")
        with engine.connect() as conn:
            after = properties(conn, (*SIGNATURES, OLD_APPLY, NEW_APPLY))
            assert constraints(conn) == checks_before
            assert conn.scalar(sa.text("SELECT count(*) FROM level_corrections")) == 1
    finally:
        engine.dispose()
    assert kept is True
    assert before == after
    assert before[NEW_APPLY] is None and during[OLD_APPLY] is None
    for name in (
        "forecast_rating_input_history(uuid)",
        "provisional_discharge_insert()",
    ):
        assert during[name]["body"] != before[name]["body"]
        assert {k: v for k, v in during[name].items() if k != "body"} == {
            k: v for k, v in before[name].items() if k != "body"
        }
    assert (
        during["native_rating_capture_guard()"]
        == before["native_rating_capture_guard()"]
    )
    assert (
        during["station_rating_history(uuid,uuid,timestamptz,timestamptz,boolean)"]
        == (before["station_rating_history(uuid,uuid,timestamptz,timestamptz,boolean)"])
    )


def test_the_new_apply_is_stable_secure_and_not_public(
    container: tuple[PostgresContainer, str],
) -> None:
    _, url = container
    command.upgrade(Config("alembic.ini"), "0110")
    engine = sa.create_engine(url)
    try:
        with engine.connect() as conn:
            apply = properties(conn, (NEW_APPLY,))[NEW_APPLY]
            history = properties(conn, ("forecast_rating_input_history(uuid)",))[
                "forecast_rating_input_history(uuid)"
            ]
    finally:
        engine.dispose()
    assert apply["provolatile"] == "s"
    assert "search_path=pg_catalog, pg_temp" in apply["proconfig"]
    entries = apply["acl"].strip("{}").split(",")
    assert not any(entry.startswith("=") for entry in entries), apply["acl"]
    assert any(entry.startswith("sapphire_worker=X/") for entry in entries)
    assert history["prosecdef"] is True
    assert "public.level_correction_apply(\n" not in history["body"]
    assert "r.timestamp)" in history["body"]


def downgrade_refuses(url: str, message: str) -> None:
    engine = sa.create_engine(url)
    try:
        with engine.connect() as conn:
            before = properties(conn, (NEW_APPLY, *SIGNATURES))
            checks_before = constraints(conn)
        with pytest.raises(sa.exc.DBAPIError, match=message):
            command.downgrade(Config("alembic.ini"), "0109")
        with engine.connect() as conn:
            assert properties(conn, (NEW_APPLY, *SIGNATURES)) == before
            assert constraints(conn) == checks_before
            assert properties(conn, (OLD_APPLY,))[OLD_APPLY] is None
    finally:
        engine.dispose()


def test_downgrade_refuses_while_a_time_linear_record_exists(
    container: tuple[PostgresContainer, str],
) -> None:
    _, url = container
    command.upgrade(Config("alembic.ini"), "0110")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            sid = station_id(conn)
            conn.execute(
                sa.text(
                    "INSERT INTO level_corrections (station_id, method, offset_m, "
                    "offset_end_m, valid_from, valid_to, basis, reason, requested_by, "
                    "created_at, fit_start, fit_end) VALUES (:s, 'linear_time', 0.1, "
                    "0.3, '2026-01-01', '2026-02-01', 'estimated_from_pairs', 'r', "
                    "'x', "
                    "now(), '2025-01-01', '2025-06-01')"
                ),
                {"s": sid},
            )
    finally:
        engine.dispose()
    downgrade_refuses(url, "downgrade refused")


def test_downgrade_refuses_while_a_surveyed_non_constant_record_exists(
    container: tuple[PostgresContainer, str],
) -> None:
    _, url = container
    command.upgrade(Config("alembic.ini"), "0110")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            sid = station_id(conn)
            conn.execute(
                sa.text(
                    "INSERT INTO level_corrections (station_id, method, offset_m, "
                    "slope, pivot_stage_m, range_min_m, range_max_m, valid_from, "
                    "basis, reason, requested_by, created_at, surveyed_by, "
                    "survey_date) "
                    "VALUES (:s, 'linear', 0.1, 0.1, 2, 1, 3, '2026-01-01', "
                    "'surveyed_datum', 'r', 'x', now(), 'surveyor', '2025-12-31')"
                ),
                {"s": sid},
            )
    finally:
        engine.dispose()
    downgrade_refuses(url, "downgrade refused")


def test_downgrade_refuses_while_provisional_evidence_carries_a_time_linear_key(
    container: tuple[PostgresContainer, str],
) -> None:
    _, url = container
    command.upgrade(Config("alembic.ini"), "0110")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            obs, curve, feed, proof = seed(conn, observed_at=BEFORE_EXPIRY, value=0.95)
            permit_fixture(conn, feed.tenant_id)
            record = fixed_correction(
                curve,
                method="linear_time",
                offset_m=0.0,
                offset_end_m=0.5,
                range_min_m=None,
                range_max_m=None,
                valid_from=BEFORE_EXPIRY - timedelta(days=2),
                valid_to=BEFORE_EXPIRY + timedelta(days=8),
            )
            corrected = convert_provisional_discharge(
                observation=obs,
                curves=[curve],
                feed_evidence=feed,
                reference_proof=proof,
                at=NOW,
                correction=record,
            )
            PgProvisionalDischargeStore(conn).store_provisional_discharge(
                corrected, captured_at=NOW, correction=record
            )
            assert (
                conn.scalar(sa.text("SELECT count(*) FROM rating_derived_discharge"))
                == 0
            )
    finally:
        engine.dispose()
    downgrade_refuses(url, "downgrade refused")


def test_downgrade_refuses_while_evidence_carries_a_time_linear_key(
    container: tuple[PostgresContainer, str],
) -> None:
    _, url = container
    command.upgrade(Config("alembic.ini"), "0110")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            native_pair(
                conn,
                level=0.05,
                open_curve=True,
                correction=lambda sid: drift_for(sid),
            )
    finally:
        engine.dispose()
    downgrade_refuses(url, "downgrade refused")


def test_downgrade_keeps_constant_evidence_and_upgrade_is_repeatable(
    container: tuple[PostgresContainer, str],
) -> None:
    _, url = container
    command.upgrade(Config("alembic.ini"), "0110")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            native_pair(
                conn,
                level=0.05,
                open_curve=True,
                correction=lambda sid: record_for(sid),
            )
        command.downgrade(Config("alembic.ini"), "0109")
        with engine.connect() as conn:
            assert "level_correction" in conn.scalar(
                sa.text("SELECT content FROM rating_derived_discharge")
            )
        command.upgrade(Config("alembic.ini"), "0110")
    finally:
        engine.dispose()
