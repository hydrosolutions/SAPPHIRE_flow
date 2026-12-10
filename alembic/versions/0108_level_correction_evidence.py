"""Frozen level-correction lineage in derived-discharge evidence (Plan 545 M6a).

Evidence rows may carry one optional top-level key, `level_correction` (record
id, method, numeric parameters, validity and the effective offset frame it was
applied in). Two protected functions learn about it and nothing else changes:

* `native_rating_capture_guard()` (insert trigger, 0080) validates the key's shape
  and that the record covered the measurement instant;
* `forecast_rating_input_history(uuid)` (SECURITY DEFINER, 0095) validates the same
  (for every sample, rejected or not) and recomputes the corrected level, so its
  extrapolation check uses the level the discharge was rated at. A rejection code
  for a corrected level with no valid rating is added to its vocabulary. Absent key
  means no correction, exactly as before;
* `provisional_discharge_insert()` (0073/0106 trigger) range-checks the corrected
  level through the new pure function `level_correction_apply(float8, jsonb)`, and
  refuses a key for another station, in another offset frame, or on a measurement
  at or after the curve's expiry (a gap).

`station_rating_history()` (0085) is deliberately not patched: it never reads the
level, and the key's shape is already enforced at insert and by the 0095 reader.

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
    "'record_id','station_id','method','offset_m','slope','pivot_stage_m',"
    "'range_min_m','range_max_m','valid_from','valid_to','effective_offset_m'"
)
_TIME = (
    "'^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    "([.][0-9]{1,6})?(Z|[+]00:00)$'"
)


def _shape_check(raw: str, timestamp: str, station: str) -> str:
    """plpgsql statements refusing a malformed `level_correction` object in jsonb
    variable `d` (raw text `raw`), using variable `lc`: exact key set (also in the
    raw text, so duplicate keys cannot collapse), numeric ranges (out-of-float8
    numbers fail the casts), method rules, validity covering the measurement
    instant, the station, and the effective offset equal to the bound reference."""
    return f"""
 IF d ? 'level_correction' THEN
  lc:=d->'level_correction';
  BEGIN
   PERFORM (lc->>'effective_offset_m')::float8,(lc->>'pivot_stage_m')::float8,
    (lc->>'range_min_m')::float8,(lc->>'range_max_m')::float8;
   IF jsonb_typeof(lc) IS DISTINCT FROM 'object'
    OR NOT lc ?& ARRAY[{_KEYS}]
    OR (SELECT count(*) FROM jsonb_object_keys(lc)) <> 11
    OR (SELECT count(*) FROM json_object_keys(({raw})::json->'level_correction'))
     <> 11
    OR (SELECT count(*) FROM json_object_keys(({raw})::json) k
     WHERE k='level_correction') <> 1
    OR NOT (lc->>'method' IN ('constant','linear')) IS TRUE
    OR NOT (lc->>'record_id' ~
     '^[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}$')
     IS TRUE
    OR lc->>'station_id' IS DISTINCT FROM ({station})::text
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
     ELSE lc->'pivot_stage_m'<>'null'::jsonb
      AND lc->'range_min_m'<>'null'::jsonb END) IS TRUE
    OR (lc->'range_min_m'='null'::jsonb) IS DISTINCT FROM
     (lc->'range_max_m'='null'::jsonb)
    OR (lc->'range_min_m'<>'null'::jsonb
     AND (lc->>'range_min_m')::float8>(lc->>'range_max_m')::float8)
    OR NOT (lc->>'valid_from' ~ {_TIME}) IS TRUE
    OR (lc->>'valid_to' IS NOT NULL AND NOT (lc->>'valid_to' ~ {_TIME}))
    OR NOT ((lc->>'valid_from')::timestamptz<={timestamp}
     AND ((lc->>'valid_to') IS NULL
      OR {timestamp}<(lc->>'valid_to')::timestamptz)) IS TRUE
    OR (lc->>'effective_offset_m')::float8 IS DISTINCT FROM (CASE WHEN
     d->'reference'->>'basis'='owner_assumed_same_zero' THEN 0::float8
     ELSE (d->'reference'->>'offset_m')::float8 END)
   THEN RAISE EXCEPTION 'invalid level correction evidence'; END IF;
  EXCEPTION WHEN data_exception THEN
   RAISE EXCEPTION 'invalid level correction evidence';
  END;
 END IF;"""


_APPLY_FUNCTION = """
CREATE FUNCTION public.level_correction_apply(level float8, lc jsonb) RETURNS float8
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT CASE WHEN lc IS NULL THEN level ELSE level + greatest(-1::float8,
        least(1::float8, (lc->>'offset_m')::float8 + (lc->>'slope')::float8 * (
            CASE WHEN lc->'range_min_m' <> 'null'::jsonb THEN least(greatest(level,
                (lc->>'range_min_m')::float8), (lc->>'range_max_m')::float8)
            ELSE level END - coalesce((lc->>'pivot_stage_m')::float8, 0::float8)
        ))) END
$$;
"""

_GUARD_ANCHOR = "d:=NEW.content::jsonb;"
_GUARD_DECLARE = "DECLARE d jsonb; c public.native_measurement_captures%ROWTYPE;"

_HISTORY_DECLARE = " adjusted_level float8; low_level float8; high_level float8;"
_HISTORY_EARLY = "ref := d->'reference';"
_HISTORY_ANCHOR = "THEN 0 ELSE (ref->>'offset_m')::float8 END;"
_HISTORY_CODE = "WHEN 'level must be finite' THEN 'conversion_rejected'"

_TRIGGER_LOW = "o.value + transform >="
_TRIGGER_HIGH = "o.value + transform <="
_TRIGGER_GATE = "AND o.timestamp >= c.valid_from AND o.timestamp <= NEW.captured_at"
_TRIGGER_GATE_NEW = (
    _TRIGGER_GATE
    + """
        AND (d->'level_correction' IS NULL OR (
            d->'level_correction'->>'station_id' = NEW.station_id::text
            AND (d->'level_correction'->>'effective_offset_m')::float8 = transform
            AND o.timestamp < c.valid_to))"""
)


def _trigger(operator: str) -> str:
    return (
        "public.level_correction_apply(o.value + transform, "
        f"d->'level_correction') {operator}"
    )


# (signature, [(old fragment, new fragment), ...]); every old fragment is unique.
_PATCHES: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "native_rating_capture_guard()",
        (
            (_GUARD_DECLARE, _GUARD_DECLARE + " lc jsonb;"),
            (
                _GUARD_ANCHOR,
                _GUARD_ANCHOR
                + _shape_check("NEW.content", "NEW.timestamp", "NEW.station_id"),
            ),
        ),
    ),
    (
        "forecast_rating_input_history(uuid)",
        (
            (_HISTORY_DECLARE, _HISTORY_DECLARE + " lc jsonb;"),
            (
                _HISTORY_EARLY,
                _HISTORY_EARLY + _shape_check("raw", "r.timestamp", "r.station_id"),
            ),
            (
                _HISTORY_ANCHOR,
                _HISTORY_ANCHOR
                + "\n    adjusted_level := public.level_correction_apply("
                "adjusted_level, d->'level_correction');",
            ),
            (
                _HISTORY_CODE,
                _HISTORY_CODE
                + "\n     WHEN 'correction_rating_gap' THEN 'conversion_rejected'",
            ),
        ),
    ),
    (
        "provisional_discharge_insert()",
        (
            (_TRIGGER_GATE, _TRIGGER_GATE_NEW),
            (_TRIGGER_LOW, _trigger(">=")),
            (_TRIGGER_HIGH, _trigger("<=")),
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


def upgrade() -> None:
    op.execute("""
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.rating_derived_discharge
               WHERE content::jsonb ? 'level_correction')
       OR (to_regclass('public.provisional_discharges') IS NOT NULL AND EXISTS (
           SELECT 1 FROM public.provisional_discharges
           WHERE content::jsonb ? 'level_correction')) THEN
        RAISE EXCEPTION
            'evidence already carries a level_correction key; upgrade refused';
    END IF;
END $$;
""")
    op.execute(_APPLY_FUNCTION)
    _patch(upgrade=True)


def downgrade() -> None:
    op.execute("""
LOCK TABLE public.rating_derived_discharge, public.provisional_discharges
    IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.rating_derived_discharge
               WHERE content::jsonb ? 'level_correction')
       OR EXISTS (SELECT 1 FROM public.provisional_discharges
           WHERE content::jsonb ? 'level_correction') THEN
        RAISE EXCEPTION
            'level correction lineage is retained evidence; downgrade refused';
    END IF;
END $$;
""")
    _patch(upgrade=False)
    op.execute("DROP FUNCTION public.level_correction_apply(float8, jsonb)")
