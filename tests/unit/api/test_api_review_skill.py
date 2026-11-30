"""Plan 402 T2 — `GET /api/v1/stations/{id}/skill`."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest

from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import (
    AccessTokenRole,
    FlowRegime,
    ModelArtifactStatus,
    ModelAssignmentStatus,
    SkillSource,
    TrainingProvenance,
)
from sapphire_flow.types.ids import ModelId, StationGroupId, StationId
from sapphire_flow.types.skill import SkillBreakdown, SkillScore
from sapphire_flow.types.station import (
    GroupModelAssignment,
    ModelAssignment,
    StationGroup,
)
from tests.conftest import make_station_config

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

_T0 = ensure_utc(datetime(2020, 1, 1, tzinfo=UTC))
_T1 = ensure_utc(datetime(2020, 12, 31, tzinfo=UTC))
_TRAINED = ensure_utc(datetime(2021, 1, 1, tzinfo=UTC))


def _make_score(**kwargs: object) -> SkillScore:
    from sapphire_flow.types.enums import SkillFreshness

    defaults = dict(
        id=uuid4(),
        parameter="discharge",
        skill_source=SkillSource.HINDCAST_REANALYSIS,
        forcing_type=None,
        computation_version=1,
        computed_at=_TRAINED,
        lead_time_hours=24,
        season=None,
        flow_regime=None,
        flow_regime_config_id=None,
        metric="nse",
        score=0.8,
        sample_size=100,
        freshness=SkillFreshness.CURRENT,
        eval_period_start=_T0,
        eval_period_end=_T1,
        created_at=_TRAINED,
    )
    defaults.update(kwargs)
    return SkillScore(**defaults)


def _set_principal(role: AccessTokenRole, station_ids: frozenset[StationId]) -> None:
    from sapphire_flow.api import app
    from sapphire_flow.api.security import Principal, require_principal
    from sapphire_flow.types.ids import AccessTokenId

    app.dependency_overrides[require_principal] = lambda: Principal(
        token_id=AccessTokenId(uuid4()),
        role=role,
        tenant_id=None,
        station_ids=station_ids,
    )


def _seed_station_with_active_artifact(
    fake_stores: dict, *, model_id: ModelId, unknown: bool = False
):
    station = make_station_config(code="SKILL-1")
    fake_stores["station_store"].store_station(station)
    fake_stores["station_store"].store_model_assignment(
        ModelAssignment(
            station_id=station.id,
            model_id=model_id,
            time_step=timedelta(days=1),
            status=ModelAssignmentStatus.ACTIVE,
            priority=0,
            created_at=_TRAINED,
        )
    )
    artifact_store = fake_stores["artifact_store"]
    aid, _ = artifact_store.store_artifact(
        model_id,
        b"bytes",
        None if unknown else _T0,
        None if unknown else _T1,
        None if unknown else _TRAINED,
        station_id=station.id,
        training_provenance=TrainingProvenance.UNKNOWN
        if unknown
        else TrainingProvenance.KNOWN,
    )
    artifact_store.transition_artifact_status(aid, ModelArtifactStatus.ACTIVE)
    return station, aid


def _seed_station_with_group_artifact(fake_stores: dict, *, model_id: ModelId):
    """A model assigned to the station only THROUGH a group (Plan 329), with
    no station-scoped artifact of its own — the group-fallback case T2's
    Verification requires and the plain station fixture above cannot cover
    (review finding, 2026-09-28)."""
    station = make_station_config(code="SKILL-GROUP")
    fake_stores["station_store"].store_station(station)
    group = StationGroup(
        id=StationGroupId(uuid4()),
        name="skill-group",
        station_ids=frozenset({station.id}),
        created_at=_TRAINED,
    )
    fake_stores["group_store"].store_group(group)
    fake_stores["group_store"].seed_group_model_assignment(
        group.id,
        model_id,
        GroupModelAssignment(
            group_id=group.id,
            model_id=model_id,
            time_step=timedelta(days=1),
            status=ModelAssignmentStatus.ACTIVE,
            priority=0,
            created_at=_TRAINED,
        ),
    )
    artifact_store = fake_stores["artifact_store"]
    aid, _ = artifact_store.store_artifact(
        model_id, b"group_bytes", _T0, _T1, _TRAINED, group_id=group.id
    )
    artifact_store.transition_artifact_status(aid, ModelArtifactStatus.ACTIVE)
    return station, aid


class TestStationSkill:
    @pytest.mark.parametrize(
        "breakdown, expected",
        [
            (
                SkillBreakdown.ALL,
                {(None, None), ("summer", None), (None, "high"), ("summer", "high")},
            ),
            (SkillBreakdown.OVERALL, {(None, None)}),
            (SkillBreakdown.SEASON, {("summer", None)}),
            (SkillBreakdown.FLOW_REGIME, {(None, "high")}),
            (SkillBreakdown.SEASON_FLOW_REGIME, {("summer", "high")}),
        ],
    )
    def test_breakdown_is_a_subset_of_the_same_artifact_evaluation(
        self,
        client: TestClient,
        fake_stores: dict,
        breakdown: SkillBreakdown,
        expected: set[tuple[str | None, str | None]],
    ) -> None:
        mid = ModelId("skill_breakdowns")
        station, aid = _seed_station_with_active_artifact(fake_stores, model_id=mid)
        strata = [
            (None, None),
            ("summer", None),
            (None, FlowRegime.HIGH),
            ("summer", FlowRegime.HIGH),
        ]
        fake_stores["skill_store"].store_skill_scores(
            [
                _make_score(
                    station_id=station.id,
                    model_id=mid,
                    model_artifact_id=aid,
                    season=season,
                    flow_regime=regime,
                )
                for season, regime in strata
            ]
        )
        url = f"/api/v1/stations/{station.id}/skill"
        default = client.get(url, params={"artifact_id": str(aid)}).json()["rows"]
        response = client.get(
            url, params={"artifact_id": str(aid), "breakdown": breakdown.value}
        )
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["selection"] == "explicit_artifact"
        assert response.json()["rows"] == [
            row for row in default if (row["season"], row["flow_regime"]) in expected
        ]
        assert len(response.json()["rows"]) == (
            4 if breakdown is SkillBreakdown.ALL else 1
        )

    def test_empty_breakdown_does_not_fall_back_to_overall(
        self, client: TestClient, fake_stores: dict
    ) -> None:
        mid = ModelId("skill_no_regimes")
        station, aid = _seed_station_with_active_artifact(fake_stores, model_id=mid)
        fake_stores["skill_store"].store_skill_scores(
            [_make_score(station_id=station.id, model_id=mid, model_artifact_id=aid)]
        )
        response = client.get(
            f"/api/v1/stations/{station.id}/skill?breakdown=flow_regime"
        )
        assert response.status_code == 200
        assert response.json()["rows"] == []

    def test_unknown_breakdown_is_422(self, client: TestClient) -> None:
        response = client.get(f"/api/v1/stations/{uuid4()}/skill?breakdown=unknown")
        assert response.status_code == 422
        assert response.headers["cache-control"] == "no-store"

    @pytest.mark.parametrize("breakdown", list(SkillBreakdown))
    def test_breakdown_does_not_expand_reviewer_scope(
        self, client: TestClient, breakdown: SkillBreakdown
    ) -> None:
        _set_principal(AccessTokenRole.REVIEWER, frozenset())
        response = client.get(
            f"/api/v1/stations/{uuid4()}/skill?breakdown={breakdown.value}"
        )
        assert response.status_code == 404
        assert response.headers["cache-control"] == "no-store"

    def test_malformed_station_id_is_400(self, client: TestClient) -> None:
        resp = client.get("/api/v1/stations/not-a-uuid/skill")
        assert resp.status_code == 400

    def test_unknown_station_is_404(self, client: TestClient) -> None:
        resp = client.get(f"/api/v1/stations/{uuid4()}/skill")
        assert resp.status_code == 404

    def test_no_active_artifact_gives_empty_rows(
        self, client: TestClient, fake_stores: dict
    ) -> None:
        station = make_station_config(code="NOSKILL-1")
        fake_stores["station_store"].store_station(station)
        resp = client.get(f"/api/v1/stations/{station.id}/skill")
        assert resp.status_code == 200
        body = resp.json()
        assert body["station_id"] == str(station.id)
        assert body["rows"] == []
        assert body["selection"] == "latest_generation_on_forecast_artifact"

    @pytest.mark.parametrize("unknown", [False, True])
    def test_active_artifact_rows_are_served_and_training_period_attached(
        self, client: TestClient, fake_stores: dict, unknown: bool
    ) -> None:
        model_id = ModelId("skill_test_model")
        station, aid = _seed_station_with_active_artifact(
            fake_stores, model_id=model_id, unknown=unknown
        )
        fake_stores["skill_store"].store_skill_scores(
            [
                _make_score(
                    station_id=station.id,
                    model_id=model_id,
                    model_artifact_id=aid,
                    generation_id=None,
                )
            ]
        )

        resp = client.get(f"/api/v1/stations/{station.id}/skill")
        assert resp.status_code == 200
        rows = resp.json()["rows"]
        assert len(rows) == 1
        row = rows[0]
        assert row["model_id"] == str(model_id)
        assert row["model_artifact_id"] == str(aid)
        assert row["evaluated_on"] == ("unknown" if unknown else "training_period")
        assert (row["training_period_start"] is None) == unknown
        assert (row["training_period_end"] is None) == unknown
        assert row["metric"] == "nse"
        assert row["score"] == 0.8

    def test_eval_window_starting_exactly_at_training_period_end_overlaps(
        self, client: TestClient, fake_stores: dict
    ) -> None:
        """T2 Verification: "an eval window starting exactly at
        `training_period_end` is `overlaps_training_period`" — a shared
        instant is not "no shared instant" (review finding, 2026-09-28)."""
        model_id = ModelId("skill_test_boundary_model")
        station, aid = _seed_station_with_active_artifact(
            fake_stores, model_id=model_id
        )
        fake_stores["skill_store"].store_skill_scores(
            [
                _make_score(
                    station_id=station.id,
                    model_id=model_id,
                    model_artifact_id=aid,
                    generation_id=None,
                    eval_period_start=_T1,  # == training_period_end
                    eval_period_end=_T1 + timedelta(days=10),
                )
            ]
        )

        resp = client.get(f"/api/v1/stations/{station.id}/skill")
        assert resp.status_code == 200
        rows = resp.json()["rows"]
        assert len(rows) == 1
        assert rows[0]["evaluated_on"] == "overlaps_training_period"

    def test_headline_and_stratified_rows_both_present_in_order(
        self, client: TestClient, fake_stores: dict
    ) -> None:
        """T2 Verification: "stratified and headline rows both present, in
        the specified order" — previously untested (review finding,
        2026-09-28). `_sort_key`'s `_null_first` sorts a null `season`
        before a set one, so headline comes first."""
        model_id = ModelId("skill_test_strat_model")
        station, aid = _seed_station_with_active_artifact(
            fake_stores, model_id=model_id
        )
        fake_stores["skill_store"].store_skill_scores(
            [
                _make_score(
                    station_id=station.id,
                    model_id=model_id,
                    model_artifact_id=aid,
                    generation_id=None,
                    season="winter",
                ),
                _make_score(
                    station_id=station.id,
                    model_id=model_id,
                    model_artifact_id=aid,
                    generation_id=None,
                    season=None,
                ),
            ]
        )

        resp = client.get(f"/api/v1/stations/{station.id}/skill")
        assert resp.status_code == 200
        rows = resp.json()["rows"]
        assert len(rows) == 2
        assert [r["season"] for r in rows] == [None, "winter"]

    def test_group_only_assignment_uses_the_group_artifact(
        self, client: TestClient, fake_stores: dict
    ) -> None:
        """T2 Verification: the ID-only method agrees with the byte-returning
        one for a GROUP-scoped artifact too — proven end to end through the
        route, not only at the store layer (review finding, 2026-09-28)."""
        model_id = ModelId("skill_test_group_model")
        station, aid = _seed_station_with_group_artifact(fake_stores, model_id=model_id)
        fake_stores["skill_store"].store_skill_scores(
            [
                _make_score(
                    station_id=station.id,
                    model_id=model_id,
                    model_artifact_id=aid,
                    generation_id=None,
                )
            ]
        )

        resp = client.get(f"/api/v1/stations/{station.id}/skill")
        assert resp.status_code == 200
        rows = resp.json()["rows"]
        assert len(rows) == 1
        assert rows[0]["model_id"] == str(model_id)
        assert rows[0]["model_artifact_id"] == str(aid)

    def test_score_from_a_different_artifact_is_excluded(
        self, client: TestClient, fake_stores: dict
    ) -> None:
        model_id = ModelId("skill_test_model_2")
        station, aid = _seed_station_with_active_artifact(
            fake_stores, model_id=model_id
        )
        other_aid = fake_stores["artifact_store"].store_artifact(
            model_id, b"other", _T0, _T1, _TRAINED, station_id=station.id
        )[0]
        fake_stores["skill_store"].store_skill_scores(
            [
                _make_score(
                    station_id=station.id,
                    model_id=model_id,
                    model_artifact_id=other_aid,
                    generation_id=None,
                )
            ]
        )

        resp = client.get(f"/api/v1/stations/{station.id}/skill")
        assert resp.json()["rows"] == []

    def test_eval_period_end_after_request_time_is_dropped(
        self, client: TestClient, fake_stores: dict
    ) -> None:
        model_id = ModelId("skill_test_model_future")
        station, aid = _seed_station_with_active_artifact(
            fake_stores, model_id=model_id
        )
        future = ensure_utc(datetime(2999, 1, 1, tzinfo=UTC))
        fake_stores["skill_store"].store_skill_scores(
            [
                _make_score(
                    station_id=station.id,
                    model_id=model_id,
                    model_artifact_id=aid,
                    generation_id=None,
                    eval_period_start=future,
                    eval_period_end=future,
                )
            ]
        )

        resp = client.get(f"/api/v1/stations/{station.id}/skill")
        assert resp.json()["rows"] == []

    def test_nan_score_is_served_as_null(
        self, client: TestClient, fake_stores: dict
    ) -> None:
        model_id = ModelId("skill_test_model_nan")
        station, aid = _seed_station_with_active_artifact(
            fake_stores, model_id=model_id
        )
        fake_stores["skill_store"].store_skill_scores(
            [
                _make_score(
                    station_id=station.id,
                    model_id=model_id,
                    model_artifact_id=aid,
                    generation_id=None,
                    score=math.nan,
                )
            ]
        )

        resp = client.get(f"/api/v1/stations/{station.id}/skill")
        assert resp.status_code == 200
        assert resp.json()["rows"][0]["score"] is None

    def test_model_id_filters(self, client: TestClient, fake_stores: dict) -> None:
        model_id = ModelId("skill_test_model_filter")
        other_model_id = ModelId("skill_test_model_filter_other")
        station, aid = _seed_station_with_active_artifact(
            fake_stores, model_id=model_id
        )
        fake_stores["skill_store"].store_skill_scores(
            [
                _make_score(
                    station_id=station.id,
                    model_id=model_id,
                    model_artifact_id=aid,
                    generation_id=None,
                )
            ]
        )

        resp = client.get(
            f"/api/v1/stations/{station.id}/skill",
            params={"model_id": str(other_model_id)},
        )
        assert resp.json()["rows"] == []

    @pytest.mark.parametrize("explicit", [False, True])
    def test_out_of_scope_station_is_404_for_reviewer(
        self, client: TestClient, fake_stores: dict, explicit: bool
    ) -> None:
        station = make_station_config(code="SKILL-OOS")
        fake_stores["station_store"].store_station(station)
        _set_principal(AccessTokenRole.REVIEWER, frozenset({StationId(uuid4())}))
        try:
            resp = client.get(
                f"/api/v1/stations/{station.id}/skill",
                params={"artifact_id": str(uuid4())} if explicit else {},
            )
        finally:
            from sapphire_flow.api import app
            from sapphire_flow.api.security import require_principal

            app.dependency_overrides.pop(require_principal, None)
        assert resp.status_code == 404

    @pytest.mark.parametrize("explicit", [False, True])
    def test_consumer_gets_403(self, client: TestClient, explicit: bool) -> None:
        _set_principal(AccessTokenRole.CONSUMER, frozenset())
        try:
            resp = client.get(
                f"/api/v1/stations/{uuid4()}/skill",
                params={"artifact_id": str(uuid4())} if explicit else {},
            )
        finally:
            from sapphire_flow.api import app
            from sapphire_flow.api.security import require_principal

            app.dependency_overrides.pop(require_principal, None)
        assert resp.status_code == 403


class TestThresholdSkillReadback:
    def test_threshold_counts_and_provenance_are_exposed(
        self, client: TestClient, fake_stores: dict
    ) -> None:
        from sapphire_flow.services.skill.thresholds import (
            paired_threshold_probabilities,
        )
        from tests.unit.services.skill.test_thresholds import quantiles, threshold

        mid = ModelId("threshold_skill_model")
        station, aid = _seed_station_with_active_artifact(fake_stores, model_id=mid)
        _, _, context = paired_threshold_probabilities(
            [quantiles(0, 10), quantiles(0, 1)], [10.0, 0.0], threshold(), "m3/s"
        )
        fake_stores["skill_store"].store_skill_scores(
            [
                _make_score(
                    station_id=station.id,
                    model_id=mid,
                    model_artifact_id=aid,
                    computation_version=4,
                    metric="brier_danger_High",
                    score=0.25,
                    sample_size=1,
                    threshold_context=context,
                )
            ]
        )
        response = client.get(f"/api/v1/stations/{station.id}/skill")
        assert response.status_code == 200
        row = response.json()["rows"][0]
        assert row["sample_size"] == 1
        assert row["threshold_context"]["excluded_count"] == 1
        assert row["threshold_context"]["threshold_source"] == "authority"
        assert row["threshold_context"]["coverage"] == "conditional_resolved_subset"


class TestCandidateSkillReadback:
    def test_explicit_inactive_artifact_preserves_default_selection(
        self, client: TestClient, fake_stores: dict
    ) -> None:
        mid = ModelId("candidate_skill")
        station, active = _seed_station_with_active_artifact(fake_stores, model_id=mid)
        candidate, _ = fake_stores["artifact_store"].store_artifact(
            mid, b"candidate", _T0, _T1, _TRAINED, station_id=station.id
        )
        fake_stores["skill_store"].store_skill_scores(
            [
                _make_score(
                    station_id=station.id,
                    model_id=mid,
                    model_artifact_id=aid,
                    score=value,
                )
                for aid, value in [(active, 0.4), (candidate, 0.8)]
            ]
        )
        default = client.get(f"/api/v1/stations/{station.id}/skill").json()
        explicit = client.get(
            f"/api/v1/stations/{station.id}/skill",
            params={"artifact_id": str(candidate)},
        ).json()
        assert default["selection"] == "latest_generation_on_forecast_artifact"
        assert [r["model_artifact_id"] for r in default["rows"]] == [str(active)]
        assert explicit["selection"] == "explicit_artifact"
        assert [r["model_artifact_id"] for r in explicit["rows"]] == [str(candidate)]
        assert (
            fake_stores["artifact_store"].fetch_active_artifact_id_for_station(
                station.id, mid
            )
            == active
        )

    @pytest.mark.parametrize("case", ["missing", "wrong_model", "future"])
    def test_ineligible_candidate_returns_no_rows(
        self, client: TestClient, fake_stores: dict, case: str
    ) -> None:
        mid = ModelId("candidate_filtered")
        station, _ = _seed_station_with_active_artifact(fake_stores, model_id=mid)
        candidate, _ = fake_stores["artifact_store"].store_artifact(
            ModelId("other_model") if case == "wrong_model" else mid,
            b"candidate",
            _T0,
            _T1,
            _TRAINED,
            station_id=station.id,
        )
        fake_stores["skill_store"].store_skill_scores(
            [
                _make_score(
                    station_id=station.id,
                    model_id=mid,
                    model_artifact_id=candidate,
                    eval_period_end=ensure_utc(datetime(2999, 1, 1, tzinfo=UTC))
                    if case == "future"
                    else _T1,
                )
            ]
        )
        response = client.get(
            f"/api/v1/stations/{station.id}/skill",
            params={"artifact_id": str(uuid4() if case == "missing" else candidate)},
        )
        assert response.status_code == 200
        assert response.json()["rows"] == []

    def test_invalid_artifact_uuid_is_rejected(self, client: TestClient) -> None:
        response = client.get(
            f"/api/v1/stations/{uuid4()}/skill", params={"artifact_id": "invalid"}
        )
        assert response.status_code == 422
