from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from sapphire_flow.store.event_review import PgEventReviewStore
from sapphire_flow.store.hindcast_store import PgHindcastStore
from sapphire_flow.types.event_review import ReviewOptionsQuery, ReviewPolicy
from sapphire_flow.types.skill_evaluation import (
    EvaluationInputPurpose,
    EvaluationKnowledge,
)
from sapphire_flow.types.tenant import DEFAULT_TENANT_ID
from tests.integration.api.test_dashboard_forecasts import (
    _client,
    app_overrides_clear,
)
from tests.integration.api.test_dashboard_forecasts import (
    _reset_reflected as _reset_reflected,
)
from tests.integration.store.test_hindcast_store import (
    _declare_hindcast,
    _make_hindcast,
    _seed_artifact,
    _seed_model,
    _seed_station,
    savepoint_factory,
)
from tests.unit.services.test_provisional_hindcast import (
    ISSUE,
    RECONSTRUCTED,
    configured,
    run,
)

if TYPE_CHECKING:
    import sqlalchemy as sa

    from sapphire_flow.types.forecast import HindcastForecast


@pytest.fixture
def provisional(db_connection: sa.Connection) -> HindcastForecast:
    sid = _seed_station(db_connection)
    mid = _seed_model(db_connection)
    aid = _seed_artifact(db_connection, mid, sid)
    _, evidence = run(configured(EvaluationKnowledge.REVISED_RATING))
    evidence = replace(evidence, station_id=sid)
    ordinary = _declare_hindcast(_make_hindcast(sid, mid, aid, hindcast_step=ISSUE))
    row = replace(
        ordinary,
        input_purpose=EvaluationInputPurpose.PROVISIONAL,
        input_availability_policy=evidence.source_availability,
        provisional_evidence=evidence,
    )
    PgHindcastStore(
        db_connection, transaction_factory=savepoint_factory(db_connection)
    ).store_hindcast(row)
    return row


def test_event_review_excludes_provisional_hindcasts(
    db_connection: sa.Connection, provisional: HindcastForecast
) -> None:
    query = ReviewOptionsQuery(
        station_id=provisional.station_id,
        tenant_id=DEFAULT_TENANT_ID,
        policy=ReviewPolicy.ORDINARY,
    )
    assert PgEventReviewStore(db_connection).fetch_options(query) == ()


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/forecasts/",
        "/stations/{sid}/",
        "/tables/",
        "/tables/hindcast_forecasts/",
        "/tables/hindcast_values/",
    ],
)
def test_default_pages_exclude_provisional_headers_and_values(
    db_connection: sa.Connection, provisional: HindcastForecast, path: str
) -> None:
    client = _client(db_connection)
    try:
        response = client.get(path.format(sid=provisional.station_id))
    finally:
        app_overrides_clear()
    assert response.status_code == 200
    context = response.context
    if path in ("/", "/forecasts/"):
        assert context["hindcast_count"] == 0
    elif path.startswith("/stations/"):
        assert context["hindcast_summary"] is None
    elif path == "/tables/":
        assert {
            row["rows"]
            for row in context["tables"]
            if row["name"] in {"hindcast_forecasts", "hindcast_values"}
        } == {0}
    else:
        assert context["total_rows"] == 0
        assert context["rows"] == []


def test_legacy_station_export_excludes_provisional_hindcasts(
    db_connection: sa.Connection, provisional: HindcastForecast
) -> None:
    client = _client(db_connection)
    try:
        response = client.get(
            f"/api/v1/stations/{provisional.station_id}/hindcasts.json",
            params={
                "start": ISSUE.isoformat(),
                "end": RECONSTRUCTED.isoformat(),
                "parameter": "discharge",
            },
        )
    finally:
        app_overrides_clear()
    assert response.status_code == 200
    assert response.json()["hindcast_steps"] == []
