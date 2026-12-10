"""Frozen level-correction lineage in derived-discharge evidence (Plan 545 M6a).

Evidence rows may carry one optional top-level key, `level_correction` (record
id, method, numeric parameters, validity and the effective offset frame it was
applied in). Two protected functions learn about it and nothing else changes:

* `native_rating_capture_guard()` (insert trigger, 0080) validates the key's shape
  and that the record covered the measurement instant;
* `forecast_rating_input_history(uuid)` (SECURITY DEFINER, 0095) validates the same
  and recomputes the corrected level, so its extrapolation check uses the level
  the discharge was rated at. Absent key means no correction, exactly as before.

Both are patched in place from their stored definitions (as 0106 does), so
SECURITY DEFINER, `search_path`, `TimeZone`, owner and grants are preserved by
construction. No table, column, trigger or grant is added or changed. The lineage
of a protected provisional row lives in its `content` text (hash-bound by its
fingerprint), so it needs no column.
"""

from alembic import op

revision = "0108"
down_revision = "0107"
branch_labels = None
depends_on = None

_KEYS = (
    "'record_id','method','offset_m','slope','pivot_stage_m','range_min_m',"
    "'range_max_m','valid_from','valid_to','effective_offset_m'"
)
_TIME = (
    "'^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    "([.][0-9]{1,6})?(Z|[+]00:00)$'"
)


def _shape_check(timestamp: str) -> str:
    """plpgsql statements that refuse a malformed `level_correction` object in
    jsonb variable `d`, using variable `lc` and measurement instant `timestamp`."""
    return f"""
 IF d ? 'level_correction' THEN
  lc:=d->'level_correction';
  IF jsonb_typeof(lc) IS DISTINCT FROM 'object'
   OR NOT lc ?& ARRAY[{_KEYS}]
   OR (SELECT count(*) FROM jsonb_object_keys(lc)) <> 10
   OR NOT (lc->>'method' IN ('constant','linear')) IS TRUE
   OR NOT (lc->>'record_id' ~
    '^[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}$') IS TRUE
   OR NOT (jsonb_typeof(lc->'offset_m')='number'
    AND jsonb_typeof(lc->'slope')='number'
    AND jsonb_typeof(lc->'effective_offset_m')='number'
    AND jsonb_typeof(lc->'pivot_stage_m') IN ('number','null')
    AND jsonb_typeof(lc->'range_min_m') IN ('number','null')
    AND jsonb_typeof(lc->'range_max_m') IN ('number','null')
    AND jsonb_typeof(lc->'valid_to') IN ('string','null')) IS TRUE
   OR NOT ((lc->>'offset_m')::float8 BETWEEN -1 AND 1
    AND (lc->>'slope')::float8 BETWEEN -0.2 AND 0.2) IS TRUE
   OR NOT (CASE lc->>'method'
    WHEN 'constant' THEN (lc->>'slope')::float8=0
     AND lc->'pivot_stage_m'='null'::jsonb
    ELSE lc->'pivot_stage_m'<>'null'::jsonb END) IS TRUE
   OR (lc->'range_min_m'='null'::jsonb) IS DISTINCT FROM
    (lc->'range_max_m'='null'::jsonb)
   OR (lc->'range_min_m'<>'null'::jsonb
    AND (lc->>'range_min_m')::float8>(lc->>'range_max_m')::float8)
   OR NOT (lc->>'valid_from' ~ {_TIME}) IS TRUE
   OR (lc->>'valid_to' IS NOT NULL AND NOT (lc->>'valid_to' ~ {_TIME}))
   OR NOT ((lc->>'valid_from')::timestamptz<={timestamp}
    AND ((lc->>'valid_to') IS NULL
     OR {timestamp}<(lc->>'valid_to')::timestamptz)) IS TRUE
  THEN RAISE EXCEPTION 'invalid level correction evidence'; END IF;
 END IF;"""


_GUARD_ANCHOR = "d:=NEW.content::jsonb;"
_GUARD_DECLARE = "DECLARE d jsonb; c public.native_measurement_captures%ROWTYPE;"

_HISTORY_DECLARE = " adjusted_level float8; low_level float8; high_level float8;"
_HISTORY_ANCHOR = "THEN 0 ELSE (ref->>'offset_m')::float8 END;"
_HISTORY_CORRECTION = f"""
    IF d ? 'level_correction' THEN
     {_shape_check("r.timestamp")}
     IF (lc->>'effective_offset_m')::float8 IS DISTINCT FROM (CASE WHEN
      'owner_assumed_same_zero_unverified'=ANY(warnings) THEN 0::float8
      ELSE (ref->>'offset_m')::float8 END)
     THEN RAISE EXCEPTION 'rating history reference'; END IF;
     held:=adjusted_level;
     IF lc->'range_min_m'<>'null'::jsonb THEN
      held:=least(greatest(adjusted_level,(lc->>'range_min_m')::float8),
       (lc->>'range_max_m')::float8);
     END IF;
     resid:=(lc->>'offset_m')::float8+(lc->>'slope')::float8*
      (held-coalesce((lc->>'pivot_stage_m')::float8,0::float8));
     adjusted_level:=adjusted_level+greatest(-1::float8,least(1::float8,resid));
    END IF;"""

# (signature, [(old fragment, new fragment), ...]); every old fragment is unique.
_PATCHES: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "native_rating_capture_guard()",
        (
            (_GUARD_DECLARE, _GUARD_DECLARE + " lc jsonb;"),
            (_GUARD_ANCHOR, _GUARD_ANCHOR + _shape_check("NEW.timestamp")),
        ),
    ),
    (
        "forecast_rating_input_history(uuid)",
        (
            (
                _HISTORY_DECLARE,
                _HISTORY_DECLARE + " lc jsonb; held float8; resid float8;",
            ),
            (_HISTORY_ANCHOR, _HISTORY_ANCHOR + _HISTORY_CORRECTION),
        ),
    ),
)


def _patch(*, upgrade: bool) -> None:
    for signature, pairs in _PATCHES:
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


def upgrade() -> None:
    _patch(upgrade=True)


def downgrade() -> None:
    op.execute("""
LOCK TABLE public.rating_derived_discharge IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.rating_derived_discharge
               WHERE content::jsonb ? 'level_correction')
       OR (to_regclass('public.provisional_discharges') IS NOT NULL AND EXISTS (
           SELECT 1 FROM public.provisional_discharges
           WHERE content::jsonb ? 'level_correction')) THEN
        RAISE EXCEPTION
            'level correction lineage is retained evidence; downgrade refused';
    END IF;
END $$;
""")
    _patch(upgrade=False)
