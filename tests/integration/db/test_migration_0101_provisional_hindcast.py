from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.config import Config

from alembic import command
from sapphire_flow.db.metadata import hindcast_forecasts
from sapphire_flow.store.hindcast_store import PgHindcastStore
from sapphire_flow.store.skill_store import PgSkillStore
from sapphire_flow.types.enums import ForcingType, SkillSource
from sapphire_flow.types.provisional_hindcast import ProvisionalSkillEvidence
from sapphire_flow.types.skill_evaluation import (
    EvaluationInputPurpose,
    EvaluationKnowledge,
)
from tests.integration.db.test_migration_0096_station_ingest_paused import (
    migration_engine as migration_engine,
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


@pytest.mark.parametrize("retained", ["hindcast", "generation"])
def test_upgrade_preserves_ordinary_rows_and_downgrade_holds_evidence(
    migration_engine: tuple[sa.Engine, str], retained: str
) -> None:
    engine, url = migration_engine
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "0100")
    legacy_id = uuid4()
    with engine.begin() as conn:
        sid = _seed_station(conn)
        mid = _seed_model(conn)
        aid = _seed_artifact(conn, mid, sid)
        conn.execute(
            sa.insert(hindcast_forecasts).values(
                id=legacy_id,
                station_id=sid,
                model_id=mid,
                model_artifact_id=aid,
                hindcast_step=ISSUE,
                forcing_type="reanalysis",
                representation="members",
                hindcast_run_id=uuid4(),
                parameter="discharge",
                units="m³/s",
                time_step_seconds=86400,
                created_at=RECONSTRUCTED,
            )
        )
    command.upgrade(cfg, "0101")
    with engine.connect() as conn:
        row = (
            conn.execute(
                sa.select(hindcast_forecasts).where(
                    hindcast_forecasts.c.id == legacy_id
                )
            )
            .mappings()
            .one()
        )
        assert row["input_purpose"] == "ordinary"
        assert row["provisional_evidence"] is None
        assert row["hindcast_step"] == ISSUE
    command.downgrade(cfg, "0100")
    command.upgrade(cfg, "0101")
    _, evidence = run(configured(EvaluationKnowledge.REVISED_RATING))
    evidence = replace(evidence, station_id=sid)
    with engine.begin() as conn:
        if retained == "hindcast":
            base = _declare_hindcast(_make_hindcast(sid, mid, aid, hindcast_step=ISSUE))
            value = replace(
                base,
                input_purpose=EvaluationInputPurpose.PROVISIONAL,
                input_availability_policy=evidence.source_availability,
                provisional_evidence=evidence,
            )
            PgHindcastStore(
                conn, transaction_factory=savepoint_factory(conn)
            ).store_hindcast(value)
        else:
            PgSkillStore(conn).publish_generation(
                generation_id=uuid4(),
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
                provisional_evaluation=ProvisionalSkillEvidence(
                    evaluation_key="a" * 64, hindcasts=(), references=(evidence,)
                ),
            )
    with pytest.raises(RuntimeError, match="cannot discard retained provisional"):
        command.downgrade(cfg, "0100")
    with engine.connect() as conn:
        assert (
            conn.execute(
                sa.text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            == "0101"
        )
