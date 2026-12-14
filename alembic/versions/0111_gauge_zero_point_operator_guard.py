"""Operator guards for the gauge-link tables (gauge-link plan M2a).

The operator command `cli/gauge_zero_points` writes `gauge_locations` and
`gauge_zero_points`. Row triggers `WHEN (session_user = 'sapphire_operator')` (the
0104 pattern) limit the operator to stations of tenant `chwrr`; an UPDATE may not
change a zero point's `id`, `location_id` or `gauge_kind`, nor a location's `id`,
`station_id` or `tenant_id`. A `BEFORE TRUNCATE` guard (the shared
`operator_guard_truncate`) covers both tables. The grants (SELECT, INSERT on both,
UPDATE on `gauge_zero_points` only; no DELETE or TRUNCATE) are in
`docker/bootstrap-roles.sql`, behind the `operator_guard_ok` gate. No column change.

Known limits (MVP, accepted): the bootstrap guard count still passes if a
reference-table guard set is absent together with an offsetting surviving trigger
(not a reachable state); the check-then-grant in the bootstrap is not atomic (the
bootstrap is operator-run during maintenance); the command's station advisory lock
assumes the default READ COMMITTED isolation.
"""

from alembic import op

revision = "0111"
down_revision = "0110"
branch_labels = None
depends_on = None

_TENANT = "chwrr"

_FUNCTION_HEAD = """
CREATE FUNCTION public.{name}() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
"""
_FUNCTION_TAIL = f"""
    IF NOT EXISTS (
        SELECT 1
        FROM public.stations AS s
        JOIN public.tenants AS t ON t.id = s.tenant_id
        WHERE s.id = {{station}} AND t.code = '{_TENANT}'
    ) THEN
        RAISE EXCEPTION
            'operator % of %.% refused: the station is outside tenant %',
            TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME, '{_TENANT}'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END;
$$
"""


def _immutable(*columns: str) -> str:
    changed = " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in columns)
    return f"""
    IF TG_OP = 'UPDATE' AND ({changed}) THEN
        RAISE EXCEPTION 'operator UPDATE of %.% may not change {", ".join(columns)}',
            TG_TABLE_SCHEMA, TG_TABLE_NAME
            USING ERRCODE = 'insufficient_privilege';
    END IF;"""


_LOCATION_FUNCTION = (
    _FUNCTION_HEAD.format(name="operator_guard_gauge_location_row")
    + _immutable("id", "station_id", "tenant_id")
    + _FUNCTION_TAIL.format(station="NEW.station_id")
)
_ZERO_POINT_FUNCTION = (
    _FUNCTION_HEAD.format(name="operator_guard_gauge_zero_point_row")
    + _immutable("id", "location_id", "gauge_kind")
    + _FUNCTION_TAIL.format(
        station="(SELECT l.station_id FROM public.gauge_locations AS l "
        "WHERE l.id = NEW.location_id)"
    )
)

_WHEN = "WHEN (session_user = 'sapphire_operator')"
_GUARDED = (
    ("gauge_locations", "operator_guard_gauge_location_row"),
    ("gauge_zero_points", "operator_guard_gauge_zero_point_row"),
)


def upgrade() -> None:
    op.execute(_LOCATION_FUNCTION)
    op.execute(_ZERO_POINT_FUNCTION)
    for table, function in _GUARDED:
        for event in ("insert", "update"):
            op.execute(
                f"CREATE TRIGGER trg_{table}_operator_guard_{event} "
                f"BEFORE {event.upper()} ON public.{table} "
                f"FOR EACH ROW {_WHEN} EXECUTE FUNCTION public.{function}()"
            )
        op.execute(
            f"CREATE TRIGGER trg_{table}_operator_guard_truncate "
            f"BEFORE TRUNCATE ON public.{table} "
            f"FOR EACH STATEMENT {_WHEN} "
            "EXECUTE FUNCTION public.operator_guard_truncate()"
        )


_REVOKE = """
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'sapphire_operator'
    ) THEN
        REVOKE ALL ON public.gauge_locations, public.gauge_zero_points
            FROM sapphire_operator;
    END IF;
END $$
"""


def downgrade() -> None:
    # Revoke first: with the guards gone the operator's write grants would be
    # unguarded until the bootstrap runs again.
    op.execute(_REVOKE)
    for table, function in reversed(_GUARDED):
        for event in ("insert", "update", "truncate"):
            op.execute(
                f"DROP TRIGGER trg_{table}_operator_guard_{event} ON public.{table}"
            )
        op.execute(f"DROP FUNCTION public.{function}()")
