"""Migration 0114 (M2d): the apply clamp 1 m -> 4 m in `level_correction_apply`, one
body template both ways, ACL converged (not asserted), and refusals on captured
evidence above 1 m."""

from __future__ import annotations

import json
from datetime import date
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from alembic.config import Config

from alembic import command
from tests.integration.db.test_migration_0110_level_correction_time_linear import (
    NEW_APPLY,
    container,  # noqa: F401
    properties,
)
from tests.integration.store.test_level_correction_evidence import record_for
from tests.integration.store.test_native_rating_forecasts import native_pair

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
    native_pair(
        conn,
        level=0.05 if offset > 0 else 3.15,
        open_curve=True,
        correction=lambda sid: record_for(
            sid,
            offset_m=offset,
            basis="surveyed_datum",
            surveyed_by="surveyor",
            survey_date=date(2026, 9, 1),
            range_min_m=None,
            range_max_m=None,
            fit_start=None,
            fit_end=None,
        ),
    )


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


def test_a_no_acl_restore_needs_the_revoke_before_0113_and_then_reaches_0114(
    container: tuple[PostgresContainer, str],  # noqa: F811
) -> None:
    """The documented runbook step: a dump at 0112 restored with `--no-acl` leaves
    PUBLIC EXECUTE, which 0113's assertion refuses; REVOKE first, then head."""
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0112")
    engine = sa.create_engine(url)
    functions = (f"public.{NEW_APPLY}", f"public.{VALIDATE}")
    try:
        with engine.begin() as conn:
            conn.execute(
                sa.text(f"GRANT EXECUTE ON FUNCTION {', '.join(functions)} TO PUBLIC")
            )
        with pytest.raises(sa.exc.DBAPIError, match="executable by PUBLIC"):
            command.upgrade(config, "0113")
        with engine.begin() as conn:
            conn.execute(
                sa.text(f"REVOKE ALL ON FUNCTION {', '.join(functions)} FROM PUBLIC")
            )
        command.upgrade(config, "head")
        with engine.connect() as conn:
            acls = properties(conn, (NEW_APPLY, VALIDATE))
            assert _apply(conn) == pytest.approx(3.6)
    finally:
        engine.dispose()
    for signature in (NEW_APPLY, VALIDATE):
        assert not any(
            entry.startswith("=")
            for entry in (acls[signature]["acl"] or "").strip("{}").split(",")
        )
    assert any(
        entry.startswith("sapphire_worker=X/")
        for entry in acls[NEW_APPLY]["acl"].strip("{}").split(",")
    )


@pytest.mark.parametrize("offset", [3.1, -3.1])
def test_upgrade_refuses_while_captured_evidence_has_an_offset_above_one_metre(
    container: tuple[PostgresContainer, str],  # noqa: F811
    offset: float,
) -> None:
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0113")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            _seed_evidence(conn, offset)
            before = properties(conn, (NEW_APPLY,))
        _refuses(config, lambda: command.upgrade(config, "0114"), "upgrade refused")
        with engine.connect() as conn:
            assert properties(conn, (NEW_APPLY,)) == before
            assert _apply(conn) == pytest.approx(1.5)
    finally:
        engine.dispose()


def test_downgrade_refuses_while_captured_evidence_has_an_offset_above_one_metre(
    container: tuple[PostgresContainer, str],  # noqa: F811
) -> None:
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0114")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            _seed_evidence(conn, 3.1)
            before = properties(conn, (NEW_APPLY, VALIDATE))
        _refuses(config, lambda: command.downgrade(config, "0113"), "downgrade refused")
        with engine.connect() as conn:
            assert properties(conn, (NEW_APPLY, VALIDATE)) == before
            assert _apply(conn) == pytest.approx(3.6)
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
