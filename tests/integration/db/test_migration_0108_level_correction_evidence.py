"""Plan 545 M6a migration 0108: up, down, a restored dump copy, and refusal to
discard retained correction lineage. Guards and grants must be untouched."""

from __future__ import annotations

import json
import threading
import time
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from alembic.config import Config
from testcontainers.postgres import PostgresContainer

from alembic import command
from sapphire_flow.store.provisional_discharge_store import (
    PgProvisionalDischargeStore,
)
from tests.integration.store.test_level_correction_evidence import record_for
from tests.integration.store.test_native_rating_forecasts import native_pair
from tests.integration.store.test_provisional_discharge_store import (
    NOW,
    convert,
    permit_fixture,
    seed,
)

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


def copy_database(pg: PostgresContainer, url: str) -> str:
    wrapped = pg.get_wrapped_container()
    user, database = pg.username, pg.dbname
    commands = (
        f"pg_dump -U {user} -Fc -f /tmp/m6a.dump {database}",
        f"psql -U {user} -d postgres -c 'CREATE DATABASE m6a_copy'",
        # Triggers off: the restore is a copy, not a new insert history.
        f"pg_restore -U {user} -d m6a_copy --no-owner --disable-triggers /tmp/m6a.dump",
    )
    for line in commands:
        code, output = wrapped.exec_run(["sh", "-c", line])
        assert code == 0, (line, output)
    return url.rsplit("/", 1)[0] + "/m6a_copy"


def stored_rows(conn: sa.Connection) -> list[Any]:
    return [
        conn.execute(sa.text(f"SELECT fingerprint, content FROM {table}")).all()
        for table in ("rating_derived_discharge", "provisional_discharges")
    ]


def test_up_and_down_on_a_restored_dump_copy(
    container: tuple[PostgresContainer, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both evidence tables (native derived rows and protected provisional rows)
    come through up and down unchanged on a restored copy."""
    pg, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0107")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            native_pair(conn)
            obs, curve, feed, proof = seed(conn)
            permit_fixture(conn, feed.tenant_id)
            PgProvisionalDischargeStore(conn).store_provisional_discharge(
                convert(obs, curve, feed, proof), captured_at=NOW
            )
    finally:
        engine.dispose()
    copy_url = copy_database(pg, url)
    monkeypatch.setenv("DATABASE_URL", copy_url)
    engine = sa.create_engine(copy_url)
    try:
        with engine.connect() as conn:
            rows_before = stored_rows(conn)
            assert [len(rows) for rows in rows_before] == [1, 1]
        command.upgrade(config, "0108")
        with engine.connect() as conn:
            assert stored_rows(conn) == rows_before
        command.downgrade(config, "0107")
        with engine.connect() as conn:
            assert stored_rows(conn) == rows_before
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


HELPERS = (
    "level_correction_apply(float8,jsonb)",
    "level_correction_validate(jsonb,text,uuid,timestamptz,jsonb,uuid)",
)


def test_helper_functions_are_dropped_by_downgrade_and_upgrade_is_repeatable(
    container: tuple[PostgresContainer, str],
) -> None:
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0108")
    engine = sa.create_engine(url)
    try:
        for expected in (True, False):
            with engine.connect() as conn:
                for helper in HELPERS:
                    found = conn.scalar(
                        sa.text("SELECT to_regprocedure(:name)"),
                        {"name": f"public.{helper}"},
                    )
                    assert (found is not None) is expected, helper
            if expected:
                command.downgrade(config, "0107")
        command.upgrade(config, "0108")
    finally:
        engine.dispose()


def test_helper_functions_are_not_executable_by_public(
    container: tuple[PostgresContainer, str],
) -> None:
    _, url = container
    command.upgrade(Config("alembic.ini"), "0108")
    engine = sa.create_engine(url)
    try:
        with engine.connect() as conn:
            for helper in HELPERS:
                acl = conn.scalar(
                    sa.text(
                        "SELECT proacl::text FROM pg_proc WHERE oid = "
                        "to_regprocedure(:name)"
                    ),
                    {"name": f"public.{helper}"},
                )
                assert acl is not None, helper
                entries = acl.strip("{}").split(",")
                assert not any(entry.startswith("=") for entry in entries), acl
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


def test_upgrade_refuses_a_provisional_row_that_already_carries_the_key(
    container: tuple[PostgresContainer, str],
) -> None:
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0107")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            obs, curve, feed, proof = seed(conn)
            permit_fixture(conn, feed.tenant_id)
            PgProvisionalDischargeStore(conn).store_provisional_discharge(
                convert(obs, curve, feed, proof), captured_at=NOW
            )
            conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
            conn.execute(
                sa.text(
                    "UPDATE provisional_discharges t SET content = x.c, "
                    "fingerprint = encode(sha256(convert_to(x.c, 'UTF8')), 'hex') "
                    "FROM (SELECT fingerprint AS f, (content::jsonb || "
                    "'{\"level_correction\": {}}')::text AS c "
                    "FROM provisional_discharges) x WHERE t.fingerprint = x.f"
                )
            )
    finally:
        engine.dispose()
    with pytest.raises(sa.exc.DBAPIError, match="upgrade refused"):
        command.upgrade(config, "0108")


def test_upgrade_waits_for_an_in_flight_insert_and_then_sees_its_key(
    container: tuple[PostgresContainer, str],
) -> None:
    """The preflight locks before it scans: an uncommitted row carrying the key,
    written by another session, cannot slip past it."""
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0107")
    writer = sa.create_engine(url).connect()
    watcher = sa.create_engine(url)
    outcome: list[BaseException | None] = []

    def run_upgrade() -> None:
        try:
            command.upgrade(config, "0108")
            outcome.append(None)
        except BaseException as error:  # noqa: BLE001 - reported by the assertion
            outcome.append(error)

    try:
        transaction = writer.begin()
        native_pair(writer)
        writer.execute(
            sa.text("ALTER TABLE rating_derived_discharge DISABLE TRIGGER USER")
        )
        writer.execute(
            sa.text(
                "UPDATE rating_derived_discharge t SET content = x.c, "
                "fingerprint = encode(sha256(convert_to(x.c, 'UTF8')), 'hex') "
                "FROM (SELECT fingerprint AS f, (content::jsonb || "
                "'{\"level_correction\": {}}')::text AS c "
                "FROM rating_derived_discharge) x WHERE t.fingerprint = x.f"
            )
        )
        thread = threading.Thread(target=run_upgrade)
        thread.start()
        waiting = False
        for _ in range(100):
            with watcher.connect() as conn:
                waiting = bool(
                    conn.scalar(
                        sa.text(
                            "SELECT count(*) > 0 FROM pg_stat_activity "
                            "WHERE wait_event_type = 'Lock' "
                            "AND query LIKE '%LOCK TABLE%'"
                        )
                    )
                )
            if waiting:
                break
            time.sleep(0.1)
        assert waiting, "the upgrade did not wait for the in-flight insert"
        transaction.commit()
        thread.join(timeout=60)
    finally:
        writer.close()
        watcher.dispose()
    assert len(outcome) == 1
    assert isinstance(outcome[0], sa.exc.DBAPIError)
    assert "upgrade refused" in str(outcome[0])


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
