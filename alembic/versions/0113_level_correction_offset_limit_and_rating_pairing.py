"""Offset limit 4 m and rating-table pairing of level corrections (Stage 2 M2c).

1. `ck_level_corrections_bounds` is recreated from the 0110 expression with 4.0 in both
   offset places (slope bounds unchanged).
2. `level_correction_validate(...)` (called by the capture/history guard triggers) is
   replaced with `CREATE OR REPLACE` (same signature, owner, `search_path`; grants stay
   and are asserted). Only its two offset limits change: 1 -> 4. It is not itself
   SECURITY DEFINER; its callers are.
3. `level_corrections.rating_curve_id` (nullable) with the composite FK
   `(rating_curve_id, station_id)` to `rating_curves (id, station_id)`, NO ACTION: the
   rating table a correction was derived against; existing rows stay NULL.

Downgrade drops the FK and column, restores the 0110 CHECK and validator body (limit 1)
and refuses while any row has an offset above 1 m.
"""

from alembic import op

revision = "0113"
down_revision = "0112"
branch_labels = None
depends_on = None

_SIGNATURE = "public.level_correction_validate(jsonb,text,uuid,timestamptz,jsonb,uuid)"
_BOUNDS = "ck_level_corrections_bounds"
_FK = "fk_level_corrections_rating_curve"


def _bounds(limit: str) -> str:
    return (
        f"abs(offset_m) <= {limit} AND abs(slope) <= 0.2 AND slope > -1 "
        f"AND (offset_end_m IS NULL OR abs(offset_end_m) <= {limit})"
    )


_VALIDATE_NEW = """
CREATE OR REPLACE FUNCTION public.level_correction_validate(
    d jsonb, raw text, station uuid, at timestamptz, ref jsonb, curve_id uuid)
RETURNS void
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE lc jsonb; cv jsonb; stored public.rating_curves%ROWTYPE;
BEGIN
 IF (d ? 'level_correction') IS NOT TRUE THEN RETURN; END IF;
 lc:=d->'level_correction'; cv:=d->'curve';
 BEGIN
  IF curve_id IS NOT NULL THEN
   -- Bind the embedded validity to the STORED curve (an insert-time check; the
   -- history reader passes NULL: stored evidence must not depend on a table that
   -- can later close a curve).
   SELECT * INTO stored FROM public.rating_curves WHERE id=curve_id;
   IF NOT FOUND
    OR stored.valid_from IS DISTINCT FROM (cv->>'valid_from')::timestamptz
    OR stored.valid_to IS DISTINCT FROM (cv->>'valid_to')::timestamptz
   THEN RAISE EXCEPTION 'invalid level correction evidence'; END IF;
  END IF;
  PERFORM (lc->>'effective_offset_m')::float8,(lc->>'pivot_stage_m')::float8,
   (lc->>'range_min_m')::float8,(lc->>'range_max_m')::float8,
   (lc->>'offset_end_m')::float8;
  IF jsonb_typeof(lc) IS DISTINCT FROM 'object'
   OR NOT lc ?& ARRAY['record_id','station_id','method','offset_m','slope','pivot_stage_m','range_min_m','range_max_m','valid_from','valid_to','effective_offset_m']
   OR (lc->>'method' IS NOT DISTINCT FROM 'linear_time'
    AND NOT lc ? 'offset_end_m')
   OR (SELECT count(*) FROM jsonb_object_keys(lc)) <> (CASE lc->>'method' WHEN 'linear_time' THEN 12 ELSE 11 END)
   OR (SELECT count(*) FROM json_object_keys((raw)::json->'level_correction'))
    <> (CASE lc->>'method' WHEN 'linear_time' THEN 12 ELSE 11 END)
   OR (SELECT count(*) FROM json_object_keys((raw)::json) k
    WHERE k='level_correction') <> 1
   OR NOT (lc->>'method' IN ('constant','linear','linear_time')) IS TRUE
   OR NOT (lc->>'record_id' ~
    '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$') IS TRUE
   OR lc->>'station_id' IS DISTINCT FROM station::text
   OR NOT (jsonb_typeof(lc->'offset_m')='number'
    AND jsonb_typeof(lc->'slope')='number'
    AND jsonb_typeof(lc->'effective_offset_m')='number'
    AND jsonb_typeof(lc->'pivot_stage_m') IN ('number','null')
    AND jsonb_typeof(lc->'range_min_m') IN ('number','null')
    AND jsonb_typeof(lc->'range_max_m') IN ('number','null')
    AND jsonb_typeof(lc->'valid_to') IN ('string','null')) IS TRUE
   OR NOT ((lc->>'offset_m')::float8 BETWEEN -4 AND 4
    AND (lc->>'slope')::float8 BETWEEN -0.2 AND 0.2
    AND ((lc->>'slope')::float8=0 OR abs((lc->>'slope')::float8)>=1e-12)) IS TRUE
   OR NOT (coalesce(abs((lc->>'pivot_stage_m')::float8),0)<=1e6
    AND coalesce(abs((lc->>'range_min_m')::float8),0)<=1e6
    AND coalesce(abs((lc->>'range_max_m')::float8),0)<=1e6) IS TRUE
   OR NOT (CASE lc->>'method'
    WHEN 'constant' THEN (lc->>'slope')::float8=0
     AND lc->'pivot_stage_m'='null'::jsonb
    WHEN 'linear' THEN lc->'pivot_stage_m'<>'null'::jsonb
     AND lc->'range_min_m'<>'null'::jsonb
    WHEN 'linear_time' THEN (lc->>'slope')::float8=0
     AND lc->'pivot_stage_m'='null'::jsonb
     AND lc->'range_min_m'='null'::jsonb
     AND lc->'range_max_m'='null'::jsonb
     AND jsonb_typeof(lc->'valid_to')='string'
     AND jsonb_typeof(lc->'offset_end_m')='number'
     AND abs((lc->>'offset_end_m')::float8)<=4
     AND (lc->>'valid_from')::timestamptz<(lc->>'valid_to')::timestamptz
    ELSE false END) IS TRUE
   OR (lc->'range_min_m'='null'::jsonb) IS DISTINCT FROM
    (lc->'range_max_m'='null'::jsonb)
   OR (lc->'range_min_m'<>'null'::jsonb
    AND (lc->>'range_min_m')::float8>(lc->>'range_max_m')::float8)
   OR NOT (lc->>'valid_from' ~ '^(000[1-9]|00[1-9][0-9]|0[1-9][0-9]{2}|[1-9][0-9]{3})-((0[13578]|1[02])-(0[1-9]|[12][0-9]|3[01])|(0[469]|11)-(0[1-9]|[12][0-9]|30)|02-(0[1-9]|[12][0-9]))T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]([.][0-9]{1,6})?(Z|[+]00:00)$') IS TRUE
   OR (lc->>'valid_to' IS NOT NULL AND NOT (lc->>'valid_to' ~ '^(000[1-9]|00[1-9][0-9]|0[1-9][0-9]{2}|[1-9][0-9]{3})-((0[13578]|1[02])-(0[1-9]|[12][0-9]|3[01])|(0[469]|11)-(0[1-9]|[12][0-9]|30)|02-(0[1-9]|[12][0-9]))T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]([.][0-9]{1,6})?(Z|[+]00:00)$'))
   OR NOT ((lc->>'valid_from')::timestamptz<=at
    AND ((lc->>'valid_to') IS NULL OR at<(lc->>'valid_to')::timestamptz)) IS TRUE
   OR jsonb_typeof(cv) IS DISTINCT FROM 'object'
   OR NOT (cv->>'valid_from' ~ '^(000[1-9]|00[1-9][0-9]|0[1-9][0-9]{2}|[1-9][0-9]{3})-((0[13578]|1[02])-(0[1-9]|[12][0-9]|3[01])|(0[469]|11)-(0[1-9]|[12][0-9]|30)|02-(0[1-9]|[12][0-9]))T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]([.][0-9]{1,6})?(Z|[+]00:00)$') IS TRUE
   OR (cv->>'valid_to' IS NOT NULL AND NOT (cv->>'valid_to' ~ '^(000[1-9]|00[1-9][0-9]|0[1-9][0-9]{2}|[1-9][0-9]{3})-((0[13578]|1[02])-(0[1-9]|[12][0-9]|3[01])|(0[469]|11)-(0[1-9]|[12][0-9]|30)|02-(0[1-9]|[12][0-9]))T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]([.][0-9]{1,6})?(Z|[+]00:00)$'))
   OR NOT ((cv->>'valid_from')::timestamptz<=at
    AND ((cv->>'valid_to') IS NULL OR at<(cv->>'valid_to')::timestamptz)) IS TRUE
   OR (lc->>'effective_offset_m')::float8 IS DISTINCT FROM (CASE WHEN
    ref->>'basis'='owner_assumed_same_zero' THEN 0::float8
    ELSE (ref->>'offset_m')::float8 END)
  THEN RAISE EXCEPTION 'invalid level correction evidence'; END IF;
 EXCEPTION WHEN data_exception THEN
  RAISE EXCEPTION 'invalid level correction evidence';
 END;
END $fn$;
"""

_VALIDATE_OLD = """
CREATE OR REPLACE FUNCTION public.level_correction_validate(
    d jsonb, raw text, station uuid, at timestamptz, ref jsonb, curve_id uuid)
RETURNS void
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE lc jsonb; cv jsonb; stored public.rating_curves%ROWTYPE;
BEGIN
 IF (d ? 'level_correction') IS NOT TRUE THEN RETURN; END IF;
 lc:=d->'level_correction'; cv:=d->'curve';
 BEGIN
  IF curve_id IS NOT NULL THEN
   -- Bind the embedded validity to the STORED curve (an insert-time check; the
   -- history reader passes NULL: stored evidence must not depend on a table that
   -- can later close a curve).
   SELECT * INTO stored FROM public.rating_curves WHERE id=curve_id;
   IF NOT FOUND
    OR stored.valid_from IS DISTINCT FROM (cv->>'valid_from')::timestamptz
    OR stored.valid_to IS DISTINCT FROM (cv->>'valid_to')::timestamptz
   THEN RAISE EXCEPTION 'invalid level correction evidence'; END IF;
  END IF;
  PERFORM (lc->>'effective_offset_m')::float8,(lc->>'pivot_stage_m')::float8,
   (lc->>'range_min_m')::float8,(lc->>'range_max_m')::float8,
   (lc->>'offset_end_m')::float8;
  IF jsonb_typeof(lc) IS DISTINCT FROM 'object'
   OR NOT lc ?& ARRAY['record_id','station_id','method','offset_m','slope','pivot_stage_m','range_min_m','range_max_m','valid_from','valid_to','effective_offset_m']
   OR (lc->>'method' IS NOT DISTINCT FROM 'linear_time'
    AND NOT lc ? 'offset_end_m')
   OR (SELECT count(*) FROM jsonb_object_keys(lc)) <> (CASE lc->>'method' WHEN 'linear_time' THEN 12 ELSE 11 END)
   OR (SELECT count(*) FROM json_object_keys((raw)::json->'level_correction'))
    <> (CASE lc->>'method' WHEN 'linear_time' THEN 12 ELSE 11 END)
   OR (SELECT count(*) FROM json_object_keys((raw)::json) k
    WHERE k='level_correction') <> 1
   OR NOT (lc->>'method' IN ('constant','linear','linear_time')) IS TRUE
   OR NOT (lc->>'record_id' ~
    '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$') IS TRUE
   OR lc->>'station_id' IS DISTINCT FROM station::text
   OR NOT (jsonb_typeof(lc->'offset_m')='number'
    AND jsonb_typeof(lc->'slope')='number'
    AND jsonb_typeof(lc->'effective_offset_m')='number'
    AND jsonb_typeof(lc->'pivot_stage_m') IN ('number','null')
    AND jsonb_typeof(lc->'range_min_m') IN ('number','null')
    AND jsonb_typeof(lc->'range_max_m') IN ('number','null')
    AND jsonb_typeof(lc->'valid_to') IN ('string','null')) IS TRUE
   OR NOT ((lc->>'offset_m')::float8 BETWEEN -1 AND 1
    AND (lc->>'slope')::float8 BETWEEN -0.2 AND 0.2
    AND ((lc->>'slope')::float8=0 OR abs((lc->>'slope')::float8)>=1e-12)) IS TRUE
   OR NOT (coalesce(abs((lc->>'pivot_stage_m')::float8),0)<=1e6
    AND coalesce(abs((lc->>'range_min_m')::float8),0)<=1e6
    AND coalesce(abs((lc->>'range_max_m')::float8),0)<=1e6) IS TRUE
   OR NOT (CASE lc->>'method'
    WHEN 'constant' THEN (lc->>'slope')::float8=0
     AND lc->'pivot_stage_m'='null'::jsonb
    WHEN 'linear' THEN lc->'pivot_stage_m'<>'null'::jsonb
     AND lc->'range_min_m'<>'null'::jsonb
    WHEN 'linear_time' THEN (lc->>'slope')::float8=0
     AND lc->'pivot_stage_m'='null'::jsonb
     AND lc->'range_min_m'='null'::jsonb
     AND lc->'range_max_m'='null'::jsonb
     AND jsonb_typeof(lc->'valid_to')='string'
     AND jsonb_typeof(lc->'offset_end_m')='number'
     AND abs((lc->>'offset_end_m')::float8)<=1
     AND (lc->>'valid_from')::timestamptz<(lc->>'valid_to')::timestamptz
    ELSE false END) IS TRUE
   OR (lc->'range_min_m'='null'::jsonb) IS DISTINCT FROM
    (lc->'range_max_m'='null'::jsonb)
   OR (lc->'range_min_m'<>'null'::jsonb
    AND (lc->>'range_min_m')::float8>(lc->>'range_max_m')::float8)
   OR NOT (lc->>'valid_from' ~ '^(000[1-9]|00[1-9][0-9]|0[1-9][0-9]{2}|[1-9][0-9]{3})-((0[13578]|1[02])-(0[1-9]|[12][0-9]|3[01])|(0[469]|11)-(0[1-9]|[12][0-9]|30)|02-(0[1-9]|[12][0-9]))T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]([.][0-9]{1,6})?(Z|[+]00:00)$') IS TRUE
   OR (lc->>'valid_to' IS NOT NULL AND NOT (lc->>'valid_to' ~ '^(000[1-9]|00[1-9][0-9]|0[1-9][0-9]{2}|[1-9][0-9]{3})-((0[13578]|1[02])-(0[1-9]|[12][0-9]|3[01])|(0[469]|11)-(0[1-9]|[12][0-9]|30)|02-(0[1-9]|[12][0-9]))T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]([.][0-9]{1,6})?(Z|[+]00:00)$'))
   OR NOT ((lc->>'valid_from')::timestamptz<=at
    AND ((lc->>'valid_to') IS NULL OR at<(lc->>'valid_to')::timestamptz)) IS TRUE
   OR jsonb_typeof(cv) IS DISTINCT FROM 'object'
   OR NOT (cv->>'valid_from' ~ '^(000[1-9]|00[1-9][0-9]|0[1-9][0-9]{2}|[1-9][0-9]{3})-((0[13578]|1[02])-(0[1-9]|[12][0-9]|3[01])|(0[469]|11)-(0[1-9]|[12][0-9]|30)|02-(0[1-9]|[12][0-9]))T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]([.][0-9]{1,6})?(Z|[+]00:00)$') IS TRUE
   OR (cv->>'valid_to' IS NOT NULL AND NOT (cv->>'valid_to' ~ '^(000[1-9]|00[1-9][0-9]|0[1-9][0-9]{2}|[1-9][0-9]{3})-((0[13578]|1[02])-(0[1-9]|[12][0-9]|3[01])|(0[469]|11)-(0[1-9]|[12][0-9]|30)|02-(0[1-9]|[12][0-9]))T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]([.][0-9]{1,6})?(Z|[+]00:00)$'))
   OR NOT ((cv->>'valid_from')::timestamptz<=at
    AND ((cv->>'valid_to') IS NULL OR at<(cv->>'valid_to')::timestamptz)) IS TRUE
   OR (lc->>'effective_offset_m')::float8 IS DISTINCT FROM (CASE WHEN
    ref->>'basis'='owner_assumed_same_zero' THEN 0::float8
    ELSE (ref->>'offset_m')::float8 END)
  THEN RAISE EXCEPTION 'invalid level correction evidence'; END IF;
 EXCEPTION WHEN data_exception THEN
  RAISE EXCEPTION 'invalid level correction evidence';
 END;
END $fn$;
"""

_ASSERT_GRANTS = """
DO $$
BEGIN
    IF has_function_privilege('public', '{sig}', 'EXECUTE') THEN
        RAISE EXCEPTION 'level_correction_validate is executable by PUBLIC';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sapphire_worker')
       AND NOT has_function_privilege('sapphire_worker', '{sig}', 'EXECUTE') THEN
        RAISE EXCEPTION 'sapphire_worker lost EXECUTE on level_correction_validate';
    END IF;
END $$;
""".replace("{sig}", _SIGNATURE)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("LOCK TABLE public.level_corrections IN ACCESS EXCLUSIVE MODE")
    op.execute(
        f"ALTER TABLE public.level_corrections DROP CONSTRAINT {_BOUNDS}, "
        f"ADD CONSTRAINT {_BOUNDS} CHECK ({_bounds('4.0')})"
    )
    op.execute(_VALIDATE_NEW)
    op.execute(_ASSERT_GRANTS)
    op.execute(
        "ALTER TABLE public.level_corrections ADD COLUMN rating_curve_id uuid, "
        f"ADD CONSTRAINT {_FK} FOREIGN KEY (rating_curve_id, station_id) "
        "REFERENCES public.rating_curves (id, station_id) ON DELETE NO ACTION"
    )
    op.execute("RESET lock_timeout")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("LOCK TABLE public.level_corrections IN ACCESS EXCLUSIVE MODE")
    op.execute("""
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.level_corrections
               WHERE abs(offset_m) > 1.0 OR abs(offset_end_m) > 1.0) THEN
        RAISE EXCEPTION
            'a level correction has an offset above 1 m; downgrade refused';
    END IF;
END $$;
""")
    op.execute(
        f"ALTER TABLE public.level_corrections DROP CONSTRAINT {_FK}, "
        "DROP COLUMN rating_curve_id"
    )
    op.execute(_VALIDATE_OLD)
    op.execute(_ASSERT_GRANTS)
    op.execute(
        f"ALTER TABLE public.level_corrections DROP CONSTRAINT {_BOUNDS}, "
        f"ADD CONSTRAINT {_BOUNDS} CHECK ({_bounds('1.0')})"
    )
    op.execute("RESET lock_timeout")
