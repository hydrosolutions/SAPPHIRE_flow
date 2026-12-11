"""Frozen level-correction lineage in derived-discharge evidence (Plan 545 M6a).

Evidence rows may carry one optional top-level key, `level_correction` (record
id, station, method, numeric parameters, validity and the effective offset frame it
was applied in). Three protected functions learn about it, all through ONE stored-row
validation, `level_correction_validate(...)`, so they cannot disagree:

* `native_rating_capture_guard()` (insert trigger, 0080) validates the key;
* `forecast_rating_input_history(uuid)` (SECURITY DEFINER, 0095) validates it for
  every sample (rejected or not) and recomputes the corrected level, so its
  extrapolation check uses the level the discharge was rated at. A rejection code
  for a corrected level with no valid rating (`correction_rating_gap`) is added to
  its vocabulary. Absent key means no correction, exactly as before;
* `provisional_discharge_insert()` (0073/0106 trigger) validates it and
  range-checks the corrected level through the pure `level_correction_apply`.

Validation includes: exactly the 11 fields (also in the raw text, so a duplicate
key cannot collapse), float8 and bounds, a non-zero slope of at least 1e-12 (Postgres
raises on a product that underflows to zero), pivot and range within 1e6 m (a
difference could overflow), method rules, validity and the embedded
rating both covering the measurement instant (a rating expired or not yet started is
a gap), at insert the embedded validity equal to the stored curve's, the station, and
the effective offset equal to the bound reference's frame.

`station_rating_history()` (0085) is deliberately not patched: it never reads the
level, and the key's shape is enforced at insert and by the 0095 reader.

The functions are patched in place from their stored definitions (as 0106 does), so
SECURITY DEFINER, `search_path`, `TimeZone`, owner and grants are preserved by
construction. The two new helpers have no PUBLIC EXECUTE; `sapphire_worker` (which
runs the guard) has it. No table, column or trigger is added or changed. The lineage
of a protected provisional row lives in its `content` text (hash-bound by its
fingerprint), so it needs no column. Both evidence tables exist since 0068/0079.

The upgrade locks both tables before it scans them for pre-existing keys (a key the
new reader would start to interpret); the downgrade locks them and refuses while any
row carries the key.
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

# ONE validation of a stored `level_correction` key, called by the capture guard, the
# 0095 reader and the provisional trigger alike, so the three can never disagree.
# Absent key: returns at once. It refuses: a key with other than exactly the 11
# fields (also in the raw text, so a duplicate key cannot collapse), numbers outside
# float8 or out of their bounds, a non-zero slope below 1e-12 (Postgres raises on a
# product that underflows to zero; the Python seam rejects the same), method rules,
# a linear record without pivot or checked range, validity not covering the
# measurement instant, a rating curve not valid at that instant (a gap), another
# station, and an effective offset that is not the bound reference's frame.
_VALIDATE_FUNCTION = f"""
CREATE FUNCTION public.level_correction_validate(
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

# The correction. NULL-safe: any missing or mistyped numeric field gives NULL (a
# refusal in every caller) because least/greatest would silently ignore a NULL. A
# stage distance from the pivot below 1e-12 is zero (as in the Python seam).
_APPLY_FUNCTION = """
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
REVOKE ALL ON FUNCTION public.level_correction_apply(float8, jsonb),
    public.level_correction_validate(
        jsonb, text, uuid, timestamptz, jsonb, uuid) FROM PUBLIC;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sapphire_worker') THEN
        GRANT EXECUTE ON FUNCTION public.level_correction_apply(float8, jsonb),
            public.level_correction_validate(
                jsonb, text, uuid, timestamptz, jsonb, uuid)
            TO sapphire_worker;
    END IF;
END $$;
"""

_GUARD_ANCHOR = "d:=NEW.content::jsonb;"
_GUARD_CALL = (
    "\n PERFORM public.level_correction_validate(d,NEW.content,NEW.station_id,"
    "NEW.timestamp,d->'reference',NEW.rating_curve_id);"
)

_HISTORY_EARLY = "ref := d->'reference';"
_HISTORY_CALL = (
    "\n   PERFORM public.level_correction_validate("
    "d,raw,r.station_id,r.timestamp,ref,NULL);"
)
_HISTORY_ANCHOR = "THEN 0 ELSE (ref->>'offset_m')::float8 END;"
_HISTORY_CODE = "WHEN 'level must be finite' THEN 'conversion_rejected'"

_TRIGGER_LOW = "o.value + transform >="
_TRIGGER_HIGH = "o.value + transform <="
_TRIGGER_GATE = (
    "    IF NOT (o.station_id = NEW.station_id AND c.station_id = NEW.station_id"
)
_TRIGGER_CALL = (
    "    PERFORM public.level_correction_validate(d, NEW.content, NEW.station_id,\n"
    "        o.timestamp, proof, NEW.rating_curve_id);\n"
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
        ((_GUARD_ANCHOR, _GUARD_ANCHOR + _GUARD_CALL),),
    ),
    (
        "forecast_rating_input_history(uuid)",
        (
            (_HISTORY_EARLY, _HISTORY_EARLY + _HISTORY_CALL),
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
            (_TRIGGER_GATE, _TRIGGER_CALL + _TRIGGER_GATE),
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
    # Lock BEFORE the scan (both tables exist since 0068/0079): a concurrent insert
    # of a row with the key can neither slip in after the scan nor run against a
    # half-patched function; the locks last to the end of this transaction.
    op.execute("""
LOCK TABLE public.rating_derived_discharge, public.provisional_discharges
    IN SHARE ROW EXCLUSIVE MODE;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.rating_derived_discharge
               WHERE content::jsonb ? 'level_correction')
       OR EXISTS (SELECT 1 FROM public.provisional_discharges
           WHERE content::jsonb ? 'level_correction') THEN
        RAISE EXCEPTION
            'evidence already carries a level_correction key; upgrade refused';
    END IF;
END $$;
""")
    op.execute(_APPLY_FUNCTION)
    op.execute(_VALIDATE_FUNCTION)
    op.execute(_GRANTS)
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
    op.execute(
        "DROP FUNCTION public.level_correction_validate"
        "(jsonb, text, uuid, timestamptz, jsonb, uuid)"
    )
    op.execute("DROP FUNCTION public.level_correction_apply(float8, jsonb)")
