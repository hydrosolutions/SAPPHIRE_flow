"""Stage 2 M2-write migration 0112: the operator-or-writer predicate on the two 0104
row guards, and the `correct` station grant (CHECK, trigger function, downgrade)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.config import Config
from testcontainers.postgres import PostgresContainer

from alembic import command
from sapphire_flow.store.human_identity_store import PgHumanIdentityStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.human_auth import HumanPermission
from sapphire_flow.types.ids import StationId, UserId
from sapphire_flow.types.tenant import DEFAULT_TENANT_ID
from tests.conftest import make_station_config

if TYPE_CHECKING:
    from collections.abc import Iterator

_NOW = ensure_utc(datetime(2026, 12, 1, tzinfo=UTC))
_WHEN = (
    "SELECT split_part(split_part(pg_get_triggerdef(oid), ' WHEN ', 2), "
    "' EXECUTE FUNCTION', 1) FROM pg_trigger WHERE tgname = :n"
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


def _when(engine: sa.Engine, name: str) -> str:
    with engine.connect() as conn:
        return str(conn.scalar(sa.text(_WHEN), {"n": name})).strip()


def _station_and_user(engine: sa.Engine) -> tuple[StationId, UserId]:
    station = make_station_config(
        station_id=StationId(uuid4()), code=f"M0112-{uuid4().hex[:6]}"
    )
    user_id = UserId(uuid4())
    with engine.begin() as conn:
        PgStationStore(conn).store_station(station)
        PgHumanIdentityStore(conn).create_user(
            user_id=user_id,
            tenant_id=DEFAULT_TENANT_ID,
            display_name="M0112",
            issuer="https://idp.example.org/",
            subject=str(user_id),
            now=_NOW,
        )
    return station.id, user_id


class TestGuardPredicate:
    def test_upgrade_admits_the_writer_on_the_insert_and_update_guards_only(
        self, engine: sa.Engine
    ) -> None:
        command.upgrade(Config("alembic.ini"), "0111")
        for event in ("insert", "update"):
            assert "ANY" not in _when(
                engine, f"trg_level_corrections_operator_guard_{event}"
            )
        command.upgrade(Config("alembic.ini"), "0112")
        for event in ("insert", "update"):
            assert _when(engine, f"trg_level_corrections_operator_guard_{event}") == (
                "((SESSION_USER = ANY (ARRAY['sapphire_operator'::name, "
                "'sapphire_correction_writer'::name])))"
            )
        assert "ANY" not in _when(
            engine, "trg_level_corrections_operator_guard_truncate"
        )

    def test_the_guard_messages_name_the_writer(self, engine: sa.Engine) -> None:
        command.upgrade(Config("alembic.ini"), "0112")
        with engine.connect() as conn:
            body = conn.scalar(
                sa.text(
                    "SELECT prosrc FROM pg_proc "
                    "WHERE proname = 'operator_guard_level_correction_row'"
                )
            )
        assert "operator or correction writer" in str(body)

    def test_downgrade_restores_the_operator_only_predicate(
        self, engine: sa.Engine
    ) -> None:
        command.upgrade(Config("alembic.ini"), "0112")
        command.downgrade(Config("alembic.ini"), "0111")
        for event in ("insert", "update"):
            assert "ANY" not in _when(
                engine, f"trg_level_corrections_operator_guard_{event}"
            )
        with engine.connect() as conn:
            body = conn.scalar(
                sa.text(
                    "SELECT prosrc FROM pg_proc "
                    "WHERE proname = 'operator_guard_level_correction_row'"
                )
            )
        assert "correction writer" not in str(body)

    def test_downgrade_disables_a_provisioned_writer(self, engine: sa.Engine) -> None:
        command.upgrade(Config("alembic.ini"), "0112")
        with engine.begin() as conn:
            conn.execute(
                sa.text("CREATE ROLE sapphire_correction_writer LOGIN PASSWORD 'pw'")
            )
            conn.execute(
                sa.text(
                    "GRANT SELECT, INSERT ON level_corrections, audit_log "
                    "TO sapphire_correction_writer"
                )
            )
            conn.execute(
                sa.text(
                    "GRANT UPDATE (valid_to) ON level_corrections "
                    "TO sapphire_correction_writer"
                )
            )
        command.downgrade(Config("alembic.ini"), "0111")
        with engine.connect() as conn:
            login, no_password = conn.execute(
                sa.text(
                    "SELECT rolcanlogin, rolpassword IS NULL FROM pg_authid "
                    "WHERE rolname = 'sapphire_correction_writer'"
                )
            ).one()
            grants = conn.scalar(
                sa.text(
                    "SELECT count(*) FROM information_schema.role_table_grants "
                    "WHERE grantee = 'sapphire_correction_writer'"
                )
            )
            columns = conn.scalar(
                sa.text(
                    "SELECT count(*) FROM information_schema.role_column_grants "
                    "WHERE grantee = 'sapphire_correction_writer' "
                    "AND table_name = 'level_corrections'"
                )
            )
        assert (login, no_password, grants, columns) == (False, True, 0, 0)


class TestCorrectGrant:
    def test_existing_grants_survive_the_upgrade(self, engine: sa.Engine) -> None:
        command.upgrade(Config("alembic.ini"), "0111")
        station, user = _station_and_user(engine)
        with engine.begin() as conn:
            store = PgHumanIdentityStore(conn)
            store.grant(user, station, HumanPermission.REVIEW, now=_NOW)
            store.grant(user, station, HumanPermission.PUBLISH, now=_NOW)
        command.upgrade(Config("alembic.ini"), "0112")
        with engine.connect() as conn:
            kept = set(
                conn.scalars(
                    sa.text(
                        "SELECT permission FROM human_station_grants WHERE user_id = :u"
                    ),
                    {"u": user},
                )
            )
        assert kept == {"review", "publish"}

    def test_a_correct_grant_needs_a_review_grant(self, engine: sa.Engine) -> None:
        command.upgrade(Config("alembic.ini"), "0112")
        station, user = _station_and_user(engine)
        insert = sa.text(
            "INSERT INTO human_station_grants (user_id, tenant_id, station_id, "
            "permission, granted_at) VALUES (:u, :t, :s, :p, :n)"
        )
        values = {"u": user, "t": DEFAULT_TENANT_ID, "s": station, "n": _NOW}
        with (
            pytest.raises(sa.exc.IntegrityError, match="correct grant requires review"),
            engine.begin() as conn,
        ):
            conn.execute(insert, values | {"p": "correct"})
        with engine.begin() as conn:
            conn.execute(insert, values | {"p": "review"})
            conn.execute(insert, values | {"p": "correct"})

    def test_publish_still_needs_a_review_grant(self, engine: sa.Engine) -> None:
        command.upgrade(Config("alembic.ini"), "0112")
        station, user = _station_and_user(engine)
        with (
            pytest.raises(sa.exc.IntegrityError, match="publish grant requires review"),
            engine.begin() as conn,
        ):
            conn.execute(
                sa.text(
                    "INSERT INTO human_station_grants (user_id, tenant_id, "
                    "station_id, permission, granted_at) "
                    "VALUES (:u, :t, :s, 'publish', :n)"
                ),
                {"u": user, "t": DEFAULT_TENANT_ID, "s": station, "n": _NOW},
            )

    def test_deleting_review_while_correct_or_publish_exists_is_refused_at_commit(
        self, engine: sa.Engine
    ) -> None:
        command.upgrade(Config("alembic.ini"), "0112")
        station, user = _station_and_user(engine)
        with engine.begin() as conn:
            store = PgHumanIdentityStore(conn)
            for permission in (
                HumanPermission.REVIEW,
                HumanPermission.CORRECT,
                HumanPermission.PUBLISH,
            ):
                store.grant(user, station, permission, now=_NOW)
        with (
            pytest.raises(sa.exc.IntegrityError, match="requires review grant"),
            engine.begin() as conn,
        ):
            conn.execute(
                sa.text(
                    "DELETE FROM human_station_grants WHERE user_id = :u "
                    "AND permission = 'review'"
                ),
                {"u": user},
            )

    @pytest.mark.parametrize(
        "dependent", [HumanPermission.CORRECT, HumanPermission.PUBLISH]
    )
    def test_deleting_review_while_only_one_dependent_grant_exists_is_refused(
        self, engine: sa.Engine, dependent: HumanPermission
    ) -> None:
        command.upgrade(Config("alembic.ini"), "0112")
        station, user = _station_and_user(engine)
        with engine.begin() as conn:
            store = PgHumanIdentityStore(conn)
            store.grant(user, station, HumanPermission.REVIEW, now=_NOW)
            store.grant(user, station, dependent, now=_NOW)
        with (
            pytest.raises(sa.exc.IntegrityError, match="requires review grant"),
            engine.begin() as conn,
        ):
            conn.execute(
                sa.text(
                    "DELETE FROM human_station_grants WHERE user_id = :u "
                    "AND permission = 'review'"
                ),
                {"u": user},
            )

    def test_the_owner_and_station_of_a_grant_stay_immutable(
        self, engine: sa.Engine
    ) -> None:
        command.upgrade(Config("alembic.ini"), "0112")
        station, user = _station_and_user(engine)
        other_station, _ = _station_and_user(engine)
        with engine.begin() as conn:
            PgHumanIdentityStore(conn).grant(
                user, station, HumanPermission.REVIEW, now=_NOW
            )
        with (
            pytest.raises(sa.exc.IntegrityError, match="cannot change"),
            engine.begin() as conn,
        ):
            conn.execute(
                sa.text(
                    "UPDATE human_station_grants SET station_id = :o WHERE user_id = :u"
                ),
                {"o": other_station, "u": user},
            )

    def test_an_unknown_permission_is_still_refused(self, engine: sa.Engine) -> None:
        command.upgrade(Config("alembic.ini"), "0112")
        station, user = _station_and_user(engine)
        with (
            pytest.raises(sa.exc.IntegrityError, match="ck_human_station_grants"),
            engine.begin() as conn,
        ):
            conn.execute(
                sa.text(
                    "INSERT INTO human_station_grants (user_id, tenant_id, "
                    "station_id, permission, granted_at) "
                    "VALUES (:u, :t, :s, 'admin', :n)"
                ),
                {"u": user, "t": DEFAULT_TENANT_ID, "s": station, "n": _NOW},
            )

    def test_downgrade_refuses_while_a_correct_grant_exists_then_succeeds(
        self, engine: sa.Engine
    ) -> None:
        command.upgrade(Config("alembic.ini"), "0112")
        station, user = _station_and_user(engine)
        with engine.begin() as conn:
            store = PgHumanIdentityStore(conn)
            store.grant(user, station, HumanPermission.REVIEW, now=_NOW)
            store.grant(user, station, HumanPermission.CORRECT, now=_NOW)
        with pytest.raises(sa.exc.DBAPIError, match="correct grants"):
            command.downgrade(Config("alembic.ini"), "0111")
        with engine.begin() as conn:
            PgHumanIdentityStore(conn).revoke(user, station, HumanPermission.CORRECT)
        command.downgrade(Config("alembic.ini"), "0111")
        with engine.connect() as conn:
            assert (
                conn.scalar(sa.text("SELECT count(*) FROM human_station_grants")) == 1
            )
