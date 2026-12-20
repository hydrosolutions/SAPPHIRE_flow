"""M5-lite on a real Postgres: the level_forecast block on the standard detail."""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from sapphire_flow.api import app
from sapphire_flow.api.deps import get_connection, get_stores
from sapphire_flow.api.forecast_level import (
    ForecastLevelReader,
    get_forecast_level_reader,
)
from sapphire_flow.api.security import Principal, require_principal
from sapphire_flow.db.metadata import forecast_values, forecasts, models
from sapphire_flow.store.level_correction_store import PgLevelCorrectionStore
from sapphire_flow.store.rating_curve_store import PgRatingCurveStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.domain import StationThreshold
from sapphire_flow.types.enums import (
    AccessTokenRole,
    InterpolationMethod,
    LevelForecastMode,
    ThresholdSource,
)
from sapphire_flow.types.ids import (
    AccessTokenId,
    LevelCorrectionId,
    RatingCurveId,
    StationId,
    TenantId,
)
from sapphire_flow.types.level_correction import LevelCorrection
from sapphire_flow.types.rating_curve import RatingCurve
from sapphire_flow.types.rating_reference import curve_snapshot
from tests.conftest import make_station_config
from tests.integration.api.test_level_correction_diagnosis import (
    OTHER_TENANT as TENANT,
)
from tests.integration.api.test_level_correction_diagnosis import (
    register_tenants,
)
from tests.unit.api.test_forecast_peak_comparison import setup_reader

if TYPE_CHECKING:
    from collections.abc import Generator

_T = ensure_utc(datetime(2025, 1, 1, tzinfo=UTC))
_ISSUED = ensure_utc(datetime(2025, 1, 2, 12, tzinfo=UTC))
_ADMIN = Principal(
    token_id=AccessTokenId(UUID("00000000-0000-0000-0000-0000000000ad")),
    role=AccessTokenRole.ADMIN,
    tenant_id=None,
    station_ids=frozenset(),
)


@pytest.fixture(autouse=True)
def _reset_reflected() -> Generator[None, None, None]:
    import sapphire_flow.api.routes.tables as tables_mod

    tables_mod._reflected = None
    yield
    tables_mod._reflected = None


def _seed(conn: sa.Connection, tenant: TenantId) -> tuple[StationId, str, RatingCurve]:
    station = make_station_config(rng=random.Random(97), tenant_id=tenant)
    PgStationStore(conn).store_station(station)
    sid = station.id
    model_id = "level_block_model"
    conn.execute(
        sa.insert(models).values(
            id=model_id,
            display_name="m",
            artifact_scope="station",
            description="t",
            created_at=_T,
        )
    )
    curve_store = PgRatingCurveStore(conn)
    curve_store.store_rating_curve(
        RatingCurve(
            id=RatingCurveId(uuid4()),
            station_id=sid,
            version=1,
            valid_from=_T,
            valid_to=None,
            points=[
                {"water_level": 1.0, "discharge": 10.0},
                {"water_level": 3.0, "discharge": 90.0},
            ],
            interpolation=InterpolationMethod.LINEAR,
            uploaded_by=None,
            created_at=_T,
        )
    )
    (curve,) = curve_store.fetch_all_curves_for_station(sid)
    return sid, model_id, curve


def _forecast(conn: sa.Connection, sid: StationId, model_id: str) -> str:
    forecast_id = uuid4()
    conn.execute(
        sa.insert(forecasts).values(
            id=forecast_id,
            station_id=sid,
            model_id=model_id,
            model_artifact_id=None,
            issued_at=_ISSUED,
            representation="quantiles",
            status="raw",
            parameter="discharge",
            units="m3/s",
            qc_status="raw",
        )
    )
    for quantile, value in zip(
        (0.01, 0.05, 0.25, 0.5, 0.75, 0.9, 0.99),
        (1.0, 2.0, 3.0, 50.0, 60.0, 70.0, 100.0),
        strict=True,
    ):
        conn.execute(
            sa.insert(forecast_values).values(
                id=uuid4(),
                forecast_id=forecast_id,
                issued_at=_ISSUED,
                valid_time=_ISSUED + timedelta(hours=24),
                lead_time_hours=24,
                value=value,
                member_id=None,
                quantile=quantile,
            )
        )
    return str(forecast_id)


def _binding(
    sid: StationId, model_id: str, curve: RatingCurve, tenant: TenantId
) -> Any:
    _, binding, _ = setup_reader()
    reference = replace(
        binding.reference,
        station_id=sid,
        tenant_id=tenant,
        rating_curve_id=curve.id,
        curve=curve_snapshot(curve),
        offset_m=0.25,
        verified_at=_T,
    )
    return replace(
        binding,
        station_id=sid,
        tenant_id=tenant,
        station_code=make_station_config(rng=random.Random(97)).code,
        model_ids=frozenset({type(next(iter(binding.model_ids)))(model_id)}),
        reference=reference,
    )


@pytest.fixture
def client(db_connection: sa.Connection) -> Generator[TestClient, None, None]:
    def _conn() -> Generator[sa.Connection, None, None]:
        yield db_connection

    app.dependency_overrides[get_connection] = _conn
    app.dependency_overrides[require_principal] = lambda: _ADMIN
    with TestClient(app, raise_server_exceptions=True) as c:
        yield c
    app.dependency_overrides.clear()


def _use_reader(
    db_connection: sa.Connection, mode: LevelForecastMode, binding: Any
) -> None:
    app.dependency_overrides[get_forecast_level_reader] = lambda: ForecastLevelReader(
        mode=mode, stores=get_stores(db_connection, None), bindings=(binding,)
    )


class TestStandardDetailLevelBlock:
    def test_block_from_real_stores_and_golden_against_mode_off(
        self, client: TestClient, db_connection: sa.Connection
    ) -> None:
        register_tenants(db_connection)
        sid, model_id, curve = _seed(db_connection, TENANT)
        forecast_id = _forecast(db_connection, sid, model_id)
        PgLevelCorrectionStore(db_connection).add(
            LevelCorrection(
                id=LevelCorrectionId(uuid4()),
                station_id=sid,
                method="constant",
                offset_m=0.03,
                slope=0.0,
                pivot_stage_m=None,
                range_min_m=0.5,
                range_max_m=2.0,
                valid_from=_T,
                valid_to=None,
                basis="estimated_from_pairs",
                reason="test",
                requested_by="A",
                created_at=_T,
                confirmed_by="B",
                confirmed_at=_T,
                fit_start=ensure_utc(_T - timedelta(days=30)),
                fit_end=_T,
            )
        )
        binding = _binding(sid, model_id, curve, TENANT)

        _use_reader(db_connection, LevelForecastMode.OFF, binding)
        off = client.get(f"/api/v1/forecasts/{forecast_id}")
        _use_reader(db_connection, LevelForecastMode.ON, binding)
        on = client.get(f"/api/v1/forecasts/{forecast_id}")

        assert off.status_code == on.status_code == 200, on.text
        off_body, on_body = off.json(), on.json()
        assert off_body.pop("level_forecast") is None
        block = on_body.pop("level_forecast")
        assert on_body == off_body
        assert block["availability"] == "available"
        assert block["table"]["id"] == str(curve.id)
        assert block["levels"]["0.5"][0]["level_m"] == pytest.approx(1.75)
        assert block["levels"]["0.99"][0]["status"] == "extrapolated_above"
        assert block["correction"]["offset_m"] == 0.03
        assert block["correction"]["used_for_model_input"] is False
        assert block["levels"]["0.5"][0]["paired_range"] == "inside"
        assert block["levels"]["0.99"][0]["paired_range"] == "above"
        assert block["thresholds"] == []

    def test_thresholds_on_both_scales_from_real_stores(
        self, client: TestClient, db_connection: sa.Connection
    ) -> None:
        register_tenants(db_connection)
        sid, model_id, curve = _seed(db_connection, TENANT)
        forecast_id = _forecast(db_connection, sid, model_id)
        PgStationStore(db_connection).store_thresholds(
            [
                StationThreshold(
                    station_id=sid,
                    danger_level="High",
                    parameter="water_level",
                    value=1.75,
                    source=ThresholdSource.AUTHORITY,
                    created_at=_T,
                    updated_at=_T,
                )
            ]
        )
        _use_reader(
            db_connection,
            LevelForecastMode.ON,
            _binding(sid, model_id, curve, TENANT),
        )
        response = client.get(f"/api/v1/forecasts/{forecast_id}")
        assert response.status_code == 200, response.text
        block = response.json()["level_forecast"]
        (item,) = block["thresholds"]
        assert item["discharge_m3s"] == pytest.approx(50.0)
        point = item["points"]["0.75"][0]
        assert point == {
            "discharge_exceeded": True,
            "level_exceeded": True,
            "thresholds_disagree": False,
        }
        assert block["thresholds_disagree"] is False

    def test_station_without_binding_has_no_block(
        self, client: TestClient, db_connection: sa.Connection
    ) -> None:
        register_tenants(db_connection)
        sid, model_id, _ = _seed(db_connection, TENANT)
        forecast_id = _forecast(db_connection, sid, model_id)
        app.dependency_overrides[get_forecast_level_reader] = lambda: (
            ForecastLevelReader(
                mode=LevelForecastMode.ON,
                stores=get_stores(db_connection, None),
                bindings=(),
            )
        )
        response = client.get(f"/api/v1/forecasts/{forecast_id}")
        assert response.status_code == 200
        assert response.json()["level_forecast"] is None


class TestHtmlDetailPanels:
    def test_mode_on_page_has_both_panels_and_thresholds(
        self, client: TestClient, db_connection: sa.Connection
    ) -> None:
        from sapphire_flow.api.security import require_admin

        app.dependency_overrides[require_admin] = lambda: _ADMIN
        register_tenants(db_connection)
        sid, model_id, curve = _seed(db_connection, TENANT)
        forecast_id = _forecast(db_connection, sid, model_id)
        PgStationStore(db_connection).store_thresholds(
            [
                StationThreshold(
                    station_id=sid,
                    danger_level="High",
                    parameter="water_level",
                    value=1.75,
                    source=ThresholdSource.AUTHORITY,
                    created_at=_T,
                    updated_at=_T,
                )
            ]
        )
        binding = _binding(sid, model_id, curve, TENANT)

        _use_reader(db_connection, LevelForecastMode.ON, binding)
        on = client.get(f"/forecasts/{forecast_id}/")
        _use_reader(db_connection, LevelForecastMode.OFF, binding)
        off = client.get(f"/forecasts/{forecast_id}/")

        assert on.status_code == off.status_code == 200, on.text
        assert "Old peak comparison (config table, now)" in on.text
        assert "New thresholds (table at issue, sensor scale)" in on.text
        assert "discharge 50.00 m3/s" in on.text
        assert "level-thresholds" not in off.text
