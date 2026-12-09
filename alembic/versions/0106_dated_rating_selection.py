"""Pin legacy native rating deliveries and register dated selection approvals."""

import sqlalchemy as sa

from alembic import op

revision = "0106"
down_revision = "0105"
branch_labels = None
depends_on = None


def _legacy_provisional_filter(*, dated: bool) -> None:
    # This older owner-controlled converter also picks its curve directly in SQL.
    plain = "FROM public.rating_curves WHERE station_id = NEW.station_id"
    filtered = plain + " AND NOT dated_only"
    old, new = (plain, filtered) if dated else (filtered, plain)
    op.execute(f"""
DO $$
DECLARE definition text;
BEGIN
    definition := pg_get_functiondef(
        'public.provisional_discharge_insert()'::regprocedure);
    IF strpos(definition, '{old}') = 0 THEN
        RAISE EXCEPTION 'unexpected protected provisional curve selector';
    END IF;
    EXECUTE replace(definition, '{old}', '{new}');
END $$;
""")
    # Candidate visibility is a storage decision and is outside the frozen curve
    # proof document. Preserve existing exact proof comparisons for all rows.
    visibility = " - 'dated_only'" if dated else ""
    op.execute(f"""
CREATE OR REPLACE FUNCTION public.provisional_curve_content(data jsonb) RETURNS jsonb
LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, public, pg_temp
SET timezone = 'UTC' AS $$
    SELECT (to_jsonb(r){visibility}) || jsonb_build_object('points',
        (SELECT jsonb_agg(p ORDER BY (p->>'water_level')::float8, p::text)
         FROM jsonb_array_elements(r.points) p))
    FROM jsonb_populate_record(NULL::public.rating_curves, data) r
$$;
""")


def _add_history_warning(*, dated: bool) -> None:
    warning = "'rating_expired_at_measurement'"
    added = warning + ",'rating_approved_as_preliminary'"
    for signature in (
        "forecast_rating_input_history(uuid)",
        "station_rating_history(uuid,uuid,timestamptz,timestamptz,boolean)",
    ):
        # Replace only array/membership entries, preserving the expired-date
        # validation expression that checks this warning against each sample.
        if signature.startswith("forecast_rating"):
            suffix = ",'qc_unassessed'"
        else:
            suffix = ",\n    'qc_unassessed'"
        old, new = (warning, added) if dated else (added, warning)
        op.execute(f"""
DO $patch$
DECLARE definition text;
BEGIN
    definition := pg_get_functiondef('public.{signature}'::regprocedure);
    IF strpos(definition, $before${old}{suffix}$before$) = 0 THEN
        RAISE EXCEPTION 'unexpected frozen rating history warning vocabulary';
    END IF;
    EXECUTE replace(definition, $before${old}{suffix}$before$,
        $after${new}{suffix}$after$);
END $patch$;
""")


def upgrade() -> None:
    op.add_column(
        "rating_curves",
        sa.Column(
            "dated_only", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    _legacy_provisional_filter(dated=True)
    _add_history_warning(dated=True)
    op.execute("""
CREATE TABLE public.rating_selections (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL,
    station_id uuid NOT NULL,
    kind text NOT NULL,
    file_id uuid,
    curve_id uuid,
    reference_id uuid,
    target_id uuid,
    valid_from timestamptz,
    valid_to timestamptz,
    series jsonb NOT NULL,
    reference_content text,
    preliminary boolean NOT NULL,
    authority text NOT NULL,
    approved_at timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (station_id, tenant_id) REFERENCES public.stations(id, tenant_id),
    FOREIGN KEY (file_id, station_id)
        REFERENCES public.rating_delivery_files(id, station_id),
    FOREIGN KEY (file_id, curve_id)
        REFERENCES public.rating_delivery_curves(file_id, rating_curve_id),
    FOREIGN KEY (reference_id, tenant_id, station_id, curve_id)
        REFERENCES public.rating_reference_proofs(
            id, tenant_id, station_id, rating_curve_id),
    CONSTRAINT uq_rating_selection_scope UNIQUE (id, tenant_id, station_id),
    FOREIGN KEY (target_id, tenant_id, station_id)
        REFERENCES public.rating_selections(id, tenant_id, station_id),
    CONSTRAINT ck_rating_selection_period CHECK (
        valid_to IS NULL OR valid_to > valid_from),
    CONSTRAINT ck_rating_selection_authority CHECK (
        length(btrim(authority)) > 0 AND target_id IS DISTINCT FROM id),
    CONSTRAINT ck_rating_selection_kind CHECK (
        (kind = 'baseline' AND file_id IS NOT NULL AND curve_id IS NOT NULL
            AND valid_from IS NOT NULL AND reference_content IS NOT NULL
            AND reference_id IS NULL AND target_id IS NULL)
        OR (kind = 'approve' AND file_id IS NOT NULL AND curve_id IS NOT NULL
            AND valid_from IS NOT NULL AND reference_id IS NOT NULL
            AND reference_content IS NOT NULL)
        OR (kind = 'withdraw' AND file_id IS NULL AND curve_id IS NULL
            AND reference_id IS NULL AND valid_from IS NULL AND valid_to IS NULL
            AND reference_content IS NULL AND target_id IS NOT NULL
            AND NOT preliminary))
);
CREATE UNIQUE INDEX uq_rating_selection_baseline
    ON public.rating_selections (station_id) WHERE kind = 'baseline';
CREATE INDEX ix_rating_selection_scope_clock
    ON public.rating_selections (tenant_id, station_id, approved_at);
CREATE TRIGGER rating_selections_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
    ON public.rating_selections FOR EACH STATEMENT
    EXECUTE FUNCTION public.native_rating_immutable();
CREATE FUNCTION public.rating_selection_derived_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE body jsonb;
        decision jsonb;
BEGIN
    body := NEW.content::jsonb;
    decision := body->'selection';
    IF jsonb_typeof(decision) IS DISTINCT FROM 'object' THEN
        IF EXISTS (SELECT 1 FROM public.rating_curves
                   WHERE id = NEW.rating_curve_id AND dated_only) THEN
            RAISE EXCEPTION 'dated curve requires its exact approval';
        END IF;
        RETURN NEW;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM public.rating_selections s
        WHERE s.id = (decision->>'id')::uuid AND s.kind = 'approve'
          AND s.tenant_id = NEW.tenant_id AND s.station_id = NEW.station_id
          AND s.curve_id = NEW.rating_curve_id AND s.file_id = NEW.file_id
          AND s.approved_at <= NEW.captured_at AND s.recorded_at <= NEW.captured_at
          AND s.valid_from <= NEW.timestamp
          AND s.reference_content::jsonb = body->'reference'
          AND s.valid_from = (decision->>'valid_from')::timestamptz
          AND s.valid_to IS NOT DISTINCT FROM (decision->>'valid_to')::timestamptz
          AND s.approved_at = (decision->>'approved_at')::timestamptz
          AND s.recorded_at = (decision->>'recorded_at')::timestamptz
          AND s.authority = decision->>'authority'
          AND s.target_id IS NOT DISTINCT FROM (decision->>'supersedes')::uuid
          AND s.preliminary = (decision->>'preliminary')::boolean
          AND s.preliminary = (body->'warnings' ? 'rating_approved_as_preliminary')
          AND s.series = decision->'series'
    ) THEN
        RAISE EXCEPTION 'derived rating evidence differs from its approval';
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION public.rating_selection_derived_guard() FROM PUBLIC;
CREATE TRIGGER rating_selection_derived_guard BEFORE INSERT
    ON public.rating_derived_discharge FOR EACH ROW
    EXECUTE FUNCTION public.rating_selection_derived_guard();
REVOKE ALL ON public.rating_selections FROM PUBLIC;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sapphire_worker') THEN
        GRANT SELECT ON public.rating_selections TO sapphire_worker;
    END IF;
END $$;
""")


def downgrade() -> None:
    op.execute("""
LOCK TABLE public.rating_selections, public.rating_curves IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM public.rating_selections)
       OR EXISTS (SELECT 1 FROM public.rating_curves WHERE dated_only) THEN
        RAISE EXCEPTION 'cannot downgrade with retained dated rating evidence';
    END IF;
END $$;
""")
    _legacy_provisional_filter(dated=False)
    _add_history_warning(dated=False)
    op.execute("""
DROP TRIGGER rating_selection_derived_guard ON public.rating_derived_discharge;
DROP FUNCTION public.rating_selection_derived_guard();
""")
    op.drop_table("rating_selections")
    op.drop_column("rating_curves", "dated_only")
