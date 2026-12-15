"""Migration 0114 (M2d): the apply clamp 1 m -> 4 m in `level_correction_apply`, one
body template both ways, ACL converged (not asserted), and refusals on captured
evidence above 1 m."""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from alembic.config import Config

from alembic import command
from sapphire_flow.services.provisional_discharge import convert_provisional_discharge
from sapphire_flow.store.provisional_discharge_store import PgProvisionalDischargeStore
from tests.integration.db.test_migration_0110_level_correction_time_linear import (
    NEW_APPLY,
    container,  # noqa: F401
    properties,
)
from tests.integration.store.test_level_correction_evidence import record_for
from tests.integration.store.test_native_rating_forecasts import native_pair
from tests.integration.store.test_provisional_discharge_store import (
    NOW,
    permit_fixture,
    seed,
)
from tests.unit.services.level_correction_seam_support import (
    BEFORE_EXPIRY,
    fixed_correction,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from testcontainers.postgres import PostgresContainer

VALIDATE = "level_correction_validate(jsonb,text,uuid,timestamptz,jsonb,uuid)"
CONSTANT = {
    "offset_m": 3.1,
    "slope": 0.0,
    "pivot_stage_m": None,
    "range_min_m": None,
    "range_max_m": None,
}
_CALL = (
    "SELECT public.level_correction_apply(0.5, CAST(:lc AS jsonb), "
    "'2026-01-02T00:00:00Z')"
)
_LC = json.dumps({"method": "constant", **CONSTANT})


def _apply(conn: sa.Connection, lc: str = _LC) -> float | None:
    return conn.scalar(sa.text(_CALL), {"lc": lc})


def _seed_evidence(conn: sa.Connection, offset: float) -> None:
    _seed_native(conn, offset_m=offset)


def _seed_native(conn: sa.Connection, **record: Any) -> None:
    """A captured `rating_derived_discharge` row whose frozen correction is `record`
    (a surveyed constant unless a method is given)."""
    values: dict[str, Any] = (
        record
        if "method" in record
        else {
            "basis": "surveyed_datum",
            "surveyed_by": "surveyor",
            "survey_date": date(2026, 9, 1),
            "range_min_m": None,
            "range_max_m": None,
            "fit_start": None,
            "fit_end": None,
        }
        | record
    )
    native_pair(
        conn,
        level=3.15 if record.get("offset_m", 0) < 0 else 0.05,
        open_curve=True,
        correction=lambda sid: record_for(sid, **values),
    )


def _seed_provisional(conn: sa.Connection, value: float = 0.95, **record: Any) -> None:
    obs, curve, feed, proof = seed(conn, observed_at=BEFORE_EXPIRY, value=value)
    permit_fixture(conn, feed.tenant_id)
    correction = fixed_correction(
        curve,
        valid_from=BEFORE_EXPIRY - timedelta(days=2),
        **record,
    )
    corrected = convert_provisional_discharge(
        observation=obs,
        curves=[curve],
        feed_evidence=feed,
        reference_proof=proof,
        at=NOW,
        correction=correction,
    )
    PgProvisionalDischargeStore(conn).store_provisional_discharge(
        corrected, captured_at=NOW, correction=correction
    )


_SLOPE = {
    "method": "linear",
    "offset_m": 0.5,
    "slope": 0.2,
    "pivot_stage_m": 0.0,
    "range_min_m": -20.0,
    "range_max_m": 20.0,
}
_DRIFT_END = {
    "method": "linear_time",
    "offset_m": 0.0,
    "offset_end_m": 2.0,
    "range_min_m": None,
    "range_max_m": None,
}
_WINDOW = {"valid_to": BEFORE_EXPIRY + timedelta(days=8)}
_SMALL = {  # reach 0.1 + 0.1 * 0.1 = 0.11 m: both clamps agree
    "method": "linear",
    "offset_m": 0.1,
    "slope": 0.1,
    "pivot_stage_m": 0.0,
    "range_min_m": 0.0,
    "range_max_m": 0.1,
}


def _refuses(config: Config, action: Callable[[], None], message: str) -> None:
    with pytest.raises(sa.exc.DBAPIError, match=message):
        action()


def test_round_trip_clamps_at_four_then_one_and_restores_the_function(
    container: tuple[PostgresContainer, str],  # noqa: F811
) -> None:
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0113")
    engine = sa.create_engine(url)
    try:
        with engine.connect() as conn:
            before = properties(conn, (NEW_APPLY,))[NEW_APPLY]
            assert _apply(conn) == pytest.approx(1.5)
        command.upgrade(config, "0114")
        with engine.connect() as conn:
            during = properties(conn, (NEW_APPLY,))[NEW_APPLY]
            assert _apply(conn) == pytest.approx(3.6)
            assert _apply(
                conn, json.dumps({"method": "constant", **CONSTANT, "offset_m": 50})
            ) == pytest.approx(4.5)
        command.downgrade(config, "0113")
        with engine.connect() as conn:
            after = properties(conn, (NEW_APPLY,))[NEW_APPLY]
            assert _apply(conn) == pytest.approx(1.5)
    finally:
        engine.dispose()
    assert before == after
    assert during["body"] != before["body"]
    assert {k: v for k, v in during.items() if k != "body"} == {
        k: v for k, v in before.items() if k != "body"
    }
    assert (
        during["body"]
        .replace("-4::float8", "-1::float8")
        .replace("least(4::float8", "least(1::float8")
        == before["body"]
    )
    entries = during["acl"].strip("{}").split(",")
    assert not any(entry.startswith("=") for entry in entries)
    assert any(entry.startswith("sapphire_worker=X/") for entry in entries)


def test_upgrade_converges_a_public_execute_acl(
    container: tuple[PostgresContainer, str],  # noqa: F811
) -> None:
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0113")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(
                sa.text(f"GRANT EXECUTE ON FUNCTION public.{NEW_APPLY} TO PUBLIC")
            )
        command.upgrade(config, "0114")
        with engine.connect() as conn:
            acl = properties(conn, (NEW_APPLY,))[NEW_APPLY]["acl"]
        command.downgrade(config, "0113")
    finally:
        engine.dispose()
    entries = acl.strip("{}").split(",")
    assert not any(entry.startswith("=") for entry in entries), acl
    assert any(entry.startswith("sapphire_worker=X/") for entry in entries)


def test_a_no_acl_restore_needs_the_documented_acl_repair_before_0113(
    container: tuple[PostgresContainer, str],  # noqa: F811
) -> None:
    """`--no-acl` leaves only owner and PUBLIC on the functions (the worker role may
    already exist). 0113 refuses PUBLIC; the runbook REVOKE alone then trips its
    worker check, so the documented step also re-grants the worker on the validator;
    the upgrade then reaches head and 0114 re-grants the worker on the apply
    function."""
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0112")
    engine = sa.create_engine(url)
    functions = (f"public.{NEW_APPLY}", f"public.{VALIDATE}")
    listed = ", ".join(functions)
    try:
        with engine.begin() as conn:
            conn.execute(
                sa.text(f"REVOKE ALL ON FUNCTION {listed} FROM sapphire_worker")
            )
            conn.execute(sa.text(f"GRANT EXECUTE ON FUNCTION {listed} TO PUBLIC"))
        with pytest.raises(sa.exc.DBAPIError, match="executable by PUBLIC"):
            command.upgrade(config, "0113")
        with engine.begin() as conn:
            conn.execute(sa.text(f"REVOKE ALL ON FUNCTION {listed} FROM PUBLIC"))
        with pytest.raises(sa.exc.DBAPIError, match="lost EXECUTE"):
            command.upgrade(config, "0113")
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    f"GRANT EXECUTE ON FUNCTION public.{VALIDATE} TO sapphire_worker"
                )
            )
        command.upgrade(config, "head")
        with engine.connect() as conn:
            acls = properties(conn, (NEW_APPLY, VALIDATE))
            assert _apply(conn) == pytest.approx(3.6)
    finally:
        engine.dispose()
    for signature in (NEW_APPLY, VALIDATE):
        entries = (acls[signature]["acl"] or "").strip("{}").split(",")
        assert not any(entry.startswith("=") for entry in entries)
        assert any(entry.startswith("sapphire_worker=X/") for entry in entries)


def test_downgrade_repairs_the_acl_too(
    container: tuple[PostgresContainer, str],  # noqa: F811
) -> None:
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0114")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    f"REVOKE ALL ON FUNCTION public.{NEW_APPLY} FROM sapphire_worker"
                )
            )
            conn.execute(
                sa.text(f"GRANT EXECUTE ON FUNCTION public.{NEW_APPLY} TO PUBLIC")
            )
        command.downgrade(config, "0113")
        with engine.connect() as conn:
            acl = properties(conn, (NEW_APPLY,))[NEW_APPLY]["acl"]
    finally:
        engine.dispose()
    entries = acl.strip("{}").split(",")
    assert not any(entry.startswith("=") for entry in entries), acl
    assert any(entry.startswith("sapphire_worker=X/") for entry in entries)


_REFUSED_CASES = {
    "native-offset": lambda c: _seed_native(c, offset_m=3.1),
    "native-negative-offset": lambda c: _seed_native(c, offset_m=-3.1),
    "native-slope-driven": lambda c: _seed_native(c, **_SLOPE),
    "native-end-offset-only": lambda c: _seed_native(c, **_DRIFT_END, valid_to=_end()),
    "provisional-offset": lambda c: _seed_provisional(
        c, value=0.2, offset_m=1.05, range_min_m=-5.0, range_max_m=5.0
    ),
    "provisional-slope-driven": lambda c: _seed_provisional(
        c, **(_SLOPE | {"range_min_m": -20.0, "range_max_m": 20.0})
    ),
    "provisional-end-offset-only": lambda c: _seed_provisional(
        c, **_DRIFT_END, **_WINDOW
    ),
}


def _end() -> Any:
    from tests.integration.store.test_level_correction_time_linear import END

    return END


@pytest.mark.parametrize("case", list(_REFUSED_CASES))
def test_upgrade_refuses_while_captured_evidence_could_differ_under_the_new_clamp(
    container: tuple[PostgresContainer, str],  # noqa: F811
    case: str,
) -> None:
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0113")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            _REFUSED_CASES[case](conn)
            before = properties(conn, (NEW_APPLY,))
        _refuses(config, lambda: command.upgrade(config, "0114"), "upgrade refused")
        with engine.connect() as conn:
            assert properties(conn, (NEW_APPLY,)) == before
            assert _apply(conn) == pytest.approx(1.5)
    finally:
        engine.dispose()


@pytest.mark.parametrize("case", list(_REFUSED_CASES))
def test_downgrade_refuses_while_captured_evidence_could_differ_under_the_old_clamp(
    container: tuple[PostgresContainer, str],  # noqa: F811
    case: str,
) -> None:
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0114")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            _REFUSED_CASES[case](conn)
            before = properties(conn, (NEW_APPLY, VALIDATE))
        _refuses(config, lambda: command.downgrade(config, "0113"), "downgrade refused")
        with engine.connect() as conn:
            assert properties(conn, (NEW_APPLY, VALIDATE)) == before
            assert _apply(conn) == pytest.approx(3.6)
    finally:
        engine.dispose()


@pytest.mark.parametrize("kind", ["native", "provisional"])
def test_evidence_the_two_clamps_treat_alike_does_not_block_either_direction(
    container: tuple[PostgresContainer, str],  # noqa: F811
    kind: str,
) -> None:
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0113")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            if kind == "native":
                _seed_native(conn, **_SMALL)
            else:
                _seed_provisional(conn, **(_SMALL | {"range_min_m": 0.0}))
        command.upgrade(config, "0114")
        command.downgrade(config, "0113")
    finally:
        engine.dispose()


def test_downgrade_is_not_blocked_by_live_rows_above_one_metre_or_small_evidence(
    container: tuple[PostgresContainer, str],  # noqa: F811
) -> None:
    """A live 3.1 m row is valid at 0113 (0113's own downgrade refuses on it); evidence
    within 1 m never blocks."""
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0114")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            _seed_evidence(conn, 0.2)
            sid = conn.scalar(sa.text("SELECT id FROM stations LIMIT 1"))
            conn.execute(
                sa.text(
                    "INSERT INTO level_corrections (station_id, method, offset_m, "
                    "valid_from, basis, reason, requested_by, created_at, "
                    "surveyed_by, survey_date) VALUES (:s, 'constant', 3.1, "
                    "'2026-01-01', 'surveyed_datum', 'r', 'x', now(), 'sv', "
                    "'2026-01-01')"
                ),
                {"s": sid},
            )
        command.downgrade(config, "0113")
        with engine.connect() as conn:
            assert _apply(conn) == pytest.approx(1.5)
            count: Any = conn.scalar(sa.text("SELECT count(*) FROM level_corrections"))
        assert count == 1
        with pytest.raises(sa.exc.DBAPIError, match="downgrade refused"):
            command.downgrade(config, "0112")
    finally:
        engine.dispose()
