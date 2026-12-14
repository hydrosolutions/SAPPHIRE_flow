"""Gauge-link plan M2a on a real bootstrapped Postgres: the operator writes zero
points; the database, not Python, keeps the tenant limit, the immutable columns and
the missing DELETE / TRUNCATE; the runtime logins stay read-only."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from sapphire_flow.cli.gauge_zero_points import _parser, run_command
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.store.gauge_link_store import PgGaugeLinkWriter
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ids import StationId
from tests.integration.db.dhm_import_support import CHWRR
from tests.integration.db.test_operator_role import (
    OPERATOR,
    OPERATOR_PW,
    OperatorDb,
    _dml_privileges,
    _operator_transaction,
    _owner_ran,
    _trigger_definition,
)
from tests.integration.db.test_operator_role import db as db  # noqa: F401
from tests.integration.db.test_role_bootstrap import (
    role_harness as role_harness,  # noqa: F401
)

if TYPE_CHECKING:
    from collections.abc import Iterator

NOW = ensure_utc(datetime(2026, 12, 14, tzinfo=UTC))

_LOCATION = (
    "INSERT INTO gauge_locations (id, tenant_id, station_id) "
    "VALUES (gen_random_uuid(), :{tenant}, :{station})"
)
_ZERO_POINT = (
    "INSERT INTO gauge_zero_points (location_id, gauge_kind, datum_status, "
    "updated_by, updated_at) VALUES ({location}, '{kind}', 'assumed', 'x', now())"
)
_BOTH = "public.gauge_locations, public.gauge_zero_points"  # CASCADE reaches both
_LOCATION_OF = "(SELECT id FROM gauge_locations WHERE station_id = :{station})"


@pytest.fixture
def clean(db: OperatorDb) -> Iterator[None]:  # noqa: F811
    yield
    with db.owner.begin() as conn:
        conn.execute(sa.text("DELETE FROM gauge_zero_points"))
        conn.execute(sa.text("DELETE FROM gauge_locations"))


@pytest.fixture
def located(db: OperatorDb, clean: None) -> None:  # noqa: F811
    """Owner-written locations for a CHWRR station and for a Swiss one."""
    with db.owner.begin() as conn:
        for tenant, station in (
            ("chwrr", "s447"),
            ("chwrr", "s450"),
            ("swiss_tenant", "swiss"),
        ):
            conn.execute(
                sa.text(_LOCATION.format(tenant=tenant, station=station)), db.ids
            )
        conn.execute(
            sa.text(
                _ZERO_POINT.format(
                    location=_LOCATION_OF.format(station="s447"), kind="manual"
                )
            ),
            db.ids,
        )


@contextmanager
def _trigger_disabled(db: OperatorDb, table: str, event: str) -> Iterator[None]:  # noqa: F811
    name = f"trg_{table}_operator_guard_{event}"
    with db.owner.begin() as conn:
        conn.execute(sa.text(f"ALTER TABLE {table} DISABLE TRIGGER {name}"))
    try:
        yield
    finally:
        with db.owner.begin() as conn:
            conn.execute(sa.text(f"ALTER TABLE {table} ENABLE TRIGGER {name}"))


class TestOperatorWrites:
    def test_a_chwrr_station_gets_a_location_and_both_zero_points(
        self,
        db: OperatorDb,  # noqa: F811
        clean: None,
    ) -> None:
        assert db.attempt(
            [
                _LOCATION.format(tenant="chwrr", station="s447"),
                _ZERO_POINT.format(
                    location=_LOCATION_OF.format(station="s447"), kind="automatic"
                ),
                _ZERO_POINT.format(
                    location=_LOCATION_OF.format(station="s447"), kind="manual"
                ),
            ]
        ).ok

    def test_the_operator_can_update_a_zero_point(
        self,
        db: OperatorDb,  # noqa: F811
        located: None,
    ) -> None:
        assert db.attempt(
            [
                "UPDATE gauge_zero_points SET zero_point_masl = 1200.5, "
                "datum_status = 'confirmed', note = 'n', updated_by = 'op'"
            ]
        ).ok


class TestTenantGuard:
    def test_a_location_for_another_tenants_station_is_refused_by_the_guard(
        self,
        db: OperatorDb,  # noqa: F811
        clean: None,
    ) -> None:
        statement = _LOCATION.format(tenant="swiss_tenant", station="swiss")
        assert db.attempt([statement]).refused_by_guard
        with _trigger_disabled(db, "gauge_locations", "insert"):
            assert db.attempt([statement]).ok

    def test_a_zero_point_on_another_tenants_location_is_refused_by_the_guard(
        self,
        db: OperatorDb,  # noqa: F811
        located: None,
    ) -> None:
        statement = _ZERO_POINT.format(
            location=_LOCATION_OF.format(station="swiss"), kind="automatic"
        )
        assert db.attempt([statement]).refused_by_guard
        with _trigger_disabled(db, "gauge_zero_points", "insert"):
            assert db.attempt([statement]).ok

    def test_an_update_of_another_tenants_zero_point_is_refused_by_the_guard(
        self,
        db: OperatorDb,  # noqa: F811
        located: None,
    ) -> None:
        with db.owner.begin() as conn:
            conn.execute(
                sa.text(
                    _ZERO_POINT.format(
                        location=_LOCATION_OF.format(station="swiss"), kind="manual"
                    )
                ),
                db.ids,
            )
        statement = (
            "UPDATE gauge_zero_points SET note = 'x' WHERE location_id = "
            + _LOCATION_OF.format(station="swiss")
        )
        assert db.attempt([statement]).refused_by_guard
        with _trigger_disabled(db, "gauge_zero_points", "update"):
            assert db.attempt([statement]).ok


class TestImmutableColumns:
    @pytest.mark.parametrize(
        "assignment",
        [
            "gauge_kind = 'automatic'",
            "location_id = " + _LOCATION_OF.format(station="s450"),
            "id = gen_random_uuid()",
        ],
        ids=["kind", "location", "id"],
    )
    def test_the_operator_cannot_change_the_identity_of_a_zero_point(
        self,
        db: OperatorDb,  # noqa: F811
        located: None,
        assignment: str,
    ) -> None:
        statement = f"UPDATE gauge_zero_points SET {assignment}"
        assert db.attempt([statement]).refused_by_guard
        with _trigger_disabled(db, "gauge_zero_points", "update"):
            assert db.attempt([statement]).ok


class TestNoDeleteNoTruncateNoLocationUpdate:
    @pytest.mark.parametrize(
        "statement",
        [
            "DELETE FROM gauge_zero_points",
            "DELETE FROM gauge_locations",
            "TRUNCATE gauge_zero_points",
            "TRUNCATE gauge_locations CASCADE",
            "UPDATE gauge_locations SET name = 'x'",
        ],
    )
    def test_the_operator_lacks_the_privilege(
        self,
        db: OperatorDb,  # noqa: F811
        located: None,
        statement: str,
    ) -> None:
        assert db.attempt([statement]).permission_denied

    @pytest.mark.parametrize("table", ["gauge_zero_points", "gauge_locations"])
    def test_the_truncate_guard_refuses_even_with_the_grant(
        self,
        db: OperatorDb,  # noqa: F811
        located: None,
        table: str,
    ) -> None:
        with _owner_ran(
            db,
            [f"GRANT TRUNCATE ON {_BOTH} TO {OPERATOR}"],
            [f"REVOKE TRUNCATE ON {_BOTH} FROM {OPERATOR}"],
        ):
            outcome = db.attempt([f"TRUNCATE public.{table} CASCADE"])
        assert outcome.refused_by_guard, outcome
        assert "may not TRUNCATE" in outcome.message


class TestRuntimeLoginsStayReadOnly:
    @pytest.mark.parametrize(
        ("role", "password"),
        [("sapphire_api", "api-pw"), ("sapphire_worker", "worker-pw")],
    )
    def test_read_yes_write_no(
        self,
        db: OperatorDb,  # noqa: F811
        located: None,
        role: str,
        password: str,
    ) -> None:
        engine = sa.create_engine(
            db.harness.role_url(role, password), poolclass=sa.pool.NullPool
        )
        try:
            assert db.attempt(
                ["SELECT count(*) FROM gauge_zero_points"], engine=engine
            ).ok
            for statement in (
                _LOCATION.format(tenant="chwrr", station="s450"),
                "UPDATE gauge_zero_points SET note = 'x'",
                "DELETE FROM gauge_zero_points",
            ):
                assert db.attempt([statement], engine=engine).permission_denied
        finally:
            engine.dispose()


class TestCommandBoundary:
    def _args(self, *extra: str, station: str = "447", apply: bool = False) -> object:
        return _parser().parse_args(
            [
                "--tenant",
                "chwrr",
                "--station",
                station,
                "--operator",
                "op-handle",
                *(["--apply"] if apply else []),
                "set",
                *extra,
            ]
        )

    def _run(self, db: OperatorDb, args: object, *, apply: bool) -> None:  # noqa: F811
        engine = db.engine()
        try:
            run_command(args, identity=CHWRR, engine=engine, apply=apply, now=NOW)  # type: ignore[arg-type]
        finally:
            engine.dispose()

    def _rows(self, db: OperatorDb) -> object:  # noqa: F811
        return db.scalar("SELECT count(*) FROM gauge_zero_points")

    def _audits(self, db: OperatorDb) -> int:  # noqa: F811
        return int(
            db.scalar(  # type: ignore[arg-type]
                "SELECT count(*) FROM audit_log "
                "WHERE event_type = 'gauge_zero_point_set'"
            )
        )

    def test_a_dry_run_writes_nothing_and_apply_writes_row_and_audit(
        self,
        db: OperatorDb,  # noqa: F811
        clean: None,
    ) -> None:
        args = self._args("--kind", "manual", "--zero-point-masl", "1200.5")
        audits = self._audits(db)
        self._run(db, args, apply=False)
        assert self._audits(db) == audits
        assert (self._rows(db), db.scalar("SELECT count(*) FROM gauge_locations")) == (
            0,
            0,
        )
        self._run(db, args, apply=True)
        assert self._rows(db) == 1
        assert self._audits(db) == audits + 1
        row = db.scalar(
            "SELECT detail->>'operator' || '/' || actor_type || '/' || "
            "(detail->'new'->>'zero_point_masl') FROM audit_log "
            "WHERE event_type = 'gauge_zero_point_set' ORDER BY id DESC LIMIT 1"
        )
        assert row == "op-handle/system/1200.5"

    def test_a_second_set_updates_the_row_and_audits_the_old_value(
        self,
        db: OperatorDb,  # noqa: F811
        clean: None,
    ) -> None:
        audits = self._audits(db)
        self._run(
            db,
            self._args(
                "--kind",
                "automatic",
                "--zero-point-masl",
                "1200",
                "--feed-offset-m",
                "0.05",
            ),
            apply=True,
        )
        self._run(
            db,
            self._args("--kind", "automatic", "--status", "confirmed", "--note", "n"),
            apply=True,
        )
        assert self._rows(db) == 1
        assert self._audits(db) == audits + 2
        assert (
            db.scalar(
                "SELECT datum_status || '/' || feed_offset_m || '/' || note "
                "FROM gauge_zero_points"
            )
            == "confirmed/0.05/n"
        )
        assert (
            db.scalar(
                "SELECT detail->'old'->>'datum_status' FROM audit_log "
                "WHERE event_type = 'gauge_zero_point_set' ORDER BY id DESC LIMIT 1"
            )
            == "assumed"
        )

    def test_another_tenants_station_is_refused_and_leaves_nothing(
        self,
        db: OperatorDb,  # noqa: F811
        clean: None,
    ) -> None:
        with pytest.raises(ConfigurationError):
            self._run(
                db,
                self._args(
                    "--kind", "manual", "--zero-point-masl", "1", station="2009"
                ),
                apply=True,
            )
        assert self._rows(db) == 0

    def test_only_the_operator_role_may_run_it(
        self,
        db: OperatorDb,  # noqa: F811
        clean: None,
    ) -> None:
        with pytest.raises(ConfigurationError, match="operator role"):
            run_command(
                self._args("--kind", "manual", "--zero-point-masl", "1"),  # type: ignore[arg-type]
                identity=CHWRR,
                engine=db.owner,
                apply=True,
                now=NOW,
            )
        assert self._rows(db) == 0


class TestStationLock:
    def test_a_command_waits_for_the_station_lock(
        self,
        db: OperatorDb,  # noqa: F811
        clean: None,
    ) -> None:
        station = StationId(db.ids["s447"])
        with _operator_transaction(db) as a, db.owner.connect() as b:
            tb = b.begin()
            try:
                PgGaugeLinkWriter(b).lock_station(station)
                a.execute(sa.text("SET LOCAL lock_timeout = '300ms'"))
                with pytest.raises(sa.exc.OperationalError, match="lock timeout"):
                    PgGaugeLinkWriter(a).lock_station(station)
            finally:
                tb.rollback()


class TestBootstrapCountsTheGaugeGuardsSeparately:
    _OLDER = (
        "trg_observations_operator_guard_delete",
        "trg_rating_curves_operator_guard_delete",
    )

    def test_surviving_gauge_truncate_guards_cannot_offset_two_missing_older_ones(
        self,
        db: OperatorDb,  # noqa: F811
    ) -> None:
        saved = {name: _trigger_definition(db, name) for name in self._OLDER}
        gauge = {
            name: _trigger_definition(db, name)
            for name in (
                "trg_gauge_locations_operator_guard_insert",
                "trg_gauge_locations_operator_guard_update",
                "trg_gauge_zero_points_operator_guard_insert",
                "trg_gauge_zero_points_operator_guard_update",
            )
        }
        function_defs = {
            name: str(
                db.scalar("SELECT pg_get_functiondef(CAST(:n AS regproc))", n=name)
            )
            for name in (
                "public.operator_guard_gauge_location_row",
                "public.operator_guard_gauge_zero_point_row",
            )
        }
        with db.owner.begin() as conn:
            for name in self._OLDER:
                table = "observations" if "observations" in name else "rating_curves"
                conn.execute(sa.text(f"DROP TRIGGER {name} ON {table}"))
            for name in gauge:
                table = (
                    "gauge_locations" if "_locations_" in name else "gauge_zero_points"
                )
                conn.execute(sa.text(f"DROP TRIGGER {name} ON {table}"))
            for name in function_defs:
                conn.execute(sa.text(f"DROP FUNCTION {name}()"))
        try:
            result = db.harness.run_bootstrap(
                "api-pw", "worker-pw", "backup-pw", operator_password=OPERATOR_PW
            )
            assert result.returncode == 0, result.stderr
            assert "guard trigger" in result.stderr
            assert _dml_privileges(db) == []
        finally:
            with db.owner.begin() as conn:
                for definition in function_defs.values():
                    conn.execute(sa.text(definition))
                for definition in (*saved.values(), *gauge.values()):
                    conn.execute(sa.text(definition))
            db.bootstrap()
        assert _dml_privileges(db)
