# ruff: noqa: F811, F401 -- pytest fixtures imported from the diagnosis tests.
"""Stage 2 M4a on a real Postgres: the advisory suggestion route, its access
rules, the overlap default and that it writes nothing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from sapphire_flow.api import level_correction_diagnosis as diagnosis_module
from sapphire_flow.types.enums import AccessTokenRole
from tests.integration.api.test_level_correction_diagnosis import (
    CHWRR_TENANT,
    OTHER_TENANT,
    _station,
    _token,
    client,
    tenants,
)

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

    from sapphire_flow.types.ids import StationId

URL = "/api/v1/stations/{sid}/level-correction/suggestion"
FIRST = datetime(2025, 1, 1, tzinfo=UTC)
AUTOMATIC_READINGS = 40 * 144 + 6
WINDOW = {"from": "2025-01-01T00:00:00Z", "to": "2025-02-10T00:00:00Z"}  # 40 days


def _seed(
    conn: sa.Connection,
    sid: StationId,
    offsets: list[float],
    *,
    status: str = "qc_passed",
) -> None:
    """Automatic stage 1.0 every 10 minutes for 40 days; hourly manual readings
    in each ten-day quarter, one per offset (cycled), taken at the automatic
    reading's instant so each pairs exactly."""
    conn.execute(
        sa.text(
            "INSERT INTO observations (id, station_id, timestamp, parameter, value, "
            "source, qc_status, created_at) SELECT gen_random_uuid(), :s, "
            "CAST(:t AS timestamptz) + g * interval '10 minutes', 'water_level', "
            "1.0, 'measured', :q, now() FROM generate_series(0, :n - 1) g"
        ),
        {"s": sid, "t": FIRST, "n": AUTOMATIC_READINGS, "q": status},
    )
    conn.execute(sa.text("ANALYZE observations"))
    rows = [
        {
            "s": sid,
            "t": FIRST + timedelta(days=10 * quarter, hours=2 * index),
            "v": 1.0 + offset,
        }
        for quarter, quarter_offsets in enumerate(
            offsets[i : i + 12] for i in range(0, len(offsets), 12)
        )
        for index, offset in enumerate(quarter_offsets)
    ]
    conn.execute(
        sa.text(
            "INSERT INTO manual_stage_readings (station_id, timestamp, stage_m, "
            "delivery_id, source_file, stage_reference, imported_by, imported_at) "
            "VALUES (:s, :t, :v, 'd', 'f', 'assumed_same_as_rating', 'op', now())"
        ),
        rows,
    )


def _stable(centre: float, last_quarter: float | None = None) -> list[float]:
    quarters = [
        centre,
        centre,
        centre,
        centre if last_quarter is None else last_quarter,
    ]
    return [q + 0.002 * (i - 5.5) for q in quarters for i in range(12)]


@pytest.fixture
def stable(db_connection: sa.Connection, tenants: None) -> StationId:
    sid = _station(db_connection, CHWRR_TENANT, 31)
    _seed(db_connection, sid, _stable(0.10))
    return sid


def _get(
    client: TestClient,
    conn: sa.Connection,
    sid: StationId,
    params: dict[str, str] | None = WINDOW,
    role: AccessTokenRole = AccessTokenRole.REVIEWER,
):
    return client.get(
        URL.format(sid=sid), params=params, headers=_token(conn, sid, role)
    )


class TestSuggestion:
    def test_a_stable_offset_returns_the_constant_bucket_and_a_proposed_record(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        stable: StationId,
    ) -> None:
        response = _get(client, db_connection, stable)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["bucket"] == "constant"
        assert body["pooled"]["pair_count"] == 48
        assert body["pooled"]["offset_m"] == pytest.approx(0.10, abs=0.003)
        assert [w["pair_count"] for w in body["windows"]] == [12, 12, 12, 12]
        assert body["proposal"]["method"] == "constant"
        assert body["proposal"]["basis"] == "estimated_from_pairs"
        assert body["pairs_missing"] is None
        assert body["provisional"] is True
        assert body["inputs"]["automatic_by_qc_status"] == {"qc_passed": 40 * 144}
        assert {g["code"] for g in body["gaps"]} == {"binding_not_read"}

    def test_a_varying_size_with_one_sign_proposes_nothing(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        tenants: None,
    ) -> None:
        sid = _station(db_connection, CHWRR_TENANT, 32)
        _seed(db_connection, sid, _stable(0.10, last_quarter=0.40))
        body = _get(client, db_connection, sid).json()
        assert body["bucket"] == "consistent_sign_unstable_size"
        assert body["proposal"] is None

    def test_too_few_pairs_report_the_shortfall(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        tenants: None,
    ) -> None:
        sid = _station(db_connection, CHWRR_TENANT, 33)
        _seed(db_connection, sid, _stable(0.10)[:14])  # 12 + 2 pairs
        body = _get(client, db_connection, sid).json()
        assert body["bucket"] == "insufficient_data"
        assert body["pairs_missing"] == 8
        assert [w["insufficient"] for w in body["windows"]] == [False, True, True, True]
        assert body["proposal"] is None

    def test_without_from_and_to_the_overlap_default_is_used(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        stable: StationId,
    ) -> None:
        body = _get(client, db_connection, stable, params=None).json()
        assert datetime.fromisoformat(body["window_from"]) == FIRST
        assert datetime.fromisoformat(body["window_to"]) > FIRST + timedelta(days=30)

    def test_the_reading_cap_applies_to_the_overlap_default(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        stable: StationId,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(diagnosis_module, "MAX_AUTOMATIC_READINGS", 100)
        response = _get(client, db_connection, stable, params=None)
        assert response.status_code == 422
        assert "narrow `from` and `to`" in response.json()["error"]

    def test_a_window_over_400_days_is_422(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        stable: StationId,
    ) -> None:
        response = _get(
            client,
            db_connection,
            stable,
            {"from": "2023-01-01T00:00:00Z", "to": "2025-02-10T00:00:00Z"},
        )
        assert response.status_code == 422

    @pytest.mark.parametrize(
        ("status", "expected"),
        [("raw", True), ("qc_unchecked", True), ("qc_passed", False)],
    )
    def test_unchecked_inputs_gap_appears_only_for_unchecked_readings(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        tenants: None,
        status: str,
        expected: bool,
    ) -> None:
        sid = _station(db_connection, CHWRR_TENANT, 34)
        _seed(db_connection, sid, _stable(0.10), status=status)
        body = _get(client, db_connection, sid).json()
        assert ("unchecked_inputs" in {g["code"] for g in body["gaps"]}) is expected


class TestMixedDatumsAndTinyWindow:
    def test_mixed_manual_datums_are_listed_gapped_and_not_proposed(
        self, client: TestClient, db_connection: sa.Connection, stable: StationId
    ) -> None:
        db_connection.execute(
            sa.text(
                "UPDATE manual_stage_readings SET stage_reference = "
                "'confirmed_same_as_rating' WHERE station_id = :s AND timestamp < "
                "CAST(:t AS timestamptz)"
            ),
            {"s": stable, "t": FIRST + timedelta(days=5)},
        )
        body = _get(client, db_connection, stable).json()
        assert body["inputs"]["manual_stage_references"] == [
            "assumed_same_as_rating",
            "confirmed_same_as_rating",
        ]
        assert "mixed_manual_datums" in {g["code"] for g in body["gaps"]}
        assert body["proposal"] is None
        assert "mixed manual datums" in body["reason"]

    def test_a_single_reference_is_listed_without_the_gap(
        self, client: TestClient, db_connection: sa.Connection, stable: StationId
    ) -> None:
        body = _get(client, db_connection, stable).json()
        assert body["inputs"]["manual_stage_references"] == ["assumed_same_as_rating"]
        assert "mixed_manual_datums" not in {g["code"] for g in body["gaps"]}

    def test_a_window_too_short_to_cut_is_422(
        self, client: TestClient, db_connection: sa.Connection, stable: StationId
    ) -> None:
        response = _get(
            client,
            db_connection,
            stable,
            {"from": "2025-01-01T00:00:00Z", "to": "2025-01-01T00:00:03Z"},
        )
        assert response.status_code == 422
        assert "too short" in response.json()["error"]


class TestAccessAndSideEffects:
    def test_the_request_writes_nothing_but_the_token_stamp(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        stable: StationId,
    ) -> None:
        tables = (
            "observations",
            "manual_stage_readings",
            "level_corrections",
            "audit_log",
        )

        def counts() -> list[int]:
            return [
                db_connection.scalar(sa.text(f"SELECT count(*) FROM {t}")) or 0
                for t in tables
            ]

        headers = _token(db_connection, stable)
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
                URL.format(sid=stable), params=WINDOW, headers=headers
            )
        finally:
            sa.event.remove(db_connection, "before_cursor_execute", record)
        assert response.status_code == 200
        assert counts() == before
        writes = [s for s in statements if not s.startswith(("SELECT", "SET LOCAL"))]
        assert writes == ["UPDATE ACCESS_TOKENS"]

    def test_a_consumer_token_gets_nothing(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        stable: StationId,
    ) -> None:
        response = _get(client, db_connection, stable, role=AccessTokenRole.CONSUMER)
        assert response.status_code == 403
        assert "pair_count" not in response.text

    def test_no_token_is_unauthorized(
        self,
        client: TestClient,
        stable: StationId,
    ) -> None:
        assert client.get(URL.format(sid=stable), params=WINDOW).status_code == 401

    def test_an_out_of_scope_reviewer_gets_a_404(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        stable: StationId,
    ) -> None:
        other = _station(db_connection, CHWRR_TENANT, 35)
        response = client.get(
            URL.format(sid=stable), params=WINDOW, headers=_token(db_connection, other)
        )
        assert response.status_code == 404
        assert "pair_count" not in response.text

    def test_a_reviewer_of_another_tenant_gets_a_404(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        stable: StationId,
    ) -> None:
        foreign = _station(db_connection, OTHER_TENANT, 36)
        response = client.get(
            URL.format(sid=stable),
            params=WINDOW,
            headers=_token(db_connection, foreign, tenant=OTHER_TENANT),
        )
        assert response.status_code == 404

    def test_a_global_admin_is_served(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        stable: StationId,
    ) -> None:
        response = _get(client, db_connection, stable, role=AccessTokenRole.ADMIN)
        assert response.status_code == 200


def _link(
    conn: sa.Connection,
    sid: StationId,
    *,
    auto_zero: float | None,
    manual_zero: float | None,
    auto_status: str = "assumed",
    manual_status: str = "assumed",
    offset: float | None = None,
) -> None:
    conn.execute(
        sa.text(
            """
            WITH l AS (
                INSERT INTO gauge_locations (tenant_id, station_id)
                SELECT tenant_id, id FROM stations WHERE id = :s RETURNING id)
            INSERT INTO gauge_zero_points (location_id, gauge_kind, zero_point_masl,
                datum_status, feed_offset_m, updated_by, updated_at)
            SELECT l.id, k, z, st, f, 'test', now()
            FROM l, (VALUES ('automatic', CAST(:az AS float8), :ast,
                                    CAST(:f AS float8)),
                            ('manual', CAST(:mz AS float8), :mst, NULL::float8))
                 v(k, z, st, f)
            """
        ),
        {
            "s": sid,
            "az": auto_zero,
            "mz": manual_zero,
            "ast": auto_status,
            "mst": manual_status,
            "f": offset,
        },
    )


def _fires(client: TestClient, conn: sa.Connection, sid: StationId) -> bool:
    body = _get(client, conn, sid).json()
    return "mixed_manual_datums" in {g["code"] for g in body["gaps"]}


class TestUnexplainedZeroPointDifference:
    @pytest.mark.parametrize(
        "kwargs",
        [
            {"manual_status": "assumed", "auto_status": "confirmed", "offset": 0.1},
            {"manual_status": "confirmed", "auto_status": "assumed", "offset": 0.1},
            {"manual_status": "confirmed", "auto_status": "confirmed", "offset": None},
        ],
    )
    def test_a_difference_of_1_1_cm_not_yet_explained_fires(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        stable: StationId,
        kwargs: dict[str, object],
    ) -> None:
        _link(db_connection, stable, auto_zero=100.011, manual_zero=100.0, **kwargs)
        body = _get(client, db_connection, stable).json()
        assert "mixed_manual_datums" in {g["code"] for g in body["gaps"]}
        assert body["proposal"] is None

    def test_exactly_1_0_cm_does_not_fire(
        self, client: TestClient, db_connection: sa.Connection, stable: StationId
    ) -> None:
        _link(db_connection, stable, auto_zero=100.01, manual_zero=100.0)
        assert not _fires(client, db_connection, stable)

    def test_both_confirmed_with_an_offset_is_explained(
        self, client: TestClient, db_connection: sa.Connection, stable: StationId
    ) -> None:
        _link(
            db_connection,
            stable,
            auto_zero=100.011,
            manual_zero=100.0,
            auto_status="confirmed",
            manual_status="confirmed",
            offset=0.011,
        )
        assert not _fires(client, db_connection, stable)

    def test_an_unknown_zero_point_does_not_fire(
        self, client: TestClient, db_connection: sa.Connection, stable: StationId
    ) -> None:
        _link(db_connection, stable, auto_zero=100.0, manual_zero=None)
        assert not _fires(client, db_connection, stable)

    def test_no_link_row_changes_nothing(
        self, client: TestClient, db_connection: sa.Connection, stable: StationId
    ) -> None:
        assert not _fires(client, db_connection, stable)


class TestConfirmedOffsetFrame:
    def test_the_suggestion_pairs_on_the_shifted_series(
        self, client: TestClient, db_connection: sa.Connection, stable: StationId
    ) -> None:
        before = _get(client, db_connection, stable).json()
        assert before["pooled"]["offset_m"] == pytest.approx(0.10, abs=0.003)
        _link(
            db_connection,
            stable,
            auto_zero=100.0,
            manual_zero=100.0,
            auto_status="confirmed",
            manual_status="confirmed",
            offset=0.10,
        )
        after = _get(client, db_connection, stable).json()
        assert after["pooled"]["offset_m"] == pytest.approx(0.0, abs=0.003)
        assert after["pooled"]["pair_count"] == before["pooled"]["pair_count"]
        proposal = after["proposal"]
        assert proposal is None or abs(proposal["offset_m"]) < 0.01
