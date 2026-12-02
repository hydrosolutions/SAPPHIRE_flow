from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

import pytest

from sapphire_flow.types.datetime import UtcDatetime, ensure_utc
from sapphire_flow.types.dhm_delivery import DELIVERY_ID, OCTOBER_DELIVERY_ID
from sapphire_flow.types.domain import InputQualityFlag, QcFlag
from sapphire_flow.types.enums import (
    AccessTokenRole,
    EnsembleRepresentation,
    ForecastDataUse,
    ForecastStatus,
    InputQualityCategory,
    InputQualityLevel,
    ModelArtifactStatus,
    ModelAssignmentStatus,
    NwpCycleSource,
    QcStatus,
    StationKind,
    StationStatus,
)
from sapphire_flow.types.ids import (
    AccessTokenId,
    ForecastId,
    ModelId,
    StationGroupId,
    StationId,
    TenantId,
)
from sapphire_flow.types.station import (
    GroupModelAssignment,
    ModelAssignment,
    StationGroup,
)
from tests.conftest import (
    make_forecast_ensemble,
    make_observation,
    make_station_config,
)

if TYPE_CHECKING:
    from fastapi.testclient import TestClient


def _set_principal(role: AccessTokenRole, station_ids: frozenset[StationId]) -> None:
    from sapphire_flow.api import app
    from sapphire_flow.api.security import Principal, require_principal

    app.dependency_overrides[require_principal] = lambda: Principal(
        token_id=AccessTokenId(uuid4()),
        role=role,
        tenant_id=None,
        station_ids=station_ids,
    )


_EPOCH = ensure_utc(datetime(2025, 1, 1, tzinfo=UTC))


def _make_operational_forecast(
    *,
    station_id: StationId,
    issued_at: UtcDatetime | None = None,
    rng: random.Random | None = None,
) -> Any:
    from sapphire_flow.types.forecast import OperationalForecast

    rng = rng or random.Random(99)
    iat = issued_at or _EPOCH
    ensemble = make_forecast_ensemble(
        station_id=station_id, rng=rng, n_members=3, n_steps=5
    )
    return OperationalForecast(
        id=ForecastId(uuid4()),
        station_id=station_id,
        model_id=ModelId("test_model"),
        model_artifact_id=None,
        issued_at=iat,
        nwp_cycle_reference_time=iat,
        nwp_cycle_source=NwpCycleSource.PRIMARY,
        representation=EnsembleRepresentation.MEMBERS,
        status=ForecastStatus.RAW,
        version=1,
        warm_up_source=None,
        warm_up_state_age_hours=None,
        observation_staleness_hours=None,
        ensemble=ensemble,
        created_at=iat,
        updated_at=iat,
    )


class TestListStations:
    def test_empty(self, client: TestClient) -> None:
        resp = client.get("/api/v1/stations")
        assert resp.status_code == 200
        body = resp.json()
        assert body["items"] == []
        assert body["total"] == 0
        assert body["limit"] == 50
        assert body["offset"] == 0

    def test_returns_station(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)

        resp = client.get("/api/v1/stations")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 1
        item = body["items"][0]
        assert item["id"] == str(station.id)
        assert item["code"] == station.code
        assert item["name"] == station.name
        assert item["station_kind"] == station.station_kind.value
        assert item["station_status"] == station.station_status.value
        assert item["network"] == station.network
        assert item["ownership"] == station.ownership.value
        assert isinstance(item["measured_parameters"], list)
        loc = item["location"]
        assert loc["lon"] == station.location.lon
        assert loc["lat"] == station.location.lat

    def test_pagination_limit(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        for i in range(3):
            s = make_station_config(code=f"S-{i}", rng=random.Random(i + 10))
            fake_stores["station_store"].store_station(s)

        resp = client.get("/api/v1/stations", params={"limit": 1})
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["items"]) == 1
        assert body["total"] == 3
        assert body["limit"] == 1

    def test_pagination_offset(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        for i in range(3):
            s = make_station_config(code=f"S-{i}", rng=random.Random(i + 10))
            fake_stores["station_store"].store_station(s)

        resp = client.get("/api/v1/stations", params={"limit": 10, "offset": 2})
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["items"]) == 1
        assert body["offset"] == 2

    def test_filter_by_kind(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        river = make_station_config(
            station_kind=StationKind.RIVER, rng=random.Random(1)
        )
        lake = make_station_config(
            station_kind=StationKind.LAKE, code="LAKE-1", rng=random.Random(2)
        )
        fake_stores["station_store"].store_station(river)
        fake_stores["station_store"].store_station(lake)

        resp = client.get("/api/v1/stations", params={"kind": "lake"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 1
        assert body["items"][0]["station_kind"] == "lake"

    def test_filter_by_status(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        active = make_station_config(
            station_status=StationStatus.OPERATIONAL, rng=random.Random(1)
        )
        inactive = make_station_config(
            station_status=StationStatus.DECOMMISSIONED,
            code="DECOM-1",
            rng=random.Random(2),
        )
        fake_stores["station_store"].store_station(active)
        fake_stores["station_store"].store_station(inactive)

        resp = client.get("/api/v1/stations", params={"status": "operational"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 1
        assert body["items"][0]["station_status"] == "operational"


class TestGetStation:
    def test_mismatched_group_assignment_is_unavailable(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)
        group = StationGroup(
            id=StationGroupId(uuid4()),
            name="forecast group",
            station_ids=frozenset({station.id}),
            tenant_id=station.tenant_id,
            created_at=_EPOCH,
        )
        fake_stores["group_store"].store_group(group)
        assignment = GroupModelAssignment(
            group_id=StationGroupId(uuid4()),
            model_id=ModelId("se_cmal"),
            time_step=timedelta(days=1),
            status=ModelAssignmentStatus.ACTIVE,
            priority=50,
            created_at=_EPOCH,
        )
        fake_stores["group_store"].seed_group_model_assignment(
            group.id, assignment.model_id, assignment
        )
        response = client.get(f"/api/v1/stations/{station.id}")
        assert response.status_code == 503
        assert "Model assignments unavailable" in response.text
        assert str(assignment.group_id) not in response.text

    @pytest.mark.parametrize("with_station_assignment", [False, True])
    def test_group_assignments_share_priority_order(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        with_station_assignment: bool,
    ) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)
        group = StationGroup(
            id=StationGroupId(uuid4()),
            name="forecast group",
            station_ids=frozenset({station.id}),
            tenant_id=station.tenant_id,
            created_at=_EPOCH,
        )
        fake_stores["group_store"].store_group(group)
        fake_stores["group_store"].store_group_model_assignment(
            GroupModelAssignment(
                group_id=group.id,
                model_id=ModelId("se_cmal"),
                time_step=timedelta(days=1),
                status=ModelAssignmentStatus.ACTIVE,
                priority=50,
                created_at=_EPOCH,
            )
        )
        if with_station_assignment:
            for model, priority in [("climatology_fallback", 100), ("se_cmal", 90)]:
                fake_stores["station_store"].store_model_assignment(
                    ModelAssignment(
                        station_id=station.id,
                        model_id=ModelId(model),
                        time_step=timedelta(hours=12),
                        status=ModelAssignmentStatus.ACTIVE,
                        priority=priority,
                        created_at=_EPOCH,
                    )
                )
        response = client.get(f"/api/v1/stations/{station.id}")
        assert response.status_code == 200
        actual = [
            (a["model_id"], a["priority"], a["time_step_hours"])
            for a in response.json()["model_assignments"]
        ]
        expected = [("se_cmal", 50, 24)]
        if with_station_assignment:
            expected.extend([("se_cmal", 90, 12), ("climatology_fallback", 100, 12)])
        assert actual == expected

    @pytest.mark.parametrize("foreign_tenant", [False, True])
    def test_group_metadata_is_scoped_and_preserves_inactive_status(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        foreign_tenant: bool,
    ) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)
        group = StationGroup(
            id=StationGroupId(uuid4()),
            name="private group name",
            station_ids=frozenset({station.id}),
            tenant_id=TenantId(uuid4()) if foreign_tenant else station.tenant_id,
            created_at=_EPOCH,
        )
        fake_stores["group_store"].store_group(group)
        inactive = next(
            s for s in ModelAssignmentStatus if s is not ModelAssignmentStatus.ACTIVE
        )
        fake_stores["group_store"].store_group_model_assignment(
            GroupModelAssignment(
                group_id=group.id,
                model_id=ModelId("se_cmal"),
                time_step=timedelta(days=1),
                status=inactive,
                priority=50,
                created_at=_EPOCH,
            )
        )
        response = client.get(f"/api/v1/stations/{station.id}")
        if foreign_tenant:
            assert response.status_code == 503
            assert "Model assignments unavailable" in response.text
            assert str(group.id) not in response.text
            assert group.name not in response.text
            assert str(group.tenant_id) not in response.text
        else:
            assert response.status_code == 200
            assert response.json()["model_assignments"][0]["status"] == inactive.value

    def test_found(self, client: TestClient, fake_stores: dict[str, Any]) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)

        resp = client.get(f"/api/v1/stations/{station.id}")
        assert resp.status_code == 200
        body = resp.json()
        assert body["id"] == str(station.id)
        assert body["code"] == station.code
        assert body["timezone"] == station.timezone
        assert body["gauging_status"] == station.gauging_status.value
        assert "thresholds" in body
        assert "model_assignments" in body
        assert "weather_sources" in body
        assert body["no_floor"] is True
        assert "created_at" in body
        assert "updated_at" in body

    def test_model_assignment_exposes_model_tier(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)
        fake_stores["station_store"].store_model_assignment(
            ModelAssignment(
                station_id=station.id,
                model_id=ModelId("persistence_fallback"),
                time_step=timedelta(hours=24),
                status=ModelAssignmentStatus.ACTIVE,
                priority=90,
                created_at=_EPOCH,
            )
        )

        resp = client.get(f"/api/v1/stations/{station.id}")
        assert resp.status_code == 200
        assignments = resp.json()["model_assignments"]
        assert assignments[0]["model_id"] == "persistence_fallback"
        assert assignments[0]["model_tier"] == "fallback"

    def test_no_floor_false_when_climatology_artifact_is_active(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)
        fake_stores["artifact_store"].store_artifact(
            ModelId("climatology_fallback"),
            b"floor",
            _EPOCH,
            _EPOCH,
            _EPOCH,
            station_id=station.id,
            status=ModelArtifactStatus.ACTIVE,
        )

        resp = client.get(f"/api/v1/stations/{station.id}")
        assert resp.status_code == 200
        assert resp.json()["no_floor"] is False

    def test_not_found(self, client: TestClient) -> None:
        resp = client.get(f"/api/v1/stations/{uuid4()}")
        assert resp.status_code == 404
        body = resp.json()
        assert "error" in body


class TestListObservations:
    @pytest.mark.parametrize("delivery_id", [DELIVERY_ID, OCTOBER_DELIVERY_ID])
    def test_restricted_delivery_values_are_visible_to_scoped_reviewers(
        self, client: TestClient, fake_stores: dict[str, Any], delivery_id: str
    ) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)
        restricted = replace(
            make_observation(
                station_id=station.id,
                parameter="discharge",
                timestamp=ensure_utc(datetime(2025, 1, 1, 6, tzinfo=UTC)),
                rng=random.Random(2),
            ),
            delivery_id=delivery_id,
        )
        ordinary = make_observation(
            station_id=station.id,
            parameter="discharge",
            timestamp=ensure_utc(datetime(2025, 1, 1, 7, tzinfo=UTC)),
            rng=random.Random(3),
        )
        fake_stores["obs_store"].store_observations([restricted, ordinary])
        url = f"/api/v1/stations/{station.id}/observations"
        params = {
            "parameter": "discharge",
            "start": "2025-01-01T00:00:00Z",
            "end": "2025-01-02T00:00:00Z",
        }

        _set_principal(AccessTokenRole.CONSUMER, frozenset({station.id}))
        consumer = client.get(url, params=params)
        assert consumer.status_code == 200
        assert [row["id"] for row in consumer.json()] == [str(ordinary.id)]

        _set_principal(AccessTokenRole.REVIEWER, frozenset({station.id}))
        reviewer = client.get(url, params=params)
        assert reviewer.status_code == 200
        assert {row["id"] for row in reviewer.json()} == {
            str(restricted.id),
            str(ordinary.id),
        }

        _set_principal(AccessTokenRole.ADMIN, frozenset())
        admin = client.get(url, params=params)
        assert admin.status_code == 200
        assert {row["id"] for row in admin.json()} == {
            str(restricted.id),
            str(ordinary.id),
        }

    @pytest.mark.parametrize("scope", ["empty", "other_station"])
    def test_restricted_delivery_reviewer_requires_station_scope(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        scope: Literal["empty", "other_station"],
    ) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)
        station_ids = (
            frozenset() if scope == "empty" else frozenset({StationId(uuid4())})
        )
        _set_principal(AccessTokenRole.REVIEWER, station_ids)

        response = client.get(
            f"/api/v1/stations/{station.id}/observations",
            params={
                "parameter": "discharge",
                "start": "2025-01-01T00:00:00Z",
                "end": "2025-01-02T00:00:00Z",
            },
        )

        assert response.status_code == 404

    def test_returns_observations(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        rng = random.Random(1)
        station = make_station_config(rng=rng)
        fake_stores["station_store"].store_station(station)

        obs = make_observation(
            station_id=station.id,
            parameter="discharge",
            timestamp=ensure_utc(datetime(2025, 1, 1, 6, tzinfo=UTC)),
            rng=random.Random(2),
        )
        obs = replace(
            obs,
            qc_flags=[
                QcFlag(
                    rule_id="range_check",
                    rule_version="2.0.0",
                    status=QcStatus.QC_SUSPECT,
                    detail="test flag",
                )
            ],
        )
        fake_stores["obs_store"].store_observations([obs])

        resp = client.get(
            f"/api/v1/stations/{station.id}/observations",
            params={
                "parameter": "discharge",
                "start": "2025-01-01T00:00:00Z",
                "end": "2025-01-02T00:00:00Z",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert len(body) == 1
        item = body[0]
        assert item["id"] == str(obs.id)
        assert item["station_id"] == str(station.id)
        assert item["parameter"] == "discharge"
        assert item["source"] == obs.source.value
        assert item["qc_status"] == obs.qc_status.value
        assert isinstance(item["qc_flags"], list)
        assert item["qc_flags"][0]["rule_version"] == "2.0.0"

    def test_qc_flags_json_is_byte_identical_for_a_calculated_station_row(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        """Plan 402 T3 Verification: typing qc_flags must not change the wire
        JSON for a calculated-station observation (`upstream_propagated`,
        status qc_passed, detail naming the component stations)."""
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)
        obs = make_observation(
            station_id=station.id,
            parameter="discharge",
            timestamp=ensure_utc(datetime(2025, 1, 1, 6, tzinfo=UTC)),
            rng=random.Random(2),
        )
        obs = replace(
            obs,
            qc_flags=[
                QcFlag(
                    rule_id="upstream_propagated",
                    rule_version="component_derivation/v1",
                    status=QcStatus.QC_PASSED,
                    detail='{"components": ["A", "B"]}',
                )
            ],
            qc_rule_version="component_derivation/v1",
        )
        fake_stores["obs_store"].store_observations([obs])

        resp = client.get(
            f"/api/v1/stations/{station.id}/observations",
            params={
                "parameter": "discharge",
                "start": "2025-01-01T00:00:00Z",
                "end": "2025-01-02T00:00:00Z",
            },
        )
        item = resp.json()[0]
        assert item["qc_flags"] == [
            {
                "rule_id": "upstream_propagated",
                "rule_version": "component_derivation/v1",
                "status": "qc_passed",
                "detail": '{"components": ["A", "B"]}',
            }
        ]
        assert item["qc_rule_version"] == "component_derivation/v1"

    def test_qc_flags_json_is_byte_identical_for_a_pre_324_row(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)
        obs = make_observation(
            station_id=station.id,
            parameter="water_level",
            timestamp=ensure_utc(datetime(2025, 1, 1, 6, tzinfo=UTC)),
            rng=random.Random(3),
        )
        obs = replace(
            obs,
            qc_flags=[
                QcFlag(
                    rule_id="range_check",
                    rule_version="1.1-datum",
                    status=QcStatus.QC_FAILED,
                    detail="pre-324 stored flag",
                )
            ],
            qc_rule_version="1.1-datum",
        )
        fake_stores["obs_store"].store_observations([obs])

        resp = client.get(
            f"/api/v1/stations/{station.id}/observations",
            params={
                "parameter": "water_level",
                "start": "2025-01-01T00:00:00Z",
                "end": "2025-01-02T00:00:00Z",
            },
        )
        item = resp.json()[0]
        assert item["qc_flags"] == [
            {
                "rule_id": "range_check",
                "rule_version": "1.1-datum",
                "status": "qc_failed",
                "detail": "pre-324 stored flag",
            }
        ]
        assert item["qc_rule_version"] == "1.1-datum"

    def test_missing_required_params(self, client: TestClient) -> None:
        resp = client.get(f"/api/v1/stations/{uuid4()}/observations")
        assert resp.status_code == 422

    def test_empty_range(self, client: TestClient, fake_stores: dict[str, Any]) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)

        resp = client.get(
            f"/api/v1/stations/{station.id}/observations",
            params={
                "parameter": "discharge",
                "start": "2025-06-01T00:00:00Z",
                "end": "2025-06-02T00:00:00Z",
            },
        )
        assert resp.status_code == 200
        assert resp.json() == []


class TestListForecasts:
    def test_returns_forecasts(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)

        fc = _make_operational_forecast(station_id=station.id, rng=random.Random(2))
        fake_stores["forecast_store"].store_forecast(fc)

        resp = client.get(
            f"/api/v1/stations/{station.id}/forecasts",
            params={
                "start": "2024-12-31T00:00:00Z",
                "end": "2025-01-02T00:00:00Z",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 1
        item = body["items"][0]
        assert item["id"] == str(fc.id)
        assert item["station_id"] == str(station.id)
        assert item["model_id"] == str(fc.model_id)
        assert item["parameter"] == fc.ensemble.parameter
        assert item["representation"] == fc.representation.value
        assert item["status"] == fc.status.value
        assert item["nwp_cycle_source"] == fc.nwp_cycle_source.value

    def test_pagination(self, client: TestClient, fake_stores: dict[str, Any]) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)

        for i in range(3):
            iat = ensure_utc(datetime(2025, 1, 1, i, tzinfo=UTC))
            fc = _make_operational_forecast(
                station_id=station.id, issued_at=iat, rng=random.Random(10 + i)
            )
            fake_stores["forecast_store"].store_forecast(fc)

        resp = client.get(
            f"/api/v1/stations/{station.id}/forecasts",
            params={
                "start": "2024-12-31T00:00:00Z",
                "end": "2025-01-02T00:00:00Z",
                "limit": 2,
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["items"]) == 2
        assert body["total"] == 3
        assert body["limit"] == 2

    def test_empty_when_no_forecasts(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)

        resp = client.get(
            f"/api/v1/stations/{station.id}/forecasts",
            params={
                "start": "2025-06-01T00:00:00Z",
                "end": "2025-06-02T00:00:00Z",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["items"] == []
        assert body["total"] == 0


class TestListForecastsQcFlags:
    """Plan 402 T3: the station forecast LIST must carry qc_flags too —
    ForecastSummaryRow (not just ForecastDetail)."""

    def test_flagged_forecast_returns_its_flags(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)

        fc = replace(
            _make_operational_forecast(station_id=station.id, rng=random.Random(2)),
            qc_flags=(
                QcFlag(
                    rule_id="ensemble_spread",
                    rule_version="1.0",
                    status=QcStatus.QC_SUSPECT,
                    detail="suspect spread",
                ),
            ),
        )
        fake_stores["forecast_store"].store_forecast(fc)

        resp = client.get(
            f"/api/v1/stations/{station.id}/forecasts",
            params={"start": "2024-12-31T00:00:00Z", "end": "2025-01-02T00:00:00Z"},
        )
        assert resp.status_code == 200
        flags = resp.json()["items"][0]["qc_flags"]
        assert flags == [
            {
                "rule_id": "ensemble_spread",
                "rule_version": "1.0",
                "status": "qc_suspect",
                "detail": "suspect spread",
            }
        ]

    def test_unflagged_forecast_returns_empty_list(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)
        fc = _make_operational_forecast(station_id=station.id, rng=random.Random(2))
        fake_stores["forecast_store"].store_forecast(fc)

        resp = client.get(
            f"/api/v1/stations/{station.id}/forecasts",
            params={"start": "2024-12-31T00:00:00Z", "end": "2025-01-02T00:00:00Z"},
        )
        assert resp.json()["items"][0]["qc_flags"] == []


class TestObservationQcRuleVersion:
    """Plan 402 T3: ObservationResponse.qc_rule_version — the stored value,
    null when none is stored."""

    def test_returns_stored_qc_rule_version(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)
        obs = make_observation(
            station_id=station.id,
            parameter="discharge",
            timestamp=ensure_utc(datetime(2025, 1, 1, 6, tzinfo=UTC)),
            rng=random.Random(2),
        )
        obs = replace(obs, qc_rule_version="1.2-datum")
        fake_stores["obs_store"].store_observations([obs])

        resp = client.get(
            f"/api/v1/stations/{station.id}/observations",
            params={
                "parameter": "discharge",
                "start": "2025-01-01T00:00:00Z",
                "end": "2025-01-02T00:00:00Z",
            },
        )
        assert resp.status_code == 200
        assert resp.json()[0]["qc_rule_version"] == "1.2-datum"

    def test_null_when_none_stored(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)
        obs = make_observation(
            station_id=station.id,
            parameter="discharge",
            timestamp=ensure_utc(datetime(2025, 1, 1, 6, tzinfo=UTC)),
            rng=random.Random(2),
        )
        obs = replace(obs, qc_rule_version=None)
        fake_stores["obs_store"].store_observations([obs])

        resp = client.get(
            f"/api/v1/stations/{station.id}/observations",
            params={
                "parameter": "discharge",
                "start": "2025-01-01T00:00:00Z",
                "end": "2025-01-02T00:00:00Z",
            },
        )
        assert resp.json()[0]["qc_rule_version"] is None


class TestListForecastsInputQuality:
    """Plan 253 T1c / OD-2: input_quality + input_quality_flags are visible
    to every authenticated role (no role-filtering), a legacy row with no
    assessment serialises as null (not silently dropped, not FULL), and the
    degraded_only filter returns exactly the assessed-degraded set."""

    _FLAGS = (
        InputQualityFlag(
            category=InputQualityCategory.OBSERVATION,
            level=InputQualityLevel.DEGRADED,
            detail="Observations 48.0h stale (threshold: 24.0h)",
        ),
    )

    def test_degraded_forecast_visible_to_admin_and_consumer(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        import dataclasses

        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)
        fc = dataclasses.replace(
            _make_operational_forecast(station_id=station.id, rng=random.Random(2)),
            input_quality=InputQualityLevel.DEGRADED,
            input_quality_flags=self._FLAGS,
        )
        fake_stores["forecast_store"].store_forecast(fc)

        for role, station_ids in (
            (AccessTokenRole.ADMIN, frozenset()),
            (AccessTokenRole.CONSUMER, frozenset({station.id})),
        ):
            _set_principal(role, station_ids)
            resp = client.get(
                f"/api/v1/stations/{station.id}/forecasts",
                params={
                    "start": "2024-12-31T00:00:00Z",
                    "end": "2025-01-02T00:00:00Z",
                },
            )
            assert resp.status_code == 200, role
            item = resp.json()["items"][0]
            assert item["input_quality"] == "degraded", role
            assert item["input_quality_flags"] == [
                {
                    "category": "observation",
                    "level": "degraded",
                    "detail": "Observations 48.0h stale (threshold: 24.0h)",
                }
            ], role

    def test_legacy_forecast_serialises_input_quality_as_null(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)
        fc = _make_operational_forecast(station_id=station.id, rng=random.Random(2))
        assert fc.input_quality is None
        fake_stores["forecast_store"].store_forecast(fc)

        resp = client.get(
            f"/api/v1/stations/{station.id}/forecasts",
            params={
                "start": "2024-12-31T00:00:00Z",
                "end": "2025-01-02T00:00:00Z",
            },
        )
        assert resp.status_code == 200
        item = resp.json()["items"][0]
        assert item["input_quality"] is None
        assert item["input_quality_flags"] is None

    def test_degraded_only_filter_excludes_unknown_and_full(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        import dataclasses

        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)

        # Plan 327: three forecasts for ONE station/model/parameter need three
        # DISTINCT issue times — `uq_forecasts_station_model_issued_param`
        # admits only one per issue time, and the fake now models that.
        unknown = _make_operational_forecast(
            station_id=station.id,
            issued_at=_EPOCH,
            rng=random.Random(2),
        )
        full = dataclasses.replace(
            _make_operational_forecast(
                station_id=station.id,
                issued_at=ensure_utc(_EPOCH + timedelta(hours=6)),
                rng=random.Random(3),
            ),
            input_quality=InputQualityLevel.FULL,
        )
        degraded = dataclasses.replace(
            _make_operational_forecast(
                station_id=station.id,
                issued_at=ensure_utc(_EPOCH + timedelta(hours=12)),
                rng=random.Random(4),
            ),
            input_quality=InputQualityLevel.DEGRADED,
            input_quality_flags=self._FLAGS,
        )
        for fc in (unknown, full, degraded):
            fake_stores["forecast_store"].store_forecast(fc)

        resp = client.get(
            f"/api/v1/stations/{station.id}/forecasts",
            params={
                "start": "2024-12-31T00:00:00Z",
                "end": "2025-01-02T00:00:00Z",
                "degraded_only": True,
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 1
        assert body["items"][0]["id"] == str(degraded.id)


class TestSupersededForecastsInTheStationListing:
    """Plan 328 T3 — `GET /stations/{id}/forecasts` is a HISTORICAL reader.

    ⛔ It keeps superseded rows deliberately: it is the record, and each row
    carries its own `status`. This pins that disposition rather than leaving
    it to a table in a document.
    """

    def test_the_listing_shows_both_rows_and_distinguishes_them(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        station = make_station_config(rng=random.Random(1))
        fake_stores["station_store"].store_station(station)

        original = _make_operational_forecast(
            station_id=station.id, issued_at=_EPOCH, rng=random.Random(41)
        )
        fake_stores["forecast_store"].store_forecast(original)
        replacement = _make_operational_forecast(
            station_id=station.id, issued_at=_EPOCH, rng=random.Random(42)
        )
        fake_stores["forecast_store"].store_forecast(replacement)

        resp = client.get(
            f"/api/v1/stations/{station.id}/forecasts",
            params={"start": "2024-12-31T00:00:00Z", "end": "2025-01-02T00:00:00Z"},
        )

        assert resp.status_code == 200
        body = resp.json()
        by_id = {item["id"]: item["status"] for item in body["items"]}
        assert body["total"] == 2
        assert by_id[str(original.id)] == ForecastStatus.SUPERSEDED.value
        assert by_id[str(replacement.id)] == ForecastStatus.RAW.value


class TestOrdinaryForecastPageBoundary:
    @pytest.mark.parametrize(
        "purpose", [None, "standard", ForecastDataUse.EXPIRED_RATING_TEST]
    )
    @pytest.mark.parametrize("offset", [0, 100])
    def test_wrong_purpose_refuses_before_count_or_page(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        purpose: object,
        offset: int,
    ) -> None:
        class Store:
            data_use = purpose

            def fetch_forecast_summaries(
                self, *args: object, **kwargs: object
            ) -> object:
                raise AssertionError(
                    "forecast count/page queried before purpose refusal"
                )

        fake_stores["forecast_store"] = Store()
        response = client.get(f"/api/v1/stations/{uuid4()}/forecasts?offset={offset}")
        assert response.status_code == 503
        assert response.json() == {
            "error": "Ordinary forecast reads are unavailable",
            "detail": None,
        }

    def test_all_classes_checked_before_first_row_rendering(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        class UnrenderableStandard:
            data_use = ForecastDataUse.STANDARD

            def __getattr__(self, name: str) -> object:
                raise AssertionError(
                    "first row rendered before validating the complete page"
                )

        class Store:
            data_use = ForecastDataUse.STANDARD

            def fetch_forecast_summaries(
                self, *args: object, **kwargs: object
            ) -> object:
                return [
                    UnrenderableStandard(),
                    SimpleNamespace(data_use=ForecastDataUse.EXPIRED_RATING_TEST),
                ], 987654

        fake_stores["forecast_store"] = Store()
        response = client.get(f"/api/v1/stations/{uuid4()}/forecasts")
        assert response.status_code == 503
        assert "987654" not in response.text


class TestForecastPagePublicationOrder:
    def test_wrong_purpose_precedes_publication_lock_and_count(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        from sapphire_flow.api import app
        from sapphire_flow.api.publication_gate import (
            PublicationGate,
            get_publication_gate,
        )

        station = make_station_config()
        fake_stores["station_store"].store_station(station)
        fake_stores["forecast_store"] = object()

        class PublicationStore:
            def __getattr__(self, name: str) -> object:
                raise AssertionError(
                    "publication query before purpose refusal: " + name
                )

        fake_stores["publication_store"] = PublicationStore()
        app.dependency_overrides[get_publication_gate] = lambda: PublicationGate(
            active_tenant_ids=frozenset({station.tenant_id})
        )
        response = client.get(f"/api/v1/stations/{station.id}/forecasts?offset=999")
        assert response.status_code == 503

    def test_foreign_scope_precedes_wrong_purpose(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        from sapphire_flow.api import app
        from sapphire_flow.api.security import Principal, require_principal
        from sapphire_flow.types.enums import AccessTokenRole
        from sapphire_flow.types.ids import AccessTokenId

        fake_stores["forecast_store"] = object()
        app.dependency_overrides[require_principal] = lambda: Principal(
            token_id=AccessTokenId(uuid4()),
            role=AccessTokenRole.CONSUMER,
            tenant_id=None,
            station_ids=frozenset(),
        )
        assert client.get(f"/api/v1/stations/{uuid4()}/forecasts").status_code == 404

    def test_gated_page_checks_all_classes_before_metadata(
        self, client: TestClient, fake_stores: dict[str, Any]
    ) -> None:
        from sapphire_flow.api import app
        from sapphire_flow.api.publication_gate import (
            PublicationGate,
            get_publication_gate,
        )

        station = make_station_config()
        fake_stores["station_store"].store_station(station)
        first, second = uuid4(), uuid4()

        class PublicationStore:
            def lock_read_snapshot(self) -> None:
                pass

            def fetch_selected_ids(self, *args: object, **kwargs: object) -> object:
                return [first, second], 987654

            def __getattr__(self, name: str) -> object:
                raise AssertionError(
                    "metadata rendered before page class check: " + name
                )

        class Store:
            data_use = ForecastDataUse.STANDARD

            def fetch_forecast(self, fid: object) -> object:
                return SimpleNamespace(
                    data_use=ForecastDataUse.STANDARD
                    if fid == first
                    else ForecastDataUse.EXPIRED_RATING_TEST
                )

        fake_stores["forecast_store"] = Store()
        fake_stores["publication_store"] = PublicationStore()
        app.dependency_overrides[get_publication_gate] = lambda: PublicationGate(
            active_tenant_ids=frozenset({station.tenant_id})
        )
        response = client.get(f"/api/v1/stations/{station.id}/forecasts")
        assert response.status_code == 503
        assert "987654" not in response.text
