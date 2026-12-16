from __future__ import annotations

import os
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING

import sqlalchemy as sa
from fastapi.testclient import TestClient

from sapphire_flow.api import app
from sapphire_flow.api.deps import get_connection, get_stores
from sapphire_flow.api.human_auth import require_human_principal
from sapphire_flow.api.publication_gate import PublicationGate, get_publication_gate
from sapphire_flow.api.routes.forecast_publication import publication_clock
from sapphire_flow.api.security import Principal, require_principal
from sapphire_flow.config.deployment import load_config
from sapphire_flow.db.metadata import (
    audit_log,
    forecasts,
    protected_backup_health,
    rejected_forecasts,
)
from sapphire_flow.store.forecast_store import PgForecastStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.types.enums import AccessTokenRole
from sapphire_flow.types.forecast_publication import PublishRequest
from sapphire_flow.types.human_auth import HumanPermission, HumanPrincipal, StationGrant
from sapphire_flow.types.ids import (
    AccessTokenId,
    PublicationDecisionId,
    TenantId,
    UserId,
)
from sapphire_flow.types.tenant import DEFAULT_TENANT_ID
from tests.integration.store.test_forecast_publication_store import (
    _NOW,
    _add_candidate,
    _publish,
    _seed,
)

if TYPE_CHECKING:
    import pytest


class TestPublicationApiPostgres:
    def test_api_store_uses_configured_backup_and_proof_windows(
        self, db_connection: sa.Connection
    ) -> None:
        from uuid import uuid4

        writer, human, forecast_a, station_id = _seed(db_connection)
        forecast_b = _add_candidate(db_connection, station_id)
        config = load_config("config.toml").model_copy(
            update={
                "protected_backup_max_age_hours": 2,
                "publication_proof_window_hours": 1,
            }
        )
        api_store = get_stores(conn=db_connection, config=config)["publication_store"]
        db_connection.execute(
            sa.update(protected_backup_health).values(
                checked_at=_NOW - timedelta(hours=3),
                restored_at=_NOW - timedelta(hours=3),
            )
        )
        stale = api_store.assess_candidate(forecast_b, _NOW)
        assert "stale" in stale.remaining_reasons[0]

        db_connection.execute(
            sa.update(protected_backup_health).values(
                checked_at=_NOW - timedelta(minutes=5),
                restored_at=_NOW - timedelta(hours=1),
            )
        )
        writer.publish(
            PublishRequest(
                forecast_id=forecast_a,
                expected_forecast_version=1,
                expected_selection_version=None,
                idempotency_key="window-first",
            ),
            human,
            decision_id=PublicationDecisionId(uuid4()),
            now=_NOW,
        )
        later = _NOW + timedelta(hours=2)
        db_connection.execute(
            sa.update(protected_backup_health).values(
                checked_at=later - timedelta(minutes=5),
                restored_at=later - timedelta(hours=1),
            )
        )
        overdue = api_store.assess_candidate(forecast_b, later)
        assert "overdue" in overdue.remaining_reasons[0]

    def test_human_replacement_preserves_old_values_then_withdraws_only_old_id(
        self, db_connection: sa.Connection, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from uuid import uuid4

        os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
        pub, human, forecast_a, station_id = _seed(db_connection)
        human = replace(
            human,
            grants=frozenset(
                {
                    StationGrant(
                        station_id=station_id, permission=HumanPermission.REVIEW
                    ),
                    StationGrant(
                        station_id=station_id, permission=HumanPermission.PUBLISH
                    ),
                }
            ),
        )
        forecast_b = _add_candidate(db_connection, station_id)
        rejected_id = uuid4()
        rejected_model_id = db_connection.execute(
            sa.select(forecasts.c.model_id).where(forecasts.c.id == forecast_a)
        ).scalar_one()
        db_connection.execute(
            sa.insert(rejected_forecasts).values(
                id=rejected_id,
                attempt_id=uuid4(),
                station_id=station_id,
                model_id=rejected_model_id,
                issued_at=_NOW,
                parameter="discharge",
                units="m3/s",
                representation="members",
                time_step_seconds=3600,
                values={},
                qc_status="qc_failed",
                qc_flags=[],
            )
        )
        stores = {
            "forecast_store": PgForecastStore(db_connection),
            "station_store": PgStationStore(db_connection),
            "publication_store": pub,
        }
        app.dependency_overrides[get_stores] = lambda: stores
        app.dependency_overrides[require_human_principal] = lambda: human
        app.dependency_overrides[require_principal] = lambda: Principal(
            token_id=AccessTokenId(uuid4()),
            role=AccessTokenRole.CONSUMER,
            tenant_id=DEFAULT_TENANT_ID,
            station_ids=frozenset({station_id}),
        )
        app.dependency_overrides[get_publication_gate] = lambda: PublicationGate(
            active_tenant_ids=frozenset({DEFAULT_TENANT_ID})
        )
        app.dependency_overrides[publication_clock] = lambda: lambda: _NOW
        try:
            with TestClient(app) as client:
                rejected_paths = [
                    client.get(f"/api/v1/forecasts/{rejected_id}"),
                    client.get(f"/api/v1/review/forecasts/{rejected_id}"),
                    client.post(
                        f"/api/v1/review/forecasts/{rejected_id}/publish",
                        json={
                            "expected_forecast_version": 1,
                            "idempotency_key": "rejected-publish",
                        },
                    ),
                    client.post(
                        f"/api/v1/review/forecasts/{rejected_id}/withdraw",
                        json={
                            "expected_selection_version": 1,
                            "reason_code": "data_error",
                            "reason_text": "QC rejected",
                            "idempotency_key": "rejected-withdraw",
                        },
                    ),
                ]
                assert all(response.status_code == 404 for response in rejected_paths)
                first = client.post(
                    f"/api/v1/review/forecasts/{forecast_a}/publish",
                    json={
                        "expected_forecast_version": 1,
                        "expected_selection_version": None,
                        "idempotency_key": "first",
                    },
                )
                assert first.status_code == 200, first.text
                db_connection.execute(
                    sa.update(forecasts)
                    .where(forecasts.c.id == forecast_a)
                    .values(status="superseded", version=2)
                )
                old_selected = client.get(f"/api/v1/forecasts/{forecast_a}")
                assert old_selected.status_code == 200
                assert old_selected.json()["publication_state"] == "selected"
                assert old_selected.json()["status"] == "superseded"

                def forbidden_threshold_read(*args: object) -> None:
                    raise AssertionError(
                        "Unpublished forecast must not read thresholds"
                    )

                with monkeypatch.context() as guard:
                    guard.setattr(
                        stores["station_store"],
                        "fetch_thresholds",
                        forbidden_threshold_read,
                    )
                    assert (
                        client.get(f"/api/v1/forecasts/{forecast_b}").status_code == 404
                    )

                replacement = client.post(
                    f"/api/v1/review/forecasts/{forecast_b}/publish",
                    json={
                        "expected_forecast_version": 1,
                        "expected_selection_version": 1,
                        "idempotency_key": "replacement",
                    },
                )
                assert replacement.status_code == 200, replacement.text
                assert replacement.json()["replaced_forecast_id"] == str(forecast_a)
                old = client.get(f"/api/v1/forecasts/{forecast_a}")
                assert old.json()["publication_state"] == "replaced"
                assert old.json()["ensemble"]["series"]

                withdrawal = client.post(
                    f"/api/v1/review/forecasts/{forecast_a}/withdraw",
                    json={
                        "expected_selection_version": 2,
                        "reason_code": "data_error",
                        "reason_text": "source correction",
                        "idempotency_key": "withdraw-old",
                    },
                )
                assert withdrawal.status_code == 200, withdrawal.text
                with monkeypatch.context() as guard:
                    guard.setattr(
                        stores["station_store"],
                        "fetch_thresholds",
                        forbidden_threshold_read,
                    )
                    withdrawn_detail = client.get(f"/api/v1/forecasts/{forecast_a}")
                assert withdrawn_detail.status_code == 410
                assert "threshold_probabilities" not in withdrawn_detail.json()
                latest = client.get(
                    f"/api/v1/stations/{station_id}/forecasts/latest-published",
                    params={"parameter": "discharge"},
                )
                assert latest.json()["id"] == str(forecast_b)
                history = client.get(
                    f"/api/v1/stations/{station_id}/forecast-publications"
                )
                assert history.status_code == 200
                assert [item["event_type"] for item in history.json()["items"]] == [
                    "published",
                    "replaced",
                    "withdrawn",
                ]
                assert history.json()["items"][0]["forecast"] is None
                assert history.json()["items"][1]["forecast"]["id"] == str(forecast_b)
        finally:
            app.dependency_overrides.clear()


class TestAdministratorPublicationRoutes:
    def _admin(
        self, connection: sa.Connection, *, tenant_id: TenantId = DEFAULT_TENANT_ID
    ) -> HumanPrincipal:
        from uuid import uuid4

        user_id = UserId(uuid4())
        connection.execute(
            sa.text(
                "INSERT INTO users (id, tenant_id, display_name, role) "
                "VALUES (:i, :t, 'Admin', 'org_admin')"
            ),
            {"i": user_id, "t": DEFAULT_TENANT_ID},
        )
        return HumanPrincipal(
            user_id=user_id,
            tenant_id=tenant_id,
            grants=frozenset(),
            is_administrator=True,
        )

    def _client(
        self, connection: sa.Connection, pub: object, who: HumanPrincipal
    ) -> TestClient:
        stores = {
            "forecast_store": PgForecastStore(connection),
            "station_store": PgStationStore(connection),
            "publication_store": pub,
        }
        app.dependency_overrides[get_stores] = lambda: stores
        app.dependency_overrides[get_connection] = lambda: connection
        app.dependency_overrides[require_human_principal] = lambda: who
        app.dependency_overrides[get_publication_gate] = lambda: PublicationGate(
            active_tenant_ids=frozenset({DEFAULT_TENANT_ID})
        )
        app.dependency_overrides[publication_clock] = lambda: lambda: _NOW
        return TestClient(app)

    def test_administrator_withdraws_without_grant_and_lists_publications(
        self, db_connection: sa.Connection
    ) -> None:
        pub, human, forecast_id, _ = _seed(db_connection)
        _publish(pub, human, forecast_id)
        admin = self._admin(db_connection)
        try:
            with self._client(db_connection, pub, admin) as client:
                listed = client.get("/api/v1/admin/publications")
                assert listed.status_code == 200, listed.text
                item = listed.json()["items"][0]
                assert item["decision"]["forecast_id"] == str(forecast_id)
                assert item["withdrawn"] is False
                published = client.post(
                    f"/api/v1/review/forecasts/{forecast_id}/publish",
                    json={
                        "expected_forecast_version": 1,
                        "expected_selection_version": None,
                        "idempotency_key": "admin-publish",
                    },
                )
                assert published.status_code == 404
                withdrawn = client.post(
                    f"/api/v1/review/forecasts/{forecast_id}/withdraw",
                    json={
                        "expected_selection_version": item["decision"][
                            "selection_version"
                        ],
                        "reason_code": "data_error",
                        "reason_text": "wrong input",
                        "idempotency_key": "admin-withdraw",
                    },
                )
                assert withdrawn.status_code == 200, withdrawn.text
                after = client.get("/api/v1/admin/publications").json()["items"]
            assert [e["event_type"] for e in after] == ["published", "withdrawn"]
            assert after[0]["withdrawn"] is True
            audit = (
                db_connection.execute(
                    sa.select(audit_log).where(
                        audit_log.c.target_id == withdrawn.json()["id"]
                    )
                )
                .mappings()
                .one()
            )
            assert audit["actor_id"] == admin.user_id
            assert audit["detail"]["reason_text"] == "wrong input"
        finally:
            app.dependency_overrides.clear()

    def test_non_administrator_without_publish_grant_cannot_withdraw_or_list(
        self, db_connection: sa.Connection
    ) -> None:
        pub, human, forecast_id, station_id = _seed(db_connection)
        _publish(pub, human, forecast_id)
        reviewer = HumanPrincipal(
            user_id=human.user_id,
            tenant_id=DEFAULT_TENANT_ID,
            grants=frozenset(
                {StationGrant(station_id=station_id, permission=HumanPermission.REVIEW)}
            ),
        )
        try:
            with self._client(db_connection, pub, reviewer) as client:
                withdrawn = client.post(
                    f"/api/v1/review/forecasts/{forecast_id}/withdraw",
                    json={
                        "expected_selection_version": 1,
                        "reason_code": "other",
                        "reason_text": "x",
                        "idempotency_key": "nope",
                    },
                )
                listed = client.get("/api/v1/admin/publications")
        finally:
            app.dependency_overrides.clear()
        assert (withdrawn.status_code, listed.status_code) == (404, 404)

    def test_administrator_of_another_tenant_cannot_withdraw_or_see_the_list(
        self, db_connection: sa.Connection
    ) -> None:
        from uuid import uuid4

        pub, human, forecast_id, _ = _seed(db_connection)
        _publish(pub, human, forecast_id)
        foreign = self._admin(db_connection, tenant_id=TenantId(uuid4()))
        try:
            with self._client(db_connection, pub, foreign) as client:
                withdrawn = client.post(
                    f"/api/v1/review/forecasts/{forecast_id}/withdraw",
                    json={
                        "expected_selection_version": 1,
                        "reason_code": "other",
                        "reason_text": "x",
                        "idempotency_key": "foreign",
                    },
                )
                listed = client.get("/api/v1/admin/publications")
        finally:
            app.dependency_overrides.clear()
        assert withdrawn.status_code == 404
        assert listed.status_code == 503

    def test_a_replaced_forecast_is_withdrawn_with_the_current_selection_version(
        self, db_connection: sa.Connection
    ) -> None:
        pub, human, forecast_a, station_id = _seed(db_connection)
        forecast_b = _add_candidate(db_connection, station_id)
        _publish(pub, human, forecast_a)
        _publish(
            pub,
            human,
            forecast_b,
            expected_selection_version=1,
            idempotency_key="second",
        )
        admin = self._admin(db_connection)
        body = {
            "reason_code": "data_error",
            "reason_text": "wrong input",
            "idempotency_key": "old",
        }
        url = f"/api/v1/review/forecasts/{forecast_a}/withdraw"
        try:
            with self._client(db_connection, pub, admin) as client:
                rows = {
                    r["decision"]["forecast_id"]: r
                    for r in client.get("/api/v1/admin/publications").json()["items"]
                }
                row = rows[str(forecast_a)]
                assert row["decision"]["selection_version"] == 1
                assert row["current_selection_version"] == 2
                stale = client.post(url, json=body | {"expected_selection_version": 1})
                assert stale.status_code == 409
                ok = client.post(
                    url,
                    json=body
                    | {"expected_selection_version": row["current_selection_version"]},
                )
                assert ok.status_code == 200, ok.text
        finally:
            app.dependency_overrides.clear()
