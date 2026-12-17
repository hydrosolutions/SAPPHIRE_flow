# Types and Protocols Specification

Authoritative reference for Python type definitions and Protocol signatures.
Architecture-context.md owns rationale and DB schemas; this file owns Python signatures.

See also: `docs/conventions.md` for the enum master list and naming rules.

---

## ID types

All entity IDs are `NewType` wrappers. UUID-based IDs appear as `Utf8` strings in
Polars DataFrames; conversion happens at the store boundary.

```python
from typing import NewType
from uuid import UUID

StationId = NewType("StationId", UUID)
BasinId = NewType("BasinId", UUID)
ForecastId = NewType("ForecastId", UUID)
HindcastForecastId = NewType("HindcastForecastId", UUID)
ArtifactId = NewType("ArtifactId", UUID)
AlertId = NewType("AlertId", UUID)
RatingCurveId = NewType("RatingCurveId", UUID)
ObservationId = NewType("ObservationId", UUID)
ObservationVersionId = NewType("ObservationVersionId", UUID)  # v1 — Plan 035 Task 3
FormulaId = NewType("FormulaId", UUID)  # implemented Plan 015 calculated-station formula row
ForecastAdjustmentId = NewType("ForecastAdjustmentId", UUID)
UserId = NewType("UserId", UUID)
AccessTokenId = NewType("AccessTokenId", UUID)
RefreshTokenId = NewType("RefreshTokenId", UUID)

# ModelId wraps str, not UUID — entry point name is the stable TEXT PK
ModelId = NewType("ModelId", str)
StationGroupId = NewType("StationGroupId", UUID)
ForeignForecastId = NewType("ForeignForecastId", UUID)
HistoricalForcingId = NewType("HistoricalForcingId", UUID)

# PackageId wraps str, not UUID — the producer-declared basin/static package
# identifier (manifest.json "package_id"), v1 — Plan 120 Task 0A
PackageId = NewType("PackageId", str)
BasinVersionId = NewType("BasinVersionId", UUID)  # v1 — Plan 120 Task 0A

# TenantId — Plan 147 Slice A (v1.0 tenant-model foundation, live in v0
# already). Canonical on stations.tenant_id (R4 LOCKED).
TenantId = NewType("TenantId", UUID)

# pipeline_health and audit_log use BIGSERIAL PK — append-only, never
# referenced by ID from other tables. No NewType wrapper.
```

Module: `types/ids.py`

---

## BAFU discharge unit boundary (D1 build; not activated)

`adapters/bafu_discharge_units.py` parses finite source literals and converts typed
`SourceDischargeValue` to `CanonicalDischargeValue` exactly once. Litres/second use
`value / 1000.0`; cubic metres/second use identity. Negative values remain for QC;
signed zero is normalized and numeric wrappers store floats. Nonzero literals or
conversions that underflow to zero are rejected/quarantined, not recorded as zero.
Canonical replay is not a source-native input.

`config/bafu_units.py::parse_bafu_unit_registry(raw)` validates an explicit,
versioned LINDAS FOEN hydro discharge registry and returns frozen domain types in
`types/bafu_unit_registry.py`. Rules bind river/lake kind and four-digit gauge code
to a unit, evidence reference/hash, verification time, half-open measurement-time
validity, and refresh due time. An omitted validity end is open-ended. All internal
timestamps are aware UTC. The boundary rejects extra fields (including `isLiter`),
foreign sources/parameters, invalid units, missing evidence and duplicate rule IDs.
Policy timestamps must be explicit-offset ISO text, never numeric epochs. The registry
computes a canonical SHA-256 over its version and sorted complete rule declarations.

`BafuUnitRegistry.resolve(key, measurement_time, *, now)` returns either
`ResolvedBafuUnit(rule, refresh)` or `UnresolvedBafuUnit(reason)`. Missing rules,
out-of-interval measurements, not-yet-verified evidence and overlapping applicable
rules have distinct unresolved reasons. Overlap never selects a winner by order,
even when units agree. Other gauges remain independently resolvable. Refresh due
is an explicit warning state, not evidence expiry or fleet-wide withholding.

`adapters/bafu_discharge_capture.py::capture_bafu_discharge` retains every original
numeric/time literal plus the supplied source-payload SHA-256. Equivalent numeric
spellings collapse by parsed float semantics; disagreeing values are quarantined,
never last-wins. Equivalent aware time spellings resolve to the same instant;
missing, invalid or conflicting times produce quarantine with no invented timestamp.
Unknown/conflicting/out-of-interval unit evidence also produces quarantine. A
normalized capture derives its canonical value through the shared domain normalizer,
checks measurement-time validity, binds its source key to the resolved rule, and
checks every retained numeric/time literal against its normalized result using shared
parsers. Malformed-original quarantine remains representable; time-failure quarantine
cannot invent a parsed time.
These immutable results are in-memory capture decisions, not proof of durable
quarantine. `StationFetchOutcome.source_captures` defaults to empty for existing
adapters; its `parameter_diagnostics` derives discharge failures from captures
without changing the station-level failure/observation invariant.
`HydroScraperBatchResult.captured_outcomes` retains station binding and includes
quarantine-only outcomes even when `observations` is empty. Usable other parameters
can coexist with a discharge diagnostic. Failed outcomes cannot carry normalized
captures, and capture-bearing outcomes must match canonical discharge observations.
Atomic persistence and development-deployment wiring are still required.

`types/bafu_capture_batch.py::BafuStationCaptureBatch` binds an injected retry ID
to tenant/station/source identity, capture time, an immutable registry, canonical
observations and source captures. Registry version/hash are derived properties, not
caller-supplied claims. Each normalized result must match resolution by that registry. Its SHA-256 input digest uses sorted-key compact
ASCII JSON (schema version 1), UTC ISO timestamps, UUID strings and enum values.
The retry ID itself is excluded; all input/provenance fields are included. Exact
duplicate rows/captures collapse; conflicting persistence keys are rejected.
Observation order does not affect the digest. Each normalized discharge capture
must have exactly its canonical observation, and vice versa; quarantine-only
batches remain valid. Incoming delivery IDs are forbidden; the writer must still
reject collisions with existing delivery-owned rows. Source binding, measured-source
scope, finite values and UTC
observation times are checked before persistence. Database binding validation,
receipt reconciliation and serialized current-state comparisons remain the writer's
responsibility: this digest alone does not establish cross-run revision identity.

`store/bafu_batch_journal.py::PgBafuBatchJournal.admit(batch)` returns typed
`BafuBatchAdmission` decisions: admitted, retry, or superseded. The factory must
supply a real non-AUTOCOMMIT psycopg transaction at READ COMMITTED isolation. The method locks the batch ID,
then sorted/deduplicated SHA-256-derived signed 64-bit station/natural-key advisory
locks, validates persisted tenant/network/code/kind under a station row lock, and
records or reconciles admission. A changed digest for an existing ID is an integrity
error. A later admission makes an older batch reconcile-only, even without a final
receipt. Different batch IDs with equal or older receive times are rejected without
advancing admission order. Committed receipt/value writing is not implemented yet.

The operational `HydroScraperAdapter` has an opt-in `unit_registry` plus injected
`clock` path. It hashes the received HTTP body, records one shared capture time,
normalizes discharge only, and retains usable water level/temperature when discharge
is quarantined. Conflicting subject times suppress all canonical parameters. A
malformed other parameter retains discharge evidence as subject-malformed quarantine
rather than dropping it. The existing station-level failure invariant stays intact.
Production constructors are not switched yet: no registry is implicitly installed,
and this path must not be activated without the audited writer and read guards.
Collector and canonical replay paths remain unchanged.

`store/bafu_unit_read_filter.py::trusted_unit_predicate(observations)` expresses
additive holds and named subrange releases in one correlated SQL statement. It is
not yet wired into observation readers. Empty hold tables preserve legacy visibility;
manual imports and other parameters do not match discharge/measured holds. No result
cache or application-side read/filter race is introduced by the predicate.

These primitives are not wired to production ingestion or readers yet. No production rules
are seeded. Published LINDAS m³/s metadata conflicts with five station displays;
registry activation requires the separate reviewed source-contract decision.
Legacy eligibility is not changed by introducing these types.

---

## UtcDatetime

```python
from datetime import datetime, timezone
from typing import NewType

UtcDatetime = NewType("UtcDatetime", datetime)

def ensure_utc(dt: datetime) -> UtcDatetime:
    """Convert a timezone-aware datetime to UTC. Reject naive datetimes."""
    if dt.tzinfo is None:
        raise ValueError(f"Naive datetime not allowed: {dt!r}")
    return UtcDatetime(dt.astimezone(timezone.utc))
```

Module: `types/datetime.py`

---

## Enums

Defined in `types/enums.py`. Values match the DB convention (lowercase `.value`).
See `docs/conventions.md` enum master list for the authoritative value strings.

```python
from enum import Enum

class QcStatus(Enum):
    RAW = "raw"
    QC_PASSED = "qc_passed"
    QC_FAILED = "qc_failed"
    QC_SUSPECT = "qc_suspect"
    MISSING = "missing"
    QC_UNCHECKED = "qc_unchecked"   # Plan 272: no rule was selected for the
                                    # group, so nothing ran — or (Plan 323 T4)
                                    # rules were selected but none could judge
                                    # this reading. Distinct from QC_PASSED (a
                                    # rule judged it, found nothing) and from
                                    # RAW (QC has not been attempted).
                                    # Plan 317: NOT terminal — the ingest QC
                                    # step picks up {RAW, QC_UNCHECKED}, so a
                                    # row stored unchecked is re-judged once a
                                    # later window holds enough context.

class ForecastStatus(Enum):
    RAW = "raw"
    REVIEWED = "reviewed"
    PUBLISHED = "published"
    # Plan 328 T1 — replaced by a later forecast under the same natural key.
    # Kept on record with its values and evidence; excluded from every CURRENT
    # read, still reachable by id. Makes `uq_forecasts_station_model_issued_param`'s
    # `status <> 'superseded'` predicate reachable (migration 0058).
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
    STATION = "station"        # one artifact per (station, model) — conceptual models
    GROUP = "group"            # one artifact per (station_group, model) — ML models
    VIRTUAL = "virtual"        # sentinel combination models (_pooled, _bma, _consensus) — no real artifact

class ModelArtifactStatus(Enum):
    TRAINING = "training"
    PENDING_APPROVAL = "pending_approval"  # v1 — approval gate deferred
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"                  # v1 — approval gate deferred
    # v0: only ACTIVE and SUPERSEDED are used (auto-promote, no approval gate).
    # TRAINING is transient during training flow. PENDING_APPROVAL and REJECTED
    # require the approval gate (v1). See v0-scope.md §A7.

class ForcingType(Enum):
    NWP_ARCHIVE = "nwp_archive"
    REANALYSIS = "reanalysis"

class SkillSource(Enum):
    HINDCAST_NWP_ARCHIVE = "hindcast_nwp_archive"
    HINDCAST_REANALYSIS = "hindcast_reanalysis"
    OPERATIONAL = "operational"
    TRANSFER_VALIDATION = "transfer_validation"  # pre-trained model on untrained station (Flow 5 step 5.11 branch A)

class FlowRegime(Enum):
    LOW = "low"
    HIGH = "high"
    FLOOD = "flood"

class SpatialRepresentation(Enum):
    POINT = "point"
    BASIN_AVERAGE = "basin_average"
    ELEVATION_BAND = "elevation_band"
    GRIDDED = "gridded"

class ThresholdSource(Enum):
    AUTHORITY = "authority"
    INFERRED = "inferred"

class ThresholdDirection(Enum):
    ABOVE = "above"  # alert when value > threshold (flood)
    BELOW = "below"  # alert when value < threshold (low-flow)

class ModelCombinationStrategy(Enum):
    PRIMARY = "primary"      # highest-priority model only
    POOLED = "pooled"        # grand ensemble from all models
    BMA = "bma"              # Bayesian Model Averaging (skill-weighted)
    CONSENSUS = "consensus"  # per-model threshold check, then vote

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
    # Semi-open: the DB column is TEXT with no CHECK constraint. Deployments may
    # register parameters with domains not in this enum — the system accepts them
    # but logs a structured warning (known_domain=false). This enum defines the
    # "known" set for which downstream behavior (thresholds, alerting, skill
    # computation) has been validated.

class AggregationMethod(Enum):
    SUM = "sum"
    MEAN = "mean"
    MAX = "max"  # Plan 228 review fixer round — an FI model may legally declare MAX; see `ModelDataRequirements.declared_aggregations` below. Not a valid `parameters.aggregation_method` DB value (conventions.md's master list) — in-memory only.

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
    # NOTE: types/enums.py additionally carries FORECAST_STATION_DARK,
    # ALERT_SUPPRESSED_FALLBACK, PRIORITY_MIGRATION_AUDIT,
    # CLIMATOLOGY_THRESHOLD_REVIEW, BAFU_FORECAST_FRESHNESS (pre-existing doc
    # drift, not introduced here).
    WEATHER_HISTORY_INGEST = "weather_history_ingest"
        # Plan 115b4 §6A — ingest_weather_history_flow's health-by-EFFECT
        # check (§6B): CRITICAL when zero stations are bound, or when EVERY
        # source this run targeted shows a NON-ADVANCING MAX(valid_time) —
        # snapshotted via fetch_latest_valid_time BEFORE the fetch/store step
        # and compared against the same snapshot taken AFTER (never
        # rows_stored, and never a single post-run "does a row exist" check,
        # which is trivially true once the rolling window has ever been
        # populated by a PRIOR run and is blind to a stuck duplicate
        # re-fetch). OK when at least one targeted source advances.
    BAFU_OBSERVATION_FRESHNESS = "bafu_observation_freshness"
        # Plan 136 — collect-bafu-observations heartbeat. NETWORK-level
        # freshness (newest measurement_time across all archived gauges),
        # never a per-gauge minimum (a dead gauge can sit in the LINDAS graph
        # for >1 year). OK = a non-empty successful whole-graph fetch whose
        # network-newest measurement_time is within the freshness threshold
        # (~3h). CRITICAL = an empty response, an HTTP/parse/schema-drift
        # error, a truncated fetch (len(bindings) >= LIMIT), OR a non-empty
        # fetch whose network-newest measurement_time is stale (a frozen
        # feed; this path still archives and does not re-raise). WARNING (a
        # future fresh-fraction-below-threshold degradation signal) is
        # reserved but not emitted in this first cut.
    OBSERVATION_INGEST_FETCH = "observation_ingest_fetch"
        # Plan 175 D8/T3 — ingest_observations_flow's per-station FETCH
        # outcome, written IMMEDIATELY after fetch reconciliation (before
        # store/QC) so a later storage/QC failure can never suppress this
        # signal. Deliberately distinct from BAFU_OBSERVATION_FRESHNESS (the
        # quarantined Plan 136 archive collector's own heartbeat, which the
        # watchdog queries) and from OBSERVATION_FRESHNESS (per-station
        # staleness) — reusing either would contaminate a check the watchdog
        # already reads. Locked `detail` keys: `stations_polled`,
        # `stations_fetch_failed`, `failure_counts_by_cause` (a dict keyed by
        # `FetchOutcomeCause.value`), `failed_station_ids` (sorted str list).
        # OK when nothing failed; CRITICAL when every polled station failed;
        # WARNING otherwise (an absolute-count rule, not a percentage — see
        # Plan 175 § Residual forks #2 for why a percentage threshold is
        # noise at a handful of stations). No watchdog probe wired yet
        # (Plan 175 § Residual forks #1) — visible today only via
        # `/api/v1/health/detail` and the dashboard.
    OBSERVATION_QC_UNCHECKED = "observation_qc_unchecked"
        # Plan 318 T1 — written by ingest_observations_flow only when a QC group
        # resolved ZERO rules, so its readings were stored QC_UNCHECKED (Plan
        # 272). A presence record, not a per-run heartbeat: the watchdog probes
        # the latest record of this type (Plan 318 T2). Locked `detail` keys:
        # `zero_rule_groups` (station_id, parameter, inferred_time_step_seconds,
        # reason), `groups_affected`, `observations_unchecked`,
        # `observations_passed`, `observations_failed`, `observations_suspect`,
        # `observations_rechecked`, `observations_newly_checked`.
    OBSERVATION_QC_THRESHOLD_CONFIG = "observation_qc_threshold_config"
        # Plan 269: a rejected or not-applicable station QC threshold declaration.
        # WARNING records are written by scheduled ingest, including on no-data
        # runs; pending networks and onboarding stations are INFO logs only.
        # The watchdog does not yet probe this type.
    OBSERVATION_QC_UNJUDGED = "observation_qc_unjudged"
        # Plan 323 T4 (D5) — written by ingest_observations_flow only when a
        # group SELECTED rules but had pending readings no rule could judge
        # (datum-less water level with no neighbour, above all); the readings
        # are stored QC_UNCHECKED. A separate type from the zero-rule record so
        # the watchdog — which probes only the latest OBSERVATION_QC_UNCHECKED
        # record — neither alarms on it nor lets it mask a real alarm. Locked
        # `detail` keys: `reason` ("no_check_could_run"), `unjudged_groups`
        # (station_id, parameter, inferred_time_step_seconds, observation_ids —
        # ids as strings), `groups_affected`, `observations_unjudged`. A reading
        # is re-reported on every run while it stays in the window: count
        # distinct ids, never records. Rollback: delete these rows first — the
        # store parses `check_type` into this enum.
    SHADOW_ISSUE = "shadow_issue"
        # Plan 805 A5b — one record per all-shadow forecast run and shadow
        # GROUP model, written through `pipeline_health_store` (never the
        # daily heartbeat writer). `subject` = model id, `cycle_time` = the
        # nominal issue (= the forecasts' `issued_at`). `detail` is keyed by
        # station code, one entry per expected member (operational members of
        # the model's ACTIVE groups): `{"reason", "detail", "icon_filled_days",
        # "discharge_missing_days", "discharge_missing_bins",
        # "discharge_imported_hours"}` (the last three: Plan 805 A10b, null
        # when unknown; a record without them still reads; Plan 805 A10f adds
        # "degraded_input" (bool) and "degraded_newest" ("none" | "newest_bin" |
        # "newest_day" | "newest_bin_and_day"), null on a failed gauge or an older record)
        # with `reason` = `ok`, a `GroupMemberInputReason` value, `model_failure`,
        # `model_dropped`, `qc_rejected` or `nwp_fetch_failed` (written before
        # the NWP-abort raise), `detail` = the input category or null. OK iff
        # every expected member stored a forecast, else WARNING. A rerun of an
        # issue writes another record: readers take the latest per cycle_time.
        # Rollback: delete these rows first.
    BAFU_HOURLY_GAP_FILL = "bafu_hourly_gap_fill"
        # Plan 805 A10c — one record per run of the `fill-bafu-hourly-gaps`
        # flow (dry runs too; `detail.mode` says which). `subject` = the station
        # group name. `detail`: `mode`, `outcome`, `until`, `filled`, `flagged`,
        # `unchecked`, `flagged_share`, `above_flagged_threshold`, `files_sha256`,
        # `months_unpublished`, and `gauges` keyed by station code (`status`,
        # `holes`, `filled`, `still_missing`, `flagged`, `unchecked`, `unjudged`,
        # `flagged_by_rule`: flagged hours by QC rule_id, `first_live`: the first live row
        # found from `since`). A failed run (unreadable
        # file, store UPDATE, QC that did not settle) writes a CRITICAL record with
        # `error` and `committed_gauges` only.

class FetchOutcomeCause(Enum):
    # Per-station observation fetch failure taxonomy (Plans 175/300).
    # Adapters implementing `fetch_observations_batch` (see
    # `StationDataSource` below) reports on `StationFetchOutcome.
    # failure_cause`. `NO_DATA` and `MALFORMED_RESPONSE` are deliberately
    # split: the pre-Plan-175 `_parse_bindings` collapsed a bad timestamp and
    # a legitimately-empty response into the same `[]`.
    RATE_LIMITED = "rate_limited"       # 429; BAFU retries via its limiter, DHM reports immediately
    HTTP_STATUS_ERROR = "http_status_error"  # any other non-2xx, carries the status code in failure_detail
    TRANSPORT_ERROR = "transport_error"  # request failed; retries are source-specific
    MALFORMED_RESPONSE = "malformed_response"  # invalid readings/envelope or incomplete DHM pagination
    NO_DATA = "no_data"                 # BAFU snapshot has no usable bindings; DHM empty windows are clean
    CONFIGURATION_ERROR = "configuration_error"  # supported DHM gauge lacks valid binding/level metadata
    RESOURCE_LIMIT = "resource_limit"  # operator bound, not a provider fault
    BATCH_ABORTED = "batch_aborted"  # not attempted after batch stop/preflight rejection

class NotificationChannel(Enum):
    EMAIL = "email"
    SMS = "sms"
    WEBHOOK = "webhook"

class StationStatus(Enum):
    ONBOARDING = "onboarding"
    OPERATIONAL = "operational"
    SUSPENDED = "suspended"
    DECOMMISSIONED = "decommissioned"

class WaterLevelGaugeType(Enum):  # Plan 540 M2; stations.water_level_gauge_type (CHECK on both values)
    STAFF_OR_PRESSURE = "staff_or_pressure"   # reading = height above the gauge zero
    BRIDGE_SENSOR = "bridge_sensor"           # radar/ultrasonic; reading = distance down to water


class GaugingStatus(Enum):
    GAUGED = "gauged"
    UNGAUGED = "ungauged"
    CALCULATED = "calculated"

class ObservationSource(Enum):
    MEASURED = "measured"                          # direct sensor reading
    RATING_CURVE_DERIVED = "rating_curve_derived"  # derived via rating curve conversion (Flow 2 step 2.5)
    COMPONENT_DERIVED = "component_derived"         # implemented calculated-station formulas (Plan 015)
    MANUAL_IMPORT = "manual_import"                # CSV upload (Flow 12 Branch B, Flow 5 step 5.4)

class AuditActorType(Enum):
    USER = "user"
    API_KEY = "api_key"
    SYSTEM = "system"

class AccessTokenRole(Enum):    # Plan 147 Slice C + Plan 401 D1: v1.0 headless HTTP role model — 3 roles, all GET-only
    CONSUMER = "consumer"       # read, station-scoped (mode per ScopeMode — Plan 215 D2.1)
    REVIEWER = "reviewer"       # read, scoped exactly like a consumer + the REVIEW routes (Plan 401)
    ADMIN = "admin"             # read, unscoped + CLI token/tenant management

class ScopeMode(Enum):          # Plan 215 D2.1: how a consumer or reviewer token's station_ids is resolved
    STATIONS = "stations"       # default — reads the access_token_stations join
    TENANT = "tenant"           # derived at load time from stations.tenant_id; admin can never use this

class AuditEventType(Enum):     # Plan 147 Slice B: promoted from design-intent to runtime
    LOGIN = "login"
    LOGOUT = "logout"
    LOGIN_FAILED = "login_failed"
    PASSWORD_CHANGED = "password_changed"
    USER_CREATED = "user_created"
    USER_DEACTIVATED = "user_deactivated"
    API_KEY_CREATED = "api_key_created"
    API_KEY_REVOKED = "api_key_revoked"
    API_KEY_SCOPE_CHANGED = "api_key_scope_changed"  # additive (Plan 215 T1/T6)
    API_KEY_REQUEST = "api_key_request"
    FORECAST_STATUS_CHANGE = "forecast_status_change"
    FORECAST_ADJUSTED = "forecast_adjusted"
    MODEL_PROMOTED = "model_promoted"
    MODEL_REJECTED = "model_rejected"
    STATION_STATUS_CHANGE = "station_status_change"
    OBSERVATION_REPROCESSED = "observation_reprocessed"
    STATION_ONBOARDED = "station_onboarded"     # additive (Plan 147 Slice B)
    MODEL_ASSIGNED = "model_assigned"           # additive (Plan 147 Slice B)
    DELIVERY_IMPORTED = "delivery_imported"     # additive (Plan 510 T2)
    OBSERVATIONS_LOADED = "observations_loaded" # additive (Plan 540 M3a)
    RATING_CURVE_STORED = "rating_curve_stored" # additive (Plan 540 M3c)
    THRESHOLDS_IMPORTED = "thresholds_imported"  # authoritative threshold import (#630)
    SKILL_COMPARISON_PUBLISHED = "skill_comparison_published"  # paired Nepal generations
    LEVEL_CORRECTION_ADDED = "level_correction_added"  # Plan 545 M1, operator CLI
    LEVEL_CORRECTION_ENDED = "level_correction_ended"  # Plan 545 M1, operator CLI
    GAUGE_ZERO_POINT_SET = "gauge_zero_point_set"  # gauge-link M2a, operator CLI
    OPERATIONAL_WEATHER_REFRESH = "operational_weather_refresh"  # cache tenant rejection
    STATION_INGEST_PAUSE_CHANGED = "station_ingest_pause_changed"  # #501 ingest switch
    STATION_TARGETS_DECLARED = "station_targets_declared"  # onboarding-targets plan T1
    STATION_WEATHER_SOURCE_BOUND = "station_weather_source_bound"  # onboarding-targets plan T5
    FINE_TUNING_STARTED = "fine_tuning_started"  # resolved fit request and source evidence
    FINE_TUNING_RECEIPT = "fine_tuning_receipt"  # inactive candidate / evaluation evidence
    FINE_TUNING_DECISION = "fine_tuning_decision"  # reviewed digest, operator and reason
    STATION_GROUP_CREATED = "station_group_created"  # additive (Plan 262 T3a)
    HUMAN_IDENTITY_LINKED = "human_identity_linked"  # additive (Plan 341 T1)
    HUMAN_GRANT_CHANGED = "human_grant_changed"      # additive (Plan 341 T1)

class StationOwnership(Enum):
    OWN = "own"
    FOREIGN = "foreign"

class ForeignForecastStatus(Enum):
    PUBLISHED = "published"

class NwpCycleSource(Enum):
    PRIMARY = "primary"          # snapped operational cycle, published
    FALLBACK = "fallback"        # adapter walked back >=1 cycle step
    RUNOFF_ONLY = "runoff_only"  # no NWP forcing (weather forecast disabled)

class WeatherSourceStatus(Enum):
    ACTIVE = "active"
    INACTIVE = "inactive"

class WeatherSourceRole(Enum):
    FORECAST = "forecast"      # operational NWP forecast binding
    REANALYSIS = "reanalysis"  # historical forcing binding

class SkillFreshness(Enum):
    CURRENT = "current"
    STALE = "stale"

class ModelAssignmentStatus(Enum):
    ACTIVE = "active"
    INACTIVE = "inactive"

class ForcingProvenance(Enum):
    NWP_DIRECT = "nwp_direct"                          # direct NWP model output
    OBSERVED = "observed"                                # from station observations
    INTERPOLATED = "interpolated"                        # temporal interpolation between known values
    GAP_FILLED_CLIMATOLOGY = "gap_filled_climatology"    # filled from climatological mean
    GAP_FILLED_PERSISTENCE = "gap_filled_persistence"    # filled with last known value
    REANALYSIS = "reanalysis"                            # from reanalysis product (v1: ERA5-Land)
    DERIVED = "derived"                                  # computed from other parameters
    UNKNOWN = "unknown"                                  # provenance not tracked (legacy data)

class OnboardingOutcome(Enum):                           # in-memory only, no DB column
    PROMOTED = "promoted"
    GATE_REJECTED = "gate_rejected"
    SKIPPED_COMPAT = "skipped_compat"
    SKIPPED_NO_DATA = "skipped_no_data"
    SKIPPED_INSUFFICIENT_EVAL = "skipped_insufficient_eval"  # zero strata with >= min_skill_samples valid pairs
    FAILED_SMOKE_TEST = "failed_smoke_test"              # model raised exception on random-data predict() call
    FAILED_TRAINING = "failed_training"
    FAILED_HINDCAST = "failed_hindcast"
    FAILED_SKILL = "failed_skill"
    FAILED_ASSIGNMENT = "failed_assignment"
```

---

## Enums — v1 / deferred (not implemented in v0)

These enums appear in v1 design but are not implemented in `src/sapphire_flow/types/enums.py`.
Deferred per `docs/v0-scope.md:464` (UserRole, AdjustmentType, Calendar) and by lack of consumer infrastructure (DlqResolution). Implementers must not import them from `sapphire_flow.types.enums` — the symbols do not exist at runtime. (`AuditEventType` was deferred here too, but Plan 147 Slice B promoted it to runtime — see the enums section above.)

```python
class DlqResolution(Enum):
    REPLAYED = "replayed"
    DISCARDED = "discarded"

class AdjustmentType(Enum):
    SHIFT = "shift"
    SCALE = "scale"
    CAP = "cap"
    FLOOR = "floor"

class Calendar(Enum):
    GREGORIAN = "gregorian"
    BIKRAM_SAMBAT = "bikram_sambat"

class UserRole(Enum):
    ORG_ADMIN = "org_admin"
    IT_ADMIN = "it_admin"
    MODEL_ADMIN = "model_admin"
    FORECASTER = "forecaster"

```

`AuditEventType` was previously listed here as design-intent only; Plan 147 Slice B promoted it
to `types/enums.py` (see the runtime enums section above) — it is no longer deferred.

---

## Type aliases

```python
from typing import Literal

ForecastParameter = Literal["discharge", "water_level"]
```

Module: `types/domain.py`

---

## Domain value types

### GeoCoord

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class GeoCoord:
    lon: float
    lat: float
    altitude_masl: float | None = None      # meters above mean sea level; None if unknown

    def __post_init__(self) -> None:
        if not (-180.0 <= self.lon <= 180.0):
            raise ValueError(f"longitude {self.lon} out of range [-180, 180]")
        if not (-90.0 <= self.lat <= 90.0):
            raise ValueError(f"latitude {self.lat} out of range [-90, 90]")
```

### ParameterDefinition

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class ParameterDefinition:
    name: str                              # canonical name (TEXT PK)
    display_name: str
    display_name_short: str | None = None  # Optional trimmed label, 1–32 characters
    unit: str
    parameter_domain: ParameterDomain
    aggregation_method: AggregationMethod
    created_at: UtcDatetime
```

Module: `types/domain.py`

### DangerLevelDefinition

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class DangerLevelDefinition:
    name: str
    display_order: int
    trigger_probability: float
    resolve_probability: float
    min_trigger_duration: timedelta  # time-based, schedule-independent
    min_resolve_duration: timedelta  # time-based, schedule-independent
    direction: ThresholdDirection = ThresholdDirection.ABOVE    # ABOVE = flood, BELOW = low-flow

    # Time-based duration is schedule-independent — works correctly for both
    # 30-min observation cycles and 6-hourly forecast cycles without reconfiguration.

    def __post_init__(self) -> None:
        if not (0.0 < self.trigger_probability <= 1.0):
            raise ValueError(f"trigger_probability must be in (0, 1], got {self.trigger_probability}")
        if not (0.0 < self.resolve_probability < self.trigger_probability):
            raise ValueError(
                f"resolve_probability must be in (0, trigger_probability), "
                f"got {self.resolve_probability} >= {self.trigger_probability}"
            )
        if self.min_trigger_duration < timedelta(0):
            raise ValueError(f"min_trigger_duration must be >= 0, got {self.min_trigger_duration}")
        if self.min_resolve_duration < timedelta(0):
            raise ValueError(f"min_resolve_duration must be >= 0, got {self.min_resolve_duration}")
```

### StationThreshold

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class StationThreshold:
    station_id: StationId
    danger_level: str          # references DangerLevelDefinition.name
    parameter: Literal["discharge", "water_level"]
    value: float               # threshold value in parameter units
    source: ThresholdSource
    created_at: UtcDatetime
    updated_at: UtcDatetime
```

### QcFlag

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class QcFlag:
    rule_id: str               # e.g. "range_check", "rate_of_change"
    rule_version: str          # e.g. "1.0.0"
    status: QcStatus           # QC_PASSED, QC_SUSPECT, or QC_FAILED — never RAW
    detail: str | None = None

    def __post_init__(self) -> None:
        if self.status == QcStatus.RAW:
            raise ValueError("QcFlag.status cannot be RAW — RAW means QC has not run")
        if self.status == QcStatus.MISSING:
            raise ValueError("QcFlag.status cannot be MISSING — MISSING is set directly on observations, not by QC rules")


def aggregate_qc_status(flags: list[QcFlag]) -> QcStatus:
    """Derive aggregate QC status from individual flags.

    Ordering: QC_FAILED > QC_SUSPECT > QC_PASSED.
    Empty flags list after QC completes → QC_PASSED — but ONLY when a rule
    actually judged the reading. Plan 272: the ingest flow resolves that with
    resolve_selection() first and stores QC_UNCHECKED for a group that
    selected zero rules; Plan 323 T4: and for a reading no selected rule could
    judge (Stage1QualityChecker.check_with_coverage's `judged` set), rather
    than calling this function at all.
    """
    if not flags:
        return QcStatus.QC_PASSED
    severity = {QcStatus.QC_PASSED: 0, QcStatus.QC_SUSPECT: 1, QcStatus.QC_FAILED: 2}
    worst = max(flags, key=lambda f: severity[f.status])
    return worst.status
```

### InputQualityLevel, InputQualityCategory, InputQualityFlag

```python
class InputQualityLevel(Enum):
    FULL = "full"
    PARTIAL = "partial"
    DEGRADED = "degraded"

class InputQualityCategory(Enum):
    OBSERVATION = "observation"
    NWP = "nwp"
    WARM_UP = "warm_up"
    FORCING = "forcing"        # Plan 239 T1b: gaps in the model's PAST forcing history
```

`FORCING` labels a gap in the past-forcing series a model declares. It is a
LABEL, never a refusal (owner decision 2026-09-08): the forecast is still
produced. WHERE the gap sits decides severity — a gap inside the most recent
`input_quality.forcing_recent_steps` buckets is `DEGRADED`, because the model
leans on recent conditions; an older gap is `PARTIAL`. Each declared series is
judged on its OWN declared lookback, not on the collapsed maximum.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class InputQualityFlag:
    category: InputQualityCategory
    level: InputQualityLevel      # PARTIAL or DEGRADED (never FULL — FULL flags are not emitted)
    detail: str
```

### ObservationQcCoverage (Plan 316 T2)

```python
class ObservationQcCoverage(Enum):
    ALL_CHECKED = "all_checked"
    CONTAINS_UNCHECKED = "contains_unchecked"
```

Plan 272 D5's consumer split, made expressible. The two **model-input** reads
(`services/operational_inputs.py`, `services/track_assembly.py`) accept
`MODEL_INPUT_QC_STATUSES = {QC_PASSED, QC_UNCHECKED}`; each classifies the rows it
accepted **before** the dataframe conversion, which keeps no QC column, and carries the
verdict on `OperationalInputMetadata` / `ReadyContext` → `ModelRunContext`.
`assess_input_quality` turns `CONTAINS_UNCHECKED` into an
`InputQualityFlag(category=OBSERVATION, level=DEGRADED, detail=…)`, so a forecast that
ran on unexamined readings says so instead of looking clean.

Both modules also run their **freshness probe** on the same two statuses, but the
coverage is taken from the model-input rows only — D5: *"staleness probe; does not by
itself degrade"*.

⛔ Every other consumer keeps excluding `QC_UNCHECKED`: alerting, skill, training,
hindcast (including its in-memory re-filter), onboarding's three reads, the forecast-lab
source, the published observed series (`api/routes/stations.py`), and calculated-station
derivation (`services/component_derivation.py::_USABLE_STATUSES` — 272 records the
resulting darkness as an **accepted exception**, not an oversight). The inventory is
asserted in `tests/unit/services/test_unchecked_observation_policy.py`.

```python
def aggregate_input_quality(flags: list[InputQualityFlag]) -> InputQualityLevel:
    """Derive aggregate InputQualityLevel from individual flags.

    Ordering: DEGRADED > PARTIAL > FULL.
    Empty flags list → FULL.
    """
    ...
```

Module: `types/domain.py`

### QcRuleParams

Per-rule threshold parameters. Each rule has a set of thresholds that may vary by
parameter and time step. The time-step dimension allows the same QC service to handle
both 10-minute operational data and daily historical data with appropriate thresholds.

```python
from datetime import timedelta

@dataclass(frozen=True, kw_only=True, slots=True)
class QcRuleParams:
    rule_id: QcRuleId              # Literal["range_check", "rate_of_change", "spike", "gross_outlier", "frozen_sensor"]
    rule_version: str              # e.g. "1.0.0"
    parameter: str                 # canonical parameter name (e.g. "discharge", "water_level")
    time_step: timedelta           # observation time step these thresholds apply to
    thresholds: dict[str, float]   # rule-specific thresholds, e.g. {"value_min": 0, "value_max": 5000}
    network: str | None = None     # None is generic; an exact network rule takes precedence
```

**Threshold keys by rule**:
- `range_check`: `value_min`, `value_max`
- `rate_of_change`: `max_rate` (units per second)
- `frozen_sensor`: `tolerance`, `min_consecutive` (int stored as float), `exclude_at_or_below`
  (optional — a value at or below it never starts or extends a frozen run, e.g. `0.0` so
  precipitation's dry spells are not flagged; absent ⇒ every value is eligible, today's behaviour)
- `spike`: `tolerance` or `max_delta` (absolute difference; the checker prefers
  `max_delta` when both are present)
- `gross_outlier`: `k_sigma`

### QcRuleSet

A versioned collection of QC rules for a deployment. Loaded from the shared base
`config.toml` `[qc_rules]` section (see `config-reference.toml`). QC overlays are
rejected; rule changes are made through reviewed base-config changes and rule versions.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class QcRuleSet:
    version: str                           # ruleset version (e.g. "1.0.0")
    rules: tuple[QcRuleParams, ...]        # all rules for all parameters and time steps

    def rules_for(
        self, parameter: str, time_step: timedelta, *, network: str | None = None
    ) -> tuple[QcRuleParams, ...]:
        """Select exact-network rules per rule key, falling back to generic rules."""
        ...
```

### StationQcOverride

Per-station override of the network-selected observation QC rule. Omitted threshold
keys inherit from that rule. Plan 269 loads declarations from the shared base `config.toml`
as `[[onboarding.station_qc_thresholds]]`; overlays cannot replace these blocks or
`qc_pending_networks`. Every block names `tenant_code`, `code`, `network`, `rule_id`,
`parameter`, `time_step_seconds` and a threshold table. Omit a threshold key to
inherit it (TOML has no null). Resolution matches the station in the declared
tenant, then the selected network rule, then validates the merged thresholds.
The scheduled ingest path supplies the resulting overrides to the checker;
station onboarding still supplies an empty list. A water-level threshold uses
the datum-shifted gauge-relative frame. A future v1 table and change history
remain unowned.

The edit-time command is `uv run python scripts/onboard.py --validate-config
config.toml`. It requires an explicit file with both `[onboarding]` and
`[qc_rules]`, refuses an active overlay, reads the registry without writing,
and rejects unknown stations unless `--allow-unonboarded-network NETWORK`
explicitly waives an entirely unonboarded network. A valid declaration does
not prove the adapter will deliver that parameter; scheduled QC applies it
only when that series arrives. Plan 268's DHM discharge import has its own
full-series QC pass because scheduled DHM ingest delivers water level only.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class StationQcOverride:
    station_id: StationId
    rule_id: str
    parameter: str
    time_step: timedelta
    thresholds: dict[str, float | None]    # None = inherit deployment default
```

### ForecastQcRuleParams

Per-rule threshold parameters for forecast output QC. Parallel to `QcRuleParams` for observation
QC, but operates on ensemble forecasts rather than individual observations.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class ForecastQcRuleParams:
    rule_id: ForecastQcRuleId      # Literal["negative_value", "range_check", "flat_ensemble", "ensemble_spread", "climatology_outlier", "temporal_consistency", "quantile_crossing"]
    rule_version: str
    parameter: str                 # "discharge" or "water_level"
    time_step: timedelta
    thresholds: dict[str, float]
```

**Threshold keys by rule**:
- `negative_value`: `value_min`
- `range_check`: `value_min`, `value_max`
- `flat_ensemble`: `tolerance`
- `ensemble_spread`: `min_spread_ratio`, `max_spread_ratio` (ratio to climatic std)
- `climatology_outlier`: `k_sigma`
- `temporal_consistency`: `max_rate` (units per timestep)
- `quantile_crossing`: *(no thresholds — structural check)*

### ForecastQcRuleSet

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class ForecastQcRuleSet:
    version: str
    rules: tuple[ForecastQcRuleParams, ...]

    def rules_for(self, parameter: str, time_step: timedelta) -> tuple[ForecastQcRuleParams, ...]:
        return tuple(r for r in self.rules if r.parameter == parameter and r.time_step == time_step)
```

### StationForecastQcOverride

Per-station override of forecast QC rule thresholds. Fields set to `None` inherit from
the deployment-level `ForecastQcRuleSet`.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class StationForecastQcOverride:
    station_id: StationId
    rule_id: str
    parameter: str
    time_step: timedelta
    thresholds: dict[str, float | None]
```

Module: `types/domain.py`

### ClimBaseline

Rolling climatological mean and standard deviation, pre-computed during station
onboarding (Flow 5 step 5.8). Used by the gross outlier QC rule.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class ClimBaseline:
    station_id: StationId
    parameter: str
    day_of_year: int               # 1–366
    rolling_mean: float
    rolling_std: float
    sample_count: int              # number of years contributing to this estimate
```

Module: `types/domain.py`

### QualityChecker Protocol

```python
@runtime_checkable
class QualityChecker(Protocol):
    def check(
        self,
        observations: list[Observation],
        rule_set: QcRuleSet,
        overrides: list[StationQcOverride],
        baselines: list[ClimBaseline],
        *,
        station_networks: Mapping[StationId, str],
        skipped_rule_ids: frozenset[str] = frozenset(),
    ) -> dict[ObservationId, list[QcFlag]]: ...
        # Returns QC flags per observation. An EMPTY list is ambiguous on its
        # own: every selected rule passed, OR no rule was selected at all
        # (Plan 272), OR rules were selected but none could judge that reading
        # (Plan 323 T4 — no neighbour, no baseline). The ingest flow resolves
        # it with resolve_selection() and Stage1QualityChecker's
        # check_with_coverage() (below), and stores QC_PASSED only when a rule
        # actually judged the reading, QC_UNCHECKED otherwise, then calls
        # ObservationStore.update_qc() to persist.
        # `skipped_rule_ids` are rules the caller knows cannot run on this
        # group — a datum-dependent rule at a station with no water level
        # datum. They do not execute, so they do not count as selected:
        # resolve_selection() must be given the same set.
        # This required map drives network-specific observation-QC selection;
        # forecast QC remains on its separate ForecastQcRuleSet contract.
```

Module: `protocols/stores.py` (alongside other service-adjacent Protocols).

**`Stage1QualityChecker.check_with_coverage` (Plan 323 T4)** — the implementation's second
method, outside the Protocol: same arguments as `check`; returns a frozen
`QcCheckResult(flags: dict[ObservationId, list[QcFlag]], judged: frozenset[ObservationId])`.
`judged` holds every reading at least one selected, non-skipped rule could evaluate; the
verdict comes from the rule functions themselves (a missing value, a missing or valueless
neighbour, `spike`'s zero reference, a missing baseline; `frozen_sensor` judges a reading
only inside a stretch of at least `min_consecutive` distinct instants with effective
values). `check` delegates to it and returns `.flags`, so the Protocol, onboarding and
`scripts/dhm_precip/` are unchanged. Module: `services/qc.py`.

### ForecastQualityChecker Protocol

```python
@runtime_checkable
class ForecastQualityChecker(Protocol):
    def check(
        self,
        ensemble: ForecastEnsemble,
        rule_set: ForecastQcRuleSet,
        overrides: list[StationForecastQcOverride],
        baselines: list[ClimBaseline],
        skipped_rule_ids: frozenset[str] = frozenset(),
    ) -> list[QcFlag]: ...
        # Returns QC flags for the forecast. Empty list = all rules passed.
        # The caller aggregates via aggregate_qc_status() and sets qc_status/qc_flags
        # on the OperationalForecast before storage.
        # Rules that depend on ClimBaseline (ensemble_spread, climatology_outlier)
        # skip gracefully when no baseline is available.
```

Module: `protocols/stores.py`

**Flow 1 integration note** — Step 1.10: Forecast output QC. Runs `ForecastQualityChecker.check()` on each ensemble (every parameter of the assignment, not just the first to fail — Plan 404 T2). Aggregate `QC_FAILED` raises `SanityCheckFailure` (flow tries fallback model). `QC_PASSED` or `QC_SUSPECT` results are stored on the `OperationalForecast`. For hindcasts, `QC_FAILED` flags the hindcast but does not trigger fallback. **Exception (Plan 253 T2a, OD-1):** a combined (`_pooled`/`_bma`) forecast that fails QC is STORED marked `QC_FAILED` rather than routed to fallback -- it has no next candidate to fall through to, so dropping it would forfeit the evidence of what was rejected and why. A rejected MEMBER or group-station forecast (`AssignmentFailureCause.QC_FAILED`) is never stored as a forecast; instead it is recorded, with every parameter's own verdict and flags, in the separate append-only `rejected_forecasts` record (Plan 404 D1/D2) — see `types/rejected_forecast.py` and `GET /api/v1/stations/{id}/rejected-forecasts` (`docs/spec/api-v1-review.md`).

### SeasonDefinition

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class SeasonDefinition:
    name: str                  # e.g. "monsoon", "dry"
    months: frozenset[int]     # 1–12

    def __post_init__(self) -> None:
        if not self.months:
            raise ValueError("months must not be empty")
        if not all(1 <= m <= 12 for m in self.months):
            raise ValueError(f"months must be in [1, 12], got {self.months}")
```

### SkillInterpretationScheme

```python
from datetime import timedelta

@dataclass(frozen=True, kw_only=True, slots=True)
class SkillInterpretationBand:
    lower: float               # inclusive (use float('-inf') for open lower bound)
    upper: float               # exclusive (use float('inf') for open upper bound)
    label: str                 # e.g. "Very good"

@dataclass(frozen=True, kw_only=True, slots=True)
class SkillInterpretationScheme:
    metric: str                # e.g. "nse", "kge"
    time_step: timedelta       # daily vs sub-daily have different thresholds
    bands: tuple[SkillInterpretationBand, ...]  # ordered from worst to best
```

### ExceedanceResult

Intermediate output of threshold checking (Flow 1 steps 1.12–1.13, Flow 2 steps 2.8–2.9).
Consumed by the alert service to raise or resolve alerts.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class ExceedanceResult:
    station_id: StationId
    danger_level: str              # references DangerLevelDefinition.name
    parameter: ForecastParameter
    threshold_value: float         # the configured threshold
    exceedance_probability: float | None  # P(forecast crosses threshold in configured direction), NULL for observation alerts
    observed_value: float | None   # observed value, NULL for forecast alerts
    exceeded: bool                 # whether the threshold was crossed in the configured direction
    model_ids: tuple[ModelId, ...] = ()                        # models that contributed
    strategy: ModelCombinationStrategy = ModelCombinationStrategy.PRIMARY   # which strategy produced this result

    def __post_init__(self) -> None:
        # Invariant: a crossed threshold must carry its probability.
        if self.exceeded and self.exceedance_probability is None:
            raise ValueError("exceedance_probability must be set when exceeded=True")
```

Module: `types/domain.py`

---

## Entity types

### Observation

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class RawObservation:
    station_id: StationId
    timestamp: UtcDatetime
    parameter: str                 # canonical name
    value: float
    source: ObservationSource      # measured | rating_curve_derived | manual_import | component_derived
    rating_curve_id: RatingCurveId | None = None  # producing curve for derived rows; in-force provenance for DHM manual discharge
    rating_curve_correction_version: str | None = None  # v1 — correction param version. Omit from v0 DB schema.
    delivery_id: str | None = None  # restricted import package identity

@dataclass(frozen=True, kw_only=True, slots=True)
class Observation:
    id: ObservationId
    station_id: StationId
    timestamp: UtcDatetime
    parameter: str
    value: float | None            # None when qc_status is MISSING (explicit gap record)
    source: ObservationSource      # measured | rating_curve_derived | manual_import | component_derived
    rating_curve_id: RatingCurveId | None  # producing curve or in-force provenance for imported discharge
    rating_curve_correction_version: str | None  # v1 — correction param version. Omit from v0 DB schema.
    qc_status: QcStatus
    qc_flags: list[QcFlag]
    qc_rule_version: str | None    # Plan 324 observation-QC processing-generation marker
    created_at: UtcDatetime
    delivery_id: str | None = None


# v1 — Plan 035 Task 3: value superseded by a rating-curve reprocessing
@dataclass(frozen=True, kw_only=True, slots=True)
class ArchivedObservationValue:
    id: ObservationVersionId
    observation_id: ObservationId
    station_id: StationId
    timestamp: UtcDatetime
    parameter: str
    value: float | None                    # None if the superseded obs was MISSING
    rating_curve_id: RatingCurveId         # curve that produced the archived value
    superseded_at: UtcDatetime
    superseded_by_curve_id: RatingCurveId  # curve that replaced it
```

Module: `types/observation.py`

### StationConfig

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class StationConfig:
    id: StationId
    code: str
    name: str
    location: GeoCoord
    station_kind: StationKind
    basin_id: BasinId | None       # NULL for weather stations without basin assignment
    timezone: str                  # IANA timezone, e.g. "Asia/Kathmandu"
    regulation_type: RegulationType | None  # NULL if unknown
    forecast_targets: frozenset[str] | None  # NULL for weather stations; e.g. frozenset({"discharge", "water_level"})
    measured_parameters: frozenset[str]  # canonical parameter names
    station_status: StationStatus  # lifecycle state — Flow 1 filters to OPERATIONAL only
    created_at: UtcDatetime
    updated_at: UtcDatetime
    network: str                       # e.g., "bafu", "uk_ea", "usgs"
    ownership: StationOwnership        # own = locally managed, foreign = display-only
    wigos_id: str | None               # WMO station ID, format: 0-{country}-{network}-{local}
    gauging_status: GaugingStatus = GaugingStatus.GAUGED
    water_level_datum_masl: float | None = None   # gauge-zero elevation (both gauge types)
    water_level_unit: str | None = None
    # Plan 540 M2 (migration 0087). Pairing rules in __post_init__: a gauge type needs the
    # datum; BRIDGE_SENSOR needs water_level_sensor_masl (> datum); a sensor elevation is
    # allowed only for BRIDGE_SENSOR. Live QC subtracts the datum unchanged for both types.
    water_level_gauge_type: WaterLevelGaugeType | None = None
    water_level_sensor_masl: float | None = None
    tenant_id: TenantId = DEFAULT_TENANT_ID  # Plan 147 Slice A — canonical tenant ownership (R4 LOCKED)
```

### ModelAssignment

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class ModelAssignment:
    station_id: StationId
    model_id: ModelId
    time_step: timedelta           # configured time step for this assignment
    status: ModelAssignmentStatus
    priority: int                  # run order / alert-selection priority within the model tier. Tier is derived separately via ModelTier.
    created_at: UtcDatetime

@dataclass(frozen=True, kw_only=True, slots=True)
class GroupModelAssignment:
    group_id: StationGroupId
    model_id: ModelId
    time_step: timedelta
    status: ModelAssignmentStatus
    priority: int                  # run order / alert-selection priority within the model tier. Expanded to per-station entries by Phase B.
    created_at: UtcDatetime
```

Priority convention: linear regression (0) > ML (1) > conceptual (2). All model types can be active for the same station simultaneously.

### StationGroup

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class StationGroup:
    id: StationGroupId
    name: str                      # e.g. "swiss_alpine", "nepal_koshi_basin" — UNIQUE PER TENANT, not globally (Plan 147 Slice A)
    station_ids: frozenset[StationId]
    description: str | None = None
    created_at: UtcDatetime
    tenant_id: TenantId = DEFAULT_TENANT_ID  # Plan 147 Slice A — a group belongs to exactly one tenant
```

Station groups define the training scope for group-scoped ML models. A station can belong to multiple groups. Groups are managed during station onboarding (Flow 5 step 5.10).

Module: `types/station.py`

### Tenant

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class Tenant:
    id: TenantId
    code: str    # human/config handle, e.g. "sapphire", "dhm" — UNIQUE
    name: str
    created_at: UtcDatetime
```

Plan 147 Slice A: the v1.0 tenant-model foundation, landed as a root data-model
slice (no auth yet). `stations.tenant_id`/`station_groups.tenant_id` are
canonical and `NOT NULL`; `station_group_members.tenant_id` participates in
two composite FKs — `(station_id, tenant_id) -> stations(id, tenant_id)` and
`(group_id, tenant_id) -> station_groups(id, tenant_id)` — so a membership row
whose station and group disagree on tenant is structurally unrepresentable.
A tenant CODE string (from `config.toml`'s `[deployment]` block or a
`--tenant` CLI arg) is parsed into a `TenantId` once, at the config/CLI
boundary (`services/tenant_boundary.py::resolve_tenant_code`), by resolving
it against the `tenants` table — an unknown code is a hard error. Migration
0041 seeds a default `sapphire` tenant at the fixed id
`types/tenant.py::DEFAULT_TENANT_ID`; existing single-tenant Swiss data
backfills onto it (migrations 0042-0044).

Module: `types/tenant.py`

### StationWeatherSource

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class StationWeatherSource:
    station_id: StationId
    nwp_source: str
    extraction_type: SpatialRepresentation  # POINT, BASIN_AVERAGE, or ELEVATION_BAND
    status: WeatherSourceStatus
    role: WeatherSourceRole  # FORECAST or REANALYSIS — required, no default (Plan 115a)
```

One `nwp_source` string serves exactly one role for a station: the `(station_id, nwp_source)` primary key means a name holding two roles would silently overwrite on upsert, so `role` is required and keyword-only rather than defaulted or inferred.

Module: `types/station.py`

### Basin

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class Basin:
    id: BasinId
    code: str
    name: str
    geometry: Any                        # shapely MultiPolygon
    area_km2: float | None
    attributes: dict[str, Any] | None    # from JSONB — static catchment descriptors
    regional_basin: str | None = None    # display grouping label (e.g. "Karnali", "Aare")
    band_geometries: list[dict] | None   # elevation band definitions (computed in Flow 5 step 5.3)
    created_at: UtcDatetime
    network: str
    package_id: PackageId | None = None  # basin/static package provenance; NULL for
                                          #   legacy/non-package basins (v1 — Plan 120 Task 0A)
```

Module: `types/basin.py`

**Namespaced attribute sources (Plan 155 D15).** `attributes` may hold keys from
more than one source. A second source is namespaced under a `<source>:` prefix
(e.g. `caravan:` for Caravan's CAMELS-CH attributes) rather than merged bare —
a colon cannot appear in a canonical (HydroATLAS-coded or classic-CAMELS) attribute
name, so collision with the FIRST source is structurally impossible. Resolution
into a model's own declared name is additive and model-scoped
(`services/caravan_statics.py::project_declared_static_attributes`) — never a
blanket unprefixed merge, which would silently change an INCUMBENT model's inputs.
See Plan 155 for the full rule and `store/basin_store.py::PgBasinStore
.merge_namespaced_attributes` for the write-side guard.

**Whether resolution applies at all is the MODEL's own declaration (Plan 155
D16, post-implementation-review fix).** `types/enums.py::StaticNaming`
(`NATIVE` | `CARAVAN`) is a class attribute a model declares exactly like
`model_tier` / `alert_eligibility` (`services/model_registry.py`), read via
`services/caravan_statics.py::declared_static_naming`. `NATIVE` is the
default — every incumbent model that does not declare `static_naming` keeps
today's raw-bare-key behaviour byte-for-byte, with NO union against the
`caravan:` namespace. Only a model that declares `StaticNaming.CARAVAN` gets
D15's strict no-bare-fallback resolution. This exists because inference from
the alias table cannot work: 29 of PT's 50 statics are DIRECT names (e.g.
`area`), textually indistinguishable from an incumbent's own same-named bare
attribute — only the model itself can say which regime it wants.
`project_declared_static_attributes` additionally enforces T2's collision
semantics for an ALIASED name that ships both its raw HydroATLAS code and its
bare Caravan name: equal FINITE values resolve silently, differing values (or
equal infinities) raise `ConfigurationError` naming station, both keys and
both values.

**`static_naming` must be forwarded across the FI adapter boundary (Plan 155
fixer round 2).** `adapters/forecast_interface.py::ForecastInterfaceAdapter`
does not forward arbitrary attributes from the wrapped model; discovery
(`services/model_registry.py::_assert_model_classification_declared`) copies
`static_naming` from the RAW model onto the ADAPTED instance once, at
discovery time — the same place `model_tier`/`alert_eligibility` already
survive this boundary. A present-but-invalid `static_naming` (not a
`StaticNaming` member) raises `ConfigurationError` rather than silently
defaulting to `NATIVE`; only a genuinely absent declaration defaults.

**A shared static frame across co-assigned models resolves per-model, not
per-representative.** `services/operational_inputs.py::
assemble_station_operational_inputs`'s `requirements_override` fallback-chain
path can union `static_features` across every model assigned to a station;
`services/caravan_statics.py::resolve_shared_static_frame` scopes Caravan
resolution to only the names a `CARAVAN`-declaring co-assigned model itself
declares, leaves names exclusively declared by `NATIVE` co-assignments
untouched, and raises `ConfigurationError` if two co-assigned models declare
the identical bare name under differing `StaticNaming` regimes — there is no
single correct shared value for that case.

### Alert

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class Alert:
    id: AlertId
    station_id: StationId | None   # NULL for system-wide pipeline alerts (e.g. NWP delivery, disk usage, backup freshness)
    source: AlertSource
    alert_level: str               # for hydrological alerts (forecast | observation): references DangerLevelDefinition.name;
                                   # for pipeline alerts: check-type identifier (e.g. "nwp_delivery", "dead_letter_queue")
    status: AlertStatus
    trigger_probability: float | None  # NULL for observation and pipeline alerts
    trigger_value: float | None    # observed or forecast value that triggered
    triggered_at: UtcDatetime
    acknowledged_at: UtcDatetime | None
    acknowledged_by: UUID | None
    resolved_at: UtcDatetime | None
    first_detected_at: UtcDatetime | None  # when exceedance first detected (before min_trigger_duration elapsed)
    notified_at: UtcDatetime | None  # NULL = notification pending
    created_at: UtcDatetime
    model_ids: tuple[ModelId, ...] = ()                        # models that contributed; () for observation/pipeline alerts
    alert_model_strategy: ModelCombinationStrategy | None = None      # strategy; None for observation/pipeline alerts
```

Module: `types/alert.py`

### ForecastAdjustment

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class ForecastAdjustment:
    id: ForecastAdjustmentId
    forecast_id: ForecastId
    forecaster_id: UUID
    adjusted_at: UtcDatetime
    rationale: str
    adjustments: list[dict]        # envelope ops, validated via ForecastAdjustmentItem (see below)
```

#### `ForecastAdjustmentItem` (boundary schema)

Pydantic model validating each element of `ForecastAdjustment.adjustments` at the API boundary.

Individual member adjustment breaks ensemble calibration and rank statistics. Envelope
operations preserve inter-member correlation and are operationally interpretable.

```python
from pydantic import BaseModel

class ForecastAdjustmentItem(BaseModel):
    valid_time: str                                              # ISO 8601 UTC
    lead_time_hours: int
    adjustment_type: Literal["shift", "scale", "cap", "floor"]  # envelope operation; Literal is used here for Pydantic boundary compatibility; AdjustmentType enum is the v1 canonical form (see *Enums — v1 / deferred*)
    value: float                                                 # delta for shift, factor for scale,
                                                                 # threshold for cap/floor
```

Adjustment types:
- **shift**: add constant `value` to all members/quantiles at this timestep
- **scale**: multiply all members/quantiles by `value` (factor)
- **cap**: clip all members/quantiles above `value`
- **floor**: clip all members/quantiles below `value`

Module: `schemas/forecast.py`

Module (ForecastAdjustment): `types/forecast.py`

### RatingCurve

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class RatingCurve:
    id: RatingCurveId
    station_id: StationId
    version: int
    valid_from: UtcDatetime
    valid_to: UtcDatetime | None   # NULL = currently active
    points: list[dict]             # list of {"water_level": float, "discharge": float}
    interpolation: InterpolationMethod   # enum: linear | log_linear (Plan 035 Task 1)
    uploaded_by: UUID | None
    created_at: UtcDatetime
    delivery_id: str | None = None
    rating_type_label: str | None = None  # DHM's label, distinct from version
```

Module: `types/rating_curve.py`

```python
# v1 — Plan 131: pure level→discharge (h→Q) conversion service (services/rating_conversion.py)
class RatingRange(Enum):          # which side of the tabulated stage domain a level fell on
    IN_RANGE; BELOW; ABOVE

@dataclass(frozen=True, kw_only=True, slots=True)
class ConversionResult:
    discharge: float
    range_flag: RatingRange       # caller maps a non-IN_RANGE flag to a QC flag

class RatingConverter:            # built once per curve (validates + sorts), then pure
    @classmethod
    def from_curve(cls, curve: RatingCurve) -> RatingConverter: ...
    def convert(self, level: float) -> ConversionResult: ...
        # linear | log_linear interpolation; out-of-range clamps to the nearest endpoint
        # and reports range_flag (no extrapolation). Raises RatingConversionError on an
        # invalid curve/level.
```

Module: `services/rating_conversion.py`

### ComponentWeight

```python
# Implemented Plan 015: one (component station, weight) row of a calculated station's formula.
# Q_virtual = Σ(wᵢ · Qᵢ) over the component rows for a (calculated_station, parameter)
# and validity window. Weights are signed physical scaling factors (negative allowed for
# difference formulas) and need not sum to 1.
@dataclass(frozen=True, kw_only=True, slots=True)
class ComponentWeight:
    id: FormulaId
    calculated_station_id: StationId
    component_station_id: StationId
    parameter: str
    weight: float                  # nonzero, finite, |w| < 1e6 (validated in __post_init__)
    effective_from: UtcDatetime
    effective_to: UtcDatetime | None   # None = current; non-None = superseded
    created_at: UtcDatetime
        # __post_init__: rejects zero/non-finite weight and self-reference
        # (calculated_station_id == component_station_id).
```

A DB-level eligibility trigger (`trg_csf_component_eligibility`) backstops the invariant:
on insert / relation-changing update the target must be `gauging_status='calculated'` and
each component `gauging_status='gauged'` AND `station_status='operational'`. A closure-only
update (sets `effective_to`, leaves relation columns unchanged) is exempt so a component can
be decommissioned. A partial-unique index (`uq_csf_current`) allows at most one current row
per `(calculated_station_id, component_station_id, parameter)`.

Module: `types/calculated_station.py`

### FlowRegimeConfig

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class FlowRegimeConfig:
    id: UUID
    station_id: StationId
    parameter: str                 # canonical parameter name, e.g. "discharge"
    p50: float                     # 50th percentile of forecast target parameter
    p90: float                     # 90th percentile of forecast target parameter
    computed_at: UtcDatetime
    observation_count: int
    version: int                   # monotonically increasing per station
    created_at: UtcDatetime
```

Module: `types/skill.py`

### PipelineHealthRecord

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class PipelineHealthRecord:
    check_type: PipelineCheckType
    checked_at: UtcDatetime
    status: PipelineHealthStatus
    subject: str                   # station code or NWP source name
    detail: dict                   # check-type-specific payload (validated at boundary)
    cycle_time: UtcDatetime | None
    created_at: UtcDatetime
```

Module: `types/pipeline.py`

### API/dashboard model visibility

```python
class ModelTier(StrEnum):
    SKILL = "skill"
    FALLBACK = "fallback"

FALLBACK_MODEL_IDS: frozenset[ModelId] = frozenset(
    {ModelId("climatology_fallback"), ModelId("persistence_fallback")}
)

def model_tier_for_model_id(model_id: str | ModelId | None) -> ModelTier: ...
```

Module: `api/model_visibility.py`. This is a query/render-time visibility facet,
not a DB column. Station `no_floor` is likewise derived at query time from active
`climatology_fallback` artifact presence.

### Forecast publication API (Plan 341 T3)

Publication is a separate, append-only human decision ledger; generation
`forecasts.status` remains `raw` or `superseded`. T3's operational tenant gate is
disabled in the released build. A nonempty `publication_active_tenant_ids` config
value fails startup; tests inject an active gate. Plan 342 owns the first live
activation and its warning/backup readiness checks.

The API loads `SAPPHIRE_CONFIG` and uses its `protected_backup_max_age_hours`
and `publication_proof_window_hours` when constructing the publication store.
Without this config, ordinary inactive-tenant reads remain available and
publication-dependent requests return 503.

Named OIDC humans with a current station `review` grant may call
`GET /api/v1/review/forecasts?station_id=<UUID>&start=<ISO>&end=<ISO>&limit=50&offset=0`
and `GET /api/v1/review/forecasts/{forecast_id}`. The list window must be positive
and at most 31 days. Each response carries full forecast values and QC/input
quality fields, generation `forecast_status`/`forecast_version`,
`publication_state`, `selection_version`, decision history, evidence
`capture_status`, `effective_preservation_status`, `attestation_id` and
`remaining_reasons`. A `publish` grant also requires `review` and permits:

| Method and path | JSON request | JSON result |
|---|---|---|
| `POST /api/v1/review/forecasts/{id}/publish` | `expected_forecast_version` (positive integer), `expected_selection_version` (null only for a never-created key), `idempotency_key` (1–128 characters) | A decision with ID, actor user ID, station/parameter/issue time, forecast ID/version, selection version, replacement link, `preservation_at_publish` and timestamp. |
| `POST /api/v1/review/forecasts/{id}/withdraw` | `expected_selection_version`, `idempotency_key`, `reason_code` (`incorrect_forecast`, `data_error`, `other`), nonblank `reason_text` | The reasoned withdrawal decision. |

Both writes use the publication store's separate transaction, current grant
recheck, candidate lock and optimistic versions. A stale selection or candidate
returns 409; missing/out-of-scope returns 404; backup/evidence or activation
unavailability returns 503. A linked current warning blocks withdrawal and
same-key replacement until Plan 342 adds its joint transaction. No service
token, including a reviewer or admin token, can enter the named-human routes.

For an activated tenant, consumer, reviewer and admin service tokens share the
same publication visibility on ordinary routes. Station scope still applies to
consumer/reviewer tokens; admin is unscoped. `GET /api/v1/stations/{id}/forecasts`
returns one selected ID per issue time and filters/paginates **after** selecting.
`GET /api/v1/forecasts/{id}` returns values for selected and historical replaced
IDs, even when the generation row is `superseded`; an unpublished ID returns
404. A withdrawn ID returns HTTP 410 with only `forecast_id`, `station_id`,
`parameter`, `issued_at`, `publication_state`, `decision_id`, and `withdrawn_at`.
QC details and forecast values are absent from that tombstone. The selected
forecast from the latest issue time is
`GET /api/v1/stations/{id}/forecasts/latest-published?parameter=<name>`.

`GET /api/v1/stations/{id}/forecast-publications?cursor=<opaque>&limit=50`
returns bounded decision history. Each item carries its decision and original
forecast values unless that ID was withdrawn; every occurrence of a withdrawn
ID is a metadata-only history item. `GET /api/v1/forecast-publications` returns
the station-scoped change feed, including publication, replacement and
withdrawal links for downstream cache invalidation. Both feeds order by the
transactionally allocated publication sequence, not by timestamp; `next_cursor`
is an opaque base64 encoding of the last sequence (or the input position when
the page is empty). A withdrawal event invalidates the forecast ID across all
earlier decision IDs. History and feed access is authenticated. The Forecast Lab
snapshot route denies an entire request containing an activated station before
assembling RAW values. Internally, each `PublicationEvent` carries a typed
`WithdrawalState` (`NOT_WITHDRAWN` or `WITHDRAWN`); the API encodes this as
the change feed's `withdrawn` boolean.
Legacy HTML and `/data.json` forecast views remain
admin-only internal RAW diagnostics. Forecast-bearing API responses, including
404 and 410 responses, set `Cache-Control: no-store`; downstream consumers use
the sequence feed to invalidate any separately retained copies.

Gated consumer reads hold a shared lock on the publication sequence row
through response assembly. Publication and withdrawal transactions update
that row before commit, so a withdrawal cannot commit midway through a
response assembled from several database queries.

Plan 404's `GET /api/v1/stations/{id}/rejected-forecasts` uses the same
tenant gate through `PublicationGate.active`. For an activated tenant its
reviewer service-token response withholds values and QC detail; a granted
named human and an admin keep the full diagnostic view. The rejected route
also receives `Cache-Control: no-store`. The committed map contract is version
2.0 because activated publication changes existing forecast list/detail
visibility; map consumers need notice before that activation.

### FlowRunState

Enum representing the state of a Prefect flow run.

```python
class FlowRunState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CRASHED = "crashed"
    CANCELLING = "cancelling"
    CANCELLED = "cancelled"
```

Uses `StrEnum` (Python 3.11+). Members compare equal to their string value via `==` and `in`; `isinstance(v, str)` is `True`.

Module: `types/enums.py`

### FlowRunStatus

Snapshot of a Prefect flow run's current state, used by the pipeline monitoring subsystem (Flow 4).

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class FlowRunStatus:
    flow_name: str
    run_id: str
    state: FlowRunState
    started_at: UtcDatetime | None
    duration_seconds: float | None
    error_message: str | None
```

Module: `types/pipeline.py`

### Auth entities

v0 defers auth. `AuditEntry` (below) is now **implemented** (Plan 147 Slice B, `types/auth.py`) — it
is the append-only `audit_log` row type. `AccessToken` (below) is ALSO now **implemented** (Plan 147
Slice C, `types/auth.py` + `types/enums.py::AccessTokenRole`) — but with a shape that **supersedes**
the v1.x-design-intent sketch that used to live here (`consumer_name`/`AccessTokenScope`/`created_by`/
`revoked_at`): v1.0 was headless (no `users` table at that stage), R1 LOCKED the hash to HMAC-SHA-256+pepper (not
bcrypt), and R2 LOCKED the scope carrier to a normalized `access_token_stations` join (not a JSONB
`AccessTokenScope`, and station-axis only — parameter/geographic scope are v1.x). Plan 341 T1 now
implements a minimal local `users` row, external OIDC identity links and station grants in
`types/human_auth.py` / `store/human_identity_store.py`. The full session-oriented `User` type below
remains design intent only; use the implemented `HumanUser` / `HumanPrincipal` types for T1.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class User:
    id: UserId
    username: str                        # email address
    display_name: str
    display_name_short: str | None = None  # Optional trimmed label, 1–32 characters
    role: UserRole
    is_active: bool
    created_at: UtcDatetime
```

**Status** (`User` above): full password/session model remains deferred per Plan 042. Its table is
partially realized by Plan 341 T1 with `id`, `tenant_id`, nullable `username`, `display_name`,
`role`, `is_active` and timestamps. No password, TOTP or refresh-token columns exist yet.

```python
class HumanPermission(Enum):
    REVIEW = "review"
    PUBLISH = "publish"
    CORRECT = "correct"  # Stage 2 M2-write (migration 0112): level-correction writes

@dataclass(frozen=True, kw_only=True, slots=True)
class HumanPrincipal:
    user_id: UserId
    tenant_id: TenantId
    grants: frozenset[StationGrant]
    is_administrator: bool = False  # users.role == 'org_admin'; no station powers

    def allows(self, station_id: StationId, permission: HumanPermission) -> bool: ...
```

`HumanTokenVerifier` (`api/human_auth.py`) validates a configured OIDC access token, then
`PgHumanIdentityStore.resolve_principal(issuer, subject)` loads the active local user and current
grants. A publish or correct permission requires review on the same station (database trigger
`human_publish_requires_review`, migration 0112; revoking review also deletes both, and the audit detail
says `also_revoked_publish` / `also_revoked_correct`). Every human review/write route
must use this dependency, not the GET-only `require_principal` service-token dependency.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class AccessToken:
    """The `access_tokens` row (v1.0 headless, Plan 147 Slice C — supersedes
    the old consumer_name/AccessTokenScope/created_by/revoked_at sketch).
    Plan 215 D2.1 adds `scope_mode`."""

    id: AccessTokenId
    token_hash: str                      # HMAC-SHA-256(pepper, raw_secret) hex digest — R1
    key_prefix: str                      # fast pre-verification lookup key
    name: str
    role: AccessTokenRole                # CONSUMER | REVIEWER (station-scoped, tenant-bound) | ADMIN (unscoped)
    tenant_id: TenantId | None           # None = unscoped global-admin token; required for consumer/reviewer
    pepper_version: int                  # v1.x dual-pepper rotation forward hook
    expires_at: UtcDatetime              # mandatory (Plan 042:96)
    disabled_at: UtcDatetime | None      # None = active
    created_at: UtcDatetime
    last_used_at: UtcDatetime | None     # None = never used
    station_ids: frozenset[StationId]    # scope, source depends on scope_mode (R2/D2.2); consumer/reviewer only
    scope_mode: ScopeMode                # STATIONS (default, join) | TENANT (derived) — Plan 215 D2.1
```

Module: `types/auth.py`. **Status**: **implemented** (Plan 147 Slice C, 2026-07-24; `scope_mode` added
Plan 215, migration 0049; `REVIEWER` added Plan 401, migration 0061). Table + migration 0047
(`access_tokens` + `access_token_stations`) plus 0049 (`scope_mode` column + its two CHECK
constraints) plus 0061 (the three role CHECKs re-created to admit `reviewer`: tenant-bound, either
scope mode; downgrade refused while a reviewer row exists); store
`store/access_token_store.py::PgAccessTokenStore` (scope-membership validated against the token's own
`tenant_id` at `create_token`, raising `CrossTenantScopeError` on a cross-tenant station id — the SAME
invariant `PgAccessTokenStore.grant_station` reuses, Plan 215 T1). `station_ids`' SOURCE branches on
`scope_mode` at load time (`_row_to_token`): `'stations'` mode (the default) reads the
`access_token_stations` join and re-validates it against `tenant_id` (fail-closed re-check, unchanged);
`'tenant'` mode instead derives the set from `stations.tenant_id == tenant_id`, deliberately unfiltered
by `network`/`station_kind` — no materialised copy, so a station added to the tenant after the token
existed is in scope immediately, and `_assert_stations_in_tenant` is skipped (the tenant predicate that
produced the set IS the assertion). The FastAPI auth boundary
(`api/security.py::require_principal`/`require_reviewer`/`require_admin`) resolves a Bearer header to a `Principal`
(a request-scoped API-boundary type, distinct from the persisted `AccessToken` row) on the request's
own read connection — `Principal.station_in_scope` and every call site are UNCHANGED by `scope_mode`;
they still receive a plain `frozenset[StationId]` and cannot tell which mode produced it.
`require_reviewer` (Plan 401) admits `Principal.can_review` (reviewer or admin) and refuses a consumer
with 403; it checks the role only — a REVIEW route applies the station scope itself.
CLI: `python -m sapphire_flow.cli.access_tokens {create,create-reviewer,list,revoke,create-admin,show,
grant,revoke-station,set-scope-mode}` — `show`/`grant`/`revoke-station`/`set-scope-mode` are Plan 215
(T1/T2/T6): a token's station scope now has a supported lifecycle (widen/narrow/re-source), not just
create-with-scope and revoke-the-whole-token; they act on consumer and reviewer tokens alike.
`create-reviewer` (Plan 401) mirrors `create` with `--tenant` required. Deferred to v1.x: `AccessTokenScope`'s parameter/geographic axes, in-place key rotation,
dashboard key management.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class AuditEntry:
    event_type: AuditEventType
    actor_id: UserId | AccessTokenId | None  # UserId (user) | AccessTokenId (api_key) | None (system)
    actor_type: AuditActorType
    target_type: str | None
    target_id: str | None
    detail: dict | None
    ip_address: str | None
    created_at: UtcDatetime
```

Module: `types/auth.py`

**Status**: **implemented** (Plan 147 Slice B, 2026-07-24). The `audit_log` table (migration 0045)
+ its role-independent append-only guard (migration 0046) + the `PgAuditLogStore` writer
(`store/audit_log_store.py`) are live. Call sites: token create/revoke (Slice C); onboard/promote/
assign successes AND their tenant-mismatch rejections (Slice E, 2026-07-24 —
`services/onboarding.py::onboard_from_camelsch`, `services/training.py::promote_artifact`/
`store_and_promote_artifact`, `services/model_onboarding.py::create_station_assignment`/
`create_group_assignment`, the scheduled `flows/train_models.py::train_models_flow`'s foreign-tenant
unit skip), and station-group CREATION (Plan 262 T3a, 2026-09-11 —
`scripts/create_station_group.py`, which writes `STATION_GROUP_CREATED` inside the same
transaction as the group and membership rows, so a failed audit insert rolls all three back).

### `WritePrincipal` / `PrincipalId` (Plan 147 Slice E, R5/G6 LOCKED)

```python
PrincipalId = NewType("PrincipalId", str)  # config-declared operator handle; NOT a UserId/AccessTokenId

@dataclass(frozen=True, kw_only=True, slots=True)
class WritePrincipal:
    id: PrincipalId | None
    tenant_id: TenantId | None  # None = unscoped/global-admin
```

Modules: `types/ids.py` (`PrincipalId`), `types/write_principal.py` (`WritePrincipal`). **Status**:
**implemented** (Plan 147 Slice E, 2026-07-24). A separate principal kind — distinct from the three HTTP
read roles (`AccessTokenRole.CONSUMER`/`REVIEWER`/`ADMIN`) and never materialized from an `access_tokens` row
(read-only, G4) or from the target row being written. Built ONLY from config + a validated run
identity: `services/write_principal.py::resolve_run_principal` resolves the `[deployment]` config
block (`config/deployment_identity.py::DeploymentIdentityConfig` — `writable_tenants`/`global_admin`
+ optional `operator` + `promotion_allowed`, default false, the host switch for `cli/promote_station --apply`, Plan 540 M7a) plus an interactive `--tenant`/`--operator` override or the scheduled flow's
single config-selected tenant (resolved BEFORE unit selection — never from
`unit.station_id`/`unit.group_id`). `services/write_principal.py::enforce_tenant_isolation` is the
single enforcement chokepoint every write path calls: a mismatched target raises
`exceptions.TenantIsolationError` BEFORE any domain-state write and persists a `system`-actor
`audit_log` rejection row; an unscoped principal bypasses. `model_artifacts.promoted_by` (legacy
nullable UUID) stays `NULL` under this principal — a config-string `PrincipalId` does not fit a UUID
column; promotion provenance is instead the `MODEL_PROMOTED` `audit_log` row.

`AuditEntry.__post_init__` enforces the `actor_type`/`actor_id` pairing at construction (`SYSTEM` ⇒
`actor_id=None`; `USER`/`API_KEY` ⇒ `actor_id` present) — `NewType` alone cannot distinguish `UserId`
from `AccessTokenId` at runtime, so this validates presence/absence only. Migration 0045 also carries
a matching `ck_audit_log_actor_id_matches_actor_type` DB CHECK constraint as a backstop for writers
that bypass the domain type. Prefer the `AuditEntry.system(...)` / `.user(...)` / `.api_key(...)`
typed constructors over calling `AuditEntry(...)` directly.

---

## Ensemble and model types

### ForecastEnsemble

```python
import polars as pl

@dataclass(frozen=True, kw_only=True, slots=True)
class ForecastEnsemble:
    representation: EnsembleRepresentation
    values: pl.DataFrame
    station_id: StationId
    issued_at: UtcDatetime
    parameter: str                 # "discharge" or "water_level" — selects the correct StationThreshold
    units: str                     # e.g. "m³/s", "m" — for display and unit-mismatch guards
    forecast_horizon_steps: int
    time_step: timedelta
    model_id: ModelId | None = None    # set during forecast cycle; None for test/legacy

    @property
    def member_count(self) -> int:
        match self.representation:
            case EnsembleRepresentation.MEMBERS:
                return self.values["member_id"].n_unique()
            case EnsembleRepresentation.QUANTILES:
                return self.values["quantile"].n_unique()
            case _:
                raise ValueError(f"Unknown representation: {self.representation}")
```

**DataFrame column contract for `values`:**

| Column | Dtype | Present when |
|--------|-------|-------------|
| `valid_time` | `Datetime(time_zone="UTC")` | always |
| `member_id` | `Int32` | `representation == MEMBERS` |
| `quantile` | `Float64` | `representation == QUANTILES` |
| `value` | `Float64` | always |

Exactly one of `member_id` / `quantile` is present (not both). Validated by the
input preparation service and store layer at their respective boundaries.

Minimum member count: 1 (single member = deterministic forecast). However, operational
threshold evaluation requires `min_operational_ensemble_size` (deployment-configurable,
default 20). Ensembles below this threshold skip threshold evaluation and are flagged
`insufficient_ensemble_size` in forecast metadata.

Minimum quantile levels: 7 for operational use. Operational quantile sets must include
tail coverage: at least one quantile >= 0.95 and one <= 0.05. The `__post_init__` validator
on `ForecastEnsemble` enforces this constraint for operational forecasts. Models producing
fewer than 7 quantile levels or lacking tail coverage skip threshold evaluation and are
flagged in forecast metadata.

#### Construction

`ForecastEnsemble` provides two factory classmethods that validate the DataFrame column contract at construction time:

- `ForecastEnsemble.from_members(station_id, issued_at, parameter, units, time_step, forecast_horizon_steps, values: pl.DataFrame, model_id: ModelId | None = None) -> ForecastEnsemble` — validates: `member_id` column present and `Int32` dtype, `quantile` column absent, `valid_time` column present and `Datetime` dtype, `value` column present and `Float64` dtype, at least 1 member. Sets `representation = MEMBERS`.

- `ForecastEnsemble.from_quantiles(station_id, issued_at, parameter, units, time_step, forecast_horizon_steps, values: pl.DataFrame, model_id: ModelId | None = None) -> ForecastEnsemble` — validates: `quantile` column present and `Float64` dtype, `member_id` column absent, `valid_time` column present, `value` column present, at least 7 quantile levels with tail coverage (min <= 0.05, max >= 0.95). Sets `representation = QUANTILES`.

Both raise `ValueError` with a descriptive message on validation failure. The standard constructor always runs `__post_init__` validation. For store-layer reconstruction of already-validated data, the validation is idempotent and cheap — no bypass is needed.

### StationInputData / StationModelInputs / GroupModelInputs

Input containers passed to model `predict()` / `predict_batch()` calls.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class StationInputData:
    """Feature matrices for a single station inference call."""
    past_targets: pl.DataFrame       # timestamp + target parameter columns (lookback window)
    past_dynamic: pl.DataFrame       # timestamp + dynamic forcing columns (lookback window)
    future_dynamic: pl.DataFrame     # timestamp + dynamic forcing columns (forecast horizon)
    static: pl.DataFrame | None      # single-row scalar catchment attributes; None if not needed
    secondary_dynamic: tuple[BranchFrames, ...] = ()   # Plan 805 A2b; () for a single-branch model

@dataclass(frozen=True, kw_only=True, slots=True)
class BranchFrames:
    """One secondary dynamic branch's frames (Plan 805 A2b): the same wide
    past_targets / past_dynamic / future_dynamic shape at the branch's own
    `time_step`, on its own grid. Stacked with a leading `station_id` column
    on `GroupModelInputs`, without one on `StationInputData`."""
    time_step: timedelta
    past_targets: pl.DataFrame
    past_dynamic: pl.DataFrame
    future_dynamic: pl.DataFrame

@dataclass(frozen=True, kw_only=True, slots=True)
class StationModelInputs:
    """Full inference payload for a single-station model."""
    station_id: StationId            # used by ML models for station embeddings
    data: StationInputData
    issue_time: UtcDatetime
    forecast_horizon_steps: int
    time_step: timedelta
    forcing_route: ForcingRoute = ForcingRoute.LEGACY_SUPERSET  # Plan 151 D10 discriminant
    time_grid: ModelTimeGrid | None = None
```

`forcing_route` is the **explicit** legacy-vs-per-track discriminant (Plan 151 D10) — set by
whichever assembler built the payload, never inferred from an absent contract:

- `LEGACY_SUPERSET` (default) — `services/operational_inputs.py`. ONE frame per station sized to
  the **MAX** horizon across the station's co-assigned models, so a shorter-horizon model is
  over-delivered **by design**; `adapters/forecast_interface.py` therefore delivers (and NaN-gates)
  the whole frame, preserving `models/nwp_regression.py`'s "over-delivery ... is tolerated and
  forecast in full" contract.
- `PER_TRACK` — `services/track_assembly.py`. Per-assignment, per-feature contracted frames; the
  FI boundary applies D9's per-variable `future_steps` slice.

```python

@dataclass(frozen=True, kw_only=True, slots=True)
class GroupModelInputs:
    """Batch inference payload for a group-scoped model.

    DataFrames are stacked with a `station_id` (Utf8) column prepended.
    ``for_station()`` slices back to per-station ``StationInputData`` for
    models that need to iterate station-by-station internally.
    """
    group_id: StationGroupId
    station_ids: tuple[StationId, ...]
    past_targets: pl.DataFrame       # stacked: station_id + timestamp + target columns
    past_dynamic: pl.DataFrame       # stacked: station_id + timestamp + dynamic columns
    future_dynamic: pl.DataFrame     # stacked: station_id + timestamp + dynamic columns
    static: pl.DataFrame | None      # stacked: station_id + attribute columns; None if not needed
    issue_time: UtcDatetime
    forecast_horizon_steps: int
    time_step: timedelta
    forcing_route: ForcingRoute = ForcingRoute.LEGACY_SUPERSET
    time_grid: ModelTimeGrid | None = None
    secondary_dynamic: tuple[BranchFrames, ...] = ()   # Plan 805 A2b; stacked like the primary frames

    def for_station(self, station_id: StationId) -> StationInputData:
        """Slice stacked DataFrames for one station (secondary branches too)."""
        ...
```

`secondary_dynamic` (Plan 805 A2b) carries one `BranchFrames` per entry of the model's
`secondary_branches` (empty for every single-branch and native model). `GroupModelInputs` and
`StationInputData` carry it; training data does not (Plan 806). A group member dropped from the
primary frames is dropped from every secondary frame too (`_select_group_members`), and
`assemble_group_operational_inputs` stacks the per-station secondary frames per step.

**Column contracts:**

`past_targets` / `past_dynamic` / `future_dynamic`:
- First column: `timestamp` (Datetime UTC). Subsequent columns: one per canonical parameter name.
- For elevation-band models, parameter columns are band-qualified: `precipitation_band_1`,
  `temperature_band_2`, etc.
- For each parameter column `{param}`, a companion `{param}_provenance` column (Polars `Enum`
  built from `ForcingProvenance` values) tracks data origin. Helper functions in `types/model.py`:
  - `PROVENANCE_SUFFIX = "_provenance"` — suffix constant
  - `parameter_columns(df)` — returns parameter columns (excludes timestamp and provenance)
  - `forcing_provenance_columns(df)` — returns provenance columns
  - `validate_forcing_provenance(df)` — raises `ValueError` if provenance columns are incomplete or orphaned

`static`:
- One column per attribute name (e.g. `mean_elev_m`, `mean_slope`, `forest_fraction`).
  Single row per station. Values are `Float64`. Sourced from `basins.attributes` JSONB.
- `None` when the model declares no `static_features` or the station's basin has no attributes.
- **Future extension**: gridded static attributes will use a separate `static_grids: xr.Dataset | None` field.

**Stacked DataFrames (`GroupModelInputs`):** The same column contracts apply, with `station_id`
(Utf8) prepended as the first column. Column order: `station_id`, `timestamp`, then parameter
columns with companion provenance columns. For `static`: `station_id`, then attribute columns
(no timestamp). `parameter_columns(df)` excludes both `timestamp` and `station_id`.
**P9 group hindcast boundary**: group hindcast assembles `GroupModelInputs` directly
from `dict[StationId, StationModelInputs]`. Its local stack preserves already separated
past/future frames, member order, common issue/horizon/step metadata and non-None
`source_evidence` keyed by each member. Mapping keys must match input station IDs;
unsupported forcing routes are refused (hindcast currently uses `LEGACY_SUPERSET`).
Optional static frames retain their schema; `for_station()` still maps an empty static
slice to `None`. The legacy `stack_model_inputs()` in `types/model.py` remains unchanged:
it splits flat legacy forcing at `<= issue` / `> issue`. It has no production caller
after this hindcast repair; removal is not part of this change.

### StationTrainingData / GroupTrainingData

Training data containers passed to model `train()` calls.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class StationTrainingData:
    """Training features and targets for a single station."""
    past_targets: pl.DataFrame       # timestamp + target parameter columns
    past_dynamic: pl.DataFrame       # timestamp + dynamic forcing columns
    future_dynamic: pl.DataFrame     # timestamp + dynamic forcing columns (shifted for teacher forcing)
    static: pl.DataFrame | None      # single-row scalar catchment attributes; None if not needed
    time_step: timedelta
    val_start: UtcDatetime | None    # if set, data after this time is validation holdout
    time_grid: ModelTimeGrid | None = None

@dataclass(frozen=True, kw_only=True, slots=True)
class GroupTrainingData:
    """Stacked training data for a group-scoped model.

    DataFrames are stacked with a `station_id` (Utf8) column prepended.
    ``for_station()`` slices back to per-station ``StationTrainingData``.
    """
    group_id: StationGroupId
    station_ids: tuple[StationId, ...]
    past_targets: pl.DataFrame       # stacked: station_id + timestamp + target columns
    past_dynamic: pl.DataFrame       # stacked: station_id + timestamp + dynamic columns
    future_dynamic: pl.DataFrame     # stacked: station_id + timestamp + dynamic columns
    static: pl.DataFrame | None      # stacked: station_id + attribute columns; None if not needed
    time_step: timedelta
    val_start: UtcDatetime | None    # group-wide validation split
    time_grid: ModelTimeGrid | None = None

    def for_station(self, station_id: StationId) -> StationTrainingData:
        """Slice stacked DataFrames for one station."""
        ...
```

Column contracts for `past_targets`, `past_dynamic`, `future_dynamic`, and `static` match
those described above for `StationInputData`. Training always uses tabular data (no `xr.Dataset`).

### ModelDataRequirements

Declares what data a model needs. Stored on the Protocol as `data_requirements` and in
`ModelRegistryEntry`. Used by the input preparation service and model onboarding to match
stations to models.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class ModelDataRequirements:
    target_parameters: frozenset[str]          # e.g. frozenset({"discharge"})
    past_dynamic_features: frozenset[str]      # e.g. frozenset({"precipitation", "temperature"})
    future_dynamic_features: frozenset[str]    # e.g. frozenset({"precipitation"})
    static_features: frozenset[str]            # empty frozenset if none needed
    supported_time_steps: frozenset[timedelta]
    lookback_steps: int
    forecast_horizon_steps: int
    spatial_input_type: SpatialRepresentation
    ensemble_mode: EnsembleMode = EnsembleMode.SINGLE   # SINGLE: model emits one trajectory; ENSEMBLE: forcing carries member-suffixed columns, fanned out per member
    declared_aggregations: frozenset[tuple[str, AggregationMethod]] = frozenset()  # per-parameter FI-declared aggregation, e.g. frozenset({("discharge", AggregationMethod.MAX)})
    declared_lookbacks: frozenset[tuple[str, int]] = frozenset()  # forcing-only FI-declared lookback, e.g. frozenset({("precipitation", 45), ("temperature", 14)})
    required_past_targets: frozenset[str] | None = None  # None=legacy unspecified; empty=no target history
    time_grid: ModelTimeGrid | None = None
```

`ensemble_mode` (`EnsembleMode` enum: `SINGLE` | `ENSEMBLE`, mirrors the ForecastInterface `FutureKnownVariable.ensemble_mode` values) marks a model whose future-known forcing is delivered as member-suffixed columns (`precipitation_0`, `precipitation_1`, …). The FI adapter projects `ENSEMBLE` when any `future_known` variable declares it; the operational and conformance paths then fan such a model out over the members (see `services/ensemble_fanout.py`), assembling one N-member ensemble from N single-trajectory predictions. Defaulted to `SINGLE` so native single-trajectory models are unaffected. The hindcast path never fans out (reanalysis is a single teacher-forced trajectory).

`required_past_targets` projects only actual FI past-known target declarations.
It must be a subset of `target_parameters` with nonempty names. `None` preserves
legacy/native unspecified behavior; an explicit empty set declares no target
input history. This does not change artifact formats, FI declarations, or model
short/sparse-history checks.

`declared_lookbacks` (Plan 239 T1b review) carries each past **forcing** variable's OWN declared
`PastKnownVariable.lookback`. `lookback_steps` above is the MAXIMUM across every declared past
variable, because input assembly fetches one frame wide enough for all of them — judging gap
severity on that maximum reported a hole in a bucket the model never reads (a model declaring
precipitation=45 and temperature=14 flagged a 30-day-old temperature gap). Per name this is a MAX
across branches, NOT a conflict check: one variable legitimately carries different lookbacks in
different (product, time_step) branches. A declared lookback may never exceed `lookback_steps`;
`ModelDataRequirements.__post_init__` rejects that, since the assembled frame would be too narrow
to judge it. Empty means nothing was declared and consumers fall back to `lookback_steps`.

`declared_aggregations` (Plan 228 review fixer round) carries a model's per-variable FI-declared
aggregation (`PastKnownVariable.aggregation` / `FutureKnownVariable.aggregation`) into SAP3, keyed
by parameter name. A `tuple`-of-pairs `frozenset` rather than a `dict`, to keep the dataclass
hashable; `__post_init__` rejects a parameter declared with two conflicting methods. Input assembly
(`services/training_data.py::resolved_aggregation_methods`) resolves per-column aggregation for
`resample_to_time_step` by layering these declared values over the v0 name-keyed fallback table
(`_V0_AGGREGATION_FALLBACK`) — a declared value always wins, so a model that legally declares e.g.
`discharge` with `AggregationMethod.MAX` is honoured instead of silently defaulting to `MEAN`. The
FI adapter (`adapters/forecast_interface.py`) populates this from both `past_known` and
`future_known` variables, translating FI's own `AggregationMethod` enum via
`fi_aggregation_to_canonical` — a separate class from SAP3's `AggregationMethod`, so the two are
never assumed interchangeable merely because their values match. Defaults to an empty `frozenset`
so a model that declares no per-variable aggregation is unaffected.

**`supported_time_steps` for FI-adapted models (Plan 156):** the FI adapter projects this as the
`time_step` branch(es) of `InputRequirement.dynamic` whose `future_known` is non-empty — never a
past-only branch — so a downstream `next(iter(model.data_requirements.supported_time_steps))` (e.g.
`services/model_onboarding.py`, `services/onboarding.py`) cannot land on a resolution the model has
no forecast horizon at. With more than one future-forced branch (Plan 805 A2a) the FINEST step is
the primary: it is the only member of `supported_time_steps`, the only `time_grid`, and the source
of every other `ModelDataRequirements` field. Each other branch is a frozen `BranchRequirement`
(`types/model.py`: `time_step`, `time_grid`, `lookback_steps`, `forecast_horizon_steps` (None for a
past-only branch), past/future feature names, `required_past_targets`, `declared_lookbacks`,
`declared_aggregations`, `declared_units`, `unsupported_units`, `max_nan`) on the adapter's `secondary_branches`
(`secondary_branches_of(model)` returns `()` for native and single-branch models); unit,
aggregation and `max_nan` conflicts are checked per branch, never across. A past-only second
branch next to ONE future-forced branch stays constructible, is flattened into the single
projection as before, and is excluded from `supported_time_steps`. Native (non-FI) models are
unaffected — they declare `supported_time_steps` directly.

**Every `next(iter(supported_time_steps))` call site is guarded (Plan 156 follow-up):**
`resolve_single_supported_time_step()` (`services/model_onboarding.py`) replaces the five
sites that used to pick an element via `next(iter(...))` — an arbitrary, non-deterministic
choice whenever a model declared more than one supported time step. It requires exactly one
element and raises `ConfigurationError` naming the ambiguous set otherwise. Native models with
more than one genuinely supported time step (§ `ModelDataRequirements` above) still work with
`validate_compatibility`/`validate_compatibility_for_unit` (membership, not "pick one"); only
the automatic-selection call sites (synthetic smoke-test data generation, and Flow 0's
automatic model assignment/training-scope resolution when no per-station time step is
configured yet) require the singleton.

**Delivery-time guard for the accepted one-future-forced-plus-past-only shape (Plan 156
follow-up):** `ForecastInterfaceAdapter` accepts a requirement with one future-forced branch
plus a past-only branch at *construction* (needed for Plan 151's per-branch accessors), but
`_station_inputs_from_frames` — the actual predict/train delivery path — builds only ONE
`StationInputs.dynamic` entry (the branch matching the caller's `time_step`). A past-only
second branch's variables (e.g. a daily `soil_moisture`) are fetched into `past_dynamic` and
NaN-checked (both flatten across all branches), but were being silently OMITTED from what the
model actually received. `_assert_single_deliverable_dynamic_branch()` now raises
`UnsupportedModelRequirementError` the moment `predict()`/`predict_batch()` is called on such a
model (and `train()`/`retrain()`/batch hindcast for every multi-branch model, Plan 806),
instead of silently dropping the non-active branch.

**Multi-branch delivery (Plan 805 A2b):** for a model with several future-forced branches
`predict`/`predict_batch` deliver EVERY declared branch: `StationInputs.dynamic` carries the
primary step (from the primary frames) and one entry per `secondary_branches` step (from
`secondary_dynamic`), each with its own variables, lookback and future leg (a secondary
future leg is always cut to each variable's own declared `future_steps`). The FI `ModelInputs.grid`
stays the primary grid; a secondary branch's own anchor (`BranchRequirement.time_grid`) is checked
on delivery (timestamps on its grid, `max_nan` counted over its own declared window). An incomplete
secondary branch is an anticipated input failure: `predict()` returns FI `ModelFailure`
(`INPUT_DATA`, or `GRID_MISMATCH`) through the same translation as the model's own failure
(`ModelPredictionFailure`) without calling the model; `assess_group_inputs` excludes only that
station (`INPUTS_UNAVAILABLE` for absent frames, `NAN_TOLERANCE_EXCEEDED`, `CADENCE_MISMATCH`).
A series that is merely too short is the model's own `ModelFailure`. Onboarding compatibility
(`validate_compatibility_for_unit`) checks every secondary branch's units
(`BranchRequirement.declared_units` / `unsupported_units`) and past/future features.

Module: `types/model.py`

### ModelParams

```python
ModelParams = dict[str, Any]
```

Opaque at the Protocol level. Each model implementation defines its expected keys.
Validated by the model's `train()` method.

### ModelArtifact

```python
ModelArtifact = Any
```

Opaque to the system. Could be neural network weights, calibrated parameters, or any
model-specific state. Must round-trip through `serialize_artifact()` / `deserialize_artifact()`.

Module: `types/ensemble.py`, `types/model.py`

### ModelRecord

Corresponds to the `models` DB table — the persistent identity of a registered model.
Used by `ModelStore` for CRUD operations.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class ModelRecord:
    id: ModelId                       # TEXT PK — entry point name
    display_name: str
    display_name_short: str | None = None  # Optional trimmed label, 1–32 characters
    artifact_scope: ArtifactScope     # STATION or GROUP
    description: str
    created_at: UtcDatetime
```

Module: `types/model.py`

### ModelRegistryEntry

Runtime metadata for a registered model — includes `data_requirements` (feature sets,
static features, spatial input type) and supported time steps needed by the pipeline.
Superset of `ModelRecord`.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class ModelRegistryEntry:
    id: ModelId                       # TEXT PK — entry point name
    display_name: str
    display_name_short: str | None = None  # Optional trimmed label, 1–32 characters
    description: str
    artifact_scope: ArtifactScope     # STATION or GROUP — determines training and artifact granularity
    data_requirements: ModelDataRequirements
    registered_at: UtcDatetime
```

Module: `types/model.py`

### ModelArtifactRecord

Represents the `model_artifacts` DB row — metadata about a trained artifact (status,
training period, promotion audit trail). Distinct from `ModelArtifact = Any`, which is
the opaque serialized model blob.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class ModelArtifactRecord:
    id: ArtifactId
    model_id: ModelId
    station_id: StationId | None       # non-null for station-scoped models
    group_id: StationGroupId | None    # non-null for group-scoped models
    status: ModelArtifactStatus
    artifact_path: str                 # relative path to serialized artifact file
    sha256_hash: str                   # hex digest of artifact bytes (OWASP A08 integrity control)
    training_period_start: UtcDatetime | None
    training_period_end: UtcDatetime | None
    trained_at: UtcDatetime | None
    training_provenance: TrainingProvenance = TrainingProvenance.KNOWN
    promoted_at: UtcDatetime | None    # when status changed to ACTIVE
    promoted_by: UUID | None           # model admin who approved
    superseded_at: UtcDatetime | None  # when a newer artifact replaced this one
    created_at: UtcDatetime
```

Module: `types/model.py`

### ModelArtifactProvenance

Plan 157 T3 (G4/G7): marks a `model_artifacts` row as EXTERNALLY IMPORTED
rather than trained by SAP3. Presence of a `model_artifact_provenance` row
keyed by `artifact_id` is the provenance signal — absence means SAP3-trained.
`training_period_start`/`training_period_end`/`trained_at` on
`ModelArtifactRecord` are null together for explicit `unknown` imports; otherwise
all three remain required. A persisted `TrainingProvenance` discriminator and
record/database constraints enforce the pairing (migration 0088).
`imported_at` here is a deliberately SEPARATE
field from `trained_at` — conflating them would backdate the import event to
the model's external training-completion instant.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class ModelArtifactProvenance:
    artifact_id: ArtifactId
    source_repository: str | None
    source_commit: str | None
    config_hash: str | None
    imported_at: UtcDatetime
    imported_by: str | None
    notes: str | None
```

Module: `types/model.py`

### Forecast data use and consumed input lineage

`ForecastDataUse` (`types/enums.py`) has `STANDARD = "standard"`,
`EXPIRED_RATING_TEST = "expired_rating_test"`, and
`PROVISIONAL_RATING = "provisional_rating"`. This immutable axis is independent of
lifecycle, input quality and numerical QC. STANDARD does not certify validity.
`OperationalForecast.data_use` defaults to STANDARD. Test forecasts require
`input_lineage: ForecastInputLineage`; STANDARD keeps this projection absent.
`ForecastSummaryRow` carries classification but never raw lineage.

PROVISIONAL_RATING uses the explicit `kind="provisional_rating"` lineage variant.
Its `RatingInputLineage` contains immutable derived fingerprints grouped by UTC day,
accepted/rejected/extrapolated/assessed support, measured-rejection counts, warnings,
issue/weather times and actual artifact/weather identities. STANDARD cannot carry
lineage; EXPIRED_RATING_TEST cannot carry this native variant. Its existing protected
write gate remains unchanged. The native channel is default-off, uses stateless group
dispatch, and never enters standard daily attempts, alerts or publication. See
[`native-provisional-rating.md`](../native-provisional-rating.md).

`ForecastInputLineage` (`types/forecast_lineage.py`) is frozen and contains tuples of
as-used `ForecastInputSnapshot` records, `ForecastStaticAttributes`, protected provisional-discharge
fingerprints, actual contributor forecast IDs and ordered transformation versions.
Static snapshots retain each source station, explicit source/version and consumed
name/value pairs (finite numbers or explicit missing values). Names are unique and
serialization orders them deterministically; changing a value or source version
changes retry identity. Numeric consumed values use one finite-float spelling:
snapshot factories and static constructors normalize integers to floats (and signed
zero to positive zero); identity/band/member integers are unchanged. Direct serialized
snapshot construction and lineage decoding require that canonical float spelling, so
integer-spelled values refuse rather than creating a second valid identity. Overflow,
booleans and nonfinite values raise ValueError. Observation missing nulls and static
missing nulls remain null. No static discovery or assembler wiring is provided.
Snapshot factories reuse Observation, RawHistoricalForcing and WeatherForecastRecord
fields, add explicit units and exclude capture/creation clocks. Snapshots keep only
consumed records, not whole upstream files. NaN/Infinity cannot enter canonical JSON;
missing observations keep their explicit null. Serialization and SHA-256 derive from
actual canonical content, never a supplied opaque hash. Direct construction and decoding strictly parse each source kind through Pydantic
boundaries, preserve QC/gap/spatial-band invariants, and require canonical UUID/UTC
spelling. Null/malformed times raise ValueError. Duplicate full dynamic snapshots and
duplicate static (station, source, version) entries refuse. Different contents for the
same dynamic source identity are not rejected by this container. T3 must establish
actual consumed versions and resolve ambiguity; acceptance here is not version authority.
Combine consumed static
names within that one map. Input ordering is canonical;
transformation pipeline ordering remains significant. Mutable source restatements
cannot change the retained snapshot. Provisional fingerprints reference the immutable
same-gauge curve/reference/conversion records instead of copying protected payloads.

The caller must derive **complete actual consumption**, including resampling/group
contributors. Nonempty lineage does not prove completeness. Assemblers and combination
propagation are not wired by this storage slice. No production test writer is enabled.

`PgForecastStore(..., data_use=STANDARD)` binds every read/write method to one purpose.
Other-class writes refuse; other-class by-ID/evidence reads return None. Explicit
status, superseded history, summaries/counts, latest and cycle markers cannot widen
that class. STANDARD retries retain the existing four-row table. Test retries compare
lineage only after QC-conflict refusal and before IDENTICAL (Plan 327 amendment).
New persisted evidence manifests add `data_use` and `input_lineage_sha256` for both
classes. STANDARD uses `"standard"` and null respectively. These additive metadata
keys do not change STANDARD retry decisions or imply scientific validity.

Migration `0069` stores immutable classification and lineage in the same transaction
as values/evidence. Its SQL trigger checks exact per-kind key sets, JSON scalar and
metadata types, numeric bounds, QC/gap/spatial-band relationships and parseable
explicit-zone times. PostgreSQL JSON parsing is **not** the canonical Python serializer:
canonical whitespace/key order, duplicate JSON keys/source snapshots, UUID spelling and
UTC spelling are type/store-level checks, not independently certified by this trigger.
Any future non-store writer requires reviewed strict parsing/canonicalization before
a later reviewed activation replaces the deployed refusal. Structural SQL tests do not claim equivalence.

Observation and weather snapshots bind existing record ID/station/source/parameter/time
identities at insert. Referenced curves must belong to their own source station. SQL
does not compare retained values, QC or units with later-mutable current rows.
Historical forcing retains the caller-declared source/version/time snapshot and binds
its station/tenant; it does not assert persistent source-record existence. Statics bind
their source station, not an invented static-source authority. T3 must establish actual
consumption, source/version authority and completeness for all kinds.

The append-only `forecast_input_stations` join derives output stations, directly named
dynamic/static/provisional stations and each contributor's output station. Same-tenant
cross-station dependencies are valid. Composite FKs preserve station/tenant identity.
Contributor input stations are **not copied transitively**: retained contributors keep
their own protected joins. Provisional/contributor references must exist in the same
tenant; contributors must have the same class and retained evidence. Downgrade refuses
any test row or retained join. Bootstrap excludes the join from runtime reads and
revokes stale table/column grants before preflight; backup coverage remains. Generic
browser inventory/detail/rows exclude it before querying.

No runtime/operator write grants are added. A future writer needs separately reviewed
privileges and deployment-inventory activation. The unconditional INSERT guard blocks
test rows in normal owner/runtime execution, including COPY. Deliberate DBA disabling
of guards is outside the runtime threat model. Direct-reader/alert/model-state
closure remains separate work. Migration `0070` separately closes normal publication
and test reviewed/published lifecycle paths; it does not enable any TEST writer.
Revision `0071` removes runtime/PUBLIC table-wide and raw-lineage SELECT from both
forecast parent tables. API/worker readers receive explicit safe-column grants;
STANDARD store projections do not request raw lineage. Legacy forecast, dashboard and
generic browser queries filter STANDARD, including forecast-linked children and shared
blob references. This is partial T1d, not activation readiness: remaining ordinary
reader/evaluation/state holds still apply beyond
the [bounded input canaries](../standards/security.md#ordinary-input-isolation-canaries);
the named operator readers follow the [tooling contract](../standards/security.md#operator-forecast-tooling-isolation).

Contributor references initially require the same class. Mixed STANDARD/TEST
combinations are unsupported pending separately reviewed T3c handling. Never omit an
actual contributor to fit this constraint; reject/defer that combination until its
complete invalid/test lineage can be represented under the reviewed contract.

### OperationalForecast

Wraps the `forecasts` + `forecast_values` join. Contains a `ForecastEnsemble` for the
values payload.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class ForecastProvenance:
    """Forward-compatible NWP provenance value object (epic-088 M4).

    RUNOFF_ONLY carries a null reference time (there is no NWP cycle). Kept
    extensible so future degradation facts fold in here rather than sprawling
    across flat forecast fields.
    """
    nwp_cycle_source: NwpCycleSource
    nwp_cycle_reference_time: UtcDatetime | None


@dataclass(frozen=True, kw_only=True, slots=True)
class OperationalForecast:
    id: ForecastId
    station_id: StationId
    model_id: ModelId
    model_artifact_id: ArtifactId | None   # NULL for combined forecasts (no single artifact)
    issued_at: UtcDatetime
    nwp_cycle_reference_time: UtcDatetime | None  # NULL in runoff-only mode (no NWP cycle)
    nwp_cycle_source: NwpCycleSource
    representation: EnsembleRepresentation
    status: ForecastStatus
    version: int                           # optimistic locking
    warm_up_source: WarmUpSource | None    # NULL for ML models
    warm_up_state_age_hours: float | None
    observation_staleness_hours: float | None
    ensemble: ForecastEnsemble             # the values payload
    created_at: UtcDatetime
    updated_at: UtcDatetime
    qc_status: QcStatus = QcStatus.RAW            # aggregate forecast QC status
    qc_flags: tuple[QcFlag, ...] = ()              # individual rule results
    input_quality: InputQualityLevel | None = None  # None = unknown (no assessment recorded -- legacy row, Plan 253 T1a/T1b); never defaults to FULL
    input_quality_flags: tuple[InputQualityFlag, ...] = ()
    combination_strategy: str | None = None        # NULL for individual; "pooled"|"bma"|"consensus" for combined
    source_model_ids: list[ModelId] | None = None  # NULL for individual; contributing model IDs for combined
    rating_curve_id: RatingCurveId | None = None   # v1 — curve active at issued_at; NULL for direct-discharge stations (Plan 035 Task 2/4)
    evidence: ForecastEvidence | None = None        # Plan 340 T1; None for earlier in-memory callers
    weather_evidence_version: int | None = None     # immutable: NULL legacy, 1 selected
    data_use: ForecastDataUse = ForecastDataUse.STANDARD
    input_lineage: ForecastInputLineage | None = None  # required for TEST; absent for STANDARD

    @property
    def provenance(self) -> ForecastProvenance:  # read-only view over the flat provenance fields
        ...
```

`ForecastEvidence.weather_evidence_version` matches the immutable parent marker.
Selected version 1 requires a bounded, valid as-used weather snapshot even when
other evidence is incomplete. Legacy NULL markers do not require weather evidence.

**As-used evidence (Plan 340 T1).** `ForecastEvidence` is `complete` or
`evidence_incomplete` with a cause. The forecast cycle binds its pre-fetched
station thresholds before storage; direct store callers without them are marked
incomplete. The snapshot also captures effective forecast QC rules, overrides,
baselines and datum. A supplied runtime digest without retained image bytes is
marked incomplete; Plan 340 T2 can add separate append-only preservation proof,
without rewriting the capture-time status.
FI snapshots name the wrapped model class and config hash when supplied.
For deployment-owned AquaCast YAML, the manifest lists the exact configuration
digests and the snapshot records resolved inference resource settings. Raw
YAML lives in the private operator archive. Combined manifests carry the
external configuration digests of their contributors.

**Interim preservation (Plan 340 T2).** `PreservationAttestation` binds a
forecast ID, the exact capture-manifest/snapshot/artifact hashes, runtime image
ID, the digest of restored forecast output values, protected backup ID and
manifest/dump/image hashes, and restore time. The
database rejects UPDATE/DELETE/TRUNCATE. `assess_effective_preservation` returns
the immutable `capture_status` and a separate `effective_status` with remaining
reasons and attestation ID. It covers the `runtime_image_bytes_unpinned` gap
when the referenced backup is verifiable. For external AquaCast configuration
it also requires proof that every referenced YAML digest is present in the
protected archive. Other capture gaps and mismatched backups remain incomplete.
`BackupProofStatus` is `verified`, `missing`, `stale` or `invalid`. A fresh
latest backup and the configured six-year retention floor are separate
publication-activation requirements. The host `assess --forecast-id` read path
computes this view against the retained backup manifest; the authenticated
forecast API presentation is deferred to Plan 341.
Combined forecasts additionally require persisted contributor evidence; BMA
snapshots record global eligibility order and sample counts even when a model
contributes only another parameter.
`PgForecastStore.store_forecast()` commits forecast, values, blob
payloads and one evidence row atomically. `PgForecastStore.fetch_evidence(id)`
returns the immutable manifest, threshold JSON and verified compressed input
and artifact bytes; `None` means no such forecast ID, while an older forecast
without a row returns `pre_capture_forecast`. This capture slice adds no public
API route.

For operators, these are three distinct questions: `capture_status` is the
unchanging result at forecast creation; `effective_status` says whether later
verified retained material closes the image-byte gap; `BackupProofStatus` on
an attestation checks that particular retained bundle without an age limit.
The separate latest-backup `health` check enforces freshness. A complete
capture or effective assessment alone does not open a publication route.
`assess --forecast-id` is host-only in Plan 340; a missing evidence row on a
pre-0057 forecast is not inferred to be complete from current observation or
weather tables. This contract supports diagnosis of as-used inputs, not an
implemented model replay or outcome-verification service.

### RejectedForecast (Plan 404 T1/T2)

A QC-rejected member or group-station forecast (`QC_FAILED`) is never a
`forecasts` row (D1/D2) — it is recorded, every parameter's own verdict and
flags, in the separate append-only `rejected_forecasts` table.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class RejectedParameterPayload:
    """One parameter of a rejected assignment. `ensemble` is the RAW
    ensemble, as `forecasts` would store it — not the datum-shifted copy
    QC checked. Built by the service the moment a rejection happens: no
    __post_init__ validation, no copying — building this cannot raise."""
    ensemble: ForecastEnsemble
    qc_status: QcStatus
    qc_flags: tuple[QcFlag, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class RejectedAssignmentPayload:
    """A rejected member or group-station forecast assignment (D1-D3).
    group_id is None for a member (station) rejection."""
    station_id: StationId
    model_id: ModelId
    model_artifact_id: ArtifactId | None
    issued_at: UtcDatetime
    parameters: tuple[RejectedParameterPayload, ...]
    group_id: StationGroupId | None = None
    data_use: ForecastDataUse = ForecastDataUse.STANDARD
    input_lineage: ForecastInputLineage | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class RejectedForecastEntry:
    """One buffered rejection, tagged with the flow run's attempt_id (D5) —
    the unit RejectedForecastStore.write_batch accepts."""
    attempt_id: UUID
    payload: RejectedAssignmentPayload


@dataclass(frozen=True, kw_only=True, slots=True)
class PersistedRejectedForecast:
    """One row of rejected_forecasts, as a read returns it. `values` is
    keyed by member id or quantile level (as a string), each holding its
    OWN (valid_time, value) pairs in chronological order — series need not
    share a timeline."""
    id: RejectedForecastId
    attempt_id: UUID
    recorded_at: UtcDatetime
    station_id: StationId
    model_id: ModelId
    model_artifact_id: ArtifactId | None
    group_id: StationGroupId | None
    issued_at: UtcDatetime
    parameter: str
    representation: EnsembleRepresentation
    units: str
    time_step_seconds: int
    qc_status: QcStatus
    qc_flags: tuple[QcFlag, ...]
    values: dict[str, tuple[tuple[UtcDatetime, float], ...]]
    data_use: ForecastDataUse = ForecastDataUse.STANDARD
    input_lineage: ForecastInputLineage | None = None
```

Module: `types/rejected_forecast.py`.

**Committed rejected writes**: the optional `CommittedRejectedForecastWriter`
protocol exposes `write_committed(entry) -> dict[ForecastOutputKey, RejectedForecastId]`.
`ForecastOutputKey` (`types/forecast_reference.py`) contains station, model, UTC issue
time and parameter. `PgRejectedForecastStore` implements this synchronous operation;
it returns only after commit and rejects empty/duplicate parameter mappings.
Purpose/lineage guards remain unchanged. This capability is separate from ordinary
best-effort capture and does not establish evaluation eligibility. See
[daily evaluation forecasts](../daily-evaluation-forecasts.md).

**RejectedForecastStore Protocol** (`protocols/stores.py`):

```python
@runtime_checkable
class RejectedForecastStore(Protocol):
    @property
    def data_use(self) -> ForecastDataUse: ...
        # Read-only construction-time purpose, identical in Pg and Fake.

    def write_batch(
        self, entries: Sequence[RejectedForecastEntry], *, abandon: threading.Event
    ) -> None: ...
        # One run's whole batch, all rows or none (D5). Builds the rows
        # (value encoding included), inserts them, then — still inside the
        # transaction — checks `abandon` and raises `CaptureAbandonedError`
        # if set, immediately before COMMIT (D6).

    def fetch_latest_rejected_forecast_at(
        self,
        station_id: StationId,
        model_id: ModelId,
        as_of: UtcDatetime,
        group_ids: tuple[StationGroupId, ...],
    ) -> PersistedRejectedForecast | None: ...
        # Bounded to one purpose-scoped row with issue/recording <= as_of.
        # Configured groups or unknown legacy group only; same newest-first order.
        # Stored diagnostic evidence, never scheduled acceptance authority.

    def fetch_rejected_forecasts(
        self,
        station_id: StationId,
        start: UtcDatetime,
        end: UtcDatetime,
        model_id: ModelId | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[PersistedRejectedForecast], int]: ...
        # start <= issued_at < end (half-open); newest first —
        # (issued_at DESC, recorded_at DESC, id DESC).
```

`PgRejectedForecastStore` (`store/rejected_forecast_store.py`) is the
production implementation. Like `FakeRejectedForecastStore`, it binds reads, counts
and writes to its constructor's `data_use` (STANDARD default). `write_batch` validates
all entry payload purposes and lineage before encoding any values or opening its
transaction. Payload construction remains non-throwing. TEST requires typed
`ForecastInputLineage` and at least one QC_FAILED parameter in the assignment;
other parameters retain their own passed/suspect/unchecked verdicts. Passing-only
invalid output is not a rejection. STANDARD retains its existing capture semantics
and cannot carry test lineage. `RejectedForecastEntry` carries these facts through
its payload. Read rows retain the canonical lineage and immutable class.

Migration `0070` adds both rejection columns and an unconditional TEST INSERT/COPY
refusal for owner/runtime execution. No activation capability or grant is added.
The existing append-only guard also protects class and lineage. SQL checks only
nonempty top-level lineage shape; canonical parsing belongs to the typed boundary.
Rejection SQL source-identity/tenant linkage and actual-consumption completeness
remain **preactivation holds**, not established by this schema. Revision `0071` protects
both raw lineage columns with explicit safe-column runtime SELECT grants and matching
STANDARD projections. Generic browser queries exclude TEST rows and raw lineage.
This partial T1d boundary does not close the remaining reader or activation holds.
No TEST data can enter through normal execution while the refusals remain.

Its constructor's `transaction_factory` has NO
default — every caller passes it explicitly: the flow's production bundle
(`flows/_db.py::make_pg_stores`) builds one dedicated `NullPool` engine via
`rejected_capture_transaction_factory(url)` (a 5s connect timeout, never
the shared AUTOCOMMIT connection); `api/deps.py` passes `None` — the API
never writes this store, and a write on a store built with `None` raises
`ConfigurationError`. The migration (0065) adds a role-independent
append-only guard (UPDATE/DELETE/TRUNCATE refused even for the table
owner, mirroring migration 0057's `forecast_evidence` trigger).
`sapphire_worker` retains INSERT; API/worker reads use explicit safe-column SELECT,
not blanket table SELECT. Neither role can read `input_lineage`. STANDARD store reads
project NULL for that column; approved backup and owner access remain unchanged.

**Flow-side capture (D5/D6, `flows/run_forecast_cycle.py`).** The flow
mints one `attempt_id` per execution (bound into the structlog context for
the run's duration), collects rejected payloads into an in-memory buffer
immediately after each of `run_all_station_forecasts_per_track`,
`run_all_station_forecasts`, the PRIMARY-mode `run_station_forecast`
wrapper and `run_group_forecast` returns — before any early exit — and
writes the whole buffer once, in the flow's outermost `finally`, after
whichever `FORECAST_FRESHNESS` heartbeat the run emitted (or none, on an
aborting exit). The write runs on a daemon thread the flow joins for at
most `REJECTED_CAPTURE_DEADLINE_S` (10s, read at call time — never a
default argument); a timeout sets a shared `threading.Event` and logs
`rejected_forecast.write_timed_out` without waiting further — the store
checks that event just before `COMMIT` and rolls back if set. A store
failure logs `rejected_forecast.write_failed` once per buffered entry. The
capture is best-effort: it can never affect `forecasts_stored`, alerting
or the cycle's own result — the ONE deliberate broad `except` on the flow
path (`docs/conventions.md` § Flow-level strategy). On the group path, an
error in a later station's build after an earlier one was already
rejected raises `GroupForecastError` (carrying the rejections gathered so
far plus the original exception) rather than losing them silently.

### HindcastForecast

Wraps `hindcast_forecasts` + `hindcast_values`. No publication lifecycle.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class HindcastForecast:
    id: HindcastForecastId
    station_id: StationId
    model_id: ModelId
    model_artifact_id: ArtifactId
    hindcast_step: UtcDatetime             # the simulated issue time
    forcing_type: ForcingType
    representation: EnsembleRepresentation
    hindcast_run_id: UUID                  # groups all steps of one hindcast execution
    ensemble: ForecastEnsemble             # the values payload
    created_at: UtcDatetime
    qc_status: QcStatus = QcStatus.RAW            # aggregate forecast QC status
    qc_flags: tuple[QcFlag, ...] = ()              # individual rule results
```

Module: `types/forecast.py`

### ForeignForecast

Published forecast pulled from an upstream SAPPHIRE instance for transboundary display.
DB tables deferred — types and protocols only for v0 (see `v0-scope.md` §B).

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class ForeignForecast:
    id: ForeignForecastId
    station_id: StationId              # must reference a foreign-owned station
    upstream_instance_url: str         # e.g., "https://sapphire.kyrgyzstan.gov"
    upstream_station_id: str           # upstream's UUID as string (not our StationId)
    upstream_forecast_id: str          # upstream's forecast UUID as string
    issued_at: UtcDatetime
    valid_from: UtcDatetime            # denormalized from ensemble for range queries
    valid_to: UtcDatetime
    representation: EnsembleRepresentation
    status: ForeignForecastStatus
    ensemble: ForecastEnsemble
    fetched_at: UtcDatetime            # when we pulled it (staleness detection)
    created_at: UtcDatetime
```

Module: `types/forecast.py`

### WeatherForecastRecord

Matches the `weather_forecasts` table — one row per NWP value.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class WeatherForecastRecord:
    id: UUID
    station_id: StationId
    nwp_source: str
    cycle_time: UtcDatetime
    valid_time: UtcDatetime
    parameter: str
    spatial_type: SpatialRepresentation
    band_id: int | None                    # non-null when spatial_type == ELEVATION_BAND
    member_id: int | None
    value: float
    is_gap: bool = False                   # v1 (Flow 11): omit from v0 DB schema; default allows v0 construction without these fields
    gap_status: Literal["recovered", "unrecoverable"] | None = None  # v1 (Flow 11): default allows v0 construction
    created_at: UtcDatetime
```

Module: `types/weather.py`

### RawHistoricalForcing / HistoricalForcingRecord

Input and persistent forms of historical weather forcing used for model training and hindcasts.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class RawHistoricalForcing:
    station_id: StationId
    source: str              # "camels-ch", "era5", "era5-land", "smn"
    version: str             # dataset version tag
    valid_time: UtcDatetime
    parameter: str
    spatial_type: SpatialRepresentation
    band_id: int | None      # non-null when spatial_type == ELEVATION_BAND
    member_id: int | None    # None=deterministic, 0=control, 1..N=ensemble members
    value: float

@dataclass(frozen=True, kw_only=True, slots=True)
class HistoricalForcingRecord:
    id: HistoricalForcingId
    station_id: StationId
    source: str
    version: str
    valid_time: UtcDatetime
    parameter: str
    spatial_type: SpatialRepresentation
    band_id: int | None
    member_id: int | None
    value: float
    created_at: UtcDatetime
```

`RawHistoricalForcing` is the unpersisted form (adapter output / pre-insert). `HistoricalForcingRecord` is the persisted form with DB-assigned `id` and `created_at`. The natural key is `(station_id, source, version, valid_time, parameter, spatial_type, band_id, member_id)`.

Module: `types/historical_forcing.py`

### SkillScore

Narrow/tall design — one row per metric per stratum.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class SkillScore:
    id: UUID
    station_id: StationId
    model_id: ModelId
    parameter: str
    model_artifact_id: ArtifactId | None   # NULL for combined-model skill rows
    skill_source: SkillSource
    forcing_type: ForcingType | None       # NULL for operational
    computation_version: int
    computed_at: UtcDatetime
    lead_time_hours: int
    season: str | None                     # NULL = all-season
    flow_regime: FlowRegime | None         # NULL = all-regime
    flow_regime_config_id: UUID | None     # FK → flow_regime_configs.id (NULL when flow_regime is NULL)
    metric: str                            # e.g. "crps", "nse", "kge", "bss", "sharpness_p10_p90", "sharpness_p25_p75", "ensemble_range"
    score: float
    sample_size: int
    freshness: SkillFreshness              # STALE when underlying data changed; cleared by Flow 10 step S.6
    eval_period_start: UtcDatetime
    eval_period_end: UtcDatetime
    created_at: UtcDatetime
    # Plan 228 per-run scope: part of the natural key (migration 0052) so two
    # (time_step, phase) cohorts never collide under `ON CONFLICT DO NOTHING`.
    # Defaulted (86400 / None) so call sites indifferent to cohort
    # distinctness need no changes; `compute_skill_for_station` sets the real
    # resolved value from `validate_homogeneous_time_step_and_phase`.
    time_step_seconds: int = 86400
    phase_offset_seconds: int | None = None  # UTC-calendar-grid phase offset (µs÷1e6); NULL = no valid_time
    # Plan 235 D1: the logical-recompute identity. `None` marks a pre-Plan-235
    # baseline row (deterministic read semantics via `latest_generation_predicate`,
    # not backfilled). NOT a foreign key to `skill_generations.id` — see that
    # table's note. Set by `flows.compute_skills`, never by the store.
    generation_id: UUID | None = None
```

### SkillDiagram

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class SkillDiagram:
    id: UUID
    station_id: StationId
    model_id: ModelId
    parameter: str
    model_artifact_id: ArtifactId | None   # NULL for combined-model skill rows
    skill_source: SkillSource
    computation_version: int
    lead_time_hours: int
    season: str | None
    flow_regime: FlowRegime | None
    flow_regime_config_id: UUID | None     # FK → flow_regime_configs.id (NULL when flow_regime is NULL)
    diagram_type: Literal["reliability", "roc", "rank_histogram"]
    threshold_level: str | None            # danger level name (for ROC/BSS diagrams)
    data: dict                             # diagram-specific structure (validated at boundary)
    eval_period_start: UtcDatetime
    eval_period_end: UtcDatetime
    created_at: UtcDatetime
    # Plan 228 per-run scope: see `SkillScore.time_step_seconds` above.
    time_step_seconds: int = 86400
    phase_offset_seconds: int | None = None
    # Plan 235 D1: see `SkillScore.generation_id` above.
    generation_id: UUID | None = None
```

Module: `types/skill.py`

---

## Protocols

### CHWRR forecast publication ledger (Plan 341 T2)

`types/forecast_publication.py` defines `PublicationKey`, `PublishRequest`,
`WithdrawRequest`, `PublicationDecision` and `PublicationSelection` as frozen
domain values. The action enum is `publish | withdraw`; a publish decision
records `preservation_at_publish = verified | backup_pending`. Withdrawal
requires a reason code (`incorrect_forecast | data_error | other`) and text.
`PublicationDecisionId` is distinct from `ForecastId`.

`PgForecastPublicationStore.publish(request, principal, decision_id, now)`
rechecks the named human's current station `review` and `publish` grants,
serializes the idempotency key and selection, locks the forecast row, rejects
stale/superseded/QC-failed candidates, checks evidence and trusted backup
health, then writes selection, decision, audit and feed event atomically.
The evidence manifest carries the output row count and ordered SHA-256;
publication recomputes and compares them. Trusted database lock functions
hold the human/grant and forecast locks without general API UPDATE rights.
A per-forecast proof assessment is valid for a pending publish decision only
when it names that exact decision ID. It does not expire merely because the
backup ages; current global backup health has its own freshness window. A later
`backup_pending` publication of the same forecast needs a later decision-linked proof.
`withdraw(...)` retains history, tombstones the forecast ID, and clears the
selection only if that ID is current; it works during backup outage. Exact
actor/tenant/action/key replay follows authorization and precedes live
eligibility checks. A changed payload or stale expected version conflicts.
Linked current warnings block replacement/withdrawal until Plan 342 supplies
the joint transaction. The T2 store has no HTTP route; T3 defines request and
response schemas and consumer visibility.

**Pending publication preservation (Plan 341 T2b).** The backup worker exports
a repeatable-read database snapshot, enumerates every unproved publication
decision ID and forecast ID in that snapshot and passes the snapshot ID to
`pg_dump`. Manifest schema 2 records those IDs, publication time and exact capture, snapshot,
output, artifact and runtime-image identities. A clean restore verifies each
chain and the complete pending-ID set before the host appends individual
attestations. The host-only projection links each verified proof row to its
captured decision ID and records backlog status in one transaction. A later
publication of the same forecast cannot inherit an earlier decision's proof.
A publication after the dump cutoff stays pending
for the next backup; a pending manifest can be reconciled after an interruption.

### ForecastModel

Moved from architecture-context.md "Model Protocol" section.

Two Protocols split by artifact scope. `StationForecastModel` predicts per-station; `GroupForecastModel` predicts in batch via `predict_batch()`. Both share `serialize_artifact()` and `deserialize_artifact()`.

```python
from typing import Protocol, Any, runtime_checkable
from datetime import timedelta
import random

@runtime_checkable
class StationForecastModel(Protocol):
    """Model trained independently per station (conceptual models like GR4J, HBV)."""
    artifact_scope: ArtifactScope          # must be ArtifactScope.STATION
    data_requirements: ModelDataRequirements

    def train(self, data: StationTrainingData, params: ModelParams, rng: random.Random) -> ModelArtifact: ...
    def predict(
        self,
        artifact: ModelArtifact,
        inputs: StationModelInputs,
        rng: random.Random,
        prior_state: bytes | None = None,
    ) -> tuple[dict[str, ForecastEnsemble], bytes | None]: ...
    def serialize_artifact(self, artifact: ModelArtifact) -> bytes: ...
    def deserialize_artifact(self, raw: bytes) -> ModelArtifact: ...

@runtime_checkable
class GroupForecastModel(Protocol):
    """Model trained on a group of stations (ML models like LSTM, transformer)."""
    artifact_scope: ArtifactScope          # must be ArtifactScope.GROUP
    data_requirements: ModelDataRequirements

    def train(self, data: GroupTrainingData, params: ModelParams, rng: random.Random) -> ModelArtifact: ...
    def predict_batch(
        self,
        artifact: ModelArtifact,
        inputs: GroupModelInputs,
        rng: random.Random,
    ) -> dict[StationId, tuple[dict[str, ForecastEnsemble], bytes | None]]: ...
    def serialize_artifact(self, artifact: ModelArtifact) -> bytes: ...
    def deserialize_artifact(self, raw: bytes) -> ModelArtifact: ...

# Union type for the orchestration layer to dispatch on
ForecastModel = StationForecastModel | GroupForecastModel


# --- Plan 399 — OPTIONAL warm-start (fine-tune) capability ---------------------
#
# A model MAY support continuing from an existing artifact instead of training
# from scratch. These are SEPARATE, OPTIONAL protocols: the Swiss statistical
# models implement none of this and satisfy the two protocols above unchanged.
#
# Mirrors ForecastInterface's `RetrainableModel`, which aquacast already
# implements. SAP3 REFUSES a retrain on a model that does not support it
# (`WarmStartUnsupportedError`) rather than falling back to `train` — a
# deliberate divergence from the FI contract comment, recorded in
# `docs/fi-issues/004`: a silent from-scratch retrain would discard the
# pre-training that motivates fine-tuning, and the resulting artifact would be
# indistinguishable from a fine-tuned one.

@runtime_checkable
class RetrainableStationModel(Protocol):
    def retrain(
        self,
        base_artifact: ModelArtifact,
        data: StationTrainingData,
        params: ModelParams,
        rng: random.Random,
    ) -> ModelArtifact: ...

@runtime_checkable
class RetrainableGroupModel(Protocol):
    def retrain(
        self,
        base_artifact: ModelArtifact,
        data: GroupTrainingData,
        params: ModelParams,
        rng: random.Random,
    ) -> ModelArtifact: ...
```

⛔ **Do NOT decide warm-start support with `isinstance(model, RetrainableStationModel)`.**
A wrapped ForecastInterface model arrives as `ForecastInterfaceAdapter`, which has
no `__getattr__` passthrough and defines `retrain` unconditionally — so a
structural check is `True` for **every** FI model, including one whose inner model
cannot retrain, and the refusal never fires for the only case it exists for. Ask
`services/training.py::supports_warm_start()`, which reads the INNER model through
the adapter's `supports_warm_start` proxy (the same precedent as its `config_hash`
and `config_path` proxies — Plan 405 T2 added the latter so the donor's config
PATH can be recorded; without an explicit property it reads `None` for every FI
model).

**Provenance.** A retrained artifact records what it came from in
`model_artifact_warm_start` (Plan 399, migration 0060) — the donor artifact, the
donor's config path and hash, the donor's params path, and the config the run
used. ⭐ **Plan 405 T2**: where the donor's hash is COMPARABLE — an imported
donor, or a retrain whose own record was verified when it was produced — a
mismatch against the installed template raises `ConfigurationError` before
training. ⚠️ **A path is never recorded on a MISMATCH — but "only on a match" is
too strong**: a verified retrain's carried path comes forward even when the model
declares no hash to compare, and for an IMPORTED donor with no declared hash the
path is withheld with a reason. ⚠️ For a retrain whose own record carries a NULL
path — or, unreachably, both a path and an "unknown" reason — the carried hash
describes an ANCESTOR or is self-contradictory, so there is nothing valid to
compare and the record stays NULL-with-a-reason. A SIDE TABLE: `model_artifacts` gains no column. The donor reference is
`RESTRICT` — deleting a base artifact something was fine-tuned from is refused,
because a cascade would destroy the only answer to "what was this fine-tuned
from?". UNKNOWN and known-absent are distinct states and each NULL carries a
reason.

Models are pure functions — no DB, no I/O. Artifact serialization is the model's
responsibility; artifact *persistence* (reading/writing files) is the caller's.

**`predict()` / `predict_batch()` return type** — `dict[str, ForecastEnsemble]` maps target
parameter name (e.g. `"discharge"`) to its ensemble. Multi-target models populate multiple
keys. Single-target models return a single-entry dict.

**Key difference — training**: `StationForecastModel.train()` receives single-station
`StationTrainingData`; `GroupForecastModel.train()` receives `GroupTrainingData` with stacked
data for all stations in the group. The orchestration layer (Flow 6/9 T.2–T.3) checks
`artifact_scope` to dispatch.

**Key difference — prediction**: Orchestration dispatches on `artifact_scope`:
- *Station models* → `predict()` per station. Accepts optional `prior_state` (opaque bytes
  from a previous run). Models that maintain internal state (conceptual, hybrid) return
  `(ensembles, updated_state)`. Stateless models return `(ensembles, None)`.
- *Group models* → single `predict_batch()` call per (model, group). Receives
  `GroupModelInputs` (stacked), returns `dict[StationId, tuple[dict[str, ForecastEnsemble], bytes | None]]`.
  ML models access station identity via `GroupModelInputs.station_ids` or the `station_id`
  argument passed to `for_station()`. No `prior_state` input — ML models are stateless. A
  single-station group is a single-key result dict (no special case).

The caller persists state via `ModelStateStore`.

Module: `protocols/forecast_model.py`

### ForecastInterfaceAdapter

`ForecastInterfaceAdapter` is SAP3's single conformance boundary for external
`forecastinterface.ForecastModel` implementations. The wrapper satisfies
`StationForecastModel` or `GroupForecastModel` depending on FI `artifact_scope`,
projects FI `InputRequirement` into SAP3 `ModelDataRequirements`, converts SAP3
training/prediction inputs into FI `ModelInputs`, converts FI `VariableOutput`
into `ForecastEnsemble`, and bridges FI gauge-code station keys back to SAP3
`StationId` values.

Total FI failures (`ModelFailure`, empty `ModelOutput.variables`, or all
`VariableStatus.FAILURE` outputs) raise `ModelOutputError` (defined below) so
callers see the same total-failure signal as native SAP3 models. FI-wrapped
GROUP models run through the operational GROUP path in Flow 1.

Module: `adapters/forecast_interface.py`

---

### Recap Gateway polygon metadata and client boundary

SAP3-owned typed metadata and structural Protocols for the `recap-dg-client` Data
Gateway forcing adapters. These let `adapters/recap_gateway.py` name **no**
`recap-dg-client` symbol — the injected client is duck-typed structurally, and returned
DataFrames are validated at the boundary. Empirically grounded in the private
`hydrosolutions/recap-dg-client` clone; the authoritative, empirically-grounded adapter
contract lives in Plan 081 (§Contract-Fit Review and §Adapter Decisions).

```python
GatewayHruName = NewType("GatewayHruName", str)      # registered HRU/gpkg filename
GatewayPolygonName = NewType("GatewayPolygonName", str)  # per-polygon Gateway feature name

@dataclass(frozen=True, kw_only=True, slots=True)
class GatewayPolygonRef:
    hru_name: GatewayHruName
    polygon_name: GatewayPolygonName
    station_id: StationId
    spatial_type: SpatialRepresentation
    band_id: int | None  # None for BASIN_AVERAGE (Nepal v1 is basin-average-only)

@runtime_checkable
class GatewayPolygonResolver(Protocol):
    def resolve(self, source: StationWeatherSource) -> GatewayPolygonRef | None: ...
```

`GatewayPolygonResolver` is a 1:1, basin-average-only resolver (a basin-average station
occupies exactly one polygon, `band_id is None`). A `None` return is a resolver **miss**
(unmappable / not-yet-onboarded station) that the adapter **skips-and-logs**; the concrete
production resolver is owned by DHM onboarding (Flow 5), not by Plans 081/082. The
elevation-band widening (list return) is a deferred future seam.

```python
@runtime_checkable
class EcmwfApiLike(Protocol):
    def ifs_forecast(self, *, variable: str, run_date: object, hru_code: str,
                     ifs_type: str, member: str | None = None,
                     **kwargs: object) -> object: ...
    def era5_land_reanalysis(self, *, variable: str, start_date: object,
                             end_date: object | None = None, hru_code: str,
                             **kwargs: object) -> object: ...

@runtime_checkable
class SnowApiLike(Protocol):
    def reanalysis(self, *, hru_code: str, variable: str, start_date: object,
                   end_date: object, **kwargs: object) -> object: ...

@runtime_checkable
class RecapClientLike(Protocol):
    ecmwf: EcmwfApiLike
    snow: SnowApiLike
```

`RecapClientLike` (+ its `EcmwfApiLike` / `SnowApiLike` sub-Protocols) describes exactly the
injected-client call surface both adapters use. All four are `@runtime_checkable`. The
`recap-dg-client` error classes are intentionally **not** SAP3 types — the error mapper reads
their discriminators structurally via `getattr` and takes a plain `BaseException`.

`GatewayResolutionError(AdapterError)` carries a typed `station_id` (the `DiskSoftLimitError`
typed-kwargs precedent) and is raised by an adapter **only** when every station in a batch is
unmappable; per-station resolver misses are skipped-and-logged, not raised.

Module: `adapters/recap_gateway.py`

### RecapGatewayForecastAdapter

Wraps an injected `RecapClientLike` and satisfies `WeatherForecastSource`
(`fetch_forecasts(...) -> dict[StationId, WeatherForecastResult]`) without changing the
Protocol signature. `NWP_SOURCE: ClassVar[str] = "ifs_ecmwf"` — the forecast storage key that
every produced forecast record's `nwp_source` must equal (correct-by-construction: this is the
single forecast-path value). Fetches ECMWF IFS forecasts (HRES `fc` = `member_id=0`, `pf`
1..50 = `member_id=1..50` → 51-member ENS), converting units at the boundary (K→°C, m→mm).

Module: `adapters/recap_gateway.py`

### RecapGatewayReanalysisAdapter

Wraps an injected `RecapClientLike` and satisfies `WeatherReanalysisSource`
(`fetch_reanalysis(...) -> list[RawHistoricalForcing]`) without changing the Protocol
signature. `NWP_SOURCE: ClassVar[str] = "era5_land"` — the reanalysis selector Flow 6 keys on.
Fetches ERA5-Land (`ecmwf.era5_land_reanalysis`) and historical Snowmapper (`snow.reanalysis`)
forcing, tagging endpoint provenance into `RawHistoricalForcing.source`
(`recap_era5_land_reanalysis` / `recap_snow_reanalysis`).

**Why two adapter classes, not one.** A single adapter carrying both Protocols would need one
`NWP_SOURCE` that is simultaneously the IFS forecast storage key and the ERA5-Land reanalysis
selector — a dual identity impossible to satisfy honestly. Splitting them mirrors the Swiss
path (`MeteoSwissNwpAdapter` forecast-only, `MeteoSwissOpenDataReanalysisAdapter`
reanalysis-only) and makes each `NWP_SOURCE` unambiguous.

`fetch_snow_reanalysis(station_configs, start, end, variables=None) -> SnowReanalysisFetchResult`
(Plan 146 D5) is a NEW method, deliberately NOT part of `WeatherReanalysisSource` — mirrors
`RecapGatewayForecastAdapter.fetch_snow_forecast`'s reasoning: per-`(hru, variable)`
containment of a Gateway `source_data_missing`/`subscription_not_found` gap, which the
Protocol-locked `list[RawHistoricalForcing]` return of `fetch_reanalysis` cannot express.
`SnowReanalysisFetchResult` (`types/weather.py`) additionally carries `attempted` (the
per-HRU request denominator), `resolved` (station → HRU, authoritative), and `skipped`
(station → drop reason) — the dedicated `ingest-recap-reanalysis` flow's health
classification and station-resolution reconciliation. `RawHistoricalForcing.source` for a
Snowmapper row is `recap_snow_reanalysis` — the persisted literal backing the
`ForcingSource.RECAP_SNOW_REANALYSIS` provenance member (`types/forcing_sources.py`).

Module: `adapters/recap_gateway.py`

### §5a mapping table + store-backed resolver (Plan 082 Task 2D)

`GatewayPolygonResolver` (above) has a Protocol only in Plan 081. Plan 082 ships the
concrete production resolver, backed by an additive persistence table
(`docs/requirements/04-basin-static-artifact-contract.md` §5a):

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class GatewayPolygonBindingRow:
    station_id: StationId
    basin_id: BasinId
    gateway_hru_name: str
    name: str
    spatial_type: SpatialRepresentation
    band_id: int | None

@runtime_checkable
class GatewayPolygonBindingStore(Protocol):
    def fetch_bindings_for_station(self, station_id: StationId) -> list[GatewayPolygonBindingRow]: ...
    def store_binding(self, binding: GatewayPolygonBindingRow) -> None: ...

class StoreBackedGatewayPolygonResolver:
    def __init__(self, store: GatewayPolygonBindingStoreLike) -> None: ...
    def resolve(self, source: StationWeatherSource) -> GatewayPolygonRef | None: ...
```

Table `recap_gateway_polygon_bindings`, keyed `station_id + gateway_hru_name + name`
(migration `0032`). Schema + reader owned by Plan 082; **rows populated by Plan 120**'s
basin/static package importer — until populated, `resolve()` returns `None` for every
station (fixture-tested now; production readiness gated on Plan 120). Only
`BASIN_AVERAGE` bindings resolve (Recap v1 is basin-average-only); a station with only
`ELEVATION_BAND` rows resolves to `None`.

Modules: `types/station.py` (`GatewayPolygonBindingRow`), `protocols/stores.py`
(`GatewayPolygonBindingStore`), `store/recap_gateway_polygon_store.py`
(`RecapGatewayPolygonStore`), `adapters/recap_gateway.py`
(`StoreBackedGatewayPolygonResolver`).

### RecapAuthError + snow-forecast fetch (Plan 082 Task 2G / 2H-snow)

`RecapAuthError(AdapterError)` carries `status_code: int | None`; `_map_recap_error` maps
`getattr(exc, "status_code", None) in (401, 403)` to it (checked after the
`source_data_missing`/config-error discriminators, so a structured validation error with
an incidental 401 still maps to `RecapConfigurationError`, the more specific category).

`SnowApiLike` widens with `forecast(*, hru_code, variable, run_date, run_hour: int = 0,
**kwargs) -> object`, matching the client's `snow.forecast` (0/6/12/18Z).
`RecapGatewayForecastAdapter.fetch_snow_forecast(station_configs, cycle_time,
required_snow: Mapping[StationId, frozenset[str]] | None = None) ->
SnowForecastFetchResult` (`types/weather.py`) is a SEPARATE method, **not** part of
`WeatherForecastSource` — exposed to callers via the narrow `SnowForecastSource`
capability Protocol (`protocols/adapters.py`, `isinstance`-gated, requires
`required_snow`). Snow forecasts are deterministic (`member_id=None`), fetched
independently from the 51-member IFS `fetch_forecasts`. `required_snow` (Plan 145
wiring, review fold-in) scopes each HRU's Gateway calls to the UNION of canonical
variables its resolved stations actually need — a station requiring only `swe` never
triggers an `hs`/`rof` call; `None` (the default) preserves the unscoped
fetch-every-variable behaviour for callers without a precomputed map. No
resample/broadcast happens in the adapter; `services/operational_inputs.py
._broadcast_deterministic_features_to_members` performs the daily-snow → sub-daily
51-member IFS broadcast at model-input-assembly time. Wired into the Flow-1 Phase-A
task (`_fetch_nwp_task`, `flows/run_forecast_cycle.py`) behind the `SnowForecastSource`
capability check; storage + broadcast + the `snow_unavailable` cycle outcome are all
live (Plan 145).

Module: `adapters/recap_gateway.py`, `protocols/adapters.py`, `types/weather.py`,
`services/operational_inputs.py`, `flows/run_forecast_cycle.py`.

### RecapGatewayConfig + coverage manifest (Plan 082 Tasks 2A / Phase 3)

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class RecapGatewayConfig:
    base_url: str
    timeout_s: int
    verify_tls: bool
    staleness_threshold_hours: float
    hru_metadata_source: str
    max_retries: int
    # Optional; default DEFAULT_MAX_CYCLE_AGE_HOURS = 18.0 (3 IFS cycles).
    # The fallback probe bound: how far `resolve_latest_cycle` walks back from
    # the nominal IFS cycle before degrading to runoff-only (Task 2B/2D).
    max_cycle_age_hours: float = 18.0

def load_recap_api_key(*, secret_path: Path | None = None) -> str: ...
def build_recap_client_config(*, api_key: str, config: RecapGatewayConfig) -> ApiClientConfig: ...
def load_recap_gateway_config(config_path: Path) -> RecapGatewayConfig: ...
```

`load_recap_api_key` reads the `sapphire_dg_api_key` Docker secret file (default
`/run/secrets/sapphire_dg_api_key`), then the file named by `RECAP_API_KEY_FILE`, then the
`RECAP_API_KEY` env var for local dev — never logged. `[adapters.recap_gateway]` TOML section is validated
independently of `[adapters.weather_forecast]`'s MeteoSwiss-only fields (Task 2C's
`type` selector branches on this).

Coverage (Gateway exposes none — SAP3-side supervised manifest):

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class GatewayCoverageKey:  # member_id deliberately NOT part of the key
    gateway_hru_name: str
    name: str
    dataset: str
    variable: str
    band_id: int | None

@dataclass(frozen=True, kw_only=True, slots=True)
class GatewayCoverageSpan:
    start: UtcDatetime
    end: UtcDatetime

def coverage_spans_window(manifest, requested_window, required_keys: list[GatewayCoverageKey]) -> bool: ...
def assert_returned_span_covers_request(requested: GatewayCoverageSpan, returned: GatewayCoverageSpan) -> None: ...
```

`coverage_spans_window` is the **training-readiness gate** (Flow 6): a required key
absent from the manifest is refused, never inferred. `GatewayCoverageManifest` has no
constructor path that derives a span from row counts/non-empty data — every entry
requires an explicit `start`/`end` in the supervised manifest row. Short auto-coverage
is a signal, not an irreversible block: the existing `promote_artifact` manual-promotion
authority still applies. `assert_returned_span_covers_request` HARD-BLOCKS (raises) only
on the **training** path; the **operational** forecast path logs a WARNING and continues
(matching the `operational_inputs.no_nwp` graceful-degrade precedent) — it must never call
this assertion.

Module: `config/recap_gateway.py`, `services/gateway_coverage.py`.

---

### ModelAlertStrategy Protocol

Pluggable strategy for combining or selecting model ensembles before threshold evaluation.
Implementations correspond to `ModelCombinationStrategy` enum values. Registered via `DeploymentConfig.alert_model_strategy`.

```python
@runtime_checkable
class ModelAlertStrategy(Protocol):
    def evaluate(
        self,
        station_id: StationId,
        parameter: ForecastParameter,
        model_ensembles: dict[ModelId, ForecastEnsemble],
        thresholds: list[StationThreshold],
        danger_levels: list[DangerLevelDefinition],
        priorities: dict[ModelId, int],
    ) -> list[ExceedanceResult]: ...
```

Module: `protocols/alert_strategy.py`

---

### Station onboarding types

Result type for Flow 5 station onboarding.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class OnboardingResult:
    stations_created: int
    stations_skipped: int
    basins_created: int
    basins_skipped: int
    observations_imported: int
    forcing_records_imported: int
    observations_qc_passed: int
    observations_qc_failed: int
    observations_qc_suspect: int
    baselines_computed: int
    flow_regimes_computed: int
    errors: list[str]
    model_assignments_created: int = 0
    models_trained: int = 0
    stations_marked_operational: int = 0
    stations_updated: int = 0          # stations whose mutable metadata was updated (idempotent re-runs)
```

Module: `types/onboarding.py`

---

### Station readiness types

Plan 540 M4a. Facts only; there is deliberately no overall "ready" field.

```python
class CheckStatus(Enum): PASS; FAIL; NOT_APPLICABLE   # values "PASS" / "FAIL" / "NOT_APPLICABLE"

@dataclass(frozen=True, kw_only=True, slots=True)
class ReadinessCheck:
    name: CheckName          # Literal: station, datum, basin, statics, weather_bindings,
                             # weather_history, observations, rating_curve, discharge_series,
                             # group_and_model, discharge_lookback, naming
    status: CheckStatus
    detail: str

@dataclass(frozen=True, kw_only=True, slots=True)
class StationReadinessReport:
    station_id: StationId; code: str; network: str
    checks: tuple[ReadinessCheck, ...]
    def failed(self) -> int: ...
    def passed(self) -> int: ...

@dataclass(frozen=True, kw_only=True, slots=True)
class ObservationSummaryRow:   # parameter, source, qc_status, qc_rule_version, count, first, last
class ForcingSummaryRow:       # parameter, source, count, first, last
```

`--json` shape (names and status values are a contract; adding fields is allowed):
`{"station": {"id", "code", "network"}, "checks": [{"name", "status", "detail"}], "failed": n, "passed": m}`.
M4b: `CheckStatus` also has `UNKNOWN` (a check that could not be answered, e.g. the Gateway was unreachable); `StationReadinessReport.supplementary` holds the optional `gateway_data` and `training_samples` lines, which are not counted in `failed()`/`passed()`; the `--json` shape gains a `supplementary` list in the same format as `checks`.
New store methods: `ObservationStore.fetch_station_summary(station_id)` and `HistoricalForcingStore.fetch_station_summary(station_id)`, both aggregate reads grouped by parameter and source (observations also by QC status and rule version).

Module: `types/station_readiness.py`

---

### Model onboarding types

Result types for Flow 13 model onboarding.

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class CompatibilityReport:
    model_id: ModelId
    station_id: StationId | None        # non-null for station-scoped compatibility checks
    group_id: StationGroupId | None     # non-null for group-scoped compatibility checks
    protocol_conforms: bool
    missing_target_parameters: frozenset[str]   # params station needs but model can't provide
    missing_past_dynamic: frozenset[str]         # features model needs but station lacks
    missing_future_dynamic: frozenset[str]
    missing_static_features: frozenset[str]
    time_step_compatible: bool

    def __post_init__(self) -> None:
        if (self.station_id is None) == (self.group_id is None):
            raise ValueError("Exactly one of station_id or group_id must be set")

    @property
    def is_compatible(self) -> bool:
        return (
            self.protocol_conforms
            and not self.missing_target_parameters
            and not self.missing_past_dynamic
            and not self.missing_future_dynamic
            and not self.missing_static_features
            and self.time_step_compatible
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class SkillGateResult:
    artifact_id: ArtifactId
    metric_scores: tuple[tuple[str, float], ...]  # metric_name → score
    thresholds: tuple[tuple[str, float], ...]     # metric_name → required threshold
    failing_metrics: frozenset[str]               # metrics that did not meet threshold

    def __post_init__(self) -> None:
        score_keys = {k for k, _ in self.metric_scores}
        if len(score_keys) != len(self.metric_scores):
            raise ValueError("Duplicate metric name in metric_scores")
        thresh_keys = {k for k, _ in self.thresholds}
        if len(thresh_keys) != len(self.thresholds):
            raise ValueError("Duplicate metric name in thresholds")

    @property
    def passed(self) -> bool:
        return not self.failing_metrics


# OnboardingUnit has been removed. Use TrainingUnit from types/training.py instead.
# TrainingUnit carries the same fields (model_id, station_id | None, group_id | None,
# station_ids, training_period_start, training_period_end, time_step) with the XOR
# invariant: "Exactly one of station_id or group_id must be set".


@dataclass(frozen=True, kw_only=True, slots=True)
class OnboardingUnitResult:
    unit: TrainingUnit
    outcome: OnboardingOutcome
    compatibility: CompatibilityReport
    artifact_id: ArtifactId | None
    hindcast_steps: tuple[HindcastStepResult, ...]
    skill_gate: SkillGateResult | None
    error: str | None = None


ONBOARDING_FAILED_OUTCOMES = frozenset({
    OnboardingOutcome.FAILED_SMOKE_TEST,
    OnboardingOutcome.FAILED_TRAINING,
    OnboardingOutcome.FAILED_HINDCAST,
    OnboardingOutcome.FAILED_SKILL,
    OnboardingOutcome.FAILED_ASSIGNMENT,
})
ONBOARDING_SKIPPED_OUTCOMES = frozenset({
    OnboardingOutcome.SKIPPED_COMPAT,
    OnboardingOutcome.SKIPPED_NO_DATA,
    OnboardingOutcome.SKIPPED_INSUFFICIENT_EVAL,
})


@dataclass(frozen=True, kw_only=True, slots=True)
class ModelOnboardingResult:
    model_id: ModelId
    units: tuple[OnboardingUnitResult, ...]

    def __len__(self) -> int:
        return len(self.units)

    def promoted_count(self) -> int:
        return sum(1 for u in self.units if u.outcome == OnboardingOutcome.PROMOTED)

    def failed_count(self) -> int:
        return sum(1 for u in self.units if u.outcome in ONBOARDING_FAILED_OUTCOMES)

    def skipped_count(self) -> int:
        return sum(1 for u in self.units if u.outcome in ONBOARDING_SKIPPED_OUTCOMES)

    def gate_rejected_count(self) -> int:
        return sum(1 for u in self.units
                   if u.outcome == OnboardingOutcome.GATE_REJECTED)
```

Module: `types/model_onboarding.py`

---

### Store Protocols

One Protocol per entity. All store methods accept and return domain types, never raw
dicts or ORM objects. Methods that accept time ranges use `UtcDatetime`.

Behavioral conventions (apply to all stores unless noted):
- **Not found**: methods returning a single entity return `T | None`. Never raise on missing data.
- **Empty results**: methods returning collections return empty `list[]`. Never raise on no matches.
- **Conflict**: `ForecastStore.transition_status()` raises `ConflictError` when version doesn't match.
- **Idempotent writes**: `store_*` methods use upsert semantics where a natural key exists (e.g. station_id + cycle + model for forecasts). Re-storing the same data is a no-op.

```python
# Module: exceptions.py

class SapphireError(Exception):
    """Base for all SAPPHIRE Flow domain errors."""

class SkillDiagramEncodingError(SapphireError):
    """Unsupported nonfinite diagram value before its INSERT.
    Propagate bounded path-only error; onboarding records FAILED_SKILL."""

class SkillGenerationIncompleteError(StoreError):
    """Persisted skill-generation counts are incomplete; do not publish."""

class InsufficientDataError(SapphireError):
    """Not enough input data to run a model or service function.
    Flow-level handling: try fallback model."""

class SanityCheckFailure(SapphireError):
    """Model output failed plausibility checks.
    Flow-level handling: try fallback model."""

class ModelLoadError(SapphireError):
    """Failed to deserialize or load a model artifact.
    Flow-level handling: try fallback model."""

class ModelOutputError(SapphireError):
    """Model ran but produced zero convertible ensembles.
    Flow-level handling: try fallback model."""

class ConflictError(SapphireError):
    """Optimistic locking detected a concurrent modification.
    API-level handling: return 409 Conflict."""

class AdapterError(SapphireError):
    """External data source returned an error or timed out.
    Flow-level handling: retry (via Prefect @task retries), then fallback."""

class ConfigurationError(SapphireError):
    """Invalid or missing configuration.
    Startup-level handling: fail fast with clear message."""

class UnsupportedModelRequirementError(SapphireError):
    """A ForecastInterface model's InputRequirement is valid FI but SAP3
    cannot represent it (e.g. multi-spatial input; Plan 156 — several
    future-forced branches are projected since Plan 805 A2a and delivered
    since A2b). Deliberately NOT a ConfigurationError
    subclass: discover_models() re-raises ConfigurationError for every entry
    point (a registry-wide blackout); this is instead skipped per entry
    point so one unsupported model does not darken discovery for the rest."""

class ModelSmokeTestError(SapphireError):
    """Model raised an exception during smoke test (predict() on random-shaped data).
    Flow 13 handling: unit outcome = FAILED_SMOKE_TEST; remaining units continue."""

class ArtifactIntegrityError(SapphireError):
    """SHA-256 hash of fetched artifact bytes does not match stored hash.
    Flow-level handling: do not deserialize; raise to trigger task failure."""
```

#### ObservationStore

```python
class ObservationStore(Protocol):
    def fetch_latest_observations(
        self, station_ids: list[StationId], parameter: str,
        window_start: UtcDatetime, as_of: UtcDatetime, *,
        source: ObservationSource, excluded_delivery_ids: frozenset[str] = frozenset(),
        qc_status: QcStatus | None = None,
        window_start_bound: ObservationWindowStart = ObservationWindowStart.INCLUSIVE,
    ) -> dict[StationId, Observation | None]: ...
        # TRUSTED only. Inclusive bounded window by default; explicit QC and
        # exclusive-start options support overview windows. All requested IDs map
        # to a row or None. Trust/hold/delivery/QC filters precede latest selection.
        # Defaults preserve all QC states, including MISSING; no QC fallback.
    def fetch_delivery_observations(self, delivery_id: str, station_ids: list[StationId]) -> list[Observation]: ...
    def delete_delivery_observations(self, delivery_id: str, station_ids: list[StationId]) -> int: ...
    def store_observations(self, observations: list[Observation]) -> None: ...
    def store_raw_observations(self, observations: list[RawObservation]) -> list[ObservationId]: ...
        # Inserts or restates raw rows. A different delivery_id on the same natural key
        # raises DeliveryCollisionError before the batch writes; NULL matches NULL.
    def update_qc(self, observation_id: ObservationId, qc_status: QcStatus, qc_flags: list[QcFlag]) -> None: ...
    def update_delivery_qc(self, observation_id: ObservationId, delivery_id: str, qc_status: QcStatus, qc_flags: list[QcFlag], qc_rule_version: str | None) -> bool: ...
    def fetch_observations(
        self,
        station_id: StationId,
        parameter: str,
        start: UtcDatetime,
        end: UtcDatetime,
        # Plan 316 T1: a COLLECTION expresses Plan 272 D5's "forecasts accept
        # QC_PASSED and QC_UNCHECKED". The scalar form is NOT legacy — 105 call
        # sites use it and it stays supported. `None` = all statuses; an EMPTY
        # collection accepts NOTHING (it says which statuses are acceptable,
        # and none are). ⚠️ `fetch_observations_batch` below still takes the
        # scalar only; its sole store-side caller is a tooling script.
        qc_status: QcStatus | Collection[QcStatus] | None = None,
        source: ObservationSource | None = None,  # None = all sources
    ) -> list[Observation]: ...
    def fetch_latest_timestamp(self, station_id: StationId, parameter: str) -> UtcDatetime | None: ...
    def fetch_observations_batch(
        self,
        station_ids: list[StationId],
        parameter: str,
        start: UtcDatetime,
        end: UtcDatetime,
        qc_status: QcStatus | None = None,
        source: ObservationSource | None = None,
    ) -> dict[StationId, list[Observation]]: ...
        # Multi-station fetch. Returns dict keyed by station_id.
    def fetch_derived_observations_by_curve(
        self,
        station_id: StationId,
        rating_curve_id: RatingCurveId,
    ) -> list[Observation]: ...
        # v1 — Fetches all RATING_CURVE_DERIVED observations for a specific curve.
        # Used by Flow 12 Branch A to find observations that need reprocessing.
        # Not implemented in v0 (no rating curves). See v0-scope.md §B.
```

### Ordinary consumer forecast reads

Modern forecast detail, station forecast pages and rejected-forecast pages require
explicit read-only `ForecastDataUse.STANDARD` store purpose before any forecast
count/page/detail or publication-selection query. Missing, untyped and TEST purposes
fail with fixed safe 503; they are never silently rebound. Existing authentication,
station/human permission, tenant, date and station-existence ordering stays intact.
A syntactically valid authenticated forecast-by-ID request with a miswired store
returns the same 503 for every ID before fetching; its station cannot yet be known.
With a healthy STANDARD store, missing/out-of-scope/non-STANDARD results share the
same 404. The detail serializer independently checks class before values or flags.

All returned summary/rejection/selected-detail classes are checked before rendering
any page item or downstream publication metadata. A wrong or unknown class refuses
the entire page with 503, never a filtered page with contaminated totals. STANDARD
diagnostics, pagination, QC and selected superseded history are unchanged.

Forecast Lab checks purpose in shared assembly before clock/marker/section reads,
including empty snapshots, and in each direct forecast source method. HTTP eligibility,
scope and publication-gated refusal precede assembly. Wrong result classes fail the
whole snapshot/export rather than become partial availability. The passive bundle
and assignment-only skill helper do not perform forecast checks. Scalar cycle markers
rely on purpose binding and store filtering; a timestamp cannot prove its own class.
No response field or test-view selector is added.

Human review/publication/latest/history enforce the bounded purpose and result
contract in [Bounded publication consumer isolation](#bounded-publication-consumer-isolation).
This is partial T1d, not activation authority or evaluation/state/health/restore closure.
Completed factory/training/observation-alert canaries are scoped by the
[bounded input contract](../standards/security.md#ordinary-input-isolation-canaries).
Named operator-tool closure is scoped by the [tooling contract](../standards/security.md#operator-forecast-tooling-isolation).

#### ForecastStore

Ordinary human review listing requires an explicit `STANDARD` store purpose after
station/tenant authorization and before any summary/count/detail read. Missing or
wrong purpose returns safe 503 without counts or values, including empty pages.
There is no fallback to STANDARD for an unknown dependency. Detail and review
serialization independently refuse non-STANDARD forecasts. STANDARD pagination is
unchanged.

```python
class ForecastStore(Protocol):
    @property
    def data_use(self) -> ForecastDataUse: ...
        # Read-only construction-time purpose, identical in Pg and Fake.
    def store_forecast(self, forecast: OperationalForecast) -> ForecastId: ...
        # Purpose-bound store: STANDARD by default. Reads/writes cannot cross class.
        # Class-local key: (station_id, model_id, issued_at, parameter, data_use).
        # Retry decisions/ordering: Plan 327 § D1 and its data-use amendment.
        # IDENTICAL returns the stored ID without writes; SUPERSEDING_ROWS replace
        # atomically while retaining the original. QC-conflict row 3 refuses.
        # Every other storage failure still propagates raw (Plan 038 D5).
    def fetch_forecast(self, forecast_id: ForecastId) -> OperationalForecast | None: ...
    def fetch_evidence(self, forecast_id: ForecastId) -> PersistedForecastEvidence | None: ...
    def fetch_weather_summary(self, forecast_id: ForecastId) -> PersistedWeatherSummary | None: ...
        # PERSISTED evidence. Fetching the forecast does NOT hydrate it, so the
        # resume path fetches it deliberately before rebinding a combination
        # contributor. None = no such forecast; a pre-0057 forecast yields a
        # synthetic `pre_capture_forecast` marker instead of None.
    def fetch_latest_forecast(
        self,
        station_id: StationId,
        model_id: ModelId | None = None,  # None = any model
        parameter: str | None = None,
    ) -> OperationalForecast | None: ...
        # Plan 328 T3: CURRENT only — a SUPERSEDED forecast is never returned.
    def fetch_forecasts_for_cycle(
        self,
        issued_at: UtcDatetime,
        station_id: StationId | None = None,  # None = all stations
        parameter: str | None = None,
    ) -> list[OperationalForecast]: ...
        # Plan 328 T3: CURRENT only — a SUPERSEDED forecast is never returned.
    def transition_status(
        self,
        forecast_id: ForecastId,
        expected_version: int,
        new_status: ForecastStatus,
    ) -> int: ...
        # Returns new version number. Raises ConflictError if expected_version doesn't match.
    def fetch_forecasts_in_range(
        self,
        station_id: StationId,
        start: UtcDatetime,
        end: UtcDatetime,
        model_id: ModelId | None = None,
        status: ForecastStatus | None = None,
        parameter: str | None = None,
    ) -> list[OperationalForecast]: ...
        # Plan 328 T3: status=None means CURRENT only. Pass
        # status=ForecastStatus.SUPERSEDED to read the replaced rows back.
    def fetch_forecast_summaries(
        self,
        station_id: StationId,
        start: UtcDatetime,
        end: UtcDatetime,
        *,
        model_id: ModelId | None = None,
        parameter: str | None = None,
        degraded_only: bool = False,  # Plan 253 T1c/OD-2 -- PARTIAL/DEGRADED only, unknown (NULL) never matches
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[ForecastSummaryRow], int]: ...
        # Plan 328 T3: DELIBERATELY UNFILTERED — this is the record listing and
        # each row carries its own status. It is also how a SUPERSEDED
        # forecast's id is discovered for by-id access.
        # Plan 402 T3: ForecastSummaryRow gained qc_flags: tuple[QcFlag, ...] = ()
        # — [] when none, visible to every authenticated role (D13).
    def fetch_latest_uncombined_issued_at(
        self, cutoff: UtcDatetime
    ) -> UtcDatetime | None: ...
        # Plan 222 T7 (D7, revised) — MAX(issued_at) WHERE
        # combination_strategy IS NULL AND issued_at <= cutoff, across every
        # station and model. The Forecast Lab export's ONE snapshot-wide
        # publication-cycle marker: forecast rows are the authoritative
        # record of what was published, unlike the best-effort
        # FORECAST_FRESHNESS heartbeat.
        # Plan 328 T3: CURRENT only — a SUPERSEDED row never sets the marker.
```

#### HindcastStore

```python
class HindcastStore(Protocol):
    def store_hindcast(self, hindcast: HindcastForecast) -> HindcastForecastId: ...
    def fetch_hindcasts(
        self,
        station_id: StationId,
        model_id: ModelId,
        start: UtcDatetime,
        end: UtcDatetime,
        forcing_type: ForcingType | None = None,  # None = all types
        hindcast_run_id: UUID | None = None,       # None = all runs
        parameter: str | None = None,              # None = all parameters
    ) -> list[HindcastForecast]: ...
    def fetch_hindcasts_by_station(
        self,
        station_id: StationId,
        parameter: str,
        period_start: UtcDatetime,
        period_end: UtcDatetime,
        hindcast_run_ids: dict[ModelId, UUID] | None = None,
    ) -> dict[ModelId, list[HindcastForecast]]: ...
        # Returns all models' hindcasts for a station, grouped by model_id.
        # Used by combined skill computation (step S.4b) to retrieve multi-model hindcasts.
        # Excludes sentinel/virtual model IDs.
        #
        # Plan 235 T3 (fixer round): `hindcast_run_ids` scopes each combined
        # model to ONE of its own hindcast runs (models are combined
        # pairwise, each on its own schedule — a single shared run id
        # cannot express that). `None` fetches every run in the window,
        # unscoped — deliberate for a caller with no per-model run
        # identity. An explicitly EMPTY mapping (`{}`) is NOT the same as
        # `None` and must match zero rows, never fall back to the unscoped
        # fetch: a caller required to supply per-model run ids (e.g.
        # `compute_combined_skills_task`) that passes `{}` must get
        # nothing, not everything — mixing an anchored and an unanchored
        # cohort under one generation is exactly the defect this parameter
        # exists to prevent.
```

#### WeatherForecastStore

```python
class WeatherForecastStore(Protocol):
    def store_weather_forecasts(self, records: list[WeatherForecastRecord]) -> None: ...
    def fetch_weather_forecasts(
        self,
        station_id: StationId,
        nwp_source: str,
        cycle_time: UtcDatetime,
        parameters: list[str] | None = None,  # None = all parameters
    ) -> list[WeatherForecastRecord]: ...
    def fetch_lookback(
        self,
        station_id: StationId,
        nwp_source: str,
        start: UtcDatetime,
        end: UtcDatetime,
        parameters: list[str] | None = None,  # None = all parameters
        # Plan 261: a SET, because the control run is `member_id in {None, 0}`
        # — deterministic sources carry None, an ensemble's control carries 0.
        # None = all members. Filtering here is a cost measure: the
        # operational past-forcing fill reads this per station per cycle, and
        # the unfiltered read is ~21x larger (measured 47,964 rows vs 2,284).
        member_ids: frozenset[int | None] | None = None,
    ) -> list[WeatherForecastRecord]: ...
    def fetch_received_cycles(
        self,
        nwp_source: str,
        start: UtcDatetime,
        end: UtcDatetime,
    ) -> list[UtcDatetime]: ...
        # Returns distinct cycle_times received in the given range. Used by Flow 4 for gap detection.
    def mark_gap(self, station_id: StationId, nwp_source: str, cycle_time: UtcDatetime, recoverable: bool) -> None: ...
    def fetch_latest_cycle_time(
        self,
        nwp_source: str,
    ) -> UtcDatetime | None: ...
        # Returns the most recent cycle_time for a given NWP source, or None.
```

#### AlertStore

```python
class AlertStore(Protocol):
    def upsert_alert(self, alert: Alert) -> AlertId: ...
        # Upsert keyed on (station_id, alert_level, source) for active alerts.
    def fetch_active_alerts(
        self,
        station_id: StationId | None = None,  # None = all stations
        source: AlertSource | None = None,
    ) -> list[Alert]: ...
    def resolve_alert(self, alert_id: AlertId) -> None: ...
    def acknowledge_alert(self, alert_id: AlertId, acknowledged_by: UUID) -> None: ...
    def fetch_alert_history(
        self,
        station_id: StationId,
        start: UtcDatetime,
        end: UtcDatetime,
        source: AlertSource | None = None,
    ) -> list[Alert]: ...
        # Returns all alerts (including resolved) in the time range.
```

#### SkillStore

```python
class SkillStore(Protocol):
    def store_skill_scores(self, scores: list[SkillScore]) -> int: ...
        # Plan 235 fixer round: returns the count ACTUALLY inserted, which
        # may be < len(scores) — ON CONFLICT DO NOTHING silently drops a
        # natural-key collision (e.g. two BMA CV folds computing the same
        # diagnostic under one generation). Callers reconcile this against
        # the expected count BEFORE publishing a generation (D3's
        # completeness gate) — see flows.compute_skills.
    def store_skill_diagrams(self, diagrams: list[SkillDiagram]) -> int: ...
        # See store_skill_scores — same accurate-rowcount contract.
    def fetch_latest_scores(
        self,
        station_id: StationId,
        model_id: ModelId,
        skill_source: SkillSource | None = None,
        parameter: str | None = None,
    ) -> list[SkillScore]: ...
        # Plan 235 D2/D2b: returns scores for the newest PUBLISHED generation
        # per (station, model, parameter, skill_source, forcing_type) scope —
        # precedence is computation_version first, then published_at, then id
        # (see latest_generation_predicate). A scope with no published
        # generation falls back to its highest-computation_version baseline
        # (generation_id IS NULL) rows, unchanged from pre-Plan-235 behaviour.
    def fetch_latest_diagrams(
        self,
        station_id: StationId,
        model_id: ModelId,
        diagram_type: Literal["reliability", "roc", "rank_histogram"] | None = None,
        parameter: str | None = None,
    ) -> list[SkillDiagram]: ...
    def fetch_scores_by_regime(
        self,
        station_id: StationId,
        model_id: ModelId,
        flow_regime: FlowRegime,
        parameter: str | None = None,
    ) -> list[SkillScore]: ...
    def fetch_skill_scores(
        self,
        model_id: ModelId,
        model_artifact_id: ArtifactId,
        parameter: str | None = None,  # None = all parameters
    ) -> list[SkillScore]: ...
        # Artifact-scoped query — returns all skill scores for a specific artifact.
        # Distinct from fetch_latest_scores (station-scoped by computation_version) and
        # fetch_scores_by_regime (station + regime scoped). Used by Flow 13 skill gate
        # to evaluate scores produced for the just-trained artifact.
    def mark_stale(
        self,
        station_id: StationId,
        start: UtcDatetime,
        end: UtcDatetime,
        parameter: str | None = None,
    ) -> int: ...
        # ⚠️ Plan 235 D2c — CANNOT run in production: a real UPDATE, and
        # sapphire_worker holds INSERT only on skill_scores
        # (docker/bootstrap-roles.sql), deliberately not widened. Kept only
        # for the tests that lock this constraint
        # (tests/integration/db/test_role_bootstrap.py). A production "mark
        # stale" MUST use publish_generation with score_count=diagram_count=0
        # instead — no UPDATE grant needed at all.
    def publish_generation(
        self,
        *,
        generation_id: UUID,
        station_id: StationId,
        model_id: ModelId,
        model_artifact_id: ArtifactId | None,   # NULL for combined (POOLED/BMA) scopes
        parameter: str,
        skill_source: SkillSource,
        forcing_type: ForcingType | None,
        computation_version: int,
        published_at: UtcDatetime,
        score_count: int,
        diagram_count: int,
    ) -> None: ...
        # Plan 235 D3/D2c — the ONE atomic, INSERT-only operation that makes
        # a generation's already-inserted skill_scores/skill_diagrams rows
        # current. A single INSERT into skill_generations: no partial state
        # is observable — call this ONLY after every expected score/diagram
        # write for generation_id has already succeeded (the completeness
        # gate lives in the caller, flows.compute_skills). Also the
        # sanctioned replacement for mark_stale (score_count=diagram_count=0
        # publishes an empty, superseding "tombstone" generation for a
        # scope). D2d: never rejects a genuinely NEW generation — a second,
        # overlapping call for the same scope also just inserts; readers
        # decide which one is newest.
        #
        # Fixer round (blocker): model_artifact_id is part of scope
        # identity, NULL-safe compared — otherwise a generation minted for
        # a candidate artifact (e.g. under retraining evaluation) could
        # outrank and hide the STILL-ACTIVE artifact's generation for the
        # same model, since model_id alone does not distinguish artifacts.
        #
        # Fixer round (D1 retry stability): `generation_id` must be minted
        # ONCE, outside any retrying task, and threaded in as a stable
        # argument — see flows.compute_skills for where that minting now
        # happens. A REPLAY of this call under the identical id (a retry of
        # the SAME task run) is idempotent: it succeeds as a no-op if the
        # scope-identity fields (including model_artifact_id) match what
        # was already published under that id, and raises if they don't (an
        # id collision across two DIFFERENT recomputes, never a legitimate
        # replay).
    def count_generation_rows(self, generation_id: UUID) -> tuple[int, int]: ...
        # Returns (score_count, diagram_count) ACTUALLY persisted under
        # generation_id, regardless of which store_skill_scores/
        # store_skill_diagrams call wrote them. Fixer round (blocker, D1
        # retry stability): a Prefect retry replays with the SAME
        # generation_id, and its rows collide harmlessly against an earlier
        # attempt's identical natural key + generation_id — the PER-CALL
        # inserted count would then read as 0 even though the generation is
        # fully persisted. A caller (flows.compute_skills._store_skill_
        # results) reconciles against this TOTAL instead, so a benign retry
        # can still publish while a genuine gap still raises.
```

#### ModelArtifactStore

```python
class ModelArtifactStore(Protocol):
    def store_artifact(
        self,
        model_id: ModelId,
        artifact_bytes: bytes,
        training_period_start: UtcDatetime | None,
        training_period_end: UtcDatetime | None,
        trained_at: UtcDatetime | None,
        *,
        training_provenance: TrainingProvenance = TrainingProvenance.KNOWN,
        serving_config_sha256: str | None = None,
        station_id: StationId | None = None,   # for station-scoped models
        group_id: StationGroupId | None = None, # for group-scoped models
        status: ModelArtifactStatus = ModelArtifactStatus.TRAINING,  # explicit default; callers may pass TRAINING
    ) -> StoredArtifact: ...
        # Exactly one of station_id or group_id must be provided.
        # An AquaCast serving config digest binds the weights to the approved
        # YAML when the artifact is written and is immutable once established.
        # Returns a StoredArtifact (types/model.py) -- iterates as the historical
        # (id, sha256_hash) 2-tuple for every pre-existing 2-value-unpacking call
        # site; also exposes .artifact_path, known atomically with the write
        # (Plan 157 T3 fixer round), so a caller needing it for failure cleanup
        # no longer needs a separate fetch_artifact_record query.
    def fetch_artifact(self, artifact_id: ArtifactId) -> tuple[ArtifactId, bytes] | None: ...
    def fetch_active_artifact(
        self,
        model_id: ModelId,
        *,
        station_id: StationId | None = None,
        group_id: StationGroupId | None = None,
    ) -> tuple[ArtifactId, bytes] | None: ...
        # Station-scoped: pass station_id. Group-scoped: pass group_id.
        # Returns (id, serialized bytes) for the ACTIVE artifact, or None.
    def fetch_active_artifact_for_station(
        self,
        station_id: StationId,
        model_id: ModelId,
    ) -> tuple[ArtifactId, bytes] | None: ...
        # Convenience: resolves station's group membership for group-scoped models.
        # Checks station-scoped first, then group-scoped. Used by Flow 1 step 1.7.
    def fetch_active_artifact_id_for_station(
        self,
        station_id: StationId,
        model_id: ModelId,
    ) -> ArtifactId | None: ...
        # Plan 402 T2: the same resolution as fetch_active_artifact_for_station,
        # sharing its query, without reading the artifact bytes. Used by
        # GET /api/v1/stations/{id}/skill (services/skill_read.py).
    def fetch_artifact_record(self, artifact_id: ArtifactId) -> ModelArtifactRecord | None: ...
        # Returns full metadata record (status, training period, audit trail).
        # Use when you need metadata without deserializing the artifact bytes.
    def fetch_artifacts_by_status(
        self,
        model_id: ModelId,
        status: ModelArtifactStatus,
        *,
        station_id: StationId | None = None,
        group_id: StationGroupId | None = None,
    ) -> list[ArtifactId]: ...
    def transition_artifact_status(
        self,
        artifact_id: ArtifactId,
        new_status: ModelArtifactStatus,
        promoted_by: UUID | None = None,
    ) -> None: ...
        # Handles ACTIVE → SUPERSEDED on the old artifact when promoting a new one.
```

##### Basin lineage write (Plan 120 Task 2D)

`record_artifact_basin_lineage(conn, artifact_id, trained_station_ids)`
(`sapphire_flow.store.model_artifact_lineage`) is a **standalone helper, not
a `ModelArtifactStore` method** — it deliberately does not widen that
Protocol. Flows call it right after `store_artifact`/`store_and_promote_artifact`
returns, on the same connection, writing one `model_artifact_basin_versions`
row per basin the artifact actually trained on (the TRAINED subset —
`trained_station_ids`, not every station requested):

- `stations.basin_id IS NULL` → **skip** that station's lineage row
  (INFO-logged, no raise). The D-UP prerequisite gate in
  `services/training_data.py` means a model that *requires* static features
  can never reach this helper with a null basin, so this branch only fires
  when static features were never required.
- A basin with no current (`superseded_at IS NULL`) `basin_versions` row
  (dangling `basin_id`, or a Task 0A invariant violation) → **raise**
  (`ValueError`). Silently swallowing this would defeat the Decision-B
  stale-basin retrain SLA.
- **Non-atomic and log-loud on failure, deliberately**: matches the
  pre-existing store+promote relationship, which is already non-atomic under
  the AUTOCOMMIT connection flows run on in production.

`PgArtifactLineageWriter(conn)` is the thin flow-facing adapter (`.record(...)`)
that `train_models_flow`/`onboard_model_flow` inject as `lineage_writer`.
`services.model_onboarding.onboard_model` accepts the same optional
`lineage_writer` and calls it right after `store_artifact` — `services.
onboarding._run_onboarding`/`onboard_from_camelsch` thread it through from
`flows/onboard.py::onboard_stations_flow`'s `stores["lineage_writer"]`, so the
station-onboarding path records lineage too, not just the two Prefect-flow
call sites. Tests inject `tests.fakes.fake_stores.FakeArtifactLineageWriter`
with the same shape.

##### External-artifact import + provenance write (Plan 157 T3)

`record_artifact_provenance(conn, provenance)`
(`sapphire_flow.store.model_artifact_provenance`) is, like the basin-lineage
helper above, a **standalone helper, not a `ModelArtifactStore` method**.
`PgArtifactProvenanceStore(conn)` is its thin flow-facing adapter
(`.record(...)`/`.fetch(...)`); tests inject
`tests.fakes.fake_stores.FakeArtifactProvenanceStore` with the same shape.

`import_external_artifact` (`sapphire_flow.services.model_import`) is the
executable entry point that closes G4/G7 — Flow 13
(`flows/onboard_model.py`) has no path for an artifact SAP3 did not train.
Before any write it: derives the target tenant from the station/group being
imported into (never trusts a caller-supplied tenant id); asserts the
discovered model's declared `artifact_scope` matches the station_id/group_id
actually supplied (a GROUP-scoped model imported against a station_id, or
vice versa, is rejected — it would otherwise report success while being
invisible to whichever lookup path queries by the OTHER scope); registers
the model in `models` if this is its first import (an idempotent
`ON CONFLICT DO NOTHING`, mirroring `register_models`, followed by a
re-read of the authoritative row — a concurrent worker could have inserted
a DIFFERENT scope between the initial check and this insert, and a stale
in-hand assumption must not survive that race), or — if a `models` row
already exists — verifies its `artifact_scope` still matches what the
model declares today, rejecting registry drift across a shim upgrade;
requires BOTH the model's own declared `config_hash` and the caller-
supplied `expected_config_hash` to be present and equal — there is no
warning-only bypass; a missing or mismatched value fails loudly, before any
write (Plan 157 T3 fixer round closed a review finding that a caller who
simply omitted `expected_config_hash` got NO drift check at all); and calls
`model.deserialize_artifact`. Only then — with a unit of work that is
ALWAYS present (a real `AuditedWriter`, `store/audited_writer.py`, extended
here with `provenance_store` AND `model_store` entries, in production; an
in-memory snapshot/restore wrapper around the caller's fakes,
`_InMemoryAuditedWriter`, in the test/replay fallback — no caller,
including a test using fakes, can bypass all-or-nothing) — does it run
model registration + `store_artifact` + the provenance write +
`promote_artifact` in ONE unit of work: on any failure no artifact row, no
provenance row, no `models` row (for a fresh model), and no orphaned
artifact file survive (`PgModelArtifactStore.store_artifact` also
self-cleans: if its own INSERT fails — e.g. an FK violation on `model_id`
— it deletes the file it just wrote before re-raising, so a caller who
never learns the generated artifact id still cannot leak a file). It never
calls `model.train`.

`training_period_start`/`training_period_end` (the REAL external training
window) are required for default `known` provenance. For the owner-authorized MVP,
`training_provenance="unknown"` accepts all three dates as null and records the
acceptance in import provenance notes. They remain distinct from `trained_at` (the
external training-COMPLETION instant) and `imported_at` (this import's own
instant, `clock()`) — none of the three is ever synthesized from another;
earlier code fabricated a zero-length training period at `trained_at`,
which this closes.

An FI model's `config_hash` (a SAP3-side convention, not part of the FI
protocol) is forwarded through `ForecastInterfaceAdapter.config_hash` — a
property added specifically so the drift check above sees what the wrapped
model declares rather than silently reading `None` off the adapter.

`ModelArtifactStore.store_artifact` returns a `StoredArtifact` value
(`types/model.py`) rather than a bare `(ArtifactId, str)` tuple — it
iterates as that same 2-tuple for every pre-existing 2-value-unpacking call
site, but also exposes `.artifact_path`, known atomically with the write,
so `import_external_artifact`'s failure-cleanup path no longer needs a
separate (fallible) `fetch_artifact_record` query just to learn what to
delete.

Deployed as the standalone `import-model-artifact` Prefect deployment
(`flows/import_model_artifact.py`, no cron — `cli/register_deployments.py`,
`forecast-cycle` pool — see `docs/standards/cicd.md` § The `forecast-cycle`
pool for why). The deployment's top-level parameter is `artifact_base64:
str`, not `artifact_bytes: bytes` — a Prefect deployment's parameters cross
the wire as JSON, and a `bytes`-typed parameter does NOT base64-decode a
JSON string (pydantic's JSON-mode `bytes` validation does `str.encode()`),
so it cannot transport an arbitrary binary checkpoint. The flow decodes
strictly (`base64.b64decode(..., validate=True)`) before calling the
service.

#### ModelStore

```python
class ModelStore(Protocol):
    def register_model(self, record: ModelRecord) -> None: ...
        # Insert keyed on record.id; an existing registration is unchanged.
    def fetch_model(self, model_id: ModelId) -> ModelRecord | None: ...
    def fetch_models_by_ids(self, model_ids: Collection[ModelId]) -> list[ModelRecord]: ...
        # One bounded lookup; duplicates ignored, empty input makes no query.
    def fetch_all_models(self) -> list[ModelRecord]: ...
```

#### ModelStateStore

```python
class ModelStateStore(Protocol):
    def store_state(
        self,
        station_id: StationId,
        model_id: ModelId,
        issue_time: UtcDatetime,
        state_bytes: bytes,
    ) -> None: ...
    def fetch_latest_state(
        self,
        station_id: StationId,
        model_id: ModelId,
    ) -> tuple[UtcDatetime, bytes] | None: ...
        # Returns (issue_time, state_bytes) of the most recent state, or None.
```

#### TenantStore

```python
class TenantStore(Protocol):
    # Plan 147 Slice A: the tenant-model foundation root.
    def fetch_tenant(self, tenant_id: TenantId) -> Tenant | None: ...
    def fetch_tenant_by_code(self, code: str) -> Tenant | None: ...
    def fetch_all_tenants(self) -> list[Tenant]: ...
    def store_tenant(self, tenant: Tenant) -> TenantId: ...
    def ensure_tenant(self, *, tenant_id: TenantId, code: str, name: str) -> Tenant: ...
        # Plan 513: insert-or-skip on `code` (an existing tenant keeps its id and
        # created_at), then a SEPARATE name check: the same code with a different
        # name raises ConfigurationError naming the code and both names. Returns
        # the row that now holds `code`. The caller owns the transaction.
```

`DeclaredTenant(code, name)` (types/tenant.py) is the parsed `[tenants.<code>]`
declaration — never carries an id (Plan 513 D3).

#### StationStore

```python
class StationStore(Protocol):
    def fetch_station(self, station_id: StationId) -> StationConfig | None: ...
    def fetch_station_by_code(self, code: str, network: str) -> StationConfig | None: ...
    def fetch_all_stations(self, kind: StationKind | None = None) -> list[StationConfig]: ...
    def fetch_stations_by_ownership(
        self, ownership: StationOwnership, kind: StationKind | None = None,
    ) -> list[StationConfig]: ...
    def store_station(self, station: StationConfig) -> StationId: ...
    def update_station(self, station: StationConfig) -> None: ...
        # Updates mutable metadata fields (name, location, measured_parameters, forecast_targets)
        # for an existing station. Identity fields (id, code, network) are not modified.
    def fetch_thresholds(self, station_id: StationId) -> list[StationThreshold]: ...
    def store_thresholds(self, thresholds: list[StationThreshold]) -> None: ...
        # Upsert keyed on (station_id, danger_level, parameter).
    def fetch_model_assignments(self, station_id: StationId) -> list[ModelAssignment]: ...
    def store_model_assignment(self, assignment: ModelAssignment) -> None: ...
        # Upsert keyed on (station_id, model_id).
    def fetch_weather_sources(self, station_id: StationId) -> list[StationWeatherSource]: ...
        # Returns all bindings regardless of role. Display-only (api/routes/api_stations.py);
        # routing consumers use the role-scoped accessors below (Plan 115a).
    def store_weather_source(self, source: StationWeatherSource) -> None: ...
        # Upsert keyed on (station_id, nwp_source).
    def fetch_forecast_binding(self, station_id: StationId) -> StationWeatherSource: ...
        # Exactly one FORECAST binding, else raises ConfigurationError (0 or >=2 bindings).
    def fetch_reanalysis_bindings(self, station_id: StationId) -> list[StationWeatherSource]: ...
        # 0..n REANALYSIS bindings. No status filter — an INACTIVE binding is still selected
        # (deliberate; deactivation semantics are a separate, later decision).
    def assign_basin(self, station_id: StationId, basin_id: BasinId) -> None: ...
        # Plan 120 fixer round: single-column UPDATE binding a station's operational
        # identity (stations.basin_id) to an imported/corrected basin. Conflict/no-op
        # decisions live in the caller (store/basin_importer.py::_assign_station_basin),
        # not here.
```

#### StationGroupStore

```python
class StationGroupStore(Protocol):
    def store_group(self, group: StationGroup) -> None: ...
        # Upsert keyed on group_id. Replaces membership.
    def fetch_group(self, group_id: StationGroupId) -> StationGroup | None: ...
    def fetch_group_by_name(self, tenant_id: TenantId, name: str) -> StationGroup | None: ...
        # Plan 147 Slice A: name is unique PER TENANT, not globally.
    def fetch_groups_for_station(self, station_id: StationId) -> list[StationGroup]: ...
        # All groups this station belongs to.
    def fetch_groups_for_model(self, model_id: ModelId) -> list[StationGroup]: ...
        # All groups that have an active group-level assignment for this model.
    def add_station_to_group(self, group_id: StationGroupId, station_id: StationId) -> None: ...
    def remove_station_from_group(self, group_id: StationGroupId, station_id: StationId) -> None: ...
    def fetch_group_model_assignments(self, group_id: StationGroupId) -> list[GroupModelAssignment]: ...
    def store_group_model_assignment(self, assignment: GroupModelAssignment) -> None: ...
        # Upsert keyed on (group_id, model_id).
```

#### PipelineHealthStore

```python
class PipelineHealthStore(Protocol):
    def append_health_record(self, record: PipelineHealthRecord) -> None: ...
    def fetch_recent(
        self,
        check_type: PipelineCheckType | None = None,
        limit: int = 100,
    ) -> list[PipelineHealthRecord]: ...
```

#### AuditLogStore

Plan 147 Slice B: the append-only audit substrate. ONLY an insert — no update/delete method, matching
the role-independent DB guard (migration 0046).

```python
class AuditLogStore(Protocol):
    def append_entry(self, entry: AuditEntry) -> None: ...
```

#### AccessTokenStore

Plan 147 Slice C: `access_tokens` + `access_token_stations` scope. `create_token` validates every
scoped station belongs to the token's own `tenant_id` (R2), raising `CrossTenantScopeError` (a
`ValueError` subclass) on a cross-tenant station id — never silently dropping it. Plan 215 T1 adds
`grant_station`/`revoke_station`, giving an EXISTING token's scope a supported edit path (previously
only `create_token`-with-scope and whole-token `revoke_token` existed); `grant_station` reuses the
SAME `_assert_stations_in_tenant` invariant `create_token` enforces, not a second copy. Scope
resolution on the READ path (`fetch_by_key_prefix`/`fetch_token`/`fetch_all_tokens`) branches on the
row's `scope_mode` (D2.2) — `'stations'` reads the join, `'tenant'` derives from `stations.tenant_id`
— but that branch is internal to `_row_to_token`; the Protocol surface below is unchanged by it.

```python
class AccessTokenStore(Protocol):
    def create_token(self, token: AccessToken, *, station_ids: frozenset[StationId]) -> None: ...
    def fetch_by_key_prefix(self, key_prefix: str) -> AccessToken | None: ...
    def fetch_token(self, token_id: AccessTokenId) -> AccessToken | None: ...
    def fetch_all_tokens(self) -> list[AccessToken]: ...
    def revoke_token(self, token_id: AccessTokenId, *, revoked_at: UtcDatetime) -> None: ...
    def grant_station(
        self, token_id: AccessTokenId, station_id: StationId, *, tenant_id: TenantId | None
    ) -> None: ...
        # Plan 215 T1. Idempotent (ON CONFLICT DO NOTHING). Raises CrossTenantScopeError
        # via the same _assert_stations_in_tenant check create_token uses.
    def revoke_station(self, token_id: AccessTokenId, station_id: StationId) -> bool: ...
        # Plan 215 T1. Idempotent — returns False (not an error) when the station
        # was already out of scope, so the caller can report that rather than
        # claim a change that did not happen.
```

#### RatingCurveStore

```python
class RatingCurveStore(Protocol):
    def store_rating_curve(self, curve: RatingCurve) -> RatingCurveId: ...
    def fetch_all_curves_for_station(self, station_id: StationId) -> list[RatingCurve]: ...
    def fetch_delivery_curves(self, delivery_id: str, station_ids: list[StationId]) -> list[RatingCurve]: ...
    def delete_delivery_curves(self, delivery_id: str, station_ids: list[StationId]) -> int: ...
    def fetch_active_curve(self, station_id: StationId) -> RatingCurve | None: ...
        # Returns the curve with valid_to IS NULL, or None.
    def fetch_curve_at(self, station_id: StationId, at: UtcDatetime) -> RatingCurve | None: ...
        # Returns the latest valid_from curve when validity windows overlap.
    def supersede_curve(self, curve_id: RatingCurveId, valid_to: UtcDatetime) -> None: ...
        # Sets valid_to on the current active curve when a new one is uploaded.
    def fetch_curves_in_range(self, station_id: StationId, start: UtcDatetime, end: UtcDatetime) -> list[RatingCurve]: ...
        # Curves overlapping the half-open [start, end) window (Flow 8/10 epoch queries). Plan 035 Task 1.
    def fetch_active_curves_batch(self, station_ids: list[StationId]) -> dict[StationId, RatingCurve]: ...
        # Active curve (valid_to IS NULL) per station, one query (Flow 1 batch lookup). Plan 035 Task 1.
    def fetch_active_curves_batch_at(self, station_ids: list[StationId], at: UtcDatetime) -> dict[StationId, RatingCurve]: ...
        # Curve active AT `at` (valid_from <= at < valid_to) per station — issued-at-aware
        # binding at forecast storage (Flow 1). Plan 035 Task 4.
```

#### ObservationVersionStore

```python
class ObservationVersionStore(Protocol):  # v1 — Plan 035 Task 3
    def archive_observation_values(self, observations: Sequence[Observation], superseded_by_curve_id: RatingCurveId) -> int: ...
        # Archive rating-curve-derived observations before Flow 12 Branch A reprocessing.
        # Idempotent per (observation_id, rating_curve_id); returns rows actually inserted.
    def fetch_archived_values(self, station_id: StationId, parameter: str, start: UtcDatetime, end: UtcDatetime, rating_curve_id: RatingCurveId | None = None) -> Sequence[ArchivedObservationValue]: ...
        # Archived values in half-open [start, end), optionally filtered by producing curve.
```

#### FormulaStore

```python
class FormulaStore(Protocol):  # implemented Plan 015 calculated-station weighted-sum formulas
    def store_formula(self, rows: Sequence[ComponentWeight]) -> None: ...
        # Insert the component-weight rows of one formula version. All rows share the same
        # calculated_station_id + parameter + effective_from.
    def close_formula(self, calculated_station_id: StationId, parameter: str, effective_to: UtcDatetime) -> int: ...
        # Close the current (effective_to IS NULL) rows for a station+parameter; returns rows closed.
    def fetch_current_formula(self, calculated_station_id: StationId, parameter: str) -> Sequence[ComponentWeight]: ...
        # The current (effective_to IS NULL) rows for a station+parameter.
    def fetch_formula_at(self, calculated_station_id: StationId, parameter: str, at: UtcDatetime) -> Sequence[ComponentWeight]: ...
        # Formula valid at `at`: per component the row with the greatest effective_from <= at
        # whose validity covers `at` (deterministic latest-wins).
    def fetch_formulas_for_stations(self, station_ids: list[StationId]) -> dict[tuple[StationId, str], list[ComponentWeight]]: ...
        # Current formulas for the given calculated stations, grouped by (station_id, parameter).
        # One query for the Flow 2 step-2.5 pre-fetch.
```

#### FlowRegimeConfigStore

```python
class FlowRegimeConfigStore(Protocol):
    def store_config(self, config: FlowRegimeConfig) -> None: ...
    def fetch_latest(self, station_id: StationId, parameter: str) -> FlowRegimeConfig | None: ...
        # Returns the config with the highest version for this station+parameter.
```

#### ForecastAdjustmentStore

```python
class ForecastAdjustmentStore(Protocol):
    def store_adjustment(self, adjustment: ForecastAdjustment) -> ForecastAdjustmentId: ...
        # Append-only — no update or delete.
    def fetch_adjustments(self, forecast_id: ForecastId) -> list[ForecastAdjustment]: ...
        # Returns all adjustments for a forecast, ordered by adjusted_at.
```

#### ForeignForecastStore

```python
@runtime_checkable
class ForeignForecastStore(Protocol):
    def store_foreign_forecast(self, forecast: ForeignForecast) -> ForeignForecastId: ...
    def fetch_foreign_forecast(self, forecast_id: ForeignForecastId) -> ForeignForecast | None: ...
    def fetch_latest_foreign_forecast(self, station_id: StationId) -> ForeignForecast | None: ...
    def fetch_foreign_forecasts_in_range(
        self, station_id: StationId, start: UtcDatetime, end: UtcDatetime,
    ) -> list[ForeignForecast]: ...
```

#### HistoricalForcingStore

Persistence layer for historical weather forcing used by model training (Flow 6) and hindcast generation (Flow 7). Supports multi-source, multi-version, and ensemble reanalysis storage.

```python
@runtime_checkable
class HistoricalForcingStore(Protocol):
    def store_forcing(self, records: list[HistoricalForcingRecord]) -> None: ...
        # Upsert keyed on natural key (station_id, source, version, valid_time,
        # parameter, spatial_type, band_id, member_id).
    def fetch_forcing(
        self,
        station_id: StationId,
        source: str,
        start: UtcDatetime,
        end: UtcDatetime,
        parameters: list[str] | None = None,   # None = all parameters
        version: str | None = None,            # None = latest version
        member_id: int | None = None,          # None = all members
    ) -> list[HistoricalForcingRecord]: ...
    def fetch_forcing_as_dataframe(
        self,
        station_id: StationId,
        source: str,
        start: UtcDatetime,
        end: UtcDatetime,
        parameters: list[str] | None = None,
        version: str | None = None,
    ) -> pl.DataFrame | None: ...
        # Returns None if no data found. DataFrame columns: valid_time + one column
        # per parameter (deterministic) or valid_time + parameter + member_id (ensemble).
    def fetch_available_sources(self, station_id: StationId) -> list[str]: ...
        # Returns distinct source strings for the station. Used during training scope
        # determination to verify forcing is available before launching a training run.
    def fetch_covered_days(
        self,
        station_ids: list[StationId],
        source: str,
        parameter: str,
        spatial_type: SpatialRepresentation,
        start: UtcDatetime,
        end: UtcDatetime,
    ) -> dict[StationId, set[date]]: ...
        # Plan 115b2 §3C — resumable gap-detection presence check for the
        # chunked MeteoSwiss backfill. For each station_id, the set of
        # calendar days (UTC, from valid_time) already stored for
        # (source, parameter, spatial_type) within [start, end) — regardless of
        # version (a day counts as "covered" if ANY version exists for it).
        # Every requested station_id is present in the result (empty set if it
        # has no rows). SCOPE NOTE: the plan's full LOGICAL key also includes
        # band_id + member_id, but this method serves only the BASIN_AVERAGE
        # backfill where both are always None, so it narrows the key to
        # (station_id, source, parameter, spatial_type). Extend the signature
        # before reusing it for an elevation-band or ensemble source.
    def fetch_latest_valid_time(
        self,
        station_ids: list[StationId],
        source: str,
        start: UtcDatetime,
        end: UtcDatetime,
    ) -> UtcDatetime | None: ...
        # Plan 115b4 §6B — health-by-EFFECT: the single latest valid_time
        # stored for `source` across ALL of station_ids within [start, end) —
        # an O(1) aggregate query (SELECT MAX(valid_time) ... WHERE
        # station_id IN (...)), NOT an O(stations) loop over fetch_forcing.
        # None when nothing is stored for this source/window. Used by
        # ingest_weather_history_flow to detect a run with zero EFFECT even
        # when the run "successfully" re-persisted already-covered rows
        # (rows_stored would look healthy; this would not).
```

Module: `protocols/stores.py`

#### BasinStore

```python
class BasinStore(Protocol):
    def fetch_basin(self, basin_id: BasinId) -> Basin | None: ...
    def fetch_basin_by_code(self, code: str, network: str) -> Basin | None: ...
    def fetch_all_basins(self) -> list[Basin]: ...
    def store_basin(
        self,
        basin: Basin,
        *,
        package_id: PackageId | None = None,
        gateway_mapping: list[dict[str, Any]] | None = None,
    ) -> BasinId: ...
```

`store_basin` is the SINGLE basin-creation path (v1 — Plan 120 Task 0A): it
atomically writes the `basins` projection row AND its paired `version=1,
superseded_at IS NULL` `basin_versions` row in ONE data-modifying CTE, so
the pair is atomic even on an AUTOCOMMIT connection. Called with
`package_id=None` by station onboarding (the legacy/non-package sentinel)
and with `package_id` set by the basin/static package importer.

#### ParameterStore

```python
class ParameterStore(Protocol):
    def fetch_all(self) -> list[ParameterDefinition]: ...
    def fetch_by_name(self, name: str) -> ParameterDefinition | None: ...
    def register(self, definition: ParameterDefinition) -> None: ...
    # Idempotent upsert. Called by Flow 0 step 0.6 to register deployment-
    # specific parameters from config TOML. Updates display_name, unit, and
    # aggregation_method if the parameter already exists; does not delete
    # parameters absent from config (seed data is preserved).
```

#### NwpGridStore

Filesystem-backed store for gridded NWP archives (Zarr format). Used by Flow 1 steps 1.2 (archive) and 1.1-fallback (load previous cycle).

```python
@runtime_checkable
class NwpGridStore(Protocol):
    def archive(self, forecast: GriddedForecast, base_path: Path) -> Path: ...
        # Writes the GriddedForecast to Zarr under base_path.
        # Returns the path to the written Zarr store.
    def load(
        self, base_path: Path, nwp_source: str, cycle_time: UtcDatetime
    ) -> GriddedForecast: ...
        # Loads a previously archived GriddedForecast from Zarr.
        # Raises AdapterError if no archive exists for the given nwp_source + cycle_time.
```

Module: `protocols/stores.py` (all store Protocols in one module — they share `ConflictError`).

---

### Adapter Protocols

Adapters perform external I/O and return domain types. They never call services or stores.

#### WeatherForecastSource

```python
class WeatherForecastSource(Protocol):
    def fetch_forecasts(
        self,
        station_configs: list[StationWeatherSource],
        cycle_time: UtcDatetime,
    ) -> GriddedForecast | dict[StationId, WeatherForecastResult]: ...
        # Gridded sources return a single GriddedForecast (passed to GridExtractor for bulk extraction).
        # Pre-extracted sources (Data Gateway, point stations) return station-keyed dict (also fetched in bulk).
        # Callers discriminate via isinstance(result, GriddedForecast).
```

Two return paths:
- **Gridded NWP** (e.g. ICON-CH2-EPS, ECMWF IFS): returns `GriddedForecast`. The flow layer
  passes this to `GridExtractor.extract()` which bulk-extracts all stations from one grid read.
- **Pre-extracted** (e.g. Data Gateway, point weather stations): returns
  `dict[StationId, WeatherForecastResult]`. Already station-keyed; no extraction step needed.

Callers discriminate between the two return types using `isinstance(result, GriddedForecast)` — the canonical pattern used in `run_forecast_cycle.py`.

> **Forecast-cycle redesign — widened source contract + new types (planned, 2026-07-24).** `docs/design/forecast-cycle-redesign.md` adds a **requirement-aware** capability via a SEPARATE Protocol (adding a required method to `WeatherForecastSource` would make every legacy adapter/fake non-conforming). The adapter factory's **return type** is the dispatch contract — migrated adapters satisfy both; legacy adapters satisfy only `WeatherForecastSource`; the flow selects the per-track path via `isinstance(source, CandidateAwareForecastSource)`. Walk-back **policy** is a pure `services/` concern, never inside the adapter.
>
> ```python
> class CandidateAwareForecastSource(Protocol):
>     def fetch_requirement(
>         self, track: ForcingTrackKey, stations: list[StationWeatherSource], nominal_cycle: UtcDatetime,
>     ) -> RawFetchOutcome: ...   # fetch EXACTLY nominal_cycle; NO adapter-side walk-back.
>       # D31-candidate-ownership (Plan 151 T1 spec edit, owner-ratified 2026-08-11): the
>       # ADAPTER classifies TRANSPORT only (fetched / absent-at-cycle) and never judges
>       # completeness — the threshold is a services/-side ResolvedTrackRequest.fetch_horizons
>       # the adapter cannot see. Returns the raw fetch outcome below, NOT
>       # CandidateFetchResult; services/ constructs the immutable CandidateFetchResult after
>       # applying the per-station completeness predicate (D8). A transient transport
>       # failure or an auth/config error is RAISED, never returned as a status.
>     def expected_member_ids(self, track: ForcingTrackKey) -> frozenset[int]: ...
>       # The source's raw member identity is source-DERIVED, never a literal (Ruling 1):
>       # ECMWF-IFS is fc member 0 + 50 pf = 51; a 21-member ICON-CH2-EPS source would
>       # derive 21. Exact-member-set completeness (D8) is checked against THIS, never a
>       # hardcoded constant.
>
> FeatureName = NewType("FeatureName", str)
>
> @dataclass(frozen=True, kw_only=True, slots=True)
> class FutureSteps:                      # validated wrapper — NOT a NewType (must enforce > 0)
>     value: int
>     def __post_init__(self) -> None:
>         if self.value <= 0: raise ValueError(f"FutureSteps must be > 0, got {self.value}")
>
> # three DISTINCT horizon types (not interchangeable ints)
> FeatureFetchHorizons = Mapping[FeatureName, FutureSteps]
> @dataclass(frozen=True, kw_only=True, slots=True)
> class InputFrameHorizon: steps: FutureSteps
> @dataclass(frozen=True, kw_only=True, slots=True)
> class OutputHorizon:     steps: FutureSteps
> # D23-output-horizon-deferred: OutputHorizon is NOT created by Plan 151 Phase 3 — it
> # has no consumer there (its consumer is the write-side output-horizon follow-on,
> # Plan 148's deferred write-side work). Declared here for completeness of the locked
> # shape; a zero-caller dataclass would be dead code if built early.
> # --- Phase 3 refinement (2026-08): dedup KEY vs per-assignment horizon CARRIER ---
> # ForcingTrackKey is the HASHABLE dedup key: exactly the axes at which ONE recap
> # fetch operates and below which requirements are genuinely equivalent. It carries
> # NO horizon VALUES. Two reasons the old `feature_horizons: FeatureFetchHorizons`
> # field was wrong: (1) it DEFEATED dedup — a 5-day and a 10-day model needing the
> # same feature set at the same source/mode/time_step/spatial got DIFFERENT keys, so
> # the expensive 51-member fetch ran twice; (2) a `Mapping` field makes a
> # frozen/slots dataclass UNHASHABLE, so it could not be a dedup key at all. Horizon
> # is not even a recap fetch axis: one `ecmwf.ifs_forecast(...)` call is keyed by
> # (variable, run_date+run_hour, hru_code, ifs_type=fc|pf, member) and returns the
> # FULL series (recap_gateway.py:899-911) — SAP3 SLICES to a horizon post-fetch.
> #
> # Granularity (grounded in recap fetch + FI InputRequirement):
> #  - ONE ensemble_mode per track. exact-member-set completeness (source-derived, see
> #    expected_member_ids below — never a literal 51) applies to EVERY feature on an
> #    ENSEMBLE track, so a SINGLE-mode feature (fc only) cannot ride it; a mixed-mode
> #    requirement is REJECTED at construction, raising UnsupportedModelRequirementError
> #    (D4 as corrected 2026-08-18; D22 — exactly ONE forcing track per assignment, so
> #    per-mode splitting is a follow-on, not this contract). FI carries ensemble_mode
> #    per future_known variable (forecast_interface.py:474).
> #  - ONE spatial_representation per track (distinct extraction/HRU); FI declares one
> #    spatial per dynamic spec and v1 rejects multi-spatial (forecast_interface.py:488).
> #  - ONE concrete time_step (FI `req.dynamic` is keyed by time_step, :519,:1096).
> #  - feature SET as a frozenset (hashable). Requirements dedup iff their feature sets
> #    are EQUAL. (In v0/v1 the NWP allowlist is {tp, t_2m}, so feature sets are
> #    homogeneous and this dedups every real case.) Sub/superset feature UNION across
> #    tracks is a DEFERRED optimization, NOT this contract — see residual note below.
> @dataclass(frozen=True, kw_only=True, slots=True)
> class ForcingTrackKey:                  # HASHABLE dedup key — NO horizon values
>     nwp_source: str                      # the repo's existing str (types/station.py:106); no
>                                           # NwpSource type exists in the repo (D12)
>     ensemble_mode: EnsembleMode          # existing enum — exactly ONE mode per track
>     time_step: timedelta                 # hashable; the resolved operational step
>     spatial_representation: SpatialRepresentation  # existing enum — exactly ONE per track
>     features: frozenset[FeatureName]     # hashable feature SET — NO per-feature horizons
>
> # ForcingRequired — the per-assignment PROJECTION (before dedup): the track an
> # assignment needs + its OWN per-feature fetch horizons. Invariant:
> # set(assignment_horizons) == key.features.
> @dataclass(frozen=True, kw_only=True, slots=True)
> class ForcingRequired:
>     key: ForcingTrackKey
>     assignment_horizons: FeatureFetchHorizons   # THIS assignment's per-feature horizons
>     assignment: object                   # (station_id|group_id, model_id) key; concrete in build plan
>
> # ResolvedTrackRequest — the dedup RESULT (exactly one per distinct key).
> # fetch_horizons = per-feature MAX FutureSteps across all assignments sharing the
> # key (the cycle is fetched + completeness-checked at this MAX); `assignments`
> # retains each assignment's ORIGINAL horizons for later per-assignment slicing (≤ max).
> @dataclass(frozen=True, kw_only=True, slots=True)
> class ResolvedTrackRequest:
>     key: ForcingTrackKey
>     fetch_horizons: FeatureFetchHorizons          # per-feature MAX across assignments
>     assignments: tuple[ForcingRequired, ...]       # retained, each with its own horizons
>
> # Reducer contract — pure, deterministic (services/), the projection→fetch bridge:
> #   resolve_tracks(required: list[ForcingRequired]) -> list[ResolvedTrackRequest]
> #   Group `required` by `key`. Per group emit ONE ResolvedTrackRequest whose
> #   fetch_horizons[f] = max(a.assignment_horizons[f] for a in group) for every
> #   f in key.features, and whose `assignments` is the group (retaining each
> #   assignment's own horizons). Deterministic output order (sorted by key). Every
> #   group member satisfies set(assignment_horizons) == key.features (asserted).
> #
> # Completeness gate keys off ResolvedTrackRequest.fetch_horizons (the MAX): the RAW
> # candidate is accepted iff, for every f in key.features, the series reaches
> # fetch_horizons[f] AND carries member_ids == source.expected_member_ids(key) at that
> # horizon (source-derived, NEVER a literal {0..50} or a bare "any member present" —
> # see expected_member_ids above) — so "5-day + 10-day dedup onto one 10-day track" is
> # completeness-checked at 10-day. Applies to BOTH modes: ENSEMBLE checks the full
> # expected set (Plan 151 T5 review fold-in); SINGLE checks its own one-element
> # identity (Plan 151 T8a review fold-in) — a stray/foreign member_id the source
> # never declared must not count toward either mode's completeness.
> # Per-assignment assembly then slices each assignment's own (≤ max) horizons out of
> # the fetched-at-max frame.
> #
> # RESIDUAL (human confirm): feature-set UNION dedup (fetch {tp,t_2m} once to serve a
> # {tp}-only assignment) is intentionally NOT here — it would drop `features` from the
> # equality axis and require the completeness gate + per-assignment slicer to handle
> # superset frames. Moot under the v0/v1 {tp,t_2m} allowlist; revisit if heterogeneous
> # feature sets appear.
>
> # StationTrackOutcome — discriminated union (NOT a nullable payload)
> @dataclass(frozen=True, kw_only=True, slots=True)
> class StationTrackAvailable:
>     cycle: UtcDatetime
>     records: object                      # station-keyed records (typed in the build plan)
>     provenance: NwpCycleSource
> @dataclass(frozen=True, kw_only=True, slots=True)
> class StationTrackUnavailable:
>     reason: StationUnavailableReason     # enum: NO_DATA_AT_CYCLE | EXTRACTION_EMPTY | NOT_SUBSCRIBED |
>                                           # INCOMPLETE_AT_CYCLE | MISSING_POLYGON_COLUMN (D8, D27 additive)
> StationTrackOutcome = StationTrackAvailable | StationTrackUnavailable
>
> @dataclass(frozen=True, kw_only=True, slots=True)
> class TrackFetchResult:
>     resolved_cycle: UtcDatetime
>     station_outcomes: Mapping[StationId, StationTrackOutcome]
>
> class CandidateFetchStatus(Enum):        # candidate-fetch outcome taxonomy
>     COMPLETE = auto()                    # accept
>     ABSENT_INCOMPLETE = auto()           # walk-back eligible
>     TRANSIENT = auto()                   # retry, then walk-back
>     AUTH_CONFIG = auto()                 # flow-fatal (misconfiguration, not a data gap)
>     STORE = auto()                       # flow-fatal
>     # (per-station availability is NOT a candidate status — it lives in StationTrackOutcome)
>
> @dataclass(frozen=True, kw_only=True, slots=True)
> class CandidateFetchResult:              # candidate-LOCAL ownership: fresh per candidate, never reused/mutated;
>     status: CandidateFetchStatus         # completeness predicate validates the RAW result BEFORE any persist
>     cycle: UtcDatetime
>     raw: GriddedForecast | dict[StationId, WeatherForecastResult] | None
> # CandidateFetchResult is constructed SERVICES-side only (D31) — never returned by
> # fetch_requirement. The adapter's own return type is the raw fetch outcome below.
>
> class RawFetchStatus(Enum):              # the ADAPTER's transport-only classification
>     FETCHED = auto()                     # >=1 station committed rows this cycle
>     ABSENT_AT_CYCLE = auto()             # walk-back-eligible absence (total loss after
>                                           # per-HRU containment, OR well-formed-empty)
>
> @dataclass(frozen=True, kw_only=True, slots=True)
> class RawFetchOutcome:                   # fetch_requirement's return type (D31)
>     status: RawFetchStatus
>     cycle: UtcDatetime
>     stations: Mapping[StationId, WeatherForecastResult]
>     missing_polygon_column: frozenset[StationId] = frozenset()   # D27: explicitly
>       # excluded stations, never silently dropped — services/ later attributes
>       # StationTrackUnavailable(MISSING_POLYGON_COLUMN) to each.
>     absent_detail: str | None = None     # diagnostic text for ABSENT_AT_CYCLE only
>
> # Completeness gate precision (D10-completeness-pre-extract): for a pre-extracted
> # (station-keyed dict, not GriddedForecast) candidate the gate has no single global
> # member axis, so it is evaluated per (station, feature, member, horizon) — a
> # candidate-wide member-id union is NOT the predicate. See design D8 for the full
> # per-station verdict + candidate-verdict-from-per-station-verdicts rule.
>
> # AssignmentFailureCause — FORWARD FI-BOUNDARY GROUPING (target). The three COARSE buckets the concrete
> # assignment-level enum (below, landed by Plan 150) rolls up into once the FI-adapter follow-on stops flattening
> # ModelFailure. NOT the code enum today; kept side-by-side with the landed one per Plan 150 D5.
> class AssignmentFailureCause(Enum):      # all three are assignment-local (advance the fallback chain)
>     MISSING_CONTEXT = auto()             # track/context absent -> model NOT called (expected)
>     MODEL_FAILURE = auto()               # returned FI ModelFailure -> ModelFailure.cause preserved structurally
>     UNEXPECTED_EXCEPTION = auto()        # SAP3 backstop
> ```
> `ModelRunContext` stays **service-local** (defined in `services/`; shape per Plan 148). Enum/NewType names above
> reuse existing symbols where they exist (`EnsembleMode`, `NwpCycleSource`, `StationId`/`ModelId`/`GroupId`).
>
> **`AssignmentFailureCause` — landed concrete, assignment-level (Plan 150, service-local in
> `services/run_station_forecast.py`).** Placed **side-by-side** with the coarse FI-boundary grouping above (per
> Plan 150 D5 — one is not replacing the other). This is the enum Plan 150 **lands in code**: eight concrete causes
> at the assignment level, extensible by Phase 3 with **no runner/type rework** (new members + new production sites
> only).
> ```python
> class AssignmentFailureCause(Enum):      # assignment-level: "why did THIS assignment fail" (advance the fallback chain)
>     MODEL_NOT_FOUND = auto()
>     INSUFFICIENT_COVERAGE = auto()
>     NO_ARTIFACT = auto()
>     WARM_UP_LOAD_FAILED = auto()
>     UNSUPPORTED_STATEFUL_ENSEMBLE = auto()   # two return sites, one cause
>     PREDICT_FAILED = auto()                  # conflates FI ModelFailure + unexpected-in-predict FOR NOW (Phase 2-FI follow-on splits it -> FI MODEL_FAILURE | UNEXPECTED_EXCEPTION)
>     QC_FAILED = auto()
>     UNEXPECTED_EXCEPTION = auto()            # loop-level SAP3 backstop only (maps 1:1 to the FI-side UNEXPECTED_EXCEPTION bucket)
>     # Phase 3 ADDS (purely additive): MISSING_CONTEXT, TRACK_UNAVAILABLE
>
> @dataclass(frozen=True, kw_only=True, slots=True)
> class AssignmentSuccess:
>     result: StationForecastResult
> @dataclass(frozen=True, kw_only=True, slots=True)
> class AssignmentFailure:
>     cause: AssignmentFailureCause
>     detail: str
> AssignmentOutcome = AssignmentSuccess | AssignmentFailure
> ```
> `MultiModelForecastResult.failed_models` (see "Multi-model combination types and services" below) changes from
> `dict[ModelId, str]` to `dict[ModelId, AssignmentFailure]` with Plan 150. Mapping to the forward FI-boundary
> grouping: "model not called before/around
> predict" (`MODEL_NOT_FOUND`, `INSUFFICIENT_COVERAGE`, `NO_ARTIFACT`, `WARM_UP_LOAD_FAILED`,
> `UNSUPPORTED_STATEFUL_ENSEMBLE`) vs "SAP3 backstop / graceful post-predict reject" (`PREDICT_FAILED`, `QC_FAILED`,
> `UNEXPECTED_EXCEPTION`); Phase 3's `MISSING_CONTEXT`/`TRACK_UNAVAILABLE` land on the FI-side `MISSING_CONTEXT`
> bucket.
>
> **`ModelRunContext` / `WarmUpState` (Plan 148, Phase 1 — shipped, READ side).** Both are **service-local**
> (defined in `services/operational_inputs.py`, next to `OperationalInputMetadata`) — this spec documents their
> *shape*, not their import path, per the locked convention above.
> ```python
> @dataclass(frozen=True, kw_only=True, slots=True)
> class WarmUpState:                       # returned by load_warm_up_state(store, station_id, model_id, clock)
>     prior_state: bytes | None
>     warm_up_source: WarmUpSource         # existing enum: FRESH | SNAPSHOT | COLD_START
>     warm_up_state_age_hours: float | None
>
> @dataclass(frozen=True, kw_only=True, slots=True)
> class ModelRunContext:                   # the per-assignment run unit, keyed by (station_id, model_id)
>     station_id: StationId
>     model_id: ModelId
>     inputs: StationModelInputs           # shared in Phase 1 (referenced, not copied) — per-assignment inputs
>                                           # are a later phase (component 3 above)
>     observation_staleness_hours: float | None   # shared non-state scalar, copied from OperationalInputMetadata
>     observation_qc_coverage: ObservationQcCoverage  # Plan 316 T2, likewise copied — the QC-coverage verdict
>                                           # the dataframe conversion drops; feeds assess_input_quality
>     nwp_age_hours: float | None                 # shared non-state scalar, copied from OperationalInputMetadata
>     prior_state: bytes | None            # per-assignment (Plan 148's fix: no longer shared across assignments)
>     warm_up_source: WarmUpSource         # per-assignment
>     warm_up_state_age_hours: float | None       # per-assignment
> ```
> **Ownership**: per-assignment run unit + warm-up bundle. `ModelRunContext` deliberately does **not** embed
> `OperationalInputMetadata` — that would expose the *representative* assignment's `warm_up_source`/age under the
> same field names as the context's own per-assignment ones, reintroducing the shared-provenance bug this plan
> fixes. `OperationalInputMetadata.warm_up_source`/`warm_up_state_age_hours` **stay** on that type as shared
> *provenance* because the GROUP path (`assemble_group_operational_inputs`, one call per station with its own
> single group `model_id` — never shared across assignments) still reads them; `OperationalInputMetadata` no
> longer carries `prior_state` at all (removed Plan 148 T2) — the state *bytes* travel only via each assignment's
> own `ModelRunContext`.
>
> **FI boundary vs SAP3-native boundary.** The ForecastInterface's `predict(prior_state=...)` contract
> (`:1733-1761`) is **state-free at the protocol level** — it passes `bytes | None` with no provenance fields; FI
> models never see `warm_up_source`/`warm_up_state_age_hours`. SAP3's own `StationForecastModel.predict` protocol
> (`protocols/forecast_model.py:32`) mirrors that same `prior_state: bytes | None` at the SAP3↔model boundary — the
> provenance fields (`warm_up_source`, `warm_up_state_age_hours`) are a **SAP3-native addition**, carried on
> `ModelRunContext` (station-cycle path) / `OperationalInputMetadata` (GROUP path) for forecast provenance and
> input-quality assessment, never passed into `predict` itself and never part of the FI contract.
>
> **Write side (not yet built).** Phase 1 is READ-side only: the flow still persists only the primary/combination
> model's `new_state` per station-cycle. Per-assignment state *persistence* is a later phase's responsibility (see
> `forecast-cycle-redesign.md` build sequence item 1 / Non-goals).

**Raw NWP grid** (pre-extraction, not per-station):

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class GriddedForecast:
    nwp_source: str
    cycle_time: UtcDatetime
    values: xr.Dataset             # dimensions: member × valid_time × latitude × longitude; weather parameters are data variables, not a dimension coordinate
```

`GriddedForecast` is the raw fetch output before extraction. It is not station-keyed —
it represents a single NWP grid that the `GridExtractor` processes for all stations at once.

**Extracted/fetched results** (station-keyed, produced in bulk):

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class PointForecast:
    nwp_source: str
    cycle_time: UtcDatetime
    values: pl.DataFrame           # columns: valid_time, parameter, member_id|quantile, value

@dataclass(frozen=True, kw_only=True, slots=True)
class BasinAverageForecast:
    nwp_source: str
    cycle_time: UtcDatetime
    values: pl.DataFrame           # columns: valid_time, parameter, member_id|quantile, value

@dataclass(frozen=True, kw_only=True, slots=True)
class ElevationBandForecast:
    nwp_source: str
    cycle_time: UtcDatetime
    values: pl.DataFrame           # columns: valid_time, parameter, band_id, member_id|quantile, value

WeatherForecastResult = PointForecast | BasinAverageForecast | ElevationBandForecast
```

`station_id` is not carried inside these types — bulk operations return
`dict[StationId, WeatherForecastResult]` and station identity lives in the dict key.

Defined in `types/weather.py`.

#### StationDataSource

**DHM implementation (Plan 300):** `adapters/dhm.py::DhmAdapter` also satisfies
`BatchStationDataSource`, retaining the shared outcome types below. Explicit
`config/dhm.py::DhmBinding` values map `(network, station code)` to API station IDs.
The adapter parses the confirmed DHM history contract into metre-valued
`water_level`, UTC `waterLevelOn`, and `ObservationSource.MEASURED`; no discharge
or datum conversion is inferred. Null levels are omitted, malformed non-null
records fail the station, and failed outcomes carry no partial observations.
History uses `(since, clock()]`, bounded windows and validated same-origin/path
continuations; `count` and short pages do not establish completeness. Empty pages
terminate even when they carry a fabricated `next`.

For DHM, unsupported station kinds/networks have no outcome; a supported DHM river
with missing level capability/binding or incompatible unit/datum metadata returns
`CONFIGURATION_ERROR`. Empty completed windows are clean (`failure_cause=None`),
not BAFU's snapshot-specific `NO_DATA`. Request/HTTP/malformed failures use the
existing causes without retries or sensitive response/exception text.
Required request/accepted-byte/cooperative-time bounds span the entire batch.
Preflight is all-or-nothing; runtime failures preserve earlier complete stations
and give later supported sites `BATCH_ABORTED`. Page/byte/request/time exhaustion
uses `RESOURCE_LIMIT`, not a provider-fault cause. Health detail categories are
additive; total availability failure counts and thresholds are unchanged.
Flow 2 reads DHM river water-level cursors and extends only their level QC intervals
to include recovered rows and preceding context, including the latest measurement
under the store's exclusive upper-bound convention. Existing scientific rules and
the Swiss/weather default intervals are unchanged. See the
[DHM activation procedure](../requirements/dhm-api-examples/README.md) for the
remaining QC reachability, freshness and interrupted-QC recovery prerequisites.

```python
class StationDataSource(Protocol):
    def fetch_observations(
        self,
        station_configs: list[StationConfig],
        since: dict[StationId, UtcDatetime],  # last-seen timestamp per station
    ) -> list[RawObservation]: ...
        # Returns raw observations (pre-QC). Empty list if no new data.
```

`RawObservation` and `Observation` are defined in the Entity types section above.

**Plan 175 T3 — `fetch_observations_batch` / `BatchStationDataSource` (NOT part of
this Protocol).** `fetch_observations` stays exactly as above — the locked shape
every `StationDataSource` caller (the recorder, every test fake) depends on.
`ingest_observations_flow` calls `fetch_observations_batch` EXCLUSIVELY (T3), so
any adapter constructed as its `adapter=` argument must offer it — this is a
narrow ADDITIONAL capability, not a `StationDataSource` requirement, captured by
its own Protocol so a type checker can verify it instead of relying on an
`AttributeError` at runtime:

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class StationFetchOutcome:
    station_id: StationId
    observations: tuple[RawObservation, ...]
    failure_cause: FetchOutcomeCause | None   # None = clean poll (possibly zero obs)
    failure_detail: str | None                # None iff failure_cause is None

@dataclass(frozen=True, kw_only=True, slots=True)
class HydroScraperBatchResult:
    outcomes: tuple[StationFetchOutcome, ...]
    # .observations -> flat list[RawObservation] (what fetch_observations() returns)
    # .failed -> tuple[StationFetchOutcome, ...] where failure_cause is not None

class BatchStationDataSource(Protocol):
    def fetch_observations_batch(
        self,
        station_configs: list[StationConfig],
        since: dict[StationId, UtcDatetime],
    ) -> HydroScraperBatchResult: ...

class HydroScraperAdapter:
    def fetch_observations_batch(...) -> HydroScraperBatchResult: ...
        # fetch_observations() delegates to this and returns .observations —
        # both go through the SAME shared LindasRateLimiter (D6), so no
        # caller of either method escapes pacing.

class ReplayStationAdapter:
    def fetch_observations_batch(...) -> HydroScraperBatchResult: ...
        # Plan 175 round 2: a thin per-station regrouping of the results
        # fetch_observations() already computes — NOT a second parse/filter
        # implementation. Added because `ingest_observations_flow` calling
        # this method exclusively meant a `StationDataSource` that only
        # implemented the base Protocol (this adapter, pre-round-2) raised
        # `AttributeError` if ever handed to the flow as `adapter=`.
```

`FetchOutcomeCause` is defined above alongside `PipelineCheckType`. Widening the
`StationDataSource` Protocol itself to carry this shape was the explicit
alternative and was rejected — it would force every `StationDataSource`
implementation to grow this method (or a default/`NotImplementedError` stub)
whether or not it is ever used as `ingest_observations_flow`'s adapter, entangling
the base fetch contract with one flow's typed per-station accounting.
`BatchStationDataSource` gives that flow's parameter an honest type without that
cost — `HydroScraperAdapter` and `ReplayStationAdapter` both satisfy it; a
`StationDataSource` implementation that does not is a caller bug if handed to
`ingest_observations_flow`, not a Protocol violation.

#### WeatherReanalysisSource

Retained for v1 (Nepal / ERA5-Land). `MeteoSwissOpenDataReanalysisAdapter`
implements it for v0 (Swiss). **Plan 183** adds a second concrete
implementation, `Era5LandReanalysisAdapter` (`adapters/era5_land_reanalysis.py`)
— reads ERA5-Land basin-averaged forcing DIRECTLY from
`s3://sloth-dynamic/v1/era5/`, the same store aquacast's training lineage
(`aquaire`) reads, restricted to `{"precipitation", "temperature"}` (radiation
deferred). This exists to VALIDATE v0 Swiss models against the training
lineage (Plan 183 T3 — Caravan climate-index parity), and is selectable via
`DeploymentConfig.reanalysis_source = "era5_land"`
(`adapters/hybrid_reanalysis_factories.py::select_reanalysis_source`) — it is
distinct from the eventual Data-Gateway-mediated ERA5-Land path
`architecture-context.md` describes for production Nepal ingest, which
remains unimplemented.

```python
class WeatherReanalysisSource(Protocol):
    def fetch_reanalysis(
        self,
        station_configs: list[StationWeatherSource],
        start: UtcDatetime,
        end: UtcDatetime,
        parameters: list[str],
    ) -> list[RawHistoricalForcing]: ...
        # Returns flat list of raw forcing records — callers group by station_id as needed.
        # Reanalysis is always pre-extracted (no gridded path). Supports ensemble reanalysis
        # (e.g. ERA5 ensemble members) via member_id field.
```

**Writer-side product-scoped fetch (Plan 115b1 §1F).** The concrete
`MeteoSwissOpenDataReanalysisAdapter` adds a second, product-keyed entry point
used ONLY by the writer side (Flow 6 ingest and the 115b2 backfill) — the
read-side `WeatherReanalysisSource` protocol above is unchanged:

```python
def fetch_products(
    self,
    products: list[ForcingSource],   # exact product tags to fetch
    station_configs: list[StationWeatherSource],
    start: UtcDatetime,
    end: UtcDatetime,
    parameters: list[str],           # additionally restricts by canonical parameter
) -> list[RawHistoricalForcing]: ...
```

`fetch_products` selects EXACTLY the given `products` (both the product tag AND
the canonical parameter must match), so it is never ambiguous the way the
parameter-keyed path becomes once >1 product serves one parameter. Archive-backed
products (RhiresD + the ch01r temperature/sunshine grids) route through the
yearly archive/last family so a historical product-year fetch selects the
per-year NetCDF instead of gapping out; only `RprelimD` (the preliminary live
tail) is daily-only.

**Fail-closed precipitation rule (Plan 115b1 §1F).** Once two precipitation
products are registered (RhiresD + RprelimD), the parameter-keyed
`fetch_reanalysis(..., ["precipitation"])` **raises `ConfigurationError`** — it
cannot disambiguate which product the caller wants. Precipitation is served ONLY
via `fetch_products`; the other four canonical parameters (one product each)
still resolve on the parameter path unchanged.

**Per-product high-water-mark discovery (Plan 115b2 §3A/§3C).** Generalises
1D's RhiresD-only `discover_rhiresd_boundary()` (kept as a thin wrapper) to
every product:

```python
def discover_product_boundary(self, product: ForcingSource) -> UtcDatetime | None: ...
    # Latest date any asset of `product` has been published, scanning the
    # archive/last-monthly/daily STAC asset families. None = no asset yet
    # (never substituted with "today" — the caller must handle it).
```

**MeteoSwiss reanalysis binding + chunked backfill (Plan 115b2, `services/reanalysis_backfill.py`).**
Bind-before-backfill: the adapter only processes configs declaring its own
`nwp_source`, so a backfill with no binding does nothing and reports success.

```python
def eligible_meteoswiss_configs(
    stations: list[StationConfig], basin_store: BasinStore,
) -> list[StationWeatherSource]: ...
    # §3D — every station with a VALID basin polygon (Polygon/MultiPolygon);
    # a station lacking one is logged and excluded, never silently dropped.

def bind_meteoswiss_reanalysis_fleet(
    station_store: StationStore, basin_store: BasinStore,
) -> BindingBackfillResult: ...
    # §2A — one-shot binding backfill for the EXISTING fleet. Idempotent.

def discover_backfill_spans(adapter: MeteoSwissBackfillAdapter) -> list[BackfillSpan]: ...
    # §3A split rule as half-open [start, end) windows bounded by EACH
    # product's own high-water mark (never a single shared T): RhiresD over
    # [1981-01-01, R+1d), RprelimD over [R+1d, hwm(rprelimd)+1d), and one
    # span each for TabsD/TminD/TmaxD/SrelD over [1981-01-01, hwm(p)+1d).
    # A product with no published asset yet is OMITTED, not substituted.

def run_backfill(
    *, adapter: MeteoSwissBackfillAdapter, forcing_store: HistoricalForcingStore,
    station_configs: list[StationWeatherSource], spans: list[BackfillSpan] | None = None,
    station_batch_size: int = 50,
) -> BackfillResult: ...
    # §3A-§3C — chunked (product, year, station-batch) work units, each
    # persisted before the next (never holds the full series in memory).
    # Resumable: fetch_covered_days() gap-detects on the LOGICAL key
    # (excluding version) BEFORE fetching, so an already-covered chunk is
    # skipped with ZERO network calls, and a re-run over complete data is a
    # no-op.
```

Station onboarding (`services/onboarding.py`) wires this: Step 4c writes the
MeteoSwiss binding for every eligible station resolved that run (§2B), then —
when a `reanalysis_adapter` is supplied (production onboarding always
supplies one; unit tests using fakes are unaffected) — runs the per-station
backfill and withholds OPERATIONAL promotion (Step 8) from a MeteoSwiss-eligible
station until its backfill has landed at least one row (§2C).

**Full availability-range discovery (Plan 115b3 §4C).** Generalises
`discover_product_boundary` (latest END only) to the FULL range, reusing the
same STAC-scanning infrastructure:

```python
def discover_product_availability_range(
    self, product: ForcingSource,
) -> tuple[date, date] | None: ...
    # (earliest_start, latest_end) across every asset published for
    # `product`, scanning the archive/last-monthly/daily STAC asset
    # families. None = no asset yet.
```

**Validation gate — reference comparison + live-tail residual (Plan 115b3
§4A-§4D, `services/validation_gate.py`).** A GO/NO-GO analysis gate, not a
production step: reads `historical_forcing`, writes nothing. Runs after the
115b2 backfill and before the 115b4 reader flip.

```python
class GateVerdict(StrEnum):
    PASS = "pass"
    FLAG = "flag"
    ESCALATE = "escalate"
    DATA_QUALITY_ESCALATE = "data_quality_escalate"  # coverage gap / degenerate denominator

def classify_precip_rel_bias(rel_bias: float) -> GateVerdict: ...
    # |rel_bias| <=5% pass, >5% flag, >20% escalate (SIGNED input, gated on
    # the ABSOLUTE VALUE — a large negative bias must not falsely pass).

def classify_temperature(mean_bias: float, rmse: float) -> GateVerdict: ...
    # BOTH mean_bias and rmse thresholded in degC: pass <=> |mean_bias|<=0.5
    # AND rmse<=1.0; escalate <=> |mean_bias|>1.0 OR rmse>2.0.

def evaluate_precip_basin(
    station_id: StationId, code: str,
    ours: dict[date, float], camels: dict[date, float],
    expected_dates: frozenset[date],
) -> BasinPrecipResult: ...
def evaluate_temperature_basin(
    station_id: StationId, code: str,
    ours: dict[date, float], camels: dict[date, float],
    expected_dates: frozenset[date],
) -> BasinTemperatureResult: ...
    # §4A/§4B — `expected_dates` is the FULL comparison-window date set; a
    # basin/date present on one side but not the other (or absent from either
    # vs expected_dates) is a coverage gap: forces DATA_QUALITY_ESCALATE,
    # never silently inner-joined.
    # A non-positive CAMELS total does the same (never divides by it).

def run_reference_comparison(
    store: HistoricalForcingStore, stations: list[StationConfig],
) -> ReferenceComparisonReport: ...
    # Per station: meteoswiss_rhiresd/precipitation vs camels-ch/precipitation,
    # meteoswiss_tabsd/temperature vs camels-ch/temperature, over
    # [1981-01-01, 2021-01-01).

def discover_overlap_window(adapter: MeteoSwissBoundaryAdapter) -> OverlapWindow | None: ...
    # §4C — the STAC date INTERSECTION of RhiresD and RprelimD availability
    # (discover_product_availability_range on both). None if either product
    # has no asset yet, or the ranges don't overlap.

def fetch_overlap_products(
    adapter: MeteoSwissBoundaryAdapter, station_configs: list[StationWeatherSource],
    window: OverlapWindow,
) -> tuple[list[RawHistoricalForcing], list[RawHistoricalForcing]]: ...
    # One-off measurement fetch (RhiresD, RprelimD) over the SAME overlap
    # window — separate from the 115b2 archive backfill.

def compute_live_tail_residual(
    rhiresd_rows: list[RawHistoricalForcing], rprelimd_rows: list[RawHistoricalForcing],
    window: OverlapWindow,
) -> LiveTailResidualResult: ...
    # §4D — the one genuinely attributable number. Compares ONLY paired
    # (station, date) rows; unpaired rows are excluded and counted, never
    # silently dropped.
```

`scripts/validate_forcing_reference.py` runs 4A-4D against a live database +
STAC and prints the per-basin report (read-only; the 4C/4D fetch is never
persisted).

#### ForeignForecastSource

Pulls published forecasts from an upstream SAPPHIRE instance. Implementation deferred to v1.

```python
@runtime_checkable
class ForeignForecastSource(Protocol):
    def fetch_published_forecasts(
        self,
        upstream_station_ids: list[str],
        since: UtcDatetime,
    ) -> list[ForeignForecast]: ...
```

Module: `protocols/adapters.py`

#### PipelineStatusSource

Used by Flow 4 step 4.4 to query flow run health. Abstracts the Prefect API behind a Protocol for testability.

`FlowRunStatus` is defined in `types/pipeline.py` (see § FlowRunStatus above).

```python
@runtime_checkable
class PipelineStatusSource(Protocol):
    def fetch_recent_runs(
        self,
        flow_names: list[str],
        since: UtcDatetime,
    ) -> list[FlowRunStatus]: ...
```

Production implementation wraps the Prefect client. Tests inject a `FakePipelineStatusSource` returning pre-configured states.

Module: `protocols/adapters.py`

#### GridExtractor

Bulk extraction from a raw NWP grid for all stations at once. One grid read, all station geometries processed.

```python
@runtime_checkable
class GridExtractor(Protocol):
    def extract(
        self,
        grid: xr.Dataset,
        configs: list[StationWeatherSource],
        basins: dict[StationId, Basin],
        cycle_time: UtcDatetime,
        nwp_source: str,
    ) -> dict[StationId, BasinAverageForecast | ElevationBandForecast]: ...
        # Geometry comes from basins dict: basin.geometry for basin-average,
        # basin.band_geometries for elevation-band. configs carries extraction_type
        # to dispatch. POINT configs are filtered out before calling GridExtractor.
        # Mixed extraction types handled in one grid read.
```

Module: `protocols/grid_extractor.py`

---

### NotificationAdapter

```python
class NotificationAdapter(Protocol):
    def send(
        self,
        channel: NotificationChannel,
        recipients: list[str],         # email addresses, phone numbers, or webhook URLs
        subject: str,
        body: str,
        alert: Alert | None = None,    # structured alert data for rich formatting
    ) -> None: ...
        # Raises on permanent failure. Transient failures are retried by the sweep task.
```

Module: `protocols/notification.py`

---

## DeploymentConfig

Loaded from `config.toml` at startup. Pydantic model (system boundary).

```python
from pydantic import BaseModel

class DeploymentConfig(BaseModel):
    # --- Danger levels ---
    danger_levels: list[DangerLevelDefinition]

    # --- Seasons ---
    seasons: list[SeasonDefinition]

    # --- Skill interpretation ---
    skill_interpretation: list[SkillInterpretationScheme]

    # --- Data retention ---
    # Tiered: hot (PostgreSQL / object store) → cold (Parquet) → delete at max_retention_days.
    # Total lifetime = max_retention_days from creation. Hot window per data class.
    weather_hot_days: int = 180              # weather data hot window (raw grids + extracted NWP + observations)
    forecast_hot_days: int = 548             # runoff forecast + hindcast hot window (~1.5 years)
    max_retention_days: int                  # total lifetime for all data (no default — must be set)
    # Constraint: max_retention_days > forecast_hot_days (validated at load time)

    # --- Observation staleness ---
    observation_staleness_warning_hours: float = 6.0  # Flow 1 step 1.6 warning threshold

    # --- Model onboarding ---
    skill_gate_thresholds: dict[str, float] = {}  # metric_name → minimum value; empty = pass-through (auto-promote)
    available_nwp_parameters: frozenset[str] = frozenset({"precipitation", "temperature"})
        # Forecast/future-dynamic availability: NWP parameters this deployment's NWP
        # source actually delivers. Used by model onboarding compatibility (M.2) to
        # validate future_dynamic_features. v0 default: ICON-CH2-EPS provides
        # precipitation and temperature.
    available_past_only_nwp_parameters: frozenset[str] = frozenset({"relative_sunshine_duration"})
        # Past-dynamic-ONLY reanalysis parameters (Plan 115b1 §1E): parameters with a
        # self-derived MeteoSwiss reanalysis product but no forecast counterpart (e.g.
        # SrelD — ICON-CH2-EPS fetches only precipitation/temperature). Advertising
        # these in available_nwp_parameters would let a model declare them as
        # future-dynamic, which can never be delivered operationally.

    @property
    def available_past_nwp_parameters(self) -> frozenset[str]:
        # Past-dynamic availability = available_nwp_parameters | available_past_only_nwp_parameters.
        # validate_compatibility (and validate_compatibility_for_unit) now take
        # available_past_features and available_future_features SEPARATELY —
        # past_dynamic_features is checked against this property, future_dynamic_features
        # against available_nwp_parameters. Before Plan 115b1 a single conflated set served
        # both checks.
        ...

    # --- NWP lateness ---
    nwp_max_wait_hours: float = 3.0            # max wait for expected NWP delivery
    nwp_max_fallback_age_hours: float = 12.0   # max age of fallback NWP cycle
    # Plan 090 age-delay guard. DEFAULT stays 105 for backward compatibility;
    # the Swiss deployment ships 210 (Plan 213) — a deliberate over-estimate above
    # the measured 160.0-173.1 min (Plan 196 T1, n = 6), not the measurement itself.
    nwp_cycle_min_age_minutes: int = 105       # min cycle age before use (config.toml: 210)

    # --- Warm-up state (conceptual models) ---
    warm_up_snapshot_max_age_hours: float = 48.0  # default; season-dependent override below
    warm_up_snapshot_max_age_monsoon_hours: float = 24.0  # shorter during wet season

    # --- Flow regime ---
    flow_regime_p50_percentile: float = 50.0   # customizable percentile boundary
    flow_regime_p90_percentile: float = 90.0

    # --- Per-source alert enablement (v0-scope.md §A8c) ---
    # Per-source flags allow incremental activation: pipeline alerts first,
    # then observation alerts, then forecast alerts. All default false for v0.
    enable_forecast_alerts: bool = False         # gates Flow 1 Phase C (steps 1.12-1.14)
    enable_observation_alerts: bool = False      # gates Flow 2 steps 2.8-2.10
    enable_pipeline_alerts: bool = False         # gates Flow 4 steps 4.6-4.7
    threshold_check_mode: Literal["raw", "published", "both"] = "raw"  # v0: raw only

    # --- Threshold inference ---
    infer_missing_thresholds: bool = False      # v1+ only

    # --- Skill promotion ---
    min_skill_samples: int = 100               # minimum forecast-observation pairs
    min_skill_seasons: int = 2                 # must cover wet + dry

    # --- Skill generations (Plan 235 per-run scope, blocker #4; tightened by
    # the independent-review fixer round) ---
    # Two-release rollout gate: True tags skill_scores/skill_diagrams with a
    # generation and publishes a skill_generations row (compute_skills_task,
    # compute_combined_skills_task, services.onboarding._compute_skill).
    # False keeps the pre-235 baseline shape (generation_id=NULL, no publish)
    # so a rollback mid-rollout lands on an image that already understands
    # every row on disk. Default FALSE — Release A ships the additive schema
    # plus every generation-aware reader with writes UNCHANGED; an operator
    # flips this to True only for Release B, in a separately reviewed
    # change, once every rollback image in the fleet is already
    # generation-aware.
    enable_skill_generations: bool = False

    # --- Display ---
    default_display_timezone: str = "UTC"      # IANA timezone for API/dashboard default
    delivered_data_provider: str | None = None  # label for delivered-file discharge in dataset provenance; blank -> None

    # --- Calendar ---
    calendar: Literal["gregorian", "bikram_sambat"] = "gregorian"
    # Nepal uses Bikram Sambat for official reporting. When configured, API and
    # bulletin generation convert Gregorian dates to BS for display. Internal
    # storage remains UTC Gregorian.

    # --- Input quality assessment ---
    input_quality: InputQualityConfig = InputQualityConfig()

    # --- Multi-model alert strategy ---
    alert_model_strategy: ModelCombinationStrategy = ModelCombinationStrategy.PRIMARY
    min_operational_ensemble_size: int = 20
    min_operational_quantile_levels: int = 7

    # --- Quarantined evaluation-only collector archive paths ---
    # Gated: unset means the corresponding collector flow no-ops; it never
    # falls back to any operational path. These paths ARE part of
    # DeploymentConfig (parsed from their own [adapters.*] TOML section by
    # load_config, then stripped from the adapters dict before validation —
    # see config/deployment.py).
    bafu_forecast_archive_path: Path | None = None
        # Plan 111 route-C BAFU forecast collector. Set from
        # [adapters.bafu_forecast].archive_base_path.
    bafu_observation_archive_path: Path | None = None
        # Plan 136 BAFU LINDAS observation archive collector. Set from
        # [adapters.bafu_observation].archive_base_path.
```

### InputQualityConfig

Thresholds used by `assess_input_quality()` (Flow 1 step 1.7) to assign `InputQualityLevel` per dimension.

```python
class InputQualityConfig(BaseModel):
    obs_degraded_hours: float = 12.0
        # observation staleness → DEGRADED (must be > observation_staleness_warning_hours)
    nwp_age_partial_hours: float = 9.0
        # NWP cycle age → PARTIAL
    nwp_age_degraded_hours: float = 11.0
        # NWP cycle age → DEGRADED (must be <= nwp_max_fallback_age_hours)
    warmup_snapshot_age_partial_hours: float = 24.0
        # warm-up snapshot age → PARTIAL (default; caller may override per season)
    warmup_snapshot_age_degraded_hours: float = 42.0
        # warm-up snapshot age → DEGRADED (must be <= warm_up_snapshot_max_age_hours;
        # for monsoon deployments, must be <= warm_up_snapshot_max_age_monsoon_hours)
    forcing_recent_steps: int = Field(default=2, ge=0)
        # Plan 239 T1b: how many of the MOST RECENT past-forcing buckets must be present
        # before a gap counts as DEGRADED rather than PARTIAL. A fixed count, one rule for
        # every model. Must be >= 0 — a negative value put the cutoff in the FUTURE and
        # inverted the rule. 0 means "no recent window", so every gap is PARTIAL.
```

Cross-validators (enforced at `DeploymentConfig` load time):
- `obs_degraded_hours > observation_staleness_warning_hours`
- `nwp_age_partial_hours < nwp_age_degraded_hours`
- `nwp_age_degraded_hours <= nwp_max_fallback_age_hours`
- `warmup_snapshot_age_partial_hours < warmup_snapshot_age_degraded_hours`
- `warmup_snapshot_age_degraded_hours <= warm_up_snapshot_max_age_hours`

Module: `config/deployment.py`

This is the deployment-wide config. Adapter-specific config (adapter types, cache ages,
archive flags) lives in the `[adapters]` section of `config.toml` and is loaded separately
by each adapter — not part of `DeploymentConfig`.

Deployment-specific parameters live in `[[parameters]]` sections of `config.toml` — loaded
during Flow 0 step 0.6 and upserted into the `parameters` table. See `architecture-context.md`
§`parameters` table for the schema and extensibility model.

Module: `config/deployment.py`

### Dependency injection rule

`DeploymentConfig` is always passed as a parameter to service functions and flow tasks — never imported as a module-level singleton. Loading from `config.toml` happens once at application startup (in `flows/` or `api/` entrypoints) and the resulting object is threaded through all calls.

Pattern:
```python
# WRONG — untestable
from sapphire_flow.config import get_config
def check_thresholds(ensemble: ForecastEnsemble) -> list[ExceedanceResult]:
    config = get_config()  # hidden dependency
    ...

# RIGHT — testable
def check_thresholds(ensemble: ForecastEnsemble, config: DeploymentConfig) -> list[ExceedanceResult]:
    ...
```

Tests construct `DeploymentConfig(...)` directly with only the fields relevant to the behavior under test.

---

## Test fakes

Test fakes are first-class infrastructure — in-memory implementations of Store and Adapter Protocols used by service-layer unit tests. Fakes are stored in `tests/fakes/` and are `runtime_checkable`-verified against their Protocol in their own test file.

### Directory structure

```
tests/fakes/
  fake_stores.py          # In-memory implementations of all Store Protocols
  fake_adapters.py        # Deterministic implementations of Adapter Protocols
  fake_models.py          # Deterministic ForecastModel returning fixed ensembles
  fake_clock.py           # Fixed or stepping clock for UtcDatetime injection
  fake_pipeline_status.py # Fake PipelineStatusSource for Flow 4 tests
```

### Fake store contracts

All fake stores use `dict[ID, Entity]` or `list[Entity]` as backing storage. They implement the full Protocol interface:
- `FakeObservationStore` — keyed on `(station_id, parameter, timestamp)`. Raises on duplicate natural keys.
- `FakeForecastStore` — keyed on `ForecastId`. Tracks status transitions; raises `ConflictError` on version mismatch (same as production).
- `FakeAlertStore` — keyed on `AlertId`. Enforces partial unique index (one active alert per station/alert_level/source) in memory.
- `FakeWeatherForecastStore` — backed by `list[WeatherForecastRecord]`. Implements `fetch_lookback` with simple range scan, honouring the `parameters` / `member_ids` filters.
- `FakeSkillStore` — backed by `list[SkillScore]`. Supports `computation_version` queries.
- `FakeParameterStore` — backed by `dict[str, ParameterDefinition]`. Seeded from canonical parameter list.

### Fake adapter contracts

- `FakeWeatherForecastSource` — returns a pre-configured `GriddedForecast` or `dict[StationId, WeatherForecastResult]` regardless of input. Configurable via constructor.
- `FakeStationDataSource` — returns a pre-configured list of `RawObservation`.
- `FakeNotificationAdapter` — records calls to `send()` as `list[SentNotification]` for assertion. Never actually sends.
- `FakePipelineStatusSource` — returns pre-configured `list[FlowRunStatus]`.

### Fake model contract

- `FakeForecastModel` — `predict()` returns a deterministic `ForecastEnsemble` (configurable member count, constant values). `train()` returns a trivial artifact. Declares `data_requirements.static_features = frozenset()` (no static attributes needed). Ignores `static_attributes` in inputs. Useful for testing the orchestration and service layers without real ML.

### Verification

Each fake has a test: `assert isinstance(FakeObservationStore(), ObservationStore)` — ensures Protocol conformance. These tests run in CI and catch any Protocol signature drift.

---

## Multi-model combination types and services (v0b, Plan 026)

### MultiModelForecastResult

Returned by `run_all_station_forecasts()`. Carries all per-model results from a single forecast cycle run, including the `combinable_results` subset that excludes categorical fallback-tier models.

Module: `services/run_station_forecast.py`

```python
@dataclass(frozen=True, kw_only=True, slots=True)
class MultiModelForecastResult:
    station_id: StationId
    results: dict[ModelId, StationForecastResult]  # all successful models
    priorities: dict[ModelId, int]                  # model_id → assignment priority
    primary_model_id: ModelId | None               # highest-priority success (for fallback)
    failed_models: dict[ModelId, AssignmentFailure] # model_id → structured failure (cause + detail)

    @property
    def combinable_results(self) -> dict[ModelId, StationForecastResult]:
        """Results from non-fallback models only (model_id not in FALLBACK_MODEL_IDS)."""
        return {
            mid: r for mid, r in self.results.items()
            if mid not in FALLBACK_MODEL_IDS
        }
```

**Plan 150 (landed):** `failed_models`'s value type changed from `str` to `AssignmentFailure`
(`cause: AssignmentFailureCause`, `detail: str`) — see the landed concrete `AssignmentFailureCause` /
`AssignmentSuccess` / `AssignmentFailure` / `AssignmentOutcome` shapes documented above (§ "AssignmentFailureCause —
landed concrete, assignment-level"). `_run_single_model` returns `AssignmentOutcome` instead of
`StationForecastResult | str`; `run_all_station_forecasts` dispatches via `match` and wraps the call in a
per-assignment backstop `try` that converts an unanticipated exception into
`AssignmentFailure(cause=AssignmentFailureCause.UNEXPECTED_EXCEPTION, ...)` rather than letting it escape and darken
the whole station.

**Plan 404 T2 (landed):** `AssignmentFailure` gains one field,
`rejected: RejectedAssignmentPayload | None = None`, set only for a
`QC_FAILED` cause (see "RejectedForecast" above) — every other cause
leaves it `None`. The PRIMARY-mode wrapper `run_station_forecast` (same
module) no longer returns `StationForecastResult | None`; it returns
`PrimaryForecastOutcome(result: StationForecastResult | None,
failed_models: dict[ModelId, AssignmentFailure])`, so a rejected
assignment's payload is no longer discarded on that path. The group path's
`run_group_forecast` (`services/run_group_forecast.py`) likewise no longer
returns a bare `dict[StationId, StationForecastResult]`; it returns
`GroupForecastOutcome(results: dict[StationId, StationForecastResult],
rejected: tuple[RejectedAssignmentPayload, ...] = (),
expected_station_ids: tuple[StationId, ...] = (),
unavailable_members: tuple[GroupMemberInputIssue, ...] = ())` — one entry per
rejected station (D3), or raises `GroupForecastError` (carrying the
rejections gathered so far plus the original exception) if a later
station's build raised an ordinary error after an earlier one was already
rejected.

The group input service also exposes `GroupInputAssembly`: the full expected
execution roster, optional assembled `GroupModelInputs`, per-station metadata,
and typed `GroupMemberInputIssue(station_id, reason)` exclusions. The legacy
assembler remains a tuple/None wrapper; the forecast cycle uses the structured
outcome even when every member is unavailable. `GroupMemberInputReason` identifies
cadence mismatch, missing declared static, unsafe mixed numeric static conversion,
insufficient future coverage, anticipated insufficient input, missing forecast
binding, or missing explicitly required past-target history. This is not persisted attempt state and does not classify a whole-model
failure or QC rejection as an input shortage. Required past targets are the
FI boundary projection of actual past-known names intersected with output
targets, carried by `ModelDataRequirements.required_past_targets`. `None` means
legacy/unspecified, while an explicit empty set means no target input history.
`declared_lookbacks` remains forcing-only; neither it nor output names alone
implies a target-history requirement. Missing required rows/columns are refused per
member, not converted to synthetic null histories. Nonempty short/sparse target
histories and native models without these declarations retain existing behavior.

`OperationalInputMetadata.past_forcing_before_conformance` is an optional internal
Polars frame (default None, excluded from dataclass comparison/repr). Group assembly
retains the unmodified past forcing there so quality flags and failed-batch gap
diagnostics use pre-fill membership with the caller's input-quality settings. The
model receives only the conformed numeric frames. This adds no FI contract or
public data/diagnostic field.

**Plan 805 A4b (sub-daily two-branch assembly):** a GROUP model with secondary
branches (`secondary_branches_of`) is assembled by
`services/subdaily_operational_inputs.py::assemble_subdaily_station_inputs`, dispatched
at the one per-station call site of `assemble_group_operational_inputs_outcome`; the
daily `assemble_station_operational_inputs` is unchanged. It returns
`(StationModelInputs, OperationalInputMetadata)` or a frozen
`SubdailyInputFailure(reason, detail, message)`, mapped to a member issue. Its
past-target frames (both branches) carry Int64 `available_at_us:discharge` (bucket
stamp + step, UTC epoch microseconds).
`GroupMemberInputIssue` gains `detail: InputFailureDetail | None = None`
(`Literal["past_discharge", "past_weather", "future_weather", "statics",
"late_icon_cycle"]`), set only for a multi-branch model (assembly failures, and the FI
adapter's NaN-gate issues from their `past_known.*` / `future_known.*` count keys);
every daily path keeps `None`. `OperationalInputMetadata.icon_filled_days: int | None =
None` carries the number (0 to 3) of newest daily-past days taken from ICON on that
path only. Plan 805 A10b adds `discharge_missing_days`, `discharge_missing_bins` and
`discharge_imported_hours` (`int | None = None`, same path only): past discharge
CET days and 3 h bins left NaN (never filled), and the imported hourly end-stamps in
(earliest past-window start, issue], counted whether or not their bucket then passed
(this includes the first live hour when a gauge's first live row sits exactly on the hour).
Plan 805 A10f: `discharge_missing_*` count OLDER gaps only (tier 1: at most 10 CET days,
in runs of at most 3, and 7 3 h bins; beyond that the gauge fails with
`MISSING_REQUIRED_TARGET` / `past_discharge`). An absent NEWEST bin or CET day does not
fail the gauge (tier 2): `degraded_input: DegradedInput | None = None` (`none`,
`newest_bin`, `newest_day`, `newest_bin_and_day`; same path only) labels it, and tier 2 must
become a hard refusal when the model leaves shadow use.

### Forecast combination service

Module: `services/forecast_combination.py`

```python
def combine_ensembles_pooled(
    ensembles: dict[ModelId, dict[str, ForecastEnsemble]],
) -> dict[str, ForecastEnsemble]:
    """Merge >=2 models' member ensembles into a pooled ensemble per parameter, over the
    INTERSECTION of their valid_time sets (Plan 222 D2) — never the union: two model
    families can sit on different grids, and unioning let the member count (and the
    median) alternate timestamp to timestamp. Only MEMBERS-representation ensembles are
    included; QUANTILES ensembles are skipped with a warning. A parameter with fewer
    than 2 MEMBERS contributors, or an empty intersection, is dropped entirely — never
    narrowed to a smaller pool. Member IDs are remapped sequentially to avoid collision."""

def compute_bma_weights(
    skill_scores: dict[ModelId, float],  # model_id → mean CRPS (lower is better)
) -> dict[ModelId, float]:
    """Derive per-model BMA weights from skill scores via inverse-CRPS normalization.
    Weight_i = (1/CRPS_i) / sum(1/CRPS_j). Returns weights summing to 1.0.
    Models with missing or non-positive CRPS are excluded (weight = 0)."""

def combine_ensembles_bma(
    ensembles: dict[ModelId, dict[str, ForecastEnsemble]],
    weights: dict[ModelId, float],
    n_members: int = 100,
) -> dict[str, ForecastEnsemble]:
    """Weight-proportional member sampling: draw n_members from the pooled set with
    probability proportional to each model's BMA weight. Only MEMBERS-representation
    ensembles are included. Falls back to pooled if weights are absent."""

def compute_bma_skill_cross_validated(
    station_id: StationId,
    parameter: str,
    hindcasts_by_model: dict[ModelId, list[HindcastForecast]],
    observations: list[Observation],
    thresholds: ...,
    flow_regime_config: ...,
    seasons: ...,
    skill_source: SkillSource,
    clock: Callable[[], UtcDatetime],
    uuid_factory: Callable[[], UUID],
) -> tuple[list[SkillScore], list[SkillDiagram]]:
    """Two-fold temporal cross-validation: split hindcast period in half, train BMA weights
    on each half, evaluate on the other half, average the resulting skill scores.
    Yields an out-of-sample BMA skill estimate stored with model_id = BMA_MODEL_ID."""

def build_combined_forecasts(
    station_id: StationId,
    multi_result: MultiModelForecastResult,
    strategy: ModelCombinationStrategy,
    nwp_metadata: ...,
    clock: Callable[[], UtcDatetime],
    uuid_factory: Callable[[], UUID],
    weights: dict[ModelId, float] | None = None,  # BMA weights; None → pooled fallback
) -> list[OperationalForecast]:
    """Construct combined OperationalForecast records from multi_result.combinable_results.
    Returns empty list if fewer than 2 combinable models succeeded (caller falls back to primary).
    Sets combination_strategy, source_model_ids, model_artifact_id=None, and sentinel model_id.
    When strategy=BMA and weights are provided, delegates to combine_ensembles_bma();
    falls back to combine_ensembles_pooled() if weights are absent.
    Plan 222 D6: a combined ensemble left with fewer than 2 distinct valid_times (a
    single-timestamp pooling intersection) is DROPPED here, not persisted — the store
    would otherwise fabricate a 1-hour time_step for it. A single-timestamp ensemble is
    still a legal combine_ensembles_pooled() result; the floor is this persistence
    boundary only (services/skill/combined_skill.py calls the shared combine function
    directly and is unaffected).
    Plan 222 D6 (fixer round): >= 2 distinct valid_times is not sufficient either — the
    intersection can drop an INTERIOR timestamp instead of a trailing one, leaving unequal
    consecutive gaps; that non-uniform grid is DROPPED here too, for the same
    persistence-boundary reason (the store derives native_step_seconds from the first
    pair on readback). Even when the surviving valid_times ARE uniformly spaced, the
    delta they actually have can differ from the ref contributor's DECLARED time_step —
    a uniformly COARSENED intersection (e.g. an hourly contributor reduced by the
    intersection to every other timestamp) keeps combine_ensembles_pooled()'s stale
    ref_ensemble.time_step. The persisted ensemble's time_step is therefore derived
    from the surviving grid's sole consecutive delta and rebuilt via
    dataclasses.replace() before persistence, never taken as-is from the combine
    functions' output, so an in-memory read and a post-persistence reload agree."""
```

### Combined skill computation service

Module: `services/skill/combined_skill.py`

```python
def compute_combined_skill(
    station_id: StationId,
    parameter: str,
    strategy: ModelCombinationStrategy,
    hindcasts_by_model: dict[ModelId, list[HindcastForecast]],
    observations: list[Observation],
    thresholds: ...,
    flow_regime_config: ...,
    seasons: ...,
    skill_source: SkillSource,
    clock: Callable[[], UtcDatetime],
    uuid_factory: Callable[[], UUID],
) -> tuple[list[SkillScore], list[SkillDiagram]]:
    """Construct the combined ensemble at each time step where ALL models have hindcasts
    (intersection, not union), then run the standard verification suite with
    model_id = POOLED_MODEL_ID and artifact_id = None.
    Prefect task wrapper: compute_combined_skills_task."""
```

---

## Module map

Summary of where each type and Protocol lives in the source tree:

```
src/sapphire_flow/
├── types/
│   ├── ids.py              # StationId, ModelId, ObservationId, ForecastAdjustmentId, HistoricalForcingId, etc.
│   ├── datetime.py         # UtcDatetime, ensure_utc()
│   ├── enums.py            # All enums (including OnboardingOutcome — in-memory only, no DB column)
│   ├── domain.py           # GeoCoord, ParameterDefinition, DangerLevelDefinition, QcFlag,
│   │                       #   QcRuleParams, QcRuleSet, StationQcOverride, ClimBaseline,
│   │                       #   SeasonDefinition, ExceedanceResult, SkillInterpretationScheme, etc.
│   ├── ensemble.py         # ForecastEnsemble
│   ├── model.py            # StationInputData, StationModelInputs, GroupModelInputs,
│   │                       #   StationTrainingData, GroupTrainingData,
│   │                       #   ModelDataRequirements, ModelParams, ModelArtifact,
│   │                       #   ModelRecord, ModelRegistryEntry, ModelArtifactRecord,
│   │                       #   stack_model_inputs()
│   ├── training.py         # TrainingUnit, HindcastStepResult
│   ├── onboarding.py       # OnboardingResult
│   ├── model_onboarding.py # CompatibilityReport, SkillGateResult,
│   │                       #   OnboardingUnitResult, ModelOnboardingResult,
│   │                       #   ONBOARDING_FAILED_OUTCOMES, ONBOARDING_SKIPPED_OUTCOMES
│   │                       #   (imports TrainingUnit, HindcastStepResult from types/training.py;
│   │                       #    imports ArtifactId from types/ids.py)
│   ├── observation.py      # Observation, RawObservation
│   ├── forecast.py         # OperationalForecast, HindcastForecast, ForecastAdjustment, ForeignForecast
│   ├── weather.py          # WeatherForecastRecord, PointForecast, BasinAverageForecast,
│   │                       #   ElevationBandForecast, GriddedForecast
│   ├── historical_forcing.py # RawHistoricalForcing, HistoricalForcingRecord
│   ├── alert.py            # Alert
│   ├── skill.py            # SkillScore, SkillDiagram, FlowRegimeConfig
│   ├── station.py          # StationConfig, ModelAssignment, GroupModelAssignment, StationWeatherSource
│   ├── basin.py            # Basin
│   ├── rating_curve.py     # RatingCurve
│   ├── pipeline.py         # PipelineHealthRecord, FlowRunStatus
│   └── auth.py             # User (v1.x design intent), AccessToken (REALIZED, Slice C), AuditEntry (REALIZED, Slice B)
├── schemas/
│   └── forecast.py         # ForecastAdjustmentItem (Pydantic boundary validation)
├── protocols/
│   ├── forecast_model.py   # ForecastModel
│   ├── stores.py           # All store Protocols + ConflictError
│   │                       #   (ObservationStore, ForecastStore, HindcastStore,
│   │                       #    WeatherForecastStore, AlertStore, SkillStore,
│   │                       #    ModelArtifactStore, StationStore, StationGroupStore,
│   │                       #    PipelineHealthStore, RatingCurveStore,
│   │                       #    FlowRegimeConfigStore, ForecastAdjustmentStore,
│   │                       #    ForeignForecastStore, HistoricalForcingStore,
│   │                       #    BasinStore, ModelStateStore, ModelStore, ParameterStore)
│   ├── adapters.py         # WeatherForecastSource, StationDataSource, WeatherReanalysisSource,
│   │                       #   ForeignForecastSource, PipelineStatusSource
│   ├── grid_extractor.py   # GridExtractor
│   └── notification.py     # NotificationAdapter
├── services/
│   ├── run_station_forecast.py  # run_station_forecast(), run_all_station_forecasts(),
│   │                            #   MultiModelForecastResult, FALLBACK_PRIORITY_THRESHOLD
│   ├── forecast_combination.py  # combine_ensembles_pooled(), build_combined_forecasts()
│   └── skill/
│       ├── service.py           # compute_skill_for_station() (artifact_id: ArtifactId | None)
│       └── combined_skill.py    # compute_combined_skill(), compute_combined_skills_task
└── config/
    └── deployment.py       # DeploymentConfig
```

## Protected provisional discharge (dormant)

- `MeasurementFeedEvidenceId` and `RatingReferenceProofId` wrap UUIDs.
- Frozen keyword-only slotted `MeasurementFeedEvidence` binds tenant, station,
  observation ID and `MeasurementSnapshot` to the explicit sanitized endpoint/API
  station ID, evidence reference, verifying actor and aware verification time.
  `MeasurementSnapshot` copies all observation fields except mutable QC. Its
  canonical JSON string is immutable, unlike `Observation.qc_flags`.
- Frozen keyword-only slotted `RatingReferenceProof` pins tenant/station/curve ID
  and the full immutable `CurveSnapshot`, feed identity, metre units, confirmed
  `gauge_zero`/`masl` references and finite `offset_m`. Zero is not a default or
  proof of compatibility: it must be explicitly evidenced. Curve dates remain
  unchanged. Point order is canonicalized; point content is retained.
- `ProvisionalDischarge` carries the scope/parent/proof identities, copied snapshots,
  finite discharge and canonical conversion content/fingerprint. Content includes
  measured-value provenance, complete persisted QC flags (including internal detail)
  and rule generation, curve content, feed/reference evidence and converter version.
  Rule order is canonicalized. Capture/run time is not content identity.
- `RatingReferenceStore.fetch_feed_evidence(id)` and `.fetch_reference_proof(id)`
  return the corresponding protected value or `None`. `PgRatingReferenceStore`
  implements these reads on an injected connection. Migration 0073 adds the neutral
  reference reader and separate owner-only reference append described below.
- `ProvisionalDischargeStore.store_provisional_discharge(value, *, captured_at)`
  returns the content fingerprint. It locks and revalidates persisted sources,
  proofs and newest-curve chronology before insert-only idempotent persistence.
  `.fetch_provisional_discharge(fingerprint)` returns immutable historical content
  without substituting today's mutable source values. Neither method commits.
- `convert_provisional_discharge` is pure and unwired. It requires evidenced
  measurement identity, persisted passing QC with a nonempty rule generation and
  passing rule list, matching reference proof, newest same-gauge curve by
  `(valid_from, version)` and an already expired interval. It refuses ambiguity,
  future/nonexpired newest candidates, future measurements/evidence, unknown units
  or references, out-of-domain levels and nonfinite output. It reuses `RatingConverter`
  without changing ordinary endpoint clamping. The store repeats validation using
  locked database rows; a caller-provided QC verdict is not persistence authority.

Migration `0068` enforces scope FKs, fingerprint consistency, immutable evidence and
fail-closed provisional inserts. Runtime protected-content privileges remain denied.
No ordinary ObservationStore reader joins this storage. Applicable configured-rule
verification and evidence ingestion, full activation, forecast propagation, protected
read authorization and training/evaluation exclusion wiring remain future work.
This is storage/conversion preparation, not a delivered test forecast pathway.

The strict numerical boundary is `PgProvisionalDischargeStore`'s re-conversion.
The SQL guard checks snapshot/identity/QC/domain consistency but does not recompute Q;
a privileged owner could supply a different finite Q with consistent content/SHA.
No runtime INSERT grant exists. Any future writer/activation review must explicitly
resolve this boundary. Generic admin table reads exclude all four protected relations.

Persistence additionally rejects `captured_at` later than PostgreSQL's actual clock;
the pure converter retains its injected-time contract. Reference offsets are explicit
evidence, never inferred from equal/different reference labels. Gate metadata remains
fixed, with only an owner-session enabled→disabled stop permitted. Runtime writes,
re-enable, deletion and TRUNCATE remain denied. This is not an activation protocol.

Protected persistence requires the PostgreSQL transaction isolation setting to be
`read committed`. The typed append and every SQL attestation/provisional/permission
INSERT or owner-disable guard reject fixed-snapshot isolation. Historical immutable
reads remain available under other levels. Locks alone cannot establish fresh gate
or newest-curve visibility under REPEATABLE READ/SERIALIZABLE.

The expired-curve exception does not authorize backward application before the
selected curve's original `valid_from`. Equality, within-original-interval readings
and post-expiry readings may yield only provisional/test-purpose inputs once the
curve is expired at actual capture. No older-curve fallback, date shift or automatic
ordinary/valid upgrade is performed. Future writer lock privileges, contradictory
attestation authoring and safe validation-error projection remain unimplemented holds.

The protected append store deliberately reloads the locked measured observation
without a QC fetch filter, to validate its actual persisted evidence state. This
read is inventoried under the D5 consumer policy but does not feed a model. Strict
reconversion requires QC_PASSED, a QC generation and nonempty all-passing flags;
unchecked, failed, suspect, raw and missing rows cannot produce a protected append.
A stale caller's passing snapshot cannot override persisted QC. The SQL guard
independently enforces this boundary; ordinary forecast acceptance is unchanged.

### Bounded publication consumer isolation

Human review detail/publish/withdraw now refuse unknown or TEST-purpose forecast
stores with the fixed ordinary-read 503 before forecast lookup or publication work.
Authentication and identifier parsing still precede the guard; station-specific
scope is unavailable until a healthy STANDARD lookup. Missing, foreign and nonstandard
results from that lookup retain indistinguishable 404 responses. Review lists keep
the existing `Forecast review unavailable` purpose-refusal envelope, validate all
summaries before any detail lookup, then validate all nonmissing details before any
publication assessment or metadata. Unsafe pages fail wholly with ordinary-read 503;
missing review details retain the existing omission-with-original-total behavior.
Latest/history preserve scope, tenant and active-publication checks before purpose
refusal, which precedes publication locks/selections/events. Latest wrong-class detail
is 404 before metadata; mixed history is whole-response 503 before any metadata.
Withdrawn history requires no forecast detail. Existing nonwithdrawn missing-detail
behavior is unchanged, not a newly supported recovery path. Cursors and selected
superseded STANDARD history remain unchanged. The change feed has no forecast-store
dependency and receives no irrelevant purpose guard; existing publication SQL class
filters and reference guards remain its boundary.

Supported PostgreSQL history retains exact forecast references through
`fk_forecast_publication_decision_exact_forecast`, immutable STANDARD publication
reference guards, and the existing publication read lock. STANDARD by-ID reads
include superseded rows. Therefore the batch collection does not newly make a
referenced forecast disappear under supported wiring. Arbitrary injected stores
that omit a nonwithdrawn referenced detail are outside that invariant; this patch
does not define a new public error contract for them. Mixed missing/unsafe-detail
canaries still require whole-batch class refusal before metadata.

The publication slice alone does not close ordinary-input/evaluation canaries;
see the [bounded input evidence](../standards/security.md#ordinary-input-isolation-canaries). Mixed
backup/restore proof has [bounded local canaries](../standards/security.md#mixed-backup-restore-canaries);
T3 state/health/alert/actual-consumption work and activation remain held.
Named tooling projections follow the [operator contract](../standards/security.md#operator-forecast-tooling-isolation).
Full backups must continue to preserve both forecast classes and protected lineage.


The [bounded hindcast input canaries](../standards/security.md#hindcast-input-isolation-canaries)
exercise ordinary `ObservationStore` reads through the real FI boundary for station/group
hindcast services. No Protocol or model requirement changes are introduced. Same-worker
savepoint hindcast writes are an explicit test composition, not proof of the default
independent writer. The later paired skill evidence is scoped below; components,
onboarding/calibration and T1c/T3 consumption/activation remain held.

#### SkillDiagram JSONB undefined-value contract

The store encodes an undefined computed rate as JSON null only in a complete
recognized reliability or ROC shape with zero supporting cases. Domain reads
restore NaN at those positions, including legacy/native nulls. Null elsewhere
and missing keys retain their meaning. This is semantic normalization, not an
arbitrary IEEE754 roundtrip; external None at zero support can change its raw
fingerprint after readback. Computed generation identity is unchanged.

Recognition uses exact builtin dict/string keys, no extras, and exact builtin
list/tuple sequences of equal nonzero length. Reliability requires bins,
forecast_freq, sample_counts, observed_freq. ROC requires thresholds, hit_rate,
false_alarm_rate, n_events, n_non_events; both denominators are scalar. Grids
are finite numeric values; support is finite nonnegative integral numeric
(excluding bool, including 0.0). Rates are finite numbers, None or NaN, not bool.
Only observed_freq at sample_counts == 0, hit_rate at n_events == 0, and false_alarm_rate
at n_non_events == 0 normalize. There is no new range/QC validation for finite rows.

Unrecognized plain finite/null shapes pass unchanged. Unsupported NaN or any
infinite VALUE in a plain tree raises SkillDiagramEncodingError. Entire payloads
containing container subclasses, unsupported objects/keys or cycles instead
delegate unchanged to the native driver. Native key serialization remains
unchanged, including nonfinite float keys. Lazy normalization never mutates
inputs; unchanged branches may alias. The store retains its top-level dict copy.
JSONB can turn an opaque input into a plain recognized readback.

`SkillDiagramEncodingError(SapphireError)` is a pre-statement representation
error, distinct from `SkillGenerationIncompleteError(StoreError)` for persisted
generation-count mismatch. Codec errors are bounded 192-character structural
paths without arbitrary key/value/identifier content; no codec payload logging.
Native serialization/DB errors retain their existing behavior.

### Clean stored-hindcast skill acceptance contract

The earlier PR380 checkpoint passed six clean SINGLE/POOLED/BMA task cases with
real worker factory stores, a fixed clock and synthetic stored hindcasts. Its
16-issue fixture had 32 headers, 64 members and 64 ordinary quarter-hour rows.
It checked 98 SINGLE/POOLED or 104 BMA scores and 24 diagrams per call, including
ten numeric FLOAT NaN scores. Undefined diagram rates stayed NaN in the domain
and became JSON null only at the recognized persistence boundary. Expected
values did not call production scoring helpers. That checkpoint alone did not
establish mixed-data isolation; the later paired evidence follows.

### Paired stored-hindcast skill isolation contract

The P2a and P2b gates passed the bounded cases described in the
[canonical security scope](../standards/security.md#stored-hindcast-skill-isolation-canaries).
P2a used the full independent clean scalar and diagram oracles. P2b independently
checked CRPS, MAE and PBIAS in every stratum, complete diagram payloads and sample
metadata. All other perturbed scalar values received exact paired/readback checks,
not independent scientific-value certification. SINGLE CRPS and POOLED PBIAS and
BMA CRPS discriminated the named ordinary changes; POOLED CRPS and MAE stayed
invariant as expected.

BMA deterministic metrics used its median, not its mean. Perturbed BMA weight
selection depended on a constant injected clock: training CRPS timestamps tied,
and the first all-season/all-regime row supplied the selected weight. The
all-strata-first ordering was therefore part of this fixture's oracle, not proof
of general tied-score selection. Rounded member allocations were 83/17 for clean
training and 75/25 for the changed training half. Repeated within-model members
bounded salted-seed effects only for this fixture.

First-evaluation-fold score bounds and floor-averaged sample sizes were checked
as current behavior, not endorsed scientific metadata; diagram counts and bounds
covered the union. Phase zero, hourly calendar buckets and fallback mean targets
remained fixture limits. The same outer transaction and scenario savepoints kept
ledger created_at equal to the actual database transaction timestamp; task clock
fields stayed fixed. Same-source finite values were compared exactly, with
explicit numeric NaN handling and JSON null mapping only at supported undefined
rate positions. Cross-scenario comparisons omitted only minted output primary
UUIDs, never generation or ordinary-input identities.

Run the clean, paired-isolation and sensitivity classes together:

```sh
uv run --no-sync pytest tests/integration/services/test_skill_data_use_isolation.py -o addopts= -vv
```

The original isolation selection contains 24 cases. Its paired/sensitivity
evidence did not cover sequential replay; the subsequent bounded gate is below.
P3 negatives, durable atomicity, historical remediation and activation remain
unproved; no general scientific or whole-T1d certification follows.

### Sequential skill replay acceptance contract

The six `TestSkillReplayPublication` cases passed SINGLE/POOLED/BMA × OFF/ON
sequences: thirty completed task calls. Each retained one rollback-local history
through five calls at C..C+4 seconds: original V, identical V replay, new invocation
W, old V replay, then V with reviewed P_FIRST (05:15, 15→39). The last call reused
V but changed computed content; it was not an identical-content replay.

ON returned generation identities are G0/G0/G1/G0/G2; selected stored origins
are R0/R0/R2/R2/R4. Replays keep first-write UUIDs, clocks and publication times,
not the fresh objects returned by recomputation. The old G0 replay did not
re-promote over G1. OFF returned fresh computations at C+k with fresh row IDs,
but stored/public rows kept R0 IDs, C clocks and CLEAN values even when R4 returned
P_FIRST values. This describes
existing first-write-wins behavior, not a new policy or endorsement.

Every call submits N scores and 24 diagrams (N=98/98/104). ON new generations
insert N/24; identical replays insert zero yet reconcile total N/24. OFF inserts
only on its first call and does not invoke generation reconciliation. Candidate
totals, full-scope totals and ledger counts are distinct assertions. Reconciliation
applicability is a source contract, not an instrumented call-count measurement.

Passive paired connection observers compare before/after ID sets without touching
caller RETURNING results or relying on cursor.rowcount. Full raw records, public
records, submitted rows and ledger fields retain strict same-source comparison.
Submitted rows are observed through store-level SQL `compiled_parameters`, before
DBAPI/driver bind processing and JSONB/UUID adaptation; this is not wire-level
observation. Separate post-write SELECTs check persisted raw records.
R4 inherits the [paired sensitivity oracle limits](#paired-stored-hindcast-skill-isolation-contract):
independent CRPS/MAE/PBIAS and full diagrams, with other perturbed scalars covered
only by strict paired/readback comparison. BMA retains the fixed per-call clock,
all-strata-first tie selection and first-evaluation-fold score bounds described there.
The exact ordinary correction is owner-only; all skill writes/readers use the real
worker stores on that connection. Listener removal is unconditional and checked.
These boundaries observe statement order and same-connection visibility only, not
crash recovery, AUTOCOMMIT durability, arbitrary concurrency or all API consumers.

### Protected-only skill-input acceptance contract

`TestProtectedOnlySkillInput` passed six SINGLE/POOLED/BMA × OFF/ON pairs:
twelve task calls. Each positive used the unchanged full clean scalar/diagram
and strict readback oracles with protected lineage present. Its savepoint was
rolled back before the separately seeded negative; prior-publication retention
is not exercised by this pair.

The negative kept 32 stored hindcast headers, 64 members, 48 measured water levels
and all 48 protected conversions, but no ordinary discharge rows. Owner setup
checked the full 64-row/13-field ordinary manifest, disjoint measured-level IDs,
and zero `(observation_id, station_id)` references to those ordinary rows in
`observation_versions`, `measurement_feed_evidence` and `provisional_discharges`.
Only the fixture caller consumed `DELETE ... RETURNING observations.id`, proving
the exact frozen 64-ID set. Full protected content remained unchanged before
worker handoff; no trigger or FK was disabled.

All negative calls returned empty scores/diagrams and submitted no skill INSERTs.
Score, diagram and publication scope stayed empty, as did both public readers.
The positive's real INSERTs established observer nonvacuity. All twelve listener
pairs were detached and all scenarios rolled back. These are same-connection,
rollback-local checks, not durable recovery or retained-history evidence.

Stored hindcasts retain RAW QC. The enclosing hindcast carries the requested
model ID; its reconstructed ensemble has `model_id=None` under the existing
store contract. The new assertion was aligned to that contract before testing;
no runtime repair occurred. No model/FI call runs here, so this does not exercise
FI `ModelFailure` or certify model inputs. Existing aggregation, BMA/tie/fold
metadata, publish-last and OFF first-write-wins limits remain unchanged.

Absent ordinary Q is not QC-excluded Q, None-valued Q, a missing join, an
incomplete bucket, a missing CV half or an absent requested run. Those negative
cases and the trailing-bucket control remain held. SINGLE/POOLED have no new
universal minimum sample count. This slice does not complete P3 or whole T1d.

### First completed skill bucket acceptance

Six cases passed fourteen task calls: SINGLE/POOLED/BMA × OFF/ON each used an
unchanged full-C positive and a separately rolled-back BEFORE scenario; SINGLE
alone added an AT positive. With T=2026-01-10T00:00Z, E=T+2h, BEFORE=E-1microsecond
and AT=E, all64 ordinary Q rows and48 protected conversions remained unchanged.
Only elapsed bucket ends count. This does not test raw-observation density.

BEFORE returned no scores/diagrams, skill INSERTs or publications for all three
strategies; both public readers stayed empty. BMA still had16 common hindcast
steps: unusable elapsed training targets/folds, not its fewer-than-two-step guard,
explain this result. It does not establish BMA's first usable boundary. POOLED AT
was not run. Only SINGLE brackets E with this exact before/at comparison.

At E, SINGLE produced48 scores and12 full diagrams across all/winter × all/LOW,
each sample_size1. There were24 numericNaN scores and36 reliability/404 ROC raw
JSONB nulls, with public numericNaN rates. Full independent numerical/metadata
oracles and strict returned/raw/public readback passed. ON published one48/12
ledger; OFF had no ledger. Observer insertion counts, generation distinction from
the full-C control, post-input checks and all14 listener removals passed.

The tasks still fetch1970–2100 hindcasts and the full observation bounds through
T+32h regardless of the injected clock. Input created_at=C and later observation/
lineage timestamps remain unchanged. Output clocks are E but evaluation bounds
remain the full fetched hindcast issue range T..T+30h. This is a synthetic cutoff
contract test, not historical as-of availability or ingestion-causality proof.
One-sample CURRENT publication with future evaluation bounds is an **open owner
scientific-policy question**, not approved scientific or operational use.

The new evidence-only property encoding tags documented numericNaNs and lists
exact paths. It preserves None/finite fields and rejects unsupported nonfinite
positions. Its deterministic path order is repr-sorted, not numeric index order.
This transformation affects only record_property copies after the assertions;
source numericNaNs, supported rawJSONB nulls, strict comparators and fixture_json's
allow_nan=False behavior are unchanged. Identity is semanticNaN, not IEEE NaN
payload/sign-bit preservation. The earlier two failed SINGLE cases stopped at
property serialization; they are retained separately, not retroactively passed.

Owner protected-content proof remains pre-handoff; worker parameter inventories
and protected provisional-table SELECT denial remain distinct. Stored hindcasts
stayRAW; no model/FI call runs. Plan234 aggregation limitations, BMA/metadata and
publish-last/OFF behavior are unchanged. Remaining missing-half/run/trailing,
QC/None/join cases, fullP3/T1d/effort closure, durable history, deployment and
activation remain held. The trailing15/16 SINGLE case needs a separate oracle:
its HIGH-stratum peak row changes the expected score count98→100, not just N.

Earlier held-case lists are historical checkpoints. The later absent-requested-run
and trailing-bucket sections below supersede those two named holds only; they do
not close whole P3 or the other remaining work.

### BMA missing-half retention acceptance

The bounded missing-half gate passed four cases and eight task calls: missing
first/second ordinary CV half × OFF/ON. Each case first ran the full BMA positive
against independent oracles, captured its actual persisted/public rows, and rolled
back. A separate owner-seeded candidate fixture restored those exact prior rows
before worker handoff. This is fixture rehydration, not a live workflow, committed
history, crash recovery or AUTOCOMMIT proof.

The candidate retained 32 ordinary Q observations, with all 13 fields checked
before and after as worker. Owner-only deletion proved the exact other 32 IDs and
preserved all 48 protected conversions. Both real hindcast fetch paths verified
all 32 headers and 64 members using the new complete A/B run map before and after
the call. Empty output therefore was not an empty or wrong-run fetch artifact.

BMA returned no new scores/diagrams and issued no skill INSERT/publication.
Both public readers retained the actual prior 104 scores and 24 diagrams,
including every UUID, generation reference, scalar NaN, raw JSONB null, timestamp
and metadata field. ON retained its one prior ledger; OFF retained legacy rows
with NULL generation and no ledger. Unscoped table counts and strict NaN-aware
full-row identity passed at capture, rehydration and after the candidate.

Column names came from the live public-schema catalog on the same owned connection
as owner before handoff. Catalog names matched metadata and every raw mapping;
all columns were explicitly restored, including ledger created_at. This checks
column-name coverage, not full schema types/defaults/nullability. The shared outer
transaction makes ledger created_at a weak discriminator; exact IDs, content and
generation references carry the retention proof. All eight listener pairs were
removed and the owned container was independently verified absent.

Both CV folds are empty for different reasons: missing training targets yield no
weights; the opposite fold has training targets but no evaluation targets. The
5/6 and 1/6 weights are source-derived reasoning, not measured weight evidence.
All 16 common steps remain: neither the fewer-than-two guard nor a one-surviving-
fold completeness guard is certified. SINGLE/POOLED surviving-half positives are
separately held: they can produce 104 scores, and OFF can mix old first-write-wins
rows with new peak keys. No universal minimum N or all-strategy refusal follows.

Broad fetches, future preloaded rows and full hindcast evaluation bounds are not
historical as-of evidence. RAW hindcasts, no model/FI execution, Plan234 DRAFT
limits, and the open owner policy question about one-sample CURRENT publication
remain unchanged. Missing requested B/decoys, trailing 100-score SINGLE, added
QC/None/join cases, other P3, whole T1d/T1c/T3/Effort354, history and activation
remain held. The expanded module has 46 cases/118 calls; regression groups overlap
and are not additive coverage. Earlier first-bucket evidence failures remain
separate from the passing repair; this slice's import-order static stop is retained.

### Absent requested-run retention acceptance

Four POOLED/BMA × OFF/ON cases passed eight task calls. Each case first ran the
full positive against the existing independent scalar and complete-diagram
oracles. It captured actual raw/public/ledger rows, rolled back, then restored
all their columns as owner in a separate fixture on the same rollback connection.
Public readers retained 98 scores/24 diagrams for POOLED or 104/24 for BMA after
the candidate returned empty without skill INSERTs or publication. ON retained
the captured generation and one ledger; OFF retained NULL references and no ledger.
This is fixture rehydration, not committed history, crash/AUTOCOMMIT proof or a
live workflow. Same-transaction ledger created_at is weak evidence; exact IDs and
strict NaN-aware full-row identity establish retention. Numeric NaN remains distinct
from raw supported JSONB null. Live public-schema column names matched metadata
and every raw mapping at capture, rehydration and after the task. This checks names,
not full schema types, defaults or nullability.

All 64 ordinary Q observations kept their full 13-field manifests. The candidate
had 48 hindcast headers/96 members: original A discharge at its requested run,
original B discharge at the wrong run, and B water_level at the requested B run.
Each population had 16 headers/32 members. Thus the missing pair is B discharge
at its requested run, not an absent B model or an absent run UUID for every parameter.
Both decoys were complete and retrievable, not orphan headers. Typed member
ensembles had REANALYSIS forcing, MEMBERS representation, one horizon step and
two members. Reconstructed ensemble.model_id was None while the enclosing header
retained its model identity. These are synthetic store-selection fixtures, not
model execution, FI validation or scientific validation of water-level hindcasts.

Seven fixed fetch inventories passed before and after the candidate: per-model
requested A discharge, absent requested B discharge, by-station requested discharge,
wrong-run B discharge, requested-run B water_level, old-map by-station discharge,
and requested-map by-station water_level. Each nonempty result matched fixed IDs,
all header/ensemble metadata and every member/time/value. The actual task's
1970–2100 discharge query with both requested models selected exactly A's 16
headers; B's key was absent. The task returned empty for both combined strategies.
Its return before observation fetching, cohort construction and CV/scoring is a
source-derived control-flow conclusion, not separately instrumented timing evidence.
SINGLE was not newly tested: source selection requests A alone and does not imply
a blanket refusal when B is missing. Existing SINGLE clean/replay evidence remains.

Owner snapshots proved all 48 protected conversions and their lineage unchanged
across decoy insertion before worker handoff. Worker checks preserved ordinary and
measured-level manifests and verified provisional_discharges SELECT denial only;
no general protected-table ACL proof is inferred. Passive observers did not consume
RETURNING, mutate parameters/results, use rowcount as insertion proof or change
roles/connections. Positive INSERT IDs were nonvacuous; candidate INSERT events
were empty. Eight listener removals and eight scenario rollbacks passed, and the
owned container's exact-ID absence was independently verified.

Prior 46 cases/118 calls and helper/comparator contracts were unchanged. This
bounded requested-run slice does not close full P3/T1d/T1c/T3/Effort354. SINGLE/POOLED
104-score surviving-half/mixed-OFF, trailing 100-score SINGLE, additional QC/None/
join/common-step/one-surviving-fold evidence, other ordinary consumers and durable
history remain separate holds. Plan234 and one-sample/future-bound scientific-policy
limits, deployment readiness and activation authority remain unchanged.

### Trailing-bucket SINGLE acceptance

Historical checkpoint: its surviving-half/mixed-OFF hold is resolved only by the
named surviving-half checkpoint below. Other listed holds remain open.

Two OFF/ON cases passed four task calls in separate fresh rollback scenarios:
full SINGLE at C=T+40h produced98 scores/24diagrams; trailing L=T+31h45m produced
100/24. Both started with empty skill tables and identical fixed input/lineage.
No prior scores were transplanted. This is not sequential OFF98-old-plus2-new
persistence or ON clock-order replay evidence.

All64 ordinary observations retained all13 fields, alongside48 measured levels
and32 A/B hindcast headers/64members. The SINGLE fetch still included16 A headers.
At L the last bucket already contained its four observations17/19/21/23 (mean20),
but its endT+32h had not elapsed. The trailing result matched15 targets, with
ALL/LOW/HIGH/FLOOD sample sizes15/6/5/4. Completion uses bucket-end<=clock in source;
existing first-bucket AT evidence covers inclusivity. No new exact-last-end case
ran here. This tests elapsed time, not observation density, missing data or QC loss.

The full independent oracle checks all100 scalar rows and all24 complete diagram
payloads. In-repository constants/builders matched the frozen independently derived
oracle value for value. HIGH p90 fell from20 to19.2, adding two zero peak-timing
rows (all-season/winter);100 is not merely98 with different sample counts. Scalar
NaNs remained10. Raw supported reliability/ROC null counts were68/404, with numeric
NaN distinct from None. Existing mathematical tolerances and strict same-source
comparators were unchanged; safe evidence properties did not serialize raw NaNs.

Returned, raw and both public reader outputs matched complete metadata, IDs and
content. Fresh ON published one UUIDv5 generation at L with100/24 counts; OFF kept
NULL generation references and no ledger. Live same-connection catalog column
names matched every raw mapping, not schema types/default/nullability. Database
transaction time, not L, supplies ledger created_at; it is weak ordering evidence.
All score/diagram computed/created clocks were checked against L as applicable.
Evaluation bounds remained T..T+30h from all16 hindcast issues, not just15 targets.

Owner full protected-content/lineage proof occurred before worker handoff. Only
fixed input/lineage/fingerprint fields were compared across scenarios, without
assuming equality of generated IDs or default clocks. Worker checks preserved
input manifests and proved provisional_discharges SELECT denial specifically,
not a general protected-table ACL audit. Four passive listener removals, four
scenario rollbacks and independent owned-container exact-ID absence passed.

Raw observations were prefetched throughT+32h and inputcreated_at remainedC.
This is not historical-as-of proof or endorsement of CURRENT freshness/future
evaluation bounds; the scientific-policy question remains open. Mean aggregation
and Plan234 limitations are unchanged. Stored hindcasts stayRAW; no model/FI ran.
The trailing and earlier absent-requested-run slices do not close wholeP3/T1d:
SINGLE/POOLED104-score surviving-half/mixedOFF, added QC/None/join/common-step/
one-surviving-fold evidence, other ordinary consumers, durable history and the
remaining deployment/activation gates stay separate holds.

### Surviving-half SINGLE/POOLED acceptance

Eight cases passed sixteen task calls: SINGLE/POOLED × delete FIRST/SECOND ×
generations OFF/ON. Each case first checked full C=T+40h output against the
independent 98-score/24-diagram oracle, captured actual raw/public/ledger rows,
and rolled back. A separate owner-seeded rollback scenario removed exactly 32
ordinary discharge observations and restored every captured prior column before
worker handoff. Candidate C+1s
returned 104 scores and 24 diagrams: 128 rows, not a replacement promise.

FIRST deletes issue indices0..7 and retains8..15; SECOND does the reverse.
All32 retained observations matched their fixed IDs and all13 fields. Owner proof
before worker handoff established disjoint ordinary/protected IDs, no references
from the three checked lineage tables, and unchanged full protected-table content.
All48 measured levels and protected conversions remained. Complete new A/B run
inventories retained32 headers/64members; both real hindcast fetch paths matched
independent typed inventories before and after the candidate. SINGLE requested A;
POOLED requested both models. Stored hindcasts remained RAW. Worker checks proved
provisional_discharges SELECT denial specifically, not a general protected ACL audit.

Both halves have the same eight target values. Fixed observation IDs/timestamps,
not output values or a fingerprint, identify the retained half. ALL/LOW/HIGH/FLOOD
sample sizes are8/3/3/2. Within-stratum p90 values are22.6/13.6/19.6/23.8. Each
stratum now has an observed peak, with zero nearest-index timing error under the
existing positive-offset semantics. LOW/HIGH/FLOOD each add a peak row for all-season
and winter: six new natural keys beyond the full control's98. This characterizes
existing peak logic, not a scientific endorsement.

In-repository independent scalar constants and full rank/reliability/ROC builders
matched the frozen arithmetic oracle for every candidate, full control and mixed
OFF result. The candidate oracle checks all104 scores and all24 complete payloads,
including rank bins, ten reliability bins, all101 ROC thresholds and denominators.
Each candidate has10 scalar NaNs, reliability supported-null counts68 SINGLE or66
POOLED, and404 ROC nulls. Existing mathematical1e-12 tolerances apply only to the
independent numerical oracle; strict same-source identity keeps numeric NaN distinct
from None. No scorer under test supplied expected scientific values.

OFF is first-write retention, not full replacement or empty persistence. The task
attempts104 score/24 diagram inserts, but exact before/after ID sets prove only six
new peak-score inserts and zero diagram inserts. Raw and public state contains
98 old scores plus those six new peaks, all24 old diagrams, and no ledger. The
independent natural-key origin oracle checks every value, sample size and clock:
old keys retain actual prior UUIDs, full sample sizes and C timestamps; new peaks
use returned candidate UUIDs, samples3/3/2 and C+1s. The ALL peak remains old with
sample16. Candidate98 common-score UUIDs and all24 candidate-diagram UUIDs do not
persist. All prior raw columns remain unchanged; old diagrams keep full-population
counts16/6/6/4. Returned candidate rows still receive the complete half oracle.

ON inserts104/24 under a new UUIDv5 generation distinct from both the invocation
UUID and prior generation. Both generations have computation_version2; explicit
publication C+1s supersedes C without relying on UUID tie ordering. Raw state is
202 scores/48 diagrams/two ledger rows. Both public readers select exactly the new
104/24; all prior98/24 and their ledger remain unchanged in raw storage but are
hidden from those readers. Per-generation counts are98/24 and104/24. Combined raw
NaN/null counts double; current public counts do not. No stale marking is inferred.

Passive same-connection snapshots show OFF mixed scores immediately after score
insertion, with old diagrams throughout. ON public state remains exactly prior
after score and diagram insertion, changing only after the new ledger insertion.
Observers neither consume RETURNING nor use rowcount as insert proof, mutate
parameters/results, switch roles/connections, or escape the rollback transaction.
Compiled diagram parameters already contain supported Python None values at the
store's codec boundary. Their expected data uses the existing closed-domain
NaN-to-null mapping and independent payload shape; this is not driver-wire proof
or a general serializer. Every other submitted field remains an exact comparison.

Same-connection live catalog column names match every raw mapping and metadata
column set, including empty OFF ledger structure. These are not schema type,
default or nullability proofs. Ledger created_at uses the shared outer transaction
clock and is weak ordering evidence; explicit publication timestamps and full
row identities carry the visibility proof. Sixteen listener removals, sixteen
scenario rollbacks and independent owned-container exact-ID absence passed.

Evaluation bounds remain T..T+30h from all16 hindcast issues, even with eight
matched targets. Observations were prefetched through T+32h and input created_at
remains C. This is neither historical-as-of nor durable prior-history, crash,
AUTOCOMMIT or concurrency evidence. CURRENT freshness and evaluation-bound policy,
mean aggregation and Plan234 limitations remain open. No model or FI ran.
This completes only the named surviving-half/mixed-OFF companion. QC/None/join,
fewer-than-two-common-step and one-surviving-fold obligations still need explicit
existing-evidence dispositions; broader ordinary-consumer closure, wholeP3/T1d,
readiness and authorized live acceptance remain separate holds.


### Direct component-bootstrap ordinary-input acceptance

`TestComponentBootstrapIsolation` in
`tests/integration/services/test_forecast_data_use_isolation.py` defines three
cases/four direct `onboard_calculated_station` calls. Bounded local acceptance
passed: 3 tests, 4 calls (3 returned, 1 expected refusal), with per-call listener,
role and rollback checks and independently verified exact container absence.
The 3 `record_property`/xunit2 warnings are disclosed and accepted for this run;
XML properties and independent JSON evidence were retained, not schema compliance
claimed. This is not whole-T1d completion.

Offline isolated build/provenance and class collection passed. Ruff and both changed
Python paths are type-clean; core types also have zero errors. The source ratchet
passed with 348 diagnostics against a 400 baseline, not a clean source type check.
Partition collection passed (1689 selected nodes, 120 non-live files); these counts
are nonadditive and discovery omissions, including CMAL, are not model coverage.
The related six-module local unit run remains FAILED: 116 passed and 8 Prefect
initialization failures under the strict no-server rule. Those eight unchanged
flow tests did not reach their body assertions and must pass in the normal full
CI `unit (adapters-flows)` shard at final code before merge. Full-suite CI remains mandatory;
no local harness expansion, coverage waiver or CI-equivalence claim follows.

The real factory observation, station and formula stores share one owner-created
READ COMMITTED rollback transaction per call. Owner setup seeds operational gauged
A/B, weights 1/2 and 1/4, six ordinary Q rows and fixed expired curves/reference
proofs. The mixed case adds six protected level/feed/provisional records, each
Q=10000. Worker SET LOCAL ROLE has relation-specific protected SELECT denial;
it is not a separate worker-login/authentication proof.

Independent frozen literals require ordinary outputs 4/PASSED, 6/SUSPECT and
None/MISSING, with formula start T and exact upstream flag order/provenance. The
MISSING row has public/domain flags `[]`, but submitted/raw flags `None`; unrelated
nulls and nonempty flags are compared exactly, without generic normalization.
A separate ordinary-input control retains A4→12 and adds A/B at T−30m plus missing
B at T+2h: outputs 2/8/6/8 and formula start T−30m. This is sensitivity evidence,
not independently a leak detector. Protected-only history must raise
`ConfigurationError` containing `no component observations found`, before any
application write attempt.

Each call checks complete input/protected inventories, submitted row multisets,
raw/public station/formula/observation records, and unchanged state, alerts,
forecasts, skills, baselines/regimes, artifacts and assignments. Only generated
station/formula/observation UUID4s receive a natural-key bijection. Geometry and
unordered station parameter sets have explicit field-specific checks. Passive
compiled-parameter capture does not consume results or prove driver-wire bytes;
SQL batching/counts are diagnostic, not a statement-shape contract.

The existing owned session engine lifecycle is reused unchanged. Per-call listener,
role and rollback cleanup is distinct from session container cleanup. This direct
bootstrap slice excludes recurring ingest, full onboarding/calibration, model/FI
execution, durable/AUTOCOMMIT/crash/concurrency proof, live station configuration,
source/tenant linkage, T1d/P3/Effort354 closure and activation authority.

### Bounded Nepal qualification input isolation

`TestNepalReadinessInputIsolation` in
`tests/integration/services/test_nepal_readiness_input_isolation.py` defines three
non-slow cases and four calls to public `qualify_discharge_targets`. Its helper,
`nepal_readiness_isolation_fixture.py`, embeds independently reviewed literal
inputs and expected results. Implementation alone is not runtime acceptance.

The October 6 focused run passed all three tests in **11.06s**, with no failures,
errors, skips or observed warnings: four public starts/returns, 23 real assembler
returns/frame bundles and 24 station UPDATE attempts. This evidence belongs to
uncommitted runtime candidate
`7db0fffa0abc0c6255dd3babdd7667eec335567920f45f3e7e81bf78b6721687`
at base `58f56d56eddfde4f79afdb95de466ff4f8dc6e20`, not a future committed build.
The node-keyed native setup trace and observer receipts establish equal child
environment before/after the first fresh successful **setup envelope**; the two
later acquisitions were cached and make no migration claim. They do not measure
exact migration instructions or intermediate states. The owned record reached
`cleanup-verified`, and independent exact-ID inspection confirmed absence of
`bc05c364d7d0f2194eec5ee22d2e0867dbf677c7e7489b85e212645fc5c05fa8`.
Source and existing build outputs were unchanged by execution. The earlier wheel
remains old-candidate, unchanged-package provenance only. Failed native and
postprocessing receipts remain preserved beside the corrected evidence; nothing
was rerun to replace them. Final review, remaining gates, committed-HEAD isolated
build/slow evidence and normal CI are still separate prerequisites. This result
is not live Nepal, production-role, protected-access or durability acceptance.

The fixture uses six synthetic CHWRR gauges, synthetic basin attributes and real
stores, ordinary delivery/QC readers, reanalysis reader and training assembler.
It does not import a basin package. Each call uses a fresh local SAP3 requirements
carrier: daily step, lookback two, horizon one, discharge target, past precipitation
and temperature, and minimum two complete samples. The shared fake declaration
stays unchanged. No model training, prediction, artifact method or FI validation
is exercised. Required FI compliance remains unchanged for real models/adapters.

The window is January 10–20, 2026, exclusive at the end. Each gauge has ten
UTC-midnight ordinary discharge values 20–29 and ten rows of forcing (both
parameters 10). The protected canary adds ten measured-level parents and expired
curve-derived protected values 10000 at gauge 447, with frozen provenance bytes
and fingerprints. Clean and mixed calls each expect six READY reports and eight
complete samples per gauge. Deleting only eight identified ordinary discharge
rows leaves gauge 447 HELD with two usable observations and zero samples. Deleting
all ten leaves it HELD with no current delivery history and no assembler call;
the other five remain READY. Protected parents and provenance remain intact.
Each call is checked against literal reports, complete frame schemas/values and
targets before clean/mixed equality. There are 23 real assembler returns in total.

Each owner-run disposable TEST transaction starts with a fresh seed, uses
READ COMMITTED and CHWRR-only application authority, then rolls back. Passive
compiled **pre-bind** observation permits exactly six station UPDATE attempts per
call (24 total), including HELD stations. Only targets and `updated_at` may change;
all 57 other metadata tables remain exact row-content multisets. Each snapshot
keeps full row JSON plus lossless EWKB hex for every geometry column, associated
with that same row; rounded GeoJSON alone is not a geometry equality oracle.
A fresh connection must recover the preseed 58-table snapshot. Generated setup
IDs/times are captured and preserved, not replaced by the injected qualification
clock. This is content comparison, not physical database-page byte identity;
SQL NULL versus JSON null is not distinguished where the representation collapses
them. Attempt counts are not affected-row or driver-wire evidence; raw and typed
after-images are checked.

Evidence conversion, listener/binding checks, rollback, fresh-connection checks
and case-local environment checks must not skip later cleanup after an earlier
failure. Primary errors retain secondary cleanup/evidence errors. Unsupported
values such as bytes remain errors, not normalized passing evidence. An explicitly
empty `NEPAL_READINESS_EVIDENCE_DIR` is rejected; an absent variable uses only the
per-test temporary directory, never a current-directory fallback. Tests check
successful local call counts (two, one, one) without a class-wide teardown count
or session-wide policing of other tests' environment. Full-class runtime receipts
must still establish all four calls and the aggregate return/write counts.

A function-scoped `qualification_engine` fixture observes the setup envelope
through one public `request.getfixturevalue("skill_persistence_engine")` call,
without a static engine dependency or changing the owned fixture. Acquisition
now follows function autouse fixtures; it does not reproduce the original setup
ordering. Whole child-process environment snapshots bracket acquisition in memory,
not teardown. The observer compares all names/values and separately checks
`DATABASE_URL` presence/equality. It writes only name differences and boolean
observations, node identity and error class names, never environment values or
hashes of values. Unexpected differences fail without normalization. Setup
exceptions, including skip/interrupt, propagate; independent observation/receipt
failures attach class-only notes, and evidence errors after success fail the test.

Each node gets an exclusive, fully serialized `engine-setup.json` below
`tmp_path_factory.mktemp("engine-setup-observation")`; retain this external
basetemp evidence separately from the four unchanged call receipts. The observer
does not use or set `SAPPHIRE_DATA_DIR`; each test still sets it first in its body.
Read-only owned-record existence observations are corroboration, not proof of
fresh setup; an unset/empty configured owned path remains unknown, not cwd.
Fresh attribution requires a separately released native `--setup-show` trace
and successful acquisition in the focused fresh process. A SETUP line is emitted
after an attempt, including failed attempts; it is not a before-start event.
Cached observations remain valid in broad CI but cannot establish migration.
Failure or ambiguous attribution cannot establish it either. Only the joined
fresh-success evidence supports setup-envelope restoration with the pinned
migration control flow, not an exact migration-boundary or intermediate-state
measurement. The focused evidence above meets this bounded envelope requirement;
it does not extend it to other sessions or migration failure paths.

Only station `measured_parameters` and `forecast_targets` have field-specific
unordered membership checks. Compiled and raw decoded values are None/list;
typed values are None/frozenset. HELD requires None, not raw `[]`; READY requires
exactly discharge. The real typed reader intentionally collapses raw None/empty
to None. Decoded None does not distinguish SQL NULL from JSON null. No generic
JSON normalization or lossless empty-set storage claim follows.

This is bounded **numeric and qualification-target noninterference**, not complete
L22 access isolation. In particular:

- Owner test composition proves neither protected SELECT denial nor the absence
  of a protected SELECT with no checked effect. It does not authorize routine
  owner jobs. Actual production principal/login, all transitive reads/locks and
  six UPDATE grants, plus CLI commit/rollback and durable reconnect, remain
  essential Plan 519 T0/O15 prerequisites. SET LOCAL ROLE is not authentication;
  rollback is not durable/AUTOCOMMIT or concurrent-safety evidence.
- UTC-midnight fixtures use the aligned fast path. They do not establish modern
  Kathmandu local-midnight (18:15Z), daily bucket phase, interval labels or Nepal
  training-window/sample acceptance. Those source-specific scientific duties
  remain open. Eight synthetic windows are arithmetic, not scientific suitability.
- All retained ordinary rows pass QC version 1.2. Deletion controls do not test
  failed, suspect or unchecked QC policy. All tenants are authorized positives;
  unchanged audit storage is not exercised denial/audit-event coverage.
- Only gauge 447 has protected inputs, at the same dates and after one expired
  curve. There is no newest-only, alternate-source, additional-curve,
  cross-station or cross-tenant canary matrix. Identical numeric series across
  stations cannot expose an ID-preserving station mix-up; strict IDs are still
  checked in assembler calls and reports.
- Recurring component ingest (L21), full onboarding/calibration (L13), routed
  delivery CLI (L24), T1c/T3 safety, authorized T2 inputs, T4 hosting/HTTPS/access/
  Cloudflare/map/backup duties and T5 two cycles/browser/last-good remain essential.
  R2 remains deferred; 120 authenticated GET/min remains unresolved. This slice
  does not establish whole Nepal delivery or release compatibility/activation.

The unchanged owned-container fixture supplies lifecycle evidence separately.
Normal CI selection must collect these three cases once in integration(rest),
without slow/deployment marks or skip/xfail. Native execution and independently
verified cleanup, full-suite evidence, and deployment authority remain separate.


`FrozenDailyAssignment.artifact_id` is `ArtifactId | None`: absence represents an
unrunnable configuration, never a forecast artifact. Claim coordination records
`DailyFailureReason.CONFIGURATION_UNAVAILABLE` and returns no executable claim.
An attempt without an artifact cannot finalize output evidence; the missing identity
is still immutable and cannot be replaced during a retry.


### Evaluation latest-as-of forecast read

`ForecastStore.fetch_latest_forecast_at(station_id, model_id, as_of)` returns at
most one non-superseded, uncombined row within the store's fixed scientific purpose,
with `issued_at <= as_of`. It orders by issue time, version and ID descending. It
asserts neither QC usability nor scheduled provenance. PostgreSQL first selects
only the bounded ID, then uses protected exact hydration. Existing
`fetch_latest_forecast` behavior is unchanged. Evaluation uses this capability only
for ordinary model diagnostics; scheduled CMAL remains ledger-authoritative.


## Internal daily one-shot identity

`types.daily_forecast_one_shot` keeps manual/replay identity separate from scheduled
`DailyClaimKey` / `DailyClaim`:

- `OneShotDailyKey(tenant_id, deployment, group_id, model_id, context, data_use)`
  requires `OneShotDailyForecast` and STANDARD data. Its explicit date sets midnight UTC.
- `OneShotDailyExecution(id, owner_id, key, frozen, started_at)` has no scheduled
  ordinal, tick or retry parent. A new separately authorized invocation needs a new UUID.
- `OneShotDailySnapshot(execution, state, finished_at, outcomes, failure_reason)`
  has no scheduled authority or recovery marker.
- `DailyExecution = DailyClaim | OneShotDailyExecution` is the narrow completion,
  persistence and committed-output verification identity. It does not weaken output
  contracts or assert output isolation.
- `PgDailyForecastStore.start_one_shot(key, frozen, *, execution_id, owner_id,
  started_at)` returns only after admission commit, rejecting repeated UUIDs.
  `read_one_shot(key, *, execution_id)` returns an exact scoped snapshot or `None`.
  `fail` and `finalize` accept the union and verify stored immutable identity.
  Scheduled reads and `abandon` remain scheduled-only.

These are internal capabilities, not public run authorization. The owned disposable
runtime gate is documented in [daily evaluation forecasts](../daily-evaluation-forecasts.md).

### Owner-assumed-zero reference evidence (0073)

`RatingReferenceEvidence` is the union of unchanged `RatingReferenceProof` and
`OwnerAssumedZeroReference`. Verified canonical payloads remain untagged and
byte-identical. Assumed payloads have explicit `basis=owner_assumed_same_zero`,
strict aware owner/mapping times, separately attributed metre-unit evidence and
no numeric transform or verification fields. The basis defines zero.

`RatingReferenceStore.fetch_reference_evidence(id)` returns either typed variant.
The legacy proof parser/accessor refuses assumptions. The SQL basis column has
no default; new INSERTs must state it. The reference-only owner writer is
transaction-injected, append-only and idempotent for identical stable IDs.
Different content under an existing ID is refused. No ordinary grants are added.

`convert_reference_discharge` accepts the union; the original converter delegates
for verified callers without changing their bytes. Assumed conversion uses
`expired-rating-owner-assumed-zero-v1` and copies the full attributed snapshot.
All existing QC, expired-newest-curve, range, source and permission guards remain.
In-date assumed conversion is not authorized. Immutable provisional fingerprints
retain assumption lineage transitively; both bases remain test-only. Feed and
permission writers, actual consumed-lookback assembly and reason codes remain
separate M4 work. Test forecast writes remain disabled.

The migration backfills legacy rows without rewriting content, then removes the
column default. Downgrade refuses if assumed reference/provisional data exists.
See [protected reference admission](../operations/protected-reference-admission.md).

### Lossless assumed curve snapshots

`OwnerAssumedZeroReference.curve` accepts the existing canonical `CurveSnapshot`
or an assumed-only `AssumedCurveSnapshot` containing a validated noncanonical JSON
string. Both value types contain only `content`; the latter refuses already
canonical strings, so parsing and exact retries select one type per string.
Verified proofs refuse the assumed-only value type at runtime. The shared
converter compares validated assumed content while retaining its exact inner
string in provisional lineage. Migration 0073 checks raw duplicate keys, complete
provenance, scalar types, finite numeric categories against persisted JSONB
reconstruction, strict stage ordering and UTC timestamp spelling before admission.
Point metadata is preserved by a paired raw-JSON/source-JSONB walk, including exact
key sets and array order at every depth. The assumed-only bounds are 128 nested
metadata containers (point object depth zero) and 4300 integer digits excluding
sign; large metadata integers are not converted to floats.
SQL admission is conservatively narrower than Python readability; no numeric
coercion, verified-byte rewrite or extra writer/converter is introduced.


### BAFU atomic station capture writer (D1 build; not wired)

`PgBafuUnitWriter.write(BafuStationCaptureBatch) -> BafuWriteResult` uses a dedicated
injected READ COMMITTED/non-AUTOCOMMIT transaction factory. A mandatory frozen
`BafuJournalQuota` bounds evidence. It admits the retry identity separately, then
rechecks binding and admission order under the batch and deterministic key locks.
Database admission/effect boundaries also require READ COMMITTED for direct SQL.
Admissions join the station lock and binding checks; every new event/receipt
rechecks final eligibility at commit, including evidence-only/receipt-only work.
Python sets transaction-local `extra_float_digits=3` before reading observations.
This preserves float8 values when building documents; the separate database proof
reads native row float bits and normalizes signed zero without JSON round-tripping.
Lock/timeout failures require reconciliation, not an assumed rollback or automatic
retry. Direct SQL is not guaranteed deadlock-free (see database-schema lock order).
Canonical values, immutable events, quarantine holds and final receipt commit
atomically, including all otherwise usable station parameters. Capacity or injected
faults roll back the complete effects transaction. No live rules, activation grants,
historical repair authority or operational wiring are supplied by this writer.

`BafuWriteStatus` distinguishes:
- `COMMITTED`: this call obtained acknowledgement for a new atomic receipt.
- `REPLAYED`: the original committed receipt was read without applying it again.
- `CURRENT`: scientific state already matches current evidence; no new receipt or
  raw-payload archival claim. Existing event IDs identify the durable evidence.
- `SUPERSEDED`: no receipt for this input; an immutable rejection or a proven
  admission fence prevents application. For absent identity, this requires an
  admitted equal/newer received time, not merely absence of an identity or receipt.
- `NOT_COMMITTED`: a reliable locked reconciliation found no effects receipt at
  that snapshot, with unknown applicability. This does not prove rollback or rule
  out an in-flight future write after the read releases its locks. It is not a
  capture-success claim and does not authorize automatic retry.
- `UNKNOWN`: reconciliation could not establish a reliable result. Stop; never
  infer rollback or reapply automatically.

A receipt's historical outcome counts/digest remain unchanged on retry.
`BafuApplicability` separately reports `CURRENT`, `SUPERSEDED` or `UNKNOWN` for
current latest-event/value/provenance applicability. An old A receipt remains
superseded after a later A→B→A event. Receipt existence is not trusted-read eligibility:
additive holds remain until explicitly released by an authorized maintenance path.

`reconcile(batch)` always uses a fresh transaction under the same locks. A failed
commit acknowledgement triggers that read, never a blind write retry. Same UUID
with a different digest raises `BafuBatchIntegrityError`. Existing delivery-owned
rows retain `DeliveryCollisionError` protection. Raw canonical replay and other
adapters keep their existing contracts; this writer accepts only captured BAFU
station batches. Six immutable `BafuOutcomeCounts` fields partition unique captures:
inserted, restated, evidence_only, unchanged, quarantined and rejected. Other usable
parameters share the transaction but are not counted as discharge captures.

Every capture with a non-null measurement time, including quarantine, must match
shared parsing of all retained measurement literals. Missing, invalid, conflicting
or different retained times cannot invent a persistence/hold key. Null-time
malformed captures remain representable. Rejected older/equal batch IDs also bind
the original digest; they never advance the effective admitted-work fence.


#### D1 evidence boundaries and fail-closed limits

Observation-state JSONB boundaries reject naive timestamps and serialize aware
instants in UTC, independent of PostgreSQL session `TimeZone`. Snapshot values
use the float observation domain with unsigned zero. Evidence hashes use sorted,
compact ASCII JSON with lossless decimal-number canonicalization: JSON numeric
spellings are parsed as exact decimals, expanded to fixed point, stripped of
fractional trailing zeros, and signed zero becomes `0`. No decimal context
rounding or integer-to-float conversion is used for hashing. Event IDs and counts
remain exact integers. Numbers and quoted strings stay distinct; literal source
strings remain unchanged. This encoding applies to the unreleased D1 journal;
there are no deployed receipts to migrate. Source-unit conversion still uses the
original `/1000` policy, not this serialization rule.

Before certifying an event or receipt, the writer checks persisted observations
against the intended raw value, natural key, source, rating-curve provenance and
delivery ownership. The generic observation store already checks delivery
ownership; these postconditions additionally detect skipped or altered writes.
Foreign ownership raises `DeliveryCollisionError`; other mismatches raise
`BafuBatchIntegrityError`. Either rolls back the entire effects batch. Unchanged
rows keep their QC state. Malformed stored receipt/capture documents and missing
referenced events raise `BafuBatchIntegrityError`, including during reconciliation.
Actual connection/read/commit unavailability remains `UNKNOWN` when reconciliation
cannot establish the result. Unchanged captures may reference events from earlier
batches; batch-ID equality is not required for each receipt reference.

The latest quarantine intentionally interrupts current proof. The writer does not
search older matching events to authorize a changed value. Equal-value canonical
evidence may establish proof again; later canonical restatements can then proceed.
Neither operation releases any hold. Every unreleased hold still excludes the
observation from trusted reads, even after fresh canonical evidence. Hold release
and historical repair remain separately authorized work.

Null-time `MISSING_TIME`, `INVALID_TIME` and `CONFLICTING_TIMES` reasons must match
the shared retained-time parser. `SUBJECT_MALFORMED` may intentionally retain
parseable literals without assigning a measurement time.

Admission ordering remains station-sized latest-snapshot ordering, including
later admitted work whose effects subsequently fail. A far-future injected
receive clock can fence valid later polls. Clock correctness and operational
acceptance are activation gates; this build adds no runtime clock-skew policy.

Evidence quotas use `pg_column_size` as logical, approximate sizing. The
receipt-inclusive postcheck is not a physical disk reservation. Admissions,
indexes, WAL and actual disk budgets still need activation acceptance.


### D1 reader/QC build (not activation)

Observation readers default to construction-time `ObservationReadPurpose.TRUSTED`.
`QC_CONTEXT` is a separate store instance; `SOURCE_AUDIT` raises until the restricted
D2 capability exists. No QC-status filter changes reader purpose. Numeric reads,
batch and delivery reads, by-ID reads and trusted latest timestamps evaluate the
current SQL disposition in the same statement as values. The API station JSON,
hindcast comparison, generic table browser and provisional direct read use the same
predicate. Forecast, calculated onboarding, coverage, export and import callers use
the default store. Ingest cursors use the separate timestamp-only capture method.
The BAFU archive collector/replay contract is unchanged.

Migration 0077 supplies an owner-rights security-barrier projection containing IDs,
station/parameter/source/time keys, disposition booleans and hashes only. It selects the latest natural-key unit event
before checking the current numeric/provenance fingerprint and approved policy.
It never falls back to older matching events. Evidence absence alone does not
exclude unprotected, unheld legacy rows. No raw event SELECT is granted to API.

`PgObservationStore.fetch_observations` keeps the trusted disposition predicate in
an observation-correlated scalar subquery, like `fetch_latest_observations` and
`fetch_delivery_observations` (the DHM delivery import and qualification read
back about 10^5 delivery rows; flattened, that read did not finish in 10 minutes
on a deployment with 1.4 million observations). This
prevents flattening the trust check into an all-history projection scan before
applying the station/parameter/time bounds. The half-open window, optional source
and QC filters, and chronological ordering are unchanged; QC-context reads still
use their separate bounded-cohort path.

QC reads use `QcContextWindow` (station, parameter, optional source, and half-open
time window) and a shared immutable dependency digest. Migration 0078 materializes
the bounded cohort and its excluded/absent/partial-release boundary markers once.
The digest covers row presence, numeric/provenance state, latest unit fingerprint,
and effective eligibility; no global historical event ledger is hashed. Source-filtered
reads exclude other sources from both segmentation and dependencies. Unfiltered
reads preserve mixed-source groups. Changes outside the window do not stale a token.

`update_qc_batch_if_current` validates that shared digest once under READ COMMITTED,
then applies all target verdicts or none. The single-target method delegates to it.
Ingest/rechecks and onboarding select targets from the same snapshot that supplied
their passed neighbours. Stale batches add their target count to `stale_evaluation`,
not judged counts; another evaluation needs a fresh read. Errors abort the transaction,
not a blind write retry. The old SQL CAS entry point cannot authorize unbounded tokens.
QC-context delivery reads require an explicit bounded window instead of fabricating
context. By-ID context reads cover only that timestamp/source and cannot be combined
with separately read neighbours. Ordinary fetch signatures and TRUSTED default remain.

Temporal rules and cadence inference do not bridge excluded unit-uncertain interior
rows; range/baseline judgement remains independent of temporal judgement. Explicit
`UNIT_GOVERNED` checker inputs require bounded metadata, never implicit segment zero.
All neighbours in a bounded group must share its snapshot. Hand-built ordinary
DHM/manual inputs retain their prior contract. QC cannot release holds; historical
hidden RAW/UNCHECKED rows await D2. Snapshot tokens, context requirements and segments
remain transient and are excluded from rating-reference measurement digests.

Scope approval remains a paused-cutover operation. The observation guard rejects
BAFU measured-discharge candidates under non-READ-COMMITTED isolation before scope
lookup. This is defense in depth, not support for concurrent activation. DHM and
other parameters retain their existing guard paths.

QC snapshot tokens and context segment markers are transient reader metadata.
They do not enter rating-reference measurement snapshots or their existing digests.


### BAFU unit ingest result boundary (D1 build)

`BafuWriteResult` retains commit status and current applicability independently.
`canonical_observations` contains only current, proven outputs admitted to ingest
QC; quarantine and superseded/unknown results expose no such outputs.
`observations_written` counts acknowledged new canonical mutations, including
non-discharge parameters in the same station transaction. CURRENT and REPLAYED
report zero new writes. The flow preserves these typed results in
`IngestResult.bafu_unit_results`; it never retries UNKNOWN or splits a failed
captured station into generic raw writes. Configuration and activation gates are
listed in the LINDAS observation-ingest touchpoint map.

### Explicit operational weather scope

`types/nepal_onboarding.py` adds frozen keyword-only values:

- `WeatherStationPolygon(station_id: StationId, polygon_name: str)` rejects
  empty or outer-whitespace polygon names.
- `OperationalWeatherScope(group_id: StationGroupId,
  gateway_hru_name: GatewayHruName,
  station_polygons: tuple[WeatherStationPolygon, ...])` rejects empty HRU/scope,
  outer-whitespace HRU names, duplicate station IDs and duplicate polygon names.
  Registered HRU and station values are runtime inputs, not source constants.

`ingest_recap_era5_reanalysis_flow` accepts keyword-only
`scope: OperationalWeatherScope | None = None`. An explicit scope admits the
exact existing CHWRR group with ONBOARDING or OPERATIONAL stations and validated
active reanalysis/polygon bindings. `None` retains the legacy six-site path.
No store or adapter Protocol signatures change.

### Native weather admission

`OperationalWeatherAdmission` is a frozen value containing `scope: OperationalWeatherScope`
and `original_gateway_hru_name: GatewayHruName`. The config boundary parses named
weather-history scopes into this value. `admit_weather_bindings` validates the whole
exact CHWRR roster before native-store writes in the caller transaction. The production
Prefect entrypoint accepts only `start: str`, `end: str`, `weather_scope: str`; injected
flow signatures and weather adapter Protocols remain unchanged.


### Swiss overview read types (Phase B)

`types.swiss_overview` defines immutable `SwissRosterEntry`, `MedianPeak`, and
`HeadlineAbsence`. The Swiss overview service also derives an immutable compact
forecast series from the selected candidate: median with stored or empirical type-7
p25/p75, at most ten retained interval starts. `CurrentHeadline` carries a selected evaluation candidate or
explicit absence; publication redaction remains an HTTP boundary operation.
`CurrentMemberSelection` is shared by the station panel and batched overview.
`DailyAuthorityIntegrityError` distinguishes invalid persisted/scope authority
from unrelated service failures.

`ObservationStore.fetch_latest_observations` adds optional `qc_status` and
`window_start_bound: ObservationWindowStart = INCLUSIVE`. Existing callers retain
inclusive bounds and no QC filter. Overview requests `QC_PASSED` and `EXCLUSIVE`
for its three hourly queries. Trust/hold/delivery predicates still precede LIMIT.

`ForecastStore.fetch_forecasts_by_ids` and
`RejectedForecastStore.fetch_rejected_forecasts_by_ids` return exact-ID maps using
the same purpose-bound projection, ensemble conversion, and lineage guards as
scalar reads. No query strips validation fields to produce compact headlines.

Swiss overview review corrections: current candidate maps are keyed by the frozen
`DailyClaim` and `DailyOutputReference`, preserving group/attempt/contract authority.
Exact STANDARD batch record construction raises `StoredForecastDecodeError`
(`ValueError`) for malformed persisted values; protected and database errors remain
fatal. Overview alone validates bounded same-stem raw BAFU unit/axis, issue and
trace evidence. Snapshot parsing and latest-observation defaults are unchanged.


## Bounded observation-history snapshot

`types/observation_history.py` defines frozen `HistoryGrid`, `HistoryRead`, `HistoryReading`, `BlockSummary` and `StationHistory`; `HistoryWindow` selects 72/168 hours and `BlockClipping` names temporal clipping. UTC microseconds determine exact interval ownership. `ObservationStore.fetch_observation_history(request: HistoryRead) -> tuple[HistoryReading, ...]` is a narrow TRUSTED-only, inclusive `[start,as_of]` capability. Existing half-open/general reader signatures are unchanged. Scope, measured discharge, QC-passed, protected-delivery exclusion, current canonical-unit/hold state and finite values are applied before the cap+1 sentinel and per-station cap. Overflow raises `HistoryRowLimitError` for the whole batch; SQLSTATE 57014 raises `HistoryReadTimeoutError`. PostgreSQL uses one observation statement plus request-local SET LOCAL. The fake uses the same eligibility and whole-batch bounds.

`services/observation_history.py` deduplicates identical current timestamp keys, refuses conflicting values, and summarizes finite eligible cohorts with `statistics.mean` (exact rational mean rounded once to binary64). Min/max/native preserve input precision; no tolerance or clamp is used. Coverage remains unknown at the HTTP boundary. See [API contract 2.7](api-v1-review.md#swiss-observation-history-map-contract-27-disabled-build) for wire fields and provisional safeguards.

## Declared fixed time grids

`types.time_grid.TimeGrid` is a frozen value with explicit timedelta `step` and
`phase`. Step must be positive and divide 24 hours exactly; phase must be whole
minutes in `[0, step)`, measured from UTC midnight. `alignable` requires equal
step and phase. `fine.nests_into(coarse)` requires a divisible step and a phase
difference divisible by the fine step. `require_common_time_grid` rejects empty
or incompatible groups.

`ModelTimeGrid(grid: TimeGrid, label: PeriodLabel)` adds an explicit START or END
label. `ModelDataRequirements.time_grid` projects a fully known FI anchor from
the single future-forced branch; a partial anchor refuses, and a fully unknown
anchor retains `None`. Its step must equal the sole supported time step.
Existing multi-branch delivery refusal remains in force, so other branch anchors
cannot silently enter prediction. Station/group input and training containers
carry the delivered declaration without moving timestamps. FI validates the
actual series against it. The adapter refuses unknown/mismatched artifact grids
at deserialization, prediction and warm-start retraining for declared models.
Newly trained artifacts are checked on their next load/prediction, not at the
return from `train`. This boundary slice does not qualify operational assembly,
historical training/scoring or output-period persistence.

`floor` returns the last grid boundary at/before an aware instant.
`lookback_bounds` returns complete past physical periods, excluding the bucket in
progress; `future_bounds` starts at the anchor only when it is a boundary, otherwise
at the next boundary. Both return half-open UTC bounds, accept nonnegative integer
counts and return empty intervals for zero. They do not decide timestamp labels,
source support, observation tolerance or parameter aggregation.

The initial M1 delivery does not change assembly or scoring. Current deployments
explicitly declare midnight UTC; nonzero live configuration is rejected. Observed
legacy score phases remain separate until their coordinated M2d migration.

## Configured operational daily weather

The daily reducer and native IFS support helpers accept an explicit daily
`TimeGrid`; omitted arguments retain UTC midnight. They can qualify an 18:00–18:00
period without changing native source timestamps. Input samples must already belong
to the requested period; out-of-period samples are rejected, not silently discarded.
Support must tile both period edges and stay within the source horizon, including
for temperature-only reductions. A terminal temperature point does not imply
coverage beyond the forecast horizon. A boundary cutting through a rainfall interval
cannot be satisfied by shifting or splitting that interval.

Temperature remains an equal-weight snapshot mean. A period spanning the IFS
3h/6h transition has uneven temporal sampling; this is not a duration-weighted
mean and must be considered during replacement-model qualification. These helper
capabilities do not enable a new live grid: v1 days/windows, requests, receipts,
cache snapshots and gap evidence retain their existing UTC-only contract. M2a1
does not complete the receipt/gap integration needed by M2a.

`OperationalWeatherPeriod` is an in-memory daily result with an explicit grid,
physical `[start, end)` bounds and unchanged contributing samples. The shared
`reduce_weather_periods` selects a half-open window, buckets with the declared
grid and preserves input sample order within each period. COMPLETE refuses a
missing value; ALLOW_GAPS retains partial and empty periods without filling them.
`reduce_daily_window` delegates to it using the UTC grid and returns the unchanged
v1 day/window structures. The new period type is not a cache or forecast-evidence
payload. V1 constructors, serialized fields, sample order and hashes stay intact;
receipt/gap integration and live activation remain separate work.

`types/operational_weather.py` defines immutable contributing samples, complete
UTC days and contiguous paired P/T windows for the explicit combined-feed route.
The qualified contract uses START-labelled incremental precipitation (mm, SUM)
and temperature snapshots (degrees Celsius, equal-weight MEAN). IFS intervals
change from three to six hours at lead144; final precipitation intervals must
end within lead360. Long-lead four-snapshot temperature means have diurnal
sampling bias relative to hourly ERA5 means. No interpolation or splitting is
allowed. The daily issue must be UTC midnight; source runs cannot follow it.

Product identity comes from the qualified endpoint contract, not an invented
member number or absent provider metadata. The pinned source revision records
contract qualification, not deployed producer attestation. These types do not
change ERA5-only historical forcing or the default Swiss route.

`DeploymentConfig.operational_weather` explicitly selects `recap_combined`; its
default `stored_reanalysis` preserves the existing operational path. The separate
`reanalysis_source` still controls historical/training reads. Provider request
history defaults to a14-day minimum and370-day maximum, independent of model
lookback. The paired rollover buffer is optional and limited to one complete UTC
day. Selected response/cache/evidence limits default to64/2/32MiB; the evidence
limit does not apply to unselected or legacy forecasts. Retained successful future
receipts are bounded at32 per route. No deployment selector is activated here.

The combined product has `WeatherSourceRole.OPERATIONAL` and a distinct source
key (`recap_ecmwf_operational`). `fetch_operational_binding` requires exactly one
role-specific binding. Existing forecast/reanalysis accessors ignore this role.
Migration0081 permits this role; downgrade refuses while operational bindings
exist, rather than silently delete them.

The selected adapter stages both provenance-enabled SDK `operational` responses
per HRU before reducing any station. It keeps default provider aggregation and
conversion unset, then applies the qualified unit conversions once. The selected
client uses a bounded Parquet transport: transfer bytes and declared uncompressed
row-group sizes are checked before decoding; actual DataFrame memory is checked
before admission. Redirects are refused. Stored/returned failure messages do not
include request URLs, API keys, or raw provider error text. Default clients do not
use this selected-route transport.

The pinned producer contract gives only00Z the360-hour long tail.06/12/18Z
cycles each stop at72hours on a three-hour grid, including12Z. A selected future
window must fit one actual cycle; a long horizon cannot stitch short cycles or
infer12Z long-tail support. Missing required support remains unavailable.

`WeatherLegOutcome` separates success, unavailable, fatal, pending, unused and
not-attempted states. Only bounded transport/coverage/cycle/capacity reasons may
be classified unavailable. `FutureWeatherScope` records the explicit binding,
issue, per-parameter times and expected members. `FutureWeatherReceipt` adds the
real selected cycle and canonical persisted row hash/count. They are evidence
contracts, not permission to reuse arbitrary archive rows.

The v1 paired window retains consecutive complete supplied forecast-tail days,
up to `rollover_buffer_days` (default 15). Required past support may carry gaps;
optional tail retention stops at the first unsupported day. v2 window bounds and
wire format are unchanged. A verified per-station cache-size overflow preserves
its old product without failing other stations; transfer/decode/hash faults remain
fatal. Cache byte limits are unchanged.

For selected past-plus-future assignments, replacement checks each model's actual
past requirements, existing gap-fill policy, next rollover day and full native
future horizon. Prefer fresh native-complete, retained native-complete, then
fresh fillable, then retained fillable support. A fresh candidate cannot replace
with an older qualified tail cycle. No usable candidate retains the cache but
records `no_usable_product`, blocking past projection. IFS support consumed as past
must end within `max_retained_past_lead_hours` (default 72) of its real source run;
policy exclusions cannot become interpolatable gaps. Stored donors have the same
lead bound. The future cycle-age limit applies separately when consuming future
weather, not when retaining a product or reusing eligible past samples.

When live future selection fails, an already-covering retained receipt keeps its
existing path. Otherwise a local candidate may use the exact selected past
snapshot's native tail, with one common eligible source run and complete current
horizons. Equivalence is restricted to the qualified Recap HRES control 0.1-degree
product, member 0, canonical P/T units and matching frozen station/HRU/polygon
bindings. Explicit contradictory operational grid metadata is refused. Archive
write/readback and ordinary future proofs remain mandatory; conflicts refuse.
`WeatherCacheCompletion.retained_future_receipts` is an in-memory channel for
these local proofs: its scopes must be UNAVAILABLE, never fabricated SUCCESS.
It merges into the existing persisted receipt collection after generation, age
and capacity checks. Empty-channel completion digests retain their old encoding.
The owner verifies the exact selected past snapshot before creating/completing
local proofs; capture retains that PastWeatherUse identity and actual future
rows. Older/direct-IFS receipts do not acquire an inferred cross-leg origin.

`operational_weather_cache` stores one bounded current/last-good state per station
and past-binding fingerprint. Worker roles receive only SELECT/INSERT/UPDATE. API
and PUBLIC roles have no cache privileges; neither runtime role may delete or
truncate it. A downgrade refuses nonempty cache or operational bindings. The
versioned boundary codec rejects unknown fields and verifies paired payload
hashes before admitting/restoring a snapshot.

A terminal cache completion must cover exactly its declared future scopes. Each
successful scope has one receipt whose count matches its time/member grid;
unmatched, duplicate, or incomplete receipts are refused. Restored cache entries
recheck terminal-state consistency and successful-leg proof presence.

The in-memory cache fake uses the same pure terminal transition as the PostgreSQL
store. PostgreSQL owns row locks and pending-state CAS; the transition validates
proof/state consistency and enforces retention and scoped capacity limits.

Past-weather projection is assignment-local and immutable. UNUSED bypasses the
cache state. Required past weather blocks for pending/superseded/unknown attempts
and fatal or unattempted refreshes. A recoverable past failure may project STALE
only from a hash-verified snapshot covering every consumed UTC day. An unrelated
future failure does not change successful past use from CURRENT to STALE.

Future receipt creation compares the exact scoped fetched and archive read-back
identities and finite values. Database IDs and ingestion timestamps do not enter
the value digest, so an equal-value natural-key retry is idempotent. Duplicate
identities, gaps, missing grid cells, changed values, or wrong station/source/cycle
refuse certification. Before model-specific filtering, replay verifies the entire
original receipt scope, not only the model's requested subset.

`TrackFetchResult.weather_receipts` defaults to an empty tuple for legacy callers.
Selected `commit_track` callers supply explicit per-station proof scopes and an
injected validation timestamp. Availability and receipts are returned only after
fetched/read-back equality. This does not change candidate selection or FI horizons.

Production cache lifecycle calls use dedicated short transactions with bounded
connect/lock/statement timeouts. The shared forecast AUTOCOMMIT connection cannot
provide row-lock/CAS lifecycle guarantees and is explicitly refused by the
transaction-local cache store. Each begin commits before provider I/O; each finish
commits before a frozen outcome view is consumed.

`FutureWeatherPolicy.RECAP_COMPLETE_DAILY` is explicit and leaves ICON and legacy
policies unchanged. It requires a midnight daily issue, one `ifs_ecmwf` cycle no
later than issue, and complete source-grid days. Qualified00Z supports360hours
(3hourly through144, then6hourly);06/12/18Z stop at72hours. START precipitation
is summed without shifting; snapshot temperature uses the existing equal-weight
mean. Each feature keeps its own horizon. No cycle stitching or missing-day fill.

Future attempts declare logical day-zero feature/member requests before provider
I/O. Receipt scopes retain the exact raw time grid of the resolved cycle. The
receipt maps back to its declared daily request; these two types are distinct
because walking back changes the position of the144hour cadence transition.
A pending attempt therefore never invents a resolved source grid.

The existing ERA5 ingestion module exposes `fetch_combined_operational_windows`
as the native owner's reusable batch callable. It validates every canonical
station tenant before the first provider call, requires an explicit principal,
and returns paired windows only. It neither writes ERA5 history nor publishes
cache/future completion. Existing public ERA5 flows retain their behavior.

The selected owner resolves and commits all shared future tracks before calling
the native per-assignment assembler. No assignment reads selected weather before
terminal outcomes commit. The default path still resolves and assembles immediately. The explicit
daily Recap policy is threaded through both candidate selection and assignment
frame construction; legacy callers retain the legacy policy.

`OperationalWeatherRefresh` owns the selected cycle's cache transitions. It
commits pending attempts before the combined fetch, accepts only declared future
results with matching receipts, and returns immutable completed station views
after terminal writes. Unfinished required legs finalize as NOT_ATTEMPTED, never
as a recoverable failure. Past samples remain paired and are never re-labelled
as historical forcing records.

Selected `StationSourceEvidence.weather_use` records the immutable assignment-local
weather decision. Each required leg is CURRENT or STALE; unused legs are explicit.
Future use references real archive row IDs and its verified receipt. Past use
contains consumed paired daily samples once, without synthetic history versions.

Future projection reads only receipts for the same binding and unchanged age
policy. A recoverable current failure can use a fully supported retained receipt.
It verifies the entire original receipt against archive readback before selecting
consumed cells. Fatal and unattempted required legs cannot use retained receipts.

Selected station and group evidence capture is a pre-prediction gate. Missing or
mismatched as-used weather, legacy history/tail claims, unmatched future archive
IDs, serialization failure, or an oversized decoded snapshot stops prediction.
Runtime-image-only incompleteness remains admissible with a valid bounded snapshot.

Selected group delivery carries an explicit PER_TRACK forcing discriminant. The
FI group adapter applies each declared future feature horizon and max_nan gate
to that branch, just as the station adapter does. Training and legacy group
inputs retain LEGACY_SUPERSET behavior. FI protocol/result/input requirements
and model-interface/input-requirement docs were checked; no FI or model contract
changes are required. B2 uses consumed archive members only and keeps rating
lineage on real archive IDs, with no synthetic history versions.

On the opted-in daily rating route, completely absent discharge history is
represented as missing lookback slots for models implementing `GroupInputGate`.
The FI tolerance gate remains authoritative. With no consumed rating samples,
group outputs and QC rejections use STANDARD and no rating lineage; a fully
missing discharge history adds a DEGRADED observation-input warning. Actual
rating consumers remain PROVISIONAL_RATING. The cycle uses matching purpose-scoped
stores for both categories; source-identity holds and SQL lineage guards remain
unchanged. Existing API purpose filters apply to each category independently.

The native owner now prepares all active station/group requests, freezes polygon
bindings, fetches paired past weather once, and resolves shared native future
tracks before terminal cache publication and any selected input assembly.
Selected scheduled execution uses the same verified views through its existing
daily selector and keeps its age limit; it never falls back to unreceipted IFS
rows. Claim configuration hashes include the selected weather configuration,
while the default stored-reanalysis hash remains unchanged.

Selected station and group executors validate the captured snapshot again before
deserializing or predicting. The guard binds its hash, manifest, station scope
and strictly restored WeatherUse to the immutable assembly facts. Decoding uses
a bounded decompressor; legacy snapshots retain their existing read path.


#### Actual issuance policy

`OperationalWeatherConfig.automatic_issue_timezone: ZoneInfo | None` is an
explicit calendar opt-in. The TOML boundary accepts an IANA name. Only the selected
`recap_combined` route with an omitted `cycle_time` uses it: issue time is UTC
midnight for the execution date. The issue and actual local dates must agree.
An explicit manual issue keeps its existing meaning and bypasses only this day
rule. Defaults and the stored-reanalysis route keep their existing behavior.
Entry-day refusal uses the existing fatal freshness boundary: one CRITICAL
zero-output record for STANDARD automatic work, none for provisional or explicit
replay. The original exception is re-raised before provider work.

The automatic selected `provisional_rating` flow runs every configured tick,
including after partial or complete delivery. Ordinary outputs from observation-free
members participate in this same flow. The separate STANDARD daily ledger is
unchanged. Existing atomic supersession retains earlier IDs/evidence; an identical
retry keeps its ID. Selected v1 native weather changes (including effective
freshness) can supersede equal runoff values; see Plan 327's row 7. QC verdict and
evidence-version refusal rules remain unchanged. No schedule change is included.
Any cycle that attempts stations but stores no forecast retains the existing
`forecast_cycle.no_forecasts_stored` diagnostic.

`selected_weather_issuance_refusal` checks the immutable consumed future cycle
against actual execution time immediately before prediction and again after QC
and post-processing, before successful forecast construction. The lower age bound
uses `DeploymentConfig.nwp_max_fallback_age_hours` with exact, inclusive timedeltas;
future cycles are refused. One clock sample is checked and used for every
parameter's `created_at`/`updated_at`. This is a creation-time guarantee, not a
commit-time guarantee. It never changes issue/cycle/receipt/`WeatherUse.used_at`.

`WEATHER_EXPIRED` and `ISSUE_DAY_MISMATCH` are anticipated assignment/member
refusals. A uniformly refused group never predicts and returns `failure=None`.
A creation-time refusal preserves earlier successes and QC rejections. Internal
station outcomes contain exactly one of result, rejection or input issue. QC
rejections remain diagnostics even if the clock crosses the boundary during QC.
Flow errors retain the precise refusal. Daily completion maps only these two new
reasons to existing `INPUT_EXCLUDED`/`INPUTS_UNAVAILABLE`; no-output claims finish
`INCOMPLETE`. The frozen claim issue is forwarded, never replaced by a flow tick.

The execution hash omits only the nested calendar key when it is `None`; the
configured IANA key participates in identity. Existing default claims remain
compatible. The native prediction guarantee includes provisional CMAL output;
STANDARD derived combinations are outside it. Provisional dispatch skips both
combination paths. No FI, output schema, evidence version or API contract changes.

As-used facts include each required leg's terminal outcome, paired-snapshot
retrieval time and refresh completion time. Freshness must agree with those
immutable outcomes; readback never looks at the current mutable cache.

Migration 0082 adds the nullable immutable forecast-parent weather evidence
version. NULL stays legacy/unselected; version 1 requires matching selected
evidence before store retry lookup. API and worker column grants include this
non-sensitive discriminator. Downgrade refuses retained selected forecasts.

Combined selected outputs retain a station-scoped derived fact, including each
actual contributor ID and persisted evidence hash. Legacy contributors remain
unknown. The store compares selected contributor facts with their persisted
snapshots. Identical retries rehydrate the retained forecast and evidence rather
than passing newly captured weather into a combination.

Authorized STANDARD detail and ADMIN provisional JSON/HTML detail now project
only the requested station's immutable weather summary after existing visibility
and purpose checks. NULL-marker rows perform no weather evidence read. Missing,
invalid or oversized selected evidence returns a safe 503, including chart data.
Provisional rating summaries and existing access gates are unchanged. Weather
STALE is separate from PROVISIONAL, with safe failure code/time and age at use.

The selected evidence capture budget is 32 MiB by default and configurable up to the shared
384 MiB capture/read ceiling. The qualified Nepal 21-station opt-in is limited to
288 MiB capture; a larger actual payload needs separate memory qualification.
Selected JSON encoding counts ASCII bytes incrementally
and compresses in bounded chunks; decoding stops at the ceiling plus one byte.
Legacy/unselected encoding and reads retain their previous uncapped behavior.
The native 21-station B2 fixture (30 past/10 future days with hourly observations)
measured 24,645,869 decoded bytes and 1,940,053 compressed bytes at the original
16 MiB refusal. This supersedes the earlier synthetic 10.17 MB sizing estimate;
compressed bytes do not measure peak memory.

Selected PER_TRACK group coverage checks each FI feature's own horizon and
ensemble mode. It does not compare a short-horizon feature against another
feature's maximum. Legacy group coverage remains unchanged; FI NaN gates remain
in force after source completeness checks.
FI group evidence uses the same explicit route/time-step NaN projection as
admission and prediction; short-feature padding outside its own horizon cannot
silently exclude an otherwise serviceable group member from the snapshot.
For Q7/P30 declarations, past discharge remains a 30-row delivered column and
its FI NaN budget still applies to that whole column; this change does not
introduce past-target slicing.
Cache receipt expiry is bounded by refresh completion time, not the nominal
issue time. A late run can expire every old receipt and still commit its terminal
refresh result; it cannot remain PENDING solely because its age floor passed the
original issue. This does not extend weather freshness.
Selected candidate walk-back intersects the source policy window with the same
clock-based age floor used by cache retention and projection. Candidates below
that floor are not fetched or committed as newly successful receipts. Legacy
walk-back calls do not acquire this additional bound.
Native daily acceptance covers committed cache visibility before provider calls
and prediction, PostgreSQL archive readback, claim/forecast persistence, unchanged
replay evidence, and a failed-first model retry six hours later. Offline lifecycle
cases also cover complete IFS-to-ERA5 replacement, independently stale legs, fatal
failures, expired support, retained subsets, and corruption outside a consumed
subset. These are fake-model pipeline checks, not deployed-provider or cmal_small
scientific-readiness claims.

Selected-route availability policy (owner disposition, 2026-11-06): each future
feature requests its full declared maximum window, including FI AT_MOST features.
A complete maximum-sized window is a valid AT_MOST input. A shorter-only window
can be valid FI/provider data but does not meet this selected operational policy;
it yields a clear full-window coverage failure, with no padding or relaxed proof.
Shorter AT_MOST delivery is a deferred availability enhancement, not a gate for
this slice. Legacy/unselected AT_MOST behavior remains unchanged. Eligible,
qualified 00Z support covers the intended 10-day request within existing age bounds.


### Selected weather review hardening

Selected Parquet transport accepts only bounded flat primitive/timestamp and
known provenance-string columns. It checks schema/metadata, row count and a
conservative expanded representation budget before decoding. It uses bounded
batches and validates dictionary/string lengths before pandas conversion. It
also budgets unreferenced dictionary values, not only referenced output rows. The
transfer and encoded-page limits remain independent checks. These are logical
data allocation budgets, not a hard process RSS ceiling: native codec page
buffers, metadata, input/output copies and pandas concatenation need additional
memory. No sandbox or adversarial native-decoder peak-memory guarantee is claimed.

Required past support is reduced before optional rollover admission. Invalid
optional-only numeric/day support omits the buffer. Required corruption and
response/source identity errors remain fatal, including when another optional
value is already invalid. Assignment-local stale past/future facts add the
existing FORCING/NWP DEGRADED flags without replacing other quality evidence.
Provisional preparation/execution excludes unselected station/model pairs before
weather requirements or provider work. Selected group failures use deduplicated
assignment accounting: exhausted zero-output attempts fail; surviving siblings
retain their forecasts and mixed success is degraded. Selected evidence capture
uses the typed WeatherEvidenceCaptureError at both capture and validation.

The mutable operational cache is excluded from generic admin table inventory
and by-name reads before COUNT/SELECT. API SQL grants still deny cache access;
UI filtering does not replace those grants. Historical migration tests select
only fields present at their target revision; current-head downgrade refusal
continues to verify rollback preserves the0082 schema and privileges.

Selected refresh finalization retains each completion object/time/digest across
retries and skips acknowledged terminal entries. Failure cleanup makes one
bounded independent pass over remaining stations; an unreachable store can stay
PENDING, never fabricated terminal. Cleanup cannot replace an original error or
prevent independent daily-claim cleanup. Selected fatal boundaries reuse ordinary
freshness eligibility: STANDARD current runs only, never explicit replay/backfill
or provisional runs. Weather-specific provisional roster checks apply only when
the selected route is enabled. Selected STANDARD hosts require compatible daily
basin-average P/T assignments and operational mappings for every in-scope station;
validate the complete active roster before activation, with no silent legacy
fallback. Valid after-issue optional cycles are omitted as ineligible support;
required cutoff and malformed response identity remain fatal.

The selected HTTP transport uses the SDK query/auth convention with bounded
response bytes and connect/read-inactivity timeouts. It does not promise a total
wall-clock deadline against slow-drip delivery. Credential-bearing requests
exception causes are suppressed from rendered transport tracebacks. Offline
future-export tests reproduce the pinned producer layout through the actual SDK
and bounded decoder; they are not deployed response or producer-identity proof.

Fatal weather reasons are recorded at the attempted past batch or declared future
track boundary using allowlisted authorization/configuration/integrity/storage
codes. Unknown failures use parent_failure; raw exception text is never persisted
as a weather reason. Cleanup marks only genuinely unfinished scopes NOT_ATTEMPTED
with parent_failure. Known successful/UNUSED scopes and frozen completion objects
are not relabeled, including cache-write/lost-ack failures. Older explicit replays
can replace newer last-good support under the existing latest-attempt cache policy;
avoid replaying older issues against an active operational cache. Combined-capture
failure retains existing conservative station/alert accounting, not best-effort
alert continuation. Activation supplies an explicit UTC-midnight issue and verifies
it equals the scheduled daily claim's issue; there is no implicit clock flooring.

Selected HTTP error classification keeps 401/403 and disabled redirects fatal
before consuming their response bodies, so a broken body cannot enable stale fallback.
HTTP 408/425/429/5xx responses remain transient; known source_data_missing remains
unavailable. Bounded supported_values/hru_code validation discriminators remain
fatal configuration errors.
Unstructured client errors follow the existing transient contract. Non-200 bodies
use at most a 64 KiB prefix and then close, never drain unbounded data or convert a
large proxy error page into weather-payload integrity failure. Successful payload
limits remain unchanged. An otherwise valid past snapshot exceeding the configured
cache cap raises WeatherSnapshotSizeError and records CONFIGURATION; actual
identity/hash/value corruption still records INTEGRITY. Database timestamptz row
values are normalized to UTC at restoration, preserving instants and strict domain
validation without changing the session timezone or provider timestamp policy.

Offline sizing of the existing 21 Nepal fixture polygons measured a maximum
420,936 canonical JSON bytes per 30-day past window with its 1-day optional buffer,
below the 2,097,152-byte default snapshot cap. This measures the past-window payload,
not total cache-row metadata, archive receipts, process RSS or live provider output.
The 370-day provider request allowance does not promise arbitrary long histories
fit that cap. Lowering a cap below a retained snapshot can require owner repair.
Repeated evidence/artifact reads remain a deployment measurement prerequisite;
no memoization or unsafe same-ID hydration shortcut is introduced.

The combined-contributor store backstop also normalizes database issue timestamps
with the existing UTC helper before serialized evidence identity checks. Provisional
routes already normalize through ensure_utc; they require no additional conversion.
Neither boundary changes instants, naive-input rejection or retry identity semantics.

### Shared provisional read projection

Map2.9 adds required nullable StationSummary/StationDetail.has_provisional_forecast
and explicit provisional variants of shared forecast list/detail. These use the
existing ForecastSummaryRow mapper, canonical ForecastInputLineage parser and
EnsembleResponse. Frozen issue/artifact identity is checked after scope, before
projecting persisted warnings. `rating_provenance_status=not_exposed` requires
`rating_curves=[]` and does not waive required lineage. Publication applicability
is not_applicable with null decision fields. No new store Protocol, DB projection,
exact-curve read or derived observation type is introduced. See api-v1-review.md.

## Forecast rating-input history

Reviewer/admin `GET /api/v1/forecasts/{forecast_id}/rating-input-history` returns
seven completed UTC day slots before the persisted issue date. `resolution=P1D`,
`unit=m3/s`, `provenance=sap_assembly_derived_daily`, and `final_model_tensor=not_retained`.
The label is “rating-derived daily discharge used in SAP input assembly”. This is
not the full FI input or a final model/preprocessor tensor. Measured-Q days are not
reconstructed. `no_retained_derived_day` means only absent derived-day evidence,
not a missing model input. Sparse source support never implies full daily coverage.

Available days contain `daily_discharge`, frozen support counts/first/last/warnings,
and curve ID/content SHA256/validity/flags. Multiple curve snapshots stay distinct.
Reconstruction uses stored accepted Q in timestamp order with the existing
`math.fsum(q/n)` policy. Rejected rows remain support evidence; measured rejection
counts come only from frozen lineage. Expiry at measurement and at forecast issue
remain distinct, including rejected support. Existing provisional linear endpoint
extrapolation is reported honestly; ordinary clamp and threshold policies do not change.

No arbitrary range, fingerprint input, current-curve lookup or observation `data_use`
switch exists. Consumer403; absent/out-of-scope404; malformed/unavailable/bounded-out
frozen evidence503. Missing linked evidence never becomes empty200. Existing
provisional summary/detail provenance fields remain `not_exposed`; this is a separate
explicit projection contract. See security.md for the shared-role scope boundary.


### Declared-grid selected-weather evidence (time MVP M2a3)

V1 cache/evidence objects, fingerprints and encodings retain their original UTC-day
contract. `operational_weather_v2` defines the separate period schema. Its wire grid
is `{step_seconds: 86400, phase_offset_seconds: <whole-minute seconds>}`. V2 carries
actual issue time, eligibility cutoff, explicit past `[start, end)` periods and
future period starts independently. Native ERA5/IFS timestamps and receipt row
hashes remain source identities; they are never shifted to model labels.

The grid and v2 policy are part of operational/future binding fingerprints. The
cache keeps its existing station/binding key; migration 0086 adds nullable attempt
context and accepts payload/evidence versions 1 and 2. V2 readers validate context,
physical support and hashes before reuse. Same-grid snapshots may serve exact
subwindows; their issue/cutoff must not follow the consuming request. Forecast
capture, restore, storage, retries, combinations and API summaries dispatch by the
persisted evidence marker. V2 groups/combinations require a uniform version/grid.
Missing or mismatched selected evidence remains a refusal, including on API reads.

Refresh, proof, projection, gap algorithms and future frame assembly are shared.
V2 entry points require explicit grid/bounds/cutoff; the normal preparation path
still writes v1. An isolated test covers source refresh through PostgreSQL and API
read. This does not enable a deployment/model grid: FI training-grid declarations
and artifact compatibility are tracked in ForecastInterface #12 and later time
milestones. API output-period labels remain M2d work.

Gap fills retain explicit physical intervals. Linear temperature/radiation and
single-day rainfall fallback, verified native rainfall donors, partial-rainfall
lower bounds and configured gap-length limits are unchanged. In v2, a fill is recent
only when its start is strictly later than `past_end - 5 days`; warnings name the UTC
interval rather than presenting its start date as a Nepal civil-day label. Actual
60-hour cycle freshness is still checked at issuance, separately from eligibility.

### Qualified Recap net radiation

`WeatherParameter` also admits `solar_net_radiation` and
`thermal_net_radiation`. Their `OperationalWeatherSample` uses mean W/m²,
explicit `interval_end` and `contract_revision="rad-int-v1"`; signed values are
valid. Day/Period layouts are unchanged: `period_weather_value` derives complete
daily radiation by interval-weighted reduction. Incomplete support returns no
value. `GatewayIntervalQualification` binds the normalized-start contract to a
corrected adapter revision; unqualified requests cannot convert radiation.
Operational source protocols optionally accept `parameters_by_station`, preserving
the legacy two-channel default. No FI protocol or discharge-output schema changes.

### Operator daily retry identity

`OperatorDailyForecast` fixes an explicit parent-derived UTC day;
`OperatorRetryRequest` binds scope, parent/request UUIDs, artifact/hash, roster and
current configuration fingerprints, actor and reason. `OperatorDailyClaim` carries
that request plus owner/runtime and parent-configuration identity.
`OperatorRetryAdmission` distinguishes CREATED (the sole execution capability)
from EXISTING (status only, regardless of active/terminal state).
`DailyExecution` includes this operational claim alongside scheduled and disposable
one-shot execution. `DailyRuntimeStore.claim_operator_retry` admits it atomically;
`DailyAttemptSnapshot` may carry either operational claim. Automatic ordinals and
manual/replay semantics are unchanged. Public evaluation diagnostics identify the
operational trigger without disclosing actor/reason.

### Optional group batch hindcasting

`protocols/forecast_model.py::BatchGroupHindcastModel` is an optional SAP3
capability: `supports_batch_hindcast` reflects the wrapped model, and
`hindcast_batch(artifact, inputs: tuple[GroupModelInputs, ...], rng)` returns a
mapping from original issue time to the existing station prediction mapping.
The FI adapter uses upstream `BatchHindcastModel.hindcast`; this adds no upstream
contract. Inputs contain any nonempty sequence of unique increasing issues, one group/cadence/horizon,
and the existing legacy hindcast forcing route. Eligibility is per station/issue.
Missing station/issue results are failures, never zero or empty success. The shared
runner records original artifact/run/issue identities on every stored forecast.


Past-known FI input availability uses per-variable SAP3 columns
`available_at_us:<parameter>`, projected as FI `available_at_us` (nullable Int64,
UTC epoch microseconds). Missing or all-null columns become explicit nulls;
non-integer metadata is rejected. Future-known variables do not inherit this
metadata. No observation/import timestamp is substituted for unknown availability.
Overlapping batch rows must agree on availability as well as physical values;
conflicting evidence is rejected rather than guessed.

### Authority threshold import extension (#630)

`StationStore.import_thresholds(thresholds: list[StationThreshold]) ->
ThresholdImportStatus` provides conflict-preserving import for one station and
parameter. Status is imported, unchanged, conflict or missing; preview uses the
shared classifier without writes. PostgreSQL callers supply a real transaction.
The existing overwrite method remains available to its existing callers, but is
not used to overwrite a conflicting import. Successful operator/onboarding import
records `AuditEventType.THRESHOLDS_IMPORTED` with source digest and retrieval time.

### Threshold verification context (computation version 4)

`SkillScore.threshold_context` and `SkillDiagram.threshold_context` are nullable
`ThresholdSkillContext` values, stored in separate JSONB object-or-null columns.
`store/threshold_skill_codec.py` validates JSON at the boundary. The domain value
checks finite thresholds, nonnegative counts and paired/scored/excluded/event
identities. A context records threshold provenance, probability methods, coverage,
decision threshold and temporal/reference assumptions; it is part of generation
fingerprints. Historical null context is preserved without backfill. The stored
skill API includes the same context (map contract 3.5). See
[operator semantics](../operations/quantile-skill-recomputation.md).

### Retained weather summary projection

`WeatherUseSummary` and its leg/source records are frozen domain dataclasses.
`PersistedWeatherSummary` binds a supported reducer schema version and weather
evidence version to the SHA256 of the final stored manifest and snapshot.
`forecast_weather_summaries` has composite key `(forecast_id, schema_version)`,
strict summary JSON with its own SHA256, and append-only guards. Writes validate
canonical weather first and are atomic with forecast/evidence storage. Reads
filter the store's exact `data_use`; absent projections return None. Present
invalid rows raise rather than silently replaying. The API retains canonical
blob hash and parent checks before using a summary. Public response fields do not
change. See [backfill and rollout](../operations/forecast-weather-summary-backfill.md).


## Declared-period hindcast and skill additions (2026-11-26)

`HindcastForecast` retains nullable `input_availability_policy` and an immutable
`source_periods` tuple alongside the ensemble's existing `period_definition`.
`HistoricalSourcePeriod` identifies station/source/parameter, native
`ForecastPeriodDefinition`, evidence, stored-label correction, explicit equal-day
input displacement and interval/snapshot sampling. `PreparedHindcastInputs`
holds once-aggregated full-span frames and supplies bounded issue views; known
arrival times remain per-target eligibility metadata through FI batch projection.

`ForecastPeriodDefinition.bounds(timestamp)` returns physical [start,end), refusing
labels outside its grid. `SkillEvaluationContext` binds forecast and reference
periods, their signed displacement and input availability policy. SkillScore and
SkillDiagram retain it as nullable `evaluation_context`; legacy rows stay null.
The SkillStore publication method accepts `evaluation_contexts=()` for legacy or
the complete tuple of declared contexts for a generation. Natural keys,
fingerprints, version selection and latest-generation reads retain this identity.
Declared computations use version 5; the legacy algorithm stays version 4.

`ReviewSource` adds nullable period/availability metadata. `ReviewPoint` adds
nullable physical interval bounds. Declared hindcast leads may be negative exact
integer elapsed hours; fractional elapsed hours are refused rather than rounded.
Mixed legacy/declared scoring runs and declared combined-model scores remain
explicitly unsupported. No FI protocol change or model-specific execution bypass
is introduced.

Declared `SkillEvaluationContext.source_periods` is nonempty and unique by station/source/parameter, canonically ordered. Boundary storage derives and verifies `source_periods_sha256`; natural indexes use the fixed-size digest, while rows and generation contexts retain the full catalogue. FI requirement admission refuses unsupported effective variable labels. Declared eligibility uses each variable window, and declared skill writes require generation publication enabled.

## Level corrections (`types/level_correction.py`)

`CorrectionMethod = Literal["constant", "linear", "linear_time"]`. `linear` is linear in STAGE
(slope times distance from a pivot); `linear_time` drifts over TIME: the residual at instant `at`
in `[valid_from, valid_to)` is `clamp(offset_m + (offset_end_m - offset_m) * t, -4, +4)` with
`t = (at - valid_from).total_seconds() / (valid_to - valid_from).total_seconds()`, independent of
stage (always `RangeFlag.WITHIN`), and the bisection inverse stays exact.
`StageCorrectionMethod = Literal["constant", "linear"]` types the diagnosis and suggestion
sites: they never propose a time-linear record. `LevelCorrection` and `FrozenLevelCorrection`
gain `offset_end_m: float | None = None` (non-None only for `linear_time`; matrix rules in
`__post_init__`); `residual_at(stage_m, at)` takes the instant. Frozen evidence has exactly 11 fields for
`constant` and `linear` (unchanged, so existing fingerprints are byte-identical) and exactly 12 for
`linear_time` (the extra field is `offset_end_m`). The CLI has `--offset-end-m`.
