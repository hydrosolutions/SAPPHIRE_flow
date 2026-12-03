from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa

from sapphire_flow.db.metadata import skill_generations
from sapphire_flow.exceptions import StoreError
from sapphire_flow.store.hindcast_store import PgHindcastStore
from sapphire_flow.store.skill_store import PgSkillStore
from sapphire_flow.types.enums import ForcingType, SkillSource
from sapphire_flow.types.provisional_hindcast import ProvisionalSkillEvidence
from sapphire_flow.types.skill_evaluation import (
    EvaluationInputPurpose,
    EvaluationKnowledge,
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


def test_provisional_roundtrip_isolation_and_purpose_collision(
    db_connection: sa.Connection,
) -> None:
    sid = _seed_station(db_connection)
    mid = _seed_model(db_connection)
    aid = _seed_artifact(db_connection, mid, sid)
    _, evidence = run(configured(EvaluationKnowledge.REVISED_RATING))
    evidence = replace(evidence, station_id=sid)
    ordinary = _declare_hindcast(_make_hindcast(sid, mid, aid, hindcast_step=ISSUE))
    provisional = replace(
        ordinary,
        input_purpose=EvaluationInputPurpose.PROVISIONAL,
        provisional_evidence=evidence,
        input_availability_policy=evidence.source_availability,
    )
    store = PgHindcastStore(
        db_connection, transaction_factory=savepoint_factory(db_connection)
    )
    store.store_hindcast(provisional)
    assert store.fetch_hindcasts(sid, mid, ISSUE, RECONSTRUCTED) == []
    assert (
        store.fetch_hindcasts_by_station(sid, "discharge", ISSUE, RECONSTRUCTED) == {}
    )
    rows = store.fetch_hindcasts(
        sid, mid, ISSUE, RECONSTRUCTED, input_purpose=EvaluationInputPurpose.PROVISIONAL
    )
    assert rows[0].provisional_evidence == evidence
    projected = store.fetch_hindcasts(
        sid,
        mid,
        ISSUE,
        RECONSTRUCTED,
        input_purpose=EvaluationInputPurpose.PROVISIONAL,
        evidence_read="summary",
    )
    assert projected[0].provisional_evidence == evidence.summary
    with pytest.raises(StoreError, match="projected"):
        store.store_hindcast(projected[0])

    with pytest.raises(StoreError, match="run identity"):
        store.store_hindcast(ordinary)
    changed = replace(
        provisional,
        provisional_evidence=replace(
            evidence,
            samples=tuple(
                replace(
                    sample,
                    source_registered_at=sample.source_available_at
                    - timedelta(minutes=1),
                    source_available_at=sample.source_available_at
                    - timedelta(minutes=1),
                )
                for sample in evidence.samples
            ),
        ),
    )
    with pytest.raises(StoreError, match="run identity"):
        store.store_hindcast(changed)
    assert store.store_hindcast(provisional) == provisional.id


def test_skill_generation_retains_and_compares_provisional_manifest(
    db_connection: sa.Connection,
) -> None:
    sid = _seed_station(db_connection)
    mid = _seed_model(db_connection)
    aid = _seed_artifact(db_connection, mid, sid)
    _, evidence = run(configured(EvaluationKnowledge.REVISED_RATING))
    evidence = replace(evidence, station_id=sid)
    manifest = ProvisionalSkillEvidence(
        evaluation_key="a" * 64, hindcasts=(), references=(evidence,)
    )
    store = PgSkillStore(db_connection)
    generation = uuid4()
    args = dict(
        generation_id=generation,
        station_id=sid,
        model_id=mid,
        model_artifact_id=aid,
        parameter="discharge",
        skill_source=SkillSource.HINDCAST_REANALYSIS,
        forcing_type=ForcingType.REANALYSIS,
        computation_version=1,
        published_at=RECONSTRUCTED,
        score_count=0,
        diagram_count=0,
    )
    store.publish_generation(**args, provisional_evaluation=manifest)
    assert (
        db_connection.execute(
            sa.select(skill_generations.c.provisional_evaluation_manifest).where(
                skill_generations.c.id == generation
            )
        ).scalar_one()
        == manifest.content
    )
    with pytest.raises(ValueError, match="conflicts"):
        store.publish_generation(
            **args, provisional_evaluation=replace(manifest, evaluation_key="b" * 64)
        )


def test_summary_and_full_evidence_produce_same_skill_generation(
    db_connection: sa.Connection,
) -> None:
    from sapphire_flow.flows.compute_skills import compute_skills_task
    from sapphire_flow.types.skill_evaluation import (
        EvaluationReference,
        ReferenceSupport,
        SkillEvaluation,
    )
    from tests.conftest import make_deployment_config, make_observation
    from tests.fakes.fake_stores import (
        FakeHindcastStore,
        FakeObservationStore,
        FakeSkillStore,
    )

    sid = _seed_station(db_connection)
    mid = _seed_model(db_connection)
    aid = _seed_artifact(db_connection, mid, sid)
    _, evidence = run(configured(EvaluationKnowledge.REVISED_RATING))
    evidence = replace(evidence, station_id=sid)
    base = _declare_hindcast(_make_hindcast(sid, mid, aid, hindcast_step=ISSUE))
    value = replace(
        base,
        input_purpose=EvaluationInputPurpose.PROVISIONAL,
        input_availability_policy=evidence.source_availability,
        provisional_evidence=evidence,
        source_periods=tuple(
            replace(source, source="measured") for source in base.source_periods
        ),
    )
    db_store = PgHindcastStore(
        db_connection, transaction_factory=savepoint_factory(db_connection)
    )
    db_store.store_hindcast(value)
    full = db_store.fetch_hindcasts(
        sid, mid, ISSUE, RECONSTRUCTED, input_purpose=EvaluationInputPurpose.PROVISIONAL
    )[0]
    full_store = FakeHindcastStore()
    full_store.store_hindcast(full)
    labels = sorted(set(value.ensemble.values["valid_time"].to_list()))
    observations = FakeObservationStore()
    observations.store_observations(
        [
            make_observation(station_id=sid, timestamp=stamp, value=20.0)
            for stamp in labels
        ]
    )
    evaluation = SkillEvaluation(
        start=labels[0],
        end=labels[-1] + timedelta(days=1),
        reference=EvaluationReference.ORDINARY,
        input_purpose=EvaluationInputPurpose.PROVISIONAL,
        knowledge=EvaluationKnowledge.REVISED_RATING,
        support=ReferenceSupport.MANUAL_DAILY,
        source_availability=evidence.source_availability,
    )
    invocation = uuid4()
    generations = []
    for reader in (full_store, db_store):
        scores, _ = compute_skills_task.fn(
            station_id=sid,
            model_id=mid,
            artifact_id=aid,
            parameter="discharge",
            hindcast_run_id=value.hindcast_run_id,
            hindcast_store=reader,
            obs_store=observations,
            skill_store=FakeSkillStore(),
            deployment_config=make_deployment_config(enable_skill_generations=True),
            clock=lambda: RECONSTRUCTED,
            generation_id=invocation,
            evaluation=evaluation,
        )
        assert scores
        generations.append({score.generation_id for score in scores})
    assert generations[0] == generations[1]
