from __future__ import annotations

from contextlib import nullcontext
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert

from sapphire_flow.db.metadata import (
    audit_log,
    model_artifacts,
    models,
    skill_generations,
)
from sapphire_flow.flows.compare_nepal_persistence import compare_nepal_persistence_flow
from sapphire_flow.store.hindcast_period_codec import source_periods_content
from sapphire_flow.store.hindcast_store import PgHindcastStore
from sapphire_flow.store.observation_store import PgObservationStore
from sapphire_flow.store.skill_store import PgSkillStore
from sapphire_flow.store.station_group_store import PgStationGroupStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.tenant_store import PgTenantStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import AuditEventType, ModelAssignmentStatus
from sapphire_flow.types.hindcast_inputs import (
    HistoricalAvailabilityPolicy,
    HistoricalSourcePeriod,
)
from sapphire_flow.types.ids import (
    NEPAL_SE_CMAL_MODEL_ID,
    PERSISTENCE_DAILY_GRID_MODEL_ID,
    ArtifactId,
    HindcastForecastId,
    ObservationId,
    StationGroupId,
)
from sapphire_flow.types.station import GroupModelAssignment, StationGroup
from tests.conftest import make_observation
from tests.integration.cli.test_import_dhm_delivery import (
    _ensure_chwrr,  # pyright: ignore[reportPrivateUsage]
)
from tests.unit.adapters.test_dhm import station
from tests.unit.flows.test_compare_nepal_persistence import daily_grid_hindcast

if TYPE_CHECKING:
    from pathlib import Path


def test_paired_generations_and_receipt_commit_together(
    isolated_committed_db_engine: sa.Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = isolated_committed_db_engine
    monkeypatch.setenv("DATABASE_URL", engine.url.render_as_string(hide_password=False))
    config_path = tmp_path / "deployment.toml"
    config_path.write_text(
        "max_retention_days = 600\nenable_skill_generations = true\n"
    )
    original = daily_grid_hindcast()
    issue = original.hindcast_step
    period = original.ensemble.period_definition
    assert period is not None
    sid = original.station_id
    group_id = StationGroupId(uuid4())
    source = HistoricalSourcePeriod(
        station_id=sid,
        source="measured",
        parameter="discharge",
        period=period,
        evidence="test qualified daily grid",
    )
    cmal_artifact, fallback_artifact = ArtifactId(uuid4()), ArtifactId(uuid4())
    cmal_run, fallback_run = uuid4(), uuid4()

    with engine.begin() as conn:
        tenant_id = _ensure_chwrr(PgTenantStore(conn))
        PgStationStore(conn).store_station(
            replace(
                station(),
                id=sid,
                tenant_id=tenant_id,
                code=f"PAIRED-{sid.hex[:8]}",
            )
        )
        groups = PgStationGroupStore(
            conn, transaction_factory=lambda: nullcontext(conn)
        )
        groups.store_group(
            StationGroup(
                id=group_id,
                name=f"SE CMAL {group_id}",
                station_ids=frozenset({sid}),
                tenant_id=tenant_id,
                created_at=issue,
            )
        )
        targets = (
            (NEPAL_SE_CMAL_MODEL_ID, cmal_artifact, cmal_run, group_id),
            (PERSISTENCE_DAILY_GRID_MODEL_ID, fallback_artifact, fallback_run, None),
        )
        for model_id, artifact_id, run_id, scope in targets:
            conn.execute(
                pg_insert(models)
                .values(
                    id=model_id,
                    display_name=str(model_id),
                    artifact_scope="group" if scope else "station",
                    description="Nepal persistence comparison test",
                )
                .on_conflict_do_nothing()
            )
            conn.execute(
                sa.insert(model_artifacts).values(
                    id=artifact_id,
                    model_id=model_id,
                    station_id=None if scope else sid,
                    group_id=scope,
                    status="active",
                    artifact_path=f"{artifact_id}.bin",
                    sha256_hash="a" * 64,
                    training_period_start=issue - timedelta(days=2),
                    training_period_end=issue - timedelta(days=1),
                    trained_at=issue,
                )
            )
            PgHindcastStore(
                conn, transaction_factory=lambda: nullcontext(conn)
            ).store_hindcast(
                replace(
                    original,
                    id=HindcastForecastId(uuid4()),
                    model_id=model_id,
                    model_artifact_id=artifact_id,
                    hindcast_run_id=run_id,
                    source_periods=(source,),
                    input_availability_policy=HistoricalAvailabilityPolicy.RETROSPECTIVE_CLOSURE,
                )
            )
        groups.store_group_model_assignment(
            GroupModelAssignment(
                group_id=group_id,
                model_id=NEPAL_SE_CMAL_MODEL_ID,
                status=ModelAssignmentStatus.ACTIVE,
                time_step=timedelta(days=1),
                priority=50,
                created_at=issue,
            )
        )
        PgObservationStore(conn).store_observations(
            [
                replace(
                    make_observation(
                        station_id=sid,
                        parameter="discharge",
                        value=12.0,
                        timestamp=ensure_utc(stamp),
                    ),
                    id=ObservationId(uuid4()),
                )
                for stamp in original.ensemble.values["valid_time"].unique()
            ]
        )

    def compare() -> dict[str, object]:
        return compare_nepal_persistence_flow.fn(
            station_id=sid,
            cmal_artifact_id=cmal_artifact,
            cmal_run_id=cmal_run,
            persistence_artifact_id=fallback_artifact,
            persistence_run_id=fallback_run,
            evaluation_descriptor={
                "start": issue.isoformat(),
                "end": (issue + timedelta(days=20)).isoformat(),
                "reference": "ordinary_discharge",
                "input_purpose": "ordinary",
                "knowledge": "retrospective_closure",
                "support": "native_period_aggregate",
            },
            source_periods=source_periods_content((source,)),
            reference_displacement_seconds=0,
            config_path=str(config_path),
        )

    publish = PgSkillStore.publish_generation

    def fail_second(self: PgSkillStore, **kwargs: object) -> None:
        if kwargs["model_id"] == PERSISTENCE_DAILY_GRID_MODEL_ID:
            raise RuntimeError("second generation write failed")
        publish(self, **kwargs)  # type: ignore[arg-type]

    generation_query = sa.select(skill_generations.c.id).where(
        skill_generations.c.station_id == sid
    )
    audit_query = sa.select(audit_log.c.detail).where(
        audit_log.c.target_id == str(sid),
        audit_log.c.event_type == AuditEventType.SKILL_COMPARISON_PUBLISHED.value,
    )
    with monkeypatch.context() as patch:
        patch.setattr(PgSkillStore, "publish_generation", fail_second)
        with pytest.raises(RuntimeError, match="second generation write failed"):
            compare()
    with engine.connect() as conn:
        assert conn.execute(generation_query).all() == []
        assert conn.execute(audit_query).all() == []

    receipt = compare()
    with engine.connect() as conn:
        assert len(conn.execute(generation_query).all()) == 2
        audit = conn.execute(audit_query).scalar_one()
        assert audit["sample_digest"] == receipt["sample_digest"]
        assert audit["generations"] == receipt["generations"]
