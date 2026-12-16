"""Plan 808 — GET /api/v1/stations/{id}/bafu-forecast-runs[/closest]."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from sapphire_flow.api import app
from sapphire_flow.api.publication_gate import PublicationGate, get_publication_gate
from sapphire_flow.api.routes.forecast_lab import (
    get_bafu_forecast_archive_path,
    get_forecast_combination_strategy,
)
from sapphire_flow.api.security import Principal, require_principal
from sapphire_flow.types.enums import (
    AccessTokenRole,
    ModelCombinationStrategy,
    StationKind,
    StationStatus,
)
from sapphire_flow.types.ids import AccessTokenId, StationId, TenantId
from tests.conftest import make_station_config
from tests.unit.services.forecast_lab.test_bafu_runs import write_valid_run

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    from sapphire_flow.types.station import StationConfig

_CODE = "2210"
_STATION_ID = StationId(UUID(int=2210))
_LIST = f"/api/v1/stations/{_STATION_ID}/bafu-forecast-runs"
_CLOSEST = f"{_LIST}/closest"
_T13 = datetime(2026, 11, 23, 13, tzinfo=UTC)
_T15 = datetime(2026, 11, 23, 15, tzinfo=UTC)


@pytest.fixture
def archive(tmp_path: Path) -> Generator[Path, None, None]:
    app.dependency_overrides[get_bafu_forecast_archive_path] = lambda: tmp_path
    yield tmp_path
    app.dependency_overrides.pop(get_bafu_forecast_archive_path, None)


def _principal(
    role: AccessTokenRole = AccessTokenRole.REVIEWER,
    station_ids: frozenset[StationId] = frozenset({_STATION_ID}),
    tenant: TenantId | None = None,
) -> None:
    station_tenant = make_station_config().tenant_id
    app.dependency_overrides[require_principal] = lambda: Principal(
        token_id=AccessTokenId(uuid4()),
        role=role,
        tenant_id=tenant or station_tenant,
        station_ids=station_ids,
    )


def _seed(stores: dict[str, Any], **overrides: Any) -> StationConfig:
    station = make_station_config(code=_CODE, station_id=_STATION_ID, **overrides)
    stores["station_store"].store_station(station)
    _principal()
    return station


def _query(start: datetime, end: datetime) -> dict[str, str]:
    return {"start": start.isoformat(), "end": end.isoformat()}


class TestListRuns:
    def test_runs_in_closed_period_ascending_with_fields(
        self, client: TestClient, fake_stores: dict[str, Any], archive: Path
    ) -> None:
        _seed(fake_stores)
        for t in (_T15, _T13, _T13 - timedelta(hours=1)):
            write_valid_run(archive, t)

        response = client.get(_LIST, params=_query(_T13, _T15))

        assert response.status_code == 200
        body = response.json()
        assert [r["issued_at"] for r in body["runs"]] == [
            "2026-11-23T13:00:00Z",
            "2026-11-23T15:00:00Z",
        ]
        run = body["runs"][0]
        assert run["unit"] == "m3/s"
        assert run["native_step_seconds"] == 3600
        assert run["quality_flags"] == []
        assert run["horizon_start"] == run["points"][0]["valid_time"]
        assert run["horizon_end"] == run["points"][-1]["valid_time"]
        assert set(run["points"][0]) == {
            "valid_time",
            "minimum",
            "p25",
            "median",
            "p75",
            "maximum",
        }
        assert body["unavailable"] == [] and body["reason"] is None
        assert response.headers["cache-control"] == "no-store"

    def test_failing_runs_listed_as_unavailable(
        self, client: TestClient, fake_stores: dict[str, Any], archive: Path
    ) -> None:
        _seed(fake_stores)
        write_valid_run(archive, _T13, unit="cm")
        (
            archive / "parsed" / f"{_CODE}_q_forecast_20261123T150000Z.parquet"
        ).write_bytes(b"corrupt")

        response = client.get(_LIST, params=_query(_T13, _T15))

        assert response.status_code == 200
        assert response.json()["runs"] == []
        assert response.json()["unavailable"] == [
            {"issued_at": "2026-11-23T13:00:00Z", "reason": "unverified_unit"},
            {"issued_at": "2026-11-23T15:00:00Z", "reason": "unreadable_archive_file"},
        ]

    def test_empty_archive(
        self, client: TestClient, fake_stores: dict[str, Any], archive: Path
    ) -> None:
        _seed(fake_stores)
        body = client.get(_LIST, params=_query(_T13, _T15)).json()
        assert body == {"runs": [], "unavailable": [], "reason": None}

    def test_archive_not_mounted(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        _seed(fake_stores)
        app.dependency_overrides[get_bafu_forecast_archive_path] = lambda: None
        response = client.get(_LIST, params=_query(_T13, _T15))
        assert response.status_code == 200
        assert response.json() == {
            "runs": [],
            "unavailable": [],
            "reason": "archive_not_mounted",
        }

    @pytest.mark.parametrize(
        "params",
        [
            {"start": "2026-11-23T13:00:00", "end": "2026-11-23T15:00:00Z"},
            {"start": "2026-11-23T13:00:00Z"},
            _query(_T13, _T13 + timedelta(days=7, seconds=1)),
            _query(_T15, _T13),
            {"start": "0001-01-01T00:00:00+01:00", "end": "0001-01-02T00:00:00+01:00"},
            {"start": "9999-12-31T22:00:00-01:00", "end": "9999-12-31T23:00:00-01:00"},
        ],
    )
    def test_invalid_period_is_422(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        archive: Path,
        params: dict[str, str],
    ) -> None:
        _seed(fake_stores)
        assert client.get(_LIST, params=params).status_code == 422

    def test_run_cap_is_422(
        self, client: TestClient, fake_stores: dict[str, Any], archive: Path
    ) -> None:
        _seed(fake_stores)
        parsed = archive / "parsed"
        parsed.mkdir()
        for i in range(61):
            stamp = (_T13 + timedelta(hours=i)).strftime("%Y%m%dT%H%M%SZ")
            (parsed / f"{_CODE}_q_forecast_{stamp}.parquet").write_bytes(b"x")
        response = client.get(_LIST, params=_query(_T13, _T13 + timedelta(days=3)))
        assert response.status_code == 422
        assert "narrow the range" in response.json()["error"]

    def test_points_equal_the_snapshot_for_the_same_run(
        self, client: TestClient, fake_stores: dict[str, Any], archive: Path
    ) -> None:
        _seed(fake_stores)
        app.dependency_overrides[get_forecast_combination_strategy] = lambda: (
            ModelCombinationStrategy.PRIMARY
        )
        issued = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        issued -= timedelta(hours=1)
        write_valid_run(archive, issued)

        ours = client.get(_LIST, params=_query(issued, issued)).json()["runs"]
        snapshot = client.get(
            "/api/v1/forecast-lab/snapshot", params={"station_code": _CODE}
        ).json()["stations"][0]["bafu_forecast"]

        assert len(ours) == 1
        assert ours[0]["issued_at"] == snapshot["issued_at"]
        assert ours[0]["points"] == snapshot["points"]
        assert len(ours[0]["points"]) == snapshot["point_count"] > 0


class TestClosestRun:
    def test_newest_at_or_before_target(
        self, client: TestClient, fake_stores: dict[str, Any], archive: Path
    ) -> None:
        _seed(fake_stores)
        for t in (_T13, _T15):
            write_valid_run(archive, t)

        response = client.get(
            _CLOSEST,
            params={"valid_at": "2026-11-24T14:30:00Z", "hours_before": 24},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["target_issued_at"] == "2026-11-23T14:30:00Z"
        assert body["selected_issued_at"] == "2026-11-23T13:00:00Z"
        assert body["offset_seconds"] == -5400
        assert body["reason"] is None
        assert body["run"]["issued_at"] == "2026-11-23T13:00:00Z"
        assert response.headers["cache-control"] == "no-store"

    def test_no_matching_run(
        self, client: TestClient, fake_stores: dict[str, Any], archive: Path
    ) -> None:
        _seed(fake_stores)
        write_valid_run(archive, _T13)

        body = client.get(
            _CLOSEST,
            params={
                "valid_at": "2026-11-23T16:00:00Z",
                "hours_before": 0,
                "max_offset_hours": 2,
            },
        ).json()

        assert body == {
            "target_issued_at": "2026-11-23T16:00:00Z",
            "selected_issued_at": None,
            "offset_seconds": None,
            "run": None,
            "reason": "no_matching_run",
        }

    def test_unreadable_selected_run_reports_reason_without_fallback(
        self, client: TestClient, fake_stores: dict[str, Any], archive: Path
    ) -> None:
        _seed(fake_stores)
        write_valid_run(archive, _T13)
        write_valid_run(archive, _T15, unit="cm")

        body = client.get(
            _CLOSEST, params={"valid_at": "2026-11-23T15:00:00Z", "hours_before": 0}
        ).json()

        assert body["selected_issued_at"] == "2026-11-23T15:00:00Z"
        assert body["offset_seconds"] == 0
        assert body["run"] is None
        assert body["reason"] == "unverified_unit"

    def test_archive_not_mounted(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        _seed(fake_stores)
        app.dependency_overrides[get_bafu_forecast_archive_path] = lambda: None
        body = client.get(
            _CLOSEST, params={"valid_at": "2026-11-23T15:00:00Z", "hours_before": 0}
        ).json()
        assert body["run"] is None and body["reason"] == "archive_not_mounted"

    @pytest.mark.parametrize(
        "params",
        [
            {"valid_at": "2026-11-23T15:00:00", "hours_before": 0},
            {"valid_at": "2026-11-23T15:00:00Z", "hours_before": -1},
            {"valid_at": "2026-11-23T15:00:00Z", "hours_before": 121},
            {
                "valid_at": "2026-11-23T15:00:00Z",
                "hours_before": 0,
                "max_offset_hours": 0,
            },
            {
                "valid_at": "2026-11-23T15:00:00Z",
                "hours_before": 0,
                "max_offset_hours": 25,
            },
            {"hours_before": 0},
            {"valid_at": "2026-11-23T15:00:00Z"},
            {"valid_at": "0001-01-01T03:00:00Z", "hours_before": 0},
        ],
    )
    def test_parameter_bounds_are_422(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        archive: Path,
        params: dict[str, Any],
    ) -> None:
        _seed(fake_stores)
        assert client.get(_CLOSEST, params=params).status_code == 422

    @pytest.mark.parametrize(
        "params",
        [
            {"valid_at": "2026-11-23T15:00:00Z", "hours_before": 120},
            {
                "valid_at": "2026-11-23T15:00:00Z",
                "hours_before": 0,
                "max_offset_hours": 1,
            },
            {
                "valid_at": "2026-11-23T15:00:00Z",
                "hours_before": 0,
                "max_offset_hours": 24,
            },
        ],
    )
    def test_parameter_bounds_inclusive(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        archive: Path,
        params: dict[str, Any],
    ) -> None:
        _seed(fake_stores)
        assert client.get(_CLOSEST, params=params).status_code == 200


@pytest.mark.parametrize("path", [_LIST, _CLOSEST])
class TestGating:
    _PARAMS: dict[str, str] = {
        **_query(_T13, _T15),
        "valid_at": "2026-11-23T15:00:00Z",
        "hours_before": "0",
    }

    def test_admin_and_reviewer_allowed(
        self, client: TestClient, fake_stores: dict[str, Any], archive: Path, path: str
    ) -> None:
        _seed(fake_stores)
        assert client.get(path, params=self._PARAMS).status_code == 200
        _principal(AccessTokenRole.ADMIN, frozenset())
        assert client.get(path, params=self._PARAMS).status_code == 200

    def test_consumer_is_403(
        self, client: TestClient, fake_stores: dict[str, Any], archive: Path, path: str
    ) -> None:
        _seed(fake_stores)
        _principal(AccessTokenRole.CONSUMER)
        assert client.get(path, params=self._PARAMS).status_code == 403

    def test_no_key_is_401(
        self, client: TestClient, fake_stores: dict[str, Any], archive: Path, path: str
    ) -> None:
        _seed(fake_stores)
        app.dependency_overrides.pop(require_principal)
        response = client.get(path, params=self._PARAMS)
        assert response.status_code == 401

    def test_out_of_scope_is_404(
        self, client: TestClient, fake_stores: dict[str, Any], archive: Path, path: str
    ) -> None:
        _seed(fake_stores)
        _principal(station_ids=frozenset({StationId(uuid4())}))
        assert client.get(path, params=self._PARAMS).status_code == 404

    def test_unknown_station_is_404(
        self, client: TestClient, fake_stores: dict[str, Any], archive: Path, path: str
    ) -> None:
        _principal()
        assert client.get(path, params=self._PARAMS).status_code == 404

    def test_other_tenant_is_404(
        self, client: TestClient, fake_stores: dict[str, Any], archive: Path, path: str
    ) -> None:
        _seed(fake_stores)
        _principal(tenant=TenantId(uuid4()))
        assert client.get(path, params=self._PARAMS).status_code == 404

    @pytest.mark.parametrize(
        "overrides",
        [
            {"network": "dhm"},
            {"station_kind": StationKind.LAKE},
            {"station_status": StationStatus.ONBOARDING},
        ],
    )
    def test_ineligible_station_is_404(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        archive: Path,
        path: str,
        overrides: dict[str, Any],
    ) -> None:
        _seed(fake_stores, **overrides)
        write_valid_run(archive, _T13)
        assert client.get(path, params=self._PARAMS).status_code == 404

    def test_malformed_station_id_is_400(
        self, client: TestClient, fake_stores: dict[str, Any], archive: Path, path: str
    ) -> None:
        _seed(fake_stores)
        bad = path.replace(str(_STATION_ID), "not-a-uuid")
        assert client.get(bad, params=self._PARAMS).status_code == 400

    def test_publication_gated_tenant_is_403(
        self, client: TestClient, fake_stores: dict[str, Any], archive: Path, path: str
    ) -> None:
        station = _seed(fake_stores)
        app.dependency_overrides[get_publication_gate] = lambda: PublicationGate(
            active_tenant_ids=frozenset({station.tenant_id})
        )
        assert client.get(path, params=self._PARAMS).status_code == 403

    def test_post_is_405(
        self, client: TestClient, fake_stores: dict[str, Any], archive: Path, path: str
    ) -> None:
        _seed(fake_stores)
        assert client.post(path, params=self._PARAMS).status_code == 405

    def test_unhandled_error_is_no_store(
        self, client: TestClient, fake_stores: dict[str, Any], path: str
    ) -> None:
        _seed(fake_stores)

        def broken_config() -> Path | None:
            raise RuntimeError("private configuration details")

        app.dependency_overrides[get_bafu_forecast_archive_path] = broken_config
        with TestClient(app, raise_server_exceptions=False) as safe_client:
            response = safe_client.get(path, params=self._PARAMS)
        assert response.status_code == 500
        assert "private" not in response.text
        assert response.headers["cache-control"] == "no-store"

    def test_unauthenticated_errors_are_no_store(
        self, client: TestClient, fake_stores: dict[str, Any], archive: Path, path: str
    ) -> None:
        def unauthorized() -> Principal:
            raise HTTPException(401, "unauthorized")

        app.dependency_overrides[require_principal] = unauthorized
        response = client.get(path, params=self._PARAMS)
        assert response.status_code == 401
        assert response.headers["cache-control"] == "no-store"
