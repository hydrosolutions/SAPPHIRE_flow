"""Plan 545 M0 on a real bootstrapped Postgres: the operator import, the
supersede update, and who may (not) read `manual_stage_readings`."""

from __future__ import annotations

import runpy
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.exc import DBAPIError

from sapphire_flow.adapters.dhm_files import parse_staff_gauge
from sapphire_flow.cli.import_manual_stage import run_import
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.services.manual_stage_import import (
    ManualStageRequest,
    import_manual_stage,
)
from sapphire_flow.store.audit_log_store import PgAuditLogStore
from sapphire_flow.store.manual_stage_store import PgManualStageStore
from sapphire_flow.store.rating_curve_store import PgRatingCurveStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.tenant_store import PgTenantStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ids import StationId, TenantId
from tests.integration.db.dhm_import_support import CHWRR
from tests.integration.db.test_operator_role import (
    OperatorDb,
    _operator_transaction,
)
from tests.integration.db.test_operator_role import db as db  # noqa: F401
from tests.integration.db.test_role_bootstrap import (
    role_harness as role_harness,  # noqa: F401
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

NOW = ensure_utc(datetime(2026, 12, 1, tzinfo=UTC))
HEAD = "Staff Gauge Readings of Station: 447 in m\n2024\n"
TEXT = HEAD + "01/Jan/2024,08:00,0.05\n01/Jan/2024,12:00,0.06\n"
CHANGED = HEAD + "01/Jan/2024,08:00,0.05\n01/Jan/2024,12:00,0.07\n"


def _run(
    conn: sa.Connection,
    text: str = TEXT,
    *,
    delivery_id: str = "m0-a",
    supersede: bool = False,
) -> object:
    return import_manual_stage(
        ManualStageRequest(
            file=parse_staff_gauge(text),
            sha256="b" * 64,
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


@pytest.fixture
def seeded(db: OperatorDb) -> Iterator[OperatorDb]:  # noqa: F811
    with db.owner.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO manual_stage_readings (station_id, timestamp, stage_m, "
                "delivery_id, source_file, stage_reference, imported_by, imported_at) "
                "VALUES (:s447, '2024-01-01T02:15Z', 0.05, 'seed', 'f', "
                "'assumed_same_as_rating', 'op', now())"
            ),
            db.ids,
        )
    yield db
    with db.owner.begin() as conn:
        conn.execute(sa.text("DELETE FROM manual_stage_readings"))


@pytest.fixture
def clean(db: OperatorDb) -> Iterator[None]:  # noqa: F811
    yield
    with db.owner.begin() as conn:
        conn.execute(sa.text("DELETE FROM manual_stage_readings"))


def _commit(db: OperatorDb, work: Callable[[sa.Connection], object]) -> None:  # noqa: F811
    engine = db.engine()
    try:
        with engine.begin() as conn:
            work(conn)
    finally:
        engine.dispose()


def _current(conn: sa.Connection) -> dict[float, str]:
    return dict(
        conn.execute(
            sa.text(
                "SELECT stage_m, delivery_id FROM manual_stage_readings "
                "WHERE superseded_at IS NULL ORDER BY stage_m"
            )
        ).all()  # type: ignore[arg-type]
    )


def _count(conn: sa.Connection) -> int:
    return conn.scalar(sa.text("SELECT count(*) FROM manual_stage_readings")) or 0


class TestOperatorImport:
    def test_import_writes_only_the_manual_table(self, db: OperatorDb) -> None:
        with _operator_transaction(db) as conn:
            observations = (
                conn.scalar(sa.text("SELECT count(*) FROM observations")) or 0
            )
            _run(conn)
            assert _count(conn) == 2
            assert conn.scalar(sa.text("SELECT count(*) FROM observations")) == (
                observations
            )

    def test_conflict_is_refused_then_supersede_keeps_history(
        self, db: OperatorDb, clean: None
    ) -> None:
        _commit(db, _run)
        with (
            _operator_transaction(db) as conn,
            pytest.raises(Exception, match="--supersede"),
        ):
            _run(conn, CHANGED, delivery_id="m0-b")
        _commit(db, lambda c: _run(c, CHANGED, delivery_id="m0-b", supersede=True))
        with _operator_transaction(db) as conn:
            assert _current(conn) == {0.05: "m0-a", 0.07: "m0-b"}
            assert _count(conn) == 4

    def test_replays_in_fresh_transactions_never_overwrite_a_later_correction(
        self, db: OperatorDb, clean: None
    ) -> None:
        _commit(db, _run)  # A
        _commit(db, lambda c: _run(c, delivery_id="m0-b"))  # B repeats A
        _commit(db, lambda c: _run(c, CHANGED, delivery_id="m0-c", supersede=True))
        for delivery_id, text in (("m0-b", TEXT), ("m0-a", TEXT), ("m0-c", CHANGED)):
            for supersede in (False, True):
                _commit(
                    db,
                    lambda c, d=delivery_id, t=text, f=supersede: _run(
                        c, t, delivery_id=d, supersede=f
                    ),
                )
        with _operator_transaction(db) as conn:
            assert _current(conn) == {0.05: "m0-a", 0.07: "m0-c"}
            assert _count(conn) == 6

    def test_a_later_delivery_may_restore_an_earlier_value_only_with_supersede(
        self, db: OperatorDb, clean: None
    ) -> None:
        _commit(db, _run)  # A: 0.05, 0.06
        _commit(db, lambda c: _run(c, CHANGED, delivery_id="m0-c", supersede=True))
        with (
            _operator_transaction(db) as conn,
            pytest.raises(Exception, match="--supersede"),
        ):
            _run(conn, TEXT, delivery_id="m0-d")
        _commit(db, lambda c: _run(c, TEXT, delivery_id="m0-d", supersede=True))
        with _operator_transaction(db) as conn:
            assert _current(conn) == {0.05: "m0-a", 0.06: "m0-d"}
            assert _count(conn) == 6

    def test_new_timestamps_under_an_imported_delivery_id_are_refused(
        self, db: OperatorDb, clean: None
    ) -> None:
        _commit(db, _run)
        longer = TEXT + "01/Jan/2024,16:00,0.08\n"
        with (
            _operator_transaction(db) as conn,
            pytest.raises(Exception, match="different content"),
        ):
            _run(conn, longer)

    def test_the_station_lock_does_not_block_the_tenant_lock(
        self, db: OperatorDb
    ) -> None:
        with _operator_transaction(db) as a, db.owner.connect() as b:
            tb = b.begin()
            try:
                PgManualStageStore(a).lock_station(StationId(db.ids["s447"]))
                b.execute(sa.text("SET LOCAL lock_timeout = '150ms'"))
                PgTenantStore(b).lock_tenant(TenantId(db.ids["chwrr"]))
            finally:
                tb.rollback()

    def test_a_second_import_of_the_same_station_waits(self, db: OperatorDb) -> None:
        with _operator_transaction(db) as a, db.owner.connect() as b:
            tb = b.begin()
            try:
                PgManualStageStore(a).lock_station(StationId(db.ids["s447"]))
                b.execute(sa.text("SET LOCAL lock_timeout = '150ms'"))
                with pytest.raises(sa.exc.OperationalError, match="lock timeout"):
                    PgManualStageStore(b).lock_station(StationId(db.ids["s447"]))
            finally:
                tb.rollback()


class TestOperatorGrantsAreNarrow:
    @pytest.mark.parametrize(
        "statement",
        [
            "UPDATE manual_stage_readings SET stage_m = 9",
            "UPDATE manual_stage_readings SET station_id = station_id",
            "UPDATE manual_stage_readings SET delivery_id = 'x'",
            "DELETE FROM manual_stage_readings",
        ],
    )
    def test_operator_cannot_rewrite_or_delete_history(
        self, seeded: OperatorDb, statement: str
    ) -> None:
        outcome = seeded.attempt([statement])
        assert outcome.permission_denied, outcome

    def test_operator_can_only_mark_a_row_superseded(self, seeded: OperatorDb) -> None:
        outcome = seeded.attempt(
            [
                "UPDATE manual_stage_readings SET superseded_at = now(), "
                "superseded_by_delivery_id = 'x'"
            ]
        )
        assert outcome.ok, outcome


class TestWhoCanReadTheTable:
    def _as(self, db: OperatorDb, role: str, password: str, sql: str) -> object:
        engine = sa.create_engine(
            db.harness.role_url(role, password), poolclass=sa.pool.NullPool
        )
        try:
            return db.attempt([sql], engine=engine)
        finally:
            engine.dispose()

    def test_the_api_role_can_select(self, seeded: OperatorDb) -> None:
        outcome = self._as(
            seeded, "sapphire_api", "api-pw", "SELECT * FROM manual_stage_readings"
        )
        assert outcome.ok, outcome  # type: ignore[attr-defined]

    @pytest.mark.parametrize(("role", "password"), [("sapphire_worker", "worker-pw")])
    def test_the_worker_role_cannot_read(
        self, seeded: OperatorDb, role: str, password: str
    ) -> None:
        outcome = self._as(
            seeded, role, password, "SELECT count(*) FROM manual_stage_readings"
        )
        assert outcome.permission_denied, outcome  # type: ignore[attr-defined]

    def test_the_api_role_cannot_write(self, seeded: OperatorDb) -> None:
        outcome = self._as(
            seeded, "sapphire_api", "api-pw", "DELETE FROM manual_stage_readings"
        )
        assert outcome.permission_denied, outcome  # type: ignore[attr-defined]


class TestStorageConstraints:
    def test_one_current_row_per_station_and_timestamp(
        self, seeded: OperatorDb
    ) -> None:
        with seeded.owner.begin() as conn, pytest.raises(sa.exc.IntegrityError):
            conn.execute(
                sa.text(
                    "INSERT INTO manual_stage_readings (station_id, timestamp, "
                    "stage_m, delivery_id, source_file, stage_reference, "
                    "imported_by, imported_at) VALUES (:s447, "
                    "'2024-01-01T02:15Z', 0.9, 'other', 'f', "
                    "'assumed_same_as_rating', 'op', now())"
                ),
                seeded.ids,
            )


class TestOperatorGuardIsTheDatabases:
    _INSERT = (
        "INSERT INTO manual_stage_readings (station_id, timestamp, stage_m, "
        "delivery_id, source_file, stage_reference, imported_by, imported_at) "
        "VALUES (:{station}, '2024-01-01T02:15Z', 0.05, 'x', 'f', "
        "'assumed_same_as_rating', 'op', now())"
    )

    def test_a_chwrr_station_is_accepted(self, db: OperatorDb) -> None:
        assert db.attempt([self._INSERT.format(station="s447")]).ok

    def test_another_tenants_station_is_refused_by_the_guard(
        self, db: OperatorDb
    ) -> None:
        outcome = db.attempt([self._INSERT.format(station="swiss")])
        assert outcome.refused_by_guard, outcome

    def test_the_insert_trigger_is_what_refuses_it(self, db: OperatorDb) -> None:
        with _trigger_disabled(db, "insert"):
            assert db.attempt([self._INSERT.format(station="swiss")]).ok

    def test_a_row_cannot_be_moved_to_another_tenants_station(
        self, seeded: OperatorDb
    ) -> None:
        # A valid paired supersede marker, so only the station check can refuse it.
        move = (
            "UPDATE manual_stage_readings SET station_id = :swiss, "
            "superseded_at = now(), superseded_by_delivery_id = 'x'"
        )
        with _station_column_granted(seeded):
            outcome = seeded.attempt([move])
            assert outcome.refused_by_guard, outcome
            with _trigger_disabled(seeded, "update"):
                assert seeded.attempt([move]).ok

    @pytest.mark.parametrize(
        "statement",
        [
            "UPDATE manual_stage_readings SET superseded_at = NULL, "
            "superseded_by_delivery_id = NULL WHERE delivery_id = 'old'",
            "UPDATE manual_stage_readings SET superseded_by_delivery_id = 'y' "
            "WHERE delivery_id = 'old'",
            "UPDATE manual_stage_readings SET superseded_at = now() "
            "WHERE delivery_id = 'old'",
            "UPDATE manual_stage_readings SET superseded_at = NULL, "
            "superseded_by_delivery_id = NULL WHERE delivery_id = 'seed'",
        ],
        ids=["clear", "retarget", "re-mark", "null-marker-on-current-row"],
    )
    def test_supersede_markers_cannot_be_cleared_or_retargeted(
        self, seeded: OperatorDb, statement: str
    ) -> None:
        with seeded.owner.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO manual_stage_readings (station_id, timestamp, "
                    "stage_m, delivery_id, source_file, stage_reference, "
                    "imported_by, imported_at, superseded_at, "
                    "superseded_by_delivery_id) VALUES (:s447, "
                    "'2024-01-01T03:15Z', 0.05, 'old', 'f', "
                    "'assumed_same_as_rating', 'op', now(), now(), 'seed')"
                ),
                seeded.ids,
            )
        outcome = seeded.attempt([statement])
        assert outcome.refused_by_guard, outcome
        with _trigger_disabled(seeded, "update"):
            assert seeded.attempt([statement]).ok


@contextmanager
def _trigger_disabled(db: OperatorDb, event: str) -> Iterator[None]:
    name = f"trg_manual_stage_readings_operator_guard_{event}"
    with db.owner.begin() as conn:
        conn.execute(
            sa.text(f"ALTER TABLE manual_stage_readings DISABLE TRIGGER {name}")
        )
    try:
        yield
    finally:
        with db.owner.begin() as conn:
            conn.execute(
                sa.text(f"ALTER TABLE manual_stage_readings ENABLE TRIGGER {name}")
            )


@contextmanager
def _station_column_granted(db: OperatorDb) -> Iterator[None]:
    with db.owner.begin() as conn:
        conn.execute(
            sa.text(
                "GRANT UPDATE (station_id) ON manual_stage_readings "
                "TO sapphire_operator"
            )
        )
    try:
        yield
    finally:
        with db.owner.begin() as conn:
            conn.execute(
                sa.text(
                    "REVOKE UPDATE (station_id) ON manual_stage_readings "
                    "FROM sapphire_operator"
                )
            )


class TestCommandBoundary:
    def _request(self, delivery_id: str = "m0-cli") -> ManualStageRequest:
        return ManualStageRequest(
            file=parse_staff_gauge(TEXT),
            sha256="d" * 64,
            source_file="GHT_447.txt",
            delivery_id=delivery_id,
            stage_reference="assumed_same_as_rating",
            supersede=False,
            tenant_code="chwrr",
            network="dhm",
            operator="op",
        )

    def _rows(self, db: OperatorDb) -> object:
        return db.scalar("SELECT count(*) FROM manual_stage_readings")

    def test_a_dry_run_rolls_back_and_apply_commits(
        self, db: OperatorDb, clean: None
    ) -> None:
        engine = db.engine()
        try:
            dry = run_import(
                self._request(), identity=CHWRR, engine=engine, apply=False, now=NOW
            )
            assert (dry.inserted, self._rows(db)) == (2, 0)
            run_import(
                self._request(), identity=CHWRR, engine=engine, apply=True, now=NOW
            )
            assert self._rows(db) == 2
        finally:
            engine.dispose()

    def test_only_the_operator_role_may_run_it(
        self, db: OperatorDb, clean: None
    ) -> None:
        with pytest.raises(ConfigurationError, match="operator role"):
            run_import(
                self._request(), identity=CHWRR, engine=db.owner, apply=True, now=NOW
            )
        assert self._rows(db) == 0

    @pytest.mark.parametrize("bad", ["", " ", " m0 "])
    def test_a_bad_delivery_id_is_refused_before_the_database(
        self, db: OperatorDb, bad: str
    ) -> None:
        with pytest.raises(ConfigurationError, match="delivery id"):
            self._request(bad)
        assert self._rows(db) == 0


class TestDowngradeRace:
    def test_downgrade_waits_for_a_concurrent_import_then_refuses(
        self, db: OperatorDb, clean: None
    ) -> None:
        migration = runpy.run_path(
            str(
                Path(__file__).resolve().parents[3]
                / "alembic/versions/0103_manual_stage_readings.py"
            )
        )
        outcome: list[BaseException | None] = []

        def downgrade() -> None:
            with db.owner.connect() as conn:
                transaction = conn.begin()
                try:
                    with Operations.context(MigrationContext.configure(conn)):
                        migration["downgrade"]()
                    outcome.append(None)
                except DBAPIError as exc:
                    outcome.append(exc)
                finally:
                    transaction.rollback()

        with db.owner.connect() as writer:
            writing = writer.begin()
            writer.execute(
                sa.text(
                    "INSERT INTO manual_stage_readings (station_id, timestamp, "
                    "stage_m, delivery_id, source_file, stage_reference, "
                    "imported_by, imported_at) VALUES (:s447, now(), 0.05, 'r', "
                    "'f', 'assumed_same_as_rating', 'op', now())"
                ),
                db.ids,
            )
            thread = threading.Thread(target=downgrade)
            thread.start()
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not _lock_waiter(db):
                time.sleep(0.05)
            assert _lock_waiter(db), "downgrade never queued behind the import"
            writing.commit()
            thread.join(timeout=30)
        assert len(outcome) == 1 and outcome[0] is not None
        assert "retained manual stage" in str(outcome[0])


class TestDowngradeDoesNotDeadlockWithAnImport:
    def test_a_lock_held_on_stations_makes_the_downgrade_time_out(
        self, db: OperatorDb
    ) -> None:
        migration = runpy.run_path(
            str(
                Path(__file__).resolve().parents[3]
                / "alembic/versions/0103_manual_stage_readings.py"
            )
        )
        outcome: list[BaseException | None] = []

        def downgrade() -> None:
            with db.owner.connect() as conn:
                transaction = conn.begin()
                try:
                    with Operations.context(MigrationContext.configure(conn)):
                        migration["downgrade"]()
                    outcome.append(None)
                except DBAPIError as exc:
                    outcome.append(exc)
                finally:
                    transaction.rollback()

        with db.owner.connect() as importer:
            reading = importer.begin()
            importer.execute(sa.text("LOCK TABLE stations IN ACCESS SHARE MODE"))
            thread = threading.Thread(target=downgrade)
            thread.start()
            try:
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline and not outcome:
                    time.sleep(0.1)
            finally:
                reading.rollback()
                thread.join(timeout=30)
        assert len(outcome) == 1
        assert outcome[0] is not None, "downgrade waited for the import forever"
        assert "lock timeout" in str(outcome[0])


def _lock_waiter(db: OperatorDb) -> bool:
    return bool(
        db.scalar(
            "SELECT count(*) FROM pg_locks WHERE NOT granted "
            "AND relation = 'manual_stage_readings'::regclass"
        )
    )
