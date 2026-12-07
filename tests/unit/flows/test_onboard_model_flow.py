from __future__ import annotations

import random
from contextlib import contextmanager
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
import structlog.testing

from sapphire_flow.exceptions import ModelSmokeTestError
from sapphire_flow.flows.onboard_model import onboard_model_flow
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import ModelArtifactStatus, OnboardingOutcome
from sapphire_flow.types.ids import (
    CLIMATOLOGY_FALLBACK_MODEL_ID,
    ArtifactId,
    ModelId,
    StationGroupId,
    StationId,
)
from tests.conftest import (
    make_deployment_config,
    make_station_config,
    make_training_unit,
)
from tests.fakes.fake_models import FakeStationForecastModel
from tests.fakes.fake_stores import (
    FakeArtifactLineageWriter,
    FakeModelArtifactStore,
    FakeModelStore,
    FakeParameterStore,
    FakeSkillStore,
    FakeStationGroupStore,
    FakeStationStore,
)

_EPOCH = ensure_utc(datetime(2025, 1, 1, tzinfo=UTC))
_RNG = random.Random(42)
_MODEL_ID = "fake_station_model"


def _uuid() -> UUID:
    return UUID(int=_RNG.getrandbits(128), version=4)


def _fixed_clock() -> object:
    return _EPOCH


@contextmanager
def _noop_concurrency():
    yield


def _make_stores(station_id: StationId | None = None) -> dict:
    station_store = FakeStationStore()
    if station_id is not None:
        station = make_station_config(station_id=station_id)
        station_store.store_station(station)
    # Non-None placeholders satisfy the defensive None-check block added in
    # Plan 059; downstream tasks are patched so the stores are never called.
    return {
        "model_store": FakeModelStore(),
        "station_store": station_store,
        "group_store": FakeStationGroupStore(),
        "obs_store": MagicMock(),
        "basin_store": MagicMock(),
        "artifact_store": FakeModelArtifactStore(),
        "hindcast_store": MagicMock(),
        "skill_store": FakeSkillStore(),
        "flow_regime_store": MagicMock(),
        "parameter_store": FakeParameterStore(),
        "forcing_source": None,
        "deployment_config": make_deployment_config(max_retention_days=3650),
        "lineage_writer": FakeArtifactLineageWriter(),
    }


def _passing_skill_gate(artifact_id: ArtifactId) -> MagicMock:
    gate = MagicMock()
    gate.passed = True
    gate.failing_metrics = frozenset()
    gate.metric_scores = (("nse", 0.85),)
    return gate


def _failing_skill_gate(artifact_id: ArtifactId) -> MagicMock:
    gate = MagicMock()
    gate.passed = False
    gate.failing_metrics = frozenset({"nse"})
    gate.metric_scores = (("nse", 0.2),)
    return gate


def _compat_ok() -> MagicMock:
    report = MagicMock()
    report.is_compatible = True
    return report


def _compat_fail() -> MagicMock:
    report = MagicMock()
    report.is_compatible = False
    return report


def _run_flow(
    sid: StationId,
    artifact_id: ArtifactId,
    stores: dict,
    *,
    model_id: str = _MODEL_ID,
    compat: MagicMock | None = None,
    skill_gate: MagicMock | None = None,
    smoke_side_effect: Exception | None = None,
    train_side_effect: Exception | None = None,
    store_side_effect: Exception | None = None,
) -> tuple[object, MagicMock, MagicMock]:
    fake_model = FakeStationForecastModel()
    fake_discovered = {ModelId(model_id): fake_model}
    fake_flow_run = MagicMock()
    fake_flow_run.id = uuid4()

    compat_report = compat if compat is not None else _compat_ok()
    gate = skill_gate if skill_gate is not None else _passing_skill_gate(artifact_id)
    train_kwargs: dict = (
        {"side_effect": train_side_effect}
        if train_side_effect is not None
        else {"return_value": b"fake_artifact"}
    )
    store_kwargs: dict = (
        {"side_effect": store_side_effect}
        if store_side_effect is not None
        else {"return_value": artifact_id}
    )

    with (
        patch(
            "sapphire_flow.flows.onboard_model.concurrency",
            side_effect=lambda *a, **kw: _noop_concurrency(),
        ),
        patch(
            "sapphire_flow.services.model_registry.discover_models",
            return_value=fake_discovered,
        ),
        patch("prefect.runtime.flow_run", fake_flow_run),
        patch(
            "sapphire_flow.flows.onboard_model._validate_compatibility_task",
            return_value=compat_report,
        ),
        patch(
            "sapphire_flow.flows.onboard_model._smoke_test_model_task",
            side_effect=smoke_side_effect,
        ),
        patch(
            "sapphire_flow.flows.onboard_model._assemble_onboarding_data_task",
            return_value=MagicMock(),
        ),
        patch(
            "sapphire_flow.flows.onboard_model._train_onboarding_model_task",
            **train_kwargs,
        ),
        patch(
            "sapphire_flow.flows.onboard_model._store_onboarding_artifact_task",
            **store_kwargs,
        ),
        patch(
            "sapphire_flow.flows.onboard_model.run_hindcast_flow",
            return_value=[],
        ),
        patch(
            "sapphire_flow.flows.onboard_model.compute_skills_task",
        ) as mock_skills,
        patch(
            "sapphire_flow.flows.onboard_model._evaluate_skill_gate_task",
            return_value=gate,
        ),
        patch(
            "sapphire_flow.flows.onboard_model._promote_artifact_task"
        ) as mock_promote,
        patch(
            "sapphire_flow.flows.onboard_model._create_assignment_task"
        ) as mock_assign,
    ):
        mock_skills.map.return_value = []

        result = onboard_model_flow.fn(
            model_id=model_id,
            station_ids=[str(sid)],
            period_start="2023-01-01T00:00:00+00:00",
            period_end="2025-01-01T00:00:00+00:00",
            clock=_fixed_clock,
            rng=random.Random(0),
            **stores,
        )

    return result, mock_promote, mock_assign


class TestHappyPath:
    def test_model_promoted_and_assignment_created(self) -> None:
        sid = StationId(_uuid())
        artifact_id = ArtifactId(_uuid())
        stores = _make_stores(station_id=sid)

        result, mock_promote, mock_assign = _run_flow(sid, artifact_id, stores)

        assert result.promoted_count() == 1
        assert result.failed_count() == 0
        assert result.skipped_count() == 0
        assert len(result.units) == 1
        assert result.units[0].outcome == OnboardingOutcome.PROMOTED
        mock_promote.assert_called_once()
        mock_assign.assert_called_once()

    def test_lineage_recorded_after_store_before_skill_gate(self) -> None:
        """Plan 120 Task 2D: onboarding lineage is written right after the
        artifact is stored, regardless of promotion (unlike the training
        path, this fires even though `_promote_artifact_task` is a separate,
        later, skill-gated step)."""
        sid = StationId(_uuid())
        artifact_id = ArtifactId(_uuid())
        stores = _make_stores(station_id=sid)

        _run_flow(sid, artifact_id, stores)

        lineage_writer = stores["lineage_writer"]
        assert len(lineage_writer.calls) == 1
        recorded_artifact_id, recorded_station_ids = lineage_writer.calls[0]
        assert recorded_artifact_id == artifact_id
        assert recorded_station_ids == (sid,)

    def test_omitted_assignment_priority_uses_canonical_fallback_priority(self) -> None:
        sid = StationId(_uuid())
        artifact_id = ArtifactId(_uuid())
        stores = _make_stores(station_id=sid)
        stores["deployment_config"] = make_deployment_config(model_priorities={})

        result, _, mock_assign = _run_flow(
            sid,
            artifact_id,
            stores,
            model_id=str(CLIMATOLOGY_FALLBACK_MODEL_ID),
        )

        assert result.promoted_count() == 1
        assert mock_assign.call_args.kwargs["assignment_priority"] == 100

    def test_model_not_found_raises_value_error(self) -> None:
        stores = _make_stores()

        with (
            patch(
                "sapphire_flow.flows.onboard_model.concurrency",
                side_effect=lambda *a, **kw: _noop_concurrency(),
            ),
            patch(
                "sapphire_flow.services.model_registry.discover_models",
                return_value={},
            ),
            patch("prefect.runtime.flow_run", MagicMock(id=uuid4())),
            pytest.raises(ValueError, match="not found in discovered models"),
        ):
            onboard_model_flow.fn(
                model_id="nonexistent_model",
                period_start="2023-01-01T00:00:00+00:00",
                period_end="2025-01-01T00:00:00+00:00",
                clock=_fixed_clock,
                **stores,
            )


class TestCompatibilityCheck:
    def test_incompatible_model_skipped_for_station(self) -> None:
        sid = StationId(_uuid())
        artifact_id = ArtifactId(_uuid())
        stores = _make_stores(station_id=sid)

        result, mock_promote, mock_assign = _run_flow(
            sid, artifact_id, stores, compat=_compat_fail()
        )

        assert result.promoted_count() == 0
        assert result.skipped_count() == 1
        assert result.units[0].outcome == OnboardingOutcome.SKIPPED_COMPAT
        assert result.units[0].artifact_id is None
        mock_promote.assert_not_called()
        mock_assign.assert_not_called()


class TestSmokeTest:
    def test_failed_smoke_test_returns_failed_outcome(self) -> None:
        sid = StationId(_uuid())
        artifact_id = ArtifactId(_uuid())
        stores = _make_stores(station_id=sid)

        result, mock_promote, mock_assign = _run_flow(
            sid,
            artifact_id,
            stores,
            smoke_side_effect=ModelSmokeTestError("under operational floor"),
        )

        assert result.failed_count() == 1
        assert result.units[0].outcome == OnboardingOutcome.FAILED_SMOKE_TEST
        assert result.units[0].artifact_id is None
        assert result.units[0].error == "under operational floor"
        mock_promote.assert_not_called()
        mock_assign.assert_not_called()


class TestTraining:
    @pytest.mark.parametrize(
        "first_outcome",
        [
            OnboardingOutcome.FAILED_TRAINING,
            OnboardingOutcome.SKIPPED_NO_DATA,
            OnboardingOutcome.GATE_REJECTED,
            OnboardingOutcome.SKIPPED_INSUFFICIENT_EVAL,
        ],
    )
    def test_station_shortfall_does_not_block_next_station(
        self, monkeypatch: pytest.MonkeyPatch, first_outcome: OnboardingOutcome
    ) -> None:
        import sapphire_flow.flows.onboard_model as onboarding

        class FirstTrainingFails(FakeStationForecastModel):
            training_calls = 0

            def train(self, data: object, params: object, rng: random.Random) -> bytes:
                self.training_calls += 1
                if (
                    self.training_calls == 1
                    and first_outcome is OnboardingOutcome.FAILED_TRAINING
                ):
                    raise ValueError("insufficient station training data")
                return b"fake_artifact"

        failed_sid, successful_sid = StationId(_uuid()), StationId(_uuid())
        model_id = ModelId(_MODEL_ID)
        stores = _make_stores(station_id=failed_sid)
        stores["station_store"].store_station(
            make_station_config(station_id=successful_sid)
        )
        units = tuple(
            make_training_unit(model_id=model_id, station_id=sid)
            for sid in (failed_sid, successful_sid)
        )
        # Exercise the real training, storage, promotion and assignment bodies;
        # Prefect scheduling and evaluation are outside this control-flow test.
        for name in (
            "_train_onboarding_model_task",
            "_store_onboarding_artifact_task",
            "_record_onboarding_lineage_task",
            "_promote_artifact_task",
            "_create_assignment_task",
        ):
            monkeypatch.setattr(onboarding, name, getattr(onboarding, name).fn)
        hindcast = MagicMock(return_value=[])
        skills = MagicMock()
        skills.map.return_value = []
        monkeypatch.setattr(onboarding, "run_hindcast_flow", hindcast)
        monkeypatch.setattr(onboarding, "compute_skills_task", skills)
        gate_calls = 0

        def evaluate_gate(*, artifact_id: ArtifactId, **kwargs: object) -> MagicMock:
            nonlocal gate_calls
            gate_calls += 1
            if gate_calls == 1 and first_outcome in {
                OnboardingOutcome.GATE_REJECTED,
                OnboardingOutcome.SKIPPED_INSUFFICIENT_EVAL,
            }:
                gate = _failing_skill_gate(artifact_id)
                if first_outcome is OnboardingOutcome.SKIPPED_INSUFFICIENT_EVAL:
                    gate.metric_scores = ()
                return gate
            return _passing_skill_gate(artifact_id)

        with (
            structlog.testing.capture_logs() as logs,
            patch.object(onboarding, "concurrency", return_value=_noop_concurrency()),
            patch(
                "sapphire_flow.services.model_registry.discover_models",
                return_value={model_id: FirstTrainingFails()},
            ),
            patch("prefect.runtime.flow_run", MagicMock(id=uuid4())),
            patch.object(
                onboarding, "_determine_onboarding_scope_task", return_value=units
            ),
            patch.object(
                onboarding, "_validate_compatibility_task", return_value=_compat_ok()
            ),
            patch.object(onboarding, "_smoke_test_model_task"),
            patch.object(
                onboarding,
                "_assemble_onboarding_data_task",
                side_effect=[
                    None
                    if first_outcome is OnboardingOutcome.SKIPPED_NO_DATA
                    else MagicMock(),
                    MagicMock(),
                ],
            ),
            patch.object(
                onboarding,
                "_evaluate_skill_gate_task",
                side_effect=evaluate_gate,
            ),
        ):
            result = onboard_model_flow.fn(
                model_id=_MODEL_ID,
                station_ids=[str(failed_sid), str(successful_sid)],
                clock=_fixed_clock,
                rng=random.Random(0),
                **stores,
            )

        failed, successful = result.units
        assert failed.outcome is first_outcome
        if first_outcome is OnboardingOutcome.FAILED_TRAINING:
            assert failed.error == "insufficient station training data"
        evaluated = first_outcome in {
            OnboardingOutcome.GATE_REJECTED,
            OnboardingOutcome.SKIPPED_INSUFFICIENT_EVAL,
        }
        training_artifacts = stores["artifact_store"].fetch_artifacts_by_status(
            model_id, ModelArtifactStatus.TRAINING
        )
        assert training_artifacts == ([failed.artifact_id] if evaluated else [])
        assert (failed.artifact_id is not None) == evaluated
        assert successful.outcome is OnboardingOutcome.PROMOTED
        active = stores["artifact_store"].fetch_artifacts_by_status(
            model_id, ModelArtifactStatus.ACTIVE
        )
        assert active == [successful.artifact_id]
        assert (
            stores["artifact_store"].fetch_artifact_record(active[0]).station_id
            == successful_sid
        )
        assert [call.kwargs["station_id"] for call in hindcast.call_args_list] == (
            [failed_sid, successful_sid] if evaluated else [successful_sid]
        )
        assert stores["station_store"].fetch_model_assignments(failed_sid) == []
        assignments = stores["station_store"].fetch_model_assignments(successful_sid)
        assert len(assignments) == 1
        assert assignments[0].model_id == model_id
        summaries = [e for e in logs if e["event"] == "model.onboarding_unit_result"]
        assert [
            (e["station_id"], e["outcome"], e["artifact_id"]) for e in summaries
        ] == [
            (
                str(failed_sid),
                first_outcome.value,
                str(failed.artifact_id) if evaluated else None,
            ),
            (str(successful_sid), "promoted", str(successful.artifact_id)),
        ]
        assert all(
            e["model_id"] == _MODEL_ID and e["group_id"] is None for e in summaries
        )
        total = next(e for e in logs if e["event"] == "model.onboarding_completed")
        assert (
            total["promoted_count"],
            total["failed_count"],
            total["skipped_count"],
            total["gate_rejected_count"],
        ) == (
            1,
            int(first_outcome is OnboardingOutcome.FAILED_TRAINING),
            int(
                first_outcome
                in {
                    OnboardingOutcome.SKIPPED_NO_DATA,
                    OnboardingOutcome.SKIPPED_INSUFFICIENT_EVAL,
                }
            ),
            int(first_outcome is OnboardingOutcome.GATE_REJECTED),
        )

    def test_failed_training_returns_failed_outcome(self) -> None:
        # Plan 130 Part B: a raise during training (the reanalysis-tail
        # missing-value crash class, or the existing insufficient-data
        # ValueError) must be recorded as FAILED_TRAINING and onboarding must
        # continue — never propagate out of onboard_model_flow.
        #
        # Soundness: fails RED against the current flow (no try/except around
        # `_train_onboarding_model_task`) — the raise propagates out of
        # `onboard_model_flow.fn` and this call itself raises instead of
        # returning a result.
        sid = StationId(_uuid())
        artifact_id = ArtifactId(_uuid())
        stores = _make_stores(station_id=sid)

        result, mock_promote, mock_assign = _run_flow(
            sid,
            artifact_id,
            stores,
            train_side_effect=ValueError("simulated training failure (Plan 130)"),
        )

        assert result.failed_count() == 1
        assert result.units[0].outcome == OnboardingOutcome.FAILED_TRAINING
        assert result.units[0].artifact_id is None
        assert result.units[0].error == "simulated training failure (Plan 130)"
        mock_promote.assert_not_called()
        mock_assign.assert_not_called()

    def test_store_artifact_failure_propagates_out_of_flow(self) -> None:
        # A store outage or SHA-256 integrity mismatch is a system-level
        # failure, NOT a per-unit anticipated training condition — it must
        # still abort the whole run loudly, never be downgraded to
        # FAILED_TRAINING. This is deliberately NOT covered by the training
        # try/except (that guard wraps ONLY `_train_onboarding_model_task`).
        #
        # Soundness: fails RED if the training try/except is widened to also
        # catch `_store_onboarding_artifact_task` — the raise would then be
        # swallowed and `result.units[0].outcome` would read FAILED_TRAINING
        # instead of the exception propagating.
        sid = StationId(_uuid())
        artifact_id = ArtifactId(_uuid())
        stores = _make_stores(station_id=sid)

        with (
            structlog.testing.capture_logs() as logs,
            pytest.raises(ValueError, match="SHA-256 mismatch"),
        ):
            _run_flow(
                sid,
                artifact_id,
                stores,
                store_side_effect=ValueError(
                    "SHA-256 mismatch for artifact simulated-store-failure"
                ),
            )

        assert not any(
            e["event"] in {"model.onboarding_unit_result", "model.onboarding_completed"}
            for e in logs
        )


class TestSkillGate:
    def test_skill_gate_rejection_leaves_artifact_unpromoted(self) -> None:
        sid = StationId(_uuid())
        artifact_id = ArtifactId(_uuid())
        stores = _make_stores(station_id=sid)

        result, mock_promote, mock_assign = _run_flow(
            sid,
            artifact_id,
            stores,
            skill_gate=_failing_skill_gate(artifact_id),
        )

        assert result.gate_rejected_count() == 1
        assert result.promoted_count() == 0
        assert result.units[0].outcome == OnboardingOutcome.GATE_REJECTED
        mock_promote.assert_not_called()
        mock_assign.assert_not_called()


class TestIdempotency:
    def test_already_assigned_model_does_not_duplicate_assignment(self) -> None:
        sid = StationId(_uuid())
        artifact_id = ArtifactId(_uuid())
        stores = _make_stores(station_id=sid)

        result1, _, mock_assign1 = _run_flow(sid, artifact_id, stores)
        result2, _, mock_assign2 = _run_flow(sid, artifact_id, stores)

        assert result1.promoted_count() == 1
        assert result2.promoted_count() == 1
        mock_assign1.assert_called_once()
        mock_assign2.assert_called_once()


class TestStructuredLogging:
    @pytest.mark.parametrize("scope", ["station", "group", "empty"])
    def test_refused_or_empty_run_never_reports_activation(self, scope: str) -> None:
        sid = StationId(_uuid())
        gid = StationGroupId(_uuid())
        unit = (
            make_training_unit(
                model_id=ModelId(_MODEL_ID),
                station_id=sid if scope == "station" else None,
                group_id=gid if scope == "group" else None,
            )
            if scope != "empty"
            else None
        )
        with (
            structlog.testing.capture_logs() as logs,
            patch(
                "sapphire_flow.flows.onboard_model._determine_onboarding_scope_task",
                return_value=() if unit is None else (unit,),
            ),
        ):
            result, promote, assign = _run_flow(
                sid, ArtifactId(_uuid()), _make_stores(sid), compat=_compat_fail()
            )
        promote.assert_not_called()
        assign.assert_not_called()
        assert result.promoted_count() == 0
        summaries = [e for e in logs if e["event"] == "model.onboarding_unit_result"]
        assert len(summaries) == (0 if scope == "empty" else 1)
        if summaries:
            assert summaries[0]["outcome"] == "skipped_compat"
            assert summaries[0]["artifact_id"] is None
            assert summaries[0]["station_id"] == (
                str(sid) if scope == "station" else None
            )
            assert summaries[0]["group_id"] == (str(gid) if scope == "group" else None)
        total = next(e for e in logs if e["event"] == "model.onboarding_completed")
        assert (
            total["promoted_count"]
            == total["failed_count"]
            == total["gate_rejected_count"]
            == 0
        )
        assert total["skipped_count"] == len(summaries)
        assert not any(e["event"] == "model.onboarding_unit_completed" for e in logs)

    def test_skill_gate_completed_warning_emitted_when_failed(self) -> None:
        sid = StationId(_uuid())
        artifact_id = ArtifactId(_uuid())
        stores = _make_stores(station_id=sid)
        fake_model = FakeStationForecastModel()
        fake_discovered = {ModelId(_MODEL_ID): fake_model}
        fake_flow_run = MagicMock()
        fake_flow_run.id = uuid4()
        gate = _failing_skill_gate(artifact_id)

        with (
            structlog.testing.capture_logs() as cap_logs,
            patch(
                "sapphire_flow.flows.onboard_model.concurrency",
                side_effect=lambda *a, **kw: _noop_concurrency(),
            ),
            patch(
                "sapphire_flow.services.model_registry.discover_models",
                return_value=fake_discovered,
            ),
            patch("prefect.runtime.flow_run", fake_flow_run),
            patch(
                "sapphire_flow.flows.onboard_model._validate_compatibility_task",
                return_value=_compat_ok(),
            ),
            patch("sapphire_flow.flows.onboard_model._smoke_test_model_task"),
            patch(
                "sapphire_flow.flows.onboard_model._assemble_onboarding_data_task",
                return_value=MagicMock(),
            ),
            patch(
                "sapphire_flow.flows.onboard_model._train_onboarding_model_task",
                return_value=b"fake_artifact",
            ),
            patch(
                "sapphire_flow.flows.onboard_model._store_onboarding_artifact_task",
                return_value=artifact_id,
            ),
            patch(
                "sapphire_flow.flows.onboard_model.run_hindcast_flow",
                return_value=[],
            ),
            patch(
                "sapphire_flow.flows.onboard_model.compute_skills_task",
            ) as mock_skills,
            patch(
                "sapphire_flow.flows.onboard_model._evaluate_skill_gate_task",
                return_value=gate,
            ),
            patch("sapphire_flow.flows.onboard_model._promote_artifact_task"),
            patch("sapphire_flow.flows.onboard_model._create_assignment_task"),
        ):
            mock_skills.map.return_value = []

            onboard_model_flow.fn(
                model_id=_MODEL_ID,
                station_ids=[str(sid)],
                period_start="2023-01-01T00:00:00+00:00",
                period_end="2025-01-01T00:00:00+00:00",
                clock=_fixed_clock,
                rng=random.Random(0),
                **stores,
            )

        gate_logs = [
            e for e in cap_logs if e.get("event") == "model.skill_gate_completed"
        ]
        assert gate_logs, "Expected model.skill_gate_completed log entry"
        warning_logs = [e for e in gate_logs if e.get("log_level") == "warning"]
        assert warning_logs, "Expected model.skill_gate_completed at WARNING level"
        assert warning_logs[0].get("passed") is False


class TestBootstrapPath:
    def test_bootstrap_resolves_stores_when_none(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stores_dict = {
            "model_store": MagicMock(),
            "station_store": MagicMock(),
            "group_store": MagicMock(),
            "obs_store": MagicMock(),
            "basin_store": MagicMock(),
            "artifact_store": MagicMock(),
            "hindcast_store": MagicMock(),
            "skill_store": MagicMock(),
            "flow_regime_store": MagicMock(),
            "parameter_store": MagicMock(),
            "forcing_store": MagicMock(),
            "lineage_writer": MagicMock(),
        }
        captured: dict[str, object] = {}

        def fake_setup(url: str) -> tuple[object, dict]:
            captured["url"] = url
            return (MagicMock(), stores_dict)

        monkeypatch.setenv("DATABASE_URL", "sqlite://")
        monkeypatch.setattr(
            "sapphire_flow.flows._db.setup_production_stores", fake_setup
        )
        monkeypatch.setattr(
            "sapphire_flow.services.model_registry.discover_models",
            lambda **_: {ModelId(_MODEL_ID): FakeStationForecastModel()},
        )

        # Spy on the real select_reanalysis_source (Plan 115a §6 single
        # factory) so we can prove the bootstrapped forcing_store actually
        # flows into a real reanalysis source, rather than the flow merely
        # tolerating a missing "forcing_store" key.
        from sapphire_flow.adapters.hybrid_reanalysis_factories import (
            select_reanalysis_source as real_select_reanalysis_source,
        )

        reanalysis_calls: list[dict[str, object]] = []

        def spy_select_reanalysis_source(
            *, forcing_store: object, mode: object
        ) -> object:
            source = real_select_reanalysis_source(
                forcing_store=forcing_store,
                mode=mode,  # type: ignore[arg-type]
            )
            reanalysis_calls.append({"forcing_store": forcing_store, "source": source})
            return source

        monkeypatch.setattr(
            "sapphire_flow.adapters.hybrid_reanalysis_factories.select_reanalysis_source",
            spy_select_reanalysis_source,
        )

        with (
            patch(
                "sapphire_flow.flows.onboard_model.concurrency",
                side_effect=lambda *a, **kw: _noop_concurrency(),
            ),
            patch("prefect.runtime.flow_run", MagicMock(id=uuid4())),
            patch(
                "sapphire_flow.flows.onboard_model._determine_onboarding_scope_task",
                return_value=[],
            ),
            patch("sapphire_flow.flows.onboard_model.register_models") as mock_register,
        ):
            onboard_model_flow.fn(
                model_id=_MODEL_ID,
                period_start="2023-01-01T00:00:00+00:00",
                period_end="2025-01-01T00:00:00+00:00",
                clock=_fixed_clock,
                rng=random.Random(0),
            )

        assert captured["url"] == "sqlite://"
        # register_models was called with the bootstrapped model_store
        assert mock_register.called
        args, _ = mock_register.call_args
        assert args[1] is stores_dict["model_store"]

        # The bootstrap path wired the bootstrapped forcing_store into a real
        # reanalysis source via select_reanalysis_source (Plan 115a §6). The
        # default DeploymentConfig.reanalysis_source is "hybrid" (Plan 115b4
        # §5D), so the default (unconfigured) mode resolves to
        # HybridForcingSource, not StoreBackedReanalysisSource.
        assert len(reanalysis_calls) == 1
        assert reanalysis_calls[0]["forcing_store"] is stores_dict["forcing_store"]
        from sapphire_flow.adapters.hybrid_reanalysis import HybridForcingSource

        assert isinstance(reanalysis_calls[0]["source"], HybridForcingSource)
