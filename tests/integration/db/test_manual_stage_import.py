"""Plan 545 M0 on a real bootstrapped Postgres: the operator import, the
supersede update, and who may (not) read `manual_stage_readings`."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from sapphire_flow.adapters.dhm_files import parse_staff_gauge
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
    from collections.abc import Iterator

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

    def test_replay_then_conflict_then_supersede_as_the_operator(
        self, db: OperatorDb
    ) -> None:
        with _operator_transaction(db) as conn:
            _run(conn)
            _run(conn)
            assert _count(conn) == 2
            with pytest.raises(Exception, match="--supersede"):
                _run(conn, CHANGED, delivery_id="m0-b")
        with _operator_transaction(db) as conn:
            _run(conn)
            _run(conn, CHANGED, delivery_id="m0-b", supersede=True)
            _run(conn)
            current = dict(
                conn.execute(
                    sa.text(
                        "SELECT stage_m, delivery_id FROM manual_stage_readings "
                        "WHERE superseded_at IS NULL ORDER BY stage_m"
                    )
                ).all()
            )
            assert current == {0.05: "m0-a", 0.07: "m0-b"}
            assert _count(conn) == 3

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
