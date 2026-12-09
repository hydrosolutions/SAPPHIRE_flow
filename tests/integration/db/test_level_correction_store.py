"""Plan 545 M1 on a real bootstrapped Postgres: the operator writes level
corrections; the database, not Python, keeps tenant isolation and the overlap rule."""

from __future__ import annotations

import runpy
import threading
import time
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.exc import DBAPIError

from sapphire_flow.cli.level_corrections import _parser, run_command
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.store.level_correction_store import PgLevelCorrectionStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ids import LevelCorrectionId, StationId
from sapphire_flow.types.level_correction import (
    LevelCorrection,
    LevelCorrectionOverlapError,
)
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
T0 = ensure_utc(datetime(2026, 1, 1, tzinfo=UTC))

_INSERT = (
    "INSERT INTO level_corrections (station_id, method, offset_m, valid_from, "
    "valid_to, basis, reason, requested_by, created_at, range_min_m, range_max_m, "
    "fit_start, fit_end) VALUES (:{station}, 'constant', 0.1, '{start}', {end}, "
    "'estimated_from_pairs', 'r', 'someone', now(), 1, 3, '2025-01-01', '2025-06-01')"
)


def _sql(station: str, start: str, end: str | None) -> str:
    return _INSERT.format(
        station=station, start=start, end="NULL" if end is None else f"'{end}'"
    )


def _record(
    station: str,
    db: OperatorDb,
    start: datetime,
    end: datetime | None,
    **kw: object,  # noqa: F811
) -> LevelCorrection:
    base: dict[str, object] = {
        "id": LevelCorrectionId(uuid4()),
        "station_id": StationId(db.ids[station]),
        "method": "constant",
        "offset_m": 0.1,
        "slope": 0.0,
        "pivot_stage_m": None,
        "range_min_m": 1.0,
        "range_max_m": 3.0,
        "valid_from": ensure_utc(start),
        "valid_to": None if end is None else ensure_utc(end),
        "basis": "estimated_from_pairs",
        "reason": "pairs",
        "requested_by": "free text",
        "created_at": NOW,
        "fit_start": T0 - timedelta(days=60),
        "fit_end": T0 - timedelta(days=1),
    }
    base.update(kw)
    return LevelCorrection(**base)  # type: ignore[arg-type]


@pytest.fixture
def clean(db: OperatorDb) -> Iterator[None]:  # noqa: F811
    yield
    with db.owner.begin() as conn:
        conn.execute(sa.text("DELETE FROM level_corrections"))


class TestOperatorGuardIsTheDatabases:
    def test_a_chwrr_station_is_accepted(self, db: OperatorDb) -> None:  # noqa: F811
        assert db.attempt([_sql("s447", "2026-01-01", None)]).ok

    def test_another_tenants_station_is_refused_by_the_guard(
        self,
        db: OperatorDb,  # noqa: F811
    ) -> None:
        outcome = db.attempt([_sql("swiss", "2026-01-01", None)])
        assert outcome.refused_by_guard, outcome
        with _trigger_disabled(db, "insert"):
            assert db.attempt([_sql("swiss", "2026-01-01", None)]).ok

    @pytest.mark.parametrize(
        ("first", "second"),
        [
            (("2026-01-01", "2026-02-01"), ("2026-01-15", "2026-03-01")),
            (("2026-01-01", None), ("2026-02-01", "2026-03-01")),
            (("2026-02-01", "2026-03-01"), ("2026-01-01", None)),
            (("2026-01-01", None), ("2027-01-01", None)),
        ],
        ids=["closed-closed", "open-then-closed", "closed-then-open", "open-open"],
    )
    def test_every_overlap_is_refused(
        self,
        db: OperatorDb,  # noqa: F811
        first: tuple[str, str | None],
        second: tuple[str, str | None],
    ) -> None:
        outcome = db.attempt([_sql("s447", *first), _sql("s447", *second)])
        assert not outcome.ok
        assert outcome.pgcode in {"23P01", "23505"}, outcome

    def test_the_trigger_catches_what_the_unique_index_misses(
        self,
        db: OperatorDb,  # noqa: F811
    ) -> None:
        statements = [
            _sql("s447", "2026-01-01", "2026-02-01"),
            _sql("s447", "2026-01-15", "2026-03-01"),
        ]
        assert db.attempt(statements).pgcode == "23P01"
        with _trigger_disabled(db, "insert"):
            assert db.attempt(statements).ok

    def test_adjacent_half_open_intervals_are_accepted(
        self,
        db: OperatorDb,  # noqa: F811
    ) -> None:
        outcome = db.attempt(
            [
                _sql("s447", "2026-01-01", "2026-02-01"),
                _sql("s447", "2026-02-01", None),
            ]
        )
        assert outcome.ok, outcome

    def test_another_station_may_use_the_same_interval(
        self,
        db: OperatorDb,  # noqa: F811
    ) -> None:
        assert db.attempt(
            [_sql("s447", "2026-01-01", None), _sql("s450", "2026-01-01", None)]
        ).ok

    def test_an_insert_waits_for_the_station_lock(self, db: OperatorDb) -> None:  # noqa: F811
        with _operator_transaction(db) as a, db.owner.connect() as b:
            tb = b.begin()
            try:
                PgLevelCorrectionStore(b).lock_station(StationId(db.ids["s447"]))
                a.execute(sa.text("SET LOCAL lock_timeout = '300ms'"))
                with pytest.raises(sa.exc.OperationalError, match="lock timeout"):
                    a.execute(sa.text(_sql("s447", "2026-01-01", None)), db.ids)
            finally:
                tb.rollback()

    def test_an_ended_record_cannot_be_inserted_by_the_operator(
        self,
        db: OperatorDb,  # noqa: F811
    ) -> None:
        statement = (
            _sql("s447", "2026-01-01", "2026-02-01")
            .replace("fit_end)", "fit_end, ended_by, ended_at, end_reason)")
            .replace("'2025-06-01')", "'2025-06-01', 'x', now(), 'y')")
        )
        assert db.attempt([statement]).refused_by_guard


class TestEndOnly:
    @pytest.fixture
    def open_record(self, db: OperatorDb, clean: None) -> Iterator[None]:  # noqa: F811
        with db.owner.begin() as conn:
            conn.execute(sa.text(_sql("s447", "2026-01-01", None)), db.ids)
        yield

    def test_the_operator_can_end_an_open_record(
        self,
        db: OperatorDb,  # noqa: F811
        open_record: None,
    ) -> None:
        end = (
            "UPDATE level_corrections SET valid_to = '2026-03-01', ended_by = 'op', "
            "ended_at = now(), end_reason = 'x'"
        )
        assert db.attempt([end]).ok

    @pytest.mark.parametrize(
        "statement",
        [
            "UPDATE level_corrections SET offset_m = 0.5",
            "UPDATE level_corrections SET valid_from = '2025-01-01'",
            "UPDATE level_corrections SET reason = 'edited'",
            "UPDATE level_corrections SET station_id = station_id",
            "DELETE FROM level_corrections",
        ],
    )
    def test_the_operator_cannot_edit_or_delete(
        self,
        db: OperatorDb,  # noqa: F811
        open_record: None,
        statement: str,
    ) -> None:
        assert db.attempt([statement]).permission_denied

    def test_an_ended_record_cannot_be_ended_again(
        self,
        db: OperatorDb,  # noqa: F811
        open_record: None,
    ) -> None:
        end = (
            "UPDATE level_corrections SET valid_to = '2026-03-01', ended_by = 'op', "
            "ended_at = now(), end_reason = 'x'"
        )
        again = end.replace("2026-03-01", "2026-02-01")
        assert db.attempt([end, again]).refused_by_guard

    def test_an_end_without_markers_is_refused(
        self,
        db: OperatorDb,  # noqa: F811
        open_record: None,
    ) -> None:
        outcome = db.attempt(["UPDATE level_corrections SET valid_to = '2026-03-01'"])
        assert outcome.refused_by_guard


class TestStoreAndServiceAsTheOperator:
    def test_add_end_and_change_round_trip(
        self,
        db: OperatorDb,  # noqa: F811
        clean: None,
    ) -> None:
        first = _record("s447", db, datetime(2026, 1, 1, tzinfo=UTC), None)
        second = _record(
            "s447", db, datetime(2026, 3, 1, tzinfo=UTC), None, offset_m=0.2
        )
        with _operator_transaction(db) as conn:
            store = PgLevelCorrectionStore(conn)
            store.lock_station(first.station_id)
            store.add(first)
            store.end(
                first.id,
                valid_to=second.valid_from,
                ended_by="op",
                ended_at=NOW,
                end_reason="changed",
            )
            store.add(second)
            ended, current = store.fetch_for_station(first.station_id)
        assert ended.valid_to == second.valid_from and ended.ended_by == "op"
        assert current.offset_m == 0.2 and current.valid_to is None

    def test_the_store_refuses_an_overlap_before_the_database(
        self,
        db: OperatorDb,  # noqa: F811
        clean: None,
    ) -> None:
        with _operator_transaction(db) as conn:
            store = PgLevelCorrectionStore(conn)
            store.add(_record("s447", db, datetime(2026, 1, 1, tzinfo=UTC), None))
            with pytest.raises(LevelCorrectionOverlapError):
                store.add(
                    _record(
                        "s447",
                        db,
                        datetime(2026, 2, 1, tzinfo=UTC),
                        datetime(2026, 3, 1, tzinfo=UTC),
                    )
                )

    def test_a_surveyed_datum_round_trips(
        self,
        db: OperatorDb,  # noqa: F811
        clean: None,
    ) -> None:
        record = _record(
            "s447",
            db,
            datetime(2026, 1, 1, tzinfo=UTC),
            None,
            basis="surveyed_datum",
            range_min_m=None,
            range_max_m=None,
            fit_start=None,
            fit_end=None,
            surveyed_by="surveyor",
            survey_date=date(2026, 1, 2),
            stacks_on_proof_offset=True,
        )
        with _operator_transaction(db) as conn:
            store = PgLevelCorrectionStore(conn)
            store.add(record)
            assert store.fetch(record.id) == record

    def test_concurrent_adds_for_one_station_cannot_both_succeed(
        self,
        db: OperatorDb,  # noqa: F811
        clean: None,
    ) -> None:
        outcomes: list[str] = []

        def add(offset: float, pause: float) -> None:
            engine = db.engine()
            try:
                with engine.begin() as conn:
                    store = PgLevelCorrectionStore(conn)
                    store.lock_station(StationId(db.ids["s447"]))
                    time.sleep(pause)
                    store.add(
                        _record(
                            "s447",
                            db,
                            datetime(2026, 1, 1, tzinfo=UTC),
                            datetime(2026, 2, 1, tzinfo=UTC),
                            offset_m=offset,
                        )
                    )
                outcomes.append("added")
            except LevelCorrectionOverlapError:
                outcomes.append("refused")
            finally:
                engine.dispose()

        # The second thread queues on the station lock while the first still holds
        # it, then sees the first's committed row and is refused.
        first = threading.Thread(target=add, args=(0.1, 1.0))
        second = threading.Thread(target=add, args=(0.2, 0.0))
        first.start()
        time.sleep(0.4)
        second.start()
        for thread in (first, second):
            thread.join(timeout=30)
        with db.owner.connect() as conn:
            stored = conn.scalar(sa.text("SELECT count(*) FROM level_corrections"))
        assert stored == 1
        assert sorted(outcomes) == ["added", "refused"]


class TestCommandBoundary:
    def _args(self, db: OperatorDb, *extra: str, command: str = "add") -> object:  # noqa: F811
        return _parser().parse_args(
            [
                "--tenant",
                "chwrr",
                "--station",
                "447",
                "--operator",
                "op-handle",
                *extra[:0],
                command,
                *extra,
            ]
        )

    def _add_args(self, db: OperatorDb) -> object:  # noqa: F811
        return self._args(
            db,
            "--method",
            "constant",
            "--basis",
            "estimated_from_pairs",
            "--offset-m",
            "0.1",
            "--range-min-m",
            "1",
            "--range-max-m",
            "3",
            "--valid-from",
            "2026-01-01T00:00:00+00:00",
            "--reason",
            "pairs",
            "--requested-by",
            "someone",
            "--fit-start",
            "2025-01-01T00:00:00+00:00",
            "--fit-end",
            "2025-06-01T00:00:00+00:00",
        )

    def _rows(self, db: OperatorDb) -> object:  # noqa: F811
        return db.scalar("SELECT count(*) FROM level_corrections")

    def test_a_dry_run_rolls_back_and_apply_writes_a_system_audit_row(
        self,
        db: OperatorDb,  # noqa: F811
        clean: None,
    ) -> None:
        engine = db.engine()
        try:
            args = self._add_args(db)
            run_command(args, identity=CHWRR, engine=engine, apply=False, now=NOW)  # type: ignore[arg-type]
            assert self._rows(db) == 0
            run_command(args, identity=CHWRR, engine=engine, apply=True, now=NOW)  # type: ignore[arg-type]
            assert self._rows(db) == 1
        finally:
            engine.dispose()
        row = db.scalar(
            "SELECT detail->>'operator' || '/' || actor_type || '/' || "
            "(detail->>'requested_by_verified') FROM audit_log "
            "WHERE event_type = 'level_correction_added'"
        )
        assert row == "op-handle/system/false"

    def test_only_the_operator_role_may_run_it(
        self,
        db: OperatorDb,  # noqa: F811
        clean: None,
    ) -> None:
        with pytest.raises(ConfigurationError, match="operator role"):
            run_command(
                self._add_args(db),  # type: ignore[arg-type]
                identity=CHWRR,
                engine=db.owner,
                apply=True,
                now=NOW,
            )
        assert self._rows(db) == 0

    def test_the_api_role_can_read_a_record_but_not_write(
        self,
        db: OperatorDb,  # noqa: F811
        clean: None,
    ) -> None:
        with db.owner.begin() as conn:
            conn.execute(sa.text(_sql("s447", "2026-01-01", None)), db.ids)
        engine = sa.create_engine(
            db.harness.role_url("sapphire_api", "api-pw"), poolclass=sa.pool.NullPool
        )
        try:
            assert db.attempt(["SELECT * FROM level_corrections"], engine=engine).ok
            denied = db.attempt(["DELETE FROM level_corrections"], engine=engine)
            assert denied.permission_denied
        finally:
            engine.dispose()


class TestStationSettings:
    def test_defaults_are_the_pre_stage_two_behaviour(self, db: OperatorDb) -> None:  # noqa: F811
        row = db.scalar(
            "SELECT discharge_source || '/' || level_correction_active::text "
            "FROM stations WHERE code = '447'"
        )
        assert row == "manual_converted/false"

    def test_an_unknown_discharge_source_is_refused(self, db: OperatorDb) -> None:  # noqa: F811
        with db.owner.begin() as conn, pytest.raises(sa.exc.IntegrityError):
            conn.execute(sa.text("UPDATE stations SET discharge_source = 'guess'"))


@contextmanager
def _trigger_disabled(db: OperatorDb, event: str) -> Iterator[None]:  # noqa: F811
    name = f"trg_level_corrections_operator_guard_{event}"
    with db.owner.begin() as conn:
        conn.execute(sa.text(f"ALTER TABLE level_corrections DISABLE TRIGGER {name}"))
    try:
        yield
    finally:
        with db.owner.begin() as conn:
            conn.execute(
                sa.text(f"ALTER TABLE level_corrections ENABLE TRIGGER {name}")
            )


class TestDowngrade:
    def _downgrade(self, db: OperatorDb) -> BaseException | None:  # noqa: F811
        migration = runpy.run_path(
            str(
                Path(__file__).resolve().parents[3]
                / "alembic/versions/0104_level_corrections.py"
            )
        )
        with db.owner.connect() as conn:
            transaction = conn.begin()
            try:
                with Operations.context(MigrationContext.configure(conn)):
                    migration["downgrade"]()
                gone = conn.scalar(sa.text("SELECT to_regclass('level_corrections')"))
                columns = conn.scalar(
                    sa.text(
                        "SELECT count(*) FROM information_schema.columns WHERE "
                        "table_name = 'stations' AND column_name IN "
                        "('discharge_source', 'level_correction_active')"
                    )
                )
                assert (gone, columns) == (None, 0)
                return None
            except DBAPIError as exc:
                return exc
            finally:
                transaction.rollback()

    def test_an_empty_table_downgrades(self, db: OperatorDb) -> None:  # noqa: F811
        assert self._downgrade(db) is None

    def test_retained_records_refuse_the_downgrade(
        self,
        db: OperatorDb,  # noqa: F811
        clean: None,
    ) -> None:
        with db.owner.begin() as conn:
            conn.execute(sa.text(_sql("s447", "2026-01-01", None)), db.ids)
        outcome = self._downgrade(db)
        assert outcome is not None and "retained level corrections" in str(outcome)
