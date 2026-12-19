from enum import Enum, StrEnum


class FutureWeatherPolicy(Enum):
    LEGACY = "legacy"
    COMPLETE_DAILY = "complete_daily"
    RECAP_COMPLETE_DAILY = "recap_complete_daily"


class QcStatus(Enum):
    RAW = "raw"
    QC_PASSED = "qc_passed"
    QC_FAILED = "qc_failed"
    QC_SUSPECT = "qc_suspect"
    MISSING = "missing"
    # Plan 272: no QC rule could be SELECTED for this observation's group — the
    # cadence inferred from the rows in front of the checker matched no configured
    # rule — or (Plan 323 T4) rules were selected but none could JUDGE this
    # reading. Distinct from QC_PASSED, which means a rule judged the reading
    # and found nothing wrong.
    QC_UNCHECKED = "qc_unchecked"


class ForecastDataUse(Enum):
    STANDARD = "standard"
    EXPIRED_RATING_TEST = "expired_rating_test"
    PROVISIONAL_RATING = "provisional_rating"


class ForecastStatus(Enum):
    RAW = "raw"
    REVIEWED = "reviewed"
    PUBLISHED = "published"
    # Plan 328 T1: the forecast this one replaced. It stays on record with its
    # values and its evidence; it is no longer the current answer for its
    # natural key. `uq_forecasts_station_model_issued_param` is PARTIAL on
    # `status <> 'superseded'` and has been since migration 0017 — adding this
    # member is what finally makes that predicate reachable.
    SUPERSEDED = "superseded"


class EnsembleRepresentation(Enum):
    MEMBERS = "members"
    QUANTILES = "quantiles"


class WarmUpSource(Enum):
    FRESH = "fresh"
    SNAPSHOT = "snapshot"
    COLD_START = "cold_start"


class AlertStatus(Enum):
    RAISED = "raised"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"


class AlertSource(Enum):
    FORECAST = "forecast"
    OBSERVATION = "observation"
    PIPELINE = "pipeline"


class ArtifactScope(Enum):
    STATION = "station"
    GROUP = "group"
    VIRTUAL = "virtual"


class TrainingProvenance(Enum):
    KNOWN = "known"
    UNKNOWN = "unknown"


class ModelArtifactStatus(Enum):
    TRAINING = "training"
    PENDING_APPROVAL = "pending_approval"
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"


class ForcingType(Enum):
    NWP_ARCHIVE = "nwp_archive"
    REANALYSIS = "reanalysis"


class SkillSource(Enum):
    HINDCAST_NWP_ARCHIVE = "hindcast_nwp_archive"
    HINDCAST_REANALYSIS = "hindcast_reanalysis"
    OPERATIONAL = "operational"
    TRANSFER_VALIDATION = "transfer_validation"


class FlowRegime(Enum):
    LOW = "low"
    HIGH = "high"
    FLOOD = "flood"


class SpatialRepresentation(Enum):
    POINT = "point"
    BASIN_AVERAGE = "basin_average"
    ELEVATION_BAND = "elevation_band"
    GRIDDED = "gridded"


class EnsembleMode(Enum):
    SINGLE = "single"
    ENSEMBLE = "ensemble"


class ForcingRoute(Enum):
    """Plan 151 D10: which assembler built a ``StationModelInputs``, carried
    explicitly on the boundary type rather than inferred from absent data.

    ``LEGACY_SUPERSET`` (the default) is ``services/operational_inputs.py``'s
    superset assembly: ONE frame per station built to the MAX horizon across
    the station's co-assigned models, so a shorter-horizon model is routinely
    handed MORE future rows than it declared. Over-delivery is part of that
    route's contract (``models/nwp_regression.py``: "Over-delivery ... is
    tolerated and forecast in full") and must not be truncated.

    ``PER_TRACK`` is ``services/track_assembly.py``'s per-assignment
    assembly, where the frame is contracted per feature and D9's
    per-variable ``future_steps`` slice applies at the FI boundary.
    """

    LEGACY_SUPERSET = "legacy_superset"
    PER_TRACK = "per_track"


class ThresholdSource(Enum):
    AUTHORITY = "authority"
    INFERRED = "inferred"


class ThresholdDirection(Enum):
    ABOVE = "above"
    BELOW = "below"


class ModelCombinationStrategy(Enum):
    PRIMARY = "primary"
    POOLED = "pooled"
    BMA = "bma"
    CONSENSUS = "consensus"


class ModelTier(Enum):
    SKILL = "skill"
    FALLBACK = "fallback"


class AlertEligibility(Enum):
    SKILL_FORECAST = "skill_forecast"
    CURRENT_OBS_PROXY = "current_obs_proxy"
    NO_EVENT_INFORMATION = "no_event_information"


class StaticNaming(Enum):
    """Plan 155 D16: which namespace a model's declared static-attribute
    names are written in. Read off the model as a class attribute, exactly
    like ``model_tier`` / ``alert_eligibility`` (``services/model_registry.py``).

    ``NATIVE`` (the default) is every incumbent model's behaviour today —
    bare keys, no projection. ``CARAVAN`` opts a model into D15's strict
    ``caravan:``-namespaced, no-bare-fallback resolution rule
    (``services/caravan_statics.py``); a model must declare this explicitly
    because inference from the alias table cannot distinguish a Caravan
    direct name (e.g. ``area``) from an incumbent's own same-named bare
    attribute.
    """

    NATIVE = "native"
    CARAVAN = "caravan"


class ForecastCycleHealth(Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    FAILED = "failed"


class RegulationType(Enum):
    UNREGULATED = "unregulated"
    RESERVOIR = "reservoir"
    IRRIGATION_DIVERSION = "irrigation_diversion"
    RUN_OF_RIVER_HYDRO = "run_of_river_hydro"


class StationKind(Enum):
    WEATHER = "weather"
    RIVER = "river"
    LAKE = "lake"


class ParameterDomain(Enum):
    RIVER = "river"
    WEATHER = "weather"
    WATER_QUALITY = "water_quality"
    GROUNDWATER = "groundwater"
    SOIL = "soil"


class AggregationMethod(Enum):
    SUM = "sum"
    MEAN = "mean"
    # Plan 228 review fixer round (blocker): pinned ForecastInterface also
    # declares MAX (`forecast_interface.common.aggregation.AggregationMethod`)
    # — a model legally declaring it must not be silently downgraded to MEAN.
    MAX = "max"


class PipelineHealthStatus(Enum):
    OK = "ok"
    WARNING = "warning"
    CRITICAL = "critical"


class PipelineCheckType(Enum):
    NWP_DELIVERY = "nwp_delivery"
    OBSERVATION_FRESHNESS = "observation_freshness"
    FORECAST_FRESHNESS = "forecast_freshness"
    FLOW_RUN_HEALTH = "flow_run_health"
    DISK_USAGE = "disk_usage"
    BACKUP_FRESHNESS = "backup_freshness"
    BACKUP_RESTORE_TEST = "backup_restore_test"
    PUBLICATION_PROOF_OVERDUE = "publication_proof_overdue"
    FORECAST_STATION_DARK = "forecast_station_dark"
    ALERT_SUPPRESSED_FALLBACK = "alert_suppressed_fallback"
    PRIORITY_MIGRATION_AUDIT = "priority_migration_audit"
    CLIMATOLOGY_THRESHOLD_REVIEW = "climatology_threshold_review"
    BAFU_FORECAST_FRESHNESS = "bafu_forecast_freshness"
    WEATHER_HISTORY_INGEST = "weather_history_ingest"
    BAFU_OBSERVATION_FRESHNESS = "bafu_observation_freshness"
    # Plan 146 D7: DEDICATED check type for the recap-reanalysis snow ingest —
    # kept distinct from WEATHER_HISTORY_INGEST (MeteoSwiss) so an operator
    # filtering one feed's health never conflates it with the other's.
    RECAP_SNOW_REANALYSIS_INGEST = "recap_snow_reanalysis_ingest"
    # Plan 175 D8/T3: the operational ingest's per-station FETCH outcome —
    # deliberately distinct from BAFU_OBSERVATION_FRESHNESS (the quarantined
    # Plan 136 archive collector's own heartbeat, watched by the watchdog)
    # and from OBSERVATION_FRESHNESS (per-station staleness). Reusing either
    # would contaminate a check the watchdog already queries.
    OBSERVATION_INGEST_FETCH = "observation_ingest_fetch"
    # Plan 318 T1: a QC group that resolved ZERO rules, so nothing was checked
    # and the rows stored QC_UNCHECKED (Plan 272). Deliberately distinct from
    # OBSERVATION_INGEST_FETCH — that one is written on EVERY run and reports
    # fetch outcomes, so reusing it would make the zero-rule signal
    # indistinguishable from an ordinary heartbeat. ⚠️ Unlike the other
    # members except OBSERVATION_QC_UNJUDGED, a record of THIS type is written
    # only when the condition occurs, which is why its watchdog probe is a
    # PRESENCE probe and not a freshness probe (Plan 318 T2).
    OBSERVATION_QC_UNCHECKED = "observation_qc_unchecked"
    OBSERVATION_QC_THRESHOLD_CONFIG = "observation_qc_threshold_config"
    # Plan 323 T4 (D5): a group that selected rules but had pending readings no
    # rule could JUDGE (no neighbour, no baseline — datum-less water level
    # above all). Written only when that occurs, like the one above, but kept a
    # separate type so the watchdog — which probes only the latest
    # OBSERVATION_QC_UNCHECKED record — neither alarms on it nor lets it mask a
    # real zero-rule alarm.
    OBSERVATION_QC_UNJUDGED = "observation_qc_unjudged"
    # Plan 805 A5b: one record per all-shadow forecast run and shadow GROUP
    # model (subject = model id, cycle_time = nominal issue); detail keyed by
    # station code with every expected gauge's outcome, read by A9.
    SHADOW_ISSUE = "shadow_issue"
    # Plan 805 A10c: one record per run of the `fill-bafu-hourly-gaps` flow
    # (subject = station group name); detail keyed by station code with the
    # hours filled, still missing and flagged by QC.
    BAFU_HOURLY_GAP_FILL = "bafu_hourly_gap_fill"


class NotificationChannel(Enum):
    EMAIL = "email"
    SMS = "sms"
    WEBHOOK = "webhook"


class StationStatus(Enum):
    ONBOARDING = "onboarding"
    OPERATIONAL = "operational"
    SUSPENDED = "suspended"
    DECOMMISSIONED = "decommissioned"


class ObservationSource(Enum):
    MEASURED = "measured"
    RATING_CURVE_DERIVED = "rating_curve_derived"
    COMPONENT_DERIVED = "component_derived"
    MANUAL_IMPORT = "manual_import"


class FetchOutcomeCause(Enum):
    """Per-station observation fetch failure taxonomy. `NO_DATA`
    and `MALFORMED_RESPONSE` are deliberately split: pre-Plan-175 code could
    not tell a legitimately-empty poll from a bad timestamp, since both
    collapsed to the same empty `list[RawObservation]`."""

    RATE_LIMITED = "rate_limited"
    HTTP_STATUS_ERROR = "http_status_error"
    TRANSPORT_ERROR = "transport_error"
    MALFORMED_RESPONSE = "malformed_response"
    NO_DATA = "no_data"
    CONFIGURATION_ERROR = "configuration_error"
    RESOURCE_LIMIT = "resource_limit"
    BATCH_ABORTED = "batch_aborted"


class WaterLevelGaugeType(Enum):
    STAFF_OR_PRESSURE = "staff_or_pressure"
    BRIDGE_SENSOR = "bridge_sensor"


class GaugingStatus(Enum):
    GAUGED = "gauged"
    UNGAUGED = "ungauged"
    CALCULATED = "calculated"


class StationOwnership(Enum):
    OWN = "own"
    FOREIGN = "foreign"


class ForeignForecastStatus(Enum):
    PUBLISHED = "published"


class NwpCycleSource(Enum):
    PRIMARY = "primary"
    FALLBACK = "fallback"
    RUNOFF_ONLY = "runoff_only"


class WeatherSourceStatus(Enum):
    ACTIVE = "active"
    INACTIVE = "inactive"


class WeatherSourceRole(Enum):
    FORECAST = "forecast"
    REANALYSIS = "reanalysis"
    OPERATIONAL = "operational"


class SkillFreshness(Enum):
    CURRENT = "current"
    STALE = "stale"


class ModelAssignmentStatus(Enum):
    ACTIVE = "active"
    INACTIVE = "inactive"


class FlowRunState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CRASHED = "crashed"
    CANCELLING = "cancelling"
    CANCELLED = "cancelled"


class AuditActorType(Enum):
    USER = "user"
    API_KEY = "api_key"
    SYSTEM = "system"


class AccessTokenRole(Enum):
    """Plan 147 Slice C: the v1.0 headless HTTP role model (G4) — three
    roles, all GET-only (Plan 401 D1 amended G4's role list, not GET-only).
    `CONSUMER` is station-scoped and tenant-bound; `REVIEWER` is scoped
    exactly like a consumer and additionally reaches the REVIEW routes (the
    review dashboards' identity); `ADMIN` is unscoped read + CLI
    token/tenant management. No session/operator role in v1.0."""

    CONSUMER = "consumer"
    REVIEWER = "reviewer"
    ADMIN = "admin"


class ScopeMode(Enum):
    """Plan 215 D2.1: how a `consumer` or `reviewer` token's station scope is
    resolved at load time. `STATIONS` (the default, matches today's only
    behaviour) reads `access_token_stations`. `TENANT` derives the scope from
    `stations.tenant_id = <token tenant>` at read time instead — no
    materialised rows, so a station added after the token is in scope
    immediately. An `admin` row can never be `TENANT`
    (`ck_access_tokens_tenant_mode_is_consumer` — which, despite its name,
    admits consumer and reviewer rows since alembic 0061 — mirrored by
    `AccessToken.__post_init__`)."""

    STATIONS = "stations"
    TENANT = "tenant"


class AuditEventType(Enum):
    """Plan 147 Slice B: promoted from design-intent
    (`docs/spec/types-and-protocols.md`) to a runtime enum. v1.0 wires
    API_KEY_CREATED / API_KEY_REVOKED (Slice C) and MODEL_PROMOTED /
    MODEL_REJECTED / STATION_ONBOARDED / MODEL_ASSIGNED (Slice E); the
    remaining members are v1.x session-auth events, kept here so the enum
    matches the authoritative spec/architecture-context contract in full.
    STATION_ONBOARDED and MODEL_ASSIGNED are additive members (Plan 147
    Slice B) not present in the original spec-only draft. API_KEY_SCOPE_CHANGED
    is additive too (Plan 215 T6/T1) — one row per `grant`/`revoke-station`/
    `set-scope-mode` write, reusing this same append path. STATION_GROUP_CREATED
    is additive too (Plan 262 T3a) — group CREATION had no operator route at all
    before it, and no non-test caller of `store_group`. `audit_log.event_type` is
    plain text with no check constraint (only `actor_type` is constrained), so a new
    member needs NO migration. DELIVERY_IMPORTED is additive too (Plan 510 T2) —
    one system-actor row per successful DHM delivery import command.
    OBSERVATIONS_LOADED is additive too (Plan 540 M3a) — one system-actor row
    per applied `load_station_observations` run; plain-text column, no migration.
    RATING_CURVE_STORED is additive too (Plan 540 M3c) — one system-actor row per
    applied `rating` command; plain-text column, no migration.
    STATION_TARGETS_DECLARED is additive too (onboarding-targets plan T1) — one
    system-actor row per applied `declare_station_targets` run (and one refusal
    row on a tenant mismatch); plain-text column, no migration.
    STATION_WEATHER_SOURCE_BOUND is additive too (onboarding-targets plan T5) —
    one system-actor row per applied `bind_station_forecast_source` run (and one
    refusal row on a tenant mismatch); plain-text column, no migration.
    """

    LOGIN = "login"
    LOGOUT = "logout"
    LOGIN_FAILED = "login_failed"
    PASSWORD_CHANGED = "password_changed"
    USER_CREATED = "user_created"
    USER_DEACTIVATED = "user_deactivated"
    HUMAN_IDENTITY_LINKED = "human_identity_linked"
    HUMAN_GRANT_CHANGED = "human_grant_changed"
    API_KEY_CREATED = "api_key_created"
    API_KEY_REVOKED = "api_key_revoked"
    API_KEY_SCOPE_CHANGED = "api_key_scope_changed"
    API_KEY_REQUEST = "api_key_request"
    FORECAST_STATUS_CHANGE = "forecast_status_change"
    FORECAST_PUBLICATION_DECIDED = "forecast_publication_decided"
    FORECAST_ADJUSTED = "forecast_adjusted"
    STATION_GROUP_CREATED = "station_group_created"
    MODEL_PROMOTED = "model_promoted"
    MODEL_REJECTED = "model_rejected"
    FINE_TUNING_STARTED = "fine_tuning_started"
    FINE_TUNING_RECEIPT = "fine_tuning_receipt"
    FINE_TUNING_DECISION = "fine_tuning_decision"
    STATION_STATUS_CHANGE = "station_status_change"
    STATION_TARGETS_DECLARED = "station_targets_declared"
    STATION_WEATHER_SOURCE_BOUND = "station_weather_source_bound"
    OBSERVATION_REPROCESSED = "observation_reprocessed"
    STATION_ONBOARDED = "station_onboarded"
    MODEL_ASSIGNED = "model_assigned"
    DELIVERY_IMPORTED = "delivery_imported"
    OBSERVATIONS_LOADED = "observations_loaded"
    RATING_CURVE_STORED = "rating_curve_stored"
    THRESHOLDS_IMPORTED = "thresholds_imported"
    OPERATIONAL_WEATHER_REFRESH = "operational_weather_refresh"
    STATION_INGEST_PAUSE_CHANGED = "station_ingest_pause_changed"
    SKILL_COMPARISON_PUBLISHED = "skill_comparison_published"
    LEVEL_CORRECTION_ADDED = "level_correction_added"
    LEVEL_CORRECTION_ENDED = "level_correction_ended"
    GAUGE_ZERO_POINT_SET = "gauge_zero_point_set"


class ProvisionalIfsTailMode(Enum):
    DISABLED = "disabled"
    CONTROL_3H = "control_3h"


class LevelForecastMode(Enum):
    OFF = "off"
    ON = "on"


class PastTargetGaps(Enum):
    """What operational input assembly does with a missing past-target bucket.

    ``REFUSE`` is the strict default (hindcast, group and rating paths): a hole
    skips the station. ``KEEP_NULL`` (daily station cycle only, Plan 810) keeps
    the grid regular with a null row; nothing is filled and each model decides.
    """

    REFUSE = "refuse"
    KEEP_NULL = "keep_null"


class ForcingProvenance(Enum):
    NWP_DIRECT = "nwp_direct"
    OBSERVED = "observed"
    INTERPOLATED = "interpolated"
    GAP_FILLED_CLIMATOLOGY = "gap_filled_climatology"
    GAP_FILLED_PERSISTENCE = "gap_filled_persistence"
    REANALYSIS = "reanalysis"
    DERIVED = "derived"
    UNKNOWN = "unknown"


class OnboardingOutcome(Enum):
    PROMOTED = "promoted"
    GATE_REJECTED = "gate_rejected"
    SKIPPED_COMPAT = "skipped_compat"
    SKIPPED_NO_DATA = "skipped_no_data"
    SKIPPED_INSUFFICIENT_EVAL = "skipped_insufficient_eval"
    FAILED_SMOKE_TEST = "failed_smoke_test"
    FAILED_TRAINING = "failed_training"
    FAILED_HINDCAST = "failed_hindcast"
    FAILED_SKILL = "failed_skill"
    FAILED_ASSIGNMENT = "failed_assignment"


class ObservationQcCoverage(Enum):
    """Whether the observations behind a forecast were actually examined by QC.

    Plan 272 D5: a ``QC_UNCHECKED`` reading still feeds forecasting, but the
    forecast must carry the fact. This is the provenance the model-input reads
    hand to :func:`sapphire_flow.services.input_quality.assess_input_quality`,
    which the dataframe conversion would otherwise discard.
    """

    ALL_CHECKED = "all_checked"
    CONTAINS_UNCHECKED = "contains_unchecked"


class InputQualityLevel(Enum):
    FULL = "full"
    PARTIAL = "partial"
    DEGRADED = "degraded"


class InputQualityCategory(Enum):
    OBSERVATION = "observation"
    NWP = "nwp"
    WARM_UP = "warm_up"
    # Plan 239 T1b: gaps in a model's PAST forcing history. Distinct from
    # OBSERVATION (river measurements) and NWP (the future forecast) — a gap
    # here is in the weather the model looks BACK at.
    FORCING = "forcing"


class InterpolationMethod(Enum):
    LINEAR = "linear"
    LOG_LINEAR = "log_linear"
