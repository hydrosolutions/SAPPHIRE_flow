"""Manual staff-gauge stage in its own table (level-correction Stage 1, M0).

Data model: every delivery stores ALL of its rows. A row whose value repeats the
current row of an earlier delivery is stored already superseded (superseded_by =
the delivery holding the current row), so a delivery is always judged against its
own history and a replay can never restore a value a later delivery corrected.

The operator role is limited by the database to stations of tenant `chwrr`
(row triggers with WHEN session_user = 'sapphire_operator', the 0067 pattern).
"""

from alembic import op

revision = "0103"
down_revision = "0102"
branch_labels = None
depends_on = None


_GUARD_FUNCTION = """
CREATE FUNCTION public.operator_guard_manual_stage_row() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.station_id IS DISTINCT FROM OLD.station_id THEN
        RAISE EXCEPTION 'operator UPDATE of %.% may not move a row between stations',
            TG_TABLE_SCHEMA, TG_TABLE_NAME
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'UPDATE' AND (
        OLD.superseded_at IS NOT NULL OR NEW.superseded_at IS NULL
    ) THEN
        RAISE EXCEPTION
            'operator UPDATE of %.% may only mark a current row superseded',
            TG_TABLE_SCHEMA, TG_TABLE_NAME
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NOT EXISTS (
        SELECT 1
        FROM public.stations AS s
        JOIN public.tenants AS t ON t.id = s.tenant_id
        WHERE s.id = NEW.station_id AND t.code = 'chwrr'
    ) THEN
        RAISE EXCEPTION
            'operator % of %.% refused: the station is outside tenant %',
            TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME, 'chwrr'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END;
$$
"""

_WHEN = "WHEN (session_user = 'sapphire_operator')"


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
    op.execute(_GUARD_FUNCTION)
    for event in ("insert", "update"):
        op.execute(
            f"CREATE TRIGGER trg_manual_stage_readings_operator_guard_{event} "
            f"BEFORE {event.upper()} ON public.manual_stage_readings "
            f"FOR EACH ROW {_WHEN} "
            "EXECUTE FUNCTION public.operator_guard_manual_stage_row()"
        )
    op.execute(
        "CREATE TRIGGER trg_manual_stage_readings_operator_guard_truncate "
        "BEFORE TRUNCATE ON public.manual_stage_readings "
        f"FOR EACH STATEMENT {_WHEN} "
        "EXECUTE FUNCTION public.operator_guard_truncate()"
    )


def downgrade() -> None:
    # An import locks stations (read) then this table; the DROP below needs
    # ACCESS EXCLUSIVE on stations for the foreign key. Taking the locks in the
    # importer's order is not simple here (the DROP acquires the stations lock
    # itself), so the bounded wait stays: the downgrade fails instead of
    # deadlocking. Run it only with imports and ingest stopped.
    op.execute("""
SET LOCAL lock_timeout = '5s';
LOCK TABLE manual_stage_readings IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
 IF EXISTS (SELECT 1 FROM manual_stage_readings) THEN
  RAISE EXCEPTION 'cannot downgrade with retained manual stage readings';
 END IF;
END $$;
DROP TABLE manual_stage_readings;
DROP FUNCTION public.operator_guard_manual_stage_row();
RESET lock_timeout;
""")
