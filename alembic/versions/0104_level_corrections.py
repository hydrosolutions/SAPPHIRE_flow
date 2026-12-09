"""Level-correction records and two stored station settings (Plan 545 M1).

`level_corrections` holds time-limited stage corrections of the automatic
water-level series. Nothing reads or applies them yet (Stage 1). Lifecycle is add
and end only; intervals are half-open [valid_from, valid_to) and never overlap per
station and series.

The operator role is limited by the database to stations of tenant `chwrr` and
to a non-overlapping insert / an end-only update (row triggers with WHEN
session_user = 'sapphire_operator', the 0067 / 0103 pattern). The insert trigger
takes the station-keyed advisory lock of `PgLevelCorrectionStore.lock_station`
before its overlap check, so concurrent inserts for one station serialise; it
refuses any isolation level but READ COMMITTED (a waiter must see the row that
just committed).

Lock order: station advisory lock first, then the correction row. The store and
CLI follow it. A direct SQL session that locks the row first (an UPDATE that ends
a record) and then inserts a replacement can deadlock with such a command;
PostgreSQL detects it and aborts one transaction (40P01), never an overlap.

`stations.discharge_source` and `stations.level_correction_active` are stored
here and used only by Stage 2.
"""

from alembic import op

revision = "0104"
down_revision = "0103"
branch_labels = None
depends_on = None

# First half of the two-integer advisory key ("LVCC"); the second half is the first
# four bytes of the station id read as a signed big-endian integer.
_LOCK_NAMESPACE = 0x4C564343

_GUARD_FUNCTION = f"""
CREATE FUNCTION public.operator_guard_level_correction_row() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.station_id IS DISTINCT FROM OLD.station_id THEN
            RAISE EXCEPTION 'operator UPDATE of %.% may not move a row',
                TG_TABLE_SCHEMA, TG_TABLE_NAME
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF OLD.valid_to IS NOT NULL OR OLD.ended_at IS NOT NULL
           OR NEW.valid_to IS NULL OR NEW.ended_at IS NULL THEN
            RAISE EXCEPTION 'operator UPDATE of %.% may only end an open record',
                TG_TABLE_SCHEMA, TG_TABLE_NAME
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    ELSIF NEW.ended_at IS NOT NULL THEN
        RAISE EXCEPTION 'operator INSERT of %.% may not create an ended record',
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
    IF TG_OP = 'INSERT' THEN
        -- The overlap check below must see every committed row once the lock is
        -- granted. Only READ COMMITTED takes a fresh snapshot per statement;
        -- under REPEATABLE READ or SERIALIZABLE a waiter keeps its old snapshot
        -- and could miss the row that just committed.
        IF pg_catalog.current_setting('transaction_isolation') <> 'read committed' THEN
            RAISE EXCEPTION
                'operator INSERT of %.% requires READ COMMITTED isolation',
                TG_TABLE_SCHEMA, TG_TABLE_NAME
                USING ERRCODE = 'invalid_transaction_state';
        END IF;
        PERFORM pg_catalog.pg_advisory_xact_lock(
            {_LOCK_NAMESPACE},
            ('x' || substr(replace(NEW.station_id::text, '-', ''), 1, 8))::bit(32)::int
        );
        IF EXISTS (
            SELECT 1 FROM public.level_corrections AS c
            WHERE c.station_id = NEW.station_id AND c.series = NEW.series
              AND tstzrange(c.valid_from, c.valid_to, '[)')
                  && tstzrange(NEW.valid_from, NEW.valid_to, '[)')
        ) THEN
            RAISE EXCEPTION
                'operator INSERT of %.% refused: the interval overlaps another record',
                TG_TABLE_SCHEMA, TG_TABLE_NAME
                USING ERRCODE = 'exclusion_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$
"""

_WHEN = "WHEN (session_user = 'sapphire_operator')"


def upgrade() -> None:
    op.execute("""
CREATE TABLE level_corrections (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 station_id uuid NOT NULL REFERENCES stations (id),
 series text NOT NULL DEFAULT 'automatic_water_level',
 method text NOT NULL,
 offset_m double precision NOT NULL,
 slope double precision NOT NULL DEFAULT 0,
 pivot_stage_m double precision,
 range_min_m double precision,
 range_max_m double precision,
 valid_from timestamptz NOT NULL,
 valid_to timestamptz,
 basis text NOT NULL,
 reason text NOT NULL,
 requested_by text NOT NULL,
 created_at timestamptz NOT NULL,
 surveyed_by text,
 survey_date date,
 stacks_on_proof_offset boolean NOT NULL DEFAULT false,
 confirmed_by text,
 confirmed_at timestamptz,
 fit_start timestamptz,
 fit_end timestamptz,
 ended_by text,
 ended_at timestamptz,
 end_reason text,
 CONSTRAINT ck_level_corrections_series CHECK (series = 'automatic_water_level'),
 CONSTRAINT ck_level_corrections_method CHECK (method IN ('constant', 'linear')),
 CONSTRAINT ck_level_corrections_basis
  CHECK (basis IN ('estimated_from_pairs', 'surveyed_datum')),
 CONSTRAINT ck_level_corrections_finite CHECK (
  offset_m NOT IN ('NaN'::float8, 'Infinity'::float8, '-Infinity'::float8)
  AND slope NOT IN ('NaN'::float8, 'Infinity'::float8, '-Infinity'::float8)
  AND pivot_stage_m IS DISTINCT FROM 'NaN'::float8
  AND pivot_stage_m IS DISTINCT FROM 'Infinity'::float8
  AND pivot_stage_m IS DISTINCT FROM '-Infinity'::float8
  AND range_min_m IS DISTINCT FROM 'NaN'::float8
  AND range_min_m IS DISTINCT FROM 'Infinity'::float8
  AND range_min_m IS DISTINCT FROM '-Infinity'::float8
  AND range_max_m IS DISTINCT FROM 'NaN'::float8
  AND range_max_m IS DISTINCT FROM 'Infinity'::float8
  AND range_max_m IS DISTINCT FROM '-Infinity'::float8),
 CONSTRAINT ck_level_corrections_bounds
  CHECK (abs(offset_m) <= 1.0 AND abs(slope) <= 0.2 AND slope > -1),
 CONSTRAINT ck_level_corrections_shape CHECK (
  (method = 'constant' AND slope = 0 AND pivot_stage_m IS NULL)
  OR (method = 'linear' AND pivot_stage_m IS NOT NULL)),
 CONSTRAINT ck_level_corrections_interval
  CHECK (valid_to IS NULL OR valid_to > valid_from),
 CONSTRAINT ck_level_corrections_range CHECK (
  (basis = 'estimated_from_pairs' AND range_min_m IS NOT NULL
   AND range_max_m IS NOT NULL AND range_min_m <= range_max_m
   AND fit_start IS NOT NULL AND fit_end IS NOT NULL AND fit_start < fit_end)
  OR (basis = 'surveyed_datum' AND range_min_m IS NULL AND range_max_m IS NULL)),
 CONSTRAINT ck_level_corrections_survey CHECK (
  (basis = 'surveyed_datum' AND method = 'constant'
   AND surveyed_by IS NOT NULL AND length(btrim(surveyed_by)) > 0
   AND survey_date IS NOT NULL)
  OR (basis = 'estimated_from_pairs'
   AND surveyed_by IS NULL AND survey_date IS NULL)),
 CONSTRAINT ck_level_corrections_identity CHECK (
  length(btrim(reason)) > 0 AND length(btrim(requested_by)) > 0),
 CONSTRAINT ck_level_corrections_confirmed
  CHECK ((confirmed_by IS NULL) = (confirmed_at IS NULL)),
 CONSTRAINT ck_level_corrections_ended CHECK (
  ((ended_by IS NULL) = (ended_at IS NULL))
  AND ((ended_at IS NULL) = (end_reason IS NULL))
  AND (ended_at IS NULL OR valid_to IS NOT NULL))
);
CREATE UNIQUE INDEX uq_level_corrections_open
 ON level_corrections (station_id, series) WHERE valid_to IS NULL;
CREATE INDEX ix_level_corrections_station_from
 ON level_corrections (station_id, valid_from);
ALTER TABLE stations
 ADD COLUMN discharge_source text NOT NULL DEFAULT 'manual_converted',
 ADD COLUMN level_correction_active boolean NOT NULL DEFAULT false,
 ADD CONSTRAINT ck_stations_discharge_source
  CHECK (discharge_source IN ('manual_converted', 'corrected_automatic'));
""")
    op.execute(_GUARD_FUNCTION)
    for event in ("insert", "update"):
        op.execute(
            f"CREATE TRIGGER trg_level_corrections_operator_guard_{event} "
            f"BEFORE {event.upper()} ON public.level_corrections "
            f"FOR EACH ROW {_WHEN} "
            "EXECUTE FUNCTION public.operator_guard_level_correction_row()"
        )
    op.execute(
        "CREATE TRIGGER trg_level_corrections_operator_guard_truncate "
        "BEFORE TRUNCATE ON public.level_corrections "
        f"FOR EACH STATEMENT {_WHEN} "
        "EXECUTE FUNCTION public.operator_guard_truncate()"
    )


def downgrade() -> None:
    # Bounded lock wait, as 0103: fail instead of deadlocking with a running
    # import or live ingest (the DROP and ALTER need locks on stations). Run it
    # only with imports and ingest stopped.
    op.execute("""
SET LOCAL lock_timeout = '5s';
LOCK TABLE level_corrections IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
 IF EXISTS (SELECT 1 FROM level_corrections) THEN
  RAISE EXCEPTION 'cannot downgrade with retained level corrections';
 END IF;
 IF EXISTS (
  SELECT 1 FROM stations
  WHERE discharge_source <> 'manual_converted' OR level_correction_active
 ) THEN
  RAISE EXCEPTION 'cannot downgrade with non-default station correction settings';
 END IF;
END $$;
DROP TABLE level_corrections;
DROP FUNCTION public.operator_guard_level_correction_row();
ALTER TABLE stations
 DROP CONSTRAINT ck_stations_discharge_source,
 DROP COLUMN discharge_source,
 DROP COLUMN level_correction_active;
RESET lock_timeout;
""")
