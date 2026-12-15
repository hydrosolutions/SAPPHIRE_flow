"""Migration 0113 (M2c): offset limit 4 m on the CHECK and the evidence validator, and
the rating-table pairing column with its same-station composite FK."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.config import Config
from testcontainers.postgres import PostgresContainer

from alembic import command
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ids import LevelCorrectionId, StationId
from sapphire_flow.types.level_correction import LevelCorrection
from tests.integration.store.test_native_rating_forecasts import native_pair

if TYPE_CHECKING:
    from collections.abc import Iterator

VALIDATE = "level_correction_validate(jsonb,text,uuid,timestamptz,jsonb,uuid)"
_AT = datetime(2026, 6, 1, tzinfo=UTC)
_INSERT = (
    "INSERT INTO level_corrections (station_id, method, offset_m, offset_end_m, "
    "valid_from, valid_to, basis, reason, requested_by, created_at, surveyed_by, "
    "survey_date, rating_curve_id) VALUES (:s, :m, :o, :e, '2026-01-01', :t, "
    "'surveyed_datum', 'r', 'x', now(), 'sv', '2026-01-01', :c)"
)
_OLD_INSERT = _INSERT.replace(", rating_curve_id", "").replace(", :c)", ")")


@pytest.fixture
def container(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[PostgresContainer, str]]:
    with PostgresContainer("postgis/postgis:16-3.4") as pg:
        url = pg.get_connection_url().replace("+psycopg2", "+psycopg")
        monkeypatch.setenv("DATABASE_URL", url)
        engine = sa.create_engine(url, isolation_level="AUTOCOMMIT")
        with engine.connect() as conn:
            conn.execute(sa.text("CREATE ROLE sapphire_api NOLOGIN"))
            conn.execute(sa.text("CREATE ROLE sapphire_worker NOLOGIN"))
        engine.dispose()
        yield pg, url


def _function(conn: sa.Connection) -> dict[str, Any]:
    row = (
        conn.execute(
            sa.text(
                "SELECT pg_get_functiondef(p.oid) AS body, p.prosecdef, p.provolatile,"
                " p.proconfig, p.proacl::text AS acl, pg_get_userbyid(p.proowner) "
                "AS owner FROM pg_proc p WHERE p.oid = to_regprocedure(:s)"
            ),
            {"s": f"public.{VALIDATE}"},
        )
        .mappings()
        .one()
    )
    return dict(row)


def _bounds(conn: sa.Connection) -> str:
    return str(
        conn.scalar(
            sa.text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'ck_level_corrections_bounds'"
            )
        )
    )


def _stations_and_curve(conn: sa.Connection) -> tuple[StationId, StationId, Any]:
    native_pair(conn, open_curve=True)
    curve = conn.execute(
        sa.text("SELECT id, station_id FROM rating_curves LIMIT 1")
    ).one()
    other = conn.scalar(
        sa.text("SELECT id FROM stations WHERE id <> :s LIMIT 1"),
        {"s": curve.station_id},
    )
    return StationId(curve.station_id), StationId(other), curve.id


def _row(conn: sa.Connection, station: Any, **kw: Any) -> None:
    params = {"s": station, "m": "constant", "o": 0.1, "e": None, "t": None, "c": None}
    conn.execute(sa.text(_INSERT), params | kw)


def _evidence(patch: dict[str, Any], **overrides: Any) -> tuple[str, str, str]:
    station = StationId(uuid4())
    base: dict[str, Any] = {
        "id": LevelCorrectionId(uuid4()),
        "station_id": station,
        "method": "constant",
        "offset_m": -3.1,
        "slope": 0.0,
        "pivot_stage_m": None,
        "range_min_m": None,
        "range_max_m": None,
        "valid_from": ensure_utc(datetime(2026, 1, 1, tzinfo=UTC)),
        "valid_to": None,
        "basis": "surveyed_datum",
        "reason": "r",
        "requested_by": "x",
        "created_at": ensure_utc(datetime(2026, 1, 1, tzinfo=UTC)),
        "surveyed_by": "sv",
        "survey_date": datetime(2026, 1, 1).date(),
    }
    record = LevelCorrection(**(base | overrides))
    document = {
        "level_correction": record.freeze(0.0).to_evidence() | patch,
        "curve": {"valid_from": "2025-01-01T00:00:00+00:00", "valid_to": None},
        "reference": {"basis": "owner_assumed_same_zero", "offset_m": 0.0},
    }
    return json.dumps(document), str(station), json.dumps(document["reference"])


def _validate(
    conn: sa.Connection, patch: dict[str, Any] | None = None, **overrides: Any
) -> None:
    raw, station, ref = _evidence(patch or {}, **overrides)
    conn.execute(
        sa.text(
            f"SELECT public.{VALIDATE.split('(')[0]}("
            "CAST(:d AS jsonb), CAST(:d AS text), "
            "CAST(:s AS uuid), CAST(:at AS timestamptz), CAST(:r AS jsonb), "
            "CAST(NULL AS uuid))"
        ),
        {"d": raw, "s": station, "at": _AT, "r": ref},
    )


def test_round_trip_keeps_old_rows_and_restores_the_function_and_check(
    container: tuple[PostgresContainer, str],
) -> None:
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0112")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            sid, _, _ = _stations_and_curve(conn)
            conn.execute(
                sa.text(_OLD_INSERT),
                {"s": sid, "m": "constant", "o": 0.1, "e": None, "t": None},
            )
        with engine.connect() as conn:
            before, bounds_before = _function(conn), _bounds(conn)
        command.upgrade(config, "0113")
        with engine.connect() as conn:
            during, bounds_during = _function(conn), _bounds(conn)
            assert conn.scalar(
                sa.text("SELECT rating_curve_id IS NULL FROM level_corrections")
            )
        command.downgrade(config, "0112")
        with engine.connect() as conn:
            after, bounds_after = _function(conn), _bounds(conn)
            assert conn.scalar(sa.text("SELECT count(*) FROM level_corrections")) == 1
            assert (
                conn.scalar(
                    sa.text(
                        "SELECT count(*) FROM information_schema.columns WHERE "
                        "table_name = 'level_corrections' AND column_name = "
                        "'rating_curve_id'"
                    )
                )
                == 0
            )
    finally:
        engine.dispose()
    assert before == after and bounds_before == bounds_after
    assert "<= (1.0)" in bounds_before and "<= (4.0)" in bounds_during
    assert during["body"] != before["body"]
    assert {k: v for k, v in during.items() if k != "body"} == {
        k: v for k, v in before.items() if k != "body"
    }
    assert (
        during["body"]
        .replace("-4 AND 4", "-1 AND 1")
        .replace("offset_end_m')::float8)<=4", "offset_end_m')::float8)<=1")
        == before["body"]
    )


def test_check_and_fk_after_upgrade(container: tuple[PostgresContainer, str]) -> None:
    _, url = container
    command.upgrade(Config("alembic.ini"), "0113")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            sid, other, curve = _stations_and_curve(conn)
            _row(conn, sid, o=-3.1, c=curve)
        for kw, message in (
            ({"o": 4.5}, "ck_level_corrections_bounds"),
            ({"o": -4.01}, "ck_level_corrections_bounds"),
            ({"m": "linear_time", "e": 4.5, "t": "2026-02-01"}, "bounds"),
            ({"c": curve, "o": 0.2}, "fk_level_corrections_rating_curve"),
        ):
            station = other if "fk_" in message else sid
            with (
                engine.connect() as conn,
                pytest.raises(sa.exc.IntegrityError, match=message),
            ):
                _row(conn, station, **kw)
        with engine.begin() as conn:
            _row(conn, sid, m="linear_time", o=0.2, e=-3.1, t="2026-02-01", c=None)
        plain = uuid4()
        with engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO rating_curves (id, station_id, version, valid_from, "
                    "valid_to, points, interpolation, created_at) VALUES (:i, :s, 99, "
                    "'2000-01-01', '2001-01-01', CAST('[]' AS jsonb), 'linear', now())"
                ),
                {"i": plain, "s": sid},
            )
            _row(conn, sid, o=0.3, t="2026-03-01", c=plain)
        with (
            engine.connect() as conn,
            pytest.raises(
                sa.exc.IntegrityError, match="fk_level_corrections_rating_curve"
            ),
        ):
            conn.execute(
                sa.text("DELETE FROM rating_curves WHERE id = :c"), {"c": plain}
            )
    finally:
        engine.dispose()


def test_validator_accepts_up_to_four_and_keeps_its_grants(
    container: tuple[PostgresContainer, str],
) -> None:
    _, url = container
    command.upgrade(Config("alembic.ini"), "0112")
    engine = sa.create_engine(url)
    try:
        with engine.connect() as conn:
            acl_before = _function(conn)["acl"]
            with pytest.raises(sa.exc.DBAPIError, match="invalid level correction"):
                _validate(conn)
        command.upgrade(Config("alembic.ini"), "0113")
        with engine.connect() as conn:
            assert _function(conn)["acl"] == acl_before
            _validate(conn)
            _validate(conn, offset_m=4.0)
            _validate(
                conn,
                method="linear_time",
                offset_m=-3.1,
                offset_end_m=-3.1,
                valid_to=ensure_utc(datetime(2026, 12, 1, tzinfo=UTC)),
            )
            for bad in ({"offset_m": 4.01}, {"offset_m": -4.01}):
                with pytest.raises(sa.exc.DBAPIError, match="invalid level correction"):
                    _validate(conn, bad)
                conn.rollback()
            drift = {
                "method": "linear_time",
                "offset_m": 0.1,
                "offset_end_m": 0.2,
                "valid_to": ensure_utc(datetime(2026, 12, 1, tzinfo=UTC)),
            }
            with pytest.raises(sa.exc.DBAPIError, match="invalid level correction"):
                _validate(conn, {"offset_end_m": 4.01}, **drift)
            conn.rollback()
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "kw", [{"o": 3.1}, {"m": "linear_time", "o": 0.1, "e": -2.0, "t": "2026-02-01"}]
)
def test_downgrade_refuses_while_an_offset_exceeds_one_metre(
    container: tuple[PostgresContainer, str], kw: dict[str, Any]
) -> None:
    _, url = container
    config = Config("alembic.ini")
    command.upgrade(config, "0113")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            sid, _, _ = _stations_and_curve(conn)
            _row(conn, sid, **kw)
        with pytest.raises(sa.exc.DBAPIError, match="downgrade refused"):
            command.downgrade(config, "0112")
        with engine.connect() as conn:
            assert "<= (4.0)" in _bounds(conn)
    finally:
        engine.dispose()
