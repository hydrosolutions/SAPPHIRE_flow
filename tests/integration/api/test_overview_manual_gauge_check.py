"""Plan gauge-link M3: reviewer-only sensor-vs-manual check on the network overview."""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa

from sapphire_flow.db.metadata import (
    access_tokens,
    gauge_locations,
    gauge_zero_points,
    manual_stage_readings,
    observations,
    stations,
)
from tests.integration.api.test_network_overview import (
    overview_case as overview_case,
)
from tests.integration.db.test_role_bootstrap import role_harness as role_harness


def _seed(
    conn: sa.Connection,
    native: object,
    *,
    automatic: tuple[str, float | None] | None = ("confirmed", 0.10),
    manual_status: str = "confirmed",
    manual_age: timedelta = timedelta(hours=2),
    with_manual_gauge: bool = True,
) -> None:
    conn.execute(sa.text("RESET ROLE"))
    sid = native.station_id  # type: ignore[attr-defined]
    as_of = native.issued_at  # type: ignore[attr-defined]
    tenant = conn.scalar(sa.select(stations.c.tenant_id).where(stations.c.id == sid))
    if with_manual_gauge:
        loc = conn.execute(
            sa.insert(gauge_locations)
            .values(tenant_id=tenant, station_id=sid)
            .returning(gauge_locations.c.id)
        ).scalar_one()
        base = {"location_id": loc, "updated_by": "t", "updated_at": as_of}
        rows = [
            {
                **base,
                "gauge_kind": "manual",
                "zero_point_masl": 450.0,
                "datum_status": manual_status,
                "feed_offset_m": None,
            }
        ]
        if automatic is not None:
            rows.append(
                {
                    **base,
                    "gauge_kind": "automatic",
                    "zero_point_masl": 450.1,
                    "datum_status": automatic[0],
                    "feed_offset_m": automatic[1],
                }
            )
        conn.execute(sa.insert(gauge_zero_points), rows)
    t = as_of - manual_age
    conn.execute(
        sa.insert(manual_stage_readings).values(
            station_id=sid,
            timestamp=t,
            stage_m=2.0,
            delivery_id="d1",
            source_file="f.csv",
            stage_reference="assumed_same_as_rating",
            imported_by="t",
            imported_at=as_of,
        )
    )

    def sensor(offset: timedelta, value: float, source: str, qc: str) -> dict:
        return {
            "id": uuid4(),
            "station_id": sid,
            "timestamp": t + offset,
            "parameter": "water_level",
            "value": value,
            "source": source,
            "qc_status": qc,
        }

    conn.execute(
        sa.insert(observations),
        [
            sensor(timedelta(minutes=10), 1.90, "measured", "raw"),
            sensor(timedelta(minutes=2), 9.0, "manual_import", "raw"),
            sensor(timedelta(minutes=1), 8.0, "measured", "qc_failed"),
            sensor(timedelta(minutes=90), 7.0, "measured", "raw"),
        ],
    )
    conn.execute(sa.text("SET LOCAL ROLE sapphire_api"))


def _check(client: object, network: str, sid: object) -> dict | None:
    response = client.get(f"/api/v1/networks/{network}/overview")  # type: ignore[attr-defined]
    assert response.status_code == 200, response.text
    item = next(i for i in response.json()["items"] if i["station_id"] == str(sid))
    return item.get("manual_gauge_check")


class TestManualGaugeCheck:
    def test_confirmed_offset_explains_and_zeroes_the_difference(
        self, overview_case: tuple
    ) -> None:
        conn, client, native, _, network, _ = overview_case
        _seed(conn, native)
        check = _check(client, network, native.station_id)
        assert check is not None
        assert check["difference_m"] == pytest.approx(0.0, abs=1e-9)
        assert check["pair_gap_minutes"] == pytest.approx(10.0)
        assert check["datum_state"] == "explained"

    def test_unconfirmed_offset_is_unexplained_and_not_applied(
        self, overview_case: tuple
    ) -> None:
        conn, client, native, _, network, _ = overview_case
        _seed(conn, native, automatic=("assumed", None))
        check = _check(client, network, native.station_id)
        assert check is not None
        assert check["difference_m"] == pytest.approx(-0.10)
        assert check["datum_state"] == "unexplained"

    def test_no_measured_reading_in_window_gives_null_difference(
        self, overview_case: tuple
    ) -> None:
        conn, client, native, _, network, _ = overview_case
        _seed(conn, native)
        conn.execute(sa.text("RESET ROLE"))
        conn.execute(
            sa.delete(observations).where(
                observations.c.station_id == native.station_id,
                observations.c.source == "measured",
                observations.c.qc_status == "raw",
                observations.c.value < 3,
            )
        )
        conn.execute(sa.text("SET LOCAL ROLE sapphire_api"))
        check = _check(client, network, native.station_id)
        assert check is not None
        assert check["difference_m"] is None
        assert check["pair_gap_minutes"] is None

    def test_old_manual_reading_or_no_manual_gauge_omits_the_field(
        self, overview_case: tuple
    ) -> None:
        conn, client, native, _, network, _ = overview_case
        _seed(conn, native, manual_age=timedelta(days=8))
        assert _check(client, network, native.station_id) is None

    def test_station_without_manual_gauge_omits_the_field(
        self, overview_case: tuple
    ) -> None:
        conn, client, native, _, network, _ = overview_case
        _seed(conn, native, with_manual_gauge=False)
        assert _check(client, network, native.station_id) is None

    def test_consumer_gets_no_field_and_no_manual_read(
        self, overview_case: tuple
    ) -> None:
        conn, client, native, _, network, token = overview_case
        _seed(conn, native)
        conn.execute(sa.text("RESET ROLE"))
        conn.execute(
            sa.update(access_tokens)
            .where(access_tokens.c.id == token)
            .values(role="consumer")
        )
        conn.execute(sa.text("SET LOCAL ROLE sapphire_api"))
        statements: list[str] = []

        def record(_c: object, _cur: object, statement: str, *_a: object) -> None:
            statements.append(statement)

        sa.event.listen(conn, "before_cursor_execute", record)
        try:
            assert _check(client, network, native.station_id) is None
        finally:
            sa.event.remove(conn, "before_cursor_execute", record)
        assert not any("manual_stage_readings" in s for s in statements)


def test_failing_manual_statement_degrades_to_no_field(
    overview_case: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn, client, native, _, network, _ = overview_case
    _seed(conn, native)

    def boom(self: object, ids: object, as_of: object) -> object:
        conn.execute(sa.text("SELECT 1/0"))

    monkeypatch.setattr(
        "sapphire_flow.api.network_overview.PgManualCheckStore.fetch", boom
    )
    assert _check(client, network, native.station_id) is None
