"""QC window segments without a row-count-dependent join.

Migration 0078 joined every cohort row to its segment through two materialized
CTEs. Their row estimates are whatever the planner knew BEFORE a bulk load, so
a fresh multi-thousand-row load planned a nested loop over the pair and scanned
the segments once per row (quadratic: 12000 rows removed 144M join candidates).
The segment of a row is the number of distinct instants up to and including its
own that hold a boundary; a running window sum over one combined timeline gives
the same number with no join, whatever the estimates are. Signature, columns,
eligibility, digest and segment values are unchanged.
"""

from alembic import op

revision = "0107"
down_revision = "0106"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(r"""
CREATE OR REPLACE FUNCTION public.observation_qc_window(
    station uuid, param text, starts timestamptz, ends timestamptz, src text
) RETURNS TABLE(observation_id uuid, state_sha256 text, context_sha256 text,
    qc_context_segment bigint, unit_governed boolean,
    qc_state_sha256 text, cohort_size bigint)
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
WITH cohort AS MATERIALIZED (
    SELECT s.observation_id AS id, s.timestamp, s.source,
        s.state_sha256, s.unit_fingerprint,
        s.held, s.evidence_required, s.canonical,
        (NOT s.evidence_required OR s.canonical)
            AND (NOT s.held OR s.canonical) AS eligible
    FROM public.bafu_unit_observation_read_state s
    WHERE s.station_id = station AND s.parameter = param
        AND s.timestamp >= starts AND s.timestamp < ends
        AND (src IS NULL OR s.source = src)
), boundaries AS MATERIALIZED (
    SELECT DISTINCT b.boundary_time
    FROM public.observation_qc_boundaries b
    WHERE b.station_id = station AND b.parameter = param
        AND (src IS NULL OR b.source = src)
        AND b.boundary_time >= starts AND b.boundary_time < ends
        AND NOT EXISTS (SELECT 1 FROM cohort c
            WHERE c.timestamp = b.boundary_time AND c.source = b.source)
), timeline AS MATERIALIZED (
    SELECT c.id, c.timestamp AS instant, c.state_sha256, c.eligible,
        c.evidence_required OR c.held AS unit_governed, NOT c.eligible AS boundary,
        true AS in_cohort
    FROM cohort c
    UNION ALL
    SELECT NULL, boundary_time, NULL, NULL, NULL, true, false FROM boundaries
), marked AS MATERIALIZED (
    SELECT t.*, (bool_or(t.boundary) OVER (PARTITION BY t.instant)
        AND row_number() OVER (PARTITION BY t.instant) = 1)::int AS opens
    FROM timeline t
), segments AS MATERIALIZED (
    SELECT m.*, sum(m.opens) OVER (ORDER BY m.instant) AS segment FROM marked m
), digest AS MATERIALIZED (
    SELECT encode(sha256(convert_to(jsonb_build_array(
        station, param, extract(epoch FROM starts), extract(epoch FROM ends), src,
        (SELECT COALESCE(jsonb_agg(jsonb_build_array(id, state_sha256,
            unit_fingerprint, held, evidence_required, canonical)
            ORDER BY timestamp, source, id), '[]'::jsonb) FROM cohort),
        (SELECT COALESCE(jsonb_agg(extract(epoch FROM boundary_time)
            ORDER BY boundary_time), '[]'::jsonb) FROM boundaries)
    )::text, 'UTF8')), 'hex') AS hash
)
SELECT s.id, s.state_sha256, d.hash, s.segment::bigint,
    s.unit_governed,
    encode(sha256(convert_to(jsonb_build_array(
        o.qc_status, o.qc_flags, o.qc_rule_version)::text, 'UTF8')), 'hex'),
    count(*) OVER ()
FROM segments s CROSS JOIN digest d
JOIN public.observations o ON o.id = s.id
WHERE s.in_cohort AND s.eligible
$$;
""")


def downgrade() -> None:
    # Same signature and behaviour; only the plan-fragile segment join returns.
    op.execute(r"""
CREATE OR REPLACE FUNCTION public.observation_qc_window(
    station uuid, param text, starts timestamptz, ends timestamptz, src text
) RETURNS TABLE(observation_id uuid, state_sha256 text, context_sha256 text,
    qc_context_segment bigint, unit_governed boolean,
    qc_state_sha256 text, cohort_size bigint)
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
WITH cohort AS MATERIALIZED (
    SELECT s.observation_id AS id, s.timestamp, s.source,
        s.state_sha256, s.unit_fingerprint,
        s.held, s.evidence_required, s.canonical,
        (NOT s.evidence_required OR s.canonical)
            AND (NOT s.held OR s.canonical) AS eligible
    FROM public.bafu_unit_observation_read_state s
    WHERE s.station_id = station AND s.parameter = param
        AND s.timestamp >= starts AND s.timestamp < ends
        AND (src IS NULL OR s.source = src)
), boundaries AS MATERIALIZED (
    SELECT DISTINCT b.boundary_time
    FROM public.observation_qc_boundaries b
    WHERE b.station_id = station AND b.parameter = param
        AND (src IS NULL OR b.source = src)
        AND b.boundary_time >= starts AND b.boundary_time < ends
        AND NOT EXISTS (SELECT 1 FROM cohort c
            WHERE c.timestamp = b.boundary_time AND c.source = b.source)
), timeline AS (
    SELECT timestamp AS instant, bool_or(NOT eligible) AS boundary FROM cohort
    GROUP BY timestamp
    UNION ALL SELECT boundary_time, true FROM boundaries
), segments AS MATERIALIZED (
    SELECT instant, sum(max(boundary::int)) OVER (ORDER BY instant) AS segment
    FROM timeline GROUP BY instant
), digest AS MATERIALIZED (
    SELECT encode(sha256(convert_to(jsonb_build_array(
        station, param, extract(epoch FROM starts), extract(epoch FROM ends), src,
        (SELECT COALESCE(jsonb_agg(jsonb_build_array(id, state_sha256,
            unit_fingerprint, held, evidence_required, canonical)
            ORDER BY timestamp, source, id), '[]'::jsonb) FROM cohort),
        (SELECT COALESCE(jsonb_agg(extract(epoch FROM boundary_time)
            ORDER BY boundary_time), '[]'::jsonb) FROM boundaries)
    )::text, 'UTF8')), 'hex') AS hash
)
SELECT c.id, c.state_sha256, d.hash, s.segment::bigint,
    c.evidence_required OR c.held,
    encode(sha256(convert_to(jsonb_build_array(
        o.qc_status, o.qc_flags, o.qc_rule_version)::text, 'UTF8')), 'hex'),
    count(*) OVER ()
FROM cohort c JOIN segments s ON s.instant = c.timestamp CROSS JOIN digest d
JOIN public.observations o ON o.id = c.id
WHERE c.eligible
$$;
""")
