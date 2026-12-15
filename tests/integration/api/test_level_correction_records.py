"""Stage 2 M2-read on a real Postgres: the list and one-record routes."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from sapphire_flow.api import app
from sapphire_flow.api.deps import get_connection
from sapphire_flow.api.level_correction_diagnosis import DiagnosisReader
from sapphire_flow.store.level_correction_store import PgLevelCorrectionStore
from sapphire_flow.store.rating_curve_store import PgRatingCurveStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import AccessTokenRole, InterpolationMethod
from sapphire_flow.types.ids import LevelCorrectionId, RatingCurveId, StationId
from sapphire_flow.types.level_correction import LevelCorrection
from sapphire_flow.types.rating_curve import RatingCurve
from tests.integration.api.test_level_correction_diagnosis import (
    CHWRR_TENANT,
    OTHER_TENANT,
    _station,
    _token,
    register_tenants,
)

if TYPE_CHECKING:
    from collections.abc import Generator

LIST_URL = "/api/v1/stations/{sid}/level-correction/records"
ONE_URL = LIST_URL + "/{rid}"
_T = datetime(2025, 1, 1, tzinfo=UTC)


@pytest.fixture
def tenants(db_connection: sa.Connection) -> None:
    register_tenants(db_connection)


@pytest.fixture
def client(db_connection: sa.Connection) -> Generator[TestClient, None, None]:
    def _conn() -> Generator[sa.Connection, None, None]:
        yield db_connection

    app.dependency_overrides[get_connection] = _conn
    with TestClient(app, raise_server_exceptions=True) as c:
        yield c
    app.dependency_overrides.pop(get_connection, None)


def _curve(
    sid: StationId, version: int, valid_from: datetime, valid_to: datetime | None
) -> RatingCurve:
    return RatingCurve(
        id=RatingCurveId(uuid4()),
        station_id=sid,
        version=version,
        valid_from=ensure_utc(valid_from),
        valid_to=None if valid_to is None else ensure_utc(valid_to),
        points=[
            {"water_level": 0.0, "discharge": 0.0},
            {"water_level": 4.0, "discharge": 100.0},
        ],
        interpolation=InterpolationMethod.LINEAR,
        uploaded_by=None,
        created_at=ensure_utc(_T),
    )


def _record(
    sid: StationId, *, valid_from: datetime, valid_to: datetime | None = None, **extra
) -> LevelCorrection:
    values = {
        "id": LevelCorrectionId(uuid4()),
        "station_id": sid,
        "method": "constant",
        "offset_m": 0.03,
        "slope": 0.0,
        "pivot_stage_m": None,
        "range_min_m": 0.5,
        "range_max_m": 2.0,
        "valid_from": ensure_utc(valid_from),
        "valid_to": None if valid_to is None else ensure_utc(valid_to),
        "basis": "estimated_from_pairs",
        "reason": "Gauge zero moved after the flood",
        "requested_by": "A. Reviewer",
        "created_at": ensure_utc(_T),
        "fit_start": ensure_utc(datetime(2024, 12, 1, tzinfo=UTC)),
        "fit_end": ensure_utc(datetime(2024, 12, 31, tzinfo=UTC)),
    }
    return LevelCorrection(**(values | extra))


@pytest.fixture
def station(db_connection: sa.Connection, tenants: None) -> StationId:  # noqa: ARG001
    sid = _station(db_connection, CHWRR_TENANT, 40)
    store = PgLevelCorrectionStore(db_connection)
    store.add(
        _record(
            sid,
            valid_from=datetime(2025, 1, 1, tzinfo=UTC),
            valid_to=datetime(2025, 3, 1, tzinfo=UTC),
            ended_by="B. Lead",
            ended_at=ensure_utc(datetime(2025, 3, 1, tzinfo=UTC)),
            end_reason="Gauge re-levelled",
        )
    )
    store.add(
        _record(
            sid,
            valid_from=datetime(2025, 3, 1, tzinfo=UTC),
            basis="surveyed_datum",
            range_min_m=None,
            range_max_m=None,
            fit_start=None,
            fit_end=None,
            surveyed_by="C. Surveyor",
            survey_date=datetime(2025, 2, 20, tzinfo=UTC).date(),
            confirmed_by="B. Lead",
            confirmed_at=ensure_utc(datetime(2025, 3, 2, tzinfo=UTC)),
            stacks_on_proof_offset=True,
        )
    )
    return sid


class TestRecords:
    def test_the_list_holds_open_and_ended_records_oldest_first(
        self, client: TestClient, db_connection: sa.Connection, station: StationId
    ) -> None:
        response = client.get(
            LIST_URL.format(sid=station), headers=_token(db_connection, station)
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["station_id"] == str(station)
        ended, open_ = body["records"]
        assert ended["valid_to"] is not None
        assert (ended["ended_by"], ended["end_reason"]) == (
            "B. Lead",
            "Gauge re-levelled",
        )
        assert open_["valid_to"] is None
        assert open_["ended_by"] is None

    def test_a_record_carries_the_agreed_columns_and_the_reasons(
        self, client: TestClient, db_connection: sa.Connection, station: StationId
    ) -> None:
        (_, open_) = client.get(
            LIST_URL.format(sid=station), headers=_token(db_connection, station)
        ).json()["records"]
        one = client.get(
            ONE_URL.format(sid=station, rid=open_["id"]),
            headers=_token(db_connection, station),
        )
        assert one.status_code == 200
        assert one.json() == open_
        assert open_ | {"id": "x", "created_at": "x"} == {
            "id": "x",
            "station_id": str(station),
            "method": "constant",
            "offset_m": 0.03,
            "offset_end_m": None,
            "slope": 0.0,
            "pivot_stage_m": None,
            "range_min_m": None,
            "range_max_m": None,
            "valid_from": "2025-03-01T00:00:00Z",
            "valid_to": None,
            "basis": "surveyed_datum",
            "fit_start": None,
            "fit_end": None,
            "stacks_on_proof_offset": True,
            "confirmed_by": "B. Lead",
            "confirmed_at": "2025-03-02T00:00:00Z",
            "requested_by": "A. Reviewer",
            "reason": "Gauge zero moved after the flood",
            "surveyed_by": "C. Surveyor",
            "survey_date": "2025-02-20",
            "created_at": "x",
            "ended_by": None,
            "ended_at": None,
            "end_reason": None,
            "rating_curve_id": None,
            "rating_version": None,
            "rating_valid_from": None,
            "rating_valid_to": None,
            "rating_review_needed": "not_recorded",
        }

    def test_the_rating_pairing_is_read_through_the_curve_and_flags_a_newer_table(
        self, client: TestClient, db_connection: sa.Connection, station: StationId
    ) -> None:
        curves = PgRatingCurveStore(db_connection)
        old = _curve(
            station,
            1,
            datetime(2024, 1, 1, tzinfo=UTC),
            datetime(2025, 1, 1, tzinfo=UTC),
        )
        curves.store_rating_curve(old)
        PgLevelCorrectionStore(db_connection).add(
            _record(
                station,
                valid_from=datetime(2020, 1, 1, tzinfo=UTC),
                valid_to=datetime(2020, 6, 1, tzinfo=UTC),
                ended_by="x",
                ended_at=ensure_utc(datetime(2020, 6, 1, tzinfo=UTC)),
                end_reason="y",
                rating_curve_id=old.id,
            )
        )
        headers = _token(db_connection, station)

        def paired() -> dict:
            records = client.get(LIST_URL.format(sid=station), headers=headers).json()[
                "records"
            ]
            (row,) = [r for r in records if r["rating_curve_id"] is not None]
            one = client.get(
                ONE_URL.format(sid=station, rid=row["id"]), headers=headers
            )
            assert one.json() == row
            return row

        row = paired()
        assert row["rating_version"] == 1
        assert row["rating_valid_from"] == "2024-01-01T00:00:00Z"
        assert row["rating_valid_to"] == "2025-01-01T00:00:00Z"
        assert row["rating_review_needed"] == "current"
        curves.store_rating_curve(
            _curve(station, 2, datetime(2025, 1, 1, tzinfo=UTC), None)
        )
        assert paired()["rating_review_needed"] == "newer_table_stored"

    def test_a_dated_only_table_never_raises_the_review_flag(
        self, client: TestClient, db_connection: sa.Connection, station: StationId
    ) -> None:
        curves = PgRatingCurveStore(db_connection)
        paired = _curve(station, 1, datetime(2024, 1, 1, tzinfo=UTC), None)
        curves.store_rating_curve(paired)
        curves.store_rating_curve(
            _curve(
                station,
                2,
                datetime(2025, 6, 1, tzinfo=UTC),
                datetime(2025, 9, 1, tzinfo=UTC),
            ),
            dated_only=True,
        )
        PgLevelCorrectionStore(db_connection).add(
            _record(
                station,
                valid_from=datetime(2020, 1, 1, tzinfo=UTC),
                valid_to=datetime(2020, 6, 1, tzinfo=UTC),
                ended_by="x",
                ended_at=ensure_utc(datetime(2020, 6, 1, tzinfo=UTC)),
                end_reason="y",
                rating_curve_id=paired.id,
            )
        )
        rows = client.get(
            LIST_URL.format(sid=station), headers=_token(db_connection, station)
        ).json()["records"]
        (row,) = [r for r in rows if r["rating_curve_id"] is not None]
        assert row["rating_review_needed"] == "current"

    def test_the_latest_table_counts_even_when_it_is_closed(
        self, client: TestClient, db_connection: sa.Connection, station: StationId
    ) -> None:
        curves = PgRatingCurveStore(db_connection)
        paired = _curve(
            station,
            1,
            datetime(2024, 1, 1, tzinfo=UTC),
            datetime(2025, 1, 1, tzinfo=UTC),
        )
        curves.store_rating_curve(paired)
        PgLevelCorrectionStore(db_connection).add(
            _record(
                station,
                valid_from=datetime(2020, 1, 1, tzinfo=UTC),
                valid_to=datetime(2020, 6, 1, tzinfo=UTC),
                ended_by="x",
                ended_at=ensure_utc(datetime(2020, 6, 1, tzinfo=UTC)),
                end_reason="y",
                rating_curve_id=paired.id,
            )
        )
        curves.store_rating_curve(
            _curve(
                station,
                2,
                datetime(2025, 1, 1, tzinfo=UTC),
                datetime(2025, 6, 1, tzinfo=UTC),
            )
        )
        rows = client.get(
            LIST_URL.format(sid=station), headers=_token(db_connection, station)
        ).json()["records"]
        (row,) = [r for r in rows if r["rating_curve_id"] is not None]
        assert row["rating_review_needed"] == "newer_table_stored"

    def test_the_list_reads_the_records_before_the_curves(
        self,
        client: TestClient,
        db_connection: sa.Connection,
        station: StationId,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        order: list[str] = []
        records = PgLevelCorrectionStore.fetch_for_station
        curves = DiagnosisReader.curves

        def read_records(self: PgLevelCorrectionStore, sid: StationId) -> list:
            order.append("records")
            return records(self, sid)

        def read_curves(self: DiagnosisReader, sid: StationId) -> list:
            order.append("curves")
            return curves(self, sid)

        monkeypatch.setattr(PgLevelCorrectionStore, "fetch_for_station", read_records)
        monkeypatch.setattr(DiagnosisReader, "curves", read_curves)
        response = client.get(
            LIST_URL.format(sid=station), headers=_token(db_connection, station)
        )
        assert response.status_code == 200
        assert order == ["records", "curves"]

    def test_an_unknown_record_is_404(
        self, client: TestClient, db_connection: sa.Connection, station: StationId
    ) -> None:
        response = client.get(
            ONE_URL.format(sid=station, rid=uuid4()),
            headers=_token(db_connection, station),
        )
        assert response.status_code == 404

    def test_a_record_of_another_station_is_404(
        self, client: TestClient, db_connection: sa.Connection, station: StationId
    ) -> None:
        other = _station(db_connection, CHWRR_TENANT, 41)
        (first, _) = client.get(
            LIST_URL.format(sid=station), headers=_token(db_connection, station)
        ).json()["records"]
        response = client.get(
            ONE_URL.format(sid=other, rid=first["id"]),
            headers=_token(db_connection, other),
        )
        assert response.status_code == 404
        assert "Gauge zero" not in response.text

    def test_a_malformed_record_id_is_400(
        self, client: TestClient, db_connection: sa.Connection, station: StationId
    ) -> None:
        response = client.get(
            ONE_URL.format(sid=station, rid="nope"),
            headers=_token(db_connection, station),
        )
        assert response.status_code == 400

    def test_a_station_without_records_has_an_empty_list(
        self, client: TestClient, db_connection: sa.Connection, tenants: None
    ) -> None:
        sid = _station(db_connection, CHWRR_TENANT, 42)
        body = client.get(
            LIST_URL.format(sid=sid), headers=_token(db_connection, sid)
        ).json()
        assert body["records"] == []


@pytest.mark.parametrize("template", [LIST_URL, ONE_URL])
class TestRecordAccess:
    def _url(self, template: str, sid: StationId, rid: str) -> str:
        return template.format(sid=sid, rid=rid)

    def _rid(self, client: TestClient, conn: sa.Connection, station: StationId) -> str:
        return client.get(
            LIST_URL.format(sid=station), headers=_token(conn, station)
        ).json()["records"][0]["id"]

    def test_a_consumer_token_gets_nothing(
        self,
        template: str,
        client: TestClient,
        db_connection: sa.Connection,
        station: StationId,
    ) -> None:
        rid = self._rid(client, db_connection, station)
        response = client.get(
            self._url(template, station, rid),
            headers=_token(db_connection, station, AccessTokenRole.CONSUMER),
        )
        assert response.status_code == 403
        assert "Gauge zero" not in response.text

    def test_no_token_is_unauthorized(
        self,
        template: str,
        client: TestClient,
        db_connection: sa.Connection,
        station: StationId,
    ) -> None:
        rid = self._rid(client, db_connection, station)
        assert client.get(self._url(template, station, rid)).status_code == 401

    def test_an_out_of_scope_reviewer_gets_a_404_without_data(
        self,
        template: str,
        client: TestClient,
        db_connection: sa.Connection,
        station: StationId,
    ) -> None:
        rid = self._rid(client, db_connection, station)
        other = _station(db_connection, CHWRR_TENANT, 43)
        response = client.get(
            self._url(template, station, rid), headers=_token(db_connection, other)
        )
        assert response.status_code == 404
        assert "Gauge zero" not in response.text

    def test_a_reviewer_of_another_tenant_gets_a_404(
        self,
        template: str,
        client: TestClient,
        db_connection: sa.Connection,
        station: StationId,
    ) -> None:
        rid = self._rid(client, db_connection, station)
        foreign = _station(db_connection, OTHER_TENANT, 44)
        response = client.get(
            self._url(template, station, rid),
            headers=_token(db_connection, foreign, tenant=OTHER_TENANT),
        )
        assert response.status_code == 404
        assert "Gauge zero" not in response.text

    def test_a_global_admin_is_served(
        self,
        template: str,
        client: TestClient,
        db_connection: sa.Connection,
        station: StationId,
    ) -> None:
        rid = self._rid(client, db_connection, station)
        response = client.get(
            self._url(template, station, rid),
            headers=_token(db_connection, station, AccessTokenRole.ADMIN),
        )
        assert response.status_code == 200


class TestReadOnly:
    def test_the_requests_write_nothing_but_the_token_stamp(
        self, client: TestClient, db_connection: sa.Connection, station: StationId
    ) -> None:
        headers = _token(db_connection, station)
        rid = client.get(LIST_URL.format(sid=station), headers=headers).json()[
            "records"
        ][0]["id"]
        statements: list[str] = []

        def record(conn, cursor, statement, *_args):  # noqa: ANN001, ANN202
            statements.append(" ".join(statement.split()[:2]).upper())

        sa.event.listen(db_connection, "before_cursor_execute", record)
        try:
            client.get(LIST_URL.format(sid=station), headers=headers)
            client.get(ONE_URL.format(sid=station, rid=rid), headers=headers)
        finally:
            sa.event.remove(db_connection, "before_cursor_execute", record)
        writes = [s for s in statements if not s.startswith(("SELECT", "SET LOCAL"))]
        assert writes == ["UPDATE ACCESS_TOKENS"] * 2
