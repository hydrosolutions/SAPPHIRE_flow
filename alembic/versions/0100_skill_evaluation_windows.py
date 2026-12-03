"""Keep bounded evaluation cohorts independent of legacy skill."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0100"
down_revision = "0099"
branch_labels = None
depends_on = None

_PERIOD_KEY = (
    "COALESCE(period_definition::text, ''), "
    "COALESCE(reference_period_definition::text, ''), "
    "COALESCE(reference_displacement_seconds, 0), "
    "COALESCE(input_availability_policy, ''), "
    "COALESCE(source_periods_sha256, '')"
)

_LEGACY_INDEXES: dict[str, str] = {
    "uq_skill_scores_natural_key": (
        "CREATE UNIQUE INDEX uq_skill_scores_natural_key ON skill_scores (station_id, "
        "model_id, COALESCE(model_artifact_id::text, ''), parameter, skill_source, "
        "COALESCE(forcing_type, ''), computation_version, lead_time_hours, "
        "COALESCE(season, ''), COALESCE(flow_regime, ''), metric, time_step_seconds, "
        "COALESCE(phase_offset_seconds, -1)) WHERE computation_version >= 2 AND "
        "generation_id IS NULL"
    ),
    "uq_skill_scores_natural_key_generation": (
        "CREATE UNIQUE INDEX uq_skill_scores_natural_key_generation ON skill_scores "
        "(station_id, model_id, COALESCE(model_artifact_id::text, ''), parameter, "
        "skill_source, COALESCE(forcing_type, ''), computation_version, "
        "lead_time_hours, COALESCE(season, ''), COALESCE(flow_regime, ''), metric, "
        "time_step_seconds, COALESCE(phase_offset_seconds, -1), generation_id) WHERE "
        "computation_version >= 2 AND generation_id IS NOT NULL"
    ),
    "uq_skill_scores_natural_key_legacy": (
        "CREATE UNIQUE INDEX uq_skill_scores_natural_key_legacy ON skill_scores "
        "(station_id, model_artifact_id, parameter, skill_source, "
        "COALESCE(forcing_type, ''), computation_version, lead_time_hours, "
        "COALESCE(season, ''), COALESCE(flow_regime, ''), metric) WHERE "
        "computation_version < 2"
    ),
    "uq_skill_diagrams_natural_key": (
        "CREATE UNIQUE INDEX uq_skill_diagrams_natural_key ON skill_diagrams "
        "(station_id, model_id, COALESCE(model_artifact_id::text, ''), parameter, "
        "skill_source, computation_version, lead_time_hours, COALESCE(season, ''), "
        "COALESCE(flow_regime, ''), diagram_type, COALESCE(threshold_level, ''), "
        "time_step_seconds, COALESCE(phase_offset_seconds, -1)) WHERE "
        "computation_version >= 2 AND generation_id IS NULL"
    ),
    "uq_skill_diagrams_natural_key_generation": (
        "CREATE UNIQUE INDEX uq_skill_diagrams_natural_key_generation "
        "ON skill_diagrams "
        "(station_id, model_id, COALESCE(model_artifact_id::text, ''), parameter, "
        "skill_source, computation_version, lead_time_hours, COALESCE(season, ''), "
        "COALESCE(flow_regime, ''), diagram_type, COALESCE(threshold_level, ''), "
        "time_step_seconds, COALESCE(phase_offset_seconds, -1), generation_id) WHERE "
        "computation_version >= 2 AND generation_id IS NOT NULL"
    ),
    "uq_skill_diagrams_natural_key_legacy": (
        "CREATE UNIQUE INDEX uq_skill_diagrams_natural_key_legacy ON skill_diagrams "
        "(station_id, model_artifact_id, parameter, skill_source, computation_version, "
        "lead_time_hours, COALESCE(season, ''), COALESCE(flow_regime, ''), "
        "diagram_type, COALESCE(threshold_level, '')) WHERE computation_version < 2"
    ),
}


def _indexes(*, bounded: bool) -> None:
    for name, statement in _LEGACY_INDEXES.items():
        op.drop_index(name, if_exists=True)
        key = _PERIOD_KEY + (", COALESCE(evaluation_key, '')" if bounded else "")
        statement = statement.replace(
            "CREATE UNIQUE INDEX", "CREATE UNIQUE INDEX IF NOT EXISTS"
        )
        if name.endswith("_generation") and not bounded:
            statement = statement.replace(
                ", generation_id) WHERE", f", {key}, generation_id) WHERE"
            )
        else:
            statement = statement.replace(") WHERE", f", {key}) WHERE")
        op.execute(statement)


def upgrade() -> None:
    for table in ("skill_scores", "skill_diagrams"):
        op.add_column(
            table,
            sa.Column("evaluation_descriptor", JSONB(none_as_null=True), nullable=True),
        )
        op.add_column(table, sa.Column("evaluation_key", sa.Text(), nullable=True))
        op.create_check_constraint(
            f"ck_{table}_evaluation_pair",
            table,
            "(evaluation_key IS NULL AND evaluation_descriptor IS NULL) OR "
            "(evaluation_key IS NOT NULL AND evaluation_key ~ '^[0-9a-f]{64}$' "
            "AND evaluation_descriptor IS NOT NULL "
            "AND period_definition IS NOT NULL AND generation_id IS NOT NULL)",
        )
    _indexes(bounded=True)


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM skill_scores WHERE evaluation_key IS NOT NULL)
        OR EXISTS (SELECT 1 FROM skill_diagrams WHERE evaluation_key IS NOT NULL)
        THEN RAISE EXCEPTION 'Cannot discard bounded skill evaluations'; END IF;
    END $$;""")
    _indexes(bounded=False)
    for table in ("skill_scores", "skill_diagrams"):
        op.drop_constraint(f"ck_{table}_evaluation_pair", table, type_="check")
        op.drop_column(table, "evaluation_key")
        op.drop_column(table, "evaluation_descriptor")
