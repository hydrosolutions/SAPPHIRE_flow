"""Gauge locations and per-gauge zero points (gauge-link plan M1).

`gauge_locations` links the automatic and manual gauge of one station;
`gauge_zero_points` holds one zero point (elevation, assumed or confirmed) per gauge.
Nothing existing reads them: `stations.water_level_datum_masl` and the manual
readings' `stage_reference` stay authoritative, so rollout changes no output.

The backfill is plain SQL and idempotent (second run inserts nothing). Grants: PUBLIC
revoked; the runtime logins read through the bootstrap blanket SELECT. There is no
write grant and no guard until the tool-only writer role exists (M4).
"""

from alembic import op

revision = "0109"
down_revision = "0108"
branch_labels = None
depends_on = None

_FINITE = "NOT IN ('NaN'::float8, 'Infinity'::float8, '-Infinity'::float8)"

_BACKFILL = """
INSERT INTO gauge_locations (tenant_id, station_id)
SELECT s.tenant_id, s.id FROM stations s
WHERE s.water_level_datum_masl IS NOT NULL
   OR EXISTS (SELECT 1 FROM manual_stage_readings m WHERE m.station_id = s.id)
ON CONFLICT (station_id) DO NOTHING;

INSERT INTO gauge_zero_points
    (location_id, gauge_kind, zero_point_masl, datum_status, updated_by, updated_at)
SELECT l.id, 'automatic', s.water_level_datum_masl, 'assumed',
       'migration-0109', now()
FROM gauge_locations l JOIN stations s ON s.id = l.station_id
WHERE s.water_level_datum_masl IS NOT NULL
ON CONFLICT (location_id, gauge_kind) DO NOTHING;

INSERT INTO gauge_zero_points
    (location_id, gauge_kind, zero_point_masl, datum_status, updated_by, updated_at)
SELECT l.id, 'manual', s.water_level_datum_masl,
       CASE WHEN EXISTS (SELECT 1 FROM manual_stage_readings m
                         WHERE m.station_id = s.id AND m.superseded_at IS NULL)
             AND NOT EXISTS (SELECT 1 FROM manual_stage_readings m
                             WHERE m.station_id = s.id AND m.superseded_at IS NULL
                               AND m.stage_reference <> 'confirmed_same_as_rating')
            THEN 'confirmed' ELSE 'assumed' END,
       'migration-0109', now()
FROM gauge_locations l JOIN stations s ON s.id = l.station_id
WHERE EXISTS (SELECT 1 FROM manual_stage_readings m WHERE m.station_id = s.id)
ON CONFLICT (location_id, gauge_kind) DO NOTHING;
"""


def upgrade() -> None:
    op.execute(f"""
CREATE TABLE gauge_locations (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 tenant_id uuid NOT NULL,
 station_id uuid NOT NULL,
 name text,
 created_at timestamptz NOT NULL DEFAULT now(),
 CONSTRAINT uq_gauge_locations_station UNIQUE (station_id),
 CONSTRAINT fk_gauge_locations_station_tenant
  FOREIGN KEY (station_id, tenant_id) REFERENCES stations (id, tenant_id)
);
CREATE TABLE gauge_zero_points (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 location_id uuid NOT NULL REFERENCES gauge_locations (id),
 gauge_kind text NOT NULL,
 zero_point_masl double precision,
 datum_status text NOT NULL,
 feed_offset_m double precision,
 note text,
 updated_by text NOT NULL,
 updated_at timestamptz NOT NULL,
 CONSTRAINT uq_gauge_zero_points_location_kind UNIQUE (location_id, gauge_kind),
 CONSTRAINT ck_gauge_zero_points_kind
  CHECK (gauge_kind IN ('automatic', 'manual')),
 CONSTRAINT ck_gauge_zero_points_status
  CHECK (datum_status IN ('assumed', 'confirmed')),
 CONSTRAINT ck_gauge_zero_points_finite CHECK (
  (zero_point_masl IS NULL OR zero_point_masl {_FINITE})
  AND (feed_offset_m IS NULL OR feed_offset_m {_FINITE})),
 CONSTRAINT ck_gauge_zero_points_feed_offset_automatic
  CHECK (feed_offset_m IS NULL OR gauge_kind = 'automatic'),
 CONSTRAINT ck_gauge_zero_points_feed_offset_bound
  CHECK (feed_offset_m IS NULL OR abs(feed_offset_m) <= 1.0),
 CONSTRAINT ck_gauge_zero_points_updated_by
  CHECK (length(btrim(updated_by)) > 0)
);
REVOKE ALL ON gauge_locations, gauge_zero_points FROM PUBLIC;
""")
    op.execute(_BACKFILL)


def downgrade() -> None:
    op.execute("DROP TABLE gauge_zero_points; DROP TABLE gauge_locations;")
