"""Apply limit 4 m in `level_correction_apply` (Stage 2 M2d).

M2c raised the record limit to 4 m but left the apply clamp at 1 m, so a stored 3.1 m
correction was applied as 1.0 m. This replaces `public.level_correction_apply(float8,
jsonb, timestamptz)` (`CREATE OR REPLACE`, same signature, owner, `search_path`,
`LANGUAGE sql STABLE PARALLEL SAFE`) with the 0110 body and the clamp 1 -> 4. The two
SQL callers (`forecast_rating_input_history`, `provisional_discharge_insert`) call it
by name, so they pick up the new body. The Python seam (`MAX_RESIDUAL_M`) moves with it.

One body template serves both directions (limit 4 up, 1 down). The ACL is converged,
not asserted: `REVOKE ALL FROM PUBLIC` then `GRANT EXECUTE TO sapphire_worker` (when the
role exists), so a `--no-acl` restore state does not matter here.

Both directions refuse while captured evidence (`rating_derived_discharge`,
`provisional_discharges`) could be applied differently by the 1 m and 4 m clamp (offset
or end offset above 1 m, or offset plus slope times the largest pivot-to-range distance
above 1 m): the history
reader recomputes from stored evidence, so the value would change silently (upgrade) or
the 1 m validator restored by 0113's downgrade would reject it on read. Live
`level_corrections` rows above 1 m do not block this downgrade (0113's own downgrade
refuses on them). Downgrade 0114 before 0113.
"""

from alembic import op

revision = "0114"
down_revision = "0113"
branch_labels = None
depends_on = None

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

_APPLY_TEMPLATE = """
CREATE OR REPLACE FUNCTION public.level_correction_apply(
    level float8, lc jsonb, at timestamptz)
RETURNS float8
LANGUAGE sql STABLE PARALLEL SAFE SET search_path = pg_catalog, pg_temp AS $$
    SELECT CASE
        WHEN lc IS NULL THEN level
        WHEN lc->>'method' IS NOT DISTINCT FROM 'linear_time' THEN (CASE
            WHEN NOT lc ?& ARRAY['offset_m','offset_end_m','valid_from','valid_to']
                THEN NULL
            WHEN jsonb_typeof(lc->'offset_m') IS DISTINCT FROM 'number'
                OR jsonb_typeof(lc->'offset_end_m') IS DISTINCT FROM 'number'
                OR (lc->>'valid_from' ~ {time}) IS NOT TRUE
                OR (lc->>'valid_to' ~ {time}) IS NOT TRUE THEN NULL
            WHEN ((lc->>'valid_from')::timestamptz <= at
                AND at < (lc->>'valid_to')::timestamptz) IS NOT TRUE THEN NULL
            ELSE level + greatest(-{limit}::float8, least({limit}::float8,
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
        ELSE level + greatest(-{limit}::float8, least({limit}::float8,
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


def _apply(limit: int) -> str:
    return _APPLY_TEMPLATE.format(limit=limit, time=_TIME)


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

_LOCK = """
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.rating_derived_discharge, public.provisional_discharges
    IN SHARE ROW EXCLUSIVE MODE;
"""


def _num(key: str) -> str:
    return (
        f"(CASE WHEN jsonb_typeof(x.lc->'{key}') = 'number' "
        f"THEN (x.lc->>'{key}')::float8 END)"
    )


# The largest residual the 1 m clamp could have cut: the offset (or end offset) plus the
# slope times the largest distance from the pivot inside the evidence's own range (the
# applied stage is clamped to that range, so this is an upper bound for every stage).
_REACH = (
    f"abs({_num('offset_m')}) + abs(coalesce({_num('slope')}, 0)) * coalesce("
    f"greatest(abs({_num('range_min_m')} - coalesce({_num('pivot_stage_m')}, 0)), "
    f"abs({_num('range_max_m')} - coalesce({_num('pivot_stage_m')}, 0))), 0)"
)


def _refuse_large_evidence(direction: str) -> str:
    def large(table: str) -> str:
        return f"""EXISTS (SELECT 1 FROM public.{table} t,
        LATERAL (SELECT t.content::jsonb->'level_correction' AS lc) x
        WHERE x.lc IS NOT NULL
          AND (abs({_num("offset_end_m")}) > 1 OR {_REACH} > 1))"""

    return f"""
DO $$ BEGIN
    IF {large("rating_derived_discharge")} OR {large("provisional_discharges")} THEN
        RAISE EXCEPTION
            'captured evidence differs under the 4 m clamp; {direction} refused';
    END IF;
END $$;
"""


def upgrade() -> None:
    op.execute(_LOCK)
    op.execute(_refuse_large_evidence("upgrade"))
    op.execute(_apply(4))
    op.execute(_GRANTS)


def downgrade() -> None:
    op.execute(_LOCK)
    op.execute(_refuse_large_evidence("downgrade"))
    op.execute(_apply(1))
    op.execute(_GRANTS)
