"""Manual staff-gauge stage in its own table (level-correction Stage 1, M0)."""

from alembic import op

revision = "0103"
down_revision = "0102"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
CREATE TABLE manual_stage_readings (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 station_id uuid NOT NULL REFERENCES stations (id),
 "timestamp" timestamptz NOT NULL,
 stage_m double precision NOT NULL,
 delivery_id text NOT NULL,
 source_file text NOT NULL,
 stage_reference text NOT NULL,
 imported_by text NOT NULL,
 imported_at timestamptz NOT NULL,
 qc_flag text,
 superseded_at timestamptz,
 superseded_by_delivery_id text,
 CONSTRAINT uq_manual_stage_readings_delivery
  UNIQUE (station_id, "timestamp", delivery_id),
 CONSTRAINT ck_manual_stage_readings_finite
  CHECK (stage_m NOT IN ('NaN'::float8, 'Infinity'::float8, '-Infinity'::float8)),
 CONSTRAINT ck_manual_stage_readings_reference
  CHECK (stage_reference IN ('assumed_same_as_rating', 'confirmed_same_as_rating')),
 CONSTRAINT ck_manual_stage_readings_identity
  CHECK (length(btrim(delivery_id)) > 0 AND length(btrim(imported_by)) > 0),
 CONSTRAINT ck_manual_stage_readings_superseded
  CHECK ((superseded_at IS NULL) = (superseded_by_delivery_id IS NULL))
);
CREATE UNIQUE INDEX uq_manual_stage_readings_current
 ON manual_stage_readings (station_id, "timestamp") WHERE superseded_at IS NULL;
""")


def downgrade() -> None:
    op.execute("""
DO $$
BEGIN
 IF EXISTS (SELECT 1 FROM manual_stage_readings) THEN
  RAISE EXCEPTION 'cannot downgrade with retained manual stage readings';
 END IF;
END $$;
DROP TABLE manual_stage_readings;
""")
