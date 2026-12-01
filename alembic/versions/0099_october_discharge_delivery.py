"""Admit scoped October discharge and preserve original values."""

from alembic import op

revision = "0099"
down_revision = "0098"
branch_labels = None
depends_on = None

_OLD_GUARD = """
CREATE OR REPLACE FUNCTION public.operator_guard_delivery_row() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        IF OLD.delivery_id IS DISTINCT FROM 'dhm-barkhk-2026-09-08'
           OR NOT EXISTS (
                SELECT 1
                FROM public.stations AS s
                JOIN public.tenants AS t ON t.id = s.tenant_id
                WHERE s.id = OLD.station_id AND t.code = 'chwrr'
           )
        THEN
            RAISE EXCEPTION
                'operator % of %.% refused: the row is outside delivery % of tenant %',
                TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME,
                'dhm-barkhk-2026-09-08', 'chwrr'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;
    IF TG_OP <> 'DELETE' THEN
        IF NEW.delivery_id IS DISTINCT FROM 'dhm-barkhk-2026-09-08'
           OR NOT EXISTS (
                SELECT 1
                FROM public.stations AS s
                JOIN public.tenants AS t ON t.id = s.tenant_id
                WHERE s.id = NEW.station_id AND t.code = 'chwrr'
           )
        THEN
            RAISE EXCEPTION
                'operator % of %.% refused: the row is outside delivery % of tenant %',
                TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME,
                'dhm-barkhk-2026-09-08', 'chwrr'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF NEW.station_id IS DISTINCT FROM OLD.station_id
           OR NEW.delivery_id IS DISTINCT FROM OLD.delivery_id
        THEN
            RAISE EXCEPTION
                'operator UPDATE of %.% may not move a row between stations or '
                'deliveries', TG_TABLE_SCHEMA, TG_TABLE_NAME
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF TG_TABLE_NAME = 'rating_curves' THEN
            IF NEW.valid_from IS DISTINCT FROM OLD.valid_from
               OR NEW.valid_to IS DISTINCT FROM OLD.valid_to
            THEN
                RAISE EXCEPTION
                    'operator UPDATE of a rating curve may not change '
                    'its validity dates'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
        END IF;
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$
"""

_NEW_GUARD = """
CREATE OR REPLACE FUNCTION public.operator_guard_delivery_row() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN

    IF (TG_OP <> 'INSERT' AND OLD.delivery_id = 'dhm-barkhk-2026-10-04')
       OR (TG_OP <> 'DELETE' AND NEW.delivery_id = 'dhm-barkhk-2026-10-04') THEN
        IF TG_TABLE_NAME <> 'observations' OR TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'October delivery permits observation insert and QC only'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF NEW.delivery_id IS DISTINCT FROM 'dhm-barkhk-2026-10-04'
           OR NEW.parameter IS DISTINCT FROM 'discharge'
           OR NEW.source IS DISTINCT FROM 'manual_import'
           OR NEW.rating_curve_id IS NOT NULL
           OR NEW.rating_curve_correction_version IS NOT NULL
           OR NOT EXISTS (
               SELECT 1 FROM public.stations s JOIN public.tenants t ON t.id=s.tenant_id
               WHERE s.id=NEW.station_id AND t.code='chwrr' AND s.network='dhm'
                 AND s.code IN ('225','280','350','404.7','439.7','440','445',
                     '550.05','602','602.5','610','620','650','652','695')
           ) THEN
            RAISE EXCEPTION 'October discharge row outside approved scope'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF TG_OP = 'UPDATE' AND
           (to_jsonb(NEW) - ARRAY['qc_status','qc_flags','qc_rule_version'])
           IS DISTINCT FROM
           (to_jsonb(OLD) - ARRAY['qc_status','qc_flags','qc_rule_version']) THEN
            RAISE EXCEPTION 'October delivered observations are immutable except QC'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF TG_OP = 'INSERT' AND (
            NEW.qc_status IS DISTINCT FROM 'raw'
            OR (NEW.qc_flags IS NOT NULL AND NEW.qc_flags <> 'null'::jsonb)
            OR NEW.qc_rule_version IS NOT NULL
        ) THEN
            RAISE EXCEPTION 'October discharge must enter as raw without QC'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    IF TG_OP <> 'INSERT' THEN
        IF OLD.delivery_id IS DISTINCT FROM 'dhm-barkhk-2026-09-08'
           OR NOT EXISTS (
                SELECT 1
                FROM public.stations AS s
                JOIN public.tenants AS t ON t.id = s.tenant_id
                WHERE s.id = OLD.station_id AND t.code = 'chwrr'
           )
        THEN
            RAISE EXCEPTION
                'operator % of %.% refused: the row is outside delivery % of tenant %',
                TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME,
                'dhm-barkhk-2026-09-08', 'chwrr'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;
    IF TG_OP <> 'DELETE' THEN
        IF NEW.delivery_id IS DISTINCT FROM 'dhm-barkhk-2026-09-08'
           OR NOT EXISTS (
                SELECT 1
                FROM public.stations AS s
                JOIN public.tenants AS t ON t.id = s.tenant_id
                WHERE s.id = NEW.station_id AND t.code = 'chwrr'
           )
        THEN
            RAISE EXCEPTION
                'operator % of %.% refused: the row is outside delivery % of tenant %',
                TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME,
                'dhm-barkhk-2026-09-08', 'chwrr'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF NEW.station_id IS DISTINCT FROM OLD.station_id
           OR NEW.delivery_id IS DISTINCT FROM OLD.delivery_id
        THEN
            RAISE EXCEPTION
                'operator UPDATE of %.% may not move a row between stations or '
                'deliveries', TG_TABLE_SCHEMA, TG_TABLE_NAME
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF TG_TABLE_NAME = 'rating_curves' THEN
            IF NEW.valid_from IS DISTINCT FROM OLD.valid_from
               OR NEW.valid_to IS DISTINCT FROM OLD.valid_to
            THEN
                RAISE EXCEPTION
                    'operator UPDATE of a rating curve may not change '
                    'its validity dates'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
        END IF;
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$
"""


def upgrade() -> None:
    op.execute(_NEW_GUARD)


def downgrade() -> None:
    op.execute("""
    DO $$ BEGIN
      IF EXISTS (SELECT 1 FROM public.observations
                 WHERE delivery_id = 'dhm-barkhk-2026-10-04') THEN
        RAISE EXCEPTION 'Cannot downgrade with retained October discharge';
      END IF;
    END $$;
    """)
    op.execute(_OLD_GUARD)
