# Project Conventions

Repository coding, domain and testing conventions. Agent workflow procedures
belong to the globally installed skills; project safeguards are in `AGENTS.md`.

> **v0 note**: This document describes the full v1 system. For v0, `v0-scope.md`
> overrides where it differs — notably: no PgBouncer (direct connections only),
> no table partitioning, no DLQ, no auth/RBAC, single Prefect work pool. When
> conventions.md and v0-scope.md conflict, v0-scope.md wins for v0 implementation.

---

## Python implementation and tests

### Declared time grids

`TimeGrid(step, phase)` describes fixed boundaries in UTC. Phase is explicitly
declared in whole minutes from UTC midnight; it is not derived from a display
time zone. Steps are positive divisors of 24 hours. For example, the target Nepal
grid is `(24h, 18h)`, while civil midnight is `(24h, 18h15m)`. Their 15-minute
displacement is accepted for the documented preliminary comparison.

Grid bounds describe physical `[start, end)` periods, independently of whether a
value labels the period's start or end (Plans 258/267). Point observations retain
their actual instants. Nesting requires both divisible steps and compatible phases;
it does not authorize interpolation or splitting rainfall totals. Use the declared
parameter aggregation when the later assembly path coarsens compatible input.

M1 adds pure helpers and configuration declarations only. Existing assembly and
skill execution remain unchanged. `daily_grid_origin` is explicit in shipped
configs; legacy configs may omit it, but cannot use the new grid resolver until
they declare it. Nonzero deployment origins are rejected until the coordinated
model/input/output cutover. Existing observed skill phases are separate legacy
diagnostics, not values to round into the declared-grid type.

`ModelTimeGrid` adds a known START/END label to the physical `TimeGrid`. The FI
adapter projects fully declared model anchors into requirements and carries an
explicit delivered grid on model input objects. A known model declaration must
match the delivered grid and the artifact's public FI training-grid declaration;
missing or mismatched declarations refuse before prediction. FI validates actual
timestamps against that grid. Legacy models with no anchor declaration retain
their legacy path. These boundary checks do not enable nonzero operational
assembly or change stored forecast/API semantics; those remain activation gates.

### Python rules

- Annotate function parameters and returns; use built-in generics and `|` unions.
- Parse raw inputs into domain types at boundaries. Prefer frozen, keyword-only,
  slotted dataclasses for internal values; enforce invariants at construction.
- Use semantic wrappers where primitives can be confused, enums for named domain
  states, `Literal` for fixed string choices, and Protocols for interfaces.
- Pydantic is for external boundaries, not internal domain models.
- Raise meaningful exceptions with context; never use bare `except`.
  Use structlog for runtime diagnostics, following the logging standard.
- Inject clocks, random generators and side-effecting dependencies. Tests must not
  depend on wall-clock sleeps, host resource levels or uncontrolled randomness.
- Test public behavior and contracts, not private implementation details. Prefer
  fakes; mock external boundaries. Keep fixtures and assertions focused and readable.
- Cover happy paths, invalid inputs, boundary cases, data preservation and a small
  set of real integration paths. Check exception type and a useful message fragment.
- Use `test_<module>.py`, descriptive snake-case tests, and classes grouped by the
  function or class under test. Coverage finds gaps; it is not a percentage target.
- Keep code, comments and docstrings concise. Explain non-obvious contracts and
  decisions; do not duplicate self-explanatory code. Avoid deep nesting and unrelated
  refactors. Keep each maintained concept in one documentation location.
- Keep one-off exploratory work out of tracked source; make recurring logic a
  proper module or script. Run project imports and checks in the project environment.

## Naming

### Python

| Element | Convention | Example |
|---------|-----------|---------|
| Modules | `snake_case.py` | `observation_store.py` |
| Classes | `PascalCase` | `ForecastEnsemble` |
| Adapter classes | `{Name}Adapter` | `MeteoSwissAdapter`, `HydroScraperAdapter` |
| Functions/methods | `snake_case` | `prepare_model_inputs()` |
| Enums | `PascalCase.UPPER_CASE` | `StationKind.WEATHER` |
| Constants | `UPPER_CASE` | `DEFAULT_POOL_SIZE` |

### Database

| Element | Convention | Example |
|---------|-----------|---------|
| Tables | `snake_case`, plural | `stations`, `forecast_values` |
| Columns | `snake_case` | `station_id`, `issued_at` |
| Junction tables | `{parent}_{child}` plural | `bulletin_forecasts` |
| Enum columns | store as TEXT matching Python enum `.value` | `"weather"`, `"danger"` |
| Timestamps | `TIMESTAMPTZ`, always UTC | `created_at`, `updated_at` |
| Primary keys | `id` (UUID), except audit_log and pipeline_health (BIGSERIAL) and models (TEXT) | |
| Human-readable refs | `code` column, TEXT UNIQUE | `stations.code = "ABC-001"` |

### API routes

Pattern: `/api/v1/{resource}` with nested sub-resources.

```
# Stations & data
GET    /api/v1/stations                         # list stations (paginated)
GET    /api/v1/stations/{id}                    # station detail
GET    /api/v1/stations/{id}/observations       # observations for station
GET    /api/v1/stations/{id}/forecasts          # forecasts for station

# Forecasts
GET    /api/v1/forecasts/{id}                   # forecast detail with ensemble values
POST   /api/v1/forecasts/{id}/adjust            # apply adjustment (v1 — requires Flow 3)
PATCH  /api/v1/forecasts/{id}/status            # transition status (v1 — requires Flow 3)

# Review (Plan 401/402): REVIEW-gated — a reviewer or admin token only (403 for consumer)
GET    /api/v1/qc/rules                         # both QC rule sets as resolved now; ?station_id= for that station's merged thresholds (D15)
GET    /api/v1/stations/{id}/skill              # the station's current skill rows on the artifact its forecast uses

# Review (Plan 404): REVIEW_OR_HUMAN-gated — a reviewer/admin token OR a named human with a station `review` grant (403 for consumer)
GET    /api/v1/stations/{id}/rejected-forecasts # every QC-rejected member/group-station forecast for this station — never stored in `forecasts`

# Alerts
GET    /api/v1/alerts                           # list alerts (filterable by status, source)
POST   /api/v1/alerts/{id}/acknowledge          # v1.0 (Plan 147 Slice C): REMOVED from the surface, returns 501 — needs a v1.x session token + Flow 3

# Operations
POST   /api/v1/flows/{flow}/trigger             # manually trigger a flow run
GET    /api/v1/health                           # health check (aggregate status) — the ONLY unauthenticated route as of v1.0
GET    /api/v1/health/detail                    # detailed component status (v1.0: admin-scoped access token REQUIRED, REALIZED)

# Auth (v1.x design intent — NOT built; v1.0 uses the access-token CLI instead, see below)
POST   /api/v1/users
GET    /api/v1/users
PATCH  /api/v1/users/{id}
POST   /api/v1/access-tokens
GET    /api/v1/access-tokens
DELETE /api/v1/access-tokens/{id}
POST   /api/v1/access-tokens/{id}/regenerate
```

**v1.0 headless auth (REALIZED, Plan 147 Slice C):** every route above except `GET /api/v1/health`
requires a valid, non-expired, non-disabled `Authorization: Bearer <key>` access token (`consumer`,
station-scoped; `reviewer`, scoped like a consumer plus the REVIEW routes — Plan 401; or `admin`,
unscoped). Every token is GET-only. `GET /api/v1/stations/{id}/rejected-forecasts` additionally
admits a named human with a current station `review` grant (Plan 341) — `api/review_auth.py
::require_reviewer_or_human`, matrix class REVIEW_OR_HUMAN, its own router outside `require_reviewer`'s
(Plan 404 T3). There is no `/access-tokens` HTTP management surface yet —
token lifecycle is CLI-only: `docker compose exec api /entrypoint.sh python -m sapphire_flow.cli.access_tokens
{create,create-reviewer,create-admin,list,revoke,show,grant,revoke-station,set-scope-mode}` (the `/entrypoint.sh` wrapper supplies `DATABASE_URL`, which
`docker compose exec` otherwise skips). See `security.md` § v1.0 headless subset.

- Version always in path: `/api/v1/`
- Pagination: `limit` + `after` (cursor-based)
- Filtering: query params (`?level=danger`, `?source=forecast`)
- Temporal aggregation: `?aggregate=pentadal|dekadal`
- Format: `?format=csv|json` (default JSON)

### Parameter names

River station parameters use canonical names:
- `water_level` (m, reference datum documented per station in metadata)
- `discharge` (m³/s)

Weather station parameters use canonical names mapped from adapter-specific
names at ingest:

| Canonical name | Unit | SMN shortname (informational) | NWP shortname (ICON-CH2-EPS) |
|---------------|------|-------------------------------|------------------------------|
| `precipitation` | mm | `rre150h0` | `tp` |
| `temperature` | °C | `tre200h0` | `t_2m` |
| `humidity` | % | `ure200h0` | `relhum_2m` |
| `radiation` | W/m² | `gre000h0` | deferred |
| `wind_speed` | m/s | `fkl010h0` | `u_10m` / `v_10m` |
| `snow_depth` | cm | `htoauths` | `sd` |
| `snowmelt` | mm | — | — |
| `reference_et` | mm/h | `erefaoh0` | — |
| `swe` | mm | (if available) | — |

Each adapter maps its source-specific parameter names to these canonical
names. The `parameters` table stores the canonical names.

**Extensibility:** The list above is the v0 seed data. Deployments can register additional
parameters via `[[parameters]]` in the deployment config TOML (loaded in Flow 0 step 0.6).
Future domains include water quality (`water_temperature`, `dissolved_oxygen`, `turbidity`),
groundwater (`groundwater_level`), and soil (`soil_moisture`). See `architecture-context.md`
§`parameters` table for the extensibility model and `ParameterDomain` enum.

### Environment variables

- Secrets: `DB_ADMIN_PASSWORD`, `SECRET_KEY`
- API keys: `SAPPHIRE_DG_API_KEY`, `IEASYHYDRO_API_KEY`
- Connection strings: `DATABASE_URL` (via PgBouncer) *(v1)*, `DATABASE_URL_DIRECT` (admin/migrations). v0: `DATABASE_URL` connects directly to PostgreSQL (no PgBouncer).
- Log overrides: `SAPPHIRE_LOG_<MODULE>=<LEVEL>`. Single `_` maps to `.` (package separator); double `__` maps to literal `_` (e.g. `SAPPHIRE_LOG_ADAPTERS_FORECAST__INTERFACE=DEBUG`).
- Dev-only reference data: `CAMELS_CH_HOST_DIR` — host path bind-mounted read-only into the `prefect-worker` container's `/data/raw` via `docker-compose.dev.yml`. Target must contain an uppercase `CAMELS_CH/` subdirectory. See `.env.example` for the authoritative doc block.

### Network identifiers

Lowercase, underscore-separated labels identifying the data source network:
`"bafu"`, `"uk_ea"`, `"usgs"`, `"bfg"`, `"dhm"`.

Set once at import; used as part of the `(network, code)` composite unique
constraint on `stations` and `basins`.

### Prefect flows and tasks

- Flow functions: `verb_noun` — `run_forecast_cycle`, `ingest_observations`, `compute_skills_flow`
- Task functions: `verb_noun` — `fetch_weather_forecasts`, `run_model_forecasts`, `compute_skills_task`
- Deployment names: kebab-case — `run-forecast-cycle`, `ingest-observations`, `compute-skills`

When the dual-interface pattern is used (see `orchestration.md` §Flow composition, pattern 4), append `_task` and `_flow` suffixes to the `verb_noun` base name (e.g., `compute_skills_task`, `compute_skills_flow`). The Prefect deployment `name=` in the `@flow` decorator retains the unsuffixed kebab-case form (`compute-skills`).

### Log events

- Event names: `{entity}.{action}` — `nwp.fetch_completed`, `observation.qc_failed`, `forecast.stored`
- See [`docs/standards/logging.md`](standards/logging.md) § Event naming for pattern rules and examples.

---

## Adapter registration

Adapters are selected via `config.toml`:

```toml
# v0 (Switzerland)
[adapters.weather_forecast]
type = "meteoswiss_nwp"        # maps to MeteoSwissNwpAdapter
archive = true                 # permanently store all NWP data
max_cache_age_hours = 12

[adapters.weather_stations]
type = "meteoswiss_smn"        # maps to MeteoSwissSmnAdapter
max_cache_age_hours = 24

[adapters.river_stations]
type = "hydro_scraper"         # maps to HydroScraperAdapter
max_cache_age_hours = 24
```

Each adapter class lives in `adapters/{type}.py` and satisfies the
corresponding Protocol (`WeatherForecastSource`, `StationDataSource`,
or `WeatherReanalysisSource`). `WeatherReanalysisSource` is implemented in v0
by several `PerSourceStoreReader`/`StoreBackedReanalysisSource`/
`HybridForcingSource` adapters (Plan 072/115b4) — training/hindcast/live
past-dynamic forcing reads basin-averaged gridded data via the `hybrid`
default (self-derived MeteoSwiss products; CAMELS-CH is retained only as a
validation reference, see `historical_forcing.source` below). Config loading
resolves `${VAR}` references from `os.environ` at startup; unresolved references
raise immediately.

The `foreign_forecast` adapter role is defined via the `ForeignForecastSource` Protocol
(`protocols/adapters.py`). Implementation deferred — no adapter class exists in v0.

Flow 2 also supports `[adapters.river_stations] type = "dhm"` (Plan 300).
`config/river_stations.py` reads the existing base/overlay TOML and parses the
source choice; `config/dhm.py` converts DHM settings and explicit `(network, code)`
bindings into immutable values. `DhmAdapter` implements both station-fetch
capabilities and returns measured water levels in metres and UTC. DHM river
cursors use `water_level`; Swiss river/lake and weather cursor choices are unchanged.
Each DHM station fetch is complete or failed, with bounded history windows/pages
and no in-adapter retry. Unsupported networks/kinds are skipped without outcomes;
supported gauges with bad bindings or level metadata report `CONFIGURATION_ERROR`. All-station
preflight requires explicit request/accepted-byte/cooperative-time bounds and fails
before HTTP if any local check or minimum work cannot fit. Runtime stops preserve
prior completed stations and abort all later stations. Resource stops and
unattempted stations are distinct from provider faults.

DHM QC reads extend to cover recovered measurements plus preceding context and
an exclusive end after the newest measurement. All RAW rows inside that interval
receive existing QC; finalised rows and stored values are unchanged. This does not
recover RAW rows older than the interval after a previous QC failure. See the
[DHM examples and activation procedure](requirements/dhm-api-examples/README.md)
for configuration, datum constraints, recovery and the required operational
follow-ons. A clean empty fetch is not evidence of a fresh gauge.

---

## Model discovery

Models register via Python entry points in their package's `pyproject.toml`:

```toml
[project.entry-points."sapphire_flow.models"]
lstm_daily = "hf_forecasting.lstm:LSTMDailyModel"
hbv = "hf_forecasting.hbv:HBVModel"
```

At startup, `ModelRegistry` discovers all installed models:

```python
from importlib.metadata import entry_points
models = entry_points(group="sapphire_flow.models")
```

The entry point name (e.g. `"lstm_daily"`) is the model's TEXT primary key
in the `models` table and must be stable across versions.

Each model class declares an `artifact_scope` class attribute (`ArtifactScope.STATION` or `ArtifactScope.GROUP`). `ModelRegistry` reads this at startup and stores it in the `models.artifact_scope` column. Station-scoped models (conceptual) are trained per station; group-scoped models (ML) are trained on a station group and produce one shared artifact.

---

## Time range convention: half-open intervals

All store Protocol methods that accept `start` and `end` parameters use **half-open intervals `[start, end)`**:

- SQL: `WHERE timestamp >= start AND timestamp < end`
- Python fakes: `start <= x.timestamp < end`

This convention:
- Prevents double-counting at boundaries when adjacent windows abut
- Matches PostgreSQL's default `tstzrange` semantics
- Composes cleanly: `[t0, t1)` + `[t1, t2)` covers `[t0, t2)` with no overlap

The convention applies to all `fetch_*` methods with time range parameters and to `mark_stale`.

---

## Error handling at adapter boundaries

### Retry + circuit breaker

```python
@task(retries=3, retry_delay_seconds=[60, 300, 900])
def fetch_weather_forecasts(adapter, ...):
    return adapter.fetch_forecasts(...)
```

- Prefect `@task` handles retry with exponential backoff.
- Circuit breaker in the calling flow/task: after 5 consecutive failures, pause 30 min. Circuit breakers track state across invocations (consecutive failure count, pause timer); adapters are stateless data-fetching components, so the breaker logic belongs in the orchestration layer.
- Stale data beyond `max_cache_age_hours` is flagged but still used for forecasting.

### Custom exceptions

All exceptions inherit from `SapphireError`. Authoritative class definitions in
`types-and-protocols.md` § Exception hierarchy. Module: `exceptions.py`.

| Exception | Meaning | Handling |
|-----------|---------|----------|
| `SapphireError` | Base for all domain errors | — |
| `InsufficientDataError` | Not enough input data | Try fallback model |
| `SanityCheckFailure` | Model output implausible | Try fallback model |
| `ModelLoadError` | Failed to deserialize or load a model artifact | Try fallback model |
| `ModelOutputError` | Model ran but produced zero convertible ensembles | Try fallback model |
| `ConflictError` | Optimistic locking conflict | Return 409 Conflict |
| `AdapterError` | External source error/timeout | Retry, then fallback |
| `ConfigurationError` | Invalid/missing config | Fail fast at startup; the narrow `ForecastReadUnavailableError` subclass also refuses miswired ordinary forecast dependencies/results at request/export time (see `types-and-protocols.md` § Ordinary consumer forecast reads). Other error policies are unchanged. |
| `UnsupportedModelRequirementError` | ForecastInterface `InputRequirement` declares non-empty `future_known` in more than one `time_step` branch (Plan 156, raised at adapter construction) — SAP3 domain types are single-resolution; OR a requirement with more than one `time_step` branch at all reaches an actual predict/train call (Plan 156 follow-up, raised at delivery instead — SAP3 can only deliver one branch's dynamic inputs per call, so the accepted one-future-forced-plus-past-only shape still fails loudly rather than silently omitting the past-only branch) | `discover_models()` skips the entry point and logs, but keeps discovering the rest; every other `ConfigurationError` still darkens the whole registry (see `services/model_registry.py::discover_models`). The delivery-time raise propagates as a normal `SapphireError` through predict/train (Plan 130 carve-out: the training call catches broad `Exception`) |
| `ModelSmokeTestError` | Model raised exception during smoke test | Flow 13: unit outcome = `FAILED_SMOKE_TEST`; continue other units |
| `ArtifactIntegrityError` | SHA-256 hash mismatch on fetched artifact bytes | Do not deserialize; task failure |
| `ExtractionError` | Preprocessing/extraction failure (GridExtractor) | Log, skip station or fail cycle depending on scope |
| `StoreError` | Store data retrieval failure (archive not found, corrupt data) | Log, raise to caller |
| `SkillDiagramEncodingError` | Unsupported nonfinite diagram value in a plain tree; direct `SapphireError` subclass | Propagate bounded path-only error; onboarding records `FAILED_SKILL` |
| `SkillGenerationIncompleteError` | Persisted generation counts are incomplete; `StoreError` subclass | Propagate; do not publish an incomplete generation |
| `PartitionMissingError` | DB partition doesn't exist | Write to dead letter queue, alert ops. **v0: not needed (no partitioning, see v0-scope.md § A1)** |
| `BasinPackageRejectedError` | Basin/static package (Plan 120) fails a whole-package acceptance rule (contract §9 first list) — unsupported `contract_version`, missing mandatory file, checksum mismatch, schema-nonconformance, or a cross-file `gauge_id` mismatch | Reject entire package before any write; caller (importer) surfaces the reason. Distinct from a per-basin `onboarding` hold, which does not raise |

> **`InsufficientDataError` — Flow 13 exception**: In model onboarding (and other multi-phase initialization flows), there is no fallback model. Exception mapping is phase-based, not type-based: `InsufficientDataError` before training maps to `SKIPPED_NO_DATA`; once training begins, any `SapphireError` subclass maps to the `FAILED_*` variant for the current phase (e.g., `FAILED_TRAINING`, `FAILED_HINDCAST`, `FAILED_SKILL`, `FAILED_ASSIGNMENT`). True unexpected exceptions (`TypeError`, `AttributeError`) propagate to Prefect as task-level failures per the standard rule — **except the training call itself** (see the Plan 130 carve-out below).

> **Plan 130 carve-out — the training call is a broad `except Exception`, not `SapphireError`-only**: `train_models_flow`'s `_train_model_task` call (T.3) and `onboard_model_flow`'s `_train_onboarding_model_task` call (M.3) each wrap ONLY the training call in `try: ... except Exception as exc:`, recording the unit as failed (`TrainingResult.error` / `OnboardingOutcome.FAILED_TRAINING`) and continuing with the remaining units — deliberately broader than the `SapphireError`-only rule above. Rationale: a model's `train()` can raise a bare `TypeError`/`ValueError` for an anticipated data condition (e.g. `nwp_regression`'s missing-future-value tail gap, or its bare `ValueError` for insufficient aligned samples) that is not (and need not be) wrapped in a `SapphireError` subclass — and one unit's training bug must never abort an entire multi-station/multi-model run. The guard is scoped to the training call ONLY: a SHA-256 artifact-integrity mismatch discovered just after (a system-level corruption signal, not a per-unit data condition) still propagates and aborts the run, as do exceptions from any other phase (hindcast, skill compute, assignment) — those keep the original `SapphireError`-only / unexpected-propagates convention.

> **`ConfigurationError` — Flow 13 exception**: `ConfigurationError` is also raised at flow invocation time when required scope parameters are missing (e.g., `group_ids=None` for a group-scoped model with no existing assignments). The "fail fast" principle applies: reject the invocation immediately rather than proceeding with an empty scope.

### Flow-level strategy

Expected failures (data/model issues) catch and try fallback model.
Unexpected failures (TypeError, AttributeError) propagate to Prefect
for logging and notification.

**One deliberate carve-out** (Plan 404 D5/D6): the end-of-run
rejected-forecast capture write (`flows/run_forecast_cycle.py
::_capture_rejected_forecasts`) catches ANY exception and logs
`rejected_forecast.write_failed`, rather than letting it propagate —
because it is optional diagnostics written after the run's real outputs
(forecasts, alerts, the `FORECAST_FRESHNESS` heartbeat), and must never
replace an in-flight exception or turn a returned cycle result into a
raise.

---

## ID conventions

| Context | ID type | Example |
|---------|---------|---------|
| Most PKs | UUID | basins, stations, forecasts, alerts |
| Models | TEXT (entry point name) | `"lstm_daily"` |
| Audit log | BIGSERIAL | high-volume appends |
| Station/basin human ref | `code` TEXT UNIQUE | `"ABC-001"`, `"BASIN-01"` |

- API accepts both UUID and code for station lookups.
- Internal services use UUID (from `StationConfig`).
- Adapter boundaries use string codes.
- **Polars compatibility**: Polars has no native UUID dtype. UUID columns read from
  PostgreSQL arrive as `Utf8` (string) columns when using ConnectorX (`read_database_uri`).
  Domain code uses `StationId = NewType("StationId", UUID)` etc.; conversion between
  `UUID` and string happens at the store boundary. See `docs/spec/types-and-protocols.md`
  for the full ID NewType list.

---

## Timestamps

- **Storage**: always UTC (`TIMESTAMPTZ` in PostgreSQL).
- **Display**: converted at API/dashboard boundary. Default display timezone
  from `default_display_timezone` in deployment config. Per-station IANA timezones
  (from station metadata) are used for daily aggregation day boundaries —
  these coincide in single-timezone deployments (Nepal, Switzerland).
- **Python**: timezone-aware `datetime` objects.
- **API format**: ISO 8601 with timezone — `"2026-07-01T12:00:00Z"`.
- **No `datetime.now()`** in business logic — inject a clock (see Python implementation and tests above).

### Temporal aggregation periods

- **Pentadal**: days 1-5, 6-10, 11-15, 16-20, 21-25, 26-end (last pentad is 3-6 days).
- **Dekadal**: days 1-10, 11-20, 21-end.
- **Method**: per parameter — defined in the `parameters` table (`aggregation_method` column). See `architecture-context.md` for the table definition.

---

## Database connection patterns

> **v1-only** (v0-scope.md §A3): PgBouncer is not used in v0. v0: direct PostgreSQL connection for all traffic.

- **Runtime traffic**: through PgBouncer (`DATABASE_URL`, port 6432, transaction pooling).
- **Migrations**: direct connection (`DATABASE_URL_DIRECT`), bypasses PgBouncer.
- **Prefect server**: direct connection (manages own pool).

### Service users (least privilege)

**REALIZED for v1.0-headless by Plan 147 Slice D** (`docker/bootstrap-roles.sql`,
run idempotently by the `init` service after `alembic upgrade head` —
`docs/standards/cicd.md` § DB role bootstrap). Both `sapphire_api` and
`sapphire_worker` read ordinary domain tables, with protected-input relations excluded.
For `forecasts` and `rejected_forecasts`, revision `0071` and bootstrap grant an explicit
safe-column SELECT list, excluding `input_lineage`; STANDARD stores use matching safe
projections. Worker SELECT also excludes `access_tokens`/`access_token_stations` and
`users`/`user_external_identities`/`human_station_grants`. Write grants remain per-table;
never blanket UPDATE/DELETE.
Neither role has `CREATE`/`DROP`/superuser, and neither can `CONNECT` to the
separate `prefect` database.

| User | Permissions |
|------|-------------|
| `sapphire_api` | Ordinary-table SELECT, excluding protected inputs; safe-column SELECT on `forecasts`/`rejected_forecasts` (no raw lineage); scoped writes to access-token tables and Plan 341 T1's `users`, `user_external_identities` and `human_station_grants` for operator CLI changes. Plan 341 T2 adds selection update, publication decision/event insert, sequence update and `pipeline_health` insert for the named-human publication store. `audit_log` is INSERT-only. The role cannot write `forecasts`, `alerts`, `rejected_forecasts` (INSERT-only for `sapphire_worker`, never `sapphire_api`) or protected-backup health/proofs; HTTP service tokens remain GET-only. |
| `sapphire_worker` | Ordinary-table SELECT except protected inputs, access-token and human identity/grant tables. Explicit safe-column SELECT on `forecasts`/`rejected_forecasts` excludes raw lineage. Domain write grants remain listed in `docker/bootstrap-roles.sql`, including INSERT-only on `rejected_forecasts` (Plan 404 T1 — append-only, role-independent trigger refuses UPDATE/DELETE/TRUNCATE even for the table owner). INSERT-only on `model_artifact_warm_start` (Plan 399/405 — fine-tune provenance; the store never UPDATEs/DELETEs it). No human identity/grant writes are allowed. |
| `sapphire_publication_health` | Plan 341 T2/T2b host-only role, created `NOLOGIN` until activated with a separate credential. May read evidence, attestations and publication decisions to compute the backlog, and write only the protected backup-health/proof projection; cannot write human publication decisions. |
| `sapphire_operator` | Plan 510: the database-limited DHM delivery-import role, created `NOLOGIN`; login only when the operator overlay supplies a secret. Grants: `SELECT` on `tenants`, `stations`, `rating_curves`, `observations`; `INSERT` on `stations`; `INSERT`+`DELETE` on `rating_curves`; `INSERT`+`UPDATE`+`DELETE` on `observations`; `INSERT` only on `audit_log` (+ `USAGE` on `audit_log_id_seq`). **No** `UPDATE`/`DELETE`/`TRUNCATE` on `stations` or `tenants`, no `SELECT` on `audit_log`. Every write is limited by the migration `0067` guard triggers to delivery `dhm-barkhk-2026-09-08` at tenant `chwrr` stations; a bootstrap that finds a guard trigger missing or disabled grants it nothing. |
| `keycloak` | Local human sign-in M2: non-superuser owner of the separate `keycloak` database ONLY, created by the bootstrap when the Keycloak overlay supplies its password secret (no overlay: no role, no database). No `CONNECT` on `sapphire` or `prefect`; `sapphire_keycloak_backup` (read-only, `pg_read_all_data`, its own secret, provisioned only with that secret) is the only other role with `CONNECT` on it, for the same-job dump; `sapphire_backup` has none. PUBLIC `CONNECT` on `sapphire` and `keycloak` is revoked (matrix test `test_sapphire_connect_matrix.py`). |
| `sapphire_prefect` | Full access to `prefect` database only — **UNCHANGED by Slice D** (still the owner/migration credential via `docker/init-db.sh`; realizing a distinct scoped `sapphire_prefect` role is a documented residual, not in this slice's scope). |

---

## Concurrency control

Forecast status transitions use optimistic locking:

```sql
UPDATE forecasts
SET status = $1, version = version + 1
WHERE id = $2 AND version = $3;
```

Returns 409 Conflict to the API caller if the version doesn't match.
Manual adjustments *(v1)* are append-only (each creates an immutable
`forecast_adjustments` row).

---

## Partitioning

> **v1-only** (v0-scope.md §A1): Table partitioning is not used in v0. All tables are unpartitioned.

| Table | Strategy | Key |
|-------|----------|-----|
| `observations` | Yearly range | `timestamp` |
| `forecast_values` | Monthly range | `issued_at` (denormalized from `forecasts`) |
| `hindcast_values` | Monthly range | `hindcast_step` (denormalized from `hindcast_forecasts`) |
| `weather_forecasts` | Monthly range | `cycle_time` |

Managed by `pg_partman` with premake=2 (observations) / premake=3
(forecast_values). Data landing in a missing partition goes to the
dead letter queue and is recovered when the partition is created.

---

## Alert lifecycle

```
raised --> acknowledged --> resolved
```

- **Forecast alerts**: exceedance probability thresholds (configurable per level).
- **Observation alerts**: measured value exceeds threshold.
- **Auto-resolution**: newer data no longer exceeds threshold.
- **Deduplication**: partial unique indexes prevent duplicates on flow reruns.
- **Notification retry** *(v1)*: sweep every 5 min for alerts with `notified_at IS NULL`.

---

## Forecast status workflow

```
raw --> reviewed --> published
```

- **raw**: Model output, no human interaction yet.
- **reviewed**: Forecaster has selected preferred model per station (and optionally adjusted values).
- **published**: Visible in public API and bulletins.

Transitions enforced server-side with optimistic locking. TEST-use forecasts cannot
enter `reviewed` or `published`; numerical QC success cannot remove their test class.
Normal publication decisions and selections accept STANDARD only. TEST forecast and
rejection writes remain unconditionally disabled pending reviewed isolation/rollout.

> **v0 note**: v0 uses only `raw` status -- Flow 3 (forecast review/publish) is deferred to v1.

---

## Status and enum master list

All status/enum columns store TEXT matching the Python enum `.value` (lowercase).

| Column / Type | Values | Terminal states | Scope |
|---------------|--------|-----------------|-------|
| `observations.qc_status` / `QcStatus` | `raw`, `qc_passed`, `qc_failed`, `qc_suspect`, `missing` | `qc_passed`, `qc_failed`, `missing` | v0+v1 |
| `forecasts.status` / `ForecastStatus` | `raw`, `reviewed`, `published` | `published` | v0+v1 |
| `forecasts.representation` / `EnsembleRepresentation` | `members`, `quantiles` | — | v0+v1 |
| `forecasts.warm_up_source` / `WarmUpSource` | `fresh`, `snapshot`, `cold_start` | — | v0+v1 |
| `rating_curves.interpolation` / `InterpolationMethod` | `linear`, `log_linear` | — | v1 |
| `alerts.status` / `AlertStatus` | `raised`, `acknowledged`, `resolved` | `resolved` | v0+v1 |
| `alerts.source` / `AlertSource` | `forecast`, `observation`, `pipeline` | — | v0+v1 |
| `models.artifact_scope` / `ArtifactScope` | `station`, `group` | — | v0+v1 |
| API/dashboard `model_tier` / `ModelTier` | `skill`, `fallback` | — | v0+v1 |
| `model_artifacts.status` / `ModelArtifactStatus` | `training`, `pending_approval` *(v1 -- v0 auto-promotes, §A7)*, `active`, `superseded`, `rejected` *(v1)* | `superseded`, `rejected` | v0+v1 |
| `hindcast_forecasts.forcing_type` / `ForcingType` | `nwp_archive`, `reanalysis` | — | v0+v1 |
| `skill_scores.skill_source` / `SkillSource` | `hindcast_nwp_archive`, `hindcast_reanalysis`, `operational`, `transfer_validation` | — | v0+v1 |
| `skill_scores.flow_regime` / `FlowRegime` | `low`, `high`, `flood` | — | v0+v1 |
| `station_weather_sources.extraction_type` / `SpatialRepresentation` | `point`, `basin_average`, `elevation_band`, `gridded` | — | v0+v1 |
| `station_weather_sources.role` / `WeatherSourceRole` | `forecast`, `reanalysis` | — | v0+v1 |
| `station_thresholds.source` / `ThresholdSource` | `authority`, `inferred` | — | v0+v1 |
| `DangerLevelDefinition.direction` / `ThresholdDirection` | `above`, `below` | — | v0+v1 |
| `stations.regulation_type` / `RegulationType` | `unregulated`, `reservoir`, `irrigation_diversion`, `run_of_river_hydro` | — | v0+v1 |
| `stations.station_status` / `StationStatus` | `onboarding`, `operational`, `suspended`, `decommissioned` | `decommissioned` | v0+v1 |
| `parameters.parameter_domain` / `ParameterDomain` | `river`, `weather`, `water_quality`, `groundwater`, `soil` | — | v0+v1 |
| `parameters.aggregation_method` / `AggregationMethod` | `sum`, `mean` — the DB `CHECK` constraint (`db/metadata.py`) and this table's rows are unchanged. **`AggregationMethod` itself also has `max` (Plan 228 review fixer round)**, added for `ModelDataRequirements.declared_aggregations` — a model's per-variable FI-declared aggregation, kept in-memory only (never written to this column) and fed straight to `resample_to_time_step` (`services/training_data.py::resolved_aggregation_methods`). Do not persist `AggregationMethod.MAX` into `parameters.aggregation_method` without a migration widening the `CHECK` constraint first. | — | v0+v1 |
| `stations.station_kind` / `StationKind` | `weather`, `river`, `lake` | — | v0+v1 |
| `pipeline_health.status` / `PipelineHealthStatus` | `ok`, `warning`, `critical` | — | v0+v1 |
| `pipeline_health.check_type` / `PipelineCheckType` (TEXT, not check-constrained — `types/enums.py::PipelineCheckType` is authoritative) | `nwp_delivery`, `observation_freshness`, `forecast_freshness`, `flow_run_health`, `disk_usage`, `backup_freshness`, `backup_restore_test`, `forecast_station_dark`, `alert_suppressed_fallback`, `priority_migration_audit`, `climatology_threshold_review`, `bafu_forecast_freshness`, `weather_history_ingest`, `bafu_observation_freshness` *(Plan 136)*, `shadow_issue` *(Plan 805 A5b)*, `bafu_hourly_gap_fill` *(Plan 805 A10c)* | — | v0+v1 |
| `dead_letter_queue.resolution` / `DlqResolution` | `replayed`, `discarded` (NULL = unresolved) | `replayed`, `discarded` | **v1** |
| `users.role` / `UserRole` | `org_admin`, `it_admin`, `model_admin`, `forecaster` | — | **v1** |
| `observations.source` / `ObservationSource` | `measured`, `rating_curve_derived`, `manual_import`, `component_derived` | — | v0+v1 |
| `audit_log.event_type` / `AuditEventType` | `login`, `logout`, `login_failed`, `password_changed`, `user_created`, `user_deactivated`, `api_key_created`, `api_key_revoked`, `api_key_request`, `forecast_status_change`, `forecast_adjusted`, `model_promoted`, `model_rejected`, `station_status_change`, `observation_reprocessed` | — | **v1** |
| `audit_log.actor_type` / `AuditActorType` | `user`, `api_key`, `system` | — | **v1** |
| `forecast_adjustments` adjustment_type / `AdjustmentType` | `shift`, `scale`, `cap`, `floor` | — | **v1** |
| deployment config calendar / `Calendar` | `gregorian`, `bikram_sambat` | — | v0+v1 |
| notification channel / `NotificationChannel` | `email`, `sms`, `webhook` | — | **v1** |
| `stations.ownership` / `StationOwnership` | `own`, `foreign` | `foreign` (cannot transition to own) | v0+v1 |
| `stations.gauging_status` / `GaugingStatus` | `gauged`, `ungauged`, `calculated` | — | v0+v1 |
| `ForeignForecastStatus` | `published` | `published` | v0+v1 |
| `FlowRunState` | `pending`, `running`, `completed`, `failed`, `crashed`, `cancelling`, `cancelled` | — | v0+v1 |
| `ForcingProvenance` | `nwp_direct`, `observed`, `interpolated`, `gap_filled_climatology`, `gap_filled_persistence`, `reanalysis`, `derived`, `unknown` | — | v0+v1 |
| `historical_forcing.source` / `ForcingSource` (TEXT, not check-constrained) | `meteoswiss_rhiresd` *(definitive precip, monthly publication — Plan 115b1)*, `meteoswiss_rprelimd` *(preliminary precip, live tail)*, `meteoswiss_tabsd`, `meteoswiss_tmind`, `meteoswiss_tmaxd`, `meteoswiss_sreld` *(relative sunshine duration — Plan 115b1)*, `camels-ch`, `nwp_archive` *(reserved, unused in v0b)* | — | v0+v1 |
| `model_assignments.status` / `ModelAssignmentStatus` | `active`, `inactive` | `inactive` | v0+v1 |
| `OnboardingOutcome` (in-memory only) | `promoted`, `gate_rejected`, `skipped_compat`, `skipped_no_data`, `skipped_insufficient_eval`, `failed_smoke_test`, `failed_training`, `failed_hindcast`, `failed_skill`, `failed_assignment` | all terminal | v0+v1 |
| Forecast QC rule IDs (string, not enum) | `negative_value`, `range_check`, `flat_ensemble`, `ensemble_spread`, `climatology_outlier`, `temporal_consistency`, `quantile_crossing` | — | v0+v1 |
| Observation QC rule IDs (string, not enum) | `upstream_propagated` *(implemented calculated-station derivation — inherits worst usable component QC status, Plan 015 §D6)* | — | v0+v1 |

---

## Model assignment priority

Lower integer = higher priority within the model's tier — the model is tried first
in the forecast cycle's PRIMARY first-success chain and drives alert decisions
when all models succeed. The intended hierarchy is **skill models > fallbacks**,
but Plan 100 makes that hierarchy categorical: fallback membership comes from
`ModelTier`/fallback model ID, not from the mutable DB `priority` value.

**Priorities are config-driven (Plan 089).** Onboarding no longer hardcodes a
priority. It resolves each model's priority from the `[model_priorities]` map in
`config.toml` (`DeploymentConfig.model_priorities`), keyed by `model_id`. A model
absent from the map gets `DEFAULT_PRIORITY = 50` — a neutral run-order value for
non-fallback models. Re-onboarding is idempotent and re-applies the current config
priorities to existing assignments (upsert).

| Priority | Model type | Semantics |
|----------|-----------|-----------|
| 10–30 | Skill models (NWP regression, seasonal precip/runoff regression — Plan 129, NWP rainfall-runoff, linear regression) | Weather-driven / conceptual; alert-selection primary |
| 50 | `DEFAULT_PRIORITY` (unlisted models) | Neutral tier — outranks fallbacks, below tuned skill models |
| 90 | `PersistenceFallbackModel` | Guaranteed last-resort; excluded from combination. Uses its newest observation only if at most 3 trailing days are missing (`PERSISTENCE_MAX_STALE_STEPS`, Plan 810) and widens its spread by that age; older than that it refuses and climatology answers |
| 100 | `ClimatologyFallbackModel` | Absolute last-resort; excluded from combination |

- Config: `[model_priorities]` in `config.toml`, parsed at the Pydantic boundary
  into `DeploymentConfig.model_priorities: dict[str, int]`. Operator-tunable.
- DB default: `server_default="0"` on `model_assignments.priority` and `group_model_assignments.priority`.
- Alert strategy dispatches via `min(priority)` — lowest integer wins.
- `PersistenceFallbackModel` and `ClimatologyFallbackModel` are the fallback tier regardless of the stored assignment priority. API/dashboard surfaces expose this as `model_tier = "fallback"`; all other current models render as `model_tier = "skill"`.
- The API/dashboard derives a `no_floor` station badge from active `climatology_fallback` artifact presence. This is not a `StationStatus`, station column, or migration.
- Priorities >= 90 remain reserved for fallback assignment order. Multi-model combination excludes the categorical fallback tier (`ModelTier.FALLBACK`), not rows merely because their DB priority is >= 90.
- v1 may add a separate `alert_priority` column to decouple fallback order from alert selection (see `architecture-context.md` §I3).

---

## Schema constraint checklist

Apply this checklist whenever adding or modifying a database table:

- **Every table with a natural key must have a unique constraint.** If rows in the
  table represent a unique real-world event or entity identifiable by a combination
  of domain columns, declare a unique index on those columns. A primary-key UUID
  alone does not prevent logical duplicates.
- **Every FK column used in WHERE or JOIN must have an index.** A foreign key column
  without an index causes a sequential scan on the referencing table. For header+values
  pairs (e.g. `forecast_values.forecast_id`, `hindcast_values.hindcast_forecast_id`),
  add a non-unique index on the FK column after the table definition.
- **When adding a constraint to a header table, check the sibling values table.**
  Header+values pairs are always modified together. If the header table gets a new
  unique index, check whether the values table's FK column already has a covering
  index; if not, add one in the same migration.
- **Use `IF NOT EXISTS` / `IF EXISTS` on all index operations in migrations.** Every
  `op.create_index` in `upgrade()` should pass `if_not_exists=True` and every
  `op.drop_index` in `downgrade()` should pass `if_exists=True` so migrations are
  idempotent and safe to run on a DB that has already been partially migrated.

---

## Invariants

- **Foreign stations cannot have model assignments.** `model_assignments` must only reference stations with `ownership='own'`. Foreign stations are display-only and never run through local models. Enforced at application layer; DB trigger deferred to v1.
- **`resolve_data_dir` performs idempotent, best-effort eager `mkdir` of its data subdirs and must tolerate a read-only root** (swallow `EROFS`, re-raise every other error) — it never assumes `/data` is writable. Code that writes must target an explicitly writable mounted volume or `tmpfs`, never rely on the data root being writable. See `docs/standards/security.md:292` (`read_only: true` container posture) and Plan 133.

### Skill diagram representation errors

`SkillDiagramEncodingError` directly extends `SapphireError`: it rejects an
unsupported nonfinite value in a plain diagram tree before the diagram INSERT.
It is not a storage-count failure. The existing
`SkillGenerationIncompleteError(StoreError)` denotes incomplete persisted
generation counts; this note does not claim the legacy exception list is complete.
The codec emits no logs; its bounded path-only message may propagate to the
onboarding FAILED_SKILL result. Native opaque/driver failures are unchanged.
No caller retry/catch policy or existing publish_generation ValueError changes.

### Integration fixture environment isolation

A database fixture must restore temporary `DATABASE_URL` changes before yielding,
including when migration setup fails. Keep the engine URL explicit. Do not leave
an environment override active for the whole session or restore a stale value at
session teardown. API tests that need an owned database URL at startup must use a
function-scoped override. Check both isolated execution and ordered cross-module
execution: a CLI can open the wrong database even when its seed fixture is correct.

### Time-window API tests

Fixed-time API fixtures must control the route clock when testing default-now windows,
or pass explicit bounds when default-window behavior is not under test.
Assert expected result counts before ordering checks so an empty response cannot pass.


Test-generated query plans and other artifacts must use pytest's `tmp_path`, not
pre-existing developer evidence directories.

### Watchdog test isolation

Tests of a single watchdog condition must inject controlled unrelated probes,
including `disk_probe`. QC alert tests use the existing healthy-disk fake so
host free space cannot add alerts. Keep dedicated disk-alert tests exercising
low-space and probe-failure behavior; do not change production thresholds to
make unrelated tests pass.

### Observation test-fake snapshots

Both fake conditional-QC update entrypoints use the batch validator and require a
bounded snapshot token with prior-QC state, matching the PostgreSQL store.

`FakeObservationStore` trusted reads return no QC snapshot token, matching the
production reader. Tests that require conditional QC use `qc_context_reader()`
and an explicit bounded full-cohort read. The fake computes shared context once
per read or batch comparison, never caches it across calls, and hashes each
target's prior QC state separately. Hold/evidence/input mutations must invalidate
old tokens, including mutations to excluded neighbours.


### Selected operational-weather service-user exception

The service-user inventory includes `operational_weather_cache`: worker
SELECT/INSERT/UPDATE, no worker DELETE/TRUNCATE, and no API/PUBLIC privileges.
The immutable nullable `forecasts.weather_evidence_version` is included in the
explicit safe parent-column SELECT grants; this does not grant raw input-lineage
access or permit marker mutation. The authoritative SQL is
`docker/bootstrap-roles.sql` and migrations 0081/0082; see the
[security boundary](standards/security.md#selected-operational-weather-storage-boundary).

## Synthetic station preparation assessments

`types/station_preparation.py` defines proposed identities, not persisted stations.
`services/station_preparation.assess_station_preparation` reads an injected, read-only
evidence repository; there is no production adapter. Only synthetic evidence is
accepted. Network/code text, static gauge, basin/HRU/polygon and each package
fingerprint remain distinct and match exactly. Expected bindings are unique; repository
duplicates/ambiguity use opaque `CONFLICT`, not invalid visible records. Unknown,
hidden and foreign evidence never establish absence or enter the assessment payload.

Assessments retain requested facts and generic typed holds only. The report renderer
returns escaped HTML text (128 KiB maximum); it writes no files and loads no external
resources. Inputs allow at most 64 bindings and 256 characters per text field. Numeric
station metadata must be finite. Actual observation, conversion, assignment and forecast
state is **NOT ASSESSED**. `OFFLINE_PREFLIGHT_ONLY` grants no admission, activation,
approval, readiness or authentication permission. Persistence, real data, credentials,
providers, thresholds, runtime integration and deployment are outside this seam.
