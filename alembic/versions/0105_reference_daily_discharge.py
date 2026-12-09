"""CHWRR daily discharge as a read-only reference table (level-correction M0b).

CHWRR daily discharge is the truth the models train on; this table holds a copy
of the delivered daily-flow files only so the diagnose endpoint can compare it
with discharge converted from stage. It is NOT `observations`: nothing in
training, QC, forecasting or polling reads it. One value per station and Nepal
civil day; the table is insert-only (no supersede, no update, no delete for any
runtime role). A later delivery that disagrees with a stored day is refused by
the importer; correcting a stored day is an owner decision plus a migration-level
operation.

A second table, `reference_discharge_deliveries`, records every accepted delivery
(station, delivery id, file digest, counts), including one whose days were all
already stored, so a delivery id can never be reused with a different file.

The operator role is limited by the database to stations of tenant `chwrr` (a row
trigger with WHEN session_user = 'sapphire_operator', the 0067 / 0103 pattern).
"""

from alembic import op

revision = "0105"
down_revision = "0104"
branch_labels = None
depends_on = None


_GUARD_FUNCTION = """
CREATE FUNCTION public.operator_guard_reference_discharge_row() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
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
    RETURN NEW;
END;
$$
"""

_WHEN = "WHEN (session_user = 'sapphire_operator')"


def upgrade() -> None:
    op.execute("""
CREATE TABLE reference_daily_discharge (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 station_id uuid NOT NULL REFERENCES stations (id),
 day date NOT NULL,
 discharge_m3s double precision NOT NULL,
 delivery_id text NOT NULL,
 source_file text NOT NULL,
 source_sha256 text NOT NULL,
 imported_by text NOT NULL,
 imported_at timestamptz NOT NULL,
 CONSTRAINT uq_reference_daily_discharge_day UNIQUE (station_id, day),
 CONSTRAINT ck_reference_daily_discharge_value
  CHECK (discharge_m3s >= 0 AND discharge_m3s < 'Infinity'::float8),
 CONSTRAINT ck_reference_daily_discharge_identity
  CHECK (length(btrim(delivery_id)) > 0 AND length(btrim(imported_by)) > 0
         AND source_sha256 ~ '^[0-9a-f]{64}$')
);

CREATE TABLE reference_discharge_deliveries (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 station_id uuid NOT NULL REFERENCES stations (id),
 delivery_id text NOT NULL,
 source_file text NOT NULL,
 source_sha256 text NOT NULL,
 imported_by text NOT NULL,
 imported_at timestamptz NOT NULL,
 rows_inserted integer NOT NULL,
 rows_already_present integer NOT NULL,
 CONSTRAINT uq_reference_discharge_deliveries UNIQUE (station_id, delivery_id),
 CONSTRAINT ck_reference_discharge_deliveries_identity
  CHECK (length(btrim(delivery_id)) > 0 AND length(btrim(imported_by)) > 0
         AND source_sha256 ~ '^[0-9a-f]{64}$'
         AND rows_inserted >= 0 AND rows_already_present >= 0)
);
""")
    op.execute(_GUARD_FUNCTION)
    op.execute(
        "CREATE TRIGGER trg_reference_daily_discharge_operator_guard_insert "
        "BEFORE INSERT ON public.reference_daily_discharge "
        f"FOR EACH ROW {_WHEN} "
        "EXECUTE FUNCTION public.operator_guard_reference_discharge_row()"
    )
    op.execute(
        "CREATE TRIGGER trg_reference_discharge_deliveries_operator_guard_insert "
        "BEFORE INSERT ON public.reference_discharge_deliveries "
        f"FOR EACH ROW {_WHEN} "
        "EXECUTE FUNCTION public.operator_guard_reference_discharge_row()"
    )
    op.execute(
        "CREATE TRIGGER trg_reference_discharge_deliveries_operator_guard_truncate "
        "BEFORE TRUNCATE ON public.reference_discharge_deliveries "
        f"FOR EACH STATEMENT {_WHEN} "
        "EXECUTE FUNCTION public.operator_guard_truncate()"
    )
    op.execute(
        "CREATE TRIGGER trg_reference_daily_discharge_operator_guard_truncate "
        "BEFORE TRUNCATE ON public.reference_daily_discharge "
        f"FOR EACH STATEMENT {_WHEN} "
        "EXECUTE FUNCTION public.operator_guard_truncate()"
    )


def downgrade() -> None:
    # Same lock discipline as 0103: bounded wait, refuse while rows remain.
    op.execute("""
SET LOCAL lock_timeout = '5s';
LOCK TABLE reference_daily_discharge IN ACCESS EXCLUSIVE MODE;
LOCK TABLE reference_discharge_deliveries IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
 IF EXISTS (SELECT 1 FROM reference_daily_discharge)
  OR EXISTS (SELECT 1 FROM reference_discharge_deliveries) THEN
  RAISE EXCEPTION 'cannot downgrade with retained reference daily discharge';
 END IF;
END $$;
DROP TABLE reference_discharge_deliveries;
DROP TABLE reference_daily_discharge;
DROP FUNCTION public.operator_guard_reference_discharge_row();
RESET lock_timeout;
""")
