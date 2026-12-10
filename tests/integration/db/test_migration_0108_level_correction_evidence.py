"""Plan 545 M6a migration 0108: up, down, a restored dump copy, and refusal to
discard retained correction lineage. Guards and grants must be untouched."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from alembic.config import Config
from testcontainers.postgres import PostgresContainer

from alembic import command
from tests.integration.store.test_level_correction_evidence import record_for
from tests.integration.store.test_native_rating_forecasts import native_pair

if TYPE_CHECKING:
    from collections.abc import Iterator

FUNCTIONS = (
    "native_rating_capture_guard()",
    "forecast_rating_input_history(uuid)",
    "station_rating_history(uuid,uuid,timestamptz,timestamptz,boolean)",
)


def properties(conn: sa.Connection) -> dict[str, dict[str, Any]]:
    rows = conn.execute(
        sa.text("""
        SELECT p.oid::regprocedure::text AS signature,
               pg_get_functiondef(p.oid) AS body,
               p.prosecdef, p.proconfig, p.proacl::text AS acl,
               pg_get_userbyid(p.proowner) AS owner
        FROM pg_proc p
        WHERE p.oid = ANY(ARRAY[
            'public.native_rating_capture_guard()'::regprocedure,
            'public.provisional_discharge_insert()'::regprocedure,
            'public.forecast_rating_input_history(uuid)'::regprocedure,
            'public.station_rating_history(uuid,uuid,timestamptz,timestamptz,boolean)'
                ::regprocedure])
    """)
    ).mappings()
    return {row["signature"].split("(")[0]: dict(row) for row in rows}


def without_body(entry: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in entry.items() if k != "body"}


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


def check_round_trip(url: str) -> None:
    config = Config("alembic.ini")
    command.upgrade(config, "0107")
    engine = sa.create_engine(url)
    try:
        with engine.connect() as conn:
            before = properties(conn)
        command.upgrade(config, "0108")
        with engine.connect() as conn:
            during = properties(conn)
        command.downgrade(config, "0107")
        with engine.connect() as conn:
            after = properties(conn)
    finally:
        engine.dispose()
    assert before == after
    for name in (
        "native_rating_capture_guard",
        "forecast_rating_input_history",
        "provisional_discharge_insert",
    ):
        assert "level_correction" in during[name]["body"]
        assert "level_correction" not in before[name]["body"]
        assert without_body(during[name]) == without_body(before[name])
    assert during["station_rating_history"] == before["station_rating_history"]
    history = before["forecast_rating_input_history"]
    assert history["prosecdef"] is True
    assert "search_path=pg_catalog, pg_temp" in history["proconfig"]
    assert "sapphire_api=X/" in history["acl"]


def test_up_and_down_restore_the_exact_functions(
    container: tuple[PostgresContainer, str],
) -> None:
    check_round_trip(container[1])


def test_up_and_down_on_a_restored_dump_copy(
    container: tuple[PostgresContainer, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pg, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0107")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            native_pair(conn)
    finally:
        engine.dispose()
    wrapped = pg.get_wrapped_container()
    user, database = pg.username, pg.dbname
    commands = (
        f"pg_dump -U {user} -Fc -f /tmp/m6a.dump {database}",
        f"psql -U {user} -d postgres -c 'CREATE DATABASE m6a_copy'",
        f"pg_restore -U {user} -d m6a_copy --no-owner /tmp/m6a.dump",
    )
    for line in commands:
        code, output = wrapped.exec_run(["sh", "-c", line])
        assert code == 0, (line, output)
    copy_url = url.rsplit("/", 1)[0] + "/m6a_copy"
    monkeypatch.setenv("DATABASE_URL", copy_url)
    engine = sa.create_engine(copy_url)
    try:
        with engine.connect() as conn:
            rows_before = conn.execute(
                sa.text("SELECT fingerprint, content FROM rating_derived_discharge")
            ).all()
            assert len(rows_before) == 1
        command.upgrade(config, "0108")
        with engine.connect() as conn:
            assert (
                conn.execute(
                    sa.text("SELECT fingerprint, content FROM rating_derived_discharge")
                ).all()
                == rows_before
            )
        command.downgrade(config, "0107")
        with engine.connect() as conn:
            assert (
                conn.execute(
                    sa.text("SELECT fingerprint, content FROM rating_derived_discharge")
                ).all()
                == rows_before
            )
    finally:
        engine.dispose()


def test_downgrade_refuses_while_correction_lineage_is_retained(
    container: tuple[PostgresContainer, str],
) -> None:
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0108")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            native_pair(
                conn,
                level=0.05,
                open_curve=True,
                correction=lambda sid: record_for(sid),
            )
            content = conn.scalar(
                sa.text("SELECT content FROM rating_derived_discharge")
            )
            assert "level_correction" in json.loads(content)
        with pytest.raises(sa.exc.DBAPIError, match="downgrade refused"):
            command.downgrade(config, "0107")
        with engine.connect() as conn:
            assert (
                "level_correction"
                in properties(conn)["forecast_rating_input_history"]["body"]
            )
    finally:
        engine.dispose()


def test_helper_function_is_dropped_by_downgrade_and_upgrade_is_repeatable(
    container: tuple[PostgresContainer, str],
) -> None:
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0108")
    engine = sa.create_engine(url)
    probe = sa.text(
        "SELECT to_regprocedure('public.level_correction_apply(float8,jsonb)')"
    )
    try:
        with engine.connect() as conn:
            assert conn.scalar(probe) is not None
        command.downgrade(config, "0107")
        with engine.connect() as conn:
            assert conn.scalar(probe) is None
        command.upgrade(config, "0108")
    finally:
        engine.dispose()


def test_upgrade_refuses_rows_that_already_carry_the_key(
    container: tuple[PostgresContainer, str],
) -> None:
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0107")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            native_pair(conn)
            conn.execute(
                sa.text("ALTER TABLE rating_derived_discharge DISABLE TRIGGER USER")
            )
            conn.execute(
                sa.text(
                    "UPDATE rating_derived_discharge t SET content = x.c, "
                    "fingerprint = encode(sha256(convert_to(x.c, 'UTF8')), 'hex') "
                    "FROM (SELECT fingerprint AS f, (content::jsonb || "
                    "'{\"level_correction\": {}}')::text AS c "
                    "FROM rating_derived_discharge) x WHERE t.fingerprint = x.f"
                )
            )
    finally:
        engine.dispose()
    with pytest.raises(sa.exc.DBAPIError, match="upgrade refused"):
        command.upgrade(config, "0108")


def test_downgrade_succeeds_with_only_uncorrected_evidence(
    container: tuple[PostgresContainer, str],
) -> None:
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0108")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            native_pair(conn)
        command.downgrade(config, "0107")
        with engine.connect() as conn:
            assert (
                "level_correction"
                not in properties(conn)["forecast_rating_input_history"]["body"]
            )
    finally:
        engine.dispose()
