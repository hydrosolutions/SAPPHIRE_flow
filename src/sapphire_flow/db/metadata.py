# pyright: reportUnknownArgumentType=false, reportUnknownMemberType=false
import sqlalchemy as sa
from geoalchemy2 import Geometry
from sqlalchemy.dialects.postgresql import (
    ARRAY,
    BIGINT,
    BYTEA,
    INET,
    INTERVAL,
    JSONB,
    UUID,
)

metadata = sa.MetaData()

# Plan 147 Slice A: every `tenant_id` column is NOT NULL with NO server
# default — tenant ownership is an explicit decision at every writer boundary
# (migrations 0042-0044 backfill the seeded `sapphire` tenant onto pre-existing
# rows, then DROP the backfill default). A raw INSERT that omits tenant_id
# therefore fails loud (NotNullViolation) instead of silently defaulting to
# Swiss.

# ──────────────────────────────────────────────
# REFERENCE DATA
# ──────────────────────────────────────────────

parameters = sa.Table(
    "parameters",
    metadata,
    sa.Column("name", sa.Text, primary_key=True),
    sa.Column("display_name", sa.Text, nullable=False),
    sa.Column("unit", sa.Text, nullable=False),
    sa.Column(
        "parameter_domain",
        sa.Text,
        sa.CheckConstraint("parameter_domain IN ('river', 'weather')"),
        nullable=False,
    ),
    sa.Column(
        "aggregation_method",
        sa.Text,
        sa.CheckConstraint("aggregation_method IN ('sum', 'mean')"),
        nullable=False,
    ),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
)

# ──────────────────────────────────────────────
# STATION DOMAIN
# ──────────────────────────────────────────────

# Plan 120 Task 0A: provenance for an accepted basin/static package
# (docs/requirements/04-basin-static-artifact-contract.md). `package_id` is
# the PRODUCER-declared identifier (manifest.json "package_id"), not a
# SAP3-generated UUID — see tests/fixtures/basin_static/nepal-dhm-basins/
# manifest.json:3. Package files themselves are discarded after import;
# `checksums` retains the computed payload-set hashes (`04:429-430`).
basin_static_packages = sa.Table(
    "basin_static_packages",
    metadata,
    sa.Column("package_id", sa.Text, primary_key=True),
    sa.Column("network", sa.Text, nullable=False),
    sa.Column("contract_version", sa.Text, nullable=False),
    sa.Column("checksums", JSONB, nullable=False),
    sa.Column("extractor_name", sa.Text, nullable=True),
    sa.Column("extractor_version", sa.Text, nullable=True),
    sa.Column("source_datasets", JSONB, nullable=True),
    sa.Column("climatology_window", JSONB, nullable=True),
    sa.Column(
        "imported_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    # Plan 120 Phase 2 fixer round (2026-07-23): a deterministic canonical
    # fingerprint of the validated manifest metadata + computed payload
    # checksums (`types/basin_package.py::compute_package_fingerprint`).
    # Re-imports compare against this stored value so a manifest-only mutation
    # under the same `package_id` is caught as an immutability violation, not a
    # silent no-op. Additive; nullable so it is additive over 0039's table.
    sa.Column("fingerprint", sa.Text, nullable=True),
)

basins = sa.Table(
    "basins",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("code", sa.Text, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column(
        "geometry",
        Geometry("MULTIPOLYGON", srid=4326),
        nullable=False,
    ),
    sa.Column("area_km2", sa.Float, nullable=True),
    sa.Column("attributes", JSONB, nullable=True),
    sa.Column("regional_basin", sa.Text, nullable=True),
    sa.Column("band_geometries", JSONB, nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.Column("network", sa.Text, nullable=False),
    # Plan 120 Task 0A: the basin/static package that produced the CURRENT
    # projection row (additive, nullable — NULL for legacy/non-package
    # basins).
    sa.Column(
        "package_id",
        sa.Text,
        sa.ForeignKey("basin_static_packages.package_id"),
        nullable=True,
    ),
    sa.UniqueConstraint("network", "code", name="uq_basins_network_code"),
)

# Plan 120 Task 0A: append-only version history for `basins`, keyed to the
# STABLE `basins.id` (inbound FKs from `stations.basin_id` and the §5a table
# stay valid across corrections — see "Versioned basin state" in
# docs/plans/archive/120-basin-static-importer.md). `basins` keeps projecting the
# CURRENT version (readers unchanged); this table is the audit trail +
# lineage-join target. `package_id` NULLable — legacy/non-package rows carry
# NULL (Task 0A "Legacy backfill" / "Ongoing non-package basin inserts").
# `gateway_mapping` is a snapshot of this version's §5a rows, sourced from
# the in-memory Task 1B package structure (never a DB read-back — see
# "gateway_mapping source of truth").
basin_versions = sa.Table(
    "basin_versions",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "basin_id", UUID(as_uuid=True), sa.ForeignKey("basins.id"), nullable=False
    ),
    sa.Column(
        "package_id",
        sa.Text,
        sa.ForeignKey("basin_static_packages.package_id"),
        nullable=True,
    ),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("geometry", Geometry("MULTIPOLYGON", srid=4326), nullable=False),
    sa.Column("attributes", JSONB, nullable=True),
    sa.Column("area_km2", sa.Float, nullable=True),
    sa.Column("band_geometries", JSONB, nullable=True),
    sa.Column("gateway_mapping", JSONB, nullable=True),
    # NULL = current version. Exactly one current row per basin is enforced
    # by the partial unique index below, not by this column alone.
    sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        # clock_timestamp() precedent (historical_forcing:642) — a row-level
        # wall clock so a correction transaction's stamp-then-append pair
        # gets distinct, insertion-ordered created_at values.
        server_default=sa.func.clock_timestamp(),
    ),
    sa.UniqueConstraint("basin_id", "version", name="uq_basin_versions_basin_version"),
)

# Exactly one current (superseded_at IS NULL) version per basin — a DB-
# enforced invariant the correction transaction must respect by stamping the
# prior current row's superseded_at BEFORE inserting the new current row
# (major review finding — see plan "Versioned basin state").
sa.Index(
    "uq_basin_versions_one_current_per_basin",
    basin_versions.c.basin_id,
    unique=True,
    postgresql_where=basin_versions.c.superseded_at.is_(None),
)

# Plan 120 Task 0A: lineage join table — which basin VERSION(S) a model
# artifact actually trained on. A join table (not a singular FK on
# `model_artifacts`) because a GROUP-scoped artifact spans many stations →
# many basins → many basin_versions (see plan "Versioned basin state").
# `model_artifacts` itself gains no new column.
model_artifact_basin_versions = sa.Table(
    "model_artifact_basin_versions",
    metadata,
    sa.Column(
        "model_artifact_id",
        UUID(as_uuid=True),
        sa.ForeignKey("model_artifacts.id"),
        nullable=False,
    ),
    sa.Column(
        "basin_version_id",
        UUID(as_uuid=True),
        sa.ForeignKey("basin_versions.id"),
        nullable=False,
    ),
    sa.PrimaryKeyConstraint("model_artifact_id", "basin_version_id"),
)

# Plan 399 T4 — warm-start (fine-tune) provenance: what a retrained artifact
# was derived FROM, and the configuration the run used.
#
# A SIDE TABLE, not columns on `model_artifacts` — the same reasoning as
# `model_artifact_basin_versions` above: `model_artifacts` itself gains no new
# column. One row per retrained artifact.
#
# ⛔ `ondelete` is deliberately RESTRICT (the SQLAlchemy default for a plain
# ForeignKey): deleting a base artifact that something was fine-tuned from is
# REFUSED. CASCADE would delete this row, which passes a naive "no orphan
# remains" check while destroying the only answer to "what was this fine-tuned
# from?" — the question the table exists for. Supersession is unaffected: it
# marks status (`services/training.py`), it does not delete.
model_artifact_warm_start = sa.Table(
    "model_artifact_warm_start",
    metadata,
    sa.Column(
        "model_artifact_id",
        UUID(as_uuid=True),
        sa.ForeignKey("model_artifacts.id"),
        primary_key=True,
    ),
    # The donor. RESTRICT is EXPLICIT rather than left to the default: the
    # default (NO ACTION) also refuses, but the intent belongs in the schema
    # where the next reader sees it, not in a default.
    sa.Column(
        "base_artifact_id",
        UUID(as_uuid=True),
        sa.ForeignKey("model_artifacts.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    # The donor's config identity, resolved from the DONOR's own provenance —
    # never by hashing whatever template is installed today (§ 13). NULL when
    # the donor pre-dates this table and was not imported, with the reason in
    # `base_config_unknown_reason`.
    sa.Column("base_config_path", sa.Text(), nullable=True),
    sa.Column("base_config_sha256", sa.Text(), nullable=True),
    sa.Column("base_config_unknown_reason", sa.Text(), nullable=True),
    # What the donor was TRAINED with. Nullable because it may be UNKNOWN, not
    # known-absent: an imported donor's external training params are not
    # recoverable from SAP3 (§ 5a).
    sa.Column("base_params_path", sa.Text(), nullable=True),
    sa.Column("base_params_unknown_reason", sa.Text(), nullable=True),
    # D3's other half: the configuration THIS run was given, stored verbatim so
    # "which strategy produced this artifact?" is answerable later. Opaque to
    # SAP3 by decision (owner: accepted as config for v1).
    sa.Column(
        "run_config",
        JSONB,
        nullable=False,
        server_default=sa.text("'{}'::jsonb"),
    ),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
)

# The audit question "what was fine-tuned FROM this artifact?" keys on the
# donor, which the PK (`model_artifact_id`) cannot serve.
sa.Index(
    "ix_model_artifact_warm_start_base",
    model_artifact_warm_start.c.base_artifact_id,
)


# The correction path looks up lineage rows by `basin_version_id`, which the
# composite PK `(model_artifact_id, basin_version_id)` cannot serve (its leading
# column is `model_artifact_id`). A dedicated single-column index makes that
# query index-servable.
sa.Index(
    "ix_model_artifact_basin_versions_basin_version_id",
    model_artifact_basin_versions.c.basin_version_id,
)

# Plan 147 Slice A: the tenant-model foundation. `code` is the human/config
# handle (e.g. "sapphire", "dhm") resolved to a TenantId once at the
# config/CLI boundary (services/tenant_boundary.py). Seeded with a default
# `sapphire` tenant by migration 0041 (types/tenant.py:DEFAULT_TENANT_ID).
tenants = sa.Table(
    "tenants",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("code", sa.Text, nullable=False, unique=True),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
)

stations = sa.Table(
    "stations",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("code", sa.Text, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("location", Geometry("POINT", srid=4326), nullable=False),
    sa.Column("altitude_masl", sa.Float, nullable=True),
    sa.Column("water_level_datum_masl", sa.Float, nullable=True),
    sa.Column("water_level_unit", sa.Text, nullable=True),
    sa.Column(
        "water_level_gauge_type",
        sa.Text,
        sa.CheckConstraint(
            "water_level_gauge_type IN ('staff_or_pressure', 'bridge_sensor')",
            name="ck_stations_water_level_gauge_type",
        ),
        nullable=True,
    ),
    sa.Column(
        "water_level_sensor_masl",
        sa.Float,
        sa.CheckConstraint(
            "water_level_sensor_masl IS NULL "
            "OR water_level_gauge_type IS NOT DISTINCT FROM 'bridge_sensor'",
            name="ck_stations_water_level_sensor_pairing",
        ),
        nullable=True,
    ),
    sa.Column(
        "station_kind",
        sa.Text,
        sa.CheckConstraint("station_kind IN ('weather', 'river', 'lake')"),
        nullable=False,
    ),
    sa.Column(
        "basin_id", UUID(as_uuid=True), sa.ForeignKey("basins.id"), nullable=True
    ),
    sa.Column("timezone", sa.Text, nullable=False),
    sa.Column("regulation_type", sa.Text, nullable=True),
    sa.Column("forecast_targets", JSONB, nullable=True),
    sa.Column("measured_parameters", ARRAY(sa.Text), nullable=False),
    sa.Column(
        "station_status",
        sa.Text,
        sa.CheckConstraint(
            "station_status IN "
            "('onboarding', 'operational', 'suspended', 'decommissioned')"
        ),
        nullable=False,
        server_default="onboarding",
    ),
    # Plan 545 M1: stored now, used only by Stage 2.
    sa.Column(
        "discharge_source",
        sa.Text,
        nullable=False,
        server_default="manual_converted",
    ),
    sa.Column(
        "level_correction_active",
        sa.Boolean,
        nullable=False,
        server_default=sa.text("false"),
    ),
    sa.CheckConstraint(
        "discharge_source IN ('manual_converted', 'corrected_automatic')",
        name="ck_stations_discharge_source",
    ),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.Column(
        "updated_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.Column("network", sa.Text, nullable=False),
    sa.Column(
        "ownership",
        sa.Text,
        sa.CheckConstraint("ownership IN ('own', 'foreign')"),
        nullable=False,
        server_default="own",
    ),
    sa.Column("wigos_id", sa.Text, nullable=True),
    sa.Column(
        "ingest_paused",
        sa.Boolean,
        nullable=False,
        server_default=sa.false(),
    ),
    sa.Column(
        "gauging_status",
        sa.Text,
        sa.CheckConstraint(
            "gauging_status IN ('gauged', 'ungauged', 'calculated')",
            name="ck_stations_gauging_status",
        ),
        nullable=False,
        server_default="gauged",
    ),
    # Plan 147 Slice A: canonical tenant ownership (R4 LOCKED). Added by
    # migration 0042 (add-nullable -> backfill `sapphire` -> NOT NULL).
    sa.Column(
        "tenant_id",
        UUID(as_uuid=True),
        sa.ForeignKey("tenants.id"),
        nullable=False,
    ),
    sa.CheckConstraint(
        "water_level_gauge_type IS NULL OR water_level_datum_masl IS NOT NULL",
        name="ck_stations_water_level_gauge_datum",
    ),
    sa.CheckConstraint(
        "water_level_gauge_type IS DISTINCT FROM 'bridge_sensor' "
        "OR water_level_sensor_masl IS NOT NULL",
        name="ck_stations_water_level_bridge_sensor",
    ),
    sa.UniqueConstraint("network", "code", name="uq_stations_network_code"),
    # (id, tenant_id) is redundant with the PK alone but is the FK target the
    # station_group_members composite FK binds tenant identity through.
    sa.UniqueConstraint("id", "tenant_id", name="uq_stations_id_tenant_id"),
)

station_thresholds = sa.Table(
    "station_thresholds",
    metadata,
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("danger_level", sa.Text, nullable=False),
    sa.Column("parameter", sa.Text, nullable=False),
    sa.Column("value", sa.Float, nullable=False),
    sa.Column(
        "source",
        sa.Text,
        sa.CheckConstraint("source IN ('authority', 'inferred')"),
        nullable=False,
    ),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.Column(
        "updated_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.PrimaryKeyConstraint("station_id", "danger_level", "parameter"),
)

station_weather_sources = sa.Table(
    "station_weather_sources",
    metadata,
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("nwp_source", sa.Text, nullable=False),
    sa.Column(
        "extraction_type",
        sa.Text,
        sa.CheckConstraint(
            "extraction_type IN ('point', 'basin_average', 'elevation_band')"
        ),
        nullable=False,
    ),
    sa.Column(
        "status",
        sa.Text,
        sa.CheckConstraint("status IN ('active', 'inactive')"),
        nullable=False,
        server_default="active",
    ),
    sa.Column(
        "role",
        sa.Text,
        sa.CheckConstraint(
            "role IS NULL OR role IN ('forecast', 'reanalysis', 'operational')"
        ),
        nullable=True,
    ),
    sa.PrimaryKeyConstraint("station_id", "nwp_source"),
)

# §5a mapping table (docs/requirements/04-basin-static-artifact-contract.md
# §5a; Plan 082 Task 2D). Additive — does not touch `basins`. Schema + reader
# owned by 082; rows populated by Plan 120's basin/static package importer.
recap_gateway_polygon_bindings = sa.Table(
    "recap_gateway_polygon_bindings",
    metadata,
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column(
        "basin_id", UUID(as_uuid=True), sa.ForeignKey("basins.id"), nullable=False
    ),
    sa.Column("gateway_hru_name", sa.Text, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column(
        "spatial_type",
        sa.Text,
        sa.CheckConstraint("spatial_type IN ('basin_average', 'elevation_band')"),
        nullable=False,
    ),
    sa.Column("band_id", sa.Integer, nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    # Plan 120 Task 0A: additive provenance columns (owner: 120). Schema +
    # the base six columns + the resolver stay owned by 082. Nullable so
    # 082's own fixture callers that omit them still compile/insert.
    sa.Column(
        "package_id",
        sa.Text,
        sa.ForeignKey("basin_static_packages.package_id"),
        nullable=True,
    ),
    sa.Column("imported_at", sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint("station_id", "gateway_hru_name", "name"),
)

# At most one basin_average binding per station (Codex review Finding 3):
# `GatewayPolygonResolver.resolve` picks `basin_average[0]` from
# `fetch_bindings_for_station` — the PK alone (station_id, gateway_hru_name,
# name) permits multiple basin_average rows per station (e.g. a lingering
# `g_5501_old` alongside `g_5501`), which would make resolution silently
# arbitrary/stale. Invalid states unrepresentable: Plan 120's §5a importer
# must upsert-REPLACE the basin_average binding for a station (delete-then-
# insert or an explicit replace), never accumulate additional rows.
sa.Index(
    "uq_recap_gateway_polygon_bindings_one_basin_average_per_station",
    recap_gateway_polygon_bindings.c.station_id,
    unique=True,
    postgresql_where=recap_gateway_polygon_bindings.c.spatial_type == "basin_average",
)

station_groups = sa.Table(
    "station_groups",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    # Plan 147 Slice A: name is unique PER TENANT (migration 0043 replaces the
    # old global UNIQUE(name) with UNIQUE(tenant_id, name)) — name alone is no
    # longer a key.
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("description", sa.Text, nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.Column(
        "tenant_id",
        UUID(as_uuid=True),
        sa.ForeignKey("tenants.id"),
        nullable=False,
    ),
    sa.UniqueConstraint("tenant_id", "name", name="uq_station_groups_tenant_id_name"),
    sa.UniqueConstraint("id", "tenant_id", name="uq_station_groups_id_tenant_id"),
)

station_group_members = sa.Table(
    "station_group_members",
    metadata,
    sa.Column(
        "group_id",
        UUID(as_uuid=True),
        sa.ForeignKey("station_groups.id"),
        nullable=False,
    ),
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    # Plan 147 Slice A: participates in TWO composite FKs below so tenant
    # identity is structurally forced to agree across station/group/member —
    # a mismatched row is unrepresentable at the DB, through every writer
    # (added by migration 0044).
    sa.Column(
        "tenant_id",
        UUID(as_uuid=True),
        nullable=False,
    ),
    sa.PrimaryKeyConstraint("group_id", "station_id"),
    sa.ForeignKeyConstraint(
        ["station_id", "tenant_id"],
        ["stations.id", "stations.tenant_id"],
        name="fk_station_group_members_station_tenant",
    ),
    sa.ForeignKeyConstraint(
        ["group_id", "tenant_id"],
        ["station_groups.id", "station_groups.tenant_id"],
        name="fk_station_group_members_group_tenant",
    ),
)

sa.Index(
    "ix_station_group_members_station_id",
    station_group_members.c.station_id,
)

# ──────────────────────────────────────────────
# OBSERVATION DOMAIN
# v0: no rating_curve_id, no rating_curve_correction_version
# ──────────────────────────────────────────────

observations = sa.Table(
    "observations",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
    sa.Column("parameter", sa.Text, nullable=False),
    sa.Column("value", sa.Float, nullable=True),
    sa.Column(
        "source",
        sa.Text,
        # Plan 035 Task 2: 'rating_curve_derived' (DHM level->discharge) and
        # 'component_derived' (Plan 015, forward-compat) join the v0 set.
        sa.CheckConstraint(
            "source IN ('measured', 'manual_import', 'rating_curve_derived', "
            "'component_derived')",
            name="ck_observations_source",
        ),
        nullable=False,
    ),
    # Plan 035 Task 2: provenance for rating-curve-derived discharge. NULL for
    # directly-measured values. The composite FK below (station_id,
    # rating_curve_id) enforces that a row can only bind a curve for its OWN
    # station — MATCH SIMPLE skips the check when rating_curve_id IS NULL.
    sa.Column("rating_curve_id", UUID(as_uuid=True), nullable=True),
    sa.Column("rating_curve_correction_version", sa.Text, nullable=True),
    sa.Column("delivery_id", sa.Text, nullable=True),
    sa.Column(
        "qc_status",
        sa.Text,
        sa.CheckConstraint(
            "qc_status IN ('raw', 'qc_passed', 'qc_failed', 'qc_suspect', "
            "'missing', 'qc_unchecked')"
        ),
        nullable=False,
        server_default="raw",
    ),
    sa.Column("qc_flags", JSONB, nullable=True),
    sa.Column("qc_rule_version", sa.Text, nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.CheckConstraint(
        "(qc_status = 'missing') = (value IS NULL)",
        name="ck_observations_missing_value",
    ),
    # Plan 035 Task 2: a rating-curve-derived observation may only reference a
    # curve belonging to its own station (MATCH SIMPLE → skipped when NULL).
    sa.ForeignKeyConstraint(
        ["station_id", "rating_curve_id"],
        ["rating_curves.station_id", "rating_curves.id"],
        name="fk_observations_rating_curve_station",
    ),
    # Plan 035 Task 3: composite target so observation_versions can FK
    # (observation_id, station_id) and trust the denormalised station.
    sa.UniqueConstraint("id", "station_id", name="uq_observations_id_station"),
)

# Indexes on observations
sa.Index(
    "ix_observations_station_timestamp",
    observations.c.station_id,
    observations.c.timestamp,
)
sa.Index(
    "ix_observations_station_timestamp_qc_passed",
    observations.c.station_id,
    observations.c.timestamp,
    postgresql_where=observations.c.qc_status == "qc_passed",
)
sa.Index(
    "uq_observations_natural_key",
    observations.c.station_id,
    observations.c.timestamp,
    observations.c.parameter,
    observations.c.source,
    unique=True,
)
# Plan 035 Task 2 — Flow 12 Branch A provenance queries (by station + source).
sa.Index(
    "ix_observations_station_source_ts",
    observations.c.station_id,
    observations.c.source,
    observations.c.timestamp,
)
sa.Index(
    "ix_observations_delivery_id",
    observations.c.delivery_id,
    postgresql_where=observations.c.delivery_id.is_not(None),
)

# ──────────────────────────────────────────────
# RATING CURVE DOMAIN
# Plan 035 Task 1. uploaded_by has no FK yet — users table does not exist in
# the migration chain; a later v1 migration adds the FK once it does.
# ──────────────────────────────────────────────

rating_curves = sa.Table(
    "rating_curves",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
    sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
    sa.Column("points", JSONB, nullable=False),
    sa.Column(
        "interpolation",
        sa.Text,
        nullable=False,
        server_default="linear",
    ),
    sa.Column("uploaded_by", UUID(as_uuid=True), nullable=True),
    sa.Column("delivery_id", sa.Text, nullable=True),
    sa.Column("rating_type_label", sa.Text, nullable=True),
    sa.Column("dated_only", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.UniqueConstraint(
        "station_id", "version", name="uq_rating_curves_station_version"
    ),
    # Plan 035 Task 2: target for the composite same-station FK on observations
    # and forecasts (id is already the PK; this makes (id, station_id) a valid
    # FK reference so a row cannot bind another station's curve).
    sa.UniqueConstraint("id", "station_id", name="uq_rating_curves_id_station"),
)

# Indexes on rating_curves
sa.Index(
    "ix_rating_curves_station_valid_from",
    rating_curves.c.station_id,
    rating_curves.c.valid_from.desc(),
)
sa.Index(
    "ix_rating_curves_delivery_id",
    rating_curves.c.delivery_id,
    postgresql_where=rating_curves.c.delivery_id.is_not(None),
)
sa.Index(
    "uq_rating_curves_station_active",
    rating_curves.c.station_id,
    unique=True,
    postgresql_where=rating_curves.c.valid_to.is_(None),
)

# Plan 035 Task 3: archive of discharge values superseded by a rating-curve
# reprocessing (Flow 12 Branch A). Lightweight — only value + curve refs change.
observation_versions = sa.Table(
    "observation_versions",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("observation_id", UUID(as_uuid=True), nullable=False),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
    sa.Column("parameter", sa.Text, nullable=False),
    sa.Column("value", sa.Float, nullable=True),  # NULL if superseded obs was MISSING
    sa.Column("rating_curve_id", UUID(as_uuid=True), nullable=False),
    sa.Column(
        "superseded_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.Column("superseded_by_curve_id", UUID(as_uuid=True), nullable=False),
    # One archive row per (observation, producing-curve) — idempotent re-runs.
    sa.UniqueConstraint(
        "observation_id", "rating_curve_id", name="uq_observation_versions_obs_curve"
    ),
    # Station denormalisation is DB-trusted: the archived row's station must match
    # the referenced observation's station.
    sa.ForeignKeyConstraint(
        ["observation_id", "station_id"],
        ["observations.id", "observations.station_id"],
        name="fk_observation_versions_observation_station",
    ),
    # Both the producing and the superseding curve must belong to this station.
    sa.ForeignKeyConstraint(
        ["station_id", "rating_curve_id"],
        ["rating_curves.station_id", "rating_curves.id"],
        name="fk_observation_versions_rating_curve_station",
    ),
    sa.ForeignKeyConstraint(
        ["station_id", "superseded_by_curve_id"],
        ["rating_curves.station_id", "rating_curves.id"],
        name="fk_observation_versions_superseding_curve_station",
    ),
)

# Index on observation_versions — epoch-matched lookups (Plan 035 §4).
sa.Index(
    "ix_observation_versions_station_param_ts_curve",
    observation_versions.c.station_id,
    observation_versions.c.parameter,
    observation_versions.c.timestamp,
    observation_versions.c.rating_curve_id,
)

# Plan 015: calculated station formulas — Q_virtual = Σ(wᵢ · Qᵢ) over gauged
# components. One row per (calculated station, component, parameter) validity
# window; the eligibility trigger (added in a separate migration) enforces
# target=CALCULATED + component GAUGED+operational on insert / relation-changing
# update (closure-only updates exempt).
calculated_station_formulas = sa.Table(
    "calculated_station_formulas",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "calculated_station_id",
        UUID(as_uuid=True),
        sa.ForeignKey("stations.id"),
        nullable=False,
    ),
    sa.Column(
        "component_station_id",
        UUID(as_uuid=True),
        sa.ForeignKey("stations.id"),
        nullable=False,
    ),
    sa.Column("parameter", sa.Text, nullable=False),
    sa.Column("weight", sa.Float, nullable=False),  # signed, nonzero, |w| < 1e6
    sa.Column("effective_from", sa.DateTime(timezone=True), nullable=False),
    sa.Column(
        "effective_to", sa.DateTime(timezone=True), nullable=True
    ),  # NULL = current
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.CheckConstraint(
        "calculated_station_id != component_station_id",
        name="ck_csf_distinct_stations",
    ),
    sa.CheckConstraint(
        "weight != 0 AND weight > -1e6 AND weight < 1e6", name="ck_csf_weight_bounds"
    ),
    sa.CheckConstraint(
        "effective_to IS NULL OR effective_to > effective_from",
        name="ck_csf_validity_order",
    ),
)

# Component-lookup index (which calculated stations depend on a component).
sa.Index(
    "ix_csf_component",
    calculated_station_formulas.c.component_station_id,
)
# At most one CURRENT formula row per (calculated station, component, parameter) —
# partial UNIQUE, mirrors the rating_curves active-curve precedent (no btree_gist).
sa.Index(
    "uq_csf_current",
    calculated_station_formulas.c.calculated_station_id,
    calculated_station_formulas.c.component_station_id,
    calculated_station_formulas.c.parameter,
    unique=True,
    postgresql_where=calculated_station_formulas.c.effective_to.is_(None),
)

# ──────────────────────────────────────────────
# WEATHER / NWP DOMAIN
# v0: no is_gap, no gap_status
# ──────────────────────────────────────────────

weather_forecasts = sa.Table(
    "weather_forecasts",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("nwp_source", sa.Text, nullable=False),
    sa.Column("cycle_time", sa.DateTime(timezone=True), nullable=False),
    sa.Column("valid_time", sa.DateTime(timezone=True), nullable=False),
    sa.Column("parameter", sa.Text, nullable=False),
    sa.Column(
        "spatial_type",
        sa.Text,
        sa.CheckConstraint(
            "spatial_type IN ('point', 'basin_average', 'elevation_band')"
        ),
        nullable=False,
    ),
    sa.Column("band_id", sa.Integer, nullable=True),
    sa.Column("member_id", sa.Integer, nullable=True),
    sa.Column("value", sa.Float, nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.CheckConstraint(
        "(spatial_type = 'elevation_band' AND band_id IS NOT NULL) OR "
        "(spatial_type != 'elevation_band' AND band_id IS NULL)",
        name="ck_weather_forecasts_band_id_consistency",
    ),
)

# Indexes on weather_forecasts
sa.Index(
    "ix_weather_forecasts_station_source_cycle_valid",
    weather_forecasts.c.station_id,
    weather_forecasts.c.nwp_source,
    weather_forecasts.c.cycle_time,
    weather_forecasts.c.valid_time,
)
sa.Index(
    "ix_weather_forecasts_station_source_valid_cycle_desc",
    weather_forecasts.c.station_id,
    weather_forecasts.c.nwp_source,
    weather_forecasts.c.valid_time,
    weather_forecasts.c.cycle_time.desc(),
)
sa.Index(
    "uq_weather_forecasts_natural_key",
    weather_forecasts.c.station_id,
    weather_forecasts.c.nwp_source,
    weather_forecasts.c.cycle_time,
    weather_forecasts.c.valid_time,
    weather_forecasts.c.parameter,
    weather_forecasts.c.spatial_type,
    sa.text("COALESCE(band_id, -1)"),
    sa.text("COALESCE(member_id, -1)"),
    unique=True,
)

# ──────────────────────────────────────────────
# HISTORICAL FORCING DOMAIN
# ──────────────────────────────────────────────

historical_forcing = sa.Table(
    "historical_forcing",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("source", sa.Text, nullable=False),
    sa.Column("version", sa.Text, nullable=False),
    sa.Column("valid_time", sa.DateTime(timezone=True), nullable=False),
    sa.Column("parameter", sa.Text, nullable=False),
    sa.Column(
        "spatial_type",
        sa.Text,
        sa.CheckConstraint(
            "spatial_type IN ('point', 'basin_average', 'elevation_band')"
        ),
        nullable=False,
    ),
    sa.Column("band_id", sa.Integer, nullable=True),
    sa.Column("member_id", sa.Integer, nullable=True),
    sa.Column("value", sa.Float, nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        # clock_timestamp() (NOT now()/transaction_timestamp()) returns a
        # row-level wall clock, so multiple versions of one logical key
        # inserted in a SINGLE transaction get distinct, insertion-ordered
        # created_at values — making latest-version supersession deterministic.
        server_default=sa.func.clock_timestamp(),
    ),
    sa.CheckConstraint(
        "(spatial_type = 'elevation_band' AND band_id IS NOT NULL) OR "
        "(spatial_type != 'elevation_band' AND band_id IS NULL)",
        name="ck_historical_forcing_band_id_consistency",
    ),
)

# Indexes on historical_forcing
sa.Index(
    "ix_historical_forcing_station_source_valid",
    historical_forcing.c.station_id,
    historical_forcing.c.source,
    historical_forcing.c.valid_time,
)
sa.Index(
    "uq_historical_forcing_natural_key",
    historical_forcing.c.station_id,
    historical_forcing.c.source,
    historical_forcing.c.version,
    historical_forcing.c.valid_time,
    historical_forcing.c.parameter,
    historical_forcing.c.spatial_type,
    sa.text("COALESCE(band_id, -1)"),
    sa.text("COALESCE(member_id, -1)"),
    unique=True,
)

# ──────────────────────────────────────────────
# MODEL DOMAIN
# ──────────────────────────────────────────────

models = sa.Table(
    "models",
    metadata,
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("display_name", sa.Text, nullable=False),
    sa.Column("display_name_short", sa.Text),
    sa.CheckConstraint(
        "display_name_short IS NULL OR (length(display_name_short) BETWEEN 1 AND 32 "
        "AND display_name_short !~ '^[[:space:]]|[[:space:]]$')",
        name="ck_models_display_name_short",
    ),
    sa.Column(
        "artifact_scope",
        sa.Text,
        sa.CheckConstraint("artifact_scope IN ('station', 'group', 'virtual')"),
        nullable=False,
    ),
    sa.Column("description", sa.Text, nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
)

model_artifacts = sa.Table(
    "model_artifacts",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("model_id", sa.Text, sa.ForeignKey("models.id"), nullable=False),
    sa.Column(
        "station_id",
        UUID(as_uuid=True),
        sa.ForeignKey("stations.id"),
        nullable=True,
    ),
    sa.Column(
        "group_id",
        UUID(as_uuid=True),
        sa.ForeignKey("station_groups.id"),
        nullable=True,
    ),
    sa.Column(
        "status",
        sa.Text,
        sa.CheckConstraint(
            "status IN "
            "('training', 'pending_approval', 'active', 'superseded', 'rejected')"
        ),
        nullable=False,
    ),
    sa.Column("artifact_path", sa.Text, nullable=False),
    sa.Column("sha256_hash", sa.Text, nullable=False, server_default=""),
    sa.Column("serving_config_sha256", sa.Text, nullable=True),
    sa.CheckConstraint(
        "serving_config_sha256 ~ '^[0-9a-f]{64}$'",
        name="ck_model_artifacts_serving_config_sha256",
    ),
    sa.Column("training_period_start", sa.DateTime(timezone=True), nullable=True),
    sa.Column("training_period_end", sa.DateTime(timezone=True), nullable=True),
    sa.Column("trained_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("training_provenance", sa.Text, nullable=False, server_default="known"),
    sa.CheckConstraint(
        "(training_provenance = 'known' AND trained_at IS NOT NULL "
        "AND training_period_start IS NOT NULL AND training_period_end IS NOT NULL) OR "
        "(training_provenance = 'unknown' AND trained_at IS NULL "
        "AND training_period_start IS NULL AND training_period_end IS NULL)",
        name="ck_model_artifacts_training_provenance",
    ),
    sa.Column("promoted_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("promoted_by", UUID(as_uuid=True), nullable=True),
    sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.CheckConstraint(
        "(station_id IS NOT NULL) != (group_id IS NOT NULL)",
        name="ck_model_artifacts_scope_xor",
    ),
)

# Partial unique indexes: at most one active artifact per scope
sa.Index(
    "ix_model_artifacts_station_model_active",
    model_artifacts.c.station_id,
    model_artifacts.c.model_id,
    unique=True,
    postgresql_where=sa.and_(
        model_artifacts.c.status == "active",
        model_artifacts.c.station_id.isnot(None),
    ),
)
sa.Index(
    "ix_model_artifacts_group_model_active",
    model_artifacts.c.group_id,
    model_artifacts.c.model_id,
    unique=True,
    postgresql_where=sa.and_(
        model_artifacts.c.status == "active",
        model_artifacts.c.group_id.isnot(None),
    ),
)

# Plan 157 T3 (G4/G7): provenance for an EXTERNALLY-IMPORTED artifact. A row
# here means the paired model_artifacts row was imported, not trained by
# SAP3 — absence means SAP3-trained. External training dates may explicitly
# be unknown (migration 0088); import time is always known.
# One row per artifact — the FK is also the PK.
model_artifact_provenance = sa.Table(
    "model_artifact_provenance",
    metadata,
    sa.Column(
        "artifact_id",
        UUID(as_uuid=True),
        sa.ForeignKey("model_artifacts.id"),
        primary_key=True,
    ),
    sa.Column("source_repository", sa.Text, nullable=True),
    sa.Column("source_commit", sa.Text, nullable=True),
    sa.Column("config_hash", sa.Text, nullable=True),
    sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("imported_by", sa.Text, nullable=True),
    sa.Column("notes", sa.Text, nullable=True),
)

# INVARIANT: model_assignments must only reference stations with ownership='own'.
# Foreign stations are display-only and never run through local models.
# Enforced at application layer; DB trigger deferred to v1.
model_assignments = sa.Table(
    "model_assignments",
    metadata,
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("model_id", sa.Text, sa.ForeignKey("models.id"), nullable=False),
    sa.Column("time_step", INTERVAL, nullable=False),
    sa.Column(
        "status",
        sa.Text,
        sa.CheckConstraint("status IN ('active', 'inactive')"),
        nullable=False,
        server_default="active",
    ),
    sa.Column("priority", sa.Integer, nullable=False, server_default="0"),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.PrimaryKeyConstraint("station_id", "model_id"),
)

group_model_assignments = sa.Table(
    "group_model_assignments",
    metadata,
    sa.Column(
        "group_id",
        UUID(as_uuid=True),
        sa.ForeignKey("station_groups.id"),
        nullable=False,
    ),
    sa.Column("model_id", sa.Text, sa.ForeignKey("models.id"), nullable=False),
    sa.Column("time_step", INTERVAL, nullable=False),
    sa.Column(
        "status",
        sa.Text,
        sa.CheckConstraint("status IN ('active', 'inactive')"),
        nullable=False,
        server_default="active",
    ),
    sa.Column("priority", sa.Integer, nullable=False, server_default="0"),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.PrimaryKeyConstraint("group_id", "model_id"),
)

model_states = sa.Table(
    "model_states",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("model_id", sa.Text, sa.ForeignKey("models.id"), nullable=False),
    sa.Column("issue_time", sa.DateTime(timezone=True), nullable=False),
    sa.Column("state_bytes", BYTEA, nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
)

# Indexes on model_states
sa.Index(
    "ix_model_states_station_model_issue_desc",
    model_states.c.station_id,
    model_states.c.model_id,
    model_states.c.issue_time.desc(),
)

# ──────────────────────────────────────────────
# FORECAST DOMAIN
# ──────────────────────────────────────────────

forecasts = sa.Table(
    "forecasts",
    metadata,
    sa.Column("weather_evidence_version", sa.SmallInteger, nullable=True),
    sa.CheckConstraint(
        "weather_evidence_version IS NULL OR weather_evidence_version IN (1,2)",
        name="ck_forecasts_weather_evidence_version",
    ),
    sa.CheckConstraint(
        "data_use = 'standard' OR status NOT IN ('reviewed', 'published')",
        name="ck_forecasts_test_publication",
    ),
    sa.Column("data_use", sa.Text, nullable=False, server_default="standard"),
    sa.Column("input_lineage", sa.Text, nullable=True),
    sa.CheckConstraint(
        "data_use IN ('standard', 'expired_rating_test', 'provisional_rating')",
        name="ck_forecasts_data_use",
    ),
    sa.CheckConstraint(
        "(data_use = 'standard' AND input_lineage IS NULL) OR "
        "(data_use IN ('expired_rating_test', 'provisional_rating') "
        "AND input_lineage IS NOT NULL)",
        name="ck_forecasts_input_lineage",
    ),
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("model_id", sa.Text, sa.ForeignKey("models.id"), nullable=False),
    sa.Column(
        "model_artifact_id",
        UUID(as_uuid=True),
        sa.ForeignKey("model_artifacts.id"),
        nullable=True,
    ),
    sa.Column("combination_strategy", sa.Text, nullable=True),
    sa.Column("source_model_ids", JSONB, nullable=True),
    sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
    # Plan 241 T4 (mirrors Plan 228's 0050 for `hindcast_forecasts`): the
    # ensemble's OWN time step, set at construction. Read authoritatively —
    # never re-inferred from the gap between `valid_time`s, which cannot be
    # done at all for a ONE-STEP forecast and used to fabricate 1 hour.
    # Plan 241 T4 — NULLABLE-FIRST (see alembic 0053). No server default and no
    # backfill: existing rows stay NULL and the reader infers their cadence as it
    # always has, while every new row carries its declared step. Tightening to
    # NOT NULL is a later release, per cicd.md's one-version compatibility rule.
    sa.Column("time_step_seconds", sa.Integer, nullable=True),
    sa.Column("period_definition", JSONB(none_as_null=True), nullable=True),
    sa.CheckConstraint(
        "period_definition IS NULL OR jsonb_typeof(period_definition) = 'object'",
        name="ck_forecasts_period_definition",
    ),
    sa.Column("nwp_cycle_reference_time", sa.DateTime(timezone=True), nullable=True),
    sa.Column(
        "nwp_cycle_source",
        sa.Text,
        sa.CheckConstraint(
            "nwp_cycle_source IN ('primary', 'fallback', 'runoff_only')"
        ),
        nullable=False,
        server_default="primary",
    ),
    sa.Column(
        "representation",
        sa.Text,
        sa.CheckConstraint("representation IN ('members', 'quantiles')"),
        nullable=False,
    ),
    sa.Column(
        "status",
        sa.Text,
        sa.CheckConstraint(
            "status IN ('raw', 'reviewed', 'published', 'superseded')",
            name="ck_forecasts_status",
        ),
        nullable=False,
        server_default="raw",
    ),
    sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    sa.Column("warm_up_source", sa.Text, nullable=True),
    sa.Column("warm_up_state_age_hours", sa.Float, nullable=True),
    sa.Column("observation_staleness_hours", sa.Float, nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.Column(
        "updated_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.Column("parameter", sa.Text, nullable=False),
    sa.Column("units", sa.Text, nullable=False),
    sa.Column(
        "qc_status",
        sa.Text,
        nullable=False,
        server_default="raw",
    ),
    sa.Column("qc_flags", JSONB, nullable=False, server_default="[]"),
    # Plan 253 T1a: nullable, NO server default. NULL means "no assessment
    # recorded" (legacy row, or migration 0054 not yet backfilled — it never
    # is) and must read back as unknown, not as InputQualityLevel.FULL. See
    # migration 0054's docstring for why a default would be the exact
    # failure this column exists to avoid.
    sa.Column("input_quality", sa.Text, nullable=True),
    sa.Column("input_quality_flags", JSONB, nullable=True),
    # Plan 035 Task 2: active rating curve for this station at issued_at. NULL
    # for directly-measured-discharge stations. Value set at storage time (Task 4).
    # Same-station enforced by the composite FK below (MATCH SIMPLE → skipped
    # when NULL).
    sa.Column("rating_curve_id", UUID(as_uuid=True), nullable=True),
    sa.ForeignKeyConstraint(
        ["station_id", "rating_curve_id"],
        ["rating_curves.station_id", "rating_curves.id"],
        name="fk_forecasts_rating_curve_station",
    ),
    # Named table-level, matching migration 0053 AND the 0050/hindcast_forecasts
    # precedent below. An unnamed column-level CheckConstraint would let a
    # create_all schema and a migrated schema disagree on the constraint NAME
    # (there is no naming_convention on this MetaData), which is the drift class
    # revision 0051 exists to repair.
    sa.CheckConstraint(
        "time_step_seconds IS NULL OR time_step_seconds > 0",
        name="ck_forecasts_time_step_seconds_positive",
    ),
    sa.UniqueConstraint(
        "id",
        "station_id",
        "parameter",
        "issued_at",
        name="uq_forecasts_publication_identity",
    ),
)

forecast_input_stations = sa.Table(
    "forecast_input_stations",
    metadata,
    sa.Column(
        "forecast_id",
        UUID(as_uuid=True),
        sa.ForeignKey("forecasts.id"),
        primary_key=True,
    ),
    sa.Column("station_id", UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
    sa.ForeignKeyConstraint(
        ["station_id", "tenant_id"], ["stations.id", "stations.tenant_id"]
    ),
)
sa.Index("ix_forecast_input_stations_station", forecast_input_stations.c.station_id)

forecast_values = sa.Table(
    "forecast_values",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "forecast_id", UUID(as_uuid=True), sa.ForeignKey("forecasts.id"), nullable=False
    ),
    sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("valid_time", sa.DateTime(timezone=True), nullable=False),
    sa.Column("lead_time_hours", sa.Integer, nullable=False),
    sa.Column("member_id", sa.Integer, nullable=True),
    sa.Column("quantile", sa.Float, nullable=True),
    sa.Column("value", sa.Float, nullable=False),
    sa.CheckConstraint(
        "(member_id IS NOT NULL) != (quantile IS NOT NULL)",
        name="ck_forecast_values_representation_xor",
    ),
)

# Plan 404 T1: a member or group-station forecast QC rejected — its own
# append-only record, never `forecasts` (D2). `attempt_id` distinguishes a
# Plan 327 resume or Plan 328 retry of the same cycle; `values` holds the
# RAW ensemble (undatumed), keyed by member id or quantile level, each series
# with its own `[valid_time, value]` timeline — the evidence non-finite
# encoding (`services/forecast_evidence.py`) applies per value.
rejected_forecasts = sa.Table(
    "rejected_forecasts",
    metadata,
    sa.Column("data_use", sa.Text, nullable=False, server_default="standard"),
    sa.Column("input_lineage", sa.Text, nullable=True),
    sa.CheckConstraint(
        "data_use IN ('standard', 'expired_rating_test', 'provisional_rating')",
        name="ck_rejected_forecasts_data_use",
    ),
    sa.CheckConstraint(
        "(data_use = 'standard' AND input_lineage IS NULL) OR (data_use ="
        " 'expired_rating_test' AND input_lineage IS NOT NULL) OR "
        "(data_use = 'provisional_rating' AND input_lineage IS NOT NULL)",
        name="ck_rejected_forecasts_input_lineage",
    ),
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("attempt_id", UUID(as_uuid=True), nullable=False),
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("model_id", sa.Text, sa.ForeignKey("models.id"), nullable=False),
    sa.Column(
        "model_artifact_id",
        UUID(as_uuid=True),
        sa.ForeignKey("model_artifacts.id"),
        nullable=True,
    ),
    sa.Column(
        "group_id",
        UUID(as_uuid=True),
        sa.ForeignKey("station_groups.id"),
        nullable=True,
    ),
    sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("parameter", sa.Text, nullable=False),
    sa.Column("units", sa.Text, nullable=False),
    sa.Column(
        "representation",
        sa.Text,
        sa.CheckConstraint(
            "representation IN ('members', 'quantiles')",
            name="ck_rejected_forecasts_representation",
        ),
        nullable=False,
    ),
    # Every new rejected row has a known cadence (unlike `forecasts`, which
    # allows NULL only for legacy rows — Plan 241 T4).
    sa.Column("time_step_seconds", sa.Integer, nullable=False),
    sa.Column("values", JSONB, nullable=False),
    sa.Column(
        "qc_status",
        sa.Text,
        sa.CheckConstraint(
            "qc_status IN ('qc_failed', 'qc_suspect', 'qc_passed', 'qc_unchecked')",
            name="ck_rejected_forecasts_qc_status",
        ),
        nullable=False,
    ),
    sa.Column("qc_flags", JSONB, nullable=False, server_default="[]"),
    sa.Column(
        "recorded_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.CheckConstraint(
        "time_step_seconds > 0", name="ck_rejected_forecasts_time_step_positive"
    ),
)

sa.Index(
    "ix_rejected_forecasts_station_issued_at",
    rejected_forecasts.c.station_id,
    rejected_forecasts.c.issued_at,
)

forecast_evidence_blobs = sa.Table(
    "forecast_evidence_blobs",
    metadata,
    sa.Column("sha256", sa.Text, primary_key=True),
    sa.Column("payload", BYTEA, nullable=False),
    sa.Column("byte_length", sa.BigInteger, nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.CheckConstraint(
        "length(sha256) = 64", name="ck_forecast_evidence_blob_hash_length"
    ),
    sa.CheckConstraint("byte_length >= 0", name="ck_forecast_evidence_blob_length"),
)

forecast_evidence = sa.Table(
    "forecast_evidence",
    metadata,
    sa.Column(
        "forecast_id",
        UUID(as_uuid=True),
        sa.ForeignKey("forecasts.id"),
        primary_key=True,
    ),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("manifest_json", sa.Text, nullable=False),
    sa.Column(
        "snapshot_sha256",
        sa.Text,
        sa.ForeignKey("forecast_evidence_blobs.sha256"),
        nullable=True,
    ),
    sa.Column(
        "artifact_sha256",
        sa.Text,
        sa.ForeignKey("forecast_evidence_blobs.sha256"),
        nullable=True,
    ),
    sa.Column("thresholds_json", sa.Text, nullable=True),
    sa.Column("reason", sa.Text, nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.CheckConstraint(
        "status IN ('complete', 'evidence_incomplete')",
        name="ck_forecast_evidence_status",
    ),
    sa.CheckConstraint(
        "status <> 'complete' OR (snapshot_sha256 IS NOT NULL "
        "AND thresholds_json IS NOT NULL AND reason IS NULL)",
        name="ck_forecast_evidence_complete",
    ),
    sa.CheckConstraint(
        "status <> 'evidence_incomplete' OR reason IS NOT NULL",
        name="ck_forecast_evidence_incomplete_reason",
    ),
)

forecast_weather_summaries = sa.Table(
    "forecast_weather_summaries",
    metadata,
    sa.Column(
        "forecast_id",
        UUID(as_uuid=True),
        sa.ForeignKey("forecast_evidence.forecast_id"),
        primary_key=True,
    ),
    sa.Column("schema_version", sa.SmallInteger, primary_key=True),
    sa.Column("weather_evidence_version", sa.SmallInteger, nullable=False),
    sa.Column("manifest_sha256", sa.Text, nullable=False),
    sa.Column("snapshot_sha256", sa.Text, nullable=False),
    sa.Column("summary_json", sa.Text, nullable=False),
    sa.Column("summary_sha256", sa.Text, nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.CheckConstraint("schema_version > 0", name="ck_weather_summary_schema"),
    sa.CheckConstraint(
        "weather_evidence_version IN (1, 2)", name="ck_weather_summary_evidence_version"
    ),
    sa.CheckConstraint(
        "manifest_sha256 ~ '^[0-9a-f]{64}$' "
        "AND snapshot_sha256 ~ '^[0-9a-f]{64}$' "
        "AND summary_sha256 ~ '^[0-9a-f]{64}$'",
        name="ck_weather_summary_hashes",
    ),
)

forecast_preservation_attestations = sa.Table(
    "forecast_preservation_attestations",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "forecast_id",
        UUID(as_uuid=True),
        sa.ForeignKey("forecast_evidence.forecast_id"),
        nullable=False,
    ),
    sa.Column("backup_id", UUID(as_uuid=True), nullable=False),
    sa.Column("capture_manifest_sha256", sa.Text, nullable=False),
    sa.Column("snapshot_sha256", sa.Text, nullable=False),
    sa.Column("forecast_values_sha256", sa.Text, nullable=False),
    sa.Column("artifact_sha256", sa.Text, nullable=True),
    sa.Column("runtime_image_digest", sa.Text, nullable=False),
    sa.Column("backup_manifest_sha256", sa.Text, nullable=False),
    sa.Column("database_dump_sha256", sa.Text, nullable=False),
    sa.Column("image_archive_sha256", sa.Text, nullable=False),
    sa.Column("restored_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.UniqueConstraint(
        "forecast_id", "backup_id", name="uq_forecast_preservation_forecast_backup"
    ),
    sa.UniqueConstraint(
        "id",
        "forecast_id",
        "backup_id",
        name="uq_forecast_preservation_proof_identity",
    ),
    sa.CheckConstraint(
        "runtime_image_digest ~ '^sha256:[0-9a-f]{64}$'",
        name="ck_forecast_preservation_image_digest",
    ),
)

protected_backup_health = sa.Table(
    "protected_backup_health",
    metadata,
    sa.Column("id", sa.SmallInteger, primary_key=True),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("backup_id", UUID(as_uuid=True), nullable=True),
    sa.Column("restored_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("target_separate", sa.Boolean, nullable=False),
    sa.Column("retention_ready", sa.Boolean, nullable=False),
    sa.Column("manifest_sha256", sa.Text, nullable=True),
    sa.Column(
        "model_config_archives", JSONB, nullable=False, server_default="'[]'::jsonb"
    ),
    sa.Column("pending_count", sa.Integer, nullable=False, server_default="0"),
    sa.Column("overdue_count", sa.Integer, nullable=False, server_default="0"),
    sa.Column("oldest_pending_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("failed_forecasts", JSONB, nullable=False, server_default="'[]'::jsonb"),
    sa.CheckConstraint("id = 1", name="ck_protected_backup_health_singleton"),
    sa.CheckConstraint(
        "pending_count >= 0", name="ck_protected_backup_health_pending_count"
    ),
    sa.CheckConstraint(
        "overdue_count >= 0 AND overdue_count <= pending_count",
        name="ck_protected_backup_health_overdue_count",
    ),
    sa.CheckConstraint(
        "status IN ('verified', 'missing', 'stale', 'invalid')",
        name="ck_protected_backup_health_status",
    ),
    sa.CheckConstraint(
        "status <> 'verified' OR (backup_id IS NOT NULL "
        "AND restored_at IS NOT NULL AND manifest_sha256 IS NOT NULL "
        "AND target_separate AND retention_ready)",
        name="ck_protected_backup_health_verified",
    ),
)

protected_backup_forecast_proofs = sa.Table(
    "protected_backup_forecast_proofs",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("forecast_id", UUID(as_uuid=True), nullable=False),
    sa.Column("attestation_id", UUID(as_uuid=True), nullable=False),
    sa.Column("backup_id", UUID(as_uuid=True), nullable=False),
    sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("publication_decision_id", UUID(as_uuid=True), nullable=True),
    sa.ForeignKeyConstraint(
        ["publication_decision_id"],
        ["forecast_publication_decisions.id"],
        name="fk_protected_proof_publication_decision",
    ),
    sa.UniqueConstraint(
        "publication_decision_id",
        "attestation_id",
        name="uq_protected_proof_decision_attestation",
    ),
    sa.ForeignKeyConstraint(
        ["attestation_id", "forecast_id", "backup_id"],
        [
            "forecast_preservation_attestations.id",
            "forecast_preservation_attestations.forecast_id",
            "forecast_preservation_attestations.backup_id",
        ],
        name="fk_protected_backup_proof_exact_attestation",
    ),
)
sa.Index(
    "ix_protected_backup_forecast_proofs_forecast",
    protected_backup_forecast_proofs.c.forecast_id,
    protected_backup_forecast_proofs.c.verified_at,
)

forecast_publication_selections = sa.Table(
    "forecast_publication_selections",
    metadata,
    sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.Column("parameter", sa.Text, nullable=False),
    sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("selected_forecast_id", UUID(as_uuid=True), nullable=True),
    sa.Column("version", sa.Integer, nullable=False, server_default="0"),
    sa.Column("linked_warning_publication_id", UUID(as_uuid=True), nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.Column(
        "updated_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.PrimaryKeyConstraint("tenant_id", "station_id", "parameter", "issued_at"),
    sa.ForeignKeyConstraint(
        ["station_id", "tenant_id"],
        ["stations.id", "stations.tenant_id"],
        name="fk_forecast_publication_selection_station_tenant",
    ),
    sa.ForeignKeyConstraint(
        ["selected_forecast_id", "station_id", "parameter", "issued_at"],
        [
            "forecasts.id",
            "forecasts.station_id",
            "forecasts.parameter",
            "forecasts.issued_at",
        ],
        name="fk_forecast_publication_selection_exact_forecast",
    ),
    sa.CheckConstraint(
        "version >= 0", name="ck_forecast_publication_selection_version"
    ),
    sa.CheckConstraint(
        "linked_warning_publication_id IS NULL OR selected_forecast_id IS NOT NULL",
        name="ck_forecast_publication_selection_warning_link",
    ),
)

forecast_publication_decisions = sa.Table(
    "forecast_publication_decisions",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.Column("parameter", sa.Text, nullable=False),
    sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("forecast_id", UUID(as_uuid=True), nullable=False),
    sa.Column("actor_user_id", UUID(as_uuid=True), nullable=False),
    sa.Column("action", sa.Text, nullable=False),
    sa.Column("selection_version", sa.Integer, nullable=False),
    sa.Column("forecast_version", sa.Integer, nullable=False),
    sa.Column("preservation_at_publish", sa.Text, nullable=True),
    sa.Column("replaced_forecast_id", UUID(as_uuid=True), nullable=True),
    sa.Column(
        "replaced_decision_id",
        UUID(as_uuid=True),
        sa.ForeignKey("forecast_publication_decisions.id"),
        nullable=True,
    ),
    sa.Column("reason_code", sa.Text, nullable=True),
    sa.Column("reason_text", sa.Text, nullable=True),
    sa.Column("idempotency_key", sa.Text, nullable=False),
    sa.Column("request_sha256", sa.Text, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(
        ["tenant_id", "station_id", "parameter", "issued_at"],
        [
            "forecast_publication_selections.tenant_id",
            "forecast_publication_selections.station_id",
            "forecast_publication_selections.parameter",
            "forecast_publication_selections.issued_at",
        ],
        name="fk_forecast_publication_decision_selection",
    ),
    sa.ForeignKeyConstraint(
        ["forecast_id", "station_id", "parameter", "issued_at"],
        [
            "forecasts.id",
            "forecasts.station_id",
            "forecasts.parameter",
            "forecasts.issued_at",
        ],
        name="fk_forecast_publication_decision_exact_forecast",
    ),
    sa.ForeignKeyConstraint(
        ["actor_user_id", "tenant_id"],
        ["users.id", "users.tenant_id"],
        name="fk_forecast_publication_decision_actor_tenant",
    ),
    sa.UniqueConstraint(
        "actor_user_id",
        "tenant_id",
        "action",
        "idempotency_key",
        name="uq_forecast_publication_decision_idempotency",
    ),
    sa.CheckConstraint(
        "action IN ('publish', 'withdraw')",
        name="ck_forecast_publication_decision_action",
    ),
    sa.CheckConstraint(
        "selection_version > 0 AND forecast_version > 0",
        name="ck_forecast_publication_decision_versions",
    ),
    sa.CheckConstraint(
        "length(idempotency_key) BETWEEN 1 AND 128 AND length(request_sha256) = 64",
        name="ck_forecast_publication_decision_request",
    ),
    sa.CheckConstraint(
        "(action = 'publish' AND preservation_at_publish IS NOT NULL "
        "AND preservation_at_publish "
        "IN ('verified', 'backup_pending') "
        "AND reason_code IS NULL AND reason_text IS NULL) OR "
        "(action = 'withdraw' AND preservation_at_publish IS NULL "
        "AND reason_code IS NOT NULL AND reason_text IS NOT NULL "
        "AND reason_code IN ('incorrect_forecast', 'data_error', 'other') "
        "AND length(trim(reason_text)) > 0)",
        name="ck_forecast_publication_decision_shape",
    ),
)
sa.Index(
    "ix_forecast_publication_decisions_forecast",
    forecast_publication_decisions.c.forecast_id,
    forecast_publication_decisions.c.created_at,
)
sa.Index(
    "uq_forecast_publication_decisions_withdrawn_forecast",
    forecast_publication_decisions.c.forecast_id,
    unique=True,
    postgresql_where=forecast_publication_decisions.c.action == "withdraw",
)

forecast_publication_sequence = sa.Table(
    "forecast_publication_sequence",
    metadata,
    sa.Column("id", sa.SmallInteger, primary_key=True),
    sa.Column("next_value", sa.BigInteger, nullable=False),
    sa.CheckConstraint("id = 1", name="ck_forecast_publication_sequence_singleton"),
    sa.CheckConstraint(
        "next_value > 0", name="ck_forecast_publication_sequence_positive"
    ),
)

forecast_publication_events = sa.Table(
    "forecast_publication_events",
    metadata,
    sa.Column("sequence", sa.BigInteger, primary_key=True),
    sa.Column(
        "decision_id",
        UUID(as_uuid=True),
        sa.ForeignKey("forecast_publication_decisions.id"),
        nullable=False,
        unique=True,
    ),
    sa.Column("event_type", sa.Text, nullable=False),
    sa.Column("forecast_id", UUID(as_uuid=True), nullable=False),
    sa.Column("replaced_forecast_id", UUID(as_uuid=True), nullable=True),
    sa.Column("actor_user_id", UUID(as_uuid=True), nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.CheckConstraint(
        "event_type IN ('published', 'replaced', 'withdrawn')",
        name="ck_forecast_publication_event_type",
    ),
)

# Index on forecast_values
sa.Index(
    "ix_forecast_values_forecast_valid_time",
    forecast_values.c.forecast_id,
    forecast_values.c.valid_time,
)

# Indexes on forecasts
sa.Index(
    "ix_forecasts_station_issued_desc",
    forecasts.c.station_id,
    forecasts.c.issued_at.desc(),
)
sa.Index(
    "ix_forecasts_issued_station",
    forecasts.c.issued_at.desc(),
    forecasts.c.station_id,
)
sa.Index(
    "uq_forecasts_station_model_issued_param",
    forecasts.c.station_id,
    forecasts.c.model_id,
    forecasts.c.issued_at,
    forecasts.c.parameter,
    forecasts.c.data_use,
    unique=True,
    postgresql_where=forecasts.c.status != "superseded",
)
# Plan 035 Task 2 — join forecasts back to their rating curve.
sa.Index(
    "ix_forecasts_rating_curve",
    forecasts.c.rating_curve_id,
)

hindcast_forecasts = sa.Table(
    "hindcast_forecasts",
    metadata,
    sa.Column("period_definition", JSONB(none_as_null=True), nullable=True),
    sa.Column("source_periods", JSONB(none_as_null=True), nullable=True),
    sa.Column("input_availability_policy", sa.Text, nullable=True),
    sa.Column("input_purpose", sa.Text, nullable=False, server_default="ordinary"),
    sa.Column("provisional_evidence", sa.Text, nullable=True),
    sa.CheckConstraint(
        "(input_purpose = 'ordinary' AND provisional_evidence IS NULL) OR "
        "(input_purpose = 'provisional_rating' AND provisional_evidence IS NOT NULL)",
        name="ck_hindcast_provisional_evidence",
    ),
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("model_id", sa.Text, sa.ForeignKey("models.id"), nullable=False),
    sa.Column(
        "model_artifact_id",
        UUID(as_uuid=True),
        sa.ForeignKey("model_artifacts.id"),
        nullable=False,
    ),
    sa.Column("hindcast_step", sa.DateTime(timezone=True), nullable=False),
    sa.Column(
        "forcing_type",
        sa.Text,
        sa.CheckConstraint("forcing_type IN ('nwp_archive', 'reanalysis')"),
        nullable=False,
    ),
    sa.Column(
        "representation",
        sa.Text,
        sa.CheckConstraint("representation IN ('members', 'quantiles')"),
        nullable=False,
    ),
    sa.Column("hindcast_run_id", UUID(as_uuid=True), nullable=False),
    sa.Column("parameter", sa.Text, nullable=False),
    sa.Column("units", sa.Text, nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.Column(
        "qc_status",
        sa.Text,
        nullable=False,
        server_default="raw",
    ),
    sa.Column("qc_flags", JSONB, nullable=False, server_default="[]"),
    # Plan 228 review fixer round: the ensemble's own authoritative time_step
    # (0050), replacing gap-inference-from-valid_time on read — inference
    # defaulted to a hardcoded 1 hour for any horizon-1 hindcast, silently
    # wrong for a horizon-1 DAILY model.
    sa.Column(
        "time_step_seconds",
        sa.Integer,
        nullable=False,
        server_default="86400",
    ),
    sa.CheckConstraint(
        "time_step_seconds > 0",
        name="ck_hindcast_forecasts_time_step_seconds_positive",
    ),
)

# Indexes on hindcast_forecasts
sa.Index(
    "uq_hindcast_forecasts_station_model_step_param_run",
    hindcast_forecasts.c.station_id,
    hindcast_forecasts.c.model_id,
    hindcast_forecasts.c.hindcast_step,
    hindcast_forecasts.c.parameter,
    hindcast_forecasts.c.hindcast_run_id,
    hindcast_forecasts.c.forcing_type,
    unique=True,
)

hindcast_values = sa.Table(
    "hindcast_values",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "hindcast_forecast_id",
        UUID(as_uuid=True),
        sa.ForeignKey("hindcast_forecasts.id"),
        nullable=False,
    ),
    sa.Column("hindcast_step", sa.DateTime(timezone=True), nullable=False),
    sa.Column("valid_time", sa.DateTime(timezone=True), nullable=False),
    sa.Column("lead_time_hours", sa.Integer, nullable=False),
    sa.Column("member_id", sa.Integer, nullable=True),
    sa.Column("quantile", sa.Float, nullable=True),
    sa.Column("value", sa.Float, nullable=False),
    sa.CheckConstraint(
        "(member_id IS NOT NULL) != (quantile IS NOT NULL)",
        name="ck_hindcast_values_representation_xor",
    ),
)

sa.Index(
    "ix_hindcast_values_forecast_id",
    hindcast_values.c.hindcast_forecast_id,
)

forecast_qc_overrides = sa.Table(
    "forecast_qc_overrides",
    metadata,
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("rule_id", sa.Text, nullable=False),
    sa.Column("parameter", sa.Text, nullable=False),
    sa.Column("time_step_seconds", sa.Integer, nullable=False),
    sa.Column("thresholds", JSONB, nullable=False),
    sa.UniqueConstraint(
        "station_id",
        "rule_id",
        "parameter",
        "time_step_seconds",
        name="uq_forecast_qc_overrides_natural_key",
    ),
)

# ──────────────────────────────────────────────
# BASELINE DOMAIN
# ──────────────────────────────────────────────

clim_baselines = sa.Table(
    "clim_baselines",
    metadata,
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("parameter", sa.Text, nullable=False),
    sa.Column("day_of_year", sa.Integer, nullable=False),
    sa.Column("rolling_mean", sa.Float, nullable=False),
    sa.Column("rolling_std", sa.Float, nullable=False),
    sa.Column("sample_count", sa.Integer, nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.PrimaryKeyConstraint("station_id", "parameter", "day_of_year"),
    sa.CheckConstraint(
        "day_of_year >= 1 AND day_of_year <= 366",
        name="ck_clim_baselines_day_of_year",
    ),
)

# ──────────────────────────────────────────────
# SKILL DOMAIN
# ──────────────────────────────────────────────

flow_regime_configs = sa.Table(
    "flow_regime_configs",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("parameter", sa.Text, nullable=False, server_default="discharge"),
    sa.Column("p50", sa.Float, nullable=False),
    sa.Column("p90", sa.Float, nullable=False),
    sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("observation_count", sa.Integer, nullable=False),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
)

# Plan 235 D1/D2b/D3/D2c — the append-only PUBLICATION LEDGER for a logical
# skill recompute ("generation"). A row here is the ONLY thing that makes a
# generation's `skill_scores`/`skill_diagrams` rows visible to readers
# (`store.skill_store`'s `_latest_generation_predicate`) — inserting score/
# diagram rows tagged with a `generation_id` does NOT make them current on
# its own. This is what lets publication be:
#   * atomic — the publish is exactly ONE `INSERT`, so there is no partial
#     state to observe (D3): either the row exists (published, and only
#     after every expected score/diagram write for this generation already
#     succeeded) or it does not (nothing changes for readers).
#   * INSERT-only (D2c) — `sapphire_worker` never needs an `UPDATE` grant.
#     "Marking stale" is the SAME mechanism: publish a generation with
#     `score_count = diagram_count = 0` for a scope, which supersedes any
#     older generation there without ever touching an existing row.
#   * non-rejecting (D2d) — two overlapping publications for the same scope
#     both insert successfully; `published_at` (tie-broken by
#     `computation_version` then `id`) decides which one readers return.
# Scope columns mirror what a single `compute_skills_task`/
# `compute_combined_skills_task` call computes: one (station, model,
# parameter, skill_source, forcing_type) domain, at one algorithm version —
# see D2b#2 ("replacement scope is the recompute's own domain"). This is
# deliberately narrower than the score/diagram natural key: `time_step`/
# `phase`/`lead_time`/`season`/`flow_regime`/`metric`/`model_artifact_id`
# distinguish ROWS WITHIN one generation, not separate generations.
skill_generations = sa.Table(
    "skill_generations",
    metadata,
    sa.Column("evaluation_contexts", JSONB(none_as_null=True), nullable=True),
    sa.Column("threshold_evaluation_manifest", JSONB(none_as_null=True), nullable=True),
    sa.Column("provisional_evaluation_manifest", sa.Text, nullable=True),
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("model_id", sa.Text, sa.ForeignKey("models.id"), nullable=False),
    # Fixer round (blocker): mirrors `skill_scores.model_artifact_id` — NULL
    # for POOLED/BMA combinations, a real artifact id otherwise. Without
    # this in the ledger's own scope, a generation minted for a candidate
    # artifact under evaluation could rank against (and supersede) the
    # STILL-ACTIVE artifact's generation for the same (station, model,
    # parameter, skill_source, forcing_type) — `model_id` alone does not
    # distinguish artifacts of the same model. Not a foreign key, for the
    # same reason `model_id`/`station_id` scope columns above are not
    # meant to enforce artifact lifecycle — that lives on `model_artifacts`.
    sa.Column("model_artifact_id", UUID(as_uuid=True), nullable=True),
    sa.Column("parameter", sa.Text, nullable=False),
    sa.Column("skill_source", sa.Text, nullable=False),
    sa.Column("forcing_type", sa.Text, nullable=True),
    # Algorithm/schema version (D2b#1: "read the highest eligible algorithm
    # version, then its newest generation" — precedence is version FIRST).
    sa.Column("computation_version", sa.Integer, nullable=False),
    # Publication instant, clock-injected by the caller (never
    # `datetime.now()` — AGENTS.md testability rule). Second-level tiebreak
    # for "newest" within one `computation_version`; `id` is the final
    # tiebreak on an exact tie (`_latest_generation_predicate`).
    sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
    # Diagnostic only — never used to decide visibility (an empty
    # tombstone, D2c, legitimately has both at 0).
    sa.Column("score_count", sa.Integer, nullable=False),
    sa.Column("diagram_count", sa.Integer, nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
)
sa.Index(
    "ix_skill_generations_scope",
    skill_generations.c.station_id,
    skill_generations.c.model_id,
    sa.text("COALESCE(model_artifact_id::text, '')"),
    skill_generations.c.parameter,
    skill_generations.c.skill_source,
    sa.text("COALESCE(forcing_type, '')"),
    skill_generations.c.computation_version,
    skill_generations.c.published_at,
)

skill_scores = sa.Table(
    "skill_scores",
    metadata,
    sa.Column("period_definition", JSONB(none_as_null=True), nullable=True),
    sa.Column("reference_period_definition", JSONB(none_as_null=True), nullable=True),
    sa.Column("reference_displacement_seconds", sa.Integer, nullable=True),
    sa.Column("input_availability_policy", sa.Text, nullable=True),
    sa.Column("source_periods", JSONB(none_as_null=True), nullable=True),
    sa.Column("source_periods_sha256", sa.Text, nullable=True),
    sa.Column("evaluation_descriptor", JSONB(none_as_null=True), nullable=True),
    sa.Column("evaluation_key", sa.Text, nullable=True),
    sa.CheckConstraint(
        "(evaluation_key IS NULL AND evaluation_descriptor IS NULL) OR "
        "(evaluation_key IS NOT NULL AND evaluation_key ~ '^[0-9a-f]{64}$' "
        "AND evaluation_descriptor IS NOT NULL "
        "AND period_definition IS NOT NULL AND generation_id IS NOT NULL)",
        name="ck_skill_scores_evaluation_pair",
    ),
    sa.CheckConstraint(
        "threshold_context IS NULL OR jsonb_typeof(threshold_context) = 'object'",
        name="ck_skill_scores_threshold_context",
    ),
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("model_id", sa.Text, sa.ForeignKey("models.id"), nullable=False),
    sa.Column(
        "model_artifact_id",
        UUID(as_uuid=True),
        sa.ForeignKey("model_artifacts.id"),
        nullable=True,
    ),
    sa.Column("parameter", sa.Text, nullable=False),
    sa.Column("skill_source", sa.Text, nullable=False),
    sa.Column("forcing_type", sa.Text, nullable=True),
    sa.Column("computation_version", sa.Integer, nullable=False),
    sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("lead_time_hours", sa.Integer, nullable=False),
    sa.Column("season", sa.Text, nullable=True),
    sa.Column("flow_regime", sa.Text, nullable=True),
    sa.Column(
        "flow_regime_config_id",
        UUID(as_uuid=True),
        sa.ForeignKey("flow_regime_configs.id"),
        nullable=True,
    ),
    sa.Column("metric", sa.Text, nullable=False),
    sa.Column("score", sa.Float, nullable=False),
    sa.Column("sample_size", sa.Integer, nullable=False),
    sa.Column(
        "freshness",
        sa.Text,
        sa.CheckConstraint("freshness IN ('current', 'stale')"),
        nullable=False,
        server_default="current",
    ),
    sa.Column("eval_period_start", sa.DateTime(timezone=True), nullable=False),
    sa.Column("eval_period_end", sa.DateTime(timezone=True), nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    # Plan 228 per-run scope (blocker, migration 0052): part of the natural
    # key so two (time_step, phase) cohorts producing a score at the same
    # (station, model, lead, ...) never collide under `ON CONFLICT DO
    # NOTHING` — see `uq_skill_scores_natural_key` below.
    sa.Column(
        "time_step_seconds",
        sa.Integer,
        nullable=False,
        server_default="86400",
    ),
    sa.Column("phase_offset_seconds", sa.Integer, nullable=True),
    # Plan 235 D1/T1: NULLABLE under the one-release rollback rule
    # (`docs/standards/cicd.md`) — a rolled-back pre-235 image writes NULL,
    # never a real generation. NULL means "pre-generation baseline row";
    # see `uq_skill_scores_natural_key`/`uq_skill_scores_natural_key_generation`
    # below for how the two partial indexes keep that from bypassing
    # uniqueness, and `store.skill_store.latest_generation_predicate` for
    # how readers give NULL rows deterministic (lowest-precedence)
    # semantics. Deliberately NOT a foreign key: a score/diagram row is
    # written WHILE its generation is being computed, before the
    # `skill_generations` publication row exists — D3's whole point is
    # that the publish (INSERT into `skill_generations`) happens LAST,
    # only once every expected write for this `generation_id` has already
    # succeeded. An FK here would make that ordering impossible to write
    # (or force publishing the ledger row first, defeating the
    # completeness gate). An orphaned `generation_id` that never gets a
    # ledger row is the INTENDED shape of an unpublished/partial
    # generation (D3), not a data-integrity violation.
    sa.Column("generation_id", UUID(as_uuid=True), nullable=True),
    sa.Column("threshold_context", JSONB(none_as_null=True), nullable=True),
)

skill_diagrams = sa.Table(
    "skill_diagrams",
    metadata,
    sa.Column("period_definition", JSONB(none_as_null=True), nullable=True),
    sa.Column("reference_period_definition", JSONB(none_as_null=True), nullable=True),
    sa.Column("reference_displacement_seconds", sa.Integer, nullable=True),
    sa.Column("input_availability_policy", sa.Text, nullable=True),
    sa.Column("source_periods", JSONB(none_as_null=True), nullable=True),
    sa.Column("source_periods_sha256", sa.Text, nullable=True),
    sa.Column("evaluation_descriptor", JSONB(none_as_null=True), nullable=True),
    sa.Column("evaluation_key", sa.Text, nullable=True),
    sa.CheckConstraint(
        "(evaluation_key IS NULL AND evaluation_descriptor IS NULL) OR "
        "(evaluation_key IS NOT NULL AND evaluation_key ~ '^[0-9a-f]{64}$' "
        "AND evaluation_descriptor IS NOT NULL "
        "AND period_definition IS NOT NULL AND generation_id IS NOT NULL)",
        name="ck_skill_diagrams_evaluation_pair",
    ),
    sa.CheckConstraint(
        "threshold_context IS NULL OR jsonb_typeof(threshold_context) = 'object'",
        name="ck_skill_diagrams_threshold_context",
    ),
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("model_id", sa.Text, sa.ForeignKey("models.id"), nullable=False),
    sa.Column(
        "model_artifact_id",
        UUID(as_uuid=True),
        sa.ForeignKey("model_artifacts.id"),
        nullable=True,
    ),
    sa.Column("parameter", sa.Text, nullable=False),
    sa.Column("skill_source", sa.Text, nullable=False),
    sa.Column("computation_version", sa.Integer, nullable=False),
    sa.Column("lead_time_hours", sa.Integer, nullable=False),
    sa.Column("season", sa.Text, nullable=True),
    sa.Column("flow_regime", sa.Text, nullable=True),
    sa.Column(
        "flow_regime_config_id",
        UUID(as_uuid=True),
        sa.ForeignKey("flow_regime_configs.id"),
        nullable=True,
    ),
    sa.Column(
        "diagram_type",
        sa.Text,
        sa.CheckConstraint("diagram_type IN ('reliability', 'roc', 'rank_histogram')"),
        nullable=False,
    ),
    sa.Column("threshold_level", sa.Text, nullable=True),
    sa.Column("data", JSONB, nullable=False),
    sa.Column("eval_period_start", sa.DateTime(timezone=True), nullable=False),
    sa.Column("eval_period_end", sa.DateTime(timezone=True), nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    # Plan 228 per-run scope (blocker, migration 0052): see
    # `skill_scores.time_step_seconds`/`.phase_offset_seconds` above.
    sa.Column(
        "time_step_seconds",
        sa.Integer,
        nullable=False,
        server_default="86400",
    ),
    sa.Column("phase_offset_seconds", sa.Integer, nullable=True),
    # Plan 235 D1/D3: see `skill_scores.generation_id` above — the SAME
    # generation atomically covers both a recompute's scores AND its
    # diagrams (D3: "supersession ... covers diagrams"). Also deliberately
    # not a foreign key, for the same write-ordering reason.
    sa.Column("generation_id", UUID(as_uuid=True), nullable=True),
    sa.Column("threshold_context", JSONB(none_as_null=True), nullable=True),
)

# Indexes on skill_scores
#
# Plan 228 per-run scope (2026-09-03): the tightened natural key below
# (`model_id` + NULL-safe `model_artifact_id` + `time_step_seconds`/
# `phase_offset_seconds`) applies only to `computation_version >= 2` —
# `uq_skill_scores_natural_key_legacy` below covers `< 2` in 0051's original
# (raw, non-COALESCE'd) shape. See migration 0052's docstring for the full
# rationale: a plain (non-partial) unique index over the tightened key would
# fail to deploy against the live mac-mini's known-invalid legacy rows,
# which legitimately contain repeated NULL-artifact duplicates under 0051's
# looser guarantee. An intermediate version of this index also added
# `eval_period_end` as a manufactured per-run identity so a later
# recomputation of the same stratum would not collide with an earlier one —
# **that approach is RETRACTED** (independent design check, 2026-09-03): a
# safe recompute identity is a bigger, interconnected design (stable
# identity + "every consumer reads the newest generation" + atomic
# mark-and-replace covering diagrams) that belongs to Plan 235, not to this
# migration. Two same-stratum, same-version recomputations still collide
# under `ON CONFLICT DO NOTHING` today — accepted here, closed by 235.
sa.Index(
    "uq_skill_scores_natural_key",
    skill_scores.c.station_id,
    # Plan 228 fixer round (blocker): `model_id` is required alongside
    # `model_artifact_id` because pooled/BMA combined scores always carry
    # `model_artifact_id=NULL` (`services/skill/combined_skill.py`) — for
    # those rows `model_id` (POOLED_MODEL_ID / BMA_MODEL_ID) is the ONLY
    # column that distinguishes one combination strategy from another.
    skill_scores.c.model_id,
    # `model_artifact_id` is nullable for the same reason and needs the
    # same NULL-safe treatment as season/regime below — PostgreSQL treats
    # every NULL as distinct, so two NULL-artifact pooled/BMA computations
    # for the same stratum would otherwise insert duplicate rows forever
    # instead of colliding under `ON CONFLICT DO NOTHING`.
    sa.text("COALESCE(model_artifact_id::text, '')"),
    skill_scores.c.parameter,
    skill_scores.c.skill_source,
    sa.text("COALESCE(forcing_type, '')"),
    skill_scores.c.computation_version,
    skill_scores.c.lead_time_hours,
    sa.text("COALESCE(season, '')"),
    sa.text("COALESCE(flow_regime, '')"),
    skill_scores.c.metric,
    # Plan 228 per-run scope (blocker, migration 0052): without these, two
    # (time_step, phase) cohorts sharing every other column above collide
    # under `ON CONFLICT DO NOTHING` and one is silently dropped.
    # `phase_offset_seconds` is nullable (an ensemble with no valid_time),
    # so it needs the same NULL-safe COALESCE treatment as season/regime
    # above — NULL never equals NULL in a unique index.
    skill_scores.c.time_step_seconds,
    sa.text("COALESCE(phase_offset_seconds, -1)"),
    sa.text("COALESCE(period_definition::text, '')"),
    sa.text("COALESCE(reference_period_definition::text, '')"),
    sa.text("COALESCE(reference_displacement_seconds, 0)"),
    sa.text("COALESCE(input_availability_policy, '')"),
    sa.text("COALESCE(source_periods_sha256, '')"),
    sa.text("COALESCE(evaluation_key, '')"),
    unique=True,
    # Plan 235 T1 (blocker avoided): `generation_id IS NULL` added to this
    # predicate. Without it, a raw nullable `generation_id` NOT in the key
    # columns would still let this index enforce ITS collision behavior
    # across generations — silently colliding a genuinely new generation's
    # row with an older generation's row at the same stratum, exactly the
    # bug D1 exists to fix. Restricting this (unchanged-columns) index to
    # `generation_id IS NULL` confines it to pre-235/rolled-back-image
    # writes, which keep EXACTLY 0052's original collision behavior — no
    # better, no worse. `uq_skill_scores_natural_key_generation` below
    # covers `generation_id IS NOT NULL` with generation as part of the key.
    postgresql_where=sa.text("computation_version >= 2 AND generation_id IS NULL"),
)
sa.Index(
    "uq_skill_scores_natural_key_generation",
    skill_scores.c.station_id,
    skill_scores.c.model_id,
    sa.text("COALESCE(model_artifact_id::text, '')"),
    skill_scores.c.parameter,
    skill_scores.c.skill_source,
    sa.text("COALESCE(forcing_type, '')"),
    skill_scores.c.computation_version,
    skill_scores.c.lead_time_hours,
    sa.text("COALESCE(season, '')"),
    sa.text("COALESCE(flow_regime, '')"),
    skill_scores.c.metric,
    skill_scores.c.time_step_seconds,
    sa.text("COALESCE(phase_offset_seconds, -1)"),
    # Plan 235 D1: the generation identity itself is part of the key. A
    # recompute of an IDENTICAL stratum under a NEW generation is therefore
    # a DIFFERENT row rather than a collision — the corrected result
    # survives instead of being dropped by `ON CONFLICT DO NOTHING`. Not
    # COALESCE'd: this partial index's predicate guarantees it is never
    # NULL here (see `uq_skill_scores_natural_key` above for the NULL
    # case).
    skill_scores.c.generation_id,
    sa.text("COALESCE(period_definition::text, '')"),
    sa.text("COALESCE(reference_period_definition::text, '')"),
    sa.text("COALESCE(reference_displacement_seconds, 0)"),
    sa.text("COALESCE(input_availability_policy, '')"),
    sa.text("COALESCE(source_periods_sha256, '')"),
    sa.text("COALESCE(evaluation_key, '')"),
    unique=True,
    postgresql_where=sa.text("computation_version >= 2 AND generation_id IS NOT NULL"),
)
sa.Index(
    "uq_skill_scores_natural_key_legacy",
    skill_scores.c.station_id,
    skill_scores.c.model_artifact_id,
    skill_scores.c.parameter,
    skill_scores.c.skill_source,
    sa.text("COALESCE(forcing_type, '')"),
    skill_scores.c.computation_version,
    skill_scores.c.lead_time_hours,
    sa.text("COALESCE(season, '')"),
    sa.text("COALESCE(flow_regime, '')"),
    skill_scores.c.metric,
    sa.text("COALESCE(period_definition::text, '')"),
    sa.text("COALESCE(reference_period_definition::text, '')"),
    sa.text("COALESCE(reference_displacement_seconds, 0)"),
    sa.text("COALESCE(input_availability_policy, '')"),
    sa.text("COALESCE(source_periods_sha256, '')"),
    sa.text("COALESCE(evaluation_key, '')"),
    unique=True,
    postgresql_where=sa.text("computation_version < 2"),
)
sa.Index(
    "ix_skill_scores_station_model_version",
    skill_scores.c.station_id,
    skill_scores.c.model_id,
    skill_scores.c.computation_version,
    skill_scores.c.metric,
    skill_scores.c.lead_time_hours,
)
sa.Index(
    "ix_skill_scores_station_freshness",
    skill_scores.c.station_id,
    skill_scores.c.freshness,
    skill_scores.c.eval_period_start,
    skill_scores.c.eval_period_end,
    postgresql_where=skill_scores.c.freshness == "current",
)
# See `uq_skill_scores_natural_key`/`uq_skill_scores_natural_key_legacy`
# above — same partial-index split, same rationale.
sa.Index(
    "uq_skill_diagrams_natural_key",
    skill_diagrams.c.station_id,
    # Plan 228 fixer round (blocker): see `uq_skill_scores_natural_key`
    # above — `model_id` + a NULL-safe `model_artifact_id` are both
    # required to keep repeated pooled/BMA diagram replays idempotent.
    skill_diagrams.c.model_id,
    sa.text("COALESCE(model_artifact_id::text, '')"),
    skill_diagrams.c.parameter,
    skill_diagrams.c.skill_source,
    skill_diagrams.c.computation_version,
    skill_diagrams.c.lead_time_hours,
    sa.text("COALESCE(season, '')"),
    sa.text("COALESCE(flow_regime, '')"),
    skill_diagrams.c.diagram_type,
    sa.text("COALESCE(threshold_level, '')"),
    # Plan 228 per-run scope (blocker, migration 0052): see
    # `uq_skill_scores_natural_key` above.
    skill_diagrams.c.time_step_seconds,
    sa.text("COALESCE(phase_offset_seconds, -1)"),
    sa.text("COALESCE(period_definition::text, '')"),
    sa.text("COALESCE(reference_period_definition::text, '')"),
    sa.text("COALESCE(reference_displacement_seconds, 0)"),
    sa.text("COALESCE(input_availability_policy, '')"),
    sa.text("COALESCE(source_periods_sha256, '')"),
    sa.text("COALESCE(evaluation_key, '')"),
    unique=True,
    # Plan 235 T1: see `uq_skill_scores_natural_key` above — same
    # NULL/generation partial-index split, same rationale.
    postgresql_where=sa.text("computation_version >= 2 AND generation_id IS NULL"),
)
sa.Index(
    "uq_skill_diagrams_natural_key_generation",
    skill_diagrams.c.station_id,
    skill_diagrams.c.model_id,
    sa.text("COALESCE(model_artifact_id::text, '')"),
    skill_diagrams.c.parameter,
    skill_diagrams.c.skill_source,
    skill_diagrams.c.computation_version,
    skill_diagrams.c.lead_time_hours,
    sa.text("COALESCE(season, '')"),
    sa.text("COALESCE(flow_regime, '')"),
    skill_diagrams.c.diagram_type,
    sa.text("COALESCE(threshold_level, '')"),
    skill_diagrams.c.time_step_seconds,
    sa.text("COALESCE(phase_offset_seconds, -1)"),
    skill_diagrams.c.generation_id,
    sa.text("COALESCE(period_definition::text, '')"),
    sa.text("COALESCE(reference_period_definition::text, '')"),
    sa.text("COALESCE(reference_displacement_seconds, 0)"),
    sa.text("COALESCE(input_availability_policy, '')"),
    sa.text("COALESCE(source_periods_sha256, '')"),
    sa.text("COALESCE(evaluation_key, '')"),
    unique=True,
    postgresql_where=sa.text("computation_version >= 2 AND generation_id IS NOT NULL"),
)
sa.Index(
    "uq_skill_diagrams_natural_key_legacy",
    skill_diagrams.c.station_id,
    skill_diagrams.c.model_artifact_id,
    skill_diagrams.c.parameter,
    skill_diagrams.c.skill_source,
    skill_diagrams.c.computation_version,
    skill_diagrams.c.lead_time_hours,
    sa.text("COALESCE(season, '')"),
    sa.text("COALESCE(flow_regime, '')"),
    skill_diagrams.c.diagram_type,
    sa.text("COALESCE(threshold_level, '')"),
    sa.text("COALESCE(period_definition::text, '')"),
    sa.text("COALESCE(reference_period_definition::text, '')"),
    sa.text("COALESCE(reference_displacement_seconds, 0)"),
    sa.text("COALESCE(input_availability_policy, '')"),
    sa.text("COALESCE(source_periods_sha256, '')"),
    sa.text("COALESCE(evaluation_key, '')"),
    unique=True,
    postgresql_where=sa.text("computation_version < 2"),
)

# ──────────────────────────────────────────────
# OPS DOMAIN
# ──────────────────────────────────────────────

alerts = sa.Table(
    "alerts",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "station_id",
        UUID(as_uuid=True),
        sa.ForeignKey("stations.id"),
        nullable=True,
    ),
    sa.Column(
        "source",
        sa.Text,
        sa.CheckConstraint("source IN ('forecast', 'observation', 'pipeline')"),
        nullable=False,
    ),
    sa.Column("alert_level", sa.Text, nullable=False),
    sa.Column(
        "status",
        sa.Text,
        sa.CheckConstraint("status IN ('raised', 'acknowledged', 'resolved')"),
        nullable=False,
        server_default="raised",
    ),
    sa.Column("trigger_probability", sa.Float, nullable=True),
    sa.Column("trigger_value", sa.Float, nullable=True),
    sa.Column("triggered_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("acknowledged_by", UUID(as_uuid=True), nullable=True),
    sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("first_detected_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("notified_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column(
        "model_ids", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")
    ),
    sa.Column("alert_model_strategy", sa.Text, nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
)

# Deduplication partial unique indexes
sa.Index(
    "ix_alerts_station_level_source_active",
    alerts.c.station_id,
    alerts.c.alert_level,
    alerts.c.source,
    unique=True,
    postgresql_where=sa.and_(
        alerts.c.status.in_(["raised", "acknowledged"]),
        alerts.c.station_id.isnot(None),
    ),
)
sa.Index(
    "ix_alerts_level_source_system_active",
    alerts.c.alert_level,
    alerts.c.source,
    unique=True,
    postgresql_where=sa.and_(
        alerts.c.status.in_(["raised", "acknowledged"]),
        alerts.c.station_id.is_(None),
    ),
)

pipeline_health = sa.Table(
    "pipeline_health",
    metadata,
    sa.Column(
        "id",
        BIGINT,
        primary_key=True,
        autoincrement=True,
    ),
    sa.Column("check_type", sa.Text, nullable=False),
    sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column(
        "status",
        sa.Text,
        sa.CheckConstraint("status IN ('ok', 'warning', 'critical')"),
        nullable=False,
    ),
    sa.Column("subject", sa.Text, nullable=False),
    sa.Column("detail", JSONB, nullable=True),
    sa.Column("cycle_time", sa.DateTime(timezone=True), nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
)

# Plan 147 Slice B: the append-only audit substrate every audited mutation
# depends on. Conforms EXACTLY to the authoritative contract — no
# `tenant_id`/`action`/`at` columns (tenant context + rejection outcome/
# reason live in `detail`). No FK on `actor_id`: an append-only row must
# survive token revocation/deletion. Append-only is enforced by a
# role-independent DB trigger (migration 0046), NOT by omitting grants here.
audit_log = sa.Table(
    "audit_log",
    metadata,
    sa.Column("id", BIGINT, primary_key=True, autoincrement=True),
    sa.Column("event_type", sa.Text, nullable=False),
    sa.Column("actor_id", UUID(as_uuid=True), nullable=True),
    sa.Column(
        "actor_type",
        sa.Text,
        sa.CheckConstraint("actor_type IN ('user', 'api_key', 'system')"),
        nullable=False,
    ),
    sa.Column("target_type", sa.Text, nullable=True),
    sa.Column("target_id", sa.Text, nullable=True),
    sa.Column("detail", JSONB, nullable=True),
    sa.Column("ip_address", INET, nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.Index("ix_audit_log_created_at", "created_at"),
    sa.Index("ix_audit_log_event_type_created_at", "event_type", "created_at"),
    sa.Index("ix_audit_log_target", "target_type", "target_id"),
    sa.Index("ix_audit_log_actor_id", "actor_id"),
    sa.CheckConstraint(
        "(actor_type = 'system' AND actor_id IS NULL) "
        "OR (actor_type IN ('user', 'api_key') AND actor_id IS NOT NULL)",
        name="ck_audit_log_actor_id_matches_actor_type",
    ),
)

# Plan 341 T1: one local human identity shared with the future session model.
# External OIDC subjects and station grants are separate so neither a bearer
# token nor an IdP group claim can grant publication by itself.
users = sa.Table(
    "users",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False
    ),
    sa.Column("username", sa.Text, nullable=True, unique=True),
    sa.Column("display_name", sa.Text, nullable=False),
    sa.Column("role", sa.Text, nullable=False, server_default="forecaster"),
    sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.Column(
        "updated_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.CheckConstraint(
        "role IN ('org_admin', 'it_admin', 'model_admin', 'forecaster')",
        name="ck_users_role",
    ),
    sa.UniqueConstraint("id", "tenant_id", name="uq_users_id_tenant_id"),
)

user_external_identities = sa.Table(
    "user_external_identities",
    metadata,
    sa.Column("issuer", sa.Text, nullable=False),
    sa.Column("subject", sa.Text, nullable=False),
    sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.PrimaryKeyConstraint("issuer", "subject"),
    sa.Index("ix_user_external_identities_user_id", "user_id"),
)

human_station_grants = sa.Table(
    "human_station_grants",
    metadata,
    sa.Column("user_id", UUID(as_uuid=True), nullable=False),
    sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.Column("permission", sa.Text, nullable=False),
    sa.Column(
        "granted_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.PrimaryKeyConstraint("user_id", "station_id", "permission"),
    sa.ForeignKeyConstraint(
        ["user_id", "tenant_id"],
        ["users.id", "users.tenant_id"],
        name="fk_human_station_grants_user_tenant",
    ),
    sa.ForeignKeyConstraint(
        ["station_id", "tenant_id"],
        ["stations.id", "stations.tenant_id"],
        name="fk_human_station_grants_station_tenant",
    ),
    sa.CheckConstraint(
        "permission IN ('review', 'publish', 'correct')",
        name="ck_human_station_grants_permission",
    ),
    sa.Index("ix_human_station_grants_station_id", "station_id"),
)

# Plan 147 Slice C: R1 LOCKED = HMAC-SHA-256 + a server-side pepper (NOT
# bcrypt — matches the `refresh_tokens` keyed-hash precedent and avoids
# per-request bcrypt CPU on the hot auth path). `tenant_id` NULL denotes an
# unscoped global-admin token. `token_hash` is UNIQUE (a collision would let
# two distinct raw keys resolve to the same row); `key_prefix` is UNIQUE too
# (the fast pre-verification lookup key must never collide —
# `fetch_by_key_prefix` uses `one_or_none()`; the CLI retries generation on
# the near-impossible collision). G4 LOCKED role/tenant pairing is enforced
# by `ck_access_tokens_role_tenant` (role=admin -> tenant_id IS NULL;
# role=consumer or reviewer -> tenant_id IS NOT NULL), mirroring
# `AccessToken.__post_init__` + alembic 0047/0061 so a tenantless consumer or
# reviewer / tenant-bound admin is structurally unrepresentable even for rows
# written outside the dataclass. Three roles (Plan 401 D1, alembic 0061):
# consumer, reviewer, admin — every one GET-only.
access_tokens = sa.Table(
    "access_tokens",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("token_hash", sa.Text, nullable=False, unique=True),
    sa.Column("key_prefix", sa.Text, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column(
        "role",
        sa.Text,
        sa.CheckConstraint(
            "role IN ('consumer', 'reviewer', 'admin')",
            name="ck_access_tokens_role",
        ),
        nullable=False,
    ),
    sa.Column(
        "tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=True
    ),
    sa.Column("pepper_version", sa.SmallInteger, nullable=False, server_default="1"),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column(
        "scope_mode",
        sa.Text,
        nullable=False,
        server_default="stations",
    ),
    sa.CheckConstraint(
        "(role = 'admin' AND tenant_id IS NULL) OR "
        "(role IN ('consumer', 'reviewer') AND tenant_id IS NOT NULL)",
        name="ck_access_tokens_role_tenant",
    ),
    sa.CheckConstraint(
        "scope_mode IN ('stations', 'tenant')",
        name="ck_access_tokens_scope_mode",
    ),
    sa.CheckConstraint(
        "scope_mode = 'stations' OR role IN ('consumer', 'reviewer')",
        name="ck_access_tokens_tenant_mode_is_consumer",
    ),
    sa.Index("ix_access_tokens_key_prefix", "key_prefix", unique=True),
    sa.Index("ix_access_tokens_expires_at", "expires_at"),
)

# R2 LOCKED = a normalized join (not JSONB) — station-axis scope only for
# v1.0. Scope membership is validated at the store boundary (create/list):
# every scoped station must belong to the token's own tenant.
access_token_stations = sa.Table(
    "access_token_stations",
    metadata,
    sa.Column(
        "token_id",
        UUID(as_uuid=True),
        sa.ForeignKey("access_tokens.id"),
        nullable=False,
    ),
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.PrimaryKeyConstraint("token_id", "station_id"),
)

# Protected, dormant provisional-discharge storage. No ordinary observation joins.
provisional_discharge_permissions = sa.Table(
    "provisional_discharge_permissions",
    metadata,
    sa.Column(
        "tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), primary_key=True
    ),
    sa.Column("state", sa.Text, nullable=False, server_default="disabled"),
    sa.Column("permission_reference", sa.Text, nullable=True),
    sa.Column("inventory_digest", sa.Text, nullable=True),
    sa.CheckConstraint(
        "state IN ('disabled', 'enabled')", name="ck_provisional_permission_state"
    ),
    sa.CheckConstraint(
        "state = 'disabled' OR (length(permission_reference) > 0 "
        "AND inventory_digest ~ '^[0-9a-f]{64}$' "
        "AND permission_reference IS NOT NULL AND inventory_digest IS NOT NULL)",
        name="ck_provisional_permission_evidence",
    ),
)

measurement_feed_evidence = sa.Table(
    "measurement_feed_evidence",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.Column("observation_id", UUID(as_uuid=True), nullable=False),
    sa.Column("content", sa.Text, nullable=False),
    sa.Column("fingerprint", sa.Text, nullable=False, unique=True),
    sa.ForeignKeyConstraint(
        ["station_id", "tenant_id"], ["stations.id", "stations.tenant_id"]
    ),
    sa.ForeignKeyConstraint(
        ["observation_id", "station_id"], ["observations.id", "observations.station_id"]
    ),
    sa.UniqueConstraint(
        "id", "tenant_id", "station_id", "observation_id", name="uq_feed_evidence_scope"
    ),
    sa.CheckConstraint(
        "fingerprint = encode(sha256(convert_to(content, 'UTF8')), 'hex')",
        name="ck_feed_evidence_digest",
    ),
)
sa.Index("ix_feed_evidence_station", measurement_feed_evidence.c.station_id)
sa.Index("ix_feed_evidence_observation", measurement_feed_evidence.c.observation_id)

rating_reference_proofs = sa.Table(
    "rating_reference_proofs",
    metadata,
    sa.Column("reference_basis", sa.Text, nullable=False),
    sa.CheckConstraint(
        "reference_basis IN ('verified', 'owner_assumed_same_zero')",
        name="ck_rating_reference_basis",
    ),
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.Column("rating_curve_id", UUID(as_uuid=True), nullable=False),
    sa.Column("content", sa.Text, nullable=False),
    sa.Column("fingerprint", sa.Text, nullable=False, unique=True),
    sa.ForeignKeyConstraint(
        ["station_id", "tenant_id"], ["stations.id", "stations.tenant_id"]
    ),
    sa.ForeignKeyConstraint(
        ["rating_curve_id", "station_id"],
        ["rating_curves.id", "rating_curves.station_id"],
    ),
    sa.UniqueConstraint(
        "id",
        "tenant_id",
        "station_id",
        "rating_curve_id",
        name="uq_rating_reference_scope",
    ),
    sa.CheckConstraint(
        "fingerprint = encode(sha256(convert_to(content, 'UTF8')), 'hex')",
        name="ck_rating_reference_digest",
    ),
)
sa.Index("ix_rating_reference_station", rating_reference_proofs.c.station_id)
sa.Index("ix_rating_reference_curve", rating_reference_proofs.c.rating_curve_id)

provisional_discharges = sa.Table(
    "provisional_discharges",
    metadata,
    sa.Column("fingerprint", sa.Text, primary_key=True),
    sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.Column("observation_id", UUID(as_uuid=True), nullable=False),
    sa.Column("rating_curve_id", UUID(as_uuid=True), nullable=False),
    sa.Column("feed_evidence_id", UUID(as_uuid=True), nullable=False),
    sa.Column("reference_proof_id", UUID(as_uuid=True), nullable=False),
    sa.Column("discharge", sa.Float, nullable=False),
    sa.Column("content", sa.Text, nullable=False),
    sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(
        ["station_id", "tenant_id"], ["stations.id", "stations.tenant_id"]
    ),
    sa.ForeignKeyConstraint(
        ["observation_id", "station_id"], ["observations.id", "observations.station_id"]
    ),
    sa.ForeignKeyConstraint(
        ["rating_curve_id", "station_id"],
        ["rating_curves.id", "rating_curves.station_id"],
    ),
    sa.ForeignKeyConstraint(
        ["feed_evidence_id", "tenant_id", "station_id", "observation_id"],
        [
            "measurement_feed_evidence.id",
            "measurement_feed_evidence.tenant_id",
            "measurement_feed_evidence.station_id",
            "measurement_feed_evidence.observation_id",
        ],
    ),
    sa.ForeignKeyConstraint(
        ["reference_proof_id", "tenant_id", "station_id", "rating_curve_id"],
        [
            "rating_reference_proofs.id",
            "rating_reference_proofs.tenant_id",
            "rating_reference_proofs.station_id",
            "rating_reference_proofs.rating_curve_id",
        ],
    ),
    sa.CheckConstraint(
        "fingerprint = encode(sha256(convert_to(content, 'UTF8')), 'hex')",
        name="ck_provisional_discharge_digest",
    ),
    sa.CheckConstraint(
        "discharge > '-Infinity'::float8 AND discharge < 'Infinity'::float8",
        name="ck_provisional_discharge_finite",
    ),
)
sa.Index("ix_provisional_discharge_station", provisional_discharges.c.station_id)
sa.Index(
    "ix_provisional_discharge_observation", provisional_discharges.c.observation_id
)
sa.Index("ix_provisional_discharge_curve", provisional_discharges.c.rating_curve_id)
sa.Index("ix_provisional_discharge_feed", provisional_discharges.c.feed_evidence_id)
sa.Index("ix_provisional_discharge_proof", provisional_discharges.c.reference_proof_id)


# Daily scheduled ownership and immutable, verified outcome summaries.
daily_forecast_attempts = sa.Table(
    "daily_forecast_attempts",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False
    ),
    sa.Column("deployment", sa.Text, nullable=False),
    sa.Column("group_id", UUID(as_uuid=True), nullable=False),
    sa.Column("model_id", sa.Text, sa.ForeignKey("models.id"), nullable=False),
    sa.Column("data_use", sa.Text, nullable=False),
    sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("trigger_kind", sa.Text, nullable=False, server_default="scheduled"),
    sa.Column("scheduled_tick", sa.DateTime(timezone=True)),
    sa.Column("ordinal", sa.Integer),
    sa.Column(
        "parent_id", UUID(as_uuid=True), sa.ForeignKey("daily_forecast_attempts.id")
    ),
    sa.Column("owner_id", UUID(as_uuid=True), nullable=False),
    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("finished_at", sa.DateTime(timezone=True)),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("failure_reason", sa.Text),
    sa.Column(
        "artifact_id",
        UUID(as_uuid=True),
        sa.ForeignKey("model_artifacts.id"),
        nullable=True,
    ),
    sa.Column("configuration_sha256", sa.Text, nullable=False),
    sa.Column("roster", JSONB, nullable=False),
    sa.Column("output_contracts", JSONB, nullable=False),
    sa.Column("summary", JSONB),
    sa.Column("recovery", JSONB),
    sa.Column("operator_metadata", JSONB(none_as_null=True)),
    sa.ForeignKeyConstraint(
        ["group_id", "tenant_id"],
        ["station_groups.id", "station_groups.tenant_id"],
        name="fk_daily_group_tenant",
    ),
    sa.CheckConstraint("length(btrim(deployment)) > 0"),
    sa.CheckConstraint("data_use = 'standard'"),
    sa.CheckConstraint(
        "trigger_kind IN ('scheduled', 'operator_retry', 'manual', 'replay')"
    ),
    sa.CheckConstraint(
        "state IN ('active', 'failed', 'complete', 'incomplete', 'abandoned')"
    ),
    sa.CheckConstraint(
        "failure_reason IN ('no_operational_stations', 'shared_input_failure', "
        "'configuration_changed', 'configuration_unavailable', "
        "'model_failure', 'integrity_failure', 'internal_failure', "
        "'persistence_failure')"
    ),
    sa.CheckConstraint(
        "state NOT IN ('complete', 'incomplete') OR artifact_id IS NOT NULL",
        name="ck_daily_artifact",
    ),
    sa.CheckConstraint("configuration_sha256 ~ '^[0-9a-f]{64}$'"),
    sa.CheckConstraint("jsonb_typeof(roster) = 'array'"),
    sa.CheckConstraint("jsonb_typeof(output_contracts) = 'array'"),
    sa.CheckConstraint("jsonb_typeof(summary) = 'array'"),
    sa.CheckConstraint("jsonb_typeof(recovery) = 'object'"),
    sa.CheckConstraint(
        "(trigger_kind = 'scheduled' AND scheduled_tick IS NOT NULL "
        "AND ordinal IS NOT NULL AND ordinal IN (1, 2) "
        "AND issued_at = date_trunc('day', scheduled_tick AT TIME ZONE 'UTC') "
        "AT TIME ZONE 'UTC' "
        "AND ((ordinal = 1 AND parent_id IS NULL) "
        "OR (ordinal = 2 AND parent_id IS NOT NULL))) OR "
        "(trigger_kind = 'operator_retry' AND scheduled_tick IS NULL "
        "AND ordinal IS NULL AND parent_id IS NOT NULL AND parent_id <> id "
        "AND issued_at = date_trunc('day', issued_at AT TIME ZONE 'UTC') "
        "AT TIME ZONE 'UTC') OR "
        "(trigger_kind IN ('manual', 'replay') AND scheduled_tick IS NULL "
        "AND ordinal IS NULL AND parent_id IS NULL "
        "AND issued_at = date_trunc('day', issued_at AT TIME ZONE 'UTC') "
        "AT TIME ZONE 'UTC') ",
        name="ck_daily_identity",
    ),
    sa.CheckConstraint(
        "trigger_kind IN ('scheduled', 'operator_retry') "
        "OR (state <> 'abandoned' AND recovery IS NULL)",
        name="ck_daily_recovery",
    ),
    sa.CheckConstraint(
        "(state = 'active' AND finished_at IS NULL AND failure_reason IS NULL "
        "AND summary IS NULL AND recovery IS NULL) OR "
        "(state = 'failed' AND finished_at IS NOT NULL AND failure_reason IS NOT NULL "
        "AND summary IS NULL AND recovery IS NULL) OR "
        "(state IN ('complete', 'incomplete') AND finished_at IS NOT NULL "
        "AND failure_reason IS NULL AND summary IS NOT NULL AND recovery IS NULL) OR "
        "(state = 'abandoned' AND finished_at IS NOT NULL AND failure_reason IS NULL "
        "AND summary IS NULL AND recovery IS NOT NULL)",
        name="ck_daily_terminal",
    ),
    sa.CheckConstraint("finished_at >= started_at", name="ck_daily_finish"),
    sa.CheckConstraint(
        "(trigger_kind='operator_retry' AND operator_metadata IS NOT NULL "
        "AND jsonb_typeof(operator_metadata)='object') OR "
        "(trigger_kind<>'operator_retry' AND operator_metadata IS NULL)",
        name="ck_daily_operator_metadata",
    ),
)
sa.Index(
    "uq_daily_active",
    daily_forecast_attempts.c.tenant_id,
    daily_forecast_attempts.c.deployment,
    daily_forecast_attempts.c.group_id,
    daily_forecast_attempts.c.model_id,
    daily_forecast_attempts.c.data_use,
    daily_forecast_attempts.c.issued_at,
    unique=True,
    postgresql_where=sa.and_(
        daily_forecast_attempts.c.state == "active",
        daily_forecast_attempts.c.trigger_kind.in_(("scheduled", "operator_retry")),
    ),
)

sa.Index(
    "uq_daily_ordinal",
    daily_forecast_attempts.c.tenant_id,
    daily_forecast_attempts.c.deployment,
    daily_forecast_attempts.c.group_id,
    daily_forecast_attempts.c.model_id,
    daily_forecast_attempts.c.data_use,
    daily_forecast_attempts.c.issued_at,
    daily_forecast_attempts.c.ordinal,
    unique=True,
    postgresql_where=daily_forecast_attempts.c.trigger_kind == "scheduled",
)


sa.Index(
    "uq_daily_operator_parent",
    daily_forecast_attempts.c.parent_id,
    unique=True,
    postgresql_where=daily_forecast_attempts.c.trigger_kind == "operator_retry",
)

bafu_unit_batch_admissions = sa.Table(
    "bafu_unit_batch_admissions",
    metadata,
    sa.Column("batch_id", UUID(as_uuid=True), primary_key=True),
    sa.Column("disposition", sa.Text, nullable=False),
    sa.CheckConstraint("disposition IN ('admitted', 'rejected')"),
    sa.Column(
        "sequence", sa.BigInteger, sa.Identity(always=True), nullable=False, unique=True
    ),
    sa.Column(
        "tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False
    ),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.Column("gauge_code", sa.Text, nullable=False),
    sa.Column("lindas_kind", sa.Text, nullable=False),
    sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("registry_version", sa.Text, nullable=False),
    sa.Column("registry_sha256", sa.Text, nullable=False),
    sa.Column("input_digest", sa.Text, nullable=False),
    sa.Column(
        "admitted_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.transaction_timestamp(),
    ),
    sa.ForeignKeyConstraint(
        ["station_id", "tenant_id"],
        ["stations.id", "stations.tenant_id"],
        name="fk_bafu_admission_station",
    ),
    sa.UniqueConstraint("batch_id", "input_digest", name="uq_bafu_admission_input"),
    sa.CheckConstraint("gauge_code ~ '^[0-9]{4}$'"),
    sa.CheckConstraint("lindas_kind IN ('river', 'lake')"),
    sa.CheckConstraint("length(btrim(registry_version)) > 0"),
    sa.CheckConstraint("registry_sha256 ~ '^[0-9a-f]{64}$'"),
    sa.CheckConstraint("input_digest ~ '^[0-9a-f]{64}$'"),
)
sa.Index(
    "ix_bafu_admission_station_sequence",
    bafu_unit_batch_admissions.c.tenant_id,
    bafu_unit_batch_admissions.c.station_id,
    bafu_unit_batch_admissions.c.sequence.desc(),
)
bafu_unit_batch_receipts = sa.Table(
    "bafu_unit_batch_receipts",
    metadata,
    sa.Column("batch_id", UUID(as_uuid=True), primary_key=True),
    sa.Column("input_digest", sa.Text, nullable=False),
    sa.Column("result_digest", sa.Text, nullable=False),
    sa.Column("result", JSONB, nullable=False),
    sa.Column(
        "committed_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.transaction_timestamp(),
    ),
    sa.ForeignKeyConstraint(
        ["batch_id", "input_digest"],
        [
            "bafu_unit_batch_admissions.batch_id",
            "bafu_unit_batch_admissions.input_digest",
        ],
        name="fk_bafu_receipt_input",
    ),
    sa.CheckConstraint("result_digest ~ '^[0-9a-f]{64}$'"),
    sa.CheckConstraint("jsonb_typeof(result) = 'object'"),
)


bafu_unit_batch_admissions.append_constraint(
    sa.UniqueConstraint(
        "batch_id", "tenant_id", "station_id", name="uq_bafu_admission_scope"
    )
)

bafu_unit_events = sa.Table(
    "bafu_unit_events",
    metadata,
    sa.Column("event_id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
    sa.Column("batch_id", UUID(as_uuid=True), nullable=False),
    sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.Column("measurement_time", sa.DateTime(timezone=True)),
    sa.Column("parameter", sa.Text, nullable=False, server_default="discharge"),
    sa.Column("source", sa.Text, nullable=False, server_default="measured"),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.Column("fingerprint", sa.Text, nullable=False),
    sa.Column("observation_id", UUID(as_uuid=True)),
    sa.Column("canonical_value", sa.Float),
    sa.Column("value_state_sha256", sa.Text),
    sa.Column("capture", JSONB, nullable=False),
    sa.Column("before_state", JSONB),
    sa.Column("after_state", JSONB),
    sa.Column("reason", sa.Text),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.transaction_timestamp(),
    ),
    sa.ForeignKeyConstraint(
        ["batch_id", "tenant_id", "station_id"],
        [
            "bafu_unit_batch_admissions.batch_id",
            "bafu_unit_batch_admissions.tenant_id",
            "bafu_unit_batch_admissions.station_id",
        ],
        name="fk_bafu_event_batch",
    ),
    sa.ForeignKeyConstraint(
        ["observation_id", "station_id"],
        ["observations.id", "observations.station_id"],
        name="fk_bafu_event_observation",
    ),
    sa.UniqueConstraint(
        "event_id", "tenant_id", "station_id", name="uq_bafu_event_scope"
    ),
    sa.UniqueConstraint(
        "batch_id", "fingerprint", name="uq_bafu_event_batch_fingerprint"
    ),
    sa.CheckConstraint("parameter = 'discharge'"),
    sa.CheckConstraint("source = 'measured'"),
    sa.CheckConstraint(
        "outcome IN ('inserted', 'restated', 'evidence_only', 'quarantined', "
        "'rejected')"
    ),
    sa.CheckConstraint("fingerprint ~ '^[0-9a-f]{64}$'"),
    sa.CheckConstraint("value_state_sha256 ~ '^[0-9a-f]{64}$'"),
    sa.CheckConstraint("jsonb_typeof(capture) = 'object'"),
    sa.CheckConstraint("jsonb_typeof(before_state) = 'object'"),
    sa.CheckConstraint("jsonb_typeof(after_state) = 'object'"),
    sa.CheckConstraint(
        "(outcome IN ('inserted', 'restated', 'evidence_only') AND "
        "measurement_time IS NOT NULL AND observation_id IS NOT NULL AND "
        "canonical_value IS NOT NULL AND value_state_sha256 IS NOT NULL AND "
        "after_state IS NOT NULL AND reason IS NULL) OR (outcome IN "
        "('quarantined', 'rejected') AND observation_id IS NULL AND "
        "canonical_value IS NULL AND value_state_sha256 IS NULL AND after_state"
        " IS NULL AND reason IS NOT NULL)",
        name="ck_bafu_event_shape",
    ),
    sa.CheckConstraint(
        "canonical_value IS NULL OR canonical_value NOT IN ('NaN'::float8, "
        "'Infinity'::float8, '-Infinity'::float8)",
        name="ck_bafu_event_finite",
    ),
)
sa.Index(
    "ix_bafu_event_current",
    bafu_unit_events.c.tenant_id,
    bafu_unit_events.c.station_id,
    bafu_unit_events.c.measurement_time,
    bafu_unit_events.c.event_id.desc(),
)

bafu_unit_read_holds = sa.Table(
    "bafu_unit_read_holds",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.Column("parameter", sa.Text, nullable=False, server_default="discharge"),
    sa.Column("source", sa.Text, nullable=False, server_default="measured"),
    sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("ends_at", sa.DateTime(timezone=True)),
    sa.Column("reason", sa.Text, nullable=False),
    sa.Column("origin", sa.Text, nullable=False),
    sa.Column("event_id", sa.BigInteger),
    sa.Column("approval_sha256", sa.Text),
    sa.Column("registry_sha256", sa.Text, nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.transaction_timestamp(),
    ),
    sa.ForeignKeyConstraint(
        ["station_id", "tenant_id"],
        ["stations.id", "stations.tenant_id"],
        name="fk_bafu_hold_station",
    ),
    sa.ForeignKeyConstraint(
        ["event_id", "tenant_id", "station_id"],
        [
            "bafu_unit_events.event_id",
            "bafu_unit_events.tenant_id",
            "bafu_unit_events.station_id",
        ],
        name="fk_bafu_hold_event",
    ),
    sa.UniqueConstraint("event_id", name="uq_bafu_hold_event"),
    sa.CheckConstraint("parameter = 'discharge'"),
    sa.CheckConstraint("source = 'measured'"),
    sa.CheckConstraint("length(btrim(reason)) > 0"),
    sa.CheckConstraint("origin IN ('ingest', 'maintenance')"),
    sa.CheckConstraint("approval_sha256 ~ '^[0-9a-f]{64}$'"),
    sa.CheckConstraint("registry_sha256 ~ '^[0-9a-f]{64}$'"),
    sa.CheckConstraint(
        "ends_at IS NULL OR starts_at < ends_at", name="ck_bafu_hold_interval"
    ),
    sa.CheckConstraint(
        "(origin = 'ingest' AND event_id IS NOT NULL AND approval_sha256 IS "
        "NULL) OR (origin = 'maintenance' AND event_id IS NULL AND "
        "approval_sha256 IS NOT NULL)",
        name="ck_bafu_hold_authority",
    ),
)
sa.Index(
    "ix_bafu_hold_scope",
    bafu_unit_read_holds.c.tenant_id,
    bafu_unit_read_holds.c.station_id,
    bafu_unit_read_holds.c.parameter,
    bafu_unit_read_holds.c.source,
    bafu_unit_read_holds.c.starts_at,
)

bafu_unit_hold_releases = sa.Table(
    "bafu_unit_hold_releases",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column(
        "hold_id",
        UUID(as_uuid=True),
        sa.ForeignKey("bafu_unit_read_holds.id"),
        nullable=False,
    ),
    sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("ends_at", sa.DateTime(timezone=True)),
    sa.Column("approval_sha256", sa.Text, nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.transaction_timestamp(),
    ),
    sa.CheckConstraint(
        "ends_at IS NULL OR starts_at < ends_at", name="ck_bafu_release_interval"
    ),
    sa.CheckConstraint("approval_sha256 ~ '^[0-9a-f]{64}$'"),
)
sa.Index(
    "ix_bafu_release_hold",
    bafu_unit_hold_releases.c.hold_id,
    bafu_unit_hold_releases.c.starts_at,
)


# Safe owner-rights views: no capture, before-image, or numeric receipt payload.
bafu_unit_event_reconciliation = sa.table(
    "bafu_unit_event_reconciliation",
    *(
        sa.column(name)
        for name in (
            "event_id",
            "batch_id",
            "tenant_id",
            "station_id",
            "measurement_time",
            "parameter",
            "source",
            "outcome",
            "fingerprint",
            "observation_id",
            "value_state_sha256",
            "reason",
            "transaction_id",
            "before_db_sha256",
            "after_db_sha256",
            "scientific_unit",
            "capture_valid",
            "evidence_bytes",
        )
    ),
)
bafu_unit_receipt_reconciliation = sa.table(
    "bafu_unit_receipt_reconciliation",
    *(
        sa.column(name)
        for name in (
            "batch_id",
            "input_digest",
            "result_digest",
            "transaction_id",
            "summary",
            "states",
            "evidence_bytes",
            "digest_valid",
        )
    ),
)


bafu_unit_write_scopes = sa.Table(
    "bafu_unit_write_scopes",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.Column("network", sa.Text, nullable=False),
    sa.Column("gauge_code", sa.Text, nullable=False),
    sa.Column("lindas_kind", sa.Text, nullable=False),
    sa.Column("parameter", sa.Text, nullable=False, server_default="discharge"),
    sa.Column("source", sa.Text, nullable=False, server_default="measured"),
    sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("ends_at", sa.DateTime(timezone=True)),
    sa.Column("registry_sha256", sa.Text, nullable=False),
    sa.Column("approval_sha256", sa.Text, nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.transaction_timestamp(),
    ),
    sa.ForeignKeyConstraint(
        ["station_id", "tenant_id"], ["stations.id", "stations.tenant_id"]
    ),
    sa.CheckConstraint("network = 'bafu'"),
    sa.CheckConstraint("gauge_code ~ '^[0-9]{4}$'"),
    sa.CheckConstraint("lindas_kind IN ('river', 'lake')"),
    sa.CheckConstraint("parameter = 'discharge'"),
    sa.CheckConstraint("source = 'measured'"),
    sa.CheckConstraint("registry_sha256 ~ '^[0-9a-f]{64}$'"),
    sa.CheckConstraint("approval_sha256 ~ '^[0-9a-f]{64}$'"),
    sa.CheckConstraint("ends_at IS NULL OR starts_at < ends_at"),
)
sa.Index(
    "ix_bafu_write_scope",
    bafu_unit_write_scopes.c.station_id,
    bafu_unit_write_scopes.c.starts_at,
)


for _unit_effect_table in (bafu_unit_events, bafu_unit_batch_receipts):
    _unit_effect_table.append_column(
        sa.Column(
            "transaction_id",
            sa.Text,
            nullable=False,
            server_default=sa.text("pg_current_xact_id()::text"),
        )
    )


# Immutable originals and explicit native rating-file/curve associations.
rating_delivery_files = sa.Table(
    "rating_delivery_files",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.Column("delivery_id", sa.Text, nullable=False),
    sa.Column("delivered_on", sa.Date, nullable=False),
    sa.Column("sha256", sa.Text, nullable=False),
    sa.Column("original", sa.LargeBinary, nullable=False),
    sa.Column("admitted_at", sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(
        ["station_id", "tenant_id"], ["stations.id", "stations.tenant_id"]
    ),
    sa.UniqueConstraint(
        "tenant_id", "station_id", "delivery_id", name="uq_rating_delivery_file"
    ),
    sa.UniqueConstraint("id", "station_id", name="uq_rating_delivery_file_scope"),
    sa.CheckConstraint(
        "sha256 = encode(sha256(original), 'hex')", name="ck_rating_file_digest"
    ),
    sa.CheckConstraint(
        "length(btrim(delivery_id)) > 0", name="ck_rating_file_identity"
    ),
)
rating_delivery_curves = sa.Table(
    "rating_delivery_curves",
    metadata,
    sa.Column("file_id", UUID(as_uuid=True), primary_key=True),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.Column("rating_curve_id", UUID(as_uuid=True), primary_key=True),
    sa.ForeignKeyConstraint(
        ["file_id", "station_id"],
        ["rating_delivery_files.id", "rating_delivery_files.station_id"],
    ),
    sa.ForeignKeyConstraint(
        ["rating_curve_id", "station_id"],
        ["rating_curves.id", "rating_curves.station_id"],
    ),
)

# The native series is the pinned canonical endpoint, provider gauge and datum.
rating_selections = sa.Table(
    "rating_selections",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("file_id", UUID(as_uuid=True)),
    sa.Column("curve_id", UUID(as_uuid=True)),
    sa.Column("reference_id", UUID(as_uuid=True)),
    sa.Column("target_id", UUID(as_uuid=True)),
    sa.Column("valid_from", sa.DateTime(timezone=True)),
    sa.Column("valid_to", sa.DateTime(timezone=True)),
    sa.Column("series", JSONB, nullable=False),
    sa.Column("reference_content", sa.Text),
    sa.Column("preliminary", sa.Boolean, nullable=False),
    sa.Column("authority", sa.Text, nullable=False),
    sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column(
        "recorded_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("clock_timestamp()"),
    ),
    sa.ForeignKeyConstraint(
        ["station_id", "tenant_id"], ["stations.id", "stations.tenant_id"]
    ),
    sa.ForeignKeyConstraint(
        ["file_id", "station_id"],
        ["rating_delivery_files.id", "rating_delivery_files.station_id"],
    ),
    sa.ForeignKeyConstraint(
        ["file_id", "curve_id"],
        ["rating_delivery_curves.file_id", "rating_delivery_curves.rating_curve_id"],
    ),
    sa.ForeignKeyConstraint(
        ["reference_id", "tenant_id", "station_id", "curve_id"],
        [
            "rating_reference_proofs.id",
            "rating_reference_proofs.tenant_id",
            "rating_reference_proofs.station_id",
            "rating_reference_proofs.rating_curve_id",
        ],
    ),
    sa.UniqueConstraint(
        "id", "tenant_id", "station_id", name="uq_rating_selection_scope"
    ),
    sa.ForeignKeyConstraint(
        ["target_id", "tenant_id", "station_id"],
        [
            "rating_selections.id",
            "rating_selections.tenant_id",
            "rating_selections.station_id",
        ],
    ),
    sa.CheckConstraint(
        "valid_to IS NULL OR valid_to > valid_from", name="ck_rating_selection_period"
    ),
    sa.CheckConstraint(
        "length(btrim(authority)) > 0 AND target_id IS DISTINCT FROM id",
        name="ck_rating_selection_authority",
    ),
    sa.CheckConstraint(
        "(kind = 'baseline' AND file_id IS NOT NULL AND curve_id IS NOT NULL "
        "AND valid_from IS NOT NULL AND reference_content IS NOT NULL "
        "AND reference_id IS NULL AND target_id IS NULL) OR "
        "(kind = 'approve' AND file_id IS NOT NULL AND curve_id IS NOT NULL "
        "AND valid_from IS NOT NULL AND reference_id IS NOT NULL "
        "AND reference_content IS NOT NULL) OR "
        "(kind = 'withdraw' AND file_id IS NULL AND curve_id IS NULL "
        "AND reference_id IS NULL "
        "AND valid_from IS NULL AND valid_to IS NULL AND reference_content IS NULL "
        "AND target_id IS NOT NULL AND NOT preliminary)",
        name="ck_rating_selection_kind",
    ),
)
sa.Index(
    "uq_rating_selection_baseline",
    rating_selections.c.station_id,
    unique=True,
    postgresql_where=rating_selections.c.kind == "baseline",
)
sa.Index(
    "ix_rating_selection_scope_clock",
    rating_selections.c.tenant_id,
    rating_selections.c.station_id,
    rating_selections.c.approved_at,
)


rating_derived_discharge = sa.Table(
    "rating_derived_discharge",
    metadata,
    sa.Column("fingerprint", sa.Text, primary_key=True),
    sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.Column("observation_id", UUID(as_uuid=True), nullable=False),
    sa.Column("rating_curve_id", UUID(as_uuid=True), nullable=False),
    sa.Column("file_id", UUID(as_uuid=True), nullable=False),
    sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
    sa.Column("discharge", sa.Float),
    sa.Column("rejection", sa.Text),
    sa.Column("content", sa.Text, nullable=False),
    sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column(
        "recorded_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("clock_timestamp()"),
    ),
    sa.Column("capture_id", UUID(as_uuid=True)),
    sa.Column("evidence_version", sa.Integer, nullable=False, server_default="1"),
    sa.Column("stored_order", sa.BigInteger, sa.Identity(always=True), nullable=False),
    sa.Column(
        "stored_order_basis",
        sa.Text,
        nullable=False,
        server_default="database_insertion_sequence",
    ),
    sa.CheckConstraint(
        "stored_order_basis IN "
        "('database_insertion_sequence', 'migration_registration')",
        name="ck_rating_derived_order_basis",
    ),
    sa.ForeignKeyConstraint(
        ["capture_id", "tenant_id", "station_id"],
        [
            "native_measurement_captures.id",
            "native_measurement_captures.tenant_id",
            "native_measurement_captures.station_id",
        ],
        name="fk_rating_derived_capture",
        ondelete="RESTRICT",
    ),
    sa.CheckConstraint(
        "(evidence_version=1 AND capture_id IS NULL) OR "
        "(evidence_version=2 AND capture_id IS NOT NULL)",
        name="ck_rating_derived_evidence_version",
    ),
    sa.ForeignKeyConstraint(
        ["station_id", "tenant_id"], ["stations.id", "stations.tenant_id"]
    ),
    sa.ForeignKeyConstraint(
        ["observation_id", "station_id"], ["observations.id", "observations.station_id"]
    ),
    sa.ForeignKeyConstraint(
        ["rating_curve_id", "station_id"],
        ["rating_curves.id", "rating_curves.station_id"],
    ),
    sa.ForeignKeyConstraint(
        ["file_id", "station_id"],
        ["rating_delivery_files.id", "rating_delivery_files.station_id"],
    ),
    sa.CheckConstraint(
        "fingerprint = encode(sha256(convert_to(content, 'UTF8')), 'hex')",
        name="ck_rating_derived_digest",
    ),
    sa.CheckConstraint(
        "(discharge IS NULL) <> (rejection IS NULL)", name="ck_rating_derived_result"
    ),
    sa.CheckConstraint(
        "discharge >= 0 AND discharge < 'Infinity'::float8",
        name="ck_rating_derived_finite",
    ),
)
sa.Index(
    "ix_rating_derived_station_time",
    rating_derived_discharge.c.station_id,
    rating_derived_discharge.c.timestamp,
)


sa.Index(
    "uq_rating_derived_stored_order",
    rating_derived_discharge.c.stored_order,
    unique=True,
)
sa.Index(
    "ix_rating_derived_observation_latest",
    rating_derived_discharge.c.tenant_id,
    rating_derived_discharge.c.station_id,
    rating_derived_discharge.c.observation_id,
    rating_derived_discharge.c.stored_order.desc(),
)

native_measurement_captures = sa.Table(
    "native_measurement_captures",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.Column("observation_id", UUID(as_uuid=True), nullable=False),
    sa.Column("source_version_sha256", sa.Text, nullable=False),
    sa.Column("source_content", sa.Text, nullable=False),
    sa.Column("evidence_content", sa.Text, nullable=False),
    sa.Column("evidence_sha256", sa.Text, nullable=False),
    sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(
        ["station_id", "tenant_id"],
        ["stations.id", "stations.tenant_id"],
        ondelete="RESTRICT",
    ),
    sa.ForeignKeyConstraint(
        ["observation_id", "station_id"],
        ["observations.id", "observations.station_id"],
        ondelete="RESTRICT",
    ),
    sa.UniqueConstraint(
        "tenant_id",
        "station_id",
        "observation_id",
        "source_version_sha256",
        name="uq_native_capture_version",
    ),
    sa.UniqueConstraint(
        "id", "tenant_id", "station_id", name="uq_native_capture_scope"
    ),
    sa.CheckConstraint(
        "source_version_sha256 = "
        "encode(sha256(convert_to(source_content, 'UTF8')), 'hex')",
        name="ck_native_capture_source_digest",
    ),
    sa.CheckConstraint(
        "evidence_sha256 = encode(sha256(convert_to(evidence_content, 'UTF8')), 'hex')",
        name="ck_native_capture_evidence_digest",
    ),
)
sa.Index(
    "ix_native_capture_station_observation",
    native_measurement_captures.c.station_id,
    native_measurement_captures.c.observation_id,
)

native_capture_batches = sa.Table(
    "native_capture_batches",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.Column("flow_run_id", UUID(as_uuid=True)),
    sa.Column("context_content", sa.Text, nullable=False),
    sa.Column("context_sha256", sa.Text, nullable=False),
    sa.Column("accepted_input_sha256", sa.Text, nullable=False),
    sa.Column("commit_content", sa.Text, nullable=False),
    sa.Column("commit_sha256", sa.Text, nullable=False),
    sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(
        ["station_id", "tenant_id"],
        ["stations.id", "stations.tenant_id"],
        ondelete="RESTRICT",
    ),
    sa.UniqueConstraint(
        "id", "tenant_id", "station_id", name="uq_native_capture_batch_scope"
    ),
    sa.CheckConstraint(
        "context_sha256 = encode(sha256(convert_to(context_content, 'UTF8')), 'hex')",
        name="ck_native_capture_batch_context_digest",
    ),
    sa.CheckConstraint(
        "commit_sha256 = encode(sha256(convert_to(commit_content, 'UTF8')), 'hex')",
        name="ck_native_capture_batch_commit_digest",
    ),
)

native_capture_sightings = sa.Table(
    "native_capture_sightings",
    metadata,
    sa.Column("batch_id", UUID(as_uuid=True), primary_key=True),
    sa.Column("capture_id", UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.ForeignKeyConstraint(
        ["batch_id", "tenant_id", "station_id"],
        [
            "native_capture_batches.id",
            "native_capture_batches.tenant_id",
            "native_capture_batches.station_id",
        ],
        ondelete="RESTRICT",
    ),
    sa.ForeignKeyConstraint(
        ["capture_id", "tenant_id", "station_id"],
        [
            "native_measurement_captures.id",
            "native_measurement_captures.tenant_id",
            "native_measurement_captures.station_id",
        ],
        ondelete="RESTRICT",
    ),
)


provisional_evaluation_grants = sa.Table(
    "provisional_evaluation_grants",
    metadata,
    sa.Column("id", UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.Column(
        "access_token_id",
        UUID(as_uuid=True),
        sa.ForeignKey("access_tokens.id", ondelete="RESTRICT"),
    ),
    sa.Column(
        "human_user_id",
        UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="RESTRICT"),
    ),
    sa.Column(
        "granted_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.statement_timestamp(),
    ),
    sa.Column("granted_by", sa.Text, nullable=False),
    sa.Column("revoked_at", sa.DateTime(timezone=True)),
    sa.Column("revoked_by", sa.Text),
    sa.ForeignKeyConstraint(
        ["station_id", "tenant_id"],
        ["stations.id", "stations.tenant_id"],
        ondelete="RESTRICT",
    ),
    sa.CheckConstraint(
        "num_nonnulls(access_token_id,human_user_id)=1",
        name="ck_evaluation_grant_subject",
    ),
    sa.CheckConstraint("length(btrim(granted_by))>0", name="ck_evaluation_grant_actor"),
    sa.CheckConstraint(
        "(revoked_at IS NULL AND revoked_by IS NULL) OR "
        "(revoked_at IS NOT NULL AND revoked_at>=granted_at AND revoked_by IS NOT NULL "
        "AND length(btrim(revoked_by))>0)",
        name="ck_evaluation_grant_revocation",
    ),
    sa.Index(
        "uq_evaluation_token_active",
        "access_token_id",
        "station_id",
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL AND access_token_id IS NOT NULL"),
    ),
    sa.Index(
        "uq_evaluation_human_active",
        "human_user_id",
        "station_id",
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL AND human_user_id IS NOT NULL"),
    ),
)


operational_weather_cache = sa.Table(
    "operational_weather_cache",
    metadata,
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("binding_fingerprint", sa.Text, nullable=False),
    sa.Column("payload_version", sa.SmallInteger, nullable=False, server_default="1"),
    sa.Column("temporal_context", JSONB(none_as_null=True)),
    sa.Column("attempt_generation", sa.BigInteger, nullable=False),
    sa.Column("attempt_id", UUID(as_uuid=True), nullable=False),
    sa.Column("issue_time", sa.DateTime(timezone=True), nullable=False),
    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("finished_at", sa.DateTime(timezone=True)),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.Column("past_outcome", JSONB, nullable=False),
    sa.Column("future_attempts", JSONB, nullable=False),
    sa.Column("past_snapshot", JSONB(none_as_null=True)),
    sa.Column("future_receipts", JSONB, nullable=False),
    sa.Column("completion_sha256", sa.Text),
    sa.PrimaryKeyConstraint("station_id", "binding_fingerprint"),
    sa.CheckConstraint(
        "binding_fingerprint ~ '^[0-9a-f]{64}$'", name="ck_operational_weather_key"
    ),
    sa.CheckConstraint(
        "payload_version IN (1,2) AND attempt_generation > 0",
        name="ck_operational_weather_version",
    ),
    sa.CheckConstraint(
        "(payload_version = 1 AND temporal_context IS NULL) OR "
        "(payload_version = 2 AND temporal_context IS NOT NULL "
        "AND jsonb_typeof(temporal_context) = 'object')",
        name="ck_operational_weather_context",
    ),
    sa.CheckConstraint(
        "outcome IN ('pending', 'complete', 'failed')",
        name="ck_operational_weather_outcome",
    ),
    sa.CheckConstraint(
        "(outcome = 'pending' "
        "AND finished_at IS NULL AND completion_sha256 IS NULL) OR "
        "(outcome <> 'pending' "
        "AND finished_at IS NOT NULL AND completion_sha256 IS NOT NULL "
        "AND finished_at >= started_at AND completion_sha256 ~ '^[0-9a-f]{64}$')",
        name="ck_operational_weather_completion",
    ),
    sa.CheckConstraint(
        "jsonb_typeof(past_outcome) = 'object' "
        "AND jsonb_typeof(future_attempts) = 'array' "
        "AND jsonb_typeof(future_receipts) = 'array' "
        "AND jsonb_array_length(future_receipts) <= 32 "
        "AND (past_snapshot IS NULL OR jsonb_typeof(past_snapshot) = 'object')",
        name="ck_operational_weather_json",
    ),
)

# Plan 545 M0: delivered manual staff-gauge stage. Restricted DHM data, kept out of
# `observations`; written only by the operator import command, read only by the
# diagnose endpoint. Excluded from the blanket runtime SELECT and the table browser.
manual_stage_readings = sa.Table(
    "manual_stage_readings",
    metadata,
    sa.Column(
        "id",
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
    sa.Column("stage_m", sa.Double, nullable=False),
    sa.Column("delivery_id", sa.Text, nullable=False),
    sa.Column("source_file", sa.Text, nullable=False),
    sa.Column("stage_reference", sa.Text, nullable=False),
    sa.Column("imported_by", sa.Text, nullable=False),
    sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("qc_flag", sa.Text, nullable=True),
    sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("superseded_by_delivery_id", sa.Text, nullable=True),
    sa.UniqueConstraint(
        "station_id",
        "timestamp",
        "delivery_id",
        name="uq_manual_stage_readings_delivery",
    ),
    sa.Index(
        "uq_manual_stage_readings_current",
        "station_id",
        "timestamp",
        unique=True,
        postgresql_where=sa.text("superseded_at IS NULL"),
    ),
    sa.CheckConstraint(
        "stage_m NOT IN ('NaN'::float8, 'Infinity'::float8, '-Infinity'::float8)",
        name="ck_manual_stage_readings_finite",
    ),
    sa.CheckConstraint(
        "stage_reference IN ('assumed_same_as_rating', 'confirmed_same_as_rating')",
        name="ck_manual_stage_readings_reference",
    ),
    sa.CheckConstraint(
        "length(btrim(delivery_id)) > 0 AND length(btrim(imported_by)) > 0",
        name="ck_manual_stage_readings_identity",
    ),
    sa.CheckConstraint(
        "(superseded_at IS NULL) = (superseded_by_delivery_id IS NULL)",
        name="ck_manual_stage_readings_superseded",
    ),
)

# Plan 545 M0b: delivered CHWRR daily discharge, a read-only reference for the M3
# comparison. Never in `observations`; nothing in training, QC, forecasting or
# polling reads it. Insert-only; excluded from the blanket runtime SELECT and the
# table browser.
reference_daily_discharge = sa.Table(
    "reference_daily_discharge",
    metadata,
    sa.Column(
        "id",
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("day", sa.Date, nullable=False),
    sa.Column("discharge_m3s", sa.Double, nullable=False),
    sa.Column("delivery_id", sa.Text, nullable=False),
    sa.Column("source_file", sa.Text, nullable=False),
    sa.Column("source_sha256", sa.Text, nullable=False),
    sa.Column("imported_by", sa.Text, nullable=False),
    sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
    sa.UniqueConstraint("station_id", "day", name="uq_reference_daily_discharge_day"),
    sa.CheckConstraint(
        "discharge_m3s >= 0 AND discharge_m3s < 'Infinity'::float8",
        name="ck_reference_daily_discharge_value",
    ),
    sa.CheckConstraint(
        "length(btrim(delivery_id)) > 0 AND length(btrim(imported_by)) > 0 "
        "AND source_sha256 ~ '^[0-9a-f]{64}$'",
        name="ck_reference_daily_discharge_identity",
    ),
)

# Plan 545 M0b: one row per accepted reference delivery, so a delivery id stays bound
# to its file digest even when every day of the file was already stored.
reference_discharge_deliveries = sa.Table(
    "reference_discharge_deliveries",
    metadata,
    sa.Column(
        "id",
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column("delivery_id", sa.Text, nullable=False),
    sa.Column("source_file", sa.Text, nullable=False),
    sa.Column("source_sha256", sa.Text, nullable=False),
    sa.Column("imported_by", sa.Text, nullable=False),
    sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("rows_inserted", sa.Integer, nullable=False),
    sa.Column("rows_already_present", sa.Integer, nullable=False),
    sa.UniqueConstraint(
        "station_id", "delivery_id", name="uq_reference_discharge_deliveries"
    ),
    sa.CheckConstraint(
        "length(btrim(delivery_id)) > 0 AND length(btrim(imported_by)) > 0 "
        "AND source_sha256 ~ '^[0-9a-f]{64}$' "
        "AND rows_inserted >= 0 AND rows_already_present >= 0",
        name="ck_reference_discharge_deliveries_identity",
    ),
)

# Plan 545 M1: time-limited stage corrections of the automatic water-level series.
# Add and end only; half-open [valid_from, valid_to); no overlap per station and
# series. Nothing reads or applies them in Stage 1.
level_corrections = sa.Table(
    "level_corrections",
    metadata,
    sa.Column(
        "id",
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column(
        "station_id", UUID(as_uuid=True), sa.ForeignKey("stations.id"), nullable=False
    ),
    sa.Column(
        "series",
        sa.Text,
        nullable=False,
        server_default="automatic_water_level",
    ),
    sa.Column("method", sa.Text, nullable=False),
    sa.Column("offset_m", sa.Double, nullable=False),
    sa.Column("slope", sa.Double, nullable=False, server_default=sa.text("0")),
    sa.Column("pivot_stage_m", sa.Double, nullable=True),
    sa.Column("range_min_m", sa.Double, nullable=True),
    sa.Column("range_max_m", sa.Double, nullable=True),
    sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
    sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
    sa.Column("basis", sa.Text, nullable=False),
    sa.Column("reason", sa.Text, nullable=False),
    sa.Column("requested_by", sa.Text, nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("surveyed_by", sa.Text, nullable=True),
    sa.Column("survey_date", sa.Date, nullable=True),
    sa.Column(
        "stacks_on_proof_offset",
        sa.Boolean,
        nullable=False,
        server_default=sa.text("false"),
    ),
    sa.Column("confirmed_by", sa.Text, nullable=True),
    sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("fit_start", sa.DateTime(timezone=True), nullable=True),
    sa.Column("fit_end", sa.DateTime(timezone=True), nullable=True),
    sa.Column("ended_by", sa.Text, nullable=True),
    sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("end_reason", sa.Text, nullable=True),
    sa.Column("offset_end_m", sa.Double, nullable=True),
    sa.Column("rating_curve_id", UUID(as_uuid=True), nullable=True),
    sa.ForeignKeyConstraint(
        ["rating_curve_id", "station_id"],
        ["rating_curves.id", "rating_curves.station_id"],
        name="fk_level_corrections_rating_curve",
    ),
    sa.Index(
        "uq_level_corrections_open",
        "station_id",
        "series",
        unique=True,
        postgresql_where=sa.text("valid_to IS NULL"),
    ),
    sa.Index("ix_level_corrections_station_from", "station_id", "valid_from"),
    sa.CheckConstraint(
        "series = 'automatic_water_level'", name="ck_level_corrections_series"
    ),
    sa.CheckConstraint(
        "method IN ('constant', 'linear', 'linear_time')",
        name="ck_level_corrections_method",
    ),
    sa.CheckConstraint(
        "basis IN ('estimated_from_pairs', 'surveyed_datum')",
        name="ck_level_corrections_basis",
    ),
    sa.CheckConstraint(
        "offset_m NOT IN ('NaN'::float8, 'Infinity'::float8, '-Infinity'::float8) "
        "AND slope NOT IN ('NaN'::float8, 'Infinity'::float8, '-Infinity'::float8) "
        + " ".join(
            f"AND {c} IS DISTINCT FROM '{v}'::float8"
            for c in ("pivot_stage_m", "range_min_m", "range_max_m", "offset_end_m")
            for v in ("NaN", "Infinity", "-Infinity")
        ),
        name="ck_level_corrections_finite",
    ),
    sa.CheckConstraint(
        "abs(offset_m) <= 4.0 AND abs(slope) <= 0.2 AND slope > -1 "
        "AND (offset_end_m IS NULL OR abs(offset_end_m) <= 4.0)",
        name="ck_level_corrections_bounds",
    ),
    sa.CheckConstraint(
        "(method = 'constant' AND slope = 0 AND pivot_stage_m IS NULL "
        "AND offset_end_m IS NULL) "
        "OR (method = 'linear' AND pivot_stage_m IS NOT NULL "
        "AND offset_end_m IS NULL) "
        "OR (method = 'linear_time' AND slope = 0 AND pivot_stage_m IS NULL "
        "AND offset_end_m IS NOT NULL AND valid_to IS NOT NULL)",
        name="ck_level_corrections_shape",
    ),
    sa.CheckConstraint(
        "valid_to IS NULL OR valid_to > valid_from",
        name="ck_level_corrections_interval",
    ),
    sa.CheckConstraint(
        "(basis = 'estimated_from_pairs' "
        "AND fit_start IS NOT NULL AND fit_end IS NOT NULL AND fit_start < fit_end "
        "AND ((method IN ('constant', 'linear') AND range_min_m IS NOT NULL "
        "AND range_max_m IS NOT NULL AND range_min_m <= range_max_m) "
        "OR (method = 'linear_time' AND range_min_m IS NULL "
        "AND range_max_m IS NULL))) "
        "OR (basis = 'surveyed_datum' "
        "AND ((method IN ('constant', 'linear_time') AND range_min_m IS NULL "
        "AND range_max_m IS NULL) "
        "OR (method = 'linear' AND range_min_m IS NOT NULL "
        "AND range_max_m IS NOT NULL AND range_min_m <= range_max_m)))",
        name="ck_level_corrections_range",
    ),
    sa.CheckConstraint(
        "(basis = 'surveyed_datum' "
        "AND surveyed_by IS NOT NULL AND length(btrim(surveyed_by)) > 0 "
        "AND survey_date IS NOT NULL) "
        "OR (basis = 'estimated_from_pairs' "
        "AND surveyed_by IS NULL AND survey_date IS NULL)",
        name="ck_level_corrections_survey",
    ),
    sa.CheckConstraint(
        "length(btrim(reason)) > 0 AND length(btrim(requested_by)) > 0",
        name="ck_level_corrections_identity",
    ),
    sa.CheckConstraint(
        "(confirmed_by IS NULL) = (confirmed_at IS NULL)",
        name="ck_level_corrections_confirmed",
    ),
    sa.CheckConstraint(
        "((ended_by IS NULL) = (ended_at IS NULL)) "
        "AND ((ended_at IS NULL) = (end_reason IS NULL)) "
        "AND (ended_at IS NULL OR valid_to IS NOT NULL)",
        name="ck_level_corrections_ended",
    ),
)

# Gauge-link plan M1: one location per station linking its automatic and manual gauge,
# and one zero point per gauge. Read-only for the runtime logins; no existing reader.
gauge_locations = sa.Table(
    "gauge_locations",
    metadata,
    sa.Column(
        "id",
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
    sa.Column("station_id", UUID(as_uuid=True), nullable=False),
    sa.Column("name", sa.Text, nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.UniqueConstraint("station_id", name="uq_gauge_locations_station"),
    sa.ForeignKeyConstraint(
        ["station_id", "tenant_id"],
        ["stations.id", "stations.tenant_id"],
        name="fk_gauge_locations_station_tenant",
    ),
)

gauge_zero_points = sa.Table(
    "gauge_zero_points",
    metadata,
    sa.Column(
        "id",
        UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    ),
    sa.Column(
        "location_id",
        UUID(as_uuid=True),
        sa.ForeignKey("gauge_locations.id"),
        nullable=False,
    ),
    sa.Column("gauge_kind", sa.Text, nullable=False),
    sa.Column("zero_point_masl", sa.Double, nullable=True),
    sa.Column("datum_status", sa.Text, nullable=False),
    sa.Column("feed_offset_m", sa.Double, nullable=True),
    sa.Column("note", sa.Text, nullable=True),
    sa.Column("updated_by", sa.Text, nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    sa.UniqueConstraint(
        "location_id", "gauge_kind", name="uq_gauge_zero_points_location_kind"
    ),
    sa.CheckConstraint(
        "gauge_kind IN ('automatic', 'manual')", name="ck_gauge_zero_points_kind"
    ),
    sa.CheckConstraint(
        "datum_status IN ('assumed', 'confirmed')", name="ck_gauge_zero_points_status"
    ),
    sa.CheckConstraint(
        "(zero_point_masl IS NULL OR zero_point_masl NOT IN "
        "('NaN'::float8, 'Infinity'::float8, '-Infinity'::float8)) "
        "AND (feed_offset_m IS NULL OR feed_offset_m NOT IN "
        "('NaN'::float8, 'Infinity'::float8, '-Infinity'::float8))",
        name="ck_gauge_zero_points_finite",
    ),
    sa.CheckConstraint(
        "feed_offset_m IS NULL OR gauge_kind = 'automatic'",
        name="ck_gauge_zero_points_feed_offset_automatic",
    ),
    sa.CheckConstraint(
        "feed_offset_m IS NULL OR abs(feed_offset_m) <= 1.0",
        name="ck_gauge_zero_points_feed_offset_bound",
    ),
    sa.CheckConstraint(
        "length(btrim(updated_by)) > 0", name="ck_gauge_zero_points_updated_by"
    ),
)
