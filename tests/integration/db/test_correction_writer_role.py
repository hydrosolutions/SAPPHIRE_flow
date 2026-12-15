# ruff: noqa: SIM117 -- raises-then-transaction nesting keeps the rollback visible.
"""Stage 2 M2-write: the `sapphire_correction_writer` login role on a real Postgres.

Covers the sign-in plan R5 rule (login disabled by default), the exact grant set,
the guard predicate and the `operator_guard_ok` gate, and the writer's own session
against the 0104/0112 guards (tenant, overlap, end-only), including that SET ROLE is
not guarded and that a stuck station lock fails at `lock_timeout`.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.pool import NullPool

from sapphire_flow.db.correction_writer import WRITER_ROLE, build_writer_engine
from sapphire_flow.store.level_correction_store import (
    LOCK_NAMESPACE,
    PgLevelCorrectionStore,
)
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.tenant_store import PgTenantStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ids import LevelCorrectionId, StationId, TenantId
from sapphire_flow.types.level_correction import LevelCorrection
from tests.conftest import make_station_config
from tests.integration.db.dhm_import_support import run_stations
from tests.integration.db.test_role_bootstrap import (
    role_harness,  # noqa: F401
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from tests.integration.db.test_role_bootstrap import _RoleBootstrapHarness

WRITER_PW = "writer-pw-one"
_T = ensure_utc(datetime(2026, 1, 1, tzinfo=UTC))
_FIT = (
    ensure_utc(datetime(2025, 1, 1, tzinfo=UTC)),
    ensure_utc(datetime(2025, 6, 1, tzinfo=UTC)),
)
WRITER_WHEN = (
    "((SESSION_USER = ANY (ARRAY['sapphire_operator'::name, "
    "'sapphire_correction_writer'::name])))"
)
OPERATOR_WHEN = "((SESSION_USER = 'sapphire_operator'::name))"


class WriterDb:
    def __init__(self, harness: _RoleBootstrapHarness) -> None:
        self.harness = harness
        self.owner = harness.owner_engine
        self.chwrr_station: StationId
        self.other_station: StationId

    def bootstrap(self, *, writer_password: str | None = WRITER_PW) -> None:
        result = self.harness.run_bootstrap(
            "api-pw",
            "worker-pw",
            "backup-pw",
            correction_writer_password=writer_password,
        )
        assert result.returncode == 0, result.stderr

    def writer(self) -> sa.Engine:
        return sa.create_engine(
            self.harness.role_url(WRITER_ROLE, WRITER_PW), poolclass=NullPool
        )

    def scalar(self, sql: str, **params: object) -> object:
        with self.owner.connect() as conn:
            return conn.scalar(sa.text(sql), params)

    def row(self, sql: str) -> tuple[object, ...]:
        with self.owner.connect() as conn:
            return tuple(conn.execute(sa.text(sql)).one())

    def record(self, station: StationId, **extra: object) -> LevelCorrection:
        values: dict[str, object] = {
            "id": LevelCorrectionId(uuid4()),
            "station_id": station,
            "method": "constant",
            "offset_m": 0.03,
            "slope": 0.0,
            "pivot_stage_m": None,
            "range_min_m": 0.5,
            "range_max_m": 2.0,
            "valid_from": _T,
            "valid_to": None,
            "basis": "estimated_from_pairs",
            "reason": "r",
            "requested_by": "A. Person",
            "created_at": _T,
            "fit_start": _FIT[0],
            "fit_end": _FIT[1],
        }
        return LevelCorrection(**(values | extra))  # type: ignore[arg-type]


@pytest.fixture(scope="module")
def db(role_harness: _RoleBootstrapHarness) -> Iterator[WriterDb]:  # noqa: F811
    writer_db = WriterDb(role_harness)
    with writer_db.owner.begin() as conn:
        tenants = PgTenantStore(conn)
        tenants.ensure_tenant(
            tenant_id=TenantId(uuid4()), code="chwrr", name="CHWRR Nepal"
        )
        run_stations(conn)
        other = make_station_config(code="OTHER-1")
        PgStationStore(conn).store_station(other)
        writer_db.other_station = other.id
        found = PgStationStore(conn).fetch_station_by_code("447", "dhm")
        assert found is not None
        writer_db.chwrr_station = found.id
    writer_db.bootstrap()
    yield writer_db


def _clean(db: WriterDb) -> None:
    with db.owner.begin() as conn:
        conn.execute(sa.text("ALTER TABLE level_corrections DISABLE TRIGGER USER"))
        conn.execute(sa.text("DELETE FROM level_corrections"))
        conn.execute(sa.text("ALTER TABLE level_corrections ENABLE TRIGGER USER"))


@pytest.fixture(autouse=True)
def _fresh(db: WriterDb) -> Iterator[None]:
    _clean(db)
    yield
    _clean(db)


class TestLoginDisabledByDefault:
    def test_without_the_overlay_secret_the_role_has_no_login_and_no_password(
        self, db: WriterDb
    ) -> None:
        db.bootstrap(writer_password=None)
        try:
            row = db.row(
                "SELECT rolcanlogin, rolpassword IS NULL "
                "FROM pg_authid WHERE rolname = 'sapphire_correction_writer'"
            )
            assert row == (False, True)
        finally:
            db.bootstrap()

    def test_the_secret_enables_login(self, db: WriterDb) -> None:
        assert db.scalar(
            "SELECT rolcanlogin FROM pg_roles "
            "WHERE rolname = 'sapphire_correction_writer'"
        )

    def test_a_deploy_without_the_overlay_ends_open_writer_sessions(
        self, db: WriterDb
    ) -> None:
        engine = db.writer()
        try:
            with engine.connect() as conn:
                conn.execute(sa.text("SELECT 1"))
                db.bootstrap(writer_password=None)
                with pytest.raises(sa.exc.DBAPIError):
                    conn.execute(sa.text("SELECT 1"))
            with pytest.raises(sa.exc.OperationalError):
                engine.connect().close()
        finally:
            engine.dispose()
            db.bootstrap()

    def test_the_role_has_no_attribute_or_membership(self, db: WriterDb) -> None:
        assert (
            db.row(
                "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, "
                "rolbypassrls, rolinherit FROM pg_roles "
                "WHERE rolname = 'sapphire_correction_writer'"
            )
            == (False,) * 6
        )
        assert (
            db.scalar(
                "SELECT count(*) FROM pg_auth_members m JOIN pg_roles r "
                "ON r.oid = m.member WHERE r.rolname = 'sapphire_correction_writer'"
            )
            == 0
        )

    def test_a_stale_inbound_membership_and_a_stale_large_object_are_removed(
        self, db: WriterDb
    ) -> None:
        with db.owner.begin() as conn:
            conn.execute(sa.text("CREATE ROLE stale_holder NOLOGIN"))
            conn.execute(sa.text("GRANT sapphire_correction_writer TO stale_holder"))
        writer = db.writer()
        try:
            with writer.begin() as conn:
                conn.execute(sa.text("SELECT lo_creat(-1)"))
            assert db.scalar(
                "SELECT count(*) FROM pg_largeobject_metadata "
                "WHERE lomowner = 'sapphire_correction_writer'::regrole"
            )
            db.bootstrap()
            assert (
                db.scalar(
                    "SELECT count(*) FROM pg_auth_members m JOIN pg_roles r "
                    "ON r.oid = m.roleid "
                    "WHERE r.rolname = 'sapphire_correction_writer'"
                )
                == 0
            )
            assert (
                db.scalar(
                    "SELECT count(*) FROM pg_largeobject_metadata "
                    "WHERE lomowner = 'sapphire_correction_writer'::regrole"
                )
                == 0
            )
        finally:
            writer.dispose()
            with db.owner.begin() as conn:
                conn.execute(sa.text("DROP ROLE IF EXISTS stale_holder"))


_EXPECTED_TABLE_PRIVILEGES = {
    ("audit_log", "INSERT"),
    ("level_corrections", "INSERT"),
    ("level_corrections", "SELECT"),
    ("manual_stage_readings", "SELECT"),
    ("stations", "SELECT"),
    ("tenants", "SELECT"),
}
_EXPECTED_COLUMN_UPDATES = {
    ("level_corrections", column)
    for column in ("valid_to", "ended_by", "ended_at", "end_reason")
}


def _table_privileges(db: WriterDb) -> set[tuple[str, str]]:
    rows = db.owner.connect().execute(
        sa.text(
            "SELECT c.relname, a.privilege_type FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "CROSS JOIN LATERAL aclexplode(c.relacl) a "
            "JOIN pg_roles r ON r.oid = a.grantee "
            "WHERE n.nspname = 'public' AND r.rolname = 'sapphire_correction_writer' "
            "AND c.relkind IN ('r', 'p', 'v', 'm', 'f')"
        )
    )
    return {(name, privilege) for name, privilege in rows}


def _column_privileges(db: WriterDb) -> set[tuple[str, str, str]]:
    rows = db.owner.connect().execute(
        sa.text(
            "SELECT c.relname, t.attname, a.privilege_type FROM pg_attribute t "
            "JOIN pg_class c ON c.oid = t.attrelid "
            "CROSS JOIN LATERAL aclexplode(t.attacl) a "
            "JOIN pg_roles r ON r.oid = a.grantee "
            "WHERE r.rolname = 'sapphire_correction_writer' AND t.attacl IS NOT NULL"
        )
    )
    return {(table, column, privilege) for table, column, privilege in rows}


class TestGrantMatrix:
    def test_the_writer_holds_exactly_the_planned_table_privileges(
        self, db: WriterDb
    ) -> None:
        assert _table_privileges(db) == _EXPECTED_TABLE_PRIVILEGES

    def test_the_only_column_privilege_is_the_end_marker_update(
        self, db: WriterDb
    ) -> None:
        assert {
            (table, column) for table, column, _ in _column_privileges(db)
        } == _EXPECTED_COLUMN_UPDATES
        assert {privilege for _, _, privilege in _column_privileges(db)} == {"UPDATE"}

    def test_the_only_sequence_privilege_is_the_audit_key(self, db: WriterDb) -> None:
        rows = db.owner.connect().execute(
            sa.text(
                "SELECT c.relname, a.privilege_type FROM pg_class c "
                "CROSS JOIN LATERAL aclexplode(c.relacl) a "
                "JOIN pg_roles r ON r.oid = a.grantee "
                "WHERE c.relkind = 'S' AND r.rolname = 'sapphire_correction_writer'"
            )
        )
        assert {(n, p) for n, p in rows} == {("audit_log_id_seq", "USAGE")}

    def test_it_cannot_reach_the_prefect_database_or_create_objects(
        self, db: WriterDb
    ) -> None:
        assert not db.scalar(
            "SELECT has_database_privilege('sapphire_correction_writer', "
            "'prefect', 'CONNECT')"
        )
        assert not db.scalar(
            "SELECT has_schema_privilege('sapphire_correction_writer', 'public', "
            "'CREATE')"
        )

    def test_it_has_no_function_execute_beyond_public(self, db: WriterDb) -> None:
        assert (
            db.scalar(
                "SELECT count(*) FROM pg_proc p JOIN pg_namespace n "
                "ON n.oid = p.pronamespace CROSS JOIN LATERAL aclexplode(p.proacl) a "
                "JOIN pg_roles r ON r.oid = a.grantee "
                "WHERE n.nspname = 'public' "
                "AND r.rolname = 'sapphire_correction_writer'"
            )
            == 0
        )


def _trigger_when(db: WriterDb, name: str) -> str | None:
    definition = db.scalar(
        "SELECT pg_get_triggerdef(oid) FROM pg_trigger WHERE tgname = :n", n=name
    )
    assert isinstance(definition, str)
    return definition.split(" WHEN ", 1)[1].rsplit(" EXECUTE FUNCTION", 1)[0]


class TestGuardPredicate:
    @pytest.mark.parametrize("event", ["insert", "update"])
    def test_the_two_row_guards_admit_the_operator_and_the_writer(
        self, db: WriterDb, event: str
    ) -> None:
        assert (
            _trigger_when(db, f"trg_level_corrections_operator_guard_{event}")
            == WRITER_WHEN
        )

    def test_every_other_operator_guard_stays_operator_only(self, db: WriterDb) -> None:
        names = {
            name
            for (name,) in db.owner.connect().execute(
                sa.text(
                    "SELECT tgname FROM pg_trigger WHERE tgname LIKE "
                    "'trg\\_%\\_operator\\_guard\\_%' AND NOT tgisinternal"
                )
            )
        }
        others = names - {
            "trg_level_corrections_operator_guard_insert",
            "trg_level_corrections_operator_guard_update",
        }
        assert len(others) >= 24
        assert {_trigger_when(db, n) for n in others} == {OPERATOR_WHEN}

    def test_a_drifted_writer_guard_leaves_the_writer_without_grants(
        self, db: WriterDb
    ) -> None:
        with db.owner.begin() as conn:
            conn.execute(
                sa.text(
                    "DROP TRIGGER trg_level_corrections_operator_guard_insert "
                    "ON level_corrections"
                )
            )
            conn.execute(
                sa.text(
                    "CREATE TRIGGER trg_level_corrections_operator_guard_insert "
                    "BEFORE INSERT ON level_corrections FOR EACH ROW "
                    "WHEN (session_user = 'sapphire_operator') "
                    "EXECUTE FUNCTION operator_guard_level_correction_row()"
                )
            )
        try:
            db.bootstrap()
            assert _table_privileges(db) == set()
            assert _column_privileges(db) == set()
        finally:
            with db.owner.begin() as conn:
                conn.execute(
                    sa.text(
                        "DROP TRIGGER trg_level_corrections_operator_guard_insert "
                        "ON level_corrections"
                    )
                )
                conn.execute(
                    sa.text(
                        "CREATE TRIGGER trg_level_corrections_operator_guard_insert "
                        "BEFORE INSERT ON level_corrections FOR EACH ROW "
                        "WHEN (session_user IN ('sapphire_operator', "
                        "'sapphire_correction_writer')) "
                        "EXECUTE FUNCTION operator_guard_level_correction_row()"
                    )
                )
            db.bootstrap()
        assert _table_privileges(db) == _EXPECTED_TABLE_PRIVILEGES


class TestWriterSession:
    def test_it_adds_and_ends_a_record_on_a_chwrr_station(self, db: WriterDb) -> None:
        record = db.record(db.chwrr_station)
        engine = db.writer()
        try:
            with engine.begin() as conn:
                store = PgLevelCorrectionStore(conn)
                store.lock_station(db.chwrr_station)
                store.add(record)
            with engine.begin() as conn:
                PgLevelCorrectionStore(conn).end(
                    record.id,
                    valid_to=ensure_utc(datetime(2026, 2, 1, tzinfo=UTC)),
                    ended_by="A. Person",
                    ended_at=_T,
                    end_reason="done",
                )
        finally:
            engine.dispose()
        assert (
            db.scalar(
                "SELECT end_reason FROM level_corrections WHERE id = :i", i=record.id
            )
            == "done"
        )

    def test_a_station_of_another_tenant_is_refused_by_the_trigger(
        self, db: WriterDb
    ) -> None:
        engine = db.writer()
        try:
            with (
                pytest.raises(sa.exc.DBAPIError, match="outside tenant") as caught,
                engine.begin() as conn,
            ):
                PgLevelCorrectionStore(conn).add(db.record(db.other_station))
        finally:
            engine.dispose()
        assert caught.value.orig.sqlstate == "42501"  # type: ignore[union-attr]
        assert "correction writer" in str(caught.value.orig)

    def test_an_overlapping_add_is_refused(self, db: WriterDb) -> None:
        engine = db.writer()
        try:
            with engine.begin() as conn:
                PgLevelCorrectionStore(conn).add(db.record(db.chwrr_station))
            with pytest.raises(sa.exc.DBAPIError, match="overlaps") as caught:
                with engine.begin() as conn:
                    conn.execute(
                        sa.text(
                            "INSERT INTO level_corrections (station_id, method, "
                            "offset_m, valid_from, valid_to, basis, reason, "
                            "requested_by, created_at, range_min_m, range_max_m, "
                            "fit_start, fit_end) VALUES (:s, 'constant', 0.01, "
                            ":f, :t, 'estimated_from_pairs', 'r', 'p', :f, 0.5, 2, "
                            ":fs, :fe)"
                        ),
                        {
                            "s": db.chwrr_station,
                            "f": datetime(2026, 3, 1, tzinfo=UTC),
                            "t": datetime(2026, 4, 1, tzinfo=UTC),
                            "fs": _FIT[0],
                            "fe": _FIT[1],
                        },
                    )
        finally:
            engine.dispose()
        assert caught.value.orig.sqlstate == "23P01"  # type: ignore[union-attr]

    def test_a_direct_update_of_parameters_is_denied(self, db: WriterDb) -> None:
        record = db.record(db.chwrr_station)
        engine = db.writer()
        try:
            with engine.begin() as conn:
                PgLevelCorrectionStore(conn).add(record)
            with pytest.raises(sa.exc.ProgrammingError, match="permission denied"):
                with engine.begin() as conn:
                    conn.execute(
                        sa.text(
                            "UPDATE level_corrections SET offset_m = 0.5 WHERE id = :i"
                        ),
                        {"i": record.id},
                    )
        finally:
            engine.dispose()

    def test_an_ended_record_cannot_be_ended_again(self, db: WriterDb) -> None:
        record = db.record(db.chwrr_station)
        engine = db.writer()
        end = {
            "valid_to": ensure_utc(datetime(2026, 2, 1, tzinfo=UTC)),
            "ended_by": "p",
            "ended_at": _T,
            "end_reason": "r",
        }
        try:
            with engine.begin() as conn:
                PgLevelCorrectionStore(conn).add(record)
            with engine.begin() as conn:
                PgLevelCorrectionStore(conn).end(record.id, **end)  # type: ignore[arg-type]
            with pytest.raises(sa.exc.DBAPIError, match="may only end an open"):
                with engine.begin() as conn:
                    conn.execute(
                        sa.text(
                            "UPDATE level_corrections SET valid_to = :v, "
                            "ended_by = 'x', ended_at = :a, end_reason = 'x' "
                            "WHERE id = :i"
                        ),
                        {
                            "v": datetime(2026, 3, 1, tzinfo=UTC),
                            "a": _T,
                            "i": record.id,
                        },
                    )
        finally:
            engine.dispose()

    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT count(*) FROM observations",
            "INSERT INTO stations (id) VALUES (gen_random_uuid())",
            "DELETE FROM level_corrections",
            "TRUNCATE level_corrections",
            "SELECT count(*) FROM reference_daily_discharge",
        ],
    )
    def test_it_has_no_privilege_beyond_the_matrix(
        self, db: WriterDb, sql: str
    ) -> None:
        engine = db.writer()
        try:
            with pytest.raises(sa.exc.ProgrammingError, match="permission denied"):
                with engine.begin() as conn:
                    conn.execute(sa.text(sql))
        finally:
            engine.dispose()

    def test_a_set_role_write_is_not_guarded(self, db: WriterDb) -> None:
        """The reason the writer is a LOGIN role: SET ROLE leaves `session_user`
        as the owner, so the guard's WHEN never fires and another tenant's station
        is accepted. The API code path never uses SET ROLE (see the unit test)."""
        with db.owner.connect() as conn, conn.begin() as transaction:
            conn.execute(sa.text("SET LOCAL ROLE sapphire_correction_writer"))
            PgLevelCorrectionStore(conn).add(db.record(db.other_station))
            transaction.rollback()

    def test_a_stuck_station_lock_fails_at_lock_timeout(
        self, db: WriterDb, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        secret = tmp_path / "pw"
        secret.write_text(WRITER_PW)
        owner_url = db.harness.role_url("test", "test")
        monkeypatch.setenv("DATABASE_URL", owner_url)
        monkeypatch.setenv("SAPPHIRE_CORRECTION_WRITER_DB_PASSWORD_FILE", str(secret))
        engine = build_writer_engine()
        assert engine is not None
        key = int.from_bytes(db.chwrr_station.bytes[:4], "big", signed=True)
        holder = db.owner.connect()
        try:
            with holder.begin():
                holder.execute(
                    sa.text("SELECT pg_advisory_xact_lock(:ns, :k)"),
                    {"ns": LOCK_NAMESPACE, "k": key},
                )
                started = time.monotonic()
                with pytest.raises(sa.exc.OperationalError) as caught:
                    with engine.begin() as conn:
                        PgLevelCorrectionStore(conn).lock_station(db.chwrr_station)
                elapsed = time.monotonic() - started
        finally:
            holder.close()
            engine.dispose()
        assert caught.value.orig.sqlstate == "55P03"  # type: ignore[union-attr]
        assert 1.5 < elapsed < 4.0


class TestWriterEngineConfiguration:
    def test_there_is_no_pool_without_the_secret_variable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("SAPPHIRE_CORRECTION_WRITER_DB_PASSWORD_FILE", raising=False)
        assert build_writer_engine() is None

    def test_the_pool_connects_as_the_writer_with_its_own_timeouts(
        self, db: WriterDb, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        secret = tmp_path / "pw"
        secret.write_text(WRITER_PW + "\n")
        monkeypatch.setenv("DATABASE_URL", db.harness.role_url("test", "test"))
        monkeypatch.setenv("SAPPHIRE_CORRECTION_WRITER_DB_PASSWORD_FILE", str(secret))
        engine = build_writer_engine()
        assert engine is not None
        try:
            with engine.connect() as conn:
                assert conn.scalar(sa.text("SELECT session_user")) == WRITER_ROLE
                assert conn.scalar(sa.text("SHOW statement_timeout")) == "5s"
                assert conn.scalar(sa.text("SHOW lock_timeout")) == "2s"
        finally:
            engine.dispose()
