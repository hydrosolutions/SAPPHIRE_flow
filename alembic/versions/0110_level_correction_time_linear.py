"""Time-linear level correction `linear_time` (level-correction time-linear plan M-T1).

A third method whose offset drifts linearly from `offset_m` at `valid_from` to the new
column `offset_end_m` at `valid_to` (an end date is required; nothing applies outside
the half-open period). It is a pure time shift: no pivot, slope or stage range, still
clamped at +-1 m. `basis` now describes the evidence, not the shape: any method may be
surveyed or estimated, and a surveyed `linear` states its stage range.

Table: `offset_end_m`, and the five CHECKs `method`, `finite`, `bounds`, `shape`,
`range` and `survey` are replaced to the plan's method x basis matrix (old rows,
which have `offset_end_m` NULL, satisfy them unchanged).

Protected functions (SECURITY DEFINER callers patched in place, as 0106 and 0108 do):

* `level_correction_validate(...)` keeps its signature (`CREATE OR REPLACE`, owner and
  grants stay). The method CASE has three explicit branches; the stored evidence has
  exactly 11 fields, or 12 for `linear_time` (also in the raw text).
* `level_correction_apply` gains a third argument, the measurement instant, because
  the time-linear residual depends on it. It is a NEW object, so it starts with PUBLIC
  EXECUTE: this migration revokes that and grants the worker only. The old
  two-argument function is dropped after both callers (`forecast_rating_input_history`
  and `provisional_discharge_insert`) are patched to the new one. `constant` and
  `linear` branches are textually unchanged.

Known edges: `level_correction_apply` can still raise (instead of returning NULL) on
a hand-edited non-leap 29 February in `valid_from`/`valid_to`; the store path refuses
such evidence in `level_correction_validate`. The tightened timestamp regex (no hour
24, no year 0000, ...) could in theory reject legacy evidence that used them; none
exists (no writer role yet).

The downgrade refuses (before any restore) while any `linear_time` row or evidence, an
`offset_end_m` value, or a surveyed non-constant record exists.
"""

from alembic import op

revision = "0110"
down_revision = "0109"
branch_labels = None
depends_on = None

_KEYS = (
    "'record_id','station_id','method','offset_m','slope','pivot_stage_m',"
    "'range_min_m','range_max_m','valid_from','valid_to','effective_offset_m'"
)
_OLD_TIME = (
    "'^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    "([.][0-9]{1,6})?(Z|[+]00:00)$'"
)
# Python's `datetime.fromisoformat` is the reference: no hour 24, no second 60, no
# year 0000, month 13, no day 31 in a 30-day month (a non-leap 29 February is left
# to the cast).
_TIME = (
    "'^(000[1-9]|00[1-9][0-9]|0[1-9][0-9]{2}|[1-9][0-9]{3})"
    "-((0[13578]|1[02])-(0[1-9]|[12][0-9]|3[01])"
    "|(0[469]|11)-(0[1-9]|[12][0-9]|30)|02-(0[1-9]|[12][0-9]))"
    "T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]"
    "([.][0-9]{1,6})?(Z|[+]00:00)$'"
)
# 11 stored fields; `linear_time` evidence carries a 12th, `offset_end_m`.
_COUNT = "(CASE lc->>'method' WHEN 'linear_time' THEN 12 ELSE 11 END)"

# The 0108 validation with: the method list, three explicit method branches (the old
# ELSE meant linear), the 12th field for `linear_time` in the key list and in both key
# counts, and `offset_end_m` in the float8 pre-cast.
_VALIDATE_FUNCTION = f"""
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
   OR NOT lc ?& ARRAY[{_KEYS}]
   OR (lc->>'method' IS NOT DISTINCT FROM 'linear_time'
    AND NOT lc ? 'offset_end_m')
   OR (SELECT count(*) FROM jsonb_object_keys(lc)) <> {_COUNT}
   OR (SELECT count(*) FROM json_object_keys((raw)::json->'level_correction'))
    <> {_COUNT}
   OR (SELECT count(*) FROM json_object_keys((raw)::json) k
    WHERE k='level_correction') <> 1
   OR NOT (lc->>'method' IN ('constant','linear','linear_time')) IS TRUE
   OR NOT (lc->>'record_id' ~
    '^[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}$') IS TRUE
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
   OR NOT (lc->>'valid_from' ~ {_TIME}) IS TRUE
   OR (lc->>'valid_to' IS NOT NULL AND NOT (lc->>'valid_to' ~ {_TIME}))
   OR NOT ((lc->>'valid_from')::timestamptz<=at
    AND ((lc->>'valid_to') IS NULL OR at<(lc->>'valid_to')::timestamptz)) IS TRUE
   OR jsonb_typeof(cv) IS DISTINCT FROM 'object'
   OR NOT (cv->>'valid_from' ~ {_TIME}) IS TRUE
   OR (cv->>'valid_to' IS NOT NULL AND NOT (cv->>'valid_to' ~ {_TIME}))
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

# Time-aware correction. NULL-safe like the old one. The `constant` / `linear` branch
# is the 0108 text unchanged. The `linear_time` branch needs the instant inside
# [valid_from, valid_to) (otherwise NULL, a refusal in every caller).
_APPLY_FUNCTION = f"""
CREATE FUNCTION public.level_correction_apply(level float8, lc jsonb, at timestamptz)
RETURNS float8
LANGUAGE sql STABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT CASE
        WHEN lc IS NULL THEN level
        WHEN lc->>'method' IS NOT DISTINCT FROM 'linear_time' THEN (CASE
            WHEN NOT lc ?& ARRAY['offset_m','offset_end_m','valid_from','valid_to']
                THEN NULL
            WHEN jsonb_typeof(lc->'offset_m') IS DISTINCT FROM 'number'
                OR jsonb_typeof(lc->'offset_end_m') IS DISTINCT FROM 'number'
                OR (lc->>'valid_from' ~ {_TIME}) IS NOT TRUE
                OR (lc->>'valid_to' ~ {_TIME}) IS NOT TRUE THEN NULL
            WHEN ((lc->>'valid_from')::timestamptz <= at
                AND at < (lc->>'valid_to')::timestamptz) IS NOT TRUE THEN NULL
            ELSE level + greatest(-1::float8, least(1::float8,
                (lc->>'offset_m')::float8
                + (CASE
                    -- A difference below 1e-280 m is zero (PostgreSQL raises on a
                    -- float8 product that underflows; the instant fraction is at
                    -- least ~1e-19 even over the widest timestamptz span, so a
                    -- larger difference keeps the product above ~1e-299).
                    WHEN abs((lc->>'offset_end_m')::float8
                        - (lc->>'offset_m')::float8) < 1e-280 THEN 0::float8
                    ELSE ((lc->>'offset_end_m')::float8 - (lc->>'offset_m')::float8)
                        * (extract(epoch FROM at - (lc->>'valid_from')::timestamptz)
                            ::float8 / extract(epoch FROM
                            (lc->>'valid_to')::timestamptz
                            - (lc->>'valid_from')::timestamptz)::float8)
                    END)))
            END)
        WHEN NOT lc ?& ARRAY['offset_m','slope','pivot_stage_m','range_min_m',
            'range_max_m'] THEN NULL
        WHEN jsonb_typeof(lc->'offset_m') IS DISTINCT FROM 'number'
            OR jsonb_typeof(lc->'slope') IS DISTINCT FROM 'number'
            OR jsonb_typeof(lc->'pivot_stage_m') NOT IN ('number','null')
            OR jsonb_typeof(lc->'range_min_m') NOT IN ('number','null')
            OR jsonb_typeof(lc->'range_max_m') NOT IN ('number','null')
            OR (lc->'range_min_m' = 'null'::jsonb)
                IS DISTINCT FROM (lc->'range_max_m' = 'null'::jsonb)
            OR (lc->'pivot_stage_m' = 'null'::jsonb
                AND (lc->>'slope')::float8 <> 0) THEN NULL
        ELSE level + greatest(-1::float8, least(1::float8,
            (lc->>'offset_m')::float8 + (lc->>'slope')::float8 * (
                CASE WHEN abs(CASE WHEN lc->'range_min_m' <> 'null'::jsonb
                    THEN least(greatest(level, (lc->>'range_min_m')::float8),
                        (lc->>'range_max_m')::float8) ELSE level END
                    - coalesce((lc->>'pivot_stage_m')::float8, 0::float8)) < 1e-12
                THEN 0::float8 ELSE
                    CASE WHEN lc->'range_min_m' <> 'null'::jsonb
                    THEN least(greatest(level, (lc->>'range_min_m')::float8),
                        (lc->>'range_max_m')::float8) ELSE level END
                    - coalesce((lc->>'pivot_stage_m')::float8, 0::float8) END)))
    END
$$;
"""

_OLD_VALIDATE_FUNCTION = f"""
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
   (lc->>'range_min_m')::float8,(lc->>'range_max_m')::float8;
  IF jsonb_typeof(lc) IS DISTINCT FROM 'object'
   OR NOT lc ?& ARRAY[{_KEYS}]
   OR (SELECT count(*) FROM jsonb_object_keys(lc)) <> 11
   OR (SELECT count(*) FROM json_object_keys((raw)::json->'level_correction')) <> 11
   OR (SELECT count(*) FROM json_object_keys((raw)::json) k
    WHERE k='level_correction') <> 1
   OR NOT (lc->>'method' IN ('constant','linear')) IS TRUE
   OR NOT (lc->>'record_id' ~
    '^[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}$') IS TRUE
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
    ELSE lc->'pivot_stage_m'<>'null'::jsonb
     AND lc->'range_min_m'<>'null'::jsonb END) IS TRUE
   OR (lc->'range_min_m'='null'::jsonb) IS DISTINCT FROM
    (lc->'range_max_m'='null'::jsonb)
   OR (lc->'range_min_m'<>'null'::jsonb
    AND (lc->>'range_min_m')::float8>(lc->>'range_max_m')::float8)
   OR NOT (lc->>'valid_from' ~ {_OLD_TIME}) IS TRUE
   OR (lc->>'valid_to' IS NOT NULL AND NOT (lc->>'valid_to' ~ {_OLD_TIME}))
   OR NOT ((lc->>'valid_from')::timestamptz<=at
    AND ((lc->>'valid_to') IS NULL OR at<(lc->>'valid_to')::timestamptz)) IS TRUE
   OR jsonb_typeof(cv) IS DISTINCT FROM 'object'
   OR NOT (cv->>'valid_from' ~ {_OLD_TIME}) IS TRUE
   OR (cv->>'valid_to' IS NOT NULL AND NOT (cv->>'valid_to' ~ {_OLD_TIME}))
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

_OLD_APPLY_FUNCTION = """
CREATE FUNCTION public.level_correction_apply(level float8, lc jsonb) RETURNS float8
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT CASE
        WHEN lc IS NULL THEN level
        WHEN NOT lc ?& ARRAY['offset_m','slope','pivot_stage_m','range_min_m',
            'range_max_m'] THEN NULL
        WHEN jsonb_typeof(lc->'offset_m') IS DISTINCT FROM 'number'
            OR jsonb_typeof(lc->'slope') IS DISTINCT FROM 'number'
            OR jsonb_typeof(lc->'pivot_stage_m') NOT IN ('number','null')
            OR jsonb_typeof(lc->'range_min_m') NOT IN ('number','null')
            OR jsonb_typeof(lc->'range_max_m') NOT IN ('number','null')
            OR (lc->'range_min_m' = 'null'::jsonb)
                IS DISTINCT FROM (lc->'range_max_m' = 'null'::jsonb)
            OR (lc->'pivot_stage_m' = 'null'::jsonb
                AND (lc->>'slope')::float8 <> 0) THEN NULL
        ELSE level + greatest(-1::float8, least(1::float8,
            (lc->>'offset_m')::float8 + (lc->>'slope')::float8 * (
                CASE WHEN abs(CASE WHEN lc->'range_min_m' <> 'null'::jsonb
                    THEN least(greatest(level, (lc->>'range_min_m')::float8),
                        (lc->>'range_max_m')::float8) ELSE level END
                    - coalesce((lc->>'pivot_stage_m')::float8, 0::float8)) < 1e-12
                THEN 0::float8 ELSE
                    CASE WHEN lc->'range_min_m' <> 'null'::jsonb
                    THEN least(greatest(level, (lc->>'range_min_m')::float8),
                        (lc->>'range_max_m')::float8) ELSE level END
                    - coalesce((lc->>'pivot_stage_m')::float8, 0::float8) END)))
    END
$$;
"""


_GRANTS = """
REVOKE ALL ON FUNCTION public.level_correction_apply(float8, jsonb, timestamptz)
    FROM PUBLIC;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sapphire_worker') THEN
        GRANT EXECUTE ON FUNCTION
            public.level_correction_apply(float8, jsonb, timestamptz)
            TO sapphire_worker;
    END IF;
END $$;
"""

_OLD_GRANTS = """
REVOKE ALL ON FUNCTION public.level_correction_apply(float8, jsonb) FROM PUBLIC;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sapphire_worker') THEN
        GRANT EXECUTE ON FUNCTION public.level_correction_apply(float8, jsonb)
            TO sapphire_worker;
    END IF;
END $$;
"""

_HISTORY_OLD = "adjusted_level, d->'level_correction');"
_HISTORY_NEW = "adjusted_level, d->'level_correction', r.timestamp);"
_TRIGGER_OLD = (
    "public.level_correction_apply(o.value + transform, d->'level_correction') "
)
_TRIGGER_NEW = (
    "public.level_correction_apply(o.value + transform, d->'level_correction', "
    "o.timestamp) "
)

# (signature, [(old fragment, new fragment), ...]); every old fragment is unique in the
# stored 0108 definition (asserted at run time).
_PATCHES: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "forecast_rating_input_history(uuid)",
        ((_HISTORY_OLD, _HISTORY_NEW),),
    ),
    (
        "provisional_discharge_insert()",
        (
            (_TRIGGER_OLD + ">=", _TRIGGER_NEW + ">="),
            (_TRIGGER_OLD + "<=", _TRIGGER_NEW + "<="),
        ),
    ),
)


def _patch(*, upgrade: bool) -> None:
    for signature, pairs in _PATCHES if upgrade else reversed(_PATCHES):
        for old, new in pairs if upgrade else ((n, o) for o, n in reversed(pairs)):
            op.execute(f"""
DO $patch$
DECLARE definition text;
BEGIN
    definition := pg_get_functiondef('public.{signature}'::regprocedure);
    IF length(definition) - length(replace(definition, $before${old}$before$, ''))
        <> length($before${old}$before$) THEN
        RAISE EXCEPTION 'unexpected protected function body for {signature}';
    END IF;
    EXECUTE replace(definition, $before${old}$before$, $after${new}$after$);
END $patch$;
""")


_CHECKS = ("method", "finite", "bounds", "shape", "range", "survey")
_FINITE_COLUMNS = ("pivot_stage_m", "range_min_m", "range_max_m")
_FINITE_PREFIX = (
    "offset_m NOT IN ('NaN'::float8, 'Infinity'::float8, '-Infinity'::float8) "
    "AND slope NOT IN ('NaN'::float8, 'Infinity'::float8, '-Infinity'::float8)"
)


def _finite(columns: tuple[str, ...]) -> str:
    return _FINITE_PREFIX + "".join(
        f" AND {c} IS DISTINCT FROM '{v}'::float8"
        for c in columns
        for v in ("NaN", "Infinity", "-Infinity")
    )


_NEW_CHECKS = {
    "method": "method IN ('constant', 'linear', 'linear_time')",
    "finite": _finite((*_FINITE_COLUMNS, "offset_end_m")),
    "bounds": (
        "abs(offset_m) <= 1.0 AND abs(slope) <= 0.2 AND slope > -1 "
        "AND (offset_end_m IS NULL OR abs(offset_end_m) <= 1.0)"
    ),
    "shape": (
        "(method = 'constant' AND slope = 0 AND pivot_stage_m IS NULL "
        "AND offset_end_m IS NULL) "
        "OR (method = 'linear' AND pivot_stage_m IS NOT NULL "
        "AND offset_end_m IS NULL) "
        "OR (method = 'linear_time' AND slope = 0 AND pivot_stage_m IS NULL "
        "AND offset_end_m IS NOT NULL AND valid_to IS NOT NULL)"
    ),
    "range": (
        "(basis = 'estimated_from_pairs' "
        "AND fit_start IS NOT NULL AND fit_end IS NOT NULL AND fit_start < fit_end "
        "AND ((method IN ('constant', 'linear') AND range_min_m IS NOT NULL "
        "AND range_max_m IS NOT NULL AND range_min_m <= range_max_m) "
        "OR (method = 'linear_time' AND range_min_m IS NULL "
        "AND range_max_m IS NULL))) "
        "OR (basis = 'surveyed_datum' "
        "AND ((method IN ('constant', 'linear_time') AND range_min_m IS NULL "
        "AND range_max_m IS NULL) "
        "OR (method = 'linear' AND range_min_m IS NOT NULL "
        "AND range_max_m IS NOT NULL AND range_min_m <= range_max_m)))"
    ),
    "survey": (
        "(basis = 'surveyed_datum' "
        "AND surveyed_by IS NOT NULL AND length(btrim(surveyed_by)) > 0 "
        "AND survey_date IS NOT NULL) "
        "OR (basis = 'estimated_from_pairs' "
        "AND surveyed_by IS NULL AND survey_date IS NULL)"
    ),
}
_OLD_CHECKS = {
    "method": "method IN ('constant', 'linear')",
    "finite": _finite(_FINITE_COLUMNS),
    "bounds": "abs(offset_m) <= 1.0 AND abs(slope) <= 0.2 AND slope > -1",
    "shape": (
        "(method = 'constant' AND slope = 0 AND pivot_stage_m IS NULL) "
        "OR (method = 'linear' AND pivot_stage_m IS NOT NULL)"
    ),
    "range": (
        "(basis = 'estimated_from_pairs' AND range_min_m IS NOT NULL "
        "AND range_max_m IS NOT NULL AND range_min_m <= range_max_m "
        "AND fit_start IS NOT NULL AND fit_end IS NOT NULL AND fit_start < fit_end) "
        "OR (basis = 'surveyed_datum' AND range_min_m IS NULL "
        "AND range_max_m IS NULL)"
    ),
    "survey": (
        "(basis = 'surveyed_datum' AND method = 'constant' "
        "AND surveyed_by IS NOT NULL AND length(btrim(surveyed_by)) > 0 "
        "AND survey_date IS NOT NULL) "
        "OR (basis = 'estimated_from_pairs' "
        "AND surveyed_by IS NULL AND survey_date IS NULL)"
    ),
}


def _swap_checks(checks: dict[str, str]) -> None:
    drops = ", ".join(f"DROP CONSTRAINT ck_level_corrections_{n}" for n in _CHECKS)
    adds = ", ".join(
        f"ADD CONSTRAINT ck_level_corrections_{n} CHECK ({checks[n]})" for n in _CHECKS
    )
    op.execute(f"ALTER TABLE public.level_corrections {drops}, {adds}")


def upgrade() -> None:
    # Bounded lock wait (as 0104): fail instead of deadlocking with a running import or
    # ingest. Locks are taken before any change; both evidence tables as in 0108.
    op.execute("""
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.level_corrections IN ACCESS EXCLUSIVE MODE;
LOCK TABLE public.rating_derived_discharge, public.provisional_discharges
    IN SHARE ROW EXCLUSIVE MODE;
ALTER TABLE public.level_corrections ADD COLUMN offset_end_m double precision;
""")
    _swap_checks(_NEW_CHECKS)
    op.execute(_APPLY_FUNCTION)
    op.execute(_GRANTS)
    op.execute(_VALIDATE_FUNCTION)
    _patch(upgrade=True)
    op.execute("""
DROP FUNCTION public.level_correction_apply(float8, jsonb);
RESET lock_timeout;
""")


def downgrade() -> None:
    op.execute("""
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.level_corrections, public.rating_derived_discharge,
    public.provisional_discharges IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.level_corrections
               WHERE method = 'linear_time' OR offset_end_m IS NOT NULL
                  OR (basis = 'surveyed_datum' AND method <> 'constant')) THEN
        RAISE EXCEPTION
            'time-linear or surveyed non-constant corrections exist; downgrade refused';
    END IF;
    IF EXISTS (SELECT 1 FROM public.rating_derived_discharge
               WHERE content::jsonb->'level_correction'->>'method' = 'linear_time')
       OR EXISTS (SELECT 1 FROM public.provisional_discharges
               WHERE content::jsonb->'level_correction'->>'method' = 'linear_time')
    THEN
        RAISE EXCEPTION
            'time-linear correction lineage is retained evidence; downgrade refused';
    END IF;
END $$;
""")
    op.execute(_OLD_APPLY_FUNCTION)
    op.execute(_OLD_GRANTS)
    op.execute(_OLD_VALIDATE_FUNCTION)
    _patch(upgrade=False)
    op.execute(
        "DROP FUNCTION public.level_correction_apply(float8, jsonb, timestamptz)"
    )
    _swap_checks(_OLD_CHECKS)
    op.execute("""
ALTER TABLE public.level_corrections DROP COLUMN offset_end_m;
RESET lock_timeout;
""")
