"""Retain separate provisional hindcast input purpose and immutable evidence."""

import sqlalchemy as sa

from alembic import op

revision = "0101"
down_revision = "0100"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "skill_generations",
        sa.Column("provisional_evaluation_manifest", sa.Text(), nullable=True),
    )
    op.add_column(
        "hindcast_forecasts",
        sa.Column(
            "input_purpose", sa.Text(), nullable=False, server_default="ordinary"
        ),
    )
    op.add_column(
        "hindcast_forecasts",
        sa.Column("provisional_evidence", sa.Text(), nullable=True),
    )
    op.create_check_constraint(
        "ck_hindcast_provisional_evidence",
        "hindcast_forecasts",
        "(input_purpose = 'ordinary' AND provisional_evidence IS NULL) OR "
        "(input_purpose = 'provisional_rating' AND provisional_evidence IS NOT NULL)",
    )


def downgrade() -> None:
    if (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT EXISTS (SELECT 1 FROM hindcast_forecasts "
                "WHERE input_purpose <> 'ordinary') "
                "OR EXISTS (SELECT 1 FROM skill_generations "
                "WHERE provisional_evaluation_manifest IS NOT NULL)"
            )
        )
        .scalar_one()
    ):
        raise RuntimeError("cannot discard retained provisional hindcast evidence")
    op.drop_constraint(
        "ck_hindcast_provisional_evidence", "hindcast_forecasts", type_="check"
    )
    op.drop_column("hindcast_forecasts", "provisional_evidence")
    op.drop_column("hindcast_forecasts", "input_purpose")
    op.drop_column("skill_generations", "provisional_evaluation_manifest")
