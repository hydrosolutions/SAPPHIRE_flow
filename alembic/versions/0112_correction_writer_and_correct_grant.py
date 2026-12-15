"""Correction writer guard predicate and the `correct` station grant (Stage 2 M2-write).

Two changes, one migration:

1. The 0104 `level_corrections` INSERT and UPDATE row guards fire for the operator
   OR the new `sapphire_correction_writer` login role (created by
   `docker/bootstrap-roles.sql`, NOLOGIN unless the writer overlay enables it). The
   TRUNCATE guard, every 0103/0105/0111 trigger and every older trigger keep the
   operator-only predicate; the writer has no grant on them. The guard function's
   messages say "operator or correction writer". `ALTER TRIGGER` cannot change a
   WHEN clause, so the two triggers are dropped and recreated.
2. `human_station_grants` gains the `correct` permission: the CHECK allows it, and
   the 0062 deferred constraint trigger function requires a `review` grant for BOTH
   `publish` and `correct` (still firing on deletion of the review grant, still
   refusing a change of owner or station). Existing grants are untouched.

Downgrade restores the operator-only predicate and the old function text, and
refuses while any `correct` grant exists.
"""

from alembic import op

revision = "0112"
down_revision = "0111"
branch_labels = None
depends_on = None

_LOCK_NAMESPACE = 0x4C564343

_OPERATOR_ONLY = "WHEN (session_user = 'sapphire_operator')"
_OPERATOR_OR_WRITER = (
    "WHEN (session_user IN ('sapphire_operator', 'sapphire_correction_writer'))"
)


def _guard_function(who: str) -> str:
    return f"""
CREATE OR REPLACE FUNCTION public.operator_guard_level_correction_row()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.station_id IS DISTINCT FROM OLD.station_id THEN
            RAISE EXCEPTION '{who} UPDATE of %.% may not move a row',
                TG_TABLE_SCHEMA, TG_TABLE_NAME
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF OLD.valid_to IS NOT NULL OR OLD.ended_at IS NOT NULL
           OR NEW.valid_to IS NULL OR NEW.ended_at IS NULL THEN
            RAISE EXCEPTION '{who} UPDATE of %.% may only end an open record',
                TG_TABLE_SCHEMA, TG_TABLE_NAME
                USING ERRCODE = 'insufficient_privilege';
        END IF;
    ELSIF NEW.ended_at IS NOT NULL THEN
        RAISE EXCEPTION '{who} INSERT of %.% may not create an ended record',
            TG_TABLE_SCHEMA, TG_TABLE_NAME
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NOT EXISTS (
        SELECT 1
        FROM public.stations AS s
        JOIN public.tenants AS t ON t.id = s.tenant_id
        WHERE s.id = NEW.station_id AND t.code = 'chwrr'
    ) THEN
        RAISE EXCEPTION
            '{who} % of %.% refused: the station is outside tenant %',
            TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME, 'chwrr'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF pg_catalog.current_setting('transaction_isolation') <> 'read committed' THEN
            RAISE EXCEPTION
                '{who} INSERT of %.% requires READ COMMITTED isolation',
                TG_TABLE_SCHEMA, TG_TABLE_NAME
                USING ERRCODE = 'invalid_transaction_state';
        END IF;
        PERFORM pg_catalog.pg_advisory_xact_lock(
            {_LOCK_NAMESPACE},
            ('x' || substr(replace(NEW.station_id::text, '-', ''), 1, 8))::bit(32)::int
        );
        IF EXISTS (
            SELECT 1 FROM public.level_corrections AS c
            WHERE c.station_id = NEW.station_id AND c.series = NEW.series
              AND tstzrange(c.valid_from, c.valid_to, '[)')
                  && tstzrange(NEW.valid_from, NEW.valid_to, '[)')
        ) THEN
            RAISE EXCEPTION
                '{who} INSERT of %.% refused: the interval overlaps another record',
                TG_TABLE_SCHEMA, TG_TABLE_NAME
                USING ERRCODE = 'exclusion_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$
"""


def _grant_function(requires: str) -> str:
    return f"""
CREATE OR REPLACE FUNCTION check_human_publish_grant() RETURNS trigger AS $$
DECLARE
    dependent text;
BEGIN
    IF TG_OP = 'UPDATE' AND
        (OLD.user_id, OLD.station_id) IS DISTINCT FROM
        (NEW.user_id, NEW.station_id) THEN
        RAISE EXCEPTION 'grant ownership and station cannot change'
            USING ERRCODE = '23514';
    END IF;
    PERFORM 1 FROM public.users
    WHERE id = COALESCE(NEW.user_id, OLD.user_id)
    FOR UPDATE;
    SELECT dependent_grant.permission INTO dependent
    FROM public.human_station_grants AS dependent_grant
    WHERE dependent_grant.user_id = COALESCE(NEW.user_id, OLD.user_id)
      AND dependent_grant.station_id = COALESCE(NEW.station_id, OLD.station_id)
      AND dependent_grant.permission IN ({requires})
    ORDER BY dependent_grant.permission
    LIMIT 1;
    IF dependent IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM public.human_station_grants AS review_grant
        WHERE review_grant.user_id = COALESCE(NEW.user_id, OLD.user_id)
          AND review_grant.station_id = COALESCE(NEW.station_id, OLD.station_id)
          AND review_grant.permission = 'review'
    ) THEN
        RAISE EXCEPTION '% grant requires review grant', dependent
            USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql
"""


def _replace_guard_triggers(when: str) -> None:
    for event in ("insert", "update"):
        op.execute(
            f"DROP TRIGGER trg_level_corrections_operator_guard_{event} "
            "ON public.level_corrections"
        )
        op.execute(
            f"CREATE TRIGGER trg_level_corrections_operator_guard_{event} "
            f"BEFORE {event.upper()} ON public.level_corrections "
            f"FOR EACH ROW {when} "
            "EXECUTE FUNCTION public.operator_guard_level_correction_row()"
        )


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("LOCK TABLE level_corrections IN ACCESS EXCLUSIVE MODE")
    op.execute(_guard_function("operator or correction writer"))
    _replace_guard_triggers(_OPERATOR_OR_WRITER)
    op.execute("LOCK TABLE human_station_grants IN ACCESS EXCLUSIVE MODE")
    op.execute(
        "ALTER TABLE human_station_grants "
        "DROP CONSTRAINT ck_human_station_grants_permission, "
        "ADD CONSTRAINT ck_human_station_grants_permission "
        "CHECK (permission IN ('review', 'publish', 'correct'))"
    )
    op.execute(_grant_function("'publish', 'correct'"))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("LOCK TABLE level_corrections IN ACCESS EXCLUSIVE MODE")
    op.execute("LOCK TABLE human_station_grants IN ACCESS EXCLUSIVE MODE")
    op.execute("""
DO $$
BEGIN
 IF EXISTS (SELECT 1 FROM human_station_grants WHERE permission = 'correct') THEN
  RAISE EXCEPTION 'cannot downgrade with correct grants; revoke them first';
 END IF;
END $$
""")
    # The writer exists only with these guards; take its login and tables away
    # first so the operator-only guards never face a provisioned writer.
    op.execute("""
DO $$
BEGIN
 IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sapphire_correction_writer') THEN
  ALTER ROLE sapphire_correction_writer NOLOGIN PASSWORD NULL;
  REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public
   FROM sapphire_correction_writer;
  REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public
   FROM sapphire_correction_writer;
 END IF;
END $$
""")
    op.execute(_grant_function("'publish'"))
    op.execute(
        "ALTER TABLE human_station_grants "
        "DROP CONSTRAINT ck_human_station_grants_permission, "
        "ADD CONSTRAINT ck_human_station_grants_permission "
        "CHECK (permission IN ('review', 'publish'))"
    )
    _replace_guard_triggers(_OPERATOR_ONLY)
    op.execute(_guard_function("operator"))
