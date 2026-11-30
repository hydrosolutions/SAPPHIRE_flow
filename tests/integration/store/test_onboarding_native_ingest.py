from __future__ import annotations

from dataclasses import asdict, replace
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING
from uuid import uuid4

import httpx
import pytest
import sqlalchemy as sa

from sapphire_flow.adapters.dhm import DhmAdapter
from sapphire_flow.config.deployment import DeploymentConfig
from sapphire_flow.db.metadata import native_measurement_captures, observations
from sapphire_flow.flows import ingest_observations as flow
from sapphire_flow.store.native_capture_store import PgNativeCaptureStore
from sapphire_flow.store.observation_store import PgObservationStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import PipelineCheckType, QcStatus, StationStatus
from tests.fakes.fake_stores import (
    FakeClimBaselineStore,
    FakePipelineHealthStore,
    FakeStationStore,
)
from tests.integration.store.test_rejected_forecast_store import savepoint_factory
from tests.unit.adapters.test_dhm import NOW, FakeTime, reading, response, station
from tests.unit.flows.test_ingest_observations_dhm import RULES, observation
from tests.unit.flows.test_onboarding_observations import config_for

if TYPE_CHECKING:
    from collections.abc import Callable

    from sapphire_flow.config.dhm import DhmConfig
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import StationId
    from sapphire_flow.types.observation import HydroScraperBatchResult
    from sapphire_flow.types.station import StationConfig


@pytest.mark.parametrize(
    "case", ["fresh", "provisional", "empty", "storage_failure", "unexpected"]
)
def test_raw_capture_isolated_repeatable_and_preserves_operational_work(
    db_connection: sa.Connection, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    live = station("operational")
    candidates = [
        replace(
            station(code),
            station_status=StationStatus.ONBOARDING,
            forecast_targets=None,
        )
        for code in ("450", "445", "280", "695")
    ]
    config = config_for(live, *candidates)
    config = replace(
        config,
        bindings=tuple(
            replace(binding, api_station_id=provider_id)
            for binding, provider_id in zip(
                config.bindings, (168, 25, 100, 104, 58), strict=True
            )
        ),
    )
    stations = PgStationStore(db_connection)
    selected_stations = FakeStationStore()
    selected_ids = [item.id for item in [live, *candidates]]
    for item in [live, *candidates]:
        stations.store_station(item)
        selected_stations.store_station(item)
    obs = PgObservationStore(db_connection)
    unrelated = replace(station("unrelated-fixture"), network="bafu")
    stations.store_station(unrelated)
    [unrelated_observation_id] = obs.store_raw_observations(
        [observation(unrelated, 5, parameter="discharge")]
    )
    captures = PgNativeCaptureStore(
        savepoint_factory(db_connection), clock=lambda: NOW, id_gen=uuid4
    )
    health = FakePipelineHealthStore()
    monkeypatch.delenv("SAPPHIRE_CONFIG", raising=False)
    monkeypatch.setattr(flow, "_load_adapter_config", lambda: config)
    for name in ("_store_raw_task", "_run_qc_task"):
        monkeypatch.setattr(flow, name, getattr(flow, name).fn)
    calls: list[httpx.Request] = []
    measurement = ensure_utc(NOW - timedelta(minutes=10))
    provider_stamp = measurement.astimezone(
        datetime.fromisoformat("2026-05-05T00:00:00+05:45").tzinfo
    ).isoformat()

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        api_id = int(request.url.params["station"])
        lower = datetime.fromisoformat(request.url.params["water_level_on__gt"])
        rows = (
            [reading(3.217, station=api_id, waterLevelOn=provider_stamp)]
            if lower < measurement and (case != "empty" or api_id == 168)
            else []
        )
        return response(200, json={"count": 9223372036854775807, "results": rows})

    def fetch(
        cfg: DhmConfig,
        selected: list[StationConfig],
        since: dict[StationId, UtcDatetime],
        now: UtcDatetime,
        *,
        request_clock: Callable[[], UtcDatetime] | None = None,
    ) -> HydroScraperBatchResult:
        timer = FakeTime()
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            batch = DhmAdapter(
                config=cfg,
                http_client=client,
                clock=lambda: now,
                request_clock=request_clock,
                sleeper=timer.sleep,
                monotonic=timer.monotonic,
            ).fetch_observations_batch(selected, since)
        if case == "unexpected":
            batch = replace(
                batch,
                outcomes=tuple(
                    replace(
                        outcome,
                        observations=tuple(
                            replace(row, parameter="discharge")
                            for row in outcome.observations
                        ),
                    )
                    if outcome.station_id != live.id
                    else outcome
                    for outcome in batch.outcomes
                ),
            )
        return batch

    monkeypatch.setattr(flow, "_fetch_configured_dhm", fetch)
    if case == "storage_failure":

        def fail_commit(*args: object, **kwargs: object) -> None:
            raise OSError("transaction unavailable")

        monkeypatch.setattr(captures, "commit_batch", fail_commit)
    alerted: list[set[tuple[StationId, str]]] = []

    def check_alerts(
        *, station_params: set[tuple[StationId, str]], **kwargs: object
    ) -> None:
        alerted.append(station_params)

    monkeypatch.setattr(
        "sapphire_flow.services.observation_alert_checker.check_observation_alerts",
        check_alerts,
    )
    kwargs = dict(
        station_store=selected_stations,
        obs_store=obs,
        baseline_store=FakeClimBaselineStore(),
        native_capture_store=captures,
        qc_rules=RULES,
        clock=lambda: NOW,
        pipeline_health_store=health,
        alert_store=object(),
        deployment_config=DeploymentConfig(
            max_retention_days=3650, enable_observation_alerts=True
        ),
    )
    if case == "provisional":
        from sapphire_flow.config.provisional_rating import ProvisionalRatingConfig
        from sapphire_flow.services.rating_delivery import admit_rating_deliveries
        from sapphire_flow.store.rating_curve_store import PgRatingCurveStore
        from sapphire_flow.store.rating_derived_store import PgRatingDerivedStore
        from sapphire_flow.types.rating_reference import (
            canonical_content,
            curve_snapshot,
        )
        from tests.integration.cli.test_rating_only import delivery
        from tests.unit.services.test_provisional_discharge import inputs
        from tests.unit.types.test_rating_reference import assumed_reference

        target = candidates[0]
        admit_rating_deliveries(
            db_connection,
            target.tenant_id,
            (delivery("onboarding-fixture", date(2026, 9, 8)),),
            now=NOW,
        )
        curve = max(
            PgRatingCurveStore(db_connection).fetch_all_curves_for_station(target.id),
            key=lambda c: c.valid_from,
        )
        proof = replace(
            inputs()[3],
            tenant_id=target.tenant_id,
            station_id=target.id,
            rating_curve_id=curve.id,
            curve=curve_snapshot(curve),
            endpoint=config.endpoint,
            api_station_id=25,
        )
        opt = ProvisionalRatingConfig(
            tenant_id=target.tenant_id,
            station_id=target.id,
            station_code=target.code,
            model_ids=("fixture",),
            reference_content=canonical_content(
                asdict(
                    replace(assumed_reference(proof), assumed_at=NOW, binding_at=NOW)
                )
            ),
            reconciliation_days=1,
            evidence_mode="native_capture",
            station_admission="onboarding_evaluation",
        )
        kwargs["deployment_config"] = kwargs["deployment_config"].model_copy(
            update={"provisional_ratings": (opt,)}
        )
        kwargs["rating_derived_store"] = PgRatingDerivedStore(
            savepoint_factory(db_connection)
        )
        monkeypatch.setattr(
            flow,
            "_reconcile_native_ratings_task",
            flow._reconcile_native_ratings_task.fn,
        )
    first = flow.ingest_observations_flow.fn(**kwargs)
    assert calls[0].url.params["station"] == "168"
    assert {call.url.params["station"] for call in calls} == {
        "168",
        "25",
        "100",
        "104",
        "58",
    }
    assert first.stations_polled == 5
    assert first.stations_failed == (
        4 if case in ("storage_failure", "unexpected") else 0
    )
    assert alerted == [{(live.id, "water_level")}]
    untouched = obs.fetch_observation_by_id(unrelated_observation_id)
    assert untouched is not None and untouched.qc_status is QcStatus.RAW
    persisted = (
        db_connection.execute(
            sa.select(observations).where(observations.c.station_id.in_(selected_ids))
        )
        .mappings()
        .all()
    )
    assert {row["parameter"] for row in persisted} == {"water_level"}
    raw = [row for row in persisted if row["station_id"] != live.id]
    assert len(raw) == (4 if case in ("fresh", "provisional") else 0)
    assert all(row["qc_status"] == QcStatus.RAW.value for row in raw)
    assert all((row["timestamp"], row["value"]) == (measurement, 3.217) for row in raw)
    assert db_connection.scalar(
        sa.select(sa.func.count())
        .select_from(native_measurement_captures)
        .where(native_measurement_captures.c.station_id.in_(selected_ids))
    ) == len(raw)
    for target in candidates:
        assert (
            obs.fetch_observations(
                target.id,
                "water_level",
                NOW - timedelta(days=1),
                NOW,
                qc_status=QcStatus.QC_PASSED,
            )
            == []
        )
        assert stations.fetch_station(target.id) == target
    record = health.fetch_recent(PipelineCheckType.OBSERVATION_INGEST_FETCH)[0]
    assert set(record.detail["onboarding_raw_station_ids"]) == {
        str(s.id) for s in candidates
    }
    if case == "storage_failure":
        assert len(record.detail["onboarding_capture_failed_station_ids"]) == 4
        return
    if case == "unexpected":
        return
    calls.clear()
    repeated = flow.ingest_observations_flow.fn(**kwargs)
    assert repeated.observations_stored == 0
    assert repeated.stations_failed == 0
    if case == "provisional":
        assert first.rating_results[0].accepted == 1
        assert repeated.rating_results[0].accepted == 1
    for call in calls:
        if call.url.params["station"] == "168" or case in ("fresh", "provisional"):
            assert datetime.fromisoformat(
                call.url.params["water_level_on__gt"]
            ) == measurement - timedelta(seconds=1)
    assert db_connection.scalar(
        sa.select(sa.func.count())
        .select_from(observations)
        .where(observations.c.station_id.in_(selected_ids))
    ) == len(persisted)
