"""Plan 545 M0b on a real bootstrapped Postgres: the operator import of CHWRR daily
discharge, the insert-only grants, and who may (not) read
`reference_daily_discharge`."""

from __future__ import annotations

import runpy
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.exc import DBAPIError

from sapphire_flow.adapters.dhm_files import parse_daily_flow
from sapphire_flow.cli.import_reference_discharge import run_import
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.services.reference_discharge_import import (
    ReferenceDischargeRequest,
    import_reference_discharge,
)
from sapphire_flow.store.audit_log_store import PgAuditLogStore
from sapphire_flow.store.reference_discharge_store import PgReferenceDischargeStore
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
HEAD = "Daily Flow of Station: 447 in m3/s\n2024\n"
TEXT = HEAD + "01/Jan/2024,5\n02/Jan/2024,6\n"
CHANGED = HEAD + "01/Jan/2024,5\n02/Jan/2024,6.5\n"
_SEED = (
    "INSERT INTO reference_daily_discharge (station_id, day, discharge_m3s, "
    "delivery_id, source_file, source_sha256, imported_by, imported_at) "
    "VALUES (:{station}, '2024-01-01', 5, 'seed', 'f', repeat('e', 64), 'op', now())"
)


def _request(
    text: str = TEXT, *, delivery_id: str = "m0b-a", sha: str = "b"
) -> ReferenceDischargeRequest:
    return ReferenceDischargeRequest(
        file=parse_daily_flow(text),
        sha256=sha * 64,
        source_file="DFL_447.txt",
        delivery_id=delivery_id,
        tenant_code="chwrr",
        network="dhm",
        operator="op",
    )


def _run(conn: sa.Connection, request: ReferenceDischargeRequest) -> object:
    return import_reference_discharge(
        request,
        identity=CHWRR,
        tenants=PgTenantStore(conn),
        stations=PgStationStore(conn),
        reference=PgReferenceDischargeStore(conn),
        audit=PgAuditLogStore(conn),
        now=NOW,
    )


@pytest.fixture
def seeded(db: OperatorDb) -> Iterator[OperatorDb]:  # noqa: F811
    with db.owner.begin() as conn:
        conn.execute(sa.text(_SEED.format(station="s447")), db.ids)
    yield db
    with db.owner.begin() as conn:
        conn.execute(sa.text("DELETE FROM reference_daily_discharge"))
        conn.execute(sa.text("DELETE FROM reference_discharge_deliveries"))


@pytest.fixture
def clean(db: OperatorDb) -> Iterator[None]:  # noqa: F811
    yield
    with db.owner.begin() as conn:
        conn.execute(sa.text("DELETE FROM reference_daily_discharge"))
        conn.execute(sa.text("DELETE FROM reference_discharge_deliveries"))


def _commit(db: OperatorDb, work: Callable[[sa.Connection], object]) -> None:  # noqa: F811
    engine = db.engine()
    try:
        with engine.begin() as conn:
            work(conn)
    finally:
        engine.dispose()


def _values(conn: sa.Connection) -> dict[str, float]:
    return {
        str(day): value
        for day, value in conn.execute(
            sa.text(
                "SELECT day, discharge_m3s FROM reference_daily_discharge ORDER BY day"
            )
        ).all()
    }


class TestOperatorImport:
    def test_import_writes_only_the_reference_table(self, db: OperatorDb) -> None:
        with _operator_transaction(db) as conn:
            observations = (
                conn.scalar(sa.text("SELECT count(*) FROM observations")) or 0
            )
            _run(conn, _request())
            assert _values(conn) == {"2024-01-01": 5.0, "2024-01-02": 6.0}
            assert conn.scalar(sa.text("SELECT count(*) FROM observations")) == (
                observations
            )

    def test_replay_and_overlap_in_fresh_transactions(
        self, db: OperatorDb, clean: None
    ) -> None:
        _commit(db, lambda c: _run(c, _request()))
        _commit(db, lambda c: _run(c, _request()))
        longer = TEXT + "03/Jan/2024,7\n"
        _commit(db, lambda c: _run(c, _request(longer, delivery_id="m0b-b", sha="c")))
        with _operator_transaction(db) as conn:
            assert _values(conn) == {
                "2024-01-01": 5.0,
                "2024-01-02": 6.0,
                "2024-01-03": 7.0,
            }

    def test_a_changed_value_is_refused_and_the_stored_one_stays(
        self, db: OperatorDb, clean: None
    ) -> None:
        _commit(db, lambda c: _run(c, _request()))
        with (
            _operator_transaction(db) as conn,
            pytest.raises(ConfigurationError, match="insert-only"),
        ):
            _run(conn, _request(CHANGED, delivery_id="m0b-b", sha="c"))
        with _operator_transaction(db) as conn:
            assert _values(conn)["2024-01-02"] == 6.0

    def test_the_station_lock_does_not_block_the_tenant_lock(
        self, db: OperatorDb
    ) -> None:
        with _operator_transaction(db) as a, db.owner.connect() as b:
            tb = b.begin()
            try:
                PgReferenceDischargeStore(a).lock_station(StationId(db.ids["s447"]))
                b.execute(sa.text("SET LOCAL lock_timeout = '150ms'"))
                PgTenantStore(b).lock_tenant(TenantId(db.ids["chwrr"]))
            finally:
                tb.rollback()


class TestDeliveryLedger:
    def test_an_all_overlap_delivery_still_binds_its_id_to_its_digest(
        self,
        db: OperatorDb,
        clean: None,  # noqa: F811
    ) -> None:
        _commit(db, lambda c: _run(c, _request()))
        _commit(db, lambda c: _run(c, _request(delivery_id="m0b-b", sha="c")))
        with (
            _operator_transaction(db) as conn,
            pytest.raises(ConfigurationError, match="different file"),
        ):
            _run(conn, _request(delivery_id="m0b-b", sha="d"))
        with _operator_transaction(db) as conn:
            assert (
                conn.scalar(
                    sa.text("SELECT count(*) FROM reference_discharge_deliveries")
                )
                == 2
            )


class TestOperatorGrantsAreNarrow:
    @pytest.mark.parametrize(
        "statement",
        [
            "UPDATE reference_daily_discharge SET discharge_m3s = 9",
            "UPDATE reference_daily_discharge SET delivery_id = 'x'",
            "DELETE FROM reference_daily_discharge",
            "TRUNCATE reference_daily_discharge",
            "UPDATE reference_discharge_deliveries SET rows_inserted = 0",
            "DELETE FROM reference_discharge_deliveries",
        ],
    )
    def test_operator_cannot_rewrite_or_delete_history(
        self, seeded: OperatorDb, statement: str
    ) -> None:
        outcome = seeded.attempt([statement])
        assert outcome.permission_denied, outcome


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
            seeded, "sapphire_api", "api-pw", "SELECT * FROM reference_daily_discharge"
        )
        assert outcome.ok, outcome  # type: ignore[attr-defined]

    def test_the_worker_role_cannot_read_so_training_and_forecasting_cannot(
        self, seeded: OperatorDb
    ) -> None:
        outcome = self._as(
            seeded,
            "sapphire_worker",
            "worker-pw",
            "SELECT count(*) FROM reference_daily_discharge",
        )
        assert outcome.permission_denied, outcome  # type: ignore[attr-defined]

    @pytest.mark.parametrize(
        "statement",
        [
            "DELETE FROM reference_daily_discharge",
            "UPDATE reference_daily_discharge SET discharge_m3s = 0",
        ],
    )
    def test_the_api_role_cannot_write(
        self, seeded: OperatorDb, statement: str
    ) -> None:
        outcome = self._as(seeded, "sapphire_api", "api-pw", statement)
        assert outcome.permission_denied, outcome  # type: ignore[attr-defined]


class TestRuntimeRolePrivileges:
    @pytest.mark.parametrize(
        "table",
        [
            "reference_daily_discharge",
            "reference_discharge_deliveries",
            "manual_stage_readings",
        ],
    )
    def test_only_the_api_role_may_read_the_restricted_tables(
        self,
        db: OperatorDb,
        table: str,  # noqa: F811
    ) -> None:
        def can(role: str, privilege: str) -> object:
            return db.scalar(
                f"SELECT has_table_privilege('{role}', '{table}', '{privilege}')"
            )

        assert can("sapphire_api", "SELECT") is True
        assert can("sapphire_worker", "SELECT") is False
        for role in ("sapphire_api", "sapphire_worker"):
            for privilege in ("INSERT", "UPDATE", "DELETE"):
                assert can(role, privilege) is False


class TestStorageConstraints:
    def test_one_value_per_station_and_day(self, seeded: OperatorDb) -> None:
        with seeded.owner.begin() as conn, pytest.raises(sa.exc.IntegrityError):
            conn.execute(sa.text(_SEED.format(station="s447")), seeded.ids)

    def test_negative_discharge_is_refused(self, db: OperatorDb) -> None:
        with db.owner.begin() as conn, pytest.raises(sa.exc.IntegrityError):
            conn.execute(
                sa.text(_SEED.format(station="s447").replace(", 5,", ", -1,")),
                db.ids,
            )


class TestOperatorGuardIsTheDatabases:
    def test_a_chwrr_station_is_accepted(self, db: OperatorDb) -> None:
        assert db.attempt([_SEED.format(station="s447")]).ok

    def test_another_tenants_station_is_refused_by_the_guard(
        self, db: OperatorDb
    ) -> None:
        outcome = db.attempt([_SEED.format(station="swiss")])
        assert outcome.refused_by_guard, outcome

    def test_the_insert_trigger_is_what_refuses_it(self, db: OperatorDb) -> None:
        with _trigger_disabled(db):
            assert db.attempt([_SEED.format(station="swiss")]).ok


@contextmanager
def _trigger_disabled(db: OperatorDb) -> Iterator[None]:
    name = "trg_reference_daily_discharge_operator_guard_insert"
    with db.owner.begin() as conn:
        conn.execute(
            sa.text(f"ALTER TABLE reference_daily_discharge DISABLE TRIGGER {name}")
        )
    try:
        yield
    finally:
        with db.owner.begin() as conn:
            conn.execute(
                sa.text(f"ALTER TABLE reference_daily_discharge ENABLE TRIGGER {name}")
            )


class TestCommandBoundary:
    def _rows(self, db: OperatorDb) -> object:
        return db.scalar("SELECT count(*) FROM reference_daily_discharge")

    def test_a_dry_run_rolls_back_and_apply_commits(
        self, db: OperatorDb, clean: None
    ) -> None:
        engine = db.engine()
        try:
            dry = run_import(
                _request(), identity=CHWRR, engine=engine, apply=False, now=NOW
            )
            assert (dry.inserted, self._rows(db)) == (2, 0)
            run_import(_request(), identity=CHWRR, engine=engine, apply=True, now=NOW)
            assert self._rows(db) == 2
        finally:
            engine.dispose()

    def test_only_the_operator_role_may_run_it(
        self, db: OperatorDb, clean: None
    ) -> None:
        with pytest.raises(ConfigurationError, match="operator role"):
            run_import(_request(), identity=CHWRR, engine=db.owner, apply=True, now=NOW)
        assert self._rows(db) == 0


class TestDowngradeRefusesWithRetainedRows:
    def test_downgrade_refuses_while_rows_remain(self, seeded: OperatorDb) -> None:
        migration = runpy.run_path(
            str(
                Path(__file__).resolve().parents[3]
                / "alembic/versions/0105_reference_daily_discharge.py"
            )
        )
        with seeded.owner.connect() as conn:
            transaction = conn.begin()
            try:
                with (
                    Operations.context(MigrationContext.configure(conn)),
                    pytest.raises(DBAPIError, match="retained reference"),
                ):
                    migration["downgrade"]()
            finally:
                transaction.rollback()
