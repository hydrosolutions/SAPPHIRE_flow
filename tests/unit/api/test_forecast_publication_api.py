from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from sapphire_flow.api import app
from sapphire_flow.api.human_auth import require_human_principal
from sapphire_flow.api.publication_gate import PublicationGate, get_publication_gate
from sapphire_flow.api.routes.forecast_lab import (
    get_bafu_forecast_archive_path,
    get_forecast_combination_strategy,
)
from sapphire_flow.api.security import Principal, require_principal
from sapphire_flow.config.deployment import DeploymentConfig
from sapphire_flow.store.forecast_publication_store import CandidateAssessment
from sapphire_flow.types.datetime import UtcDatetime, ensure_utc
from sapphire_flow.types.enums import (
    AccessTokenRole,
    EnsembleRepresentation,
    ForecastStatus,
    NwpCycleSource,
)
from sapphire_flow.types.forecast import OperationalForecast
from sapphire_flow.types.forecast_publication import (
    PreservationAtPublish,
    PublicationAction,
    PublicationDecision,
    PublicationEvent,
    PublicationEventType,
    PublicationKey,
    PublicationSelection,
    WithdrawalState,
)
from sapphire_flow.types.human_auth import HumanPermission, HumanPrincipal, StationGrant
from sapphire_flow.types.ids import (
    AccessTokenId,
    ForecastId,
    ModelId,
    PublicationDecisionId,
    StationId,
    TenantId,
    UserId,
)
from tests.conftest import make_forecast_ensemble, make_station_config

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

    from tests.fakes.fake_stores import FakeForecastStore

ISSUED = ensure_utc(datetime(2026, 9, 28, 6, tzinfo=UTC))


def _forecast(station_id: StationId, model_id: str) -> OperationalForecast:
    ensemble = make_forecast_ensemble(
        station_id=station_id, rng=random.Random(42), n_members=3, n_steps=5
    )
    return OperationalForecast(
        id=ForecastId(uuid4()),
        station_id=station_id,
        model_id=ModelId(model_id),
        model_artifact_id=None,
        issued_at=ISSUED,
        nwp_cycle_reference_time=ISSUED,
        nwp_cycle_source=NwpCycleSource.PRIMARY,
        representation=EnsembleRepresentation.MEMBERS,
        status=ForecastStatus.RAW,
        version=1,
        warm_up_source=None,
        warm_up_state_age_hours=None,
        observation_staleness_hours=None,
        ensemble=ensemble,
        created_at=ISSUED,
        updated_at=ISSUED,
    )


class FakePublicationStore:
    def __init__(self, forecasts: FakeForecastStore) -> None:
        self.forecasts = forecasts
        self.decisions: dict[ForecastId, list[PublicationDecision]] = {}
        self.selections: dict[PublicationKey, PublicationSelection] = {}
        self.events: list[PublicationEvent] = []

    def lock_read_snapshot(self) -> None:
        pass

    def add_publish(
        self,
        forecast: OperationalForecast,
        tenant_id: TenantId,
        *,
        replace_selected: bool = False,
    ) -> PublicationDecision:
        key = PublicationKey(
            tenant_id=tenant_id,
            station_id=forecast.station_id,
            parameter=forecast.ensemble.parameter,
            issued_at=forecast.issued_at,
        )
        prior = self.selections.get(key)
        version = prior.version + 1 if prior else 1
        decision = PublicationDecision(
            id=PublicationDecisionId(uuid4()),
            key=key,
            forecast_id=forecast.id,
            actor_user_id=UserId(uuid4()),
            action=PublicationAction.PUBLISH,
            selection_version=version,
            forecast_version=forecast.version,
            preservation_at_publish=PreservationAtPublish.BACKUP_PENDING,
            replaced_forecast_id=(
                prior.selected_forecast_id if replace_selected and prior else None
            ),
            replaced_decision_id=None,
            reason_code=None,
            reason_text=None,
            created_at=ISSUED,
        )
        self.decisions.setdefault(forecast.id, []).append(decision)
        self.selections[key] = PublicationSelection(
            key=key,
            selected_forecast_id=forecast.id,
            version=version,
            linked_warning_publication_id=None,
        )
        self.events.append(
            PublicationEvent(
                sequence=len(self.events) + 1,
                event_type=(
                    PublicationEventType.REPLACED
                    if replace_selected
                    else PublicationEventType.PUBLISHED
                ),
                decision=decision,
                withdrawal_state=WithdrawalState.NOT_WITHDRAWN,
            )
        )
        return decision

    def add_withdraw(self, forecast: OperationalForecast) -> None:
        prior = self.decisions[forecast.id][-1]
        decision = replace(
            prior,
            id=PublicationDecisionId(uuid4()),
            action=PublicationAction.WITHDRAW,
            preservation_at_publish=None,
            reason_text="bad data",
            created_at=ensure_utc(ISSUED + timedelta(hours=1)),
        )
        self.decisions[forecast.id].append(decision)
        selection = self.selections[prior.key]
        if selection.selected_forecast_id == forecast.id:
            self.selections[prior.key] = replace(
                selection,
                selected_forecast_id=None,
                version=selection.version + 1,
            )
        self.events.append(
            PublicationEvent(
                sequence=len(self.events) + 1,
                event_type=PublicationEventType.WITHDRAWN,
                decision=decision,
                withdrawal_state=WithdrawalState.WITHDRAWN,
            )
        )

    def fetch_decisions(self, forecast_id: ForecastId) -> list[PublicationDecision]:
        return self.decisions.get(forecast_id, [])

    def fetch_selection(self, key: PublicationKey) -> PublicationSelection | None:
        return self.selections.get(key)

    def fetch_selected_ids(
        self,
        station_id: StationId,
        start: UtcDatetime,
        end: UtcDatetime,
        *,
        model_id: str | None,
        parameter: str | None,
        degraded_only: bool,
        limit: int,
        offset: int,
    ) -> tuple[list[ForecastId], int]:
        rows = [
            self.forecasts.fetch_forecast(s.selected_forecast_id)
            for s in self.selections.values()
            if s.key.station_id == station_id
            and start <= s.key.issued_at < end
            and s.selected_forecast_id is not None
            and (parameter is None or parameter == s.key.parameter)
        ]
        forecasts = [
            f
            for f in rows
            if f is not None
            and (model_id is None or str(f.model_id) == model_id)
            and (not degraded_only or f.input_quality is not None)
        ]
        return [f.id for f in forecasts[offset : offset + limit]], len(forecasts)

    def fetch_latest_selected_id(
        self, station_id: StationId, parameter: str
    ) -> ForecastId | None:
        selected = [
            s
            for s in self.selections.values()
            if s.key.station_id == station_id
            and s.key.parameter == parameter
            and s.selected_forecast_id is not None
        ]
        return (
            max(selected, key=lambda s: s.key.issued_at).selected_forecast_id
            if selected
            else None
        )

    def fetch_events(
        self,
        *,
        after_sequence: int,
        limit: int,
        tenant_ids: frozenset[TenantId],
        station_ids: frozenset[StationId] | None = None,
    ) -> list[PublicationEvent]:
        return [
            replace(
                e,
                withdrawal_state=(
                    WithdrawalState.WITHDRAWN
                    if self.decisions[e.decision.forecast_id][-1].action
                    is PublicationAction.WITHDRAW
                    else WithdrawalState.NOT_WITHDRAWN
                ),
            )
            for e in self.events
            if e.sequence > after_sequence
            and e.decision.key.tenant_id in tenant_ids
            and (station_ids is None or e.decision.key.station_id in station_ids)
        ][:limit]

    def assess_candidate(
        self, forecast_id: ForecastId, now: UtcDatetime
    ) -> CandidateAssessment:
        return CandidateAssessment(
            capture_status="complete",
            preservation_status="backup_pending",
            attestation_id=None,
            remaining_reasons=(),
            preservation_at_publish=PreservationAtPublish.BACKUP_PENDING,
        )


@pytest.fixture
def publication_data(fake_stores: dict[str, Any]) -> tuple[Any, FakePublicationStore]:
    station = make_station_config(rng=random.Random(7))
    fake_stores["station_store"].store_station(station)
    pub = FakePublicationStore(fake_stores["forecast_store"])
    fake_stores["publication_store"] = pub
    app.dependency_overrides[get_publication_gate] = lambda: PublicationGate(
        active_tenant_ids=frozenset({station.tenant_id})
    )
    return station, pub


def _service_principal(role: AccessTokenRole, sid: StationId) -> Principal:
    return Principal(
        token_id=AccessTokenId(uuid4()),
        role=role,
        tenant_id=None,
        station_ids=frozenset({sid}),
    )


class TestPublishedReads:
    def test_admin_uses_forecast_station_tenant_for_gate(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        active_station, _ = publication_data
        other_station = make_station_config(rng=random.Random(8))
        other_station = replace(other_station, tenant_id=TenantId(uuid4()))
        fake_stores["station_store"].store_station(other_station)
        unpublished_active = _forecast(active_station.id, "model_a")
        raw_other = _forecast(other_station.id, "model_b")
        fake_stores["forecast_store"].store_forecast(unpublished_active)
        fake_stores["forecast_store"].store_forecast(raw_other)
        app.dependency_overrides[require_principal] = lambda: _service_principal(
            AccessTokenRole.ADMIN, active_station.id
        )

        assert (
            client.get(f"/api/v1/forecasts/{unpublished_active.id}").status_code == 404
        )
        assert client.get(f"/api/v1/forecasts/{raw_other.id}").status_code == 200

    def test_filtered_total_and_newer_issue_latest_are_publication_backed(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        station, pub = publication_data
        first = _forecast(station.id, "model_a")
        newer = replace(
            _forecast(station.id, "model_b"),
            issued_at=ensure_utc(ISSUED + timedelta(hours=6)),
        )
        raw = replace(
            _forecast(station.id, "model_c"),
            issued_at=ensure_utc(ISSUED + timedelta(hours=12)),
        )
        for forecast in (first, newer, raw):
            fake_stores["forecast_store"].store_forecast(forecast)
        pub.add_publish(first, station.tenant_id)
        pub.add_publish(newer, station.tenant_id)

        base = f"/api/v1/stations/{station.id}/forecasts"
        window = {
            "start": "2026-09-28T00:00:00+00:00",
            "end": "2026-09-29T00:00:00+00:00",
        }
        filtered = client.get(base, params={**window, "model_id": "model_a"})
        page = client.get(base, params={**window, "limit": 1, "offset": 1})
        latest = client.get(
            f"/api/v1/stations/{station.id}/forecasts/latest-published",
            params={"parameter": first.ensemble.parameter},
        )

        assert filtered.json()["total"] == 1
        assert [item["id"] for item in filtered.json()["items"]] == [str(first.id)]
        assert page.json()["total"] == 2
        assert len(page.json()["items"]) == 1
        assert latest.json()["id"] == str(newer.id)
        assert client.get(f"/api/v1/forecasts/{raw.id}").status_code == 404

    def test_reselection_keeps_history_and_historical_withdrawal_keeps_current(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        station, pub = publication_data
        first = _forecast(station.id, "model_a")
        second = _forecast(station.id, "model_b")
        for forecast in (first, second):
            fake_stores["forecast_store"].store_forecast(forecast)
        pub.add_publish(first, station.tenant_id)
        pub.add_publish(second, station.tenant_id, replace_selected=True)
        pub.add_publish(first, station.tenant_id, replace_selected=True)
        pub.add_withdraw(second)

        history = client.get(f"/api/v1/stations/{station.id}/forecast-publications")
        current = client.get(
            f"/api/v1/stations/{station.id}/forecasts/latest-published",
            params={"parameter": first.ensemble.parameter},
        )
        assert history.status_code == 200
        assert [item["event_type"] for item in history.json()["items"]] == [
            "published",
            "replaced",
            "replaced",
            "withdrawn",
        ]
        assert history.json()["items"][1]["forecast"] is None
        assert current.json()["id"] == str(first.id)
        assert client.get(f"/api/v1/forecasts/{second.id}").status_code == 410

    def test_selected_superseded_id_is_served_while_unpublished_id_is_hidden(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        station, pub = publication_data
        selected = replace(
            _forecast(station.id, "model_a"), status=ForecastStatus.SUPERSEDED
        )
        raw = _forecast(station.id, "model_b")
        fake_stores["forecast_store"].store_forecast(selected)
        fake_stores["forecast_store"].store_forecast(raw)
        pub.add_publish(selected, station.tenant_id)

        visible = client.get(f"/api/v1/forecasts/{selected.id}")
        hidden = client.get(f"/api/v1/forecasts/{raw.id}")
        listing = client.get(
            f"/api/v1/stations/{station.id}/forecasts",
            params={
                "start": "2026-09-28T00:00:00+00:00",
                "end": "2026-09-29T00:00:00+00:00",
            },
        )

        assert visible.status_code == 200
        assert visible.headers["cache-control"] == "no-store"
        assert visible.json()["status"] == "superseded"
        assert visible.json()["publication_state"] == "selected"
        assert hidden.status_code == 404
        assert hidden.headers["cache-control"] == "no-store"
        assert listing.json()["total"] == 1
        assert [item["id"] for item in listing.json()["items"]] == [str(selected.id)]

    def test_replaced_values_remain_and_withdrawal_returns_metadata_only(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        station, pub = publication_data
        old = _forecast(station.id, "model_a")
        new = _forecast(station.id, "model_b")
        for f in (old, new):
            fake_stores["forecast_store"].store_forecast(f)
        pub.add_publish(old, station.tenant_id)
        pub.add_publish(new, station.tenant_id, replace_selected=True)
        assert (
            client.get(f"/api/v1/forecasts/{old.id}").json()["publication_state"]
            == "replaced"
        )
        assert client.get(f"/api/v1/forecasts/{old.id}").json()["ensemble"]["series"]

        pub.add_withdraw(old)
        tombstone = client.get(f"/api/v1/forecasts/{old.id}")
        current = client.get(
            f"/api/v1/stations/{station.id}/forecasts/latest-published",
            params={"parameter": old.ensemble.parameter},
        )
        assert tombstone.status_code == 410
        assert tombstone.headers["cache-control"] == "no-store"
        assert tombstone.json()["publication_state"] == "withdrawn"
        assert "ensemble" not in tombstone.json()
        assert current.json()["id"] == str(new.id)

    def test_history_tombstones_old_decisions_and_feed_cursors_advance(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        station, pub = publication_data
        old = _forecast(station.id, "model_a")
        fake_stores["forecast_store"].store_forecast(old)
        pub.add_publish(old, station.tenant_id)
        pub.add_withdraw(old)
        history = client.get(f"/api/v1/stations/{station.id}/forecast-publications")
        first = client.get("/api/v1/forecast-publications", params={"limit": 1})
        second = client.get(
            "/api/v1/forecast-publications",
            params={"limit": 1, "cursor": first.json()["next_cursor"]},
        )
        assert history.status_code == 200
        assert all(item["forecast"] is None for item in history.json()["items"])
        assert [
            item["event_type"]
            for item in (first.json()["items"][0], second.json()["items"][0])
        ] == ["published", "withdrawn"]

    @pytest.mark.parametrize(
        "role",
        [
            AccessTokenRole.CONSUMER,
            AccessTokenRole.REVIEWER,
            AccessTokenRole.ADMIN,
        ],
    )
    def test_same_scope_consumer_and_reviewer_get_same_published_values(
        self,
        role: AccessTokenRole,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        station, pub = publication_data
        fc = _forecast(station.id, "model_a")
        fake_stores["forecast_store"].store_forecast(fc)
        pub.add_publish(fc, station.tenant_id)
        app.dependency_overrides[require_principal] = lambda: _service_principal(
            role, station.id
        )
        response = client.get(f"/api/v1/forecasts/{fc.id}")
        assert response.status_code == 200
        assert response.json()["publication_state"] == "selected"

    @pytest.mark.parametrize(
        "role",
        [
            AccessTokenRole.CONSUMER,
            AccessTokenRole.REVIEWER,
            AccessTokenRole.ADMIN,
        ],
    )
    def test_forecast_lab_denies_activated_station_before_raw_assembly(
        self,
        role: AccessTokenRole,
        client: TestClient,
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        from sapphire_flow.types.enums import ModelCombinationStrategy

        station, _ = publication_data
        app.dependency_overrides[require_principal] = lambda: _service_principal(
            role, station.id
        )
        app.dependency_overrides[get_bafu_forecast_archive_path] = lambda: None
        app.dependency_overrides[get_forecast_combination_strategy] = lambda: (
            ModelCombinationStrategy.PRIMARY
        )
        response = client.get(
            "/api/v1/forecast-lab/snapshot", params={"station_code": station.code}
        )
        assert response.status_code == 403
        assert response.headers["cache-control"] == "no-store"


class TestHumanReview:
    def test_service_token_cannot_reach_candidate_route(
        self, client: TestClient, publication_data: tuple[Any, FakePublicationStore]
    ) -> None:
        station, _ = publication_data
        response = client.get(f"/api/v1/review/forecasts/{uuid4()}")
        assert response.status_code in (401, 503)

    def test_station_grant_is_required_before_candidate_detail(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        station, _ = publication_data
        fc = _forecast(station.id, "model_a")
        fake_stores["forecast_store"].store_forecast(fc)
        app.dependency_overrides[require_human_principal] = lambda: HumanPrincipal(
            user_id=UserId(uuid4()), tenant_id=station.tenant_id, grants=frozenset()
        )
        assert client.get(f"/api/v1/review/forecasts/{fc.id}").status_code == 404

    def test_review_grant_sees_candidate_but_writes_remain_disabled_without_activation(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        station, _ = publication_data
        fc = _forecast(station.id, "model_a")
        fake_stores["forecast_store"].store_forecast(fc)
        app.dependency_overrides[require_human_principal] = lambda: HumanPrincipal(
            user_id=UserId(uuid4()),
            tenant_id=station.tenant_id,
            grants=frozenset(
                {StationGrant(station_id=station.id, permission=HumanPermission.REVIEW)}
            ),
        )
        candidate = client.get(f"/api/v1/review/forecasts/{fc.id}")
        publish = client.post(
            f"/api/v1/review/forecasts/{fc.id}/publish",
            json={"expected_forecast_version": 1, "idempotency_key": "one"},
        )
        assert candidate.status_code == 200
        assert candidate.json()["publication_state"] == "unpublished"
        assert publish.status_code == 404

    def test_publish_grant_still_cannot_write_when_operational_gate_is_off(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        station, _ = publication_data
        fc = _forecast(station.id, "model_a")
        fake_stores["forecast_store"].store_forecast(fc)
        app.dependency_overrides[require_human_principal] = lambda: HumanPrincipal(
            user_id=UserId(uuid4()),
            tenant_id=station.tenant_id,
            grants=frozenset(
                {
                    StationGrant(
                        station_id=station.id, permission=HumanPermission.REVIEW
                    ),
                    StationGrant(
                        station_id=station.id, permission=HumanPermission.PUBLISH
                    ),
                }
            ),
        )
        app.dependency_overrides.pop(get_publication_gate)
        publish = client.post(
            f"/api/v1/review/forecasts/{fc.id}/publish",
            json={"expected_forecast_version": 1, "idempotency_key": "one"},
        )
        assert publish.status_code == 503


class TestAdministratorRoutes:
    def _admin(self, station: Any) -> HumanPrincipal:
        return HumanPrincipal(
            user_id=UserId(uuid4()),
            tenant_id=station.tenant_id,
            grants=frozenset(),
            is_administrator=True,
        )

    @staticmethod
    def _spy(pub: FakePublicationStore) -> list[str]:
        calls: list[str] = []

        def record(name: str) -> Any:
            def call(*args: object, **kwargs: object) -> None:
                calls.append(name)
                from sapphire_flow.store.forecast_publication_store import (
                    PublicationNotFoundError,
                )

                raise PublicationNotFoundError("spy")

            return call

        pub.publish = record("publish")  # type: ignore[attr-defined]
        pub.withdraw = record("withdraw")  # type: ignore[attr-defined]
        return calls

    def test_a_grantless_administrator_cannot_publish_or_read_review_detail(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        station, pub = publication_data
        calls = self._spy(pub)
        fc = _forecast(station.id, "model_a")
        fake_stores["forecast_store"].store_forecast(fc)
        app.dependency_overrides[require_human_principal] = lambda: self._admin(station)
        detail = client.get(f"/api/v1/review/forecasts/{fc.id}")
        publish = client.post(
            f"/api/v1/review/forecasts/{fc.id}/publish",
            json={"expected_forecast_version": 1, "idempotency_key": "one"},
        )
        assert (detail.status_code, publish.status_code) == (404, 404)
        assert calls == []

    def test_withdraw_reaches_the_store_only_for_a_grant_or_an_administrator(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        station, pub = publication_data
        calls = self._spy(pub)
        fc = _forecast(station.id, "model_a")
        fake_stores["forecast_store"].store_forecast(fc)
        body = {
            "expected_selection_version": 1,
            "reason_code": "other",
            "reason_text": "x",
            "idempotency_key": "w",
        }
        url = f"/api/v1/review/forecasts/{fc.id}/withdraw"
        app.dependency_overrides[require_human_principal] = lambda: HumanPrincipal(
            user_id=UserId(uuid4()),
            tenant_id=station.tenant_id,
            grants=frozenset(
                {StationGrant(station_id=station.id, permission=HumanPermission.REVIEW)}
            ),
        )
        assert client.post(url, json=body).status_code == 404
        assert calls == []
        app.dependency_overrides[require_human_principal] = lambda: self._admin(station)
        client.post(url, json=body)
        assert calls == ["withdraw"]

    def test_the_list_is_tenant_filtered_with_both_tenants_active(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        station, pub = publication_data
        other = TenantId(uuid4())
        app.dependency_overrides[get_publication_gate] = lambda: PublicationGate(
            active_tenant_ids=frozenset({station.tenant_id, other})
        )
        mine = _forecast(station.id, "model_a")
        theirs = _forecast(station.id, "model_b")
        pub.add_publish(mine, station.tenant_id)
        pub.add_publish(theirs, other)
        app.dependency_overrides[require_human_principal] = lambda: self._admin(station)
        items = client.get("/api/v1/admin/publications").json()["items"]
        assert [i["decision"]["forecast_id"] for i in items] == [str(mine.id)]

    def test_the_list_carries_the_current_selection_version(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        station, pub = publication_data
        first = _forecast(station.id, "model_a")
        second = _forecast(station.id, "model_b")
        pub.add_publish(first, station.tenant_id)
        pub.add_publish(second, station.tenant_id, replace_selected=True)
        app.dependency_overrides[require_human_principal] = lambda: self._admin(station)
        items = client.get("/api/v1/admin/publications").json()["items"]
        assert [i["decision"]["selection_version"] for i in items] == [1, 2]
        assert [i["current_selection_version"] for i in items] == [2, 2]


class TestActivationConfig:
    def test_nonempty_activation_is_rejected_before_plan_342(self) -> None:
        with pytest.raises(ValidationError, match="requires Plan 342"):
            DeploymentConfig.model_validate(
                {
                    "max_retention_days": 3000,
                    "publication_active_tenant_ids": [str(uuid4())],
                }
            )


@pytest.mark.parametrize(
    "method,path", [("get", ""), ("post", "/publish"), ("post", "/withdraw")]
)
def test_human_test_store_refuses_before_lookup(
    client: TestClient,
    fake_stores: dict[str, Any],
    publication_data: tuple[Any, FakePublicationStore],
    method: str,
    path: str,
) -> None:
    from sapphire_flow.types.enums import ForecastDataUse, QcStatus
    from sapphire_flow.types.forecast_lineage import ForecastInputLineage
    from tests.fakes.fake_stores import FakeForecastStore

    station, _ = publication_data
    forecast = replace(
        _forecast(station.id, "test-model"),
        data_use=ForecastDataUse.EXPIRED_RATING_TEST,
        qc_status=QcStatus.QC_PASSED,
        input_lineage=ForecastInputLineage(
            provisional_discharge_fingerprints=("a" * 64,),
            transformation_versions=("v1",),
        ),
    )
    test_store = FakeForecastStore(data_use=ForecastDataUse.EXPIRED_RATING_TEST)
    test_store.store_forecast(forecast)
    fake_stores["forecast_store"] = test_store
    app.dependency_overrides[require_human_principal] = lambda: HumanPrincipal(
        user_id=UserId(uuid4()),
        tenant_id=station.tenant_id,
        grants=frozenset(
            {
                StationGrant(station_id=station.id, permission=p)
                for p in (HumanPermission.REVIEW, HumanPermission.PUBLISH)
            }
        ),
    )
    url = f"/api/v1/review/forecasts/{forecast.id}{path}"
    if method == "get":
        response = client.get(url)
    else:
        body = (
            {
                "expected_forecast_version": 1,
                "expected_selection_version": 1,
                "idempotency_key": "test",
            }
            if path == "/publish"
            else {
                "expected_selection_version": 1,
                "reason_code": "data_error",
                "reason_text": "test",
                "idempotency_key": "test",
            }
        )
        response = client.post(url, json=body)
    assert response.status_code == 503
    assert response.json() == {
        "error": "Ordinary forecast reads are unavailable",
        "detail": None,
    }


@pytest.mark.parametrize("offset", [0, 1, 2])
@pytest.mark.parametrize("purpose", ["standard", "expired_rating_test"])
@pytest.mark.parametrize("authorization", ["authorized", "no_grant"])
def test_review_list_refuses_wrong_purpose_before_pagination(
    client: TestClient,
    fake_stores: dict[str, Any],
    publication_data: tuple[Any, FakePublicationStore],
    offset: int,
    purpose: str,
    authorization: str,
) -> None:
    from sapphire_flow.types.enums import ForecastDataUse, QcStatus
    from sapphire_flow.types.forecast_lineage import ForecastInputLineage
    from tests.fakes.fake_stores import FakeForecastStore

    class ObservedForecastStore(FakeForecastStore):
        summary_reads = 0
        detail_reads = 0

        def fetch_forecast_summaries(self, *args: Any, **kwargs: Any) -> Any:
            self.summary_reads += 1
            return super().fetch_forecast_summaries(*args, **kwargs)

        def fetch_forecast(self, *args: Any, **kwargs: Any) -> Any:
            self.detail_reads += 1
            return super().fetch_forecast(*args, **kwargs)

    station, _ = publication_data
    data_use = ForecastDataUse(purpose)
    store = ObservedForecastStore(data_use=data_use)
    lineage = (
        ForecastInputLineage(
            provisional_discharge_fingerprints=("a" * 64,),
            transformation_versions=("v1",),
        )
        if data_use is ForecastDataUse.EXPIRED_RATING_TEST
        else None
    )
    for model in ("first", "second"):
        store.store_forecast(
            replace(
                _forecast(station.id, model),
                data_use=data_use,
                input_lineage=lineage,
                qc_status=QcStatus.QC_PASSED,
            )
        )
    fake_stores["forecast_store"] = store
    app.dependency_overrides[require_human_principal] = lambda: HumanPrincipal(
        user_id=UserId(uuid4()),
        tenant_id=station.tenant_id,
        grants=frozenset()
        if authorization == "no_grant"
        else frozenset(
            {StationGrant(station_id=station.id, permission=HumanPermission.REVIEW)}
        ),
    )
    response = client.get(
        "/api/v1/review/forecasts",
        params={
            "station_id": str(station.id),
            "start": "2026-09-28T00:00:00+00:00",
            "end": "2026-09-29T00:00:00+00:00",
            "limit": 1,
            "offset": offset,
        },
    )
    if authorization == "no_grant":
        assert response.status_code == 404
        assert (store.summary_reads, store.detail_reads) == (0, 0)
        assert "items" not in response.json()
        assert "total" not in response.json()
    elif data_use is ForecastDataUse.EXPIRED_RATING_TEST:
        assert response.status_code == 503
        assert response.json() == {
            "error": "Forecast review unavailable",
            "detail": None,
        }
        assert (store.summary_reads, store.detail_reads) == (0, 0)
    else:
        assert response.status_code == 200
        assert response.json()["total"] == 2
        assert len(response.json()["items"]) == (1 if offset < 2 else 0)
        assert store.summary_reads == 1
        assert store.detail_reads == (1 if offset < 2 else 0)


@pytest.mark.parametrize("authorization", ["authorized", "no_grant", "foreign_tenant"])
def test_review_list_unknown_purpose_fails_closed_after_authorization(
    client: TestClient,
    fake_stores: dict[str, Any],
    publication_data: tuple[Any, FakePublicationStore],
    authorization: str,
) -> None:
    station, _ = publication_data
    # No purpose or read methods: even attempting a read fails this test.
    fake_stores["forecast_store"] = object()
    app.dependency_overrides[require_human_principal] = lambda: HumanPrincipal(
        user_id=UserId(uuid4()),
        tenant_id=TenantId(uuid4())
        if authorization == "foreign_tenant"
        else station.tenant_id,
        grants=frozenset()
        if authorization == "no_grant"
        else frozenset(
            {StationGrant(station_id=station.id, permission=HumanPermission.REVIEW)}
        ),
    )
    response = client.get(
        "/api/v1/review/forecasts",
        params={
            "station_id": str(station.id),
            "start": "2026-09-28T00:00:00+00:00",
            "end": "2026-09-29T00:00:00+00:00",
        },
    )
    assert response.status_code == (503 if authorization == "authorized" else 404)
    assert "total" not in response.json()
    assert "items" not in response.json()


class _PublicationReadProbe:
    def __init__(self, purpose: object = "missing") -> None:
        if purpose != "missing":
            self.data_use = purpose
        self.calls: list[str] = []
        self.rows: list[Any] = []
        self.details: dict[ForecastId, Any] = {}

    def fetch_forecast_summaries(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append("summaries")
        return self.rows, len(self.rows)

    def fetch_forecast(self, forecast_id: ForecastId) -> Any:
        self.calls.append("detail")
        return self.details.get(forecast_id)


def _authorize_publication_human(station: Any) -> None:
    app.dependency_overrides[require_human_principal] = lambda: HumanPrincipal(
        user_id=UserId(uuid4()),
        tenant_id=station.tenant_id,
        grants=frozenset(
            StationGrant(station_id=station.id, permission=p)
            for p in (HumanPermission.REVIEW, HumanPermission.PUBLISH)
        ),
    )


def _publication_request(client: Any, path: str, forecast_id: ForecastId) -> Any:
    url = f"/api/v1/review/forecasts/{forecast_id}{path}"
    if not path:
        return client.get(url)
    body = (
        {"expected_forecast_version": 1, "idempotency_key": "isolation"}
        if path == "/publish"
        else {
            "expected_selection_version": 1,
            "reason_code": "data_error",
            "reason_text": "test",
            "idempotency_key": "isolation",
        }
    )
    return client.post(url, json=body)


def _review_page(client: Any, station: Any) -> Any:
    return client.get(
        "/api/v1/review/forecasts",
        params={
            "station_id": str(station.id),
            "start": "2026-09-28T00:00:00+00:00",
            "end": "2026-09-29T00:00:00+00:00",
        },
    )


def _wrong_class(forecast: OperationalForecast, kind: str) -> Any:
    from types import SimpleNamespace

    from sapphire_flow.types.enums import ForecastDataUse

    class ReturnedForecast(SimpleNamespace):
        def __getattr__(self, name: str) -> Any:
            return getattr(forecast, name)

    return ReturnedForecast(
        data_use=ForecastDataUse.EXPIRED_RATING_TEST if kind == "test" else None
    )


class TestPublicationConsumerIsolation:
    @pytest.mark.parametrize("path", ["", "/publish", "/withdraw"])
    @pytest.mark.parametrize("purpose", ["test", "missing", "none", "raw"])
    def test_by_id_purpose_refuses_before_missing_lookup(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
        path: str,
        purpose: str,
    ) -> None:
        from sapphire_flow.types.enums import ForecastDataUse

        station, _ = publication_data
        _authorize_publication_human(station)
        store = _PublicationReadProbe(
            {
                "test": ForecastDataUse.EXPIRED_RATING_TEST,
                "missing": "missing",
                "none": None,
                "raw": "standard",
            }[purpose]
        )
        fake_stores["forecast_store"] = store
        fake_stores["publication_store"] = object()
        response = _publication_request(client, path, ForecastId(uuid4()))
        assert response.status_code == 503
        assert response.json() == {
            "error": "Ordinary forecast reads are unavailable",
            "detail": None,
        }
        assert store.calls == []

    @pytest.mark.parametrize("path", ["", "/publish", "/withdraw"])
    def test_authentication_precedes_purpose(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        path: str,
    ) -> None:
        from fastapi import HTTPException

        def deny_human() -> HumanPrincipal:
            raise HTTPException(401, "Human authentication required")

        app.dependency_overrides[require_human_principal] = deny_human
        store = _PublicationReadProbe()
        fake_stores["forecast_store"] = store
        response = _publication_request(client, path, ForecastId(uuid4()))
        assert response.status_code == 401
        assert store.calls == []

    @pytest.mark.parametrize("stage", ["summary", "detail"])
    @pytest.mark.parametrize("bad_index", [0, 1])
    @pytest.mark.parametrize("kind", ["test", "unknown"])
    def test_review_validates_entire_page_before_downstream_reads(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
        stage: str,
        bad_index: int,
        kind: str,
    ) -> None:
        from types import SimpleNamespace

        from sapphire_flow.types.enums import ForecastDataUse

        station, _ = publication_data
        _authorize_publication_human(station)
        store = _PublicationReadProbe(ForecastDataUse.STANDARD)
        forecasts = [_forecast(station.id, "a"), _forecast(station.id, "b")]
        store.rows = [SimpleNamespace(id=f.id, data_use=f.data_use) for f in forecasts]
        store.details = {f.id: f for f in forecasts}
        bad = _wrong_class(forecasts[bad_index], kind)
        if stage == "summary":
            store.rows[bad_index] = bad
        else:
            store.details[bad.id] = bad
        fake_stores["forecast_store"] = store
        # No publication methods: even an early healthy row must not be assessed.
        fake_stores["publication_store"] = object()
        response = _review_page(client, station)
        assert response.status_code == 503
        assert response.json() == {
            "error": "Ordinary forecast reads are unavailable",
            "detail": None,
        }
        assert store.calls == (
            ["summaries"] if stage == "summary" else ["summaries", "detail", "detail"]
        )

    @pytest.mark.parametrize(
        "route", ["forecasts/latest-published", "forecast-publications"]
    )
    @pytest.mark.parametrize("purpose", ["test", "missing", "none", "raw"])
    @pytest.mark.parametrize(
        "authorization", ["authorized", "out_of_scope", "inactive"]
    )
    def test_station_reads_gate_purpose_before_publication_queries(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
        route: str,
        purpose: str,
        authorization: str,
    ) -> None:
        from sapphire_flow.types.enums import ForecastDataUse

        station, _ = publication_data
        store = _PublicationReadProbe(
            {
                "test": ForecastDataUse.EXPIRED_RATING_TEST,
                "missing": "missing",
                "none": None,
                "raw": "standard",
            }[purpose]
        )
        fake_stores["forecast_store"] = store
        fake_stores["publication_store"] = object()
        if authorization == "out_of_scope":
            app.dependency_overrides[require_principal] = lambda: _service_principal(
                AccessTokenRole.CONSUMER, StationId(uuid4())
            )
        elif authorization == "inactive":
            app.dependency_overrides[get_publication_gate] = lambda: PublicationGate()
        response = client.get(
            f"/api/v1/stations/{station.id}/{route}", params={"parameter": "discharge"}
        )
        assert response.status_code == (
            503 if authorization in {"authorized", "inactive"} else 404
        )
        if authorization == "authorized":
            assert response.json()["error"] == "Ordinary forecast reads are unavailable"
        elif authorization == "inactive":
            assert response.json()["error"] != "Ordinary forecast reads are unavailable"
        assert store.calls == []

    @pytest.mark.parametrize("kind", ["test", "unknown"])
    @pytest.mark.parametrize(
        "route", ["forecasts/latest-published", "forecast-publications"]
    )
    @pytest.mark.parametrize("bad_index", [0, 1])
    def test_published_result_validation_precedes_all_metadata(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
        monkeypatch: pytest.MonkeyPatch,
        kind: str,
        route: str,
        bad_index: int,
    ) -> None:
        from sapphire_flow.types.enums import ForecastDataUse

        station, pub = publication_data
        store = _PublicationReadProbe(ForecastDataUse.STANDARD)
        forecasts = [_forecast(station.id, "a"), _forecast(station.id, "b")]
        for f in forecasts:
            pub.add_publish(f, station.tenant_id, replace_selected=True)
            store.details[f.id] = f
        bad = _wrong_class(forecasts[bad_index], kind)
        store.details[bad.id] = bad
        fake_stores["forecast_store"] = store
        from sapphire_flow.api.publication_views import publication_metadata

        metadata_calls: list[str] = []

        def metadata(*args: Any, **kwargs: Any) -> Any:
            metadata_calls.append("metadata")
            return publication_metadata(*args, **kwargs)

        monkeypatch.setattr(
            "sapphire_flow.api.routes.forecast_publication.publication_metadata",
            metadata,
        )
        if route == "forecasts/latest-published":
            monkeypatch.setattr(pub, "fetch_latest_selected_id", lambda *args: bad.id)
        response = client.get(
            f"/api/v1/stations/{station.id}/{route}", params={"parameter": "discharge"}
        )
        assert response.status_code == (
            404 if route == "forecasts/latest-published" else 503
        )
        assert metadata_calls == []
        assert store.calls == (
            ["detail"]
            if route == "forecasts/latest-published"
            else ["detail", "detail"]
        )

    def test_review_missing_detail_retains_total_compatibility(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        from types import SimpleNamespace

        from sapphire_flow.types.enums import ForecastDataUse

        station, _ = publication_data
        _authorize_publication_human(station)
        store = _PublicationReadProbe(ForecastDataUse.STANDARD)
        store.rows = [
            SimpleNamespace(id=ForecastId(uuid4()), data_use=ForecastDataUse.STANDARD)
        ]
        fake_stores["forecast_store"] = store
        response = _review_page(client, station)
        assert response.status_code == 200
        assert response.json()["total"] == 1
        assert response.json()["items"] == []

    def test_change_feed_does_not_require_forecast_dependency(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        station, pub = publication_data
        forecast = _forecast(station.id, "selected")
        pub.add_publish(forecast, station.tenant_id)
        fake_stores["forecast_store"] = object()
        response = client.get("/api/v1/forecast-publications")
        assert response.status_code == 200
        assert response.json()["items"][0]["forecast_id"] == str(forecast.id)

    @pytest.mark.parametrize("path", ["", "/publish", "/withdraw"])
    @pytest.mark.parametrize("result", ["missing", "foreign", "test", "unknown"])
    def test_standard_by_id_keeps_indistinguishable_not_found(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
        path: str,
        result: str,
    ) -> None:
        from sapphire_flow.types.enums import ForecastDataUse

        station, _ = publication_data
        _authorize_publication_human(station)
        store = _PublicationReadProbe(ForecastDataUse.STANDARD)
        forecast = _forecast(
            station.id if result != "foreign" else StationId(uuid4()), "a"
        )
        if result != "missing":
            store.details[forecast.id] = (
                _wrong_class(forecast, result)
                if result in {"test", "unknown"}
                else forecast
            )
        fake_stores["forecast_store"] = store
        fake_stores["publication_store"] = object()
        response = _publication_request(client, path, forecast.id)
        assert response.status_code == 404
        assert response.json() == {"error": "Forecast not found", "detail": None}
        assert store.calls == ["detail"]

    @pytest.mark.parametrize("purpose", [None, "standard"])
    def test_review_keeps_existing_wrong_purpose_envelope(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
        purpose: object,
    ) -> None:
        station, _ = publication_data
        _authorize_publication_human(station)
        store = _PublicationReadProbe(purpose)
        fake_stores["forecast_store"] = store
        response = _review_page(client, station)
        assert response.status_code == 503
        assert response.json() == {
            "error": "Forecast review unavailable",
            "detail": None,
        }
        assert store.calls == []

    def test_empty_standard_pages_remain_available(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        station, _ = publication_data
        _authorize_publication_human(station)
        review = _review_page(client, station)
        history = client.get(f"/api/v1/stations/{station.id}/forecast-publications")
        latest = client.get(
            f"/api/v1/stations/{station.id}/forecasts/latest-published",
            params={"parameter": "discharge"},
        )
        assert review.status_code == history.status_code == 200
        assert review.json()["total"] == 0
        assert review.json()["items"] == history.json()["items"] == []
        assert latest.status_code == 404

    def test_selected_superseded_history_and_latest_stay_readable(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        station, pub = publication_data
        forecast = replace(
            _forecast(station.id, "selected"), status=ForecastStatus.SUPERSEDED
        )
        fake_stores["forecast_store"].store_forecast(forecast)
        pub.add_publish(forecast, station.tenant_id)
        history = client.get(f"/api/v1/stations/{station.id}/forecast-publications")
        latest = client.get(
            f"/api/v1/stations/{station.id}/forecasts/latest-published",
            params={"parameter": forecast.ensemble.parameter},
        )
        assert latest.status_code == history.status_code == 200
        assert latest.json()["id"] == str(forecast.id)
        assert history.json()["items"][0]["forecast"]["status"] == "superseded"

    def test_withdrawn_history_does_not_read_missing_forecasts(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
    ) -> None:
        from sapphire_flow.types.enums import ForecastDataUse

        station, pub = publication_data
        forecast = _forecast(station.id, "withdrawn")
        pub.add_publish(forecast, station.tenant_id)
        pub.add_withdraw(forecast)
        store = _PublicationReadProbe(ForecastDataUse.STANDARD)
        fake_stores["forecast_store"] = store
        response = client.get(f"/api/v1/stations/{station.id}/forecast-publications")
        assert response.status_code == 200
        assert len(response.json()["items"]) == 2
        assert all(item["forecast"] is None for item in response.json()["items"])
        assert store.calls == []

    @pytest.mark.parametrize("missing_index", [0, 1])
    def test_history_validates_bad_class_even_beside_missing_detail(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
        monkeypatch: pytest.MonkeyPatch,
        missing_index: int,
    ) -> None:
        from sapphire_flow.types.enums import ForecastDataUse

        station, pub = publication_data
        store = _PublicationReadProbe(ForecastDataUse.STANDARD)
        forecasts = [_forecast(station.id, "a"), _forecast(station.id, "b")]
        for forecast in forecasts:
            pub.add_publish(forecast, station.tenant_id, replace_selected=True)
        bad = _wrong_class(forecasts[1 - missing_index], "test")
        store.details[bad.id] = bad
        fake_stores["forecast_store"] = store
        metadata_calls: list[str] = []

        def metadata(*args: Any, **kwargs: Any) -> Any:
            metadata_calls.append("metadata")
            return {}, []

        monkeypatch.setattr(
            "sapphire_flow.api.routes.forecast_publication.publication_metadata",
            metadata,
        )
        response = client.get(f"/api/v1/stations/{station.id}/forecast-publications")
        assert response.status_code == 503
        assert response.json() == {
            "error": "Ordinary forecast reads are unavailable",
            "detail": None,
        }
        assert store.calls == ["detail", "detail"]
        assert metadata_calls == []

    @pytest.mark.parametrize("missing_index", [0, 1])
    @pytest.mark.parametrize("kind", ["test", "unknown"])
    def test_review_validates_bad_class_even_beside_missing_detail(
        self,
        client: TestClient,
        fake_stores: dict[str, Any],
        publication_data: tuple[Any, FakePublicationStore],
        missing_index: int,
        kind: str,
    ) -> None:
        from types import SimpleNamespace

        from sapphire_flow.types.enums import ForecastDataUse

        station, _ = publication_data
        _authorize_publication_human(station)
        store = _PublicationReadProbe(ForecastDataUse.STANDARD)
        forecasts = [_forecast(station.id, "a"), _forecast(station.id, "b")]
        store.rows = [
            SimpleNamespace(id=f.id, data_use=ForecastDataUse.STANDARD)
            for f in forecasts
        ]
        bad = _wrong_class(forecasts[1 - missing_index], kind)
        store.details[bad.id] = bad
        fake_stores["forecast_store"] = store
        # No metadata/assessment methods: the entire batch must be refused first.
        fake_stores["publication_store"] = object()

        response = _review_page(client, station)

        assert response.status_code == 503
        assert response.json() == {
            "error": "Ordinary forecast reads are unavailable",
            "detail": None,
        }
        assert store.calls == ["summaries", "detail", "detail"]
