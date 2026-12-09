from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta
from typing import TYPE_CHECKING, cast

import pytest

from sapphire_flow.exceptions import InsufficientDataError
from sapphire_flow.services.provisional_hindcast import ProvisionalHindcastInputs
from sapphire_flow.store.provisional_hindcast_codec import parse_provisional_hindcast
from sapphire_flow.types.enums import AggregationMethod
from sapphire_flow.types.forecast_period import ForecastPeriodDefinition
from sapphire_flow.types.ids import ModelId, StationId
from sapphire_flow.types.rating_reconciliation import RatingWindowRead
from sapphire_flow.types.skill_evaluation import EvaluationKnowledge
from sapphire_flow.types.time_grid import PeriodLabel, TimeGrid
from tests.unit.services.test_rating_inputs import NOW, inputs, samples

if TYPE_CHECKING:
    import polars as pl

    from sapphire_flow.config.dhm import DhmConfig
    from sapphire_flow.config.provisional_rating import NativeRatingBinding
    from sapphire_flow.services.rating_inputs import NativeRatingInputs
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ensemble import ForecastEnsemble
    from sapphire_flow.types.provisional_hindcast import ProvisionalHindcastEvidence
    from sapphire_flow.types.rating_derived import RatingDerivedDischarge

PERIOD = ForecastPeriodDefinition(
    grid=TimeGrid(step=timedelta(days=1), phase=timedelta(hours=18)),
    label=PeriodLabel.START,
    aggregation=AggregationMethod.MEAN,
)
ISSUE = NOW + timedelta(days=1)
RECONSTRUCTED = NOW + timedelta(days=3)


@dataclass(frozen=True)
class NativeReader:
    rows: tuple[RatingDerivedDischarge, ...]
    available: UtcDatetime | None

    def binding(self, station_id: StationId, model_id: ModelId) -> NativeRatingBinding:
        from sapphire_flow.config.provisional_rating import NativeRatingBinding

        _, _, _, reference = inputs()
        return NativeRatingBinding(
            tenant_id=reference.tenant_id,
            station_id=station_id,
            station_code="fixture",
            model_ids=frozenset({model_id}),
            reference=reference,
            custody_start=None,
            custody_end=None,
            custody_reference=None,
            reconciliation_days=3,
        )

    def read_window(
        self,
        station_id: StationId,
        model_id: ModelId,
        *,
        start: UtcDatetime,
        end: UtcDatetime,
        at: UtcDatetime,
    ) -> RatingWindowRead:
        del station_id, model_id, at
        return RatingWindowRead(
            start=start,
            end=end,
            records=self.rows,
            held=(),
            source_count=len(self.rows),
            source_availability=tuple(
                (row.fingerprint, self.available) for row in self.rows
            )
            if self.available is not None
            else (),
        )


def configured(
    knowledge: EvaluationKnowledge,
    *,
    recorded: UtcDatetime = RECONSTRUCTED,
    available: UtcDatetime | None = NOW + timedelta(hours=3),
) -> ProvisionalHindcastInputs:
    rows = tuple(replace(row, recorded_at=recorded) for row in samples())
    return ProvisionalHindcastInputs(
        native=cast("NativeRatingInputs", NativeReader(rows, available)),
        knowledge=knowledge,
        reconstruction_time=RECONSTRUCTED,
    )


def run(
    reader: ProvisionalHindcastInputs,
) -> tuple[pl.DataFrame, ProvisionalHindcastEvidence]:
    return reader.for_issue(
        cast("NativeReader", reader.native).rows[0].station_id,
        ModelId("persistence_daily_grid"),
        start=NOW - timedelta(hours=6),
        issue=ISSUE,
        period=PERIOD,
    )


class TestProvisionalHindcastInputs:
    def test_revised_rating_retains_both_clocks_and_original_labels(self) -> None:
        frame, evidence = run(configured(EvaluationKnowledge.REVISED_RATING))
        assert frame["timestamp"].to_list() == [NOW - timedelta(hours=6)]
        assert frame["discharge"].to_list() == [20.0]
        assert evidence.issue_time == ISSUE
        assert evidence.knowledge_time == RECONSTRUCTED
        assert {row.conversion_recorded_at for row in evidence.samples} == {
            RECONSTRUCTED
        }
        assert evidence.aggregation.rating_input.days[0].available_at == RECONSTRUCTED
        assert parse_provisional_hindcast(evidence.content) == evidence
        assert frame["available_at_us:discharge"][0] == int(
            (NOW + timedelta(hours=18)).timestamp() * 1_000_000
        )

    def test_strict_as_of_never_accepts_later_conversion(self) -> None:
        with pytest.raises(InsufficientDataError, match="no provisional discharge"):
            run(configured(EvaluationKnowledge.STRICT_AS_OF))

    def test_strict_as_of_uses_actual_conversion_availability(self) -> None:
        frame, evidence = run(
            configured(
                EvaluationKnowledge.STRICT_AS_OF,
                recorded=NOW + timedelta(hours=20),
            )
        )
        assert evidence.knowledge_time == ISSUE
        assert frame["available_at_us:discharge"][0] == int(
            (NOW + timedelta(hours=20)).timestamp() * 1_000_000
        )

    def test_revised_rating_still_rejects_future_source_version(self) -> None:
        with pytest.raises(InsufficientDataError, match="no provisional discharge"):
            run(configured(EvaluationKnowledge.REVISED_RATING, available=RECONSTRUCTED))

    def test_unknown_availability_is_not_inferred_from_measurement_time(
        self,
    ) -> None:
        with pytest.raises(InsufficientDataError, match="source-version availability"):
            run(configured(EvaluationKnowledge.REVISED_RATING, available=None))


def test_real_persistence_retains_provisional_lineage_and_isolation() -> None:
    from random import Random
    from uuid import uuid4

    from sapphire_flow.models.persistence_daily_grid import (
        DailyPersistenceArtifact,
        daily_grid_persistence,
    )
    from sapphire_flow.services.hindcast import run_station_hindcast
    from sapphire_flow.types.hindcast_inputs import HistoricalSourcePeriod
    from sapphire_flow.types.ids import PERSISTENCE_DAILY_GRID_MODEL_ID, ArtifactId
    from sapphire_flow.types.skill_evaluation import EvaluationInputPurpose
    from tests.conftest import make_station_config
    from tests.fakes.fake_adapters import FakeWeatherReanalysisSource
    from tests.fakes.fake_stores import (
        FakeBasinStore,
        FakeHindcastStore,
        FakeObservationStore,
        FakeStationStore,
    )

    provisional = configured(EvaluationKnowledge.REVISED_RATING)
    sid = cast("NativeReader", provisional.native).rows[0].station_id
    stations = FakeStationStore()
    stations.store_station(make_station_config(station_id=sid))
    hindcasts = FakeHindcastStore()
    source = HistoricalSourcePeriod(
        station_id=sid,
        source="native_rating",
        parameter="discharge",
        period=PERIOD,
        evidence="fixture native sample-first period support",
    )
    results = run_station_hindcast(
        model=daily_grid_persistence(),
        artifact=DailyPersistenceArtifact(),
        station_id=sid,
        model_id=PERSISTENCE_DAILY_GRID_MODEL_ID,
        artifact_id=ArtifactId(uuid4()),
        period_start=ISSUE,
        period_end=ISSUE + timedelta(days=1),
        time_step=timedelta(days=1),
        forcing_source=FakeWeatherReanalysisSource(),
        obs_store=FakeObservationStore(),
        hindcast_store=hindcasts,
        station_store=stations,
        basin_store=FakeBasinStore(),
        clock=lambda: RECONSTRUCTED,
        rng=Random(1),
        hindcast_run_id=uuid4(),
        source_periods=(source,),
        provisional_inputs=provisional,
    )
    assert all(result.success for result in results), results
    assert (
        hindcasts.fetch_hindcasts(
            sid, PERSISTENCE_DAILY_GRID_MODEL_ID, ISSUE, RECONSTRUCTED
        )
        == []
    )
    stored = hindcasts.fetch_hindcasts(
        sid,
        PERSISTENCE_DAILY_GRID_MODEL_ID,
        ISSUE,
        RECONSTRUCTED,
        input_purpose=EvaluationInputPurpose.PROVISIONAL,
    )
    assert len(stored) == 1
    assert stored[0].provisional_evidence is not None
    assert stored[0].ensemble.forecast_horizon_steps == 10
    assert min(stored[0].ensemble.values["valid_time"]) == ISSUE - timedelta(hours=6)


@pytest.mark.parametrize("native_step", [timedelta(days=1), timedelta(hours=12)])
def test_dated_replay_keeps_accepted_period_and_qualifies_preliminary_gap(
    native_step: timedelta,
) -> None:
    import polars as pl

    from sapphire_flow.config.dhm import DhmConfig
    from sapphire_flow.services.rating_inputs import NativeRatingInputs

    [sample] = [replace(samples()[0], recorded_at=RECONSTRUCTED)]
    model = ModelId("fixture")
    binding = replace(
        NativeReader((sample,), NOW).binding(sample.station_id, model),
        dated_selection=True,
        native_level_step=native_step,
    )
    calls: list[tuple[UtcDatetime, UtcDatetime]] = []

    class Reader:
        def read_current_window(
            self,
            binding: NativeRatingBinding,
            dhm: DhmConfig,
            *,
            start: UtcDatetime,
            end: UtcDatetime,
            at: UtcDatetime,
        ) -> RatingWindowRead:
            calls.append((start, end))
            records = (sample,) if start <= sample.timestamp < end else ()
            return RatingWindowRead(
                start=start,
                end=end,
                records=records,
                held=(),
                source_count=len(records),
                source_availability=((sample.fingerprint, NOW),) if records else (),
            )

        def read_current(
            self,
            binding: NativeRatingBinding,
            dhm: DhmConfig,
            *,
            start: UtcDatetime,
            end: UtcDatetime,
            at: UtcDatetime,
        ) -> tuple[RatingDerivedDischarge, ...]:
            return self.read_current_window(
                binding, dhm, start=start, end=end, at=at
            ).records

    provisional = ProvisionalHindcastInputs(
        native=NativeRatingInputs(
            reader=Reader(),
            bindings=(binding,),
            dhm=DhmConfig(
                endpoint="https://example.invalid/provider",
                bindings=(),
                max_requests_per_batch=1,
                max_bytes_per_batch=1000,
                max_batch_seconds=30,
            ),
        ),
        knowledge=EvaluationKnowledge.REVISED_RATING,
        reconstruction_time=RECONSTRUCTED,
    )
    start = NOW - timedelta(days=1)
    accepted_at = int(NOW.timestamp() * 1_000_000)
    measured = pl.DataFrame(
        {
            "timestamp": [start, NOW],
            "discharge": [51.0, None],
            "available_at_us:discharge": [accepted_at, None],
        }
    )
    result, evidence = provisional.for_issue(
        sample.station_id,
        model,
        start=start,
        issue=ISSUE,
        period=replace(
            PERIOD, grid=TimeGrid(step=timedelta(days=1), phase=timedelta(0))
        ),
        accepted=measured,
    )
    assert calls and all(lo >= NOW for lo, _ in calls)
    assert result["discharge"][0] == 51.0
    assert result["available_at_us:discharge"][0] == accepted_at
    if native_step == timedelta(days=1):
        assert result["discharge"][1] == sample.discharge
        assert result["available_at_us:discharge"][1] == int(
            ISSUE.timestamp() * 1_000_000
        )
        assert evidence is not None and {
            item.fingerprint for item in evidence.samples
        } == {sample.fingerprint}
    else:
        assert result["discharge"][1] is None
        assert evidence is None


def test_native_reference_scores_without_ordinary_discharge() -> None:
    from uuid import uuid4

    import polars as pl

    from sapphire_flow.flows.compute_skills import compute_skills_task
    from sapphire_flow.types.hindcast_inputs import HistoricalAvailabilityPolicy
    from sapphire_flow.types.skill_evaluation import (
        EvaluationInputPurpose,
        EvaluationReference,
        ReferenceSupport,
        SkillEvaluation,
    )
    from tests.conftest import make_deployment_config
    from tests.fakes.fake_stores import (
        FakeHindcastStore,
        FakeObservationStore,
        FakeSkillStore,
    )
    from tests.unit.services.test_hindcast_verification import _hindcast

    reader = configured(EvaluationKnowledge.REVISED_RATING)
    sid = cast("NativeReader", reader.native).rows[0].station_id
    original = _hindcast()
    issue = NOW
    hindcast = replace(
        original,
        station_id=sid,
        hindcast_step=issue,
        source_periods=tuple(
            replace(source, station_id=sid) for source in original.source_periods
        ),
        input_availability_policy=HistoricalAvailabilityPolicy.RETROSPECTIVE_CLOSURE,
        ensemble=replace(
            original.ensemble,
            station_id=sid,
            issued_at=issue,
            values=pl.DataFrame(
                {
                    "valid_time": [NOW - timedelta(hours=6)],
                    "member_id": [0],
                    "value": [10.0],
                }
            ),
        ),
    )
    hindcasts, skills = FakeHindcastStore(), FakeSkillStore()
    hindcasts.store_hindcast(hindcast)
    evaluation = SkillEvaluation(
        start=NOW - timedelta(hours=6),
        end=NOW + timedelta(hours=18),
        reference=EvaluationReference.PROVISIONAL,
        input_purpose=EvaluationInputPurpose.ORDINARY,
        knowledge=EvaluationKnowledge.RETROSPECTIVE_CLOSURE,
        support=ReferenceSupport.NATIVE_AGGREGATE,
        reference_knowledge=EvaluationKnowledge.STRICT_AS_OF,
        reference_time=RECONSTRUCTED,
    )
    scores, _ = compute_skills_task.fn(
        station_id=sid,
        model_id=hindcast.model_id,
        artifact_id=hindcast.model_artifact_id,
        parameter="discharge",
        hindcast_run_id=hindcast.hindcast_run_id,
        hindcast_store=hindcasts,
        obs_store=FakeObservationStore(),
        skill_store=skills,
        deployment_config=make_deployment_config(enable_skill_generations=True),
        clock=lambda: RECONSTRUCTED,
        generation_id=uuid4(),
        evaluation=evaluation,
        rating_inputs=reader.native,
        rating_reference_time=RECONSTRUCTED,
    )
    assert scores
    assert all(score.evaluation_context.evaluation == evaluation for score in scores)
    assert {score.generation_id for score in scores} != {None}


def test_revised_input_evidence_rejects_unclosed_historical_period() -> None:
    _, evidence = run(configured(EvaluationKnowledge.REVISED_RATING))
    with pytest.raises(ValueError, match="not closed at issue"):
        replace(evidence, issue_time=NOW + timedelta(hours=4))


def test_provisional_reference_requires_aggregation_period() -> None:
    from sapphire_flow.types.provisional_hindcast import ProvisionalReference

    _, evidence = run(configured(EvaluationKnowledge.REVISED_RATING))
    with pytest.raises(ValueError, match="period differs"):
        ProvisionalReference(
            station_id=evidence.station_id,
            period=replace(PERIOD, aggregation=AggregationMethod.MAX),
            values=((NOW - timedelta(hours=6), 20.0),),
            evidence=evidence,
        )


@pytest.mark.parametrize("available", [None, RECONSTRUCTED])
def test_explicit_closure_retains_late_or_unknown_registration(
    available: UtcDatetime | None,
) -> None:
    from sapphire_flow.types.hindcast_inputs import HistoricalAvailabilityPolicy

    reader = replace(
        configured(EvaluationKnowledge.REVISED_RATING, available=available),
        source_availability=HistoricalAvailabilityPolicy.RETROSPECTIVE_CLOSURE,
    )
    frame, evidence = run(reader)
    assert frame["discharge"].to_list() == [20.0]
    assert {sample.source_registered_at for sample in evidence.samples} == {available}
    assert {sample.source_available_at for sample in evidence.samples} == {
        NOW + timedelta(hours=18)
    }
    assert {sample.conversion_recorded_at for sample in evidence.samples} == {
        RECONSTRUCTED
    }
    assert (
        evidence.source_availability
        is HistoricalAvailabilityPolicy.RETROSPECTIVE_CLOSURE
    )
    assert parse_provisional_hindcast(evidence.content) == evidence


def test_closure_does_not_relax_strict_rating_knowledge() -> None:
    from sapphire_flow.types.hindcast_inputs import HistoricalAvailabilityPolicy

    reader = replace(
        configured(EvaluationKnowledge.STRICT_AS_OF, available=RECONSTRUCTED),
        source_availability=HistoricalAvailabilityPolicy.RETROSPECTIVE_CLOSURE,
    )
    with pytest.raises(InsufficientDataError, match="no provisional discharge"):
        run(reader)


def test_reference_cutoff_and_knowledge_are_independent_identity() -> None:
    from sapphire_flow.types.skill_evaluation import (
        EvaluationInputPurpose,
        EvaluationReference,
        ReferenceSupport,
        SkillEvaluation,
    )

    evaluation = SkillEvaluation(
        start=NOW,
        end=ISSUE,
        reference=EvaluationReference.PROVISIONAL,
        input_purpose=EvaluationInputPurpose.ORDINARY,
        knowledge=EvaluationKnowledge.RETROSPECTIVE_CLOSURE,
        support=ReferenceSupport.NATIVE_AGGREGATE,
        reference_knowledge=EvaluationKnowledge.STRICT_AS_OF,
        reference_time=RECONSTRUCTED,
    )
    assert (
        replace(evaluation, reference_time=RECONSTRUCTED + timedelta(days=1)).key
        != evaluation.key
    )
    with pytest.raises(ValueError, match="entire evaluation window"):
        replace(evaluation, reference_time=NOW)
    with pytest.raises(ValueError, match="strict knowledge"):
        replace(evaluation, reference_knowledge=EvaluationKnowledge.REVISED_RATING)


def test_manifest_canonicalizes_cohort_order_and_duplicate_references() -> None:
    from sapphire_flow.types.provisional_hindcast import ProvisionalSkillEvidence

    _, first = run(configured(EvaluationKnowledge.REVISED_RATING))
    _, second = run(configured(EvaluationKnowledge.REVISED_RATING))
    one = ProvisionalSkillEvidence(
        evaluation_key="a" * 64,
        hindcasts=(("b", second.summary), ("a", first.summary)),
        references=(first, second, first),
    )
    two = ProvisionalSkillEvidence(
        evaluation_key="a" * 64,
        hindcasts=(("a", first.summary), ("b", second.summary)),
        references=(second, first),
    )
    assert one.content == two.content


def test_for_issue_rejects_wrong_station() -> None:
    from uuid import uuid4

    from sapphire_flow.exceptions import ConfigurationError

    reader = configured(EvaluationKnowledge.REVISED_RATING)
    with pytest.raises(ConfigurationError, match="another station"):
        reader.for_issue(
            StationId(uuid4()),
            ModelId("fixture"),
            start=NOW - timedelta(hours=6),
            issue=ISSUE,
            period=PERIOD,
        )


@pytest.mark.parametrize(
    ("missing_output", "accepted_only"), [(False, False), (True, False), (False, True)]
)
def test_group_hindcast_carries_native_evidence(
    missing_output: bool, accepted_only: bool
) -> None:
    from random import Random
    from uuid import uuid4

    from sapphire_flow.models.persistence_daily_grid import (
        DailyPersistenceArtifact,
        daily_grid_persistence,
    )
    from sapphire_flow.services.hindcast import run_group_hindcast
    from sapphire_flow.services.rating_inputs import NativeRatingInputs
    from sapphire_flow.types.hindcast_inputs import HistoricalSourcePeriod
    from sapphire_flow.types.ids import ArtifactId, StationGroupId
    from sapphire_flow.types.model import (
        GroupModelInputs,
        ModelArtifact,
        StationModelInputs,
    )
    from sapphire_flow.types.skill_evaluation import EvaluationInputPurpose
    from sapphire_flow.types.station import StationGroup
    from tests.conftest import make_observation, make_station_config
    from tests.fakes.fake_adapters import FakeWeatherReanalysisSource
    from tests.fakes.fake_models import FakeGroupForecastModel
    from tests.fakes.fake_stores import (
        FakeBasinStore,
        FakeHindcastStore,
        FakeObservationStore,
        FakeStationStore,
    )
    from tests.unit.services.test_provisional_station_admission import admission_fixture

    provisional = configured(EvaluationKnowledge.REVISED_RATING)
    sid = cast("NativeReader", provisional.native).rows[0].station_id
    daily = daily_grid_persistence()

    class GroupPersistence(FakeGroupForecastModel):
        data_requirements = daily.data_requirements

        def predict_batch(
            self, artifact: ModelArtifact, inputs: GroupModelInputs, rng: Random
        ) -> dict[StationId, tuple[dict[str, ForecastEnsemble], bytes | None]]:
            if missing_output:
                return {}
            return {
                member: daily.predict(
                    artifact,
                    StationModelInputs(
                        station_id=member,
                        issue_time=inputs.issue_time,
                        time_step=inputs.time_step,
                        forecast_horizon_steps=inputs.forecast_horizon_steps,
                        time_grid=daily.data_requirements.time_grid,
                        data=inputs.for_station(member),
                    ),
                    rng,
                )
                for member in inputs.station_ids
            }

    stations, stored = FakeStationStore(), FakeHindcastStore()
    stations.store_station(make_station_config(station_id=sid))
    observations = FakeObservationStore()
    availability = None
    source_name = "native_rating"
    if accepted_only:
        observation = make_observation(
            station_id=sid, value=44.0, timestamp=NOW - timedelta(hours=6)
        )
        observations.store_observations([observation])
        availability = {observation.id: ISSUE}
        source_name = observation.source.value
        binding = replace(
            provisional.native.binding(sid, ModelId("fixture")),
            dated_selection=True,
            native_level_step=timedelta(hours=1),
        )

        class NoNativeReads:
            def read_current(
                self,
                binding: NativeRatingBinding,
                dhm: DhmConfig,
                *,
                start: UtcDatetime,
                end: UtcDatetime,
                at: UtcDatetime,
            ) -> tuple[RatingDerivedDischarge, ...]:
                pytest.fail("accepted discharge already covers the requested support")

        provisional = replace(
            provisional,
            native=NativeRatingInputs(
                reader=NoNativeReads(),
                bindings=(binding,),
                dhm=admission_fixture()[2],
            ),
        )
    result = run_group_hindcast(
        model=GroupPersistence(),
        artifact=DailyPersistenceArtifact(),
        group=StationGroup(
            id=StationGroupId(uuid4()),
            name="native fixture",
            station_ids=frozenset({sid}),
            created_at=NOW,
        ),
        model_id=ModelId("fixture"),
        artifact_id=ArtifactId(uuid4()),
        period_start=ISSUE,
        period_end=ISSUE + timedelta(days=1),
        time_step=timedelta(days=1),
        forcing_source=FakeWeatherReanalysisSource(),
        obs_store=observations,
        hindcast_store=stored,
        station_store=stations,
        basin_store=FakeBasinStore(),
        clock=lambda: RECONSTRUCTED,
        rng=Random(1),
        hindcast_run_id=uuid4(),
        provisional_inputs=provisional,
        observed_availability=availability,
        source_periods=(
            HistoricalSourcePeriod(
                station_id=sid,
                source=source_name,
                parameter="discharge",
                period=PERIOD,
                evidence="qualified fixture",
            ),
        ),
    )
    assert result[sid][0].success is not missing_output
    rows = stored.fetch_hindcasts(
        sid,
        ModelId("fixture"),
        ISSUE,
        RECONSTRUCTED,
        input_purpose=EvaluationInputPurpose.PROVISIONAL,
    )
    assert len(rows) == (0 if missing_output or accepted_only else 1)
    if accepted_only:
        assert not rows
        [only] = stored.fetch_hindcasts(sid, ModelId("fixture"), ISSUE, RECONSTRUCTED)
        assert only.input_purpose is EvaluationInputPurpose.ORDINARY
        assert only.provisional_evidence is None
        assert only.ensemble.values["value"].max() > 40.0
        return
    if rows:
        assert rows[0].provisional_evidence.station_id == sid


def test_unreconciled_source_remains_held_under_closure() -> None:
    from sapphire_flow.types.hindcast_inputs import HistoricalAvailabilityPolicy
    from sapphire_flow.types.rating_reconciliation import (
        RatingHeldSource,
        RatingHoldReason,
        RatingInputsUnavailable,
    )

    class HeldReader(NativeReader):
        def read_window(
            self,
            station_id: StationId,
            model_id: ModelId,
            *,
            start: UtcDatetime,
            end: UtcDatetime,
            at: UtcDatetime,
        ) -> RatingWindowRead:
            result = super().read_window(
                station_id, model_id, start=start, end=end, at=at
            )
            held = RatingHeldSource(
                observation_id=None,
                source_version_sha256=None,
                reason=RatingHoldReason.MISSING_CAPTURE,
            )
            return replace(result, held=(held,), source_count=result.source_count + 1)

    original = configured(EvaluationKnowledge.REVISED_RATING)
    reader = cast("NativeReader", original.native)
    configured_reader = replace(
        original,
        source_availability=HistoricalAvailabilityPolicy.RETROSPECTIVE_CLOSURE,
        native=cast("NativeRatingInputs", HeldReader(reader.rows, reader.available)),
    )
    with pytest.raises(RatingInputsUnavailable, match="missing_capture"):
        run(configured_reader)
