"""Plan 545 M3 on a real Postgres: the read-only diagnosis endpoint, its access
rules, tenant isolation, bounds, and that it writes nothing."""

from __future__ import annotations

import random
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING
from uuid import uuid4

import numpy as np
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from sapphire_flow.adapters.nepal_local_day import nepal_local_date
from sapphire_flow.api import app
from sapphire_flow.api import level_correction_diagnosis as diagnosis_module
from sapphire_flow.api.deps import get_connection
from sapphire_flow.api.routes import api_level_correction as routes_module
from sapphire_flow.api.security import Principal
from sapphire_flow.store.observation_store import PgObservationStore
from sapphire_flow.store.rating_curve_store import PgRatingCurveStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.tenant_store import PgTenantStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import (
    AccessTokenRole,
    InterpolationMethod,
    QcStatus,
)
from sapphire_flow.types.ids import RatingCurveId, StationId, TenantId
from sapphire_flow.types.rating_curve import RatingCurve
from sapphire_flow.types.tenant import Tenant
from tests.conftest import make_observation, make_station_config
from tests.integration.api.test_access_token_auth import _auth, _make_token

if TYPE_CHECKING:
    from collections.abc import Generator

URL = "/api/v1/stations/{sid}/level-correction/diagnosis"
WINDOW = {"from": "2025-01-01T00:00:00Z", "to": "2025-01-16T00:00:00Z"}
OFFSET = 0.08
RATING = [(0.0, 0.0), (1.0, 10.0), (2.0, 40.0), (4.0, 160.0)]
CHWRR_TENANT = TenantId(uuid4())
OTHER_TENANT = TenantId(uuid4())
_T0 = datetime(2025, 1, 1, tzinfo=UTC)


def _q(stage: float) -> float:
    xs, ys = zip(*RATING, strict=True)
    return float(np.interp(stage, xs, ys))


def _day_stage(day: date) -> float:
    return 1.0 + 0.1 * (day - date(2025, 1, 1)).days


@pytest.fixture
def client(db_connection: sa.Connection) -> Generator[TestClient, None, None]:
    def _conn() -> Generator[sa.Connection, None, None]:
        yield db_connection

    app.dependency_overrides[get_connection] = _conn
    with TestClient(app, raise_server_exceptions=True) as c:
        yield c
    app.dependency_overrides.pop(get_connection, None)


def _station(conn: sa.Connection, tenant: TenantId, seed: int) -> StationId:
    station = make_station_config(
        code=f"LC-{seed}", rng=random.Random(seed), tenant_id=tenant
    )
    PgStationStore(conn).store_station(station)
    return station.id


def register_tenants(db_connection: sa.Connection) -> None:
    store = PgTenantStore(db_connection)
    store.store_tenant(
        Tenant(
            id=CHWRR_TENANT,
            code=f"c{uuid4().hex[:8]}",
            name="C",
            created_at=ensure_utc(_T0),
        )
    )
    store.store_tenant(
        Tenant(
            id=OTHER_TENANT,
            code=f"o{uuid4().hex[:8]}",
            name="O",
            created_at=ensure_utc(_T0),
        )
    )


@pytest.fixture
def tenants(db_connection: sa.Connection) -> None:
    register_tenants(db_connection)


def _seed_rating(conn: sa.Connection, sid: StationId) -> None:
    PgRatingCurveStore(conn).store_rating_curve(
        RatingCurve(
            id=RatingCurveId(uuid4()),
            station_id=sid,
            version=1,
            valid_from=ensure_utc(datetime(2020, 1, 1, tzinfo=UTC)),
            valid_to=None,
            points=[{"water_level": h, "discharge": q} for h, q in RATING],
            interpolation=InterpolationMethod.LINEAR,
            uploaded_by=None,
            created_at=ensure_utc(_T0),
        )
    )


def _seed_series(
    conn: sa.Connection, sid: StationId, *, failed_every: int | None = None
) -> None:
    autos = []
    t = _T0
    index = 0
    while t < datetime(2025, 1, 16, tzinfo=UTC):
        stage = _day_stage(nepal_local_date(ensure_utc(t)))
        failed = failed_every is not None and index % failed_every == 0
        autos.append(
            make_observation(
                station_id=sid,
                parameter="water_level",
                value=stage,
                timestamp=ensure_utc(t),
                qc_status=QcStatus.QC_FAILED if failed else QcStatus.QC_PASSED,
                rng=random.Random(index),
            )
        )
        t += timedelta(minutes=10)
        index += 1
    PgObservationStore(conn).store_observations(autos)
    manual_rows = []
    reference_rows = []
    for offset_days in range(1, 15):  # 2 .. 15 January, complete Nepal days
        day = date(2025, 1, 1) + timedelta(days=offset_days)
        reference_rows.append({"s": sid, "d": day, "q": _q(_day_stage(day) + OFFSET)})
        for hour, minute in ((2, 15), (6, 15), (10, 15)):  # 08:00 12:00 16:00 NPT
            manual_rows.append(
                {
                    "s": sid,
                    "t": datetime(2025, 1, 1 + offset_days, hour, minute, tzinfo=UTC)
                    - timedelta(days=0),
                    "v": _day_stage(day) + OFFSET,
                }
            )
    conn.execute(
        sa.text(
            "INSERT INTO manual_stage_readings (station_id, timestamp, stage_m, "
            "delivery_id, source_file, stage_reference, imported_by, imported_at) "
            "VALUES (:s, :t, :v, 'd', 'f', 'assumed_same_as_rating', 'op', now())"
        ),
        manual_rows,
    )
    conn.execute(
        sa.text(
            "INSERT INTO reference_daily_discharge (station_id, day, discharge_m3s, "
            "delivery_id, source_file, source_sha256, imported_by, imported_at) "
            "VALUES (:s, :d, :q, 'd', 'f', repeat('a', 64), 'op', now())"
        ),
        reference_rows,
    )


@pytest.fixture
def seeded(db_connection: sa.Connection, tenants: None) -> StationId:
    sid = _station(db_connection, CHWRR_TENANT, 1)
    _seed_rating(db_connection, sid)
    _seed_series(db_connection, sid)
    return sid


def _token(
    conn: sa.Connection,
    sid: StationId,
    role: AccessTokenRole = AccessTokenRole.REVIEWER,
    tenant: TenantId = CHWRR_TENANT,
) -> dict[str, str]:
    # An admin token is always global (G4): tenant_id must be None.
    bound = None if role is AccessTokenRole.ADMIN else tenant
    scope = frozenset() if role is AccessTokenRole.ADMIN else frozenset({sid})
    return _auth(_make_token(conn, role=role, station_ids=scope, tenant_id=bound))


class TestDiagnosis:
    def test_reviewer_gets_the_stage_block_and_discharge_comparison(
        self, client: TestClient, db_connection: sa.Connection, seeded: StationId
    ) -> None:
        response = client.get(
            URL.format(sid=seeded), params=WINDOW, headers=_token(db_connection, seeded)
        )
        assert response.status_code == 200, response.text
        body = response.json()
        stage = body["stage"]
        assert stage["pair_count"] == 42
        assert stage["median_difference_m"] == pytest.approx(OFFSET, abs=1e-9)
        assert stage["recommended"] == "constant"
        assert stage["constant"]["offset_m"] == pytest.approx(OFFSET)
        assert body["inputs"]["automatic_readings"] == 15 * 144
        assert body["inputs"]["manual_stage_references"] == ["assumed_same_as_rating"]
        assert body["inputs"]["reference_days"] == 14
        assert "nothing is stored" in body["preview"]
        assert body["assumptions"] == ["feed_offset_assumed_zero"]
        assert stage["provisional"] is True
        assert all(
            s["provisional"] is (s["series"] != "manual")
            for s in body["discharge"]["series"]
        )
        assert all(e["provisional"] for e in body["discharge"]["effect"])
        by_name = {s["series"]: s for s in body["discharge"]["series"]}
        (raw,) = by_name["automatic_raw"]["sections"]
        (corrected,) = by_name["automatic_corrected"]["sections"]
        (manual,) = by_name["manual"]["sections"]
        assert raw["days_compared"] == 14
        assert raw["days_differing"] == 14
        assert raw["mean_difference_pct"] < -3
        assert corrected["days_differing"] == 0
        assert corrected["max_abs_difference_pct"] < 1e-6
        assert manual["days_differing"] == 0
        (effect,) = body["discharge"]["effect"]
        assert [r["label"] for r in effect["rows"]] == ["low", "median", "high"]
        assert all(r["gap"] is None for r in effect["rows"])
        assert all(r["difference_m3s"] > 0 for r in effect["rows"])
        assert any(g["code"] == "binding_not_read" for g in body["gaps"])

    def test_gauge_link_is_null_without_a_location_and_adds_nothing_else(
        self, client: TestClient, db_connection: sa.Connection, seeded: StationId
    ) -> None:
        headers = _token(db_connection, seeded)
        before = client.get(
            URL.format(sid=seeded), params=WINDOW, headers=headers
        ).json()
        assert before.pop("gauge_link") is None
        db_connection.execute(
            sa.text(
                """
                WITH l AS (
                    INSERT INTO gauge_locations (tenant_id, station_id)
                    SELECT tenant_id, id FROM stations WHERE id = :s RETURNING id)
                INSERT INTO gauge_zero_points (location_id, gauge_kind,
                    zero_point_masl, datum_status, feed_offset_m, updated_by,
                    updated_at)
                SELECT l.id, k, 12.5, st, f, 'test', now()
                FROM l, (VALUES ('automatic', 'assumed', 0.25::float8),
                                ('manual', 'confirmed', NULL::float8)) v(k, st, f)
                """
            ),
            {"s": seeded},
        )
        after = client.get(
            URL.format(sid=seeded), params=WINDOW, headers=headers
        ).json()
        link = after.pop("gauge_link")
        assert after == before
        assert link["automatic"] == {
            "zero_point_masl": 12.5,
            "datum_status": "assumed",
            "feed_offset_m": 0.25,
        }
        assert link["manual"] == {
            "zero_point_masl": 12.5,
            "datum_status": "confirmed",
            "feed_offset_m": None,
        }
        assert link["location_id"]

    def _set_link(
        self,
        conn: sa.Connection,
        sid: StationId,
        status: str,
        offset: float | None,
    ) -> None:
        conn.execute(
            sa.text(
                """
                WITH l AS (
                    INSERT INTO gauge_locations (tenant_id, station_id)
                    SELECT tenant_id, id FROM stations WHERE id = :s RETURNING id)
                INSERT INTO gauge_zero_points (location_id, gauge_kind,
                    zero_point_masl, datum_status, feed_offset_m, updated_by,
                    updated_at)
                SELECT l.id, 'automatic', 12.5, :st, CAST(:f AS float8), 'test', now()
                FROM l
                """
            ),
            {"s": sid, "st": status, "f": offset},
        )

    def test_a_confirmed_offset_shifts_the_automatic_series_and_drops_the_assumption(
        self, client: TestClient, db_connection: sa.Connection, seeded: StationId
    ) -> None:
        headers = _token(db_connection, seeded)
        self._set_link(db_connection, seeded, "confirmed", OFFSET)
        body = client.get(URL.format(sid=seeded), params=WINDOW, headers=headers).json()
        assert body["stage"]["median_difference_m"] == pytest.approx(0.0, abs=1e-9)
        assert body["assumptions"] == []
        assert body["stage"]["provisional"] is False
        assert all(s["provisional"] is False for s in body["discharge"]["series"])
        (raw,) = {s["series"]: s for s in body["discharge"]["series"]}["automatic_raw"][
            "sections"
        ]
        assert raw["days_differing"] == 0

    @pytest.mark.parametrize(
        ("status", "offset"), [("assumed", OFFSET), ("confirmed", None)]
    )
    def test_an_assumed_or_null_offset_leaves_the_output_unchanged(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        seeded: StationId,
        status: str,
        offset: float | None,
    ) -> None:
        headers = _token(db_connection, seeded)
        before = client.get(
            URL.format(sid=seeded), params=WINDOW, headers=headers
        ).json()
        self._set_link(db_connection, seeded, status, offset)
        after = client.get(
            URL.format(sid=seeded), params=WINDOW, headers=headers
        ).json()
        before.pop("gauge_link")
        after.pop("gauge_link")
        assert after == before
        assert after["assumptions"] == ["feed_offset_assumed_zero"]

    def test_the_request_writes_no_data_and_only_stamps_the_token(
        self, client: TestClient, db_connection: sa.Connection, seeded: StationId
    ) -> None:
        tables = (
            "observations",
            "manual_stage_readings",
            "reference_daily_discharge",
            "reference_discharge_deliveries",
            "level_corrections",
            "rating_curves",
            "audit_log",
        )

        def counts() -> list[int]:
            return [
                db_connection.scalar(sa.text(f"SELECT count(*) FROM {t}")) or 0
                for t in tables
            ]

        headers = _token(db_connection, seeded)
        before = counts()
        statements: list[str] = []

        def record(conn, cursor, statement, *_args):  # noqa: ANN001, ANN202
            statements.append(
                statement.strip().split()[0].upper()
                + " "
                + statement.split()[1].upper()
            )

        sa.event.listen(db_connection, "before_cursor_execute", record)
        try:
            response = client.get(
                URL.format(sid=seeded), params=WINDOW, headers=headers
            )
        finally:
            sa.event.remove(db_connection, "before_cursor_execute", record)
        assert response.status_code == 200
        assert counts() == before
        writes = [s for s in statements if not s.startswith(("SELECT", "SET LOCAL"))]
        # Only the authentication stamp of the token row is written.
        assert writes == ["UPDATE ACCESS_TOKENS"]

    def test_failed_readings_are_excluded_and_unchecked_ones_are_counted(
        self, client: TestClient, db_connection: sa.Connection, tenants: None
    ) -> None:
        sid = _station(db_connection, CHWRR_TENANT, 2)
        _seed_rating(db_connection, sid)
        _seed_series(db_connection, sid, failed_every=5)
        body = client.get(
            URL.format(sid=sid), params=WINDOW, headers=_token(db_connection, sid)
        ).json()
        statuses = body["inputs"]["automatic_by_qc_status"]
        assert set(statuses) == {"qc_passed"}
        assert body["inputs"]["automatic_readings"] == 15 * 144 - (15 * 144 + 4) // 5

    def test_a_station_without_data_reports_gaps(
        self, client: TestClient, db_connection: sa.Connection, tenants: None
    ) -> None:
        sid = _station(db_connection, CHWRR_TENANT, 3)
        body = client.get(
            URL.format(sid=sid), params=WINDOW, headers=_token(db_connection, sid)
        ).json()
        codes = {g["code"] for g in body["gaps"]}
        assert {
            "no_automatic_readings",
            "no_manual_readings",
            "no_rating_curves",
            "no_reference_discharge",
        } <= codes
        assert body["stage"]["pair_count"] == 0
        assert body["stage"]["constant"] is None


class TestAccess:
    def test_a_consumer_token_gets_nothing(
        self, client: TestClient, db_connection: sa.Connection, seeded: StationId
    ) -> None:
        response = client.get(
            URL.format(sid=seeded),
            params=WINDOW,
            headers=_token(db_connection, seeded, AccessTokenRole.CONSUMER),
        )
        assert response.status_code == 403
        assert "pair_count" not in response.text

    def test_no_token_is_unauthorized(
        self, client: TestClient, seeded: StationId
    ) -> None:
        assert client.get(URL.format(sid=seeded), params=WINDOW).status_code == 401

    def test_an_out_of_scope_reviewer_gets_a_404_without_data(
        self, client: TestClient, db_connection: sa.Connection, seeded: StationId
    ) -> None:
        other = _station(db_connection, CHWRR_TENANT, 9)
        response = client.get(
            URL.format(sid=seeded),
            params=WINDOW,
            headers=_token(db_connection, other),
        )
        assert response.status_code == 404
        assert "pair_count" not in response.text

    def test_a_reviewer_of_another_tenant_gets_a_404(
        self, client: TestClient, db_connection: sa.Connection, seeded: StationId
    ) -> None:
        foreign = _station(db_connection, OTHER_TENANT, 10)
        response = client.get(
            URL.format(sid=seeded),
            params=WINDOW,
            headers=_token(db_connection, foreign, tenant=OTHER_TENANT),
        )
        assert response.status_code == 404

    def test_the_tenant_check_alone_refuses_a_foreign_tenant_token(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        seeded: StationId,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        foreign = _station(db_connection, OTHER_TENANT, 11)
        headers = _token(db_connection, foreign, tenant=OTHER_TENANT)
        # Scope would admit the station; only the tenant comparison can refuse it.
        monkeypatch.setattr(Principal, "station_in_scope", lambda self, station: True)
        response = client.get(URL.format(sid=seeded), params=WINDOW, headers=headers)
        assert response.status_code == 404
        assert "pair_count" not in response.text

    def test_a_global_admin_is_served(
        self, client: TestClient, db_connection: sa.Connection, seeded: StationId
    ) -> None:
        response = client.get(
            URL.format(sid=seeded),
            params=WINDOW,
            headers=_token(db_connection, seeded, AccessTokenRole.ADMIN),
        )
        assert response.status_code == 200

    def test_a_malformed_station_id_is_a_400(
        self, client: TestClient, db_connection: sa.Connection, seeded: StationId
    ) -> None:
        response = client.get(
            URL.format(sid="nope"),
            params=WINDOW,
            headers=_token(db_connection, seeded),
        )
        assert response.status_code == 400


class TestNonFiniteReadings:
    def test_nan_and_infinite_readings_are_excluded_and_counted(
        self, client: TestClient, db_connection: sa.Connection, seeded: StationId
    ) -> None:
        db_connection.execute(
            sa.text(
                "INSERT INTO observations (id, station_id, timestamp, parameter, "
                "value, source, qc_status, created_at) VALUES "
                "(gen_random_uuid(), :s, '2025-01-05T00:01:00Z', 'water_level', "
                "'NaN'::float8, 'measured', 'qc_passed', now()), "
                "(gen_random_uuid(), :s, '2025-01-05T00:02:00Z', 'water_level', "
                "'Infinity'::float8, 'measured', 'qc_passed', now())"
            ),
            {"s": seeded},
        )
        body = client.get(
            URL.format(sid=seeded), params=WINDOW, headers=_token(db_connection, seeded)
        ).json()
        assert body["inputs"]["automatic_readings"] == 15 * 144
        gap = next(
            g for g in body["gaps"] if g["code"] == "non_finite_readings_excluded"
        )
        assert gap["detail"].startswith("2 automatic")
        assert body["stage"]["pair_count"] == 42


class TestBounds:
    @pytest.mark.parametrize(
        "params",
        [
            {"from": "2024-01-01T00:00:00Z", "to": "2025-06-01T00:00:00Z"},
            {"from": "2025-01-10T00:00:00Z", "to": "2025-01-01T00:00:00Z"},
            {**WINDOW, "window": "4"},
            {**WINDOW, "window": "121"},
            {"from": "2025-01-01T00:00:00", "to": "2025-01-16T00:00:00Z"},
        ],
        ids=["too-long", "reversed", "narrow-pairing", "wide-pairing", "naive-time"],
    )
    def test_out_of_bounds_requests_are_422(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        seeded: StationId,
        params: dict[str, str],
    ) -> None:
        response = client.get(
            URL.format(sid=seeded), params=params, headers=_token(db_connection, seeded)
        )
        assert response.status_code == 422

    def test_the_automatic_reading_cap_is_enforced(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        seeded: StationId,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(diagnosis_module, "MAX_AUTOMATIC_READINGS", 100)
        response = client.get(
            URL.format(sid=seeded), params=WINDOW, headers=_token(db_connection, seeded)
        )
        assert response.status_code == 422
        assert "automatic readings" in response.json()["error"]

    def test_the_manual_reading_cap_is_enforced(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        seeded: StationId,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(diagnosis_module, "MAX_MANUAL_READINGS", 10)
        response = client.get(
            URL.format(sid=seeded), params=WINDOW, headers=_token(db_connection, seeded)
        )
        assert response.status_code == 422
        assert "manual readings" in response.json()["error"]

    def test_a_single_given_bound_keeps_the_ninety_day_default(
        self, client: TestClient, db_connection: sa.Connection, seeded: StationId
    ) -> None:
        body = client.get(
            URL.format(sid=seeded),
            params={"to": "2025-01-16T00:00:00Z"},
            headers=_token(db_connection, seeded),
        ).json()
        start = datetime.fromisoformat(body["window_from"])
        end = datetime.fromisoformat(body["window_to"])
        assert end - start == timedelta(days=90)


def _bulk_automatic(
    conn: sa.Connection,
    sid: StationId,
    count: int,
    *,
    start: str = "2025-01-01T00:00:00Z",
    status: str = "qc_passed",
) -> None:
    conn.execute(
        sa.text(
            "INSERT INTO observations (id, station_id, timestamp, parameter, value, "
            "source, qc_status, created_at) SELECT gen_random_uuid(), :s, "
            "CAST(:t AS timestamptz) + g * interval '1 minute', 'water_level', 1.0, "
            "'measured', :q, now() FROM generate_series(0, :n - 1) g"
        ),
        {"s": sid, "t": start, "n": count, "q": status},
    )
    conn.execute(sa.text("ANALYZE observations"))


def _bulk_manual(conn: sa.Connection, sid: StationId, first: str, last: str) -> None:
    conn.execute(
        sa.text(
            "INSERT INTO manual_stage_readings (station_id, timestamp, stage_m, "
            "delivery_id, source_file, stage_reference, imported_by, imported_at) "
            "SELECT :s, t, 1.0, 'd', 'f', 'assumed_same_as_rating', 'op', now() "
            "FROM unnest(ARRAY[CAST(:a AS timestamptz), CAST(:b AS timestamptz)]) t"
        ),
        {"s": sid, "a": first, "b": last},
    )


class TestOverlapDefault:
    def test_without_from_and_to_the_overlap_of_both_series_is_used(
        self, client: TestClient, db_connection: sa.Connection, seeded: StationId
    ) -> None:
        response = client.get(
            URL.format(sid=seeded), headers=_token(db_connection, seeded)
        )
        assert response.status_code == 200, response.text
        body = response.json()
        # Automatic readings span 1-16 Jan; manual 2 Jan 02:15Z to 15 Jan 10:15Z.
        assert datetime.fromisoformat(body["window_from"]) == datetime(
            2025, 1, 2, 2, 15, tzinfo=UTC
        )
        assert datetime.fromisoformat(body["window_to"]) == datetime(
            2025, 1, 15, 10, 15, 0, 1, tzinfo=UTC
        )
        assert body["stage"]["pair_count"] == 42

    def test_the_last_reading_of_the_overlap_is_inside_the_window(
        self, client: TestClient, db_connection: sa.Connection, tenants: None
    ) -> None:
        sid = _station(db_connection, CHWRR_TENANT, 20)
        _bulk_automatic(db_connection, sid, 60)  # 00:00 .. 00:59
        _bulk_manual(db_connection, sid, "2025-01-01T00:10:00Z", "2025-01-01T00:30:00Z")
        body = client.get(
            URL.format(sid=sid), headers=_token(db_connection, sid)
        ).json()
        assert body["inputs"]["automatic_readings"] == 21  # minutes 10 .. 30
        assert body["inputs"]["manual_readings"] == 2

    def test_a_superseded_manual_reading_does_not_widen_the_overlap(
        self, client: TestClient, db_connection: sa.Connection, tenants: None
    ) -> None:
        sid = _station(db_connection, CHWRR_TENANT, 24)
        _bulk_automatic(db_connection, sid, 60)
        _bulk_manual(db_connection, sid, "2025-01-01T00:10:00Z", "2025-01-01T00:30:00Z")
        db_connection.execute(
            sa.text(
                "INSERT INTO manual_stage_readings (station_id, timestamp, stage_m, "
                "delivery_id, source_file, stage_reference, imported_by, imported_at, "
                "superseded_at, superseded_by_delivery_id) VALUES (:s, "
                "'2025-01-01T00:50:00Z', 1.0, 'old', 'f', 'assumed_same_as_rating', "
                "'op', now(), now(), 'd')"
            ),
            {"s": sid},
        )
        body = client.get(
            URL.format(sid=sid), headers=_token(db_connection, sid)
        ).json()
        assert body["inputs"]["automatic_readings"] == 21

    def test_an_overlap_longer_than_400_days_is_422(
        self, client: TestClient, db_connection: sa.Connection, tenants: None
    ) -> None:
        sid = _station(db_connection, CHWRR_TENANT, 21)
        _bulk_automatic(db_connection, sid, 2)
        _bulk_automatic(db_connection, sid, 2, start="2026-03-01T00:00:00Z")
        _bulk_manual(db_connection, sid, "2025-01-01T00:00:00Z", "2026-03-01T00:01:00Z")
        response = client.get(URL.format(sid=sid), headers=_token(db_connection, sid))
        assert response.status_code == 422
        assert "pass `from` and `to`" in response.json()["error"]

    def test_series_that_do_not_overlap_are_422_not_an_empty_window(
        self, client: TestClient, db_connection: sa.Connection, tenants: None
    ) -> None:
        sid = _station(db_connection, CHWRR_TENANT, 22)
        _bulk_automatic(db_connection, sid, 5)
        _bulk_manual(db_connection, sid, "2025-03-01T00:00:00Z", "2025-03-02T00:00:00Z")
        response = client.get(URL.format(sid=sid), headers=_token(db_connection, sid))
        assert response.status_code == 422
        assert "do not overlap" in response.json()["error"]

    @pytest.mark.parametrize(
        ("count", "expected"), [(200_000, 200), (200_001, 422)], ids=["at-cap", "over"]
    )
    def test_the_reading_cap_applies_to_the_overlap_default(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        tenants: None,
        count: int,
        expected: int,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The cap, not the 20 s production timeout, is under test; a slow CI disk
        # must not turn the at-cap case into a timeout.
        monkeypatch.setattr(routes_module, "STATEMENT_TIMEOUT", "120s")
        sid = _station(db_connection, CHWRR_TENANT, 23)
        _bulk_automatic(db_connection, sid, count)  # one reading a minute
        _bulk_manual(db_connection, sid, "2025-01-01T00:00:00Z", "2025-05-20T00:00:00Z")
        response = client.get(URL.format(sid=sid), headers=_token(db_connection, sid))
        assert response.status_code == (200 if expected == 200 else 422)
        if expected == 422:
            assert "narrow `from` and `to`" in response.json()["error"]
        else:
            assert response.json()["inputs"]["automatic_readings"] == 200_000

    def test_a_bounds_timeout_is_an_explicit_error_not_an_empty_window(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        seeded: StationId,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(routes_module, "STATEMENT_TIMEOUT", "50ms")

        # Slow the REAL bounds query down per scanned row, so the real statement
        # timeout cancels the real edge lookups.
        real = diagnosis_module.unit_read_predicate
        monkeypatch.setattr(
            diagnosis_module,
            "unit_read_predicate",
            lambda table: sa.and_(real(table), sa.func.pg_sleep(0.05).is_not(None)),
        )
        response = client.get(
            URL.format(sid=seeded), headers=_token(db_connection, seeded)
        )
        assert response.status_code == 503
        assert "pass `from` and `to`" in response.json()["error"]


class TestUncheckedInputsGap:
    @pytest.mark.parametrize("status", ["raw", "qc_unchecked"])
    def test_unchecked_readings_raise_the_gap(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        tenants: None,
        status: str,
    ) -> None:
        sid = _station(db_connection, CHWRR_TENANT, 30)
        _bulk_automatic(db_connection, sid, 10, status=status)
        body = client.get(
            URL.format(sid=sid), params=WINDOW, headers=_token(db_connection, sid)
        ).json()
        assert body["inputs"]["automatic_by_qc_status"] == {status: 10}
        assert "unchecked_inputs" in {g["code"] for g in body["gaps"]}

    def test_checked_readings_do_not_raise_the_gap(
        self, client: TestClient, db_connection: sa.Connection, seeded: StationId
    ) -> None:
        body = client.get(
            URL.format(sid=seeded), params=WINDOW, headers=_token(db_connection, seeded)
        ).json()
        codes = {g["code"] for g in body["gaps"]}
        assert "unchecked_inputs" not in codes
        assert "binding_not_read" in codes
