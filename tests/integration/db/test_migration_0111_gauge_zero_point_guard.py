"""Gauge-link plan M2a migration 0111: six guard triggers and two functions,
removed again by the downgrade while the 0109 tables stay."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from alembic.config import Config
from testcontainers.postgres import PostgresContainer

from alembic import command

if TYPE_CHECKING:
    from collections.abc import Iterator

_GUARDS = (
    "SELECT tgrelid::regclass::text || '/' || tgname FROM pg_trigger "
    "WHERE tgname LIKE 'trg_gauge_%_operator_guard_%' AND NOT tgisinternal "
    "ORDER BY 1"
)


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> Iterator[sa.Engine]:
    with PostgresContainer("postgis/postgis:16-3.4") as pg:
        url = pg.get_connection_url().replace("+psycopg2", "+psycopg")
        monkeypatch.setenv("DATABASE_URL", url)
        engine = sa.create_engine(url)
        try:
            yield engine
        finally:
            engine.dispose()


def _guards(engine: sa.Engine) -> list[str]:
    with engine.connect() as conn:
        return list(conn.scalars(sa.text(_GUARDS)))


def _functions(engine: sa.Engine) -> int:
    with engine.connect() as conn:
        return conn.scalar(
            sa.text(
                "SELECT count(*) FROM pg_proc WHERE proname IN "
                "('operator_guard_gauge_location_row', "
                "'operator_guard_gauge_zero_point_row')"
            )
        )


class TestMigration0111:
    def test_upgrade_adds_six_guards_and_two_functions(self, engine: sa.Engine) -> None:
        command.upgrade(Config("alembic.ini"), "0110")
        assert (_guards(engine), _functions(engine)) == ([], 0)
        command.upgrade(Config("alembic.ini"), "0111")
        assert _guards(engine) == [
            "gauge_locations/trg_gauge_locations_operator_guard_insert",
            "gauge_locations/trg_gauge_locations_operator_guard_truncate",
            "gauge_locations/trg_gauge_locations_operator_guard_update",
            "gauge_zero_points/trg_gauge_zero_points_operator_guard_insert",
            "gauge_zero_points/trg_gauge_zero_points_operator_guard_truncate",
            "gauge_zero_points/trg_gauge_zero_points_operator_guard_update",
        ]
        assert _functions(engine) == 2

    def test_downgrade_removes_them_and_keeps_the_tables(
        self, engine: sa.Engine
    ) -> None:
        command.upgrade(Config("alembic.ini"), "0111")
        command.downgrade(Config("alembic.ini"), "0110")
        assert (_guards(engine), _functions(engine)) == ([], 0)
        with engine.connect() as conn:
            assert conn.scalar(sa.text("SELECT count(*) FROM gauge_zero_points")) == 0
        command.upgrade(Config("alembic.ini"), "0111")
        assert len(_guards(engine)) == 6

    def test_downgrade_revokes_the_operators_gauge_grants_with_the_guards(
        self, engine: sa.Engine
    ) -> None:
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE ROLE sapphire_operator NOLOGIN"))
        command.upgrade(Config("alembic.ini"), "0111")
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "GRANT SELECT, INSERT ON gauge_locations, gauge_zero_points "
                    "TO sapphire_operator; "
                    "GRANT UPDATE ON gauge_zero_points TO sapphire_operator"
                )
            )
        command.downgrade(Config("alembic.ini"), "0110")
        with engine.connect() as conn:
            held = conn.scalar(
                sa.text(
                    "SELECT count(*) FROM information_schema.role_table_grants "
                    "WHERE grantee = 'sapphire_operator' "
                    "AND table_name IN ('gauge_locations', 'gauge_zero_points')"
                )
            )
        assert held == 0

    def test_downgrade_works_without_an_operator_role(self, engine: sa.Engine) -> None:
        command.upgrade(Config("alembic.ini"), "0111")
        command.downgrade(Config("alembic.ini"), "0110")
        assert _guards(engine) == []
