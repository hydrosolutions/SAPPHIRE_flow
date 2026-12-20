# SAPPHIRE Flow — Touchpoint Maps

### Provisional forecast admission during onboarding

`config/provisional_rating.py` → `services/provisional_station_admission.py`
→ `flows/onboarding_observations.py`, `flows/ingest_observations.py`,
`flows/run_forecast_cycle.py` and `store/rating_derived_store.py`.
`flows/historical_ingest.py` reuses explicit onboarding capture admission for
bounded history behind a newer cursor. Keep per-station mapping checks, paused
station refusal, raw-only storage and exclusion from ordinary QC/recovery/backlog.
Verify historical preflight tests and the real PostgreSQL historical capture tests.
Default admission remains operational-only. Explicit onboarding evaluation keeps
raw capture separate from ordinary QC and forecasts limited to approved group
pairs with actual provisional lineage. No standard output/rejection or model
state for onboarding stations; inactive lifecycle refuses conversion as well as
forecasting. Test default/identity/lifecycle admission, mixed group dispatch,
missing-input purpose isolation, repeated raw capture and real PostgreSQL
reconciliation. See `docs/native-provisional-rating.md` for operator handoff.

For dated native rating, follow `services/rating_delivery.py` and
`store/rating_selection_store.py` through `store/rating_derived_store.py`.
The default reader must honor a gauge's pin before any candidate admission.
Keep the archive outside ordinary curve lookup and public table browsing.
The forecast and hindcast callers share period qualification and gap reads in
`services/rating_inputs.py`. Check the measurement and recording clocks
independently and preserve the exact consumed fingerprint in frozen readers.

### Operational threshold probabilities

`api/routes/api_forecasts.py` enriches detail only after station, publication and
provisional admission. `api/forecast_probabilities.py` uses the existing
`services/threshold_probability.py` converter and current station thresholds.
Keep strict exceedance, null unknown tails, canonical discharge units, parent
QC/data-use identity and declared period support; never infer peak/window events
from marginal quantiles or compare stage thresholds with discharge. A withdrawn
or denied forecast must not fetch thresholds or expose the enrichment. Update
both detail schemas, generated map contract and examples together. Verify
`test_forecast_probabilities.py`, `test_api_forecasts.py`,
`test_provisional_forecast_reads.py`, and `test_forecast_publication_api.py`.

### Forecast artifact and stored-skill discovery

`SkillBreakdown` is the typed selector for scalar `/skill` reads. The service
passes it and the selected artifact to `SkillStore.fetch_latest_scores`; SQL
applies these as outer filters without narrowing the shared generation predicate.
Preserve partition equality with the default all read, including declared-period
contexts and inactive artifacts. `get_station_skill` sets JIT off once on the
shared request transaction, after station authorization. Do not move that setting
into shared stores or AUTOCOMMIT flow connections. Verify API selection/scope,
store generation/partition tests and `test_skill_read_transaction.py` (one pooled
connection, commit and rollback reset), then regenerate the map contract.

`api/network_overview.py` copies `model_artifact_id` only from the already admitted
forecast. Keep absence/publication/provisional redaction equivalent to detail.
`api/skill_options.py` projects scalar evaluation metadata using
`store/skill_store.py::latest_generation_predicate`, existing active model
assignments and the active-artifact resolver. Inactive artifacts are readable only
under the same model/station policy as explicit `/skill` reads. Never infer skill
from a hindcast or expose artifact file paths. Update reviewer auth inventory,
no-store/CORS paths and generated map contract together. Verify
`tests/integration/api/test_skill_options.py` and `test_network_overview.py`.
`api/skill_diagrams.py` additionally requires a matching current scalar cohort,
including generation, cadence/phase, lead and evaluation interval. Alias its joined
generation ledger separately from `latest_generation_predicate` subqueries. Keep
stored null bins/context intact, bound selected leads/thresholds and rows, reject
oversize payloads before transferring JSON from PostgreSQL, and enforce the exact
4-MiB encoded response ceiling. Verify `tests/integration/api/test_skill_diagrams.py`;
never fall back to an older diagram after a scalar-only generation is published.

### Event-review options and series (M2–M3)

The reviewer-only `api/routes/api_event_review.py` route delegates to
`services/event_review.py` and `store/event_review.py`, with shared domain values
in `types/event_review.py`. Options use actual stored exact leads and historical
artifacts, independent of active assignments. Preserve the tenant/station and
ordinary-data predicates, single-statement bounded catalog snapshot, publication
selection lock and absence of hindcast queries under an active publication gate.
No protected lineage columns are selected. Timeout cancellation rolls back its
savepoint before the auth transaction completes. Route additions must update
`api/publication_cache.py` (including error/CORS paths), the auth matrix and
generated map contract together. Tests are `test_event_review.py` under unit API,
unit services and integration store. The series query reuses the bounded snapshot,
pins hindcast run/artifact/forcing/cadence, validates exact elapsed lead and filters
selected valid-time points before returning values. Current non-superseded
operational rows or authoritative publication selections determine revisions.
`services/network_overview.py::reduce_forecast_point` is the shared reduction used
by overview and event review: preserve exact quantile medians, type-7 member bands,
the five-member band minimum and finite outputs. No known interval support is
currently persisted, so combined fallback is explicitly unsupported. Period skill
remains a later milestone. Do not remove the typed errors, savepoint timeout
rollback, no-store or 8,784-point/2-MiB output gates when extending the reader.

Reusable per-subsystem routing checklists. When a task touches a subsystem,
inspect the relevant map for touchpoints, contracts that must not change silently,
and verification to run. Project safeguards live in `AGENTS.md`; agent workflows
come from globally installed skills.

These are routing signposts, not architecture docs. Name symbols/subsystems to
inspect rather than copying implementation explanations. Include only surprising,
high-consequence cross-cutting invariants. Verify affected maps against the code
when changing them.

## Local basin operator

`cli/basin_operator.py` explicitly launches `basin_operator/` on loopback only.
It reuses `services/basin_package_loader.py` and package fingerprints without
importing the public API, database, forecast bootstrap or model registry. Changes
to package validation/checksums/geometry joins must also run
`tests/unit/basin_operator/`. Preserve upload string identities, original versus
adjusted coordinates, exact reviewed-content binding, warning acknowledgment,
structural approval blocks and immutable approved-only subset exports. Keep
read-only feedback HTML free of approval authority. See the
[operator runbook](operations/basin-operator-runbook.md).

### Approved handover Gateway preparation

`cli/prepare_gateway.py` → `services/gateway_preparation.py` →
`adapters/recap_registration.py` and the supported `recap_client` facade.
`types/gateway_preparation.py` owns immutable scope/evidence;
`services/gateway_data_coverage.py` assesses complete requested cells and contains
private transient downloads. No DB/Prefect bootstrap or running review-tool changes.
Keep `load_package_identity`, `compute_manifest_fingerprint` and
`compute_review_fingerprints` byte-compatible with existing review/import identity.
Admission must not call geometry-review entrypoints. Preserve durable-before-write
intent, attributed reconciliation, exact proposal/delta confirmations, source
immutability and every station's visible held/eligible result. Verify both HTTP
stacks with fake transports, key-safe errors/logs, fixed fingerprint baselines,
partial-batch resume, interrupted writes, unrelated snow flags and the existing
basin/Recap regressions. The training span manifest and model contracts do not change.
State schema 2 requires explicit historical run semantics (exact text, fixed aware
instant, explicitly declared UTC-date-midnight rule, supported null/absence, or
unresolved hold); validated provenance and unique observed run identities accompany
aggregate chunk evidence. Forecast contracts support uniform cadence or declared
contiguous lead bands. Expected support never comes from returned rows. Every requested
forecast cycle must have a resolved run contract before confirming the proposal.
Observed subscription drift must be persisted as uncertain; status and resume
both require the latest relevant action to be verified, not any past success.
Coverage report and resume/cache share exact requested chunk derivation and
count/provenance checks. Persisted chunk invariants reject malformed dates/counts/
digests/provenance without rewriting state; optional unknown observed counts keep
valid schema-2 records readable. CLI coverage summaries whitelist aggregates only.
Required subscription identities must not collapse different canonical products;
intentional same-variable snow stream sharing remains supported.
 Never silently reinterpret version-1 chunks. Exercise
actual CLI dispatch through both HTTP stacks with dummy config/secret files and
fake transports, including encoded key echoes and locally invalid HRU names.


## Maps

- **ForecastInterface / model execution** — model boundary, adapters, data
  requirements, operational input assembly + time-series preprocessing,
  ModelFailure / ModelOutputError.
  ⚠️ **Adding a NEW NWP/forcing source? Read `docs/plans/187-forcing-canonicalisation-seam.md`
  (DRAFT) first.** A 2026-08-18 review found there is **no shared canonicalisation layer**: variable
  renaming, unit conversion and precipitation **de-accumulation** are adapter-private if-chains, and
  `types/forcing_schema.py` declares the canonical contract with **zero consumers**. A
  rate-vs-accumulation mismatch therefore produces plausible **wrong** forcing rather than an error.
  ⚠️ **Plan-number collision, RESOLVED 2026-08-18**: the canonicalisation-seam DRAFT was
  renumbered to **187**; `183-era5-land-swiss-forcing.md` (COMPLETE, merged as PR #184) keeps 183 —
  do not conflate them. `Era5LandReanalysisAdapter` (Plan 183 era5-land) is exactly the "second adapter"
  F1 warns about: it follows the SAME pre-existing adapter-private mapping-table pattern
  `meteoswiss_open_data_reanalysis.py` uses (not the not-yet-built seam), so it is consistent with
  today's convention but does not reduce F1's risk — worth the owner's attention before a THIRD
  source (e.g. IMERG/M-A5b) is added.
  Also: `ExactExtractGridExtractor.extract` (`preprocessing/exact_extract_grid_extractor.py`)
  **overwrites** the CRS (`.rio.write_crs`) instead of reading it, so a non-4326 grid is silently
  mis-georeferenced; and `adapters/__init__.py` is empty — there is no registry to extend.
  ⚠️ **Plan 809 T2 — reanalysis extraction passes valid_times as bands.** `ExactExtractGridExtractor`
  hands exactextract up to `band_chunk` (default 31) valid_times per call as one
  `(valid_time, latitude, longitude)` array, once per parameter and member (exactextract takes one
  non-spatial dim, so the member loop stays outside). Must not change: `ops=["mean"]` (area
  weighted), row order (parameter, member, valid_time), result equal to the per-slice path.
  exactextract 0.3.0 names the result columns `band_N_mean` for several bands but plain `mean` for one,
  so the result is read by POSITION; it also selects each band by label, so the call is given
  integer positions as `valid_time` (tz-aware/duplicate times fail otherwise). Verify:
  `tests/unit/preprocessing/test_exact_extract_grid_extractor.py` (per-slice oracle, exact equality).
- **Forecast cycle / assignment selection** — cycle phase sequence, assignment
  resolution / priority / fallback, STATION vs GROUP dispatch, combination modes,
  alerting / persistence attach points.
- **Persistence / API write path** — store write methods, transaction / commit
  scoping, optimistic locking, idempotency, the JSONB / PostGIS boundary,
  StoreError classification, access-token auth enforcement (Plan 147 Slice C) +
  the removed (501) API mutation.
- **Prefect / Docker / deployment** — deployment registration, work-pool topology,
  Docker build / compose / Caddy topology, entrypoint, DB migration sequencing,
  the VERSION deploy convention, the Mac-mini launchd host.
- **Training / hindcast / skill** — the offline model lifecycle: training-data
  assembly, model training + artifact creation / registration / promotion, hindcast
  generation, skill computation, retraining / recomputation.
- **Alerting / alert-state** — ensemble/observation threshold checking, the
  danger-level model, the Alert lifecycle (raise / acknowledge / resolve), dedup /
  auto-resolve semantics, and the (unimplemented) notification boundary.
- **LINDAS / BAFU observation ingest** — the shared rate limiter, the two LINDAS
  caller adapters, per-station fetch-failure reporting, and the two LINDAS-caller
  cron schedules.
- **Observation QC threshold configuration** — base TOML declarations, registry
  resolution, scheduled ingest and the read-only edit-time validator.

---

### Touchpoint map: Observation QC threshold configuration

- `services/qc.py::_apply_spike` requires a strict local extremum before either
  magnitude threshold. Monotonic/tied readings are judged without a spike flag;
  duplicate-time, missing or cross-segment neighbour context cannot establish a
  temporal spike. Relative mode with a zero previous value remains unevaluable.
  Historical false flags need selective audited repair, not a blanket QC reset.
  See `docs/plans/2026-11-24-spike-qc-correction.md` before scheduling model reruns.

- Generic private-deployment entry: `docs/deployment-quickstart.md` and
  `docs/deployment/profiles.md`. `tools/deployment_profile.py` consumes the shared
  typed evaluation and adds bounded render-only Compose evidence. There is no
  built-in manifest catalogue or path-based validation exemption; neutral defaults
  are name-allowlisted and values come from existing typed readers. It must not
  start services, read credential files or silently drop pending checks. Test
  exact CLI forms and safe failures in `tests/unit/tools/test_deployment_profile.py`.
  `cli/register_deployments.py::build_deployment_specs(environment)` is the pure
  schedule source; retain ambient behavior for runtime registration callers.
  Complete offline coverage is limited to the stored-data forecast/backup path
  documented in the profile reference. Compare a separately rendered standard
  recipe, including backup and shared-storage identity; never clear an unrelated
  pending obligation. Keep live station/model state and registered job overrides
  unverified. `config/weather_forecast.py` and `config/cors.py` share pure runtime
  parsing without API startup, client construction or credential lookup; preserve
  runtime-loader parity and test the actual CLI with real Compose rendering.

- Agency-profile offline evaluation uses the same merge traversal with optional
  provenance and an explicitly injected interpolation environment. Pure
  `parse_onboarding_config`, `parse_qc_rules` and `parse_forecast_qc_rules` are shared
  with their runtime loaders. Preserve QC overlay prohibitions and default parity;
  test `tests/unit/config/test_overlay.py` and `test_deployment_profile.py` alongside
  the reader tests. Safe preview must not invoke the DB-backed onboarding validator.

- Read `config/onboarding.py::load_onboarding_config`,
  `config/_overlay.py::load_merged_toml`,
  `services/station_qc_overrides.py::resolve_station_qc_overrides` and
  `resolve_configured_station_qc` (Plan 402 T1 — the shared resolution
  `flows/ingest_observations.py::_configured_station_qc` and
  `GET /api/v1/qc/rules?station_id=` (`api/routes/api_review.py`) both call;
  ingest alone still owns the two `ingest.qc_threshold_*` log events and the
  pipeline-health record) and `scripts/onboard.py::_validate_config` together.
- Required block `tenant_code` scopes station lookup. Network-specific rules
  resolve before station thresholds merge. Overlay blocks and pending-network
  settings are rejected; ordinary onboarding tenant overlays remain allowed.
- `services/onboarding.py` still passes `overrides=[]`. Scheduled DHM ingest
  delivers water level only; Plan 268 owns full-series QC on delivered discharge.
  Database persistence and change history for observation QC thresholds remain
  unowned v1 work.
- The reader (`/qc/rules?station_id=`) mirrors scheduled ingest only: a block
  ingest rejects or does not apply is absent from the response, exactly as it
  is absent from ingest's own effect — never a second, divergent resolution.
- Verify parser, resolver, ingest-flow, route and validator tests, including
  the no-declaration Swiss QC baseline and no-write validation path.

---

### Touchpoint map: ForecastInterface / model execution

**Declared operational grids:** model-scoped preparation creates V2 weather
requests and grid-bound fingerprints; horizon negotiation and refresh revalidate
complete physical periods before accepting a candidate handoff. Station/group
assembly preserves the grid, excludes incompatible stored discharge and emits the
declared missing-Q calendar. Keep `test_radiation_weather_prepare.py`,
`test_operational_weather_horizon.py`, `test_operational_period_inputs.py` and
`test_weather_period_pipeline.py` together with the legacy selected-weather cycle
tests. Output-period storage and live model activation are separate gates.

**CMAL static-encoder registration:** `cmal_nepal_static_encoder` binds the exact
supplied YAML through `AquacastShim`; it does not change FI translation or the
live `cmal_small` model. Keep the config digest, wheel packaging, entry point,
365-day history, separate net thermal/solar radiation requirements and disabled
alert eligibility covered. Run the real-extra shim tests as well as the base
translation tests. Discovery is not input qualification or artifact activation;
see `operations/model-onboarding.md` and the bounded registration plan.

**Daily group result boundary:** FI ensembles have no SAP3 model identity. Bind
missing IDs from the group assignment before QC and reject present mismatches;
never relax daily output integrity. `GroupInputGate.assess_group_inputs` is an
optional SAP3-only capability returning `types/group_input.py` issues. It preserves
pre-predict NaN exclusions through model failure and all-excluded batches without
changing FI `predict` or native `GroupForecastModel.predict_batch`. Run
`test_run_group_forecast.py`, the adapter NaN-gate tests, and
`tests/integration/store/test_daily_forecast_fi_boundary.py` for changes here.

**Plan 399 — warm-start retrain crosses this boundary.** `ForecastInterfaceAdapter` gained
`retrain()` and a `supports_warm_start` property. ⛔ **Never decide warm-start support with a
structural `isinstance` on the adapter**: it has no `__getattr__` passthrough and defines
`retrain` unconditionally, so such a check is `True` for EVERY FI model — including one whose
inner model cannot retrain — and the refusal SAP3 owes (Plan 399 D2) would never fire for the
only case it exists for. Ask `services/training.py::supports_warm_start()`, which reads the
INNER model through the adapter's proxy — the same precedent as the adapter's `config_hash`
property, which exists for exactly this reason. ⚠️ **Plan 405 T2 added a third such proxy,
`config_path`**, for the same structural reason: no passthrough means an unproxied attribute
reads as `None` for every FI model, which had warm-start provenance recording a NULL config
path indefinitely. *Neither `config_hash` nor `config_path` is part of the FI protocol — both
are SAP3-side conventions.* ⚠️ The shim also defines `retrain`
unconditionally, so the adapter's `isinstance(self._model, FIRetrainableModel)` backstop does
NOT catch an aquacast model whose inner model lacks it; the service-layer refusal is what
holds. Touch `adapters/forecast_interface.py`'s retrain/`supports_warm_start` and re-run
`tests/unit/services/test_training.py` + `tests/unit/flows/test_train_models.py`.

⚠️ **The fine-tuning strategy allowlist lives on the shim class (`AquacastShim.FINETUNE_STRATEGIES`),
never in the vendored yaml.** `config_hash` is the SHA-256 of the yaml's bytes and a retrain refuses a
donor whose recorded hash differs, so any yaml edit invalidates every imported donor. Operator
procedure: `docs/runbooks/model-fine-tuning.md`.
`AquacastShim.DATA_NUM_WORKERS` (default 0) forces the training data loaders in-process for the same reason: the yaml
asks for 4 worker processes and aquacast's collate cannot be pickled under Python 3.14's `forkserver` start method.

**Aquacast area-conversion failures:** `models/aquacast/_shim.py` owns both unit
conversion and its FI member outcomes. Predict/hindcast translate usable stations
once, retain inner total failures, and add explicit no-data `FAILURE` entries with
`DATA_AVAILABILITY` for excluded members. Outbound area errors affect only the
variable requiring conversion. Training/retraining remain strict and never silently
train on a reduced station set. Other configuration/programming errors propagate.

**Sub-daily shim (Plan 805 A3, `cmal_global_subdaily_pt`, evaluation only).**
`CmalGlobalSubdailyPT` (`NO_EVENT_INFORMATION`, `SUB_DAILY = True`) is the only shim
that lifts the Plan 181 D1 non-daily refusal; every other class still refuses a
non-daily step. Units are per branch step: aquacast declares discharge/precipitation
as `mm` per model step on the 3-hourly branch and `mm/day` on the daily one, so
discharge converts with `step` (`_units.mm_per_step_to_m3_per_s`; 3 h is
`area / 10.8`, a day stays bit-identical to the daily functions) and the shim reads
EVERY `station.dynamic` step. The shim declares `ensemble_mode = ENSEMBLE` on the
future legs of BOTH branches and quantiles as the only representation. **Where the
21 members are split:** in the shim, not in `services/ensemble_fanout.py` (the fan-out
runs only on the station path and only over the primary `future_dynamic`; this model is
GROUP-scoped). Future series arrive member-suffixed (`precipitation_0..20`, the daily
leg too, as M3 fed each member its own daily future); a bare column is shared by every
member. Each member becomes a pseudo-station `<gauge>|<member>` of ONE inner call, the
inner is asked for M3's 99 dense levels (`INFERENCE_QUANTILE_LEVELS`, held in code so
the yaml bytes and `config_hash` stay the checkpoint's), and the members are pooled
equal-weight (`np.quantile` over the member x level points, the same computation as
`scripts/m3_core.pool_member_quantiles`) into the seven levels
`{0.05, 0.1, 0.25, 0.5, 0.75, 0.9, 0.95}` in m3/s. A station with ragged member sets, a
member the model did not answer, or a bad area gets a `FAILURE` entry
(`DATA_AVAILABILITY`), never a pooling over fewer members; a non-finite pooled quantile (any member) likewise; no usable station is a
returned `ModelFailure`. `train`/`retrain` raise `UnsupportedModelRequirementError` (Plan 806). ⚠️ The adapter does NOT yet deliver member-suffixed columns
for a GROUP model (`_frame_with_column` wants the bare name) and FI does not define the
`ensemble_mode = ENSEMBLE` data layout: the delivery side belongs to A4/A5. ⚠️ The
packaged `cmal_global_subdaily_pt.yaml` is the checkpoint's own `config.yaml`, byte for byte
(SHA-256 `1c5a5ff2...dc25`, copied from the frozen M3 model dir); the import's
`expected_config_hash` is that digest. Never edit it (the hash would change).
Run `tests/unit/models/test_aquacast_{subdaily_shim,shim,shim_translation,units}.py`
(the `TestCmalGlobalSubdailyPT` class needs the `aquacast` extra).

FI time-grid declarations survive shim conversion: preserve each requirement's
anchor and the delivered ModelInputs grid, including when invalid-area members
are removed. Unit conversion must not change period starts or lose their meaning.
Test train/retrain/predict/hindcast at the shim boundary. This preservation does
not establish operational assembly, artifact compatibility or live cutover.

The supported locked daily CMAL path has one served cadence/horizon/offset per
target, including relaxed horizons and batch hindcasts. Failed inbound members use
that target's unambiguous returned metadata, canonical units, and no sibling flags
or data. Each injected failure owns its metadata copy. This is nominal
failed-product metadata, not invented prediction rows. Inbound exclusion emits
`aquacast.station_excluded` with station key, model name and the safe reason
`invalid_catchment_area`; it never logs the area value or exception text.
Missing targets, incompatible units or inconsistent same-target timing raise
`ModelOutputError`: the shim cannot represent that unsupported result faithfully.
This is an Aquacast-specific invariant, not a restriction on valid FI outputs in
general. Existing outbound no-data failures retain their own timing and flags.
Run all three `tests/unit/models/test_aquacast_{shim,shim_translation,units}.py`
modules (the construction suite requires the `aquacast` extra). These local contracts
do not establish Nepal forecast delivery, activation, or scientific validity.

Use this map when a task touches ForecastInterface behavior, model adapters,
model data requirements, operational input assembly, time-series preprocessing,
prediction input assembly, model execution, or ModelFailure semantics. For
forecast-cycle control flow — phase sequence, assignment resolution, STATION/GROUP
dispatch — see the **Forecast cycle / assignment selection** map below.

Before planning or implementation, inspect the relevant touchpoints below and
include them in the task context packet.

**Common touch triggers:**

- ForecastInterface Protocol or adapter behavior
- model `data_requirements` (SAP3 `ModelDataRequirements` / FI `InputRequirement`)
- `ModelFailure` / `ModelOutputError` behavior
- prediction input assembly
- operational input assembly / source fetch
- time-series preprocessing (resampling / aggregation / windowing)
- requirement-superset construction
- NWP coverage / input-quality gating
- model discovery / registry wrapping (`adapt_if_fi`)
- model assignment / selection
- forecast cycle orchestration
- output shape or persistence behavior
- tests that exercise model execution or forecast cycle behavior

**Upstream inputs to inspect:**

- model assignment and priority selection
- station / forecast-cycle configuration
- weather / hydrological input availability
- data-requirement construction and overrides
- persisted model artifacts and model metadata

**Core implementation touchpoints:**

- ForecastInterface definition and adapters
- model discovery / registry wrapping — FI entry-point models wrapped via
  `adapt_if_fi()` in `discover_models()` so all callers get SAP3-compatible models
- Plan 312: `discover_models()` wraps FI models with **no** `station_code_resolver`,
  which a GROUP-scoped FI model needs for input conversion and `predict_batch`
  (`_require_resolver`). `run_forecast_cycle_flow` therefore attaches one —
  `_with_group_station_code_resolvers`, immediately AFTER the `if models is None:`
  discovery branch, so caller-supplied models are covered too. The guard tests
  **resolver absence** (`ForecastInterfaceAdapter.station_code_resolver`, a
  read-only accessor) and never overrides an existing one; the builder is shared
  with onboarding as `services/model_registry.py::build_station_code_resolver`.
  ⚠️ `services/run_group_forecast.py` CATCHES a resolver failure and returns `{}`,
  so the cycle completes normally and stores nothing — never take "the cycle
  passed" as evidence here; check `run_group_forecast.predict_batch_failed` and
  the persisted rows
- Plan 312 (review fold): wrapping a **raw** FI model to attach that resolver
  would DROP its own `model_tier` / `alert_eligibility` / `static_naming` —
  `ForecastInterfaceAdapter` has no `__getattr__` passthrough, which is why
  `discover_models()` copies them at wrap time. Any new site that wraps a model
  outside discovery must call `carry_model_classification`
  (`services/model_registry.py`), whose gate is an `_UNDECLARED` **sentinel**, not
  `is not None`: `declared_static_naming` treats an ABSENT declaration as a
  legitimate `NATIVE` default but one declared as `None` as malformed, and a
  `None`-skipping copy silently turns the second back into the first
- Plan 156 / Plan 805 A2a: `_project_requirements` accepts an `InputRequirement`
  declaring non-empty `future_known` in several `time_step` branches. The
  FINEST future-forced step is the primary branch and is all that
  `ModelDataRequirements` describes (one step, one `time_grid`, one lookback and
  horizon, exactly as a single-branch model with that primary would); every
  other branch is projected into a frozen `BranchRequirement`
  (`types/model.py`) on `ForecastInterfaceAdapter.secondary_branches`, read
  through `secondary_branches_of(model)` (empty for native and single-branch
  models). Unit / aggregation / `max_nan` conflicts are checked per branch,
  never across: `declared_units()`, `max_nan_tolerances()` and the other
  flattened accessors cover the primary branch only, `_iter_dynamic_specs`
  skips secondary branches. The shape with ONE future-forced branch plus
  past-only branches keeps the old flattened single projection (no secondary
  branches). Still `UnsupportedModelRequirementError` (registry skip, never
  `ConfigurationError`): multi-spatial input and a secondary branch whose
  spatial input differs from the primary. `supported_time_steps` is the
  primary step only. DELIVERY of every branch is Plan 805 A2b (below).
  Consumers: `lookback_days_for` (`services/station_readiness.py`) takes the max
  with each secondary branch; `plan_group_assignment`
  (`services/group_model_assignment.py`) refuses a time step that is not the
  primary step for a model with secondary branches (the assign CLI passes
  `primary_time_steps` from the discovered model)
- Plan 151 T2 (D4, `adapters/forecast_interface.py::_assert_single_future_known_product`,
  called from `_project_requirements` per branch): a SEPARATE, per-branch
  construction-time guard — exactly ONE non-empty `future_known` product per
  branch, and exactly ONE `ensemble_mode` across that product's variables —
  same `UnsupportedModelRequirementError` / registry-skip treatment as the
  Plan 156 guard above. `past_known` products are NOT counted. Two new public
  per-time-step accessors on `ForecastInterfaceAdapter`,
  `future_feature_horizons(time_step)` / `future_feature_modes(time_step)`,
  expose the SELECTED branch's per-feature future horizons/modes without the
  `_project_requirements` max-collapse — consumed by
  `services/track_projection.py` (Plan 151 T3), with no other caller yet
  (T8 wires the per-track path in a later run)
- Plan 805 A2b (multi-branch delivery): `predict`/`predict_batch` deliver the
  primary branch plus every `secondary_branches` entry
  (`StationInputs.dynamic = {step: ...}`, `_secondary_spatial_inputs`), from
  `secondary_dynamic: tuple[BranchFrames, ...]` on `StationInputData` /
  `GroupModelInputs` (default `()`; single-branch models are untouched, no
  training-data field — Plan 806). `_secondary_branch_problem` is the
  pre-`predict` check per secondary branch: absent frames
  (`INPUTS_UNAVAILABLE`), stamps off the branch grid (`CADENCE_MISMATCH`),
  `max_nan` over the branch's own declared window (`NAN_TOLERANCE_EXCEEDED`),
  a declared variable with no column or no rows (`INPUTS_UNAVAILABLE`; station
  evidence omits an unservable branch instead of raising). `secondary_dynamic`
  rejects duplicate `time_step`s at construction; stacking skips stations with
  no rows in a frame.
  In `predict()` it is returned as FI `ModelFailure` and translated to
  `ModelPredictionFailure` (never a bare exception, the model is not called);
  in `assess_group_inputs` it excludes that member only (so
  `evidence_inputs` skips it too). Sites that must carry the field:
  `GroupModelInputs.for_station`, `_select_group_members` and
  `_stack_secondary_frames` (`services/run_group_forecast.py`); the hindcast,
  onboarding-smoke and `stack_model_inputs` constructors keep the empty
  default. Onboarding compatibility (`validate_compatibility_for_unit`) checks
  secondary-branch units and features. `train`/`retrain`/`hindcast_batch` still
  refuse any multi-branch model (Plan 806). A past-only branch beside ONE
  future-forced branch stays undeliverable (below).
- Plan 805 A2c (member-column delivery): a future-known variable reaches FI
  as its `name_<k>` member columns when the frame has any (they win over a
  bare `name`, as in `ensemble_fanout._slice_member`), else as the bare
  column (daily path unchanged, the pinned missing-column `ConfigurationError`
  stays for non-ENSEMBLE variables). Resolution is by frame content in
  `_future_columns` (reuses `nwp_coverage.col_matches_feature`); sites:
  `_future_frame`, `_future_input_series`/`_input_series_from_frame`,
  `_slice_to_future_steps` (drops a row only when ALL members are null), the
  `max_nan` gate (worst member, not the sum, under the unchanged key
  `future_known.<name>`), `_missing_branch_columns` (`name` or `name_k`) and
  the `_unavailable_ensemble_inputs` pre-check in `_member_problem` (an
  ENSEMBLE variable with neither column is `INPUTS_UNAVAILABLE`, never a
  raise). The adapter delivers whatever members exist; "21" is A4b's check.
  The past leg is untouched. The `name_k` layout is a SAP3 convention pending
  FI issue #2 (the FI does not define it); the aquacast shim's
  `_split_members` reads it (`test_forecast_interface_adapter_members.py`).
- Plan 156 (follow-up): the accepted one-future-forced-plus-past-only shape is
  only constructible, not deliverable — `_station_inputs_from_frames`
  (predict/train time) raises `UnsupportedModelRequirementError` via
  `_assert_deliverable_dynamic_branches()` if the `InputRequirement`
  declares a branch with no frames of its own, rather than silently omitting
  that branch's variables from `ModelInputs`. Every
  `next(iter(supported_time_steps))` call site (native + FI-adapted models)
  goes through `resolve_single_supported_time_step()`
  (`services/model_onboarding.py`), which requires exactly one element and
  raises `ConfigurationError` naming the ambiguous set otherwise
- operational input assembly
- forecast cycle orchestration
- model execution call sites
- error/failure handling around prediction
- output normalization before persistence

**Downstream consumers to inspect when behavior changes:**

- forecast persistence / API write path (write-side contracts: see the
  **Persistence / API write path** map)
- dashboard or API readers if output schema changes
- logs / operational observability
- alerting or quality gates that depend on model success/failure
- tests and fixtures that assume current output shape or failure behavior

**Provisional daily discharge calendars:** only opted-in, accepted-rating-lineage,
discharge-only daily frames for `GroupInputGate` models gain interior NaN rows.
`operational_inputs.py` preserves delivered edges and finite values; malformed UTC
calendars use the cadence-skip channel. Ungated and ordinary paths are unchanged.
The FI gate still counts the entire delivered column, including Q7/P30 gaps outside
the target's eventual seven-step selection; forcing-only `declared_lookbacks` is
not a target-window contract. `run_group_forecast.py` reports finite-aware
OBSERVATION coverage over the assembly window (missing assembly cells, including
normalized interior omissions, versus undelivered edge slots), using `forcing_recent_steps` for DEGRADED recent gaps and
PARTIAL older gaps. This quality label never admits a refused member or invents
source lineage. Run `test_native_rating_assembly.py`, normal group tests and FI
NaN-gate tests; preserve real-checkpoint no-network edge proof outside Git.

For a completely absent daily discharge history on the opted-in rating route,
the assembler supplies missing calendar slots to gated models; FI still decides
admission. No consumed rating days means no rating lineage. Group outputs then
use STANDARD, with an observation warning for all-missing discharge. The cycle
routes these successes and QC rejections to ordinary stores built by `_db.py`;
actual rating consumers retain their purpose-scoped stores. Preserve store/SQL
guards and verify mixed output/rejection routing in
`test_selected_weather_native_rating.py`.

**Operational inputs / time-series preprocessing**

How raw source data becomes prediction inputs, *before* the model boundary above.
Inspect on tasks touching source fetch, input assembly, resampling / aggregation,
windowing, requirement-superset construction, or the NWP coverage / input-quality
gates.

- stored Recap history selection: `DeploymentConfig.reanalysis_source`,
  `select_reanalysis_source`, `StoreBackedReanalysisSource.source_mapping`,
  `GATEWAY_HISTORY_SOURCE` and `RecapGatewayReanalysisAdapter` must agree.
  `recap_era5_land` maps only `era5_land`; unmapped REANALYSIS bindings pass
  through. Preserve the Swiss default and literal hybrid weather-history API.
  Verify factory/config tests, native operational assembly and persisted
  `test_recap_history_selection`; activation limits are in the Recap runbook.
- input assembly: `assemble_station_operational_inputs` /
  `assemble_group_operational_inputs` build four channels — past_targets,
  past_dynamic (reanalysis, **plus a stored-NWP tail on the operational route** — see
  the no-imputation contract below), future_dynamic (NWP), static — plus warm-up state
- hindcast reimplements assembly independently (`_assemble_hindcast_inputs`): never
  calls `assemble_*_operational_inputs`, derives from one model's
  `data_requirements` (not `build_superset_requirements`), and has its own
  issue-time conventions — diff it separately on any assembly / issue-time /
  requirements change. **Plan 228 (P1) fix**: it DOES now call
  `resample_to_time_step` (+ `validate_time_step_cadence`, a hard backstop) on
  `past_targets` before delivery — a model's `lookback_steps` count of rows must
  span its declared `time_step`, exactly as the operational path already
  delivered. **Plan 239 T1 (2026-09-07): `past_dynamic` is resampled too**, in
  all four assemblers (`operational_inputs.py`, `track_assembly.py`,
  `hindcast.py`, `training_data.py`), to the model's declared step and its own
  declared per-variable aggregation. The earlier text here said `past_dynamic`
  was legitimately left unresampled; that was the defect, not an exemption —
  a daily model read hourly forcing, and a model could be TRAINED at one
  resolution and RUN at another. `future_dynamic` was already resampled on the
  operational and training paths, so the two halves of one frame could arrive
  at different resolutions. **Plan 228 D4**: the fetch bounds feeding that resample are
  `aligned_lookback_bounds` (`services/training_data.py`) — ALIGNED to
  UTC-calendar `time_step` boundaries and EXTENDED so `lookback_steps` buckets
  are all COMPLETE, never a naive `issue_time - lookback_steps * time_step`
  window (which has a partial bucket at both ends whenever `issue_time` isn't
  itself a boundary, e.g. a 06:00 UTC cycle). A short-lived intermediate
  version instead phase-aligned buckets to `issue_time` itself (an `anchor`
  parameter on `resample_to_time_step`); D4 retracted that — it made hindcast
  consume rolling windows while training consumes UTC calendar days, and it
  aligned to `valid_time`, which Plan 226 exists to correct. `resample_to_
  time_step` has no `anchor` parameter any more; every path buckets onto the
  same UTC-calendar grid, full stop. **Plan 805 A4a**: sub-daily input assembly
  uses the pure helpers in `services/subdaily_resample.py`, NOT `resample_to_time_step`
  (which sums a partial bucket and has no phase): `complete_bucket_resample` (SUM needs every
  native slot, MEAN its stated minimum, else the bucket is absent; buckets on a `TimeGrid`
  phase; `CET_DAY_GRID` = fixed UTC+1 day, boundary 23:00 UTC), `end_to_start` (the single
  end-stamp to start-stamp conversion) and `stitch_past_leg` (freshest earlier ICON control
  cycle, leads 1 h to 12 h, lead 0 excluded because `tp` is de-accumulated). Logic is copied
  from `scripts/m3_core.py`, which stays untouched. A CET day is stamped at its bucket START
  (D-1 23:00 UTC), whereas the M3 script and aquacast label it `D 00:00 UTC`: A4b relabels
  explicitly. `stitch_past_leg` always returns typed `precipitation`/`temperature` columns
  (empty when nothing is covered), so a gap chains into an empty frame, never a raise.
  `tests/unit/services/test_subdaily_resample.py` checks value equality against the script. Validation is additionally scoped to the
  MODEL's own declared `lookback_steps` (`declared_lookback_steps`), trimmed
  from the tail — not the runner's much larger fetch window (`lookback_steps`,
  default 720) — so a stale bucket far outside what a model's `.tail(n)`
  actually reads no longer suppresses the hindcast step (Plan 228 per-run
  scope, ALSO FIX #1)
- sources: observation store, reanalysis (`HybridForcingSource`), NWP store +
  `GridExtractor` (basin-average, runs at flow level), basin store, model-state store
- ICON basin means (`preprocessing/mesh_basin_extractor.py::MeshBasinExtractor`, Plan 809):
  one stations-by-cells indicator matrix applied per slab of valid_times (`slab_steps`,
  default 8), float64 sum and count, unweighted mean over finite cells. Must not change:
  the mean is unweighted over cell centres inside the outline with NaN skipped, NaN where
  a station has no finite cell; a member is dropped only when it is NaN in EVERY parameter
  and at EVERY valid_time; every out-of-extent station is raised once in one
  `ExtractionError`; rows ordered (parameter, member, valid_time); `extraction.started` /
  `extraction.completed` / `extraction.station_skipped` / `extraction.member_skipped` events
  and fields. Never write into the input grid (it is the shared lazy cube). Verify:
  `tests/unit/preprocessing/test_mesh_basin_extractor.py` (float64 per-station oracle, slab
  bound, mutation-checked)
- weather-source binding lookup goes through the role-scoped `StationStore` accessors
  (Plan 115a) — `fetch_forecast_binding` (exactly one FORECAST binding, else
  `ConfigurationError`) and `fetch_reanalysis_bindings` (0..n REANALYSIS bindings, no
  `status` filter); `fetch_weather_sources` (all bindings, unfiltered by role) is
  display-only, not for routing
- MeteoSwiss REANALYSIS bindings (Plan 115b2) are written by TWO paths that must
  stay in agreement: `bind_meteoswiss_reanalysis_fleet` (one-shot, existing fleet —
  `scripts/backfill_meteoswiss_history.py`) and station onboarding's Step 4c
  (`services/onboarding.py`, new stations). Eligibility for the MeteoSwiss
  binding is `eligible_meteoswiss_configs` (§3D — valid basin polygon only); a
  binding write with no matching backfill rows leaves a station forcing-less (the
  bug class Plan 115b2 exists to end) — see the onboarding Step 8 hold-out gate.
  Step 4b (`services/onboarding.py`) still stores CAMELS-CH `historical_forcing`
  rows (validation reference + audit trail, Plan 115b3) but — since Plan 115b5
  retired the `camels-ch`/POINT weather binding (migration `0033`) — MUST NOT
  write a `camels-ch` `station_weather_sources` row; only the non-weather
  `icon_ch2_eps`/BASIN_AVERAGE forecast binding is written alongside it
- ERA5-Land REANALYSIS bindings (Plan 183, sloth-dynamic store) mirror the same
  bind-then-backfill shape via a SEPARATE one-shot entrypoint —
  `bind_era5_land_reanalysis_fleet` / `run_era5_land_backfill`
  (`services/era5_land_backfill.py`), driven by
  `scripts/backfill_era5_land_history.py` (fixer round, Plan 183: the T4
  `reanalysis_source="era5_land"` reader mode has no effect until this backfill
  has populated `historical_forcing` under `ForcingSource.ERA5_LAND` — selecting
  the mode alone does not write anything). Deliberately NOT wired into station
  onboarding's Step 4c — see `services/era5_land_backfill.py`'s module docstring.
- preprocessing: `resample_to_time_step` (precip SUM, temp/discharge MEAN,
  `swe`/`snow_depth` MEAN, `snowmelt` SUM — Plan 145 D2 canonical snow keys in
  `_V0_AGGREGATION_FALLBACK`), NWP hourly→daily + issue-time filter + horizon
  cap, lookback wide-pivot, `ensure_utc`
- the cycle assembles a **superset** (`build_superset_requirements`); each model
  slices it
- gates: `assess_future_coverage` (horizon truncation), `assess_input_quality`
  (degraded / partial input flags)
- Plan 316 T2 / Plan 272 D5: the model-input read and the freshness probe in BOTH
  assemblers (`operational_inputs.py`, `track_assembly.py`) ask for
  `MODEL_INPUT_QC_STATUSES` = `{QC_PASSED, QC_UNCHECKED}`. The coverage verdict is
  classified from the MODEL-INPUT rows only (the probe must not degrade by itself),
  rides `OperationalInputMetadata` / `ReadyContext` → `ModelRunContext`, and becomes a
  `DEGRADED`/`OBSERVATION` `InputQualityFlag`. ⛔ Every other observation read still
  excludes `QC_UNCHECKED`; the whole inventory is asserted in
  `tests/unit/services/test_unchecked_observation_policy.py` — a NEW consumer that
  forgets the split fails that test.
  The inventory also names the smoke CLI's bounded diagnostic read: it inspects
  every loaded fixture row and rejects any non-`QC_PASSED` status or QC flag.
  Filtering to passing rows would hide bad rows. This diagnostic does not widen
  the operational consumer policy.
- Plan 145 D3.2d: an empty future-NWP read (`weather_forecast_store.fetch_weather_forecasts`
  returns nothing while `reqs.future_dynamic_features` is non-empty) does
  **NOT** return `None` from `assemble_station_operational_inputs` — it logs
  `operational_inputs.no_nwp` and continues with an empty `future_dynamic`
  frame. This is a GENERAL fix (not snow-specific): it also repairs the
  identical IFS-absent station-wide skip. The per-model `assess_future_coverage`
  gate (run downstream, per-model, on the MODEL's own `future_dynamic_features`
  — never this station-superset `reqs`) is what suppresses the NWP-fed model;
  a non-NWP fallback assigned to the same station still forecasts.

**Contracts that must not change silently:**

- FI model anticipated failures return `ModelFailure` (never raised from inside
  the model); the SAP3 adapter surfaces the pre-`predict` `max_nan` gate and total
  FI failure as `ModelOutputError` at the adapter/orchestration boundary
- **one unsupported model must never darken the registry** (Plan 156): an
  unsupported-but-legal `InputRequirement` (e.g. multi-spatial input) raises
  `UnsupportedModelRequirementError`, NOT `ConfigurationError` —
  `discover_models()` re-raises `ConfigurationError` for every entry point,
  so a future FI-boundary check that reuses `ConfigurationError` for a
  per-model-rejectable condition reintroduces a registry-wide blackout
- data requirements must match what input assembly actually provides
- output shape and station / issue-time identity remain stable
- assignment priority and fallback semantics remain explicit
- **no imputation** — missing operational-input VALUES are gated (`max_nan`), never
  imputed / interpolated / filled. **A null row on the regular grid is not imputation (Plan 810):**
  the daily station cycle keeps a missing past-target day as an explicit null row
  (`PastTargetGaps.KEEP_NULL`, `reindex_to_expected_buckets`) so each model decides —
  nothing is carried forward; the FI adapter judges and delivers only each model's own
  declared target lookback at PREDICT time (`_within_declared_target_lookback`; train and
  retrain keep the full series); `persistence_fallback` uses its newest value only up to
  `PERSISTENCE_MAX_STALE_STEPS` (3) trailing missing days and widens its spread by the age;
  `linear_regression_daily` refuses any null lag; `nwp_rainfall_runoff` declares
  `max_nan=1` on its unread target; gaps are labelled `OBSERVATION` by value
  (`past_forcing_flags(category=OBSERVATION)`, daily cycle only; the default FORCING category
  keeps the row-presence test unchanged), never a station failure. **Plan 261 narrows this, it does not retire it:** the
  operational past-forcing leg is EXTENDED at its tail with real stored NWP values
  (`fill_past_forcing_tail`, operational assemblers only, in memory, nothing persisted,
  interior holes untouched, only for `precipitation` / `temperature`
  (`_FILLABLE_PARAMETERS` — Nepal's snow reaches the same store with `member_id=None`,
  which is also how a deterministic control run is marked), and only for NWP sources
  whose native cadence is DECLARED — `icon_ch2_eps` today; `ifs_ecmwf` is lead-dependent
  and deliberately not declared, so Nepal is unaffected on both counts). Nothing is
  interpolated, synthesised or carried forward: every value is a stored NWP value that
  was actually issued. 🪤 Be precise about what a filled bucket IS, because the loose
  reading invites exactly the interior-filling this contract still forbids — it is the
  native grid AGGREGATED to the model step (the same resampling reanalysis buckets get,
  and only when the step's full native complement is present), and consecutive steps may
  come from DIFFERENT cycles, since the source is the freshest covering cycle per step.
  So it is neither one issued forecast nor a derived estimate. `max_nan` still gates
  values exactly as before. Training and hindcast are unchanged and cannot reach the fill
  (`tests/unit/services/test_forecast_fill_does_not_reach_history.py`)
- `resample_to_time_step` is shared across **operational, training, AND
  hindcast** `past_targets` assembly (Plan 228 P1 — hindcast used to build
  `past_targets` from raw, unresampled rows; fixed) — a change there hits all
  three. Hindcast's `past_dynamic`/`future_dynamic` assembly stays its own,
  unresampled, independent code path (see the preprocessing bullet above)
- `HybridForcingSource` `priority` order decides which source's forcing wins per
  `(station, valid_time, parameter)` — reordering it silently changes model inputs
- Plan 146 D4: `swe`/`snow_depth`/`snowmelt` are wired into `_PRIORITY_CHAINS`
  **and** `DEFAULT_PARAMETERS` in `hybrid_reanalysis_factories.py` — both are
  required (not just the priority-chain entry) because every real
  construction-time caller (training/hindcast/live + 6 more) relies on the
  `DEFAULT_PARAMETERS` fallback to decide which `PerSourceStoreReader`s get
  built at all. A stored `recap_snow_reanalysis` row (Plan 146's dedicated
  `ingest-recap-reanalysis` flow, not this map's ingest section) is otherwise
  never selected even though it exists in the store.
- repo-specific Task Exit Gate still applies before PR approval

**Suggested verification:**

- focused tests around the changed adapter or input-assembly path
- forecast-cycle test covering assignment → input assembly → model execution
- regression test for `ModelFailure` behavior when expected data is missing
- regression test that missing operational data is *gated, not filled* (assert
  `max_nan`, not imputation) — scoped to VALUES; the Plan 261 tail extension is the
  one sanctioned exception, and its own guards live in
  `tests/unit/services/test_past_forcing_tail_fill.py`
- daily observation-gap tolerance (Plan 810): `tests/unit/models/test_daily_gap_outcomes.py` (the
  five-model outcome table), `test_operational_inputs.py::TestKeepNullPastTargetGaps`,
  `test_forecast_interface_adapter_nan_gate.py::TestPredictJudgesAndDeliversOnlyTheDeclaredTargetLookback`,
  `test_run_forecast_cycle_observation_gaps.py`
- `assess_input_quality` coverage (`test_input_quality.py`) when changing staleness /
  degraded-input thresholds or `OperationalInputMetadata` fields
- `test_unchecked_observation_policy.py` when changing ANY
  `ObservationStore.fetch_observations` call site — it holds the D5 read inventory
- log/observability assertion if changing operational warnings
- full Task Exit Gate for implementation PRs

**Context packet reminder:**

When this map applies, the context packet should name:

- which touch trigger applies
- which upstream inputs were inspected
- which downstream consumers are affected or explicitly unaffected
- which contracts are at risk
- which focused tests will prove the change

### Touchpoint map: Forecast cycle / assignment selection

Use this map when a task touches forecast-cycle control flow — the phase sequence, model-assignment resolution (priority / fallback / status filtering), STATION vs GROUP dispatch, fan-out / parallelisation, combination-mode selection, or where alerting and persistence attach. For the model boundary itself, `data_requirements`, operational input assembly, and time-series preprocessing, use the **ForecastInterface / model execution** map above — do not re-derive that detail here.

Before planning or implementation, inspect the relevant touchpoints below and include them in the task context packet.

**Common touch triggers:**

- forecast-cycle phase ordering (`run_forecast_cycle_flow`)
- model-assignment fetch / status filtering / priority sort
- STATION vs GROUP dispatch, and the per-model fallback behavior
- fan-out / `.submit` / `task.map` parallelisation
- combination-mode selection (`ModelCombinationStrategy`)
- where alerting (`check_station_alerts`) attaches to the cycle
- where forecast / model-state persistence attaches
- `clock` / `rng` / `config` / `qc_rules` injection at the flow boundary
- cycle health / result assembly (`ForecastCycleResult`)
- snow-forecast (JSNOW) scoping/fetch/degradation (Plan 145 — Recap Gateway only,
  capability-gated via `SnowForecastSource`)
- tests that exercise cycle sequencing or assignment resolution

**Upstream inputs to inspect:**

- operational station selection (`StationKind.RIVER` + `StationStatus.OPERATIONAL`)
- station-level assignments (`fetch_model_assignments`) vs group-level
  assignments (`fetch_groups_for_model`, `fetch_group_model_assignments`)
- `ModelAssignment.status` / `ModelAssignmentStatus`, `priority`
- `discover_models()` registry; `DeploymentConfig`
  (`forecast_combination_strategy`, `enable_forecast_alerts`)
- injected `clock` / `rng` / `config` / `qc_rules`
- NWP cycle availability (`NwpCycleSource`) — extraction/coverage detail lives
  in the FI map

**Core implementation touchpoints:**

- flow body / phase sequence: `run_forecast_cycle_flow` (setup → Phase A NWP
  fetch → Phase B stations → Phase B2 groups → alert-eligibility partition →
  Phase C alerting → result assembly)
- STATION dispatch: `run_all_station_forecasts` (executor) with
  `run_station_forecast` (PRIMARY selector) over `_run_single_model` — this is
  the LEGACY route: MeteoSwiss, group-CONTROL-overlap stations (D30-overlap),
  and any legacy (non-candidate-aware) adapter.
- **Per-track dispatch (Plan 151 T8b, D6/D12/D30) — a SEPARATE route, not a
  variant of the one above.** Gated by `per_track_eligible_stations(adapter,
  station_ids, group_store)`: a station is eligible iff its adapter satisfies
  `CandidateAwareForecastSource` (`isinstance` check, `@runtime_checkable`) AND
  it belongs to NO station group. Eligible stations are excluded from Phase A's
  legacy fetch (D7 — "Phase A must not persist partial candidates for migrated
  stations") and instead go through, once per resolved-cycle: track projection
  + dedup (`services/track_projection.py`: `project_forcing_requirement` +
  `resolve_tracks`) → per-track walk-back resolution
  (`services/track_resolution.py`: `resolve_candidate` + `commit_track`,
  wrapped by the flow's `_resolve_per_track_run_inputs`) → per-assignment
  assembly (`services/track_assembly.py::assemble_assignment_inputs`) → run
  via `run_all_station_forecasts_per_track` (the per-track counterpart of
  `run_all_station_forecasts` above — NOT a drop-in replacement; it takes a
  per-assignment `dict[ModelId, AssignmentRunInput]`, not one shared
  `inputs`/`nwp_cycle_reference_time`). The cross-cycle combination preflight
  (`resolve_combined_forcing_cycle`, D11) runs ONCE per per-track station,
  before EITHER the single-model or the pooled-combination persist branch — a
  mismatch across combinable results skips ALL writes for that station this
  cycle: no forecast or model-state write; the rejection (if any) is
  collected before this preflight and saved at the end of the run (Plan 404).
  A fatal typed error during resolution (`RecapAuthError` /
  `RecapConfigurationError` / `RecapPayloadIntegrityError` / `StoreError`)
  propagates out of the whole flow via `emit_freshness_on_fatal_exit` after
  emitting one forced-CRITICAL `FORECAST_FRESHNESS` record (Plan 116). See
  `docs/design/forecast-cycle-redesign.md` build-sequence item 3 and
  `docs/operations/recap-gateway-runbook.md` § Shared-forcing-track freshness.
  **Station-level exception containment (T8b fixer round, major):** the
  ENTIRE per-track branch body — from `run_all_station_forecasts_per_track`
  through both persist arms — is wrapped in the SAME `try/except Exception`
  pattern as the legacy branch below it (`forecast_cycle.station_forecast_failed`
  logged, appended to `errors`, `stations_failed` incremented, loop
  `continue`s). An unanticipated bug anywhere in that call chain (including
  the unguarded `build_combined_forecasts` call) degrades to one failed
  station, never crashes the whole flow run for every station in the cycle —
  this is DISTINCT from the fatal-typed-error re-raise above, which is a
  deliberate all-or-nothing contract for a narrow, *anticipated* taxonomy,
  not a substitute for unanticipated-bug containment.
- per-assignment warm-up state (Plan 148, READ side): `_run_single_model`
  loads THIS assignment's own state — `load_warm_up_state(model_state_store,
  station_id, assignment.model_id, clock)` — uniformly, after the
  model/coverage/artifact eligibility gates and before the reject-guards,
  building an assignment-keyed `ModelRunContext` (service-local,
  `services/operational_inputs.py`; shape in `types-and-protocols.md`).
  `assemble_station_operational_inputs` still loads warm-up for its single
  *representative* `model_id` only (unchanged behaviour, refactored through
  the same `load_warm_up_state` helper) — `OperationalInputMetadata` no
  longer carries `prior_state` (removed), only `warm_up_source`/age
  provenance (still read by the GROUP path). The WRITE side (state
  persistence) is still primary-only — see the store/state failure bullet
  below and `forecast-cycle-redesign.md` build sequence item 1.
- shadow models (Plan 805 A8a): `DeploymentConfig.shadow_model_ids` is a
  deployment-config set of model ids kept out of the daily cycle (excluded from
  the evidence config digest; may not contain the `daily_evaluation` model; an id
  that matches no discovered model has no effect). ONE seam, `_select_cycle_models`,
  drops them from `models` unless `model_ids` names them;
  `_select_cycle_assignments` drops their ACTIVE assignments from a default run;
  the deployment-owned omitted-models block subtracts them. A selection made only
  of shadow ids (`_is_shadow_run`) skips `daily_evaluation` preparation and its
  "must include the daily model" check, and passes `None` (`daily_heartbeat_store`)
  for the `FORECAST_FRESHNESS`, station-dark and NWP-staleness writers, with or
  without an explicit `cycle_time`; fetch-outcome `NWP_DELIVERY` records in
  `_fetch_nwp_task` stay. `FLOW_RUN_HEALTH` has no writer (test pins it).
  Combined forecasts: GROUP-scoped shadow runs never reach
  `build_combined_forecasts` (Phase B stations only); two shadow STATION-scope
  models on one station under a non-PRIMARY strategy are not covered (latent,
  for A5). Alerts (A5e): `_without_shadow_models` removes shadow-listed models from
  the ensembles before the alert partition, so an all-shadow or mixed run never
  alert-checks a shadow ensemble and writes no `ALERT_SUPPRESSED_FALLBACK` record for
  one. An empty field leaves the cycle unchanged. Tests: `tests/unit/flows/test_run_forecast_cycle_shadow.py`.
  Scheduling (A5a): the `forecast-cycle-shadow` deployment (see the deployment map).
- shadow issue (Plan 805 A5b, `services/shadow_issue.py`), all-shadow runs only.
  ONE flow variable, `shadow_ledger` (`ShadowIssueLedger`; inactive, `issue=None`,
  on every other run, so daily runs are unchanged). `issued_at` (= the flow's
  `resolved_cycle_time`, `ledger.stamp`) is the nominal issue
  `floor(scheduled_start, 6 h) - 6 h`, the scheduled start read ONCE from
  `prefect_runtime.flow_run.scheduled_start_time` in `_shadow_ledger` (never the
  clock; a retry keeps it), or an explicit `cycle_time`, which must be on a 6 h
  boundary (`ConfigurationError` otherwise). Only `_fetch_nwp_task` gets issue +
  6 h (`ledger.fetch_time`), so the ICON walk-back skips that too-recent slot and
  resolves the issue cycle; resolved == issue maps to `NwpCycleSource.PRIMARY`
  although `fallback_used` is set (`ledger.cycle_source`). One `SHADOW_ISSUE`
  record per run and shadow GROUP model via `pipeline_health_store` (subject =
  model id, cycle_time = issue, detail by station code): expected members
  (`_expect_shadow_members`: operational members of the model's ACTIVE groups)
  minus stored members, with the member reason/category or
  `model_failure`/`model_dropped`/`qc_rejected`, `icon_filled_days` and the A10b
  `discharge_missing_days`, `discharge_missing_bins`, `discharge_imported_hours`
  (null on a failed gauge and on a record written before A10b) and the A10f
  `degraded_input` (bool) / `degraded_newest` (`none`, `newest_bin`, `newest_day`,
  `newest_bin_and_day`), null on a failed gauge and on a record written before A10f.
  The group
  loop records twice (`record_assembly` after assembly, `record_run` after the
  store loop); a member never recorded (assembly exception, skipped group) and
  every later exception path stay `model_failure`. Written after the group loop
  and, with `nwp_fetch_failed`, before the NWP-abort raise. Not written: a fatal
  group store failure (re-raised), no operational station, the operator-duplicate
  return (the A9 dead-man covers missed records). ⚠️ `run_forecast_cycle_flow` sits
  just under pyright's code-complexity limit (every call inside its nested `try`
  blocks counts): keep shadow logic in ledger methods, one call per site. Evidence
  (D4): `run_group_forecast` stores `incomplete_evidence("shadow_model")` for a
  model in `shadow_model_ids` and never calls `capture_group_evidence` (so
  `evidence_inputs` is never reached). A run mixing a shadow model with a daily
  model is NOT a shadow run: the shadow model is stamped with `clock()`, A4b gives
  it `WEATHER_EXPIRED`, nothing is stored for it and no `SHADOW_ISSUE` is written.
  A manual (A5c) run with an explicit `cycle_time` must start at least 3.5 h after
  that ICON cycle: issue + 6 h as the fetch time bypasses the 210-minute
  minimum-age guard. Valid-time label (expected, to confirm in A5c): SAP3 stores
  the model's output time unchanged; aquacast converts END to START only when the
  FI it runs against has no `PeriodLabel`; SAP3 pins FI c1faa2e (0.2.10), which
  has it, so the label follows the checkpoint's `model.time_convention.hourly`;
  the vendored `cmal_global_subdaily_pt.yaml` sets none, default `start`
  (aquacast `models/config.py`). Expected stored convention: START (first
  `valid_time` == `issued_at`). The scoreboard's `sap3_forecasts_to_long` passes
  `valid_time` through, `shadow_forecasts_to_long` asserts END (Track B adds +3 h
  in `m3_core.long_rows`), so A9/D7 must shift SAP3 3 h rows by +3 h before
  merging them. A5c checks on the first manual issue: first stored `valid_time`
  == `issued_at`; the stored `period_definition` label; the checkpoint's pickled
  `time_convention` has no `hourly: end` (check in a venv synced to FI 0.2.10,
  not a stale one on FI 0.1.x).
  Readers (A9): the scoreboard (`services/scoreboard/sap3_shadow.py`, `extract
  shadow --sap3-model-id M --switch-at T --end E --failures-output F`) reads the
  records with `pipeline_health_store.fetch_recent` (limit
  `SHADOW_ISSUE_FETCH_LIMIT`, filtered on `cycle_time`; latest record per
  `cycle_time` by `checked_at`), takes failures as the latest record's gauges
  minus gauge-issues with a stored forecast (reason = the category, else the
  record's reason, `not_stored` for an `ok` without a forecast), takes
  `icon_filled_days` and the three A10b discharge counts from the newest `ok` entry (a
  record without the counts reads as null: group `gaps_unknown`; `extract shadow
  --sap3-model-id` prints SAP3 gauge-issues per group `without_discharge_gaps` /
  `with_discharge_gaps` / `gaps_unknown`, and the merged parquet carries the counts,
  null on Track B rows), shifts SAP3 valid times by
  `SAP3_VALID_TIME_SHIFT` (+3 h, `--sap3-valid-shift-hours`; A5c may set 0) and
  merges by D7 (Track B issues before the switch, SAP3 from it on, one label;
  a gauge-issue counted twice raises). The watchdog's dead-man (A9, off unless
  `--shadow-issue-health-detail-url`) ages the newest `cycle_time` of a page.
  Changing the detail shape, subject or `cycle_time` breaks both.
  Display readers (A5e, D5): the network overview drops `shadow_model_ids` in
  `NetworkOverviewReader._assignments` (the header query and the absence rows both
  start from that set); `extract sap3` without `--model-id` excludes them
  (`sap3_model_filter`, ids from `load_config()`); the station forecast list and
  Forecast Lab still show them.
- GROUP dispatch: `discover_group_runs` / `run_group_forecast`, dedup via
  `group_produced_pairs`. `assemble_group_operational_inputs_outcome` retains the
  expected execution roster and typed per-member input exclusions; the legacy
  `assemble_group_operational_inputs` tuple/None wrapper is unchanged. Declared
  statics are projected after resolution, missing declared values exclude only
  that member, and mixed Int64/Float64 statics convert only within the lossless
  integer bound (homogeneous integers remain integers). Absent past-forcing
  columns or empty forcing frames become typed nulls on the expected grid;
  nonempty complete-schema histories retain their rows, with model-owned
  length/shape checks. `OperationalInputMetadata` retains original forcing frames
  for quality assessment before the FI `max_nan` gate. Target history is never
  null-grid-filled: only explicit past-known declarations identify required
  target history, and wholly absent required rows/columns exclude that member.
  The FI boundary alone projects `required_past_targets`; `None` preserves
  native unspecified behavior and an empty set means no target history.
  Output targets alone do not require history; forcing-only
  `declared_lookbacks` stays unchanged. Future shortfalls and the defensive `InsufficientDataError` assembly
  contract exclude only the affected member. Missing forecast bindings do not
  block bound siblings. `StoreError` and shared-policy connection-fatal errors
  (including raw driver failures) remain fatal; other database, schema and
  configuration errors remain visible group failures, not member shortages. Forecast evidence records
  only declared statics and actual prediction members, not the full basin package.
  This does not repair model-internal whole-batch failures or implement the
  separate group-health/attempt reporting proposals.
- Plan 805 A4b (sub-daily two-branch assembly): a GROUP model with secondary branches
  is dispatched at the ONE per-station call site of
  `assemble_group_operational_inputs_outcome` to
  `services/subdaily_operational_inputs.py::assemble_subdaily_station_inputs` (3 h
  primary + daily secondary only, with a reanalysis source; checked once per group
  before any station, else `ConfigurationError`); selected weather and rating inputs
  are refused for it. Daily models never reach it, and the daily monolith
  is not branched inside. Rules: primary past weather = stitched ICON control leg
  (`stitch_past_leg`), secondary past weather = stored daily reanalysis plus at most 3
  trailing ICON-filled CET days (`icon_filled_days` on `OperationalInputMetadata`;
  `fill_past_forcing_tail` is NOT used); discharge is never filled (hourly means 5 of 6
  ten-minute readings; an on-the-hour `manual_import` row, or one before a gauge's first
  sub-hourly reading, is an imported hourly row that beats the live readings of its
  hour (split from live rows before any de-duplication, de-duplicated per timestamp and
  source); 3 of 3 hours per 3 h bin, 23 of 24 per CET day). A bucket that fails its
  rule stays NaN (Plan 805 A10b, A10f). Tier 1, the older buckets: at most
  `MAX_MISSING_DISCHARGE_BINS` = 7 of 56 bins and `MAX_MISSING_DISCHARGE_DAYS` = 10 of
  210 CET days, the missing days in runs of at most `MAX_MISSING_DISCHARGE_DAY_RUN` = 3
  (A10a, owner decision); more is `past_discharge` with the counts and the longest run
  in the message, returned never raised, that gauge alone. Tier 2, the NEWEST 3 h bin
  or the NEWEST CET day absent: the gauge still forecasts and is labelled
  `OperationalInputMetadata.degraded_input` (`DegradedInput`); the newest gaps count
  toward neither tier-1 bound. Shadow only: tier 2 must become a hard refusal when the
  model leaves shadow use (a missing newest bin costs about +13 % MAE, A10a). The counts
  travel as `discharge_missing_days`, `discharge_missing_bins` (older gaps only),
  `discharge_imported_hours` on `OperationalInputMetadata`. `extract sap3` reports
  `degraded_input` gauge-issues as their own group and leaves them out of the headline.
  `discharge_imported_hours` = the imported hourly end-stamps in (earliest start of
  the past windows, issue], counted whether or not their bucket then passed; it
  includes the first live hour when a gauge's first live row sits exactly on the
  hour, so most early gauge-issues of the A6 era show "with imported". Exactly 21 issuing-cycle
  members as `name_<k>` columns (numeric order) on
  both branches; both past-target
  frames carry Int64 `available_at_us:discharge` = bucket stamp + step (epoch us), on
  NaN rows too, without which the pinned aquacast silently nulls all observed discharge; CET days
  relabelled `D 00:00 UTC`; nothing stamped after the issue is read. Failures: resolved cycle != issue `WEATHER_EXPIRED`
  / `late_icon_cycle`; discharge `MISSING_REQUIRED_TARGET` / `past_discharge`; past
  weather (daily, or any 3 h bin including the stitched hours of issue day D)
  `INPUTS_UNAVAILABLE` / `past_weather`; fewer than 21 members
  `INSUFFICIENT_FUTURE` / `late_icon_cycle`; an incomplete member step or day
  `INSUFFICIENT_FUTURE` / `future_weather`; statics `MISSING_DECLARED_STATIC` /
  `statics`. The FI adapter sets `GroupMemberInputIssue.detail` from its NaN-gate count
  keys for a multi-branch model only. Tests:
  `tests/unit/services/test_subdaily_operational_inputs.py`,
  `tests/unit/adapters/test_forecast_interface_adapter_delivery.py::TestGroupIssueDetail`.
- combination (STATION / Phase B only — GROUP dispatch never combines):
  `build_combined_forecasts`, `combine_ensembles_pooled`, `combine_ensembles_bma`
  — `CONSENSUS` is unimplemented and BMA is not operationally wired (the flow
  passes no weights). Plan 222 (D2/D6): `combine_ensembles_pooled` pools a
  parameter only over the **intersection** of `valid_time`s across >=2
  `MEMBERS`-representation contributors (never the union — two model
  families can sit on different grids), and `build_combined_forecasts`
  additionally drops any resulting single-timestamp ensemble before
  persisting (the store would otherwise fabricate a 1-hour `time_step` for
  it). Plan 222 fixer round: completeness at each `valid_time` is counted
  BOTH ways — row count AND `n_unique(member_id)` must each equal the
  contributor's total member count, so a duplicate `(valid_time,
  member_id)` row cannot pass on `n_unique` alone — and the persistence
  floor also rejects a non-uniformly spaced intersection (an INTERIOR drop,
  not just a short one), since the store derives `native_step_seconds` from
  the first pair on readback regardless of what the rest of the grid looks
  like. `combine_ensembles_bma` is UNCHANGED (still unions; latent, not
  deployed).
  **Plan 253 T2a adds a THIRD persistence floor**: a combination whose
  `(parameter, time_step)` selects NO forecast QC rule is not persisted, logging
  `forecast_combination.no_qc_rules_for_step_not_persisted`. Forecast rules are selected by
  EXACT `(parameter, time_step)` and production declares them at 3600 s and 86400 s
  only, so a combination rebuilt on a coarsened derived step would otherwise select
  zero rules, raise zero flags, and be stored `QC_PASSED` — an unchecked forecast
  published as a checked one. ⛔ This floor applies to COMBINED station forecasts
  ONLY: member and group forecasts run at their assignment's declared step and are
  unaffected. A `QC_FAILED` combination IS persisted, marked failed (OD-1), and
  excluded from the Forecast Lab (OD-1a) — that is a different case from this floor.
- **Observation QC is a separate selector** (`services/qc.py::resolve_selection` and
  `Stage1QualityChecker.check`): it selects by parameter, cadence and station network.
  An exact network rule replaces a generic rule with the same rule/parameter/cadence key;
  the generic rule remains the fallback when no network-specific row exists. Callers pass
  a required station-to-network map so selection reporting and executed checks agree.
  Keep this distinct from forecast QC, whose `ForecastQcRuleSet` remains network-agnostic.
  Observation QC rules and their versions live in shared base config; overlays declaring
  `[qc_rules]` are rejected, while unrelated overlay settings continue to merge.
- fan-out: Phase A `_fetch_nwp_task.submit` + Step 1.6
  `_fetch_obs_timestamps_task.submit` (the only concurrency in the flow)
- drift guard: `_check_fallback_priority_drift`
- health: `_forecast_cycle_health` → `ForecastCycleResult`
- freshness heartbeat (Plan 116): `_emit_forecast_freshness_record` — writes
  `PipelineCheckType.FORECAST_FRESHNESS` (CRITICAL when `forecasts_stored ==
  0` at every return point, including the no-operational-stations and
  hard-NWP-abort early returns; OK otherwise). A SEPARATE contract from
  `ForecastCycleHealth` — never keys off `health`/`_forecast_cycle_health`.
  Suppressed entirely (no record at all) when the flow's `cycle_time`
  parameter is explicitly set (backfill/replay), since
  `PipelineHealthStore.fetch_recent` orders by `checked_at` not
  `cycle_time` and would otherwise let a backfill masquerade as "latest".
  Probed by the watchdog's THIRD freshness block (see the **Infra / ops
  deployment** map). **Rejected records are not forecasts** (Plan 404
  D1/D2): a QC-rejected member/group-station assignment is recorded in the
  separate `rejected_forecasts` table, never in `forecasts` — it is never
  counted in `forecasts_stored` and never affects this heartbeat. The
  end-of-run rejected-forecast capture write (D5/D6) runs AFTER this
  heartbeat, on its own bounded connection, best-effort — it can never
  delay or affect the heartbeat's own emission. Fixer round (take 3, blocker): the group
  forecast-store loop's `store_forecast` call catches **any** `Exception`
  (not just `StoreError` — `PgForecastStore` never translates SQLAlchemy
  failures into `StoreError`, so a real `OperationalError`/`IntegrityError`
  would otherwise fall through a `StoreError`-only branch into a
  swallow-and-continue), emits this record (forced CRITICAL —
  `force_critical=True`, since a mid-cycle crash is never "OK" merely
  because an earlier forecast in the same cycle happened to store first)
  using `forecasts_stored` as it stands at that moment, and then
  RE-RAISES — a total (or partial, mid-cycle) forecast-store outage in a
  group-only deployment gets BOTH the watchdog record AND the fatal
  signal propagating out of the flow (`docs/conventions.md:256` — "log,
  raise to caller"). The re-raised exception must also clear the
  ENCLOSING per-group `try`/`except Exception` a few lines down (which
  otherwise isolates non-`StoreError` failures, e.g. a model bug in
  `run_group_forecast`, to a single group) — a local
  `fatal_group_store_failure` flag, set immediately before the inner
  `raise` and checked first in the outer handler, makes that one
  exception propagate while every other group-processing exception stays
  isolated. Unlike `_raise_store_error_if_connection_fatal`
  (`services/run_group_forecast.py`, used for `artifact_fetch`/
  `predict_batch`), this call site does NOT narrow to
  connection-fatal-only: any `store_forecast` failure means that specific
  forecast was NOT persisted, which is exactly the silent-failure mode
  this feature exists to detect. A prior (take 2) version caught only
  `StoreError`, and an earlier one still (take 1) used a broad
  `except Exception` contain-and-continue for everything — both let
  `forecasts_stored > 0` from an earlier success mask a later fatal
  failure with a false OK record and a "successful" flow return.
  **Plan 223** adds an OPTIONAL `reason` key to `detail` (present only on
  the NWP-abort path, never `"reason": null` on any other path) — see the
  `forecast_freshness` detail-shape entry in `architecture-context.md` for
  the full contract. Sourced from `_NwpFetchOutcome.fetch_failure_reason`
  (new field): the generic `except Exception` clause at the bottom of
  `_fetch_nwp_task`'s adapter-call try block is the ONLY boundary that
  still holds the raised exception, so it constructs a bounded, sanitised
  cause there (`_nwp_fetch_failure_reason` — never `str(exc)`, since
  MeteoSwiss download hrefs are presigned URLs carrying
  `AWSAccessKeyId`/`Signature`) and returns a non-`None` outcome carrying
  it instead of bare `None`. Every consumer that tested `nwp_outcome is
  None` for "fetch failed" now ALSO tests
  `nwp_outcome.fetch_failure_reason is not None` — the pruning gate
  (`:2637`, success-only pruning stays success-only), the fatal predicate
  (`:2653`, both conditions now abort identically), and
  `scripts/nepal_forcing_run.py`'s own fatal check (a CROSS-FILE consumer
  of `_fetch_nwp_task.fn` outside this flow). `BudgetExceededError`
  (`exceptions.py`) gained `kind`/`observed`/`limit` fields, set at both
  `meteoswiss_nwp.py` raise sites (byte cap, file-count cap), so the
  reason names WHICH cap tripped with real numbers
  (`"nwp_file_count_exceeded: 501 > 500"`) instead of a generic code.
  **Plan 237 T2**: the `nwp_outcome is None or fetch_failure_reason is not
  None` abort branch (`:2668`) now RAISES `ForecastCycleAbortedError`
  (`exceptions.py`) immediately after writing this CRITICAL record,
  instead of returning `ForecastCycleResult(health=FAILED)` normally —
  Prefect was reporting a zero-forecast NWP abort as `COMPLETED`, silently
  disagreeing with the watchdog's own CRITICAL alert for the same event.
  The raise happens at the FLOW level, never inside `_fetch_nwp_task`
  (which has already swallowed its exception into a returned outcome by
  this point); no `retries` are configured on `run_forecast_cycle_flow`,
  so this does not trigger a re-fetch. Five tests that previously asserted
  on the returned `ForecastCycleResult` for this path now wrap the call in
  `pytest.raises` instead.
- snow-forecast wiring (Plan 145): `_compute_required_snow` (pre-Phase-A,
  per-station required future-snow variables from ACTIVE assignments' resolved
  models' `future_dynamic_features` ∩ `SNOW_CANONICAL_PARAMETERS`) →
  `_fetch_nwp_task` capability-checks `isinstance(adapter, SnowForecastSource)`
  → `RecapGatewayForecastAdapter.fetch_snow_forecast` under the SAME resolved
  IFS cycle → stored via `weather_forecast_store.store_weather_forecasts` →
  broadcast by the existing `_broadcast_deterministic_features_to_members`
  (Plan 082 2H-snow) in `operational_inputs.py`. A `(hru, variable)` gap folds
  into `_NwpFetchOutcome.snow_unavailable` → `_forecast_cycle_health`'s
  `snow_unavailable` parameter (DEGRADED, never `nwp_unavailable`).
  `required_snow` is threaded all the way into `fetch_snow_forecast` (not just
  used to pick which stations reach the call) — the adapter scopes each HRU's
  Gateway calls to the UNION of variables its resolved stations actually need,
  so a swe-only station never triggers an hs/rof call. A required-snow station
  with NO matching forecast binding in the batch (config gap) also sets
  `snow_unavailable=True` rather than staying silently `HEALTHY`.
  `_reconcile_snow_coverage` (review fold-in, major) then compares the
  RESULT against `required_snow` per bound station — a required station the
  resolver silently skipped (while resolving others), or a required parameter
  that came back with zero rows on an otherwise-successful fetch (no
  exception, empty `unavailable`), both fold into `snow_unavailable=True` too.
  Neither `_require_some_resolved` (all-unmappable-only) nor
  `bool(snow_result.unavailable)` (raised-and-contained errors only) can see
  either gap on its own.

**Downstream consumers to inspect when behavior changes:**

- forecast persistence (`store_forecast`) and model-state persistence
  (`store_state`) — inline per-record inside the Phase B / B2 loops (write-side
  contracts: see the **Persistence / API write path** map)
- alerting (`check_station_alerts`), gated on the
  `AlertEligibility.SKILL_FORECAST` partition
- `ForecastCycleResult` readers and cycle observability logs
- API / dashboard readers if dispatch or combination changes which forecasts
  are emitted
- tests / fixtures asserting phase order, assignment resolution, or
  combination output shape

**Contracts that must not change silently:**

- STATION assignment resolution does **not** filter on `ModelAssignmentStatus`,
  while GROUP resolution filters ACTIVE at both discovery and selection. Because
  the STATION superset (`build_superset_requirements`) is built from the
  *unfiltered* list, an INACTIVE station assignment still feeds both dispatch
  and input assembly — the two paths have asymmetric status semantics.
- STATION dispatch is **not** a short-circuiting fallback chain:
  `run_all_station_forecasts` executes EVERY priority-sorted assignment each
  cycle (no early exit). `run_station_forecast` (PRIMARY, the config default) is
  a selector that persists only the highest-priority succeeded result;
  lower-priority models still run and cost compute every cycle. GROUP dispatch
  runs each discovered ACTIVE `(group, model)` assignment — a group may carry
  several (schema key `(group_id, model_id)`), so it is not "one model per group".
- Store/state failure handling is **not uniform** — it differs by call
  (`store_forecast` vs `store_state`) and by path. STATION `store_forecast`
  degrades (appends to `errors`); STATION `store_state` logs only. GROUP
  `store_forecast` re-raises on **any** exception (fixer round, take 3 —
  see the freshness-heartbeat entry above), aborting the whole cycle;
  GROUP `store_state` still re-raises `StoreError` only and logs
  everything else (`_raise_store_error_if_connection_fatal` is a separate,
  narrower promotion used only inside `run_group_forecast.py` for
  `artifact_fetch`/`predict_batch` failures — it does not touch either
  `store_forecast` or `store_state`). Do not assume one store call's
  failure semantics match another's — diff the specific branch before
  changing it. **Plan 327 adds a THIRD outcome to both paths:** an IDENTICAL
  re-run of an already-stored forecast (decision-table row 4) is not a failure
  at all — `store_forecast` returns the stored identity, writes nothing and
  raises nothing, which is what makes a died-partway cycle re-runnable. A
  **Plan 328 then turns rows 1 and 2 into SUPERSESSIONS** — the stored row is
  marked `superseded` and the replacement written in the same transaction, so
  neither path sees a failure and the cycle proceeds on the new content. A
  REFUSAL (⛔ **row 3 only**, `ForecastRetryConflictError`) follows each path's
  existing asymmetry: the STATION path degrades AND withholds that
  `(station, model, parameter)` from alert selection; the GROUP path re-raises
  and aborts the cycle before Phase C.
  **State WRITE stays primary-only** (PRIMARY mode persists only the selected
  result's `new_state`; combination mode persists only `mid ==
  primary_model_id`'s) — Plan 148 fixed the READ side only; a non-primary
  stateful assignment's state is never written back (deferred).
- Per-assignment warm-up-state READ failures and the stateful-ensemble
  reject-guards are **assignment-local, never a station-abort** (Plan 148).
  A `load_warm_up_state` store-read exception inside `_run_single_model`
  (event `run_station_forecast.warm_up_load_failed`) and both
  `reject_prior_state_for_fanout` (input-side) /
  `reject_stateful_ensemble_states` (output-side) raises (event
  `run_station_forecast.unsupported_stateful_ensemble`, catching
  `ModelOutputError` ONLY, never widened to span `predict`) are caught inside
  `_run_single_model` and recorded in `failed_models` — the same channel as
  `model_not_found`/`no_active_artifact`/`predict_failed`. A lower-priority
  assignment tripping either failure mode does **not** discard an
  already-succeeded higher-priority primary (this is a deliberate correction
  of the pre-148 behaviour, not a regression — see Plan 148 "State-load
  failure semantics"). The **assembler's** representative-model read is
  unchanged: it still aborts the whole station via
  `forecast_cycle.input_assembly_failed` if it raises.
- Phase A NWP fetch has two opposite-consequence failure modes:
  `NoCycleAvailableError` (`nwp_unavailable`) degrades to runoff-only for the
  cycle, whereas any other Phase A failure (`_fetch_nwp_task` → `None`) aborts
  the WHOLE cycle with `stations_attempted=0`, before Phase B/B2/C run.
- Snow (Plan 145) is a THIRD, snow-scoped failure mode, distinct from both of
  the above: an uncontained snow error sets `snow_unavailable=True` (folded into
  `health=DEGRADED`) and never the cycle-wide `nwp_unavailable` flag, and never
  aborts Phase A/B/B2/C. A per-`(hru, variable)` gap is contained INSIDE
  `fetch_snow_forecast` itself and never reaches `_fetch_nwp_task` as an
  exception at all. The `operational_inputs.assemble_station_operational_inputs`
  `return None` guard on an empty future-NWP read is RELAXED (Plan 145 D3.2d) —
  it now logs and continues with an empty `future_dynamic` frame for BOTH the
  snow-absent and the identical IFS-absent case, relying on the per-model
  `assess_future_coverage` gate (not this guard, and not a station-wide skip) to
  suppress only the NWP-fed model.
- Per-HRU IFS delivery gaps (Plan 154) are a FOURTH failure mode, distinct from
  all three above: `RecapGatewayForecastAdapter.fetch_forecasts` contains a
  station-scoped `RecapDataUnavailableError` (one HRU's control fetch missing)
  PER HRU — a discarded HRU contributes nothing, but every other HRU is still
  attempted, staged, and committed (all-or-nothing per HRU, never a subset —
  station-level partiality within an HRU is unrepresentable at this boundary
  until Plan 151's per-track path lands). The adapter still re-raises
  `RecapDataUnavailableError` when NO HRU committed a row (total loss,
  unchanged today-behaviour), so `nwp_unavailable`/runoff-only is untouched.
  When the adapter returns a non-empty PROPER SUBSET of the requested stations
  (`0 < returned < requested`), `_fetch_nwp_task` reconciles requested-vs-
  returned station ids and sets `_NwpFetchOutcome.nwp_delivery_partial=True`
  (folded into `health=DEGRADED`, never `nwp_unavailable`) plus a CRITICAL
  `PipelineCheckType.NWP_DELIVERY` `pipeline_health` record naming the missing
  stations (`recap.hru_unavailable_contained` at the adapter, `nwp.delivery_
  partial` at the flow — see `docs/standards/logging.md`). An EMPTY mapping
  (`returned == 0`) is excluded — that is still today's legitimate no-op-NWP
  success, not divergence. A committed HRU's complete-variable-set invariant is
  enforced INSIDE that same per-HRU staging step (fixer-round fold-in): if one
  required IFS variable's control fetch is a well-formed EMPTY response while
  another variable's is populated for the SAME HRU, `fetch_forecasts` raises an
  uncontained `AdapterError` (never `RecapDataUnavailableError`) rather than
  shipping partial-variable forcing — the same uncontained-malformed-response
  treatment as the pre-existing missing-polygon-column raise.
- Phase C alerting has a single outer guard around the whole `check_station_alerts`
  call, which itself loops stations internally. A mid-loop exception **stops the
  remaining stations' alert processing** and leaves `alerts_checked=False`, but
  alerts already written for earlier stations are **not rolled back** (it is not
  all-or-nothing); the exception is caught, so it does not abort the cycle.
- `stations_failed` counts **STATION-loop (Phase B) failures only**;
  `ForecastCycleResult.health` folds in those plus the `alert_suppressed` /
  `nwp_grid_stale` / `fallback_priority_drift` flags. **GROUP-loop (Phase B2)
  non-fatal failures never affect `stations_failed` or `health`** — a monitor
  that assumes `health` covers GROUP failures will be wrong.
- STATION and GROUP results must land in the shared accumulators so the
  alert-eligibility partition and Phase C treat both dispatch paths identically.
- repo-specific Task Exit Gate still applies before PR approval

**Suggested verification:**

- forecast-cycle test covering phase order and STATION → GROUP → alert
  sequencing
- assignment-resolution test: priority sort + all-models execution + primary
  selection
- STATION vs GROUP status-filter regression (INACTIVE-assignment behavior on
  each path)
- store-failure regression proving STATION degrades and GROUP
  `store_forecast` aborts on any exception (`StoreError` or a raw
  SQLAlchemy failure alike) (plus the NWP unavailable-vs-failed split)
- combination-mode test per reachable `ModelCombinationStrategy` branch
- `_check_fallback_priority_drift` coverage when changing priority semantics
- full Task Exit Gate for implementation PRs

**Context packet reminder:**

When this map applies, the context packet should name:

- which touch trigger applies
- which upstream inputs (assignment source, config flags) were inspected
- which downstream consumers (persistence, alerting, health) are affected or
  explicitly unaffected
- which contracts (status-filter asymmetry, fallback breadth, store-failure
  asymmetry, NWP failure split, alert guard scope, health scope) are at risk
- which focused tests will prove the change

### Touchpoint map: Persistence / API write path

**Prepared alert upserts (#705):** the fixed active-status predicate in
`PgAlertStore.upsert_alert` uses SQL literals matching the partial unique indexes.
Do not bind those status constants: PostgreSQL generic prepared plans cannot infer
these indexes from parameter values. Alert payload values remain parameterized.
Regression: `tests/integration/store/test_alert_store.py::TestPreparedAlertUpsert`.


Use this map when a task touches the store-write layer — how domain objects are persisted or mutated: the `Pg*Store` write methods, transaction / commit scoping, optimistic locking / `ConflictError`, idempotency / `ON CONFLICT`, the JSONB↔domain (de)serialization boundary, PostGIS geometry (de)serialization, `ensure_utc` at the write edge, `StoreError` classification, or the one API mutation endpoint. For *what triggers* a write during a forecast run — cycle phases, where `store_forecast` / `store_state` attach — use the **Forecast cycle / assignment selection** map; for output normalization *before* persistence, use the **ForecastInterface / model execution** map.

**The API is read-only as of v1.0 (Plan 147 Slice C, G4).** `POST /api/v1/alerts/{alert_id}/acknowledge` — the former sole write endpoint — now unconditionally returns `501` and reaches `PgAlertStore.acknowledge_alert` through no route. The real write path is **Prefect flows via stores** (ingest, QC, forecast cycle, group forecast, training/skill flows) plus the `access_tokens` CLI (`cli/access_tokens.py`, a write path of its own, gated by shell access not a bearer token). Route write-behavior questions to flows/CLI, not to the API.

**Every route except `GET /api/v1/health` now requires a bearer access token** (Plan 147 Slice C). `api/security.py::require_principal` (any valid token) / `require_reviewer` (role=reviewer or admin, Plan 401 — the REVIEW class; the first two REVIEW routes, `GET /api/v1/qc/rules` and `GET /api/v1/stations/{id}/skill`, arrived with Plan 402 on a dedicated router, `api/routes/api_review.py`) / `require_admin` (role=admin) are FastAPI dependencies wired at `include_router(..., dependencies=[Depends(...)])` in `api/__init__.py` — router-level for the legacy HTML/`.json`/`admin`-only surface (`tables`, `dashboard`, `stations`, `forecasts`, `models`), per-route for `/health/detail`, and BOTH router-level AND a redundant per-route `Depends(...)` parameter on the modern `/api/v1/stations|forecasts|alerts|forecast-lab|qc/rules|.../skill` JSON API (the per-route parameter is load-bearing for station-scope filtering via `ensure_station_in_scope`, not merely defense-in-depth). A `consumer` token is filtered to its scope — resolved in one of two `scope_mode`s (Plan 215 D2.1/D2.2): `'stations'` (the default) reads the `access_token_stations` join; `'tenant'` derives the scope from `stations.tenant_id` at load time instead, unfiltered by network/kind — either way `out-of-scope → 404, empty scope → nothing`; a `reviewer` token (Plan 401) is scoped exactly like a consumer on every route and additionally reaches REVIEW routes, which must apply the principal's station scope themselves (`GET /api/v1/qc/rules` applies it only when `station_id` is given — the deployment-wide variant carries no station data); an `admin` token is unscoped. Three roles, every one GET-only. `Principal.station_in_scope` and every call site are unchanged by which mode produced the scope. **`GET /api/v1/stations/{id}/rejected-forecasts` (Plan 404 T3)** adds a FOURTH gate, REVIEW_OR_HUMAN (`api/review_auth.py::require_reviewer_or_human`), admitting either the service-token REVIEW principals above OR a named human with a current station `review` grant (Plan 341's `HumanPrincipal`/`require_human_station_permission`) — the bearer's shape (one `.` vs two) picks the verifier, with no fallback and one 401 body regardless of which failed. Registered on its OWN router, deliberately OUTSIDE `require_reviewer`'s router (`api/__init__.py`), since it admits a principal kind `require_reviewer` does not. Touch `api/security.py` and re-run `tests/unit/api/test_security.py` + `tests/integration/api/test_access_token_auth.py` when changing role semantics, the pepper lifecycle, or which routers/routes are gated; touch `cli/access_tokens.py` + `store/access_token_store.py` and re-run `tests/unit/cli/test_access_tokens.py` + `tests/integration/cli/test_access_tokens_cli.py` + `tests/integration/store/test_access_token_store.py` when changing scope lifecycle (`grant`/`revoke-station`/`show`/`set-scope-mode`, Plan 215 T1/T2/T6; `create-reviewer`, Plan 401). A role change also touches the three `access_tokens` role CHECKs (`db/metadata.py` + a migration; re-run `tests/integration/db/test_migration_0061_reviewer_role.py`) and `docs/standards/cicd.md` § Rollback, because an older image cannot parse a new role.

**Plan 402/404 — a committed, drift-tested OpenAPI contract for the flow map's eight routes.** `api/map_contract.py::build_map_openapi()` selects exactly `GET /api/v1/stations`, `/stations/{id}`, `/stations/{id}/observations`, `/stations/{id}/forecasts`, `/forecasts/{id}`, `/qc/rules`, `/stations/{id}/skill`, `/stations/{id}/rejected-forecasts` (Plan 404 T3 — MAP_CONTRACT_VERSION 1.0 -> 1.1, D14, additive) out of `app.routes`, adds an explicit bearer `securityScheme` (the live routes read the Authorization header from the raw `Request`, so FastAPI's own generator sees none) and per-operation 400/401/403/404 responses, and is regenerated with `uv run python tools/generate_map_contract.py` into `docs/spec/api-v1-map.openapi.json`. `openapi_url` stays `None` on the live app (Plan 147 Slice C) — this file is never served, only committed. `tests/unit/api/test_map_contract.py` fails on drift; `tools/check_map_contract_version.py` (CI, `pull_request` only) fails a PR that changes the file without a greater `info.version` (D14 — a hand-maintained constant, never the package version). Touch this map's OpenAPI contract whenever a change lands on one of the eight routes, `api/schemas.py`'s response models for them, or `require_reviewer`'s/`require_reviewer_or_human`'s gating.

**`GET /api/v1/forecast-lab/snapshot` (Plan 198) is read-only and outside this map's write-path scope, but shares its auth surface and its route-matrix lock.** It assembles a versioned cross-source document (BAFU observations + archived BAFU forecasts + SAPPHIRE forecasts) via `services/forecast_lab/snapshot.py::build_snapshot()` — the single producer both this route and `cli/export_forecast_lab.py` call (D1) — reading the quarantined BAFU forecast archive through a **read-only** volume mount on the `api` service (`docker-compose.yml`, Plan 111's quarantine widened but never breached: no write, no `ModelId` minted). Station eligibility (`network=bafu`, `kind=river`, `status=operational`) is resolved BEFORE scope on both the list-all and by-code paths (`services/forecast_lab/db_sources.py`), and the existence check runs independently of `principal.is_admin` — do not "simplify" that ordering (`api/security.py::Principal.station_in_scope` returns `True` for an admin before it even tests for `None`, so admin+None would silently pass a naive scope-first check). A poisoned `SQLAlchemyError` is deliberately NOT caught inside `build_snapshot()` — see the **Forecast Lab snapshot** spec (`docs/spec/forecast-lab-snapshot.md`) for the full partial-vs-500 contract. Update `tests/unit/api/test_security.py`'s route-auth matrix (`TestRouteAuthMatrixExhaustive`) when this route's path or classification changes. The BAFU archive reader reuses each lazily extracted trace only within one `read_bafu_run` call and its already-loaded frame; it never shares trace data across frames, paths, calls, or processes. **Plan 329 ADDED `group_store: StationGroupStore` to `ForecastLabStores`** — `fetch_active_model_assignments` now unions the station's own ACTIVE assignments with the ACTIVE assignments of every group it belongs to (`fetch_groups_for_station` + `fetch_group_model_assignments`), deduplicated by model at the MINIMUM priority with ACTIVE filtered BEFORE the minimum, station winning an equal-priority tie, else the lowest `group_id`. ⚠️ Touching this bundle means checking EIGHT constructors (three production: `cli/export_forecast_lab.py`, `api/routes/forecast_lab.py`, `services/skill_read.py`; five in tests) PLUS `tests/unit/api/conftest.py`'s `fake_stores` dict — `api/deps.py` already supplied `group_store`, so the route was a one-line change but the CLI needed a new import. ⛔ Eligibility and principal scope are resolved BEFORE the group lookup, at the CALLER (`api/routes/forecast_lab.py::_resolve_requested_stations`, `cli/export_forecast_lab.py::_resolve_stations`) — `build_snapshot` filters neither, so group membership can never expand the exported station set. Plan 222's fixer round moved the T7 publication-cycle marker OFF the `FORECAST_FRESHNESS` heartbeat and removed `pipeline_health_store` from `ForecastLabStores` entirely (nothing in `db_sources.py`/`snapshot.py` ever read it): `build_snapshot()` resolves the current cycle via `ForecastStore.fetch_latest_uncombined_issued_at()` — `MAX(issued_at) WHERE combination_strategy IS NULL`, snapshot-wide, bounded by `data_cutoff_at` — never the heartbeat, whose append is best-effort and can silently fail to advance. This is resolved ONCE per call and reused to pin every station's `combined_forecast` fetch to that one publication cycle — see the spec's "Combined forecast" section for the read contract.

**Plan 808 — archived BAFU forecast runs by station UUID (`GET /api/v1/stations/{id}/bafu-forecast-runs` and `/closest`).** `api/routes/api_bafu_forecast_runs.py` over `services/forecast_lab/bafu_runs.py`, which reads the same quarantined archive through the unchanged `bafu_archive.py` reader under `BafuUnitPolicy.EXPLICIT_DISCHARGE` (the Swiss overview's policy, not the snapshot's). REVIEW-gated (`require_reviewer` router, `TestRouteAuthMatrixExhaustive` class `REVIEW`). ⛔ Keep the gating order: malformed UUID 400, scope 404 (never 403), missing/other-tenant station 404, ineligible station 404 (`db_sources.is_eligible_station`, the same D17a set), publication gate 403 — all before any archive read. The archive file stem is `station.code` from the database, never request input. `/closest` is an as-of rule (`find_latest_run_issued_at` with `now=target`): never a run issued after the target, never a fallback when the selected run cannot be read. Run failures and parse exceptions go to `unavailable[]` / `reason`, never a 500. Changing either route updates `api/publication_cache.py` (no-store), `api/map_contract.py` (`_MAP_ROUTES`, `_REVIEW_PATHS`, `_400_PATHS`, `_404_PATHS`, `_OPERATION_LABELS`, `MAP_CONTRACT_VERSION`), the generated `docs/spec/api-v1-map.openapi.json` and the auth matrix together. Tests: `tests/unit/api/test_bafu_forecast_runs.py`, `tests/unit/services/forecast_lab/test_bafu_runs.py`.

Before planning or implementation, inspect the relevant touchpoints below and include them in the task context packet.

**Common touch triggers:**

- a `Pg*Store` write method (`store_*`, `upsert_*`, `update_*`, `transition_*`, `mark_*`, `append_*`, `delete_*`, `register_model`, `archive`)
- transaction / commit scoping or connection lifecycle (`get_connection_rw`, `make_pg_stores`, `setup_production_stores`)
- optimistic locking / version columns / `ConflictError`
- idempotency: `ON CONFLICT` clauses, natural-key unique constraints, dedup on re-run
- JSONB column read/write ((de)serialization of `QcFlag`, id arrays, `band_geometries`)
- PostGIS `geometry` column read/write (`from_shape` / `to_shape`, geoalchemy2 — distinct from the JSONB `band_geometries` on the same `basins` row)
- `ensure_utc` / `UtcDatetime` normalization at the write edge
- `StoreError` / exception classification / SQLAlchemy exception surfacing
- a new store Protocol or a new `Pg*` implementation
- the API acknowledge endpoint or any newly-added API mutation
- schema/DDL changes in `metadata.py` that a write path depends on
- tests exercising store writes, upsert semantics, or the acknowledge route

**Upstream inputs to inspect:**

- who constructs the domain object being written (parse-at-boundary is expected to have already run — most stores do **not** re-validate; `store_raw_observations` is a limited exception that does)
- the injected `sa.Connection` and its transaction mode (API vs flow path — see contracts)
- for cycle-driven writes, the caller in the **Forecast cycle** map (Phase B/B2 inline persistence)
- the relevant table's constraints / indexes in `metadata.py` (unique keys, partial-index predicates, version columns)

**Core implementation touchpoints:**

- store Protocols (`protocols/stores.py`) and their one-to-one `Pg*` implementations under `store/`; every SQL store takes `sa.Connection` by constructor injection and manages no transaction of its own
- connection factories: `get_connection_rw`, `make_pg_stores`, `setup_production_stores`
- version-gated mutation: `PgForecastStore.transition_status`
- upsert / idempotent writers (`store_observations` / `store_raw_observations`, `store_weather_forecasts`, `store_forcing`, `PgAlertStore.upsert_alert`, `store_baselines`, station/group upserts, `register_model`)
- declared tenants (Plan 513): a host's `[tenants.<code>]` (name only, never an id) is created by the `init` step `cli/provision_tenants.py` (`TenantStore.ensure_tenant`, one transaction, sorted codes, name conflict aborts) — touch this when changing `init`'s command chain or its `SAPPHIRE_CONFIG`/overlay wiring in any compose file, the `tenants` table, or `config/declared_tenants.py`; re-run `tests/unit/config/test_declared_tenants.py`, `tests/unit/cli/test_provision_tenants.py`, `tests/unit/deploy/test_compose_declared_tenants.py`, `tests/unit/deploy/test_compose_db_roles.py`, `tests/integration/db/test_provision_tenants.py`; `config/overlays/chwrr-import.toml` must never declare tenants
- station creation (Plan 540 M2): `cli/create_station.py` writes the ONBOARDING row for any writable tenant (dry run default, `--apply`, one `STATION_ONBOARDED` audit row, `list` subcommand); gauge type + datum live on `stations.water_level_gauge_type` / `water_level_sensor_masl` (migration 0087, CHECKs mirrored in `db/metadata.py`, `StationConfig.__post_init__` pairing rules) — touch this when changing those columns, `station_store` read/write, or the datum QC consumers (`services/qc_datum.py` takes the gauge-zero datum for BOTH types; no consumer reads the gauge type); re-run `tests/unit/cli/test_create_station.py`, `tests/unit/types/test_station_gauge_type.py`, `tests/integration/cli/test_create_station_cli.py`
- group model assignment (Plan 540 M5-assign): `cli/assign_group_model.py` + `services/group_model_assignment.py` plan/apply around `create_group_assignment` (dry run default, `--apply`, exit 0/2/3, refuses a model with no `models` row / INACTIVE assignment, identical ACTIVE re-run is a no-op that does not call `create_group_assignment`, a differing ACTIVE assignment is overwritten (time step, priority, created_at), one `MODEL_ASSIGNED` audit row); a `cli/` module on purpose, so the curated operator-script list (Dockerfile, ci.yml, `tools/private_verification_gates.sh`, cicd.md, `test_dockerfile_operator_scripts.py`) is untouched; re-run `tests/unit/cli/test_assign_group_model.py`, `tests/integration/cli/test_assign_group_model_pg.py`
- synthetic onboarding scenario (Plan 540 M3d-1): `services/synthetic_series.py` (pure seeded discharge generator; limits read from the passed-in `QcRuleSet`) and the committed `tests/fixtures/synthetic_station/` (README, `scenario.json` in `create_station` argument form, `discharge_hourly.csv`, `discharge_daily.csv`) — touch this when changing the Swiss built-in discharge rules for the 3600 s or 86400 s groups, `Stage1QualityChecker`, or `create_station` flags; the files change only by a deliberate seed/parameter change recorded in the fixture README; re-run `tests/unit/services/test_synthetic_series.py`
- station readiness report (Plan 540 M4a): `cli/station_readiness.py` + `services/station_readiness.py` (`build_station_readiness`, one `check_*` per fact, reusable by M7a) + `types/station_readiness.py`; READ-ONLY (`SET TRANSACTION READ ONLY`, never committed, no audit row, tenant mismatch looks like an unknown station, exit 0/2); facts only, no verdict, last line `N checks failed, M passed`; the two aggregate reads are `PgObservationStore.fetch_station_summary` (same trusted read predicate as `fetch_latest_timestamp`) and `PgHistoricalForcingStore.fetch_station_summary`; usable-day counting is shared with M3 (`station_observation_load.days_with_value_set`, `USABLE_STATUSES`). Must-not-change: `onboard_nepal qualify` and its `update_station` write stay untouched, and this command must never call a store write. M4b (Plan 540): check 10c `weather_wait_facts` is a counted check (stored data only: lookback days without stored reanalysis, judged only up to `now - ERA5_LAG_DAYS` (8) with the newer days listed as not expected yet, per-role binding state; UTC days ending yesterday; the latest stored cycle outcome line is NOT built because `operational_weather_cache` is keyed by a binding fingerprint and has no read-by-station method). Two optional sections live in `StationReadinessReport.supplementary` and are never counted in `failed()`/`passed()` or the last line: `--check-gateway` (`gateway_data`, one read-only `ecmwf.operational` request per parameter through `build_bounded_operational_api`, key via `load_recap_api_key`; a Gateway or key failure is `UNKNOWN`, never PASS; live call unverified) and `training_samples` (`--model` plus `--start/--end/--time-step-hours [--minimum-samples]`, via `assemble_station_training_data` + `count_training_samples`; training readiness stays separate from operational readiness). Re-run `tests/unit/services/test_station_readiness.py`, `tests/unit/cli/test_station_readiness.py`, `tests/integration/services/test_station_readiness.py`
- station promotion (Plan 540 M7a): `cli/promote_station.py` + `services/station_promotion.py` (`plan_promotion` read-only, `apply_promotion` writes `forecast_targets` + OPERATIONAL + one `STATION_STATUS_CHANGE` audit row on the caller's connection, so the CLI's one transaction makes them atomic). Computes its own eight blocking conditions from M4a's `check_*` fact readers (not from a readiness verdict), lists ALL failing ones, derives the models from the station's ACTIVE station and group assignments (no `--model`). Dry run always allowed; `--apply` needs `[deployment] promotion_allowed = true` (`DeploymentIdentityConfig.promotion_allowed`, default false) and the dry run prints when apply would be refused. Must-not-change: no `--dry-run` / `--confirm-shared-host` flag; `PgStationStore` stays untouched; the dashboard button (M7b) is a separate plan. Re-run `tests/unit/services/test_station_promotion.py`, `tests/unit/cli/test_promote_station.py`, `tests/unit/config/test_deployment_identity.py`, `tests/integration/cli/test_promote_station_pg.py`
- station targets and forecast source (onboarding-targets plan T1/T5): `cli/declare_station_targets.py` (exactly one `--target` from `PROMOTION_TARGETS`, which `promote_station --target` shares; ONBOARDING stations only; the target must be measured or `discharge` derivable from a measured `water_level`; writes `forecast_targets` only, never the status; one `STATION_TARGETS_DECLARED` audit row) and `cli/bind_station_forecast_source.py` (`--nwp-source icon_ch2_eps|ifs_ecmwf`; ONBOARDING RIVER stations only; one ACTIVE BASIN_AVERAGE FORECAST binding built by `services/station_weather_binding.py::FORECAST_BINDING_BUILDERS`, whose `ifs_ecmwf` entry delegates to `nepal_onboarding.forecast_binding` so the later Nepal full setup accepts it unchanged; `plan_forecast_binding` refuses any non-identical FORECAST binding and the same source in another role; one `STATION_WEATHER_SOURCE_BOUND` audit row written after the store call). Both: dry run default, `--apply`, `resolve_run_principal` + `enforce_tenant_isolation` with the refusal row committed (the `TenantIsolationError` is handled inside `engine.begin()`), exit 0/2/3. Promotion reads station AND group ACTIVE assignments and needs one non-fallback model (condition 4), relaxes condition 5 to exactly one ACTIVE FORECAST binding only when every active model is installed and declares no dynamic weather features, and adds condition 8 (`--target` must be a declared target). `flows/operational_weather_prepare.py` records an empty requirement for station-scoped weather-free pairs (T6) instead of raising — touch this when changing `_active_models`, the weather condition, `prepare_weather_refresh` scheduling or the audit types; do not widen `store/station_store._KNOWN_FORECAST_SOURCES`; re-run `tests/unit/cli/test_declare_station_targets.py`, `tests/unit/cli/test_bind_station_forecast_source.py`, `tests/unit/services/test_station_promotion.py`, `tests/unit/services/test_station_readiness.py`, `tests/unit/flows/test_radiation_weather_prepare.py`, `tests/unit/flows/test_selected_weather_cycle.py`, `tests/integration/cli/test_declare_station_targets_pg.py`, `tests/integration/cli/test_bind_station_forecast_source_pg.py`, `tests/integration/cli/test_promote_station_pg.py`, `tests/unit/types/test_enums.py`
- observation load (Plan 540 M3a): `cli/load_station_observations.py` (`water-level`, `discharge`; dry run default, `--apply` writes via `PgObservationStore.store_raw_observations` plus one `OBSERVATIONS_LOADED` audit row; write authority via `resolve_run_principal` + `enforce_tenant_isolation` on `station.tenant_id`; exit 0/2/3) over the pure `services/station_observation_load.py` (`ObservationValueKind`, `parse_observation_csv`, `to_raw_observations`, `DatumRequiredError`); stored level = datum + reading (staff) or sensor elevation - reading (bridge sensor) — touch this when changing the gauge columns or the stored-level convention; never edits live ingest; **Plan 540 M3b** runs Stage 1 QC on load through `services/station_observation_qc.py::run_stage1_qc` — a deliberate COPY of `flows/ingest_observations.py::_evaluate_qc_window` (+ the logic of its private `_aggregate_qc_status`), a QC caller that must stay in lockstep with it: change either and the parity test `tests/unit/services/test_station_observation_qc.py::TestParityWithLiveIngest` must still pass (it is the only drift guard); exit 3 on rule version `1.2-datum-skip`, any zero-rule group (unless `--allow-unchecked`), or stale QC; **Plan 540 M3c** adds `rating` (parse and validate a rating CSV via `services/station_rating.py::parse_rating_csv`, stage converted like the observations; one `RATING_CURVE_STORED` audit row; an active curve needs `--supersede`, which calls `supersede_curve` and bumps the version) and `derive-discharge` (`RatingConverter.convert` over stored measured `water_level`, out-of-range levels skipped and counted, stored as `rating_curve_derived` with `rating_curve_id`, then the same Stage 1 QC with `datum=None`, rule version `1.2`; a refused QC rolls back like the loaders) — touch this when changing `RatingConverter` clamping or the rating tables; derive reads only passed/unchecked levels (`USABLE_STATUSES`) and counts failed, suspect and raw ones; the read inventory in `tests/unit/services/test_unchecked_observation_policy.py` pins it; also re-run `tests/unit/services/test_station_rating.py`, `tests/unit/cli/test_load_station_rating.py`, `tests/integration/cli/test_load_station_rating_pg.py`, re-run `tests/unit/services/test_station_observation_qc.py`, `tests/integration/cli/test_load_station_observations_pg.py`, `tests/unit/services/test_station_observation_load.py`, `tests/unit/cli/test_load_station_observations.py`, `tests/integration/cli/test_load_station_observations_cli.py`, `tests/unit/types/test_enums.py`
- tenant-scoped station/group writes (Plan 147 Slice A): `stations.tenant_id`/`station_groups.tenant_id` are canonical and `NOT NULL`; `station_group_members.tenant_id` is bound by TWO composite FKs (`(station_id, tenant_id) -> stations(id, tenant_id)`, `(group_id, tenant_id) -> station_groups(id, tenant_id)`) so `PgStationGroupStore.store_group`/`add_station_to_group` structurally reject a cross-tenant membership (`IntegrityError`, not a Python check) — touch this when changing group membership writers or the `tenants` table; `fetch_group_by_name` now takes a `tenant_id` (name is unique per tenant, not globally)
- plain-insert / append-only writers (`store_hindcast`, `store_state`, `store_config`, `append_health_record`) — and `store_forecast`, which is a plain insert only when the natural key is FREE; otherwise it classifies the re-run (Plan 327, see contracts below)
- append-only audit writer: `PgAuditLogStore.append_entry` (Plan 147 Slice B) — ONLY an insert, no update/delete method on the class or the `AuditLogStore` Protocol; append-only is additionally enforced at the DB by a role-independent `BEFORE UPDATE OR DELETE` trigger (migration `0046`) that RAISEs for every role including the table owner, so it holds even before the scoped DB roles exist (Slice D). Deliberately takes NO `transaction_factory` and opens no transaction of its own — it executes on the SAME `sa.Connection` the caller passes in, so a caller sharing one externally-owned `conn.begin()` across a domain mutation store AND this store gets atomicity "for free" (a failed audit INSERT rolls back the paired domain mutation, since both share one SQLAlchemy transaction) — no repo-wide connection refactor. A REJECTED write instead persists its rejection event (attempted `event_type` + `detail.outcome="rejected"`) in a SEPARATE, independently-committed transaction after the domain rollback. Slice C wired the first call sites (`cli/access_tokens.py::create_token`/`revoke_token`/the `create-admin` bootstrap — token insert + `API_KEY_CREATED`/`API_KEY_REVOKED` audit row in ONE `engine.begin()` transaction, CLI-side, no `PgAuditLogStore` needed for `list_tokens` which is read-only); Slice E's onboard/promote/assign + rejection call sites are still unwired — touch this when adding a new audited mutation or changing the `audit_log` schema/enums (`types/enums.py::AuditEventType`/`AuditActorType`, `types/auth.py::AuditEntry`)
- atomic two-table CTE writer: `PgBasinStore.store_basin` (v1 — Plan 120 Task 0A) writes the `basins` projection row AND its paired `version=1` `basin_versions` row in ONE data-modifying CTE, so the pair is atomic even on an AUTOCOMMIT connection — NOT a plain single-table insert; touch this when changing basin write/version semantics
- polygon binding writer: `RecapGatewayPolygonStore.store_binding` keeps basin-average replacement atomic through the existing station-only partial unique index. Its arbiter predicate must remain the trusted SQL literal `spatial_type = 'basin_average'`, not a bound parameter: PostgreSQL generic prepared plans cannot infer this partial index from a parameterized predicate. Values remain bound; elevation-band rows retain the three-key PK upsert. Route changes through `tests/integration/store/test_recap_gateway_polygon_store.py`, including the migrated-index/default-21/prepared-generic regressions, and the basin importer persistence/idempotency/service modules. Do not replace this contract with a preparation-policy workaround or a broad station-only unique index.
- correction (upsert) writer: `PgBasinStore.update_basin_from_package` (Plan 120 Task 2C, fixer round) — the SEPARATE path for a NEW `package_id` over an EXISTING `(network, code)`; stamps the prior current `basin_versions` row's `superseded_at` BEFORE appending the new `version+1` row (order load-bearing for `uq_basin_versions_one_current_per_basin`), then refreshes the `basins` projection — as of the fixer round this triple runs as ONE chained-CTE statement (like `store_basin`'s new-basin insert), NOT three sequential `execute()` calls, so it is atomic even on an AUTOCOMMIT connection
- additive attribute-only writer: `PgBasinStore.merge_namespaced_attributes` (Plan 155 T1b) — a THIRD basin-write path, deliberately separate from `store_basin`/`update_basin_from_package`: a JSONB `||` merge into `basins.attributes` only, no new `basin_versions` row, no `material_change`, no affected-artifact set. Structurally guarded to reject any key not carrying the hardcoded `"caravan:"` prefix (D15) — NOT a caller-suppliable parameter (round-2 fixer minor: an exposed `prefix` argument previously let `prefix=""` defeat the guard entirely) — so it cannot touch an existing non-namespaced attribute even by mistake; this is what makes skipping the supersede/flag machinery sound. **Reads the basin's current attributes via `SELECT ... FOR UPDATE` before comparing (fixer round 4 MAJOR fix)** — the prior plain `SELECT` was a check/update race: two concurrent imports could both observe "no existing key" and the second's write would silently win over the first's; the row lock forces the second caller to block until the first commits, then re-compare against the NOW-current row, so the conflict this method promises to raise is actually observed. Only closes the race for callers running inside a real transaction (`store/_helpers.py::require_real_transaction`) — meaningless on AUTOCOMMIT, where the lock releases the instant the `SELECT` completes. Orchestrated end-to-end by `store/caravan_import.py::import_caravan_attributes` (the flexible, internal, still-ungated building block — joins Caravan's `caravan_camels_ch_<code>` parquet rows onto `("bafu", code)` stations, network hardcoded rather than caller-suppliable, fixer round 4 minor fix; refuses to run at all — via the shared `store/_helpers.py::require_real_transaction` — unless `basin_store.connection` is inside a real, non-AUTOCOMMIT transaction; its `required_static_names` exit gate is scoped to the caller-supplied `expected_codes` MANIFEST, never the source parquet — the two must be supplied together or the call raises immediately, round-2 review BLOCKER fix). **The only PRODUCTION entrypoint is `store/caravan_import.py::run_operational_caravan_import`** (fixer round 4 BLOCKER fix) — `expected_codes` and `required_static_names` are mandatory, no-default, and additionally checked non-empty at runtime, closing the "both omitted (or both empty) silently writes with no validation" bypass the review found in `import_caravan_attributes`'s own lenient defaults; do not call `import_caravan_attributes` directly from a flow. Touch this when changing additive-vs-correction write semantics for basin attributes.
- package-level write orchestration: `store/basin_importer.py::import_basin_package` (Plan 120 Task 2A/2C, the Task 2B package-driven population) — the canonical write pipeline (package provenance row first — but only on the run that actually writes a basin, see below — then per-basin new-insert-via-`store_basin` or correction-via-`update_basin_from_package`, then the accepted station's `stations.basin_id` binding, then the §5a `basin_average` replace via `RecapGatewayPolygonStore.store_binding` LAST); idempotency is **basin-aware, not package-aware** (fixer round, blocker, 2026-07-23 — see `_basin_needs_import`): a basin is skipped only when its own current `basins.package_id` already equals this run's `package_id`, so a basin held on an earlier run over the identical package is still imported once it becomes accepted, even though `_resolve_package_provenance` (the renamed, now PURELY-immutability `_package_import_decision`) already finds a matching provenance row for this `package_id`+fingerprint. `_resolve_package_provenance` still raises `BasinPackageRejectedError` on a reused `package_id` with a differing fingerprint (including a manifest-only mutation). **Transaction contract (fixer round, blocker):** `import_basin_package` refuses to run — before writing anything — unless `conn` is genuinely inside a non-AUTOCOMMIT, already-open transaction (`store/_helpers.py::require_real_transaction` — extracted to a shared helper in Plan 155's round-2 fixer round so `store/caravan_import.py::import_caravan_attributes` enforces the identical guard); a production AUTOCOMMIT connection (`flows/_db.py::setup_production_stores`) does NOT become safe just by calling `conn.begin()` on it (verified empirically — statements still commit independently). The caller satisfying this contract is `services/basin_importer.py` (Task 3A, below) — it always acquires its own connection via `engine.begin()`, never the shared production AUTOCOMMIT connection.
- station operational-identity binding: `PgStationStore.assign_basin` + `store/basin_importer.py::_assign_station_basin` (fixer round, major) — every accepted basin import/correction binds the matched station's `stations.basin_id` to the imported basin; a station already bound to a DIFFERENT basin raises `BasinPackageRejectedError` rather than silently remapping. Touch this when changing station↔basin identity semantics — `services/training_data.py::assemble_station_training_data` and `store/model_artifact_lineage.py::record_artifact_basin_lineage` both resolve a basin exclusively via `stations.basin_id`, never via the package.
- top-level import orchestration + acceptance report: `services/basin_importer.py::import_loaded_basin_package` / `import_basin_package_from_directory` (Plan 120 Task 3A) — the ONLY caller of `store/basin_importer.py::import_basin_package` outside its own tests. `import_loaded_basin_package` runs the write pipeline inside a SAVEPOINT (`conn.begin_nested()`) so a caught `BasinPackageRejectedError` never leaves the caller's outer transaction in Postgres's aborted state; `import_basin_package_from_directory` (the `python -m sapphire_flow.cli.import_basin_package` entrypoint) opens that outer transaction via `engine.begin()`. Touch this when changing the accepted/onboarding_held/rejected report shape (`types/basin_package.py::BasinPackageImportReport`) or the CLI's station-resolution wiring (`PgStationStore.fetch_station_by_code`, network-scoped).
- filesystem-plus-DB writers with separate failure domains: `PgModelArtifactStore.store_artifact`, `ZarrNwpGridStore.archive`
- JSONB (de)serialization helpers (`_serialize_flags` / `_deserialize_flags` and the per-store id-array builders)
- PostGIS geometry (de)serialization for `basins.geometry` (`from_shape` / `to_shape`)
- read-side UTC normalization (`utc_from_row` / `utc_or_none` in `store/_helpers.py`)
- the single API write route (`api_alerts` acknowledge handler) and its error mapping (`errors.py`)

**Downstream consumers to inspect when behavior changes:**

- Prefect flow callers that assume a write is atomic, idempotent, or fail-loud (forecast cycle, ingest, hindcast, training)
- flow-side readers of already-written rows (`compute_skills`, `services/onboarding`) that consume `hindcast_store` / `observation_store` output — check these, not just write-atomicity callers, when a JSONB shape or table schema changes
- API / dashboard readers if a written schema or JSONB shape changes
- the acknowledge route if `AlertStore` write semantics or `Alert` status states change
- retry / re-run logic in callers that catches on `SapphireError` (raw SQLAlchemy exceptions leak past the store — see contracts)
- tests / fixtures asserting upsert-vs-duplicate behavior, version conflict, or serialized JSONB shape

**Contracts that must not change silently:**

- **Transaction scope differs by caller and is not symmetric.** API writes run inside `engine.begin()` (one commit/rollback per request); flows run on an AUTOCOMMIT connection, so **each statement commits on its own** and multi-statement writes are **not atomic as a unit** — `store_hindcast`, `store_group` (group + members), and `store_artifact` (filesystem then DB row) can partial-write on a crash. Diff `_db.py` before assuming a change relies on atomicity. ⛔ **`store_forecast` is the EXCEPTION and was listed here in error** (corrected by Plan 327 T2): `PgForecastStore` defaults `self._begin` to `conn.engine.begin` (`store/forecast_store.py`), so header, values, evidence and blobs share ONE transaction whatever the caller's connection mode — proven by `tests/integration/store/test_forecast_store.py::test_values_insert_failure_rolls_back_header`, and migration `0028` cleaned the historical orphans. A forecast header without its values **cannot occur**; do not build repair paths for one.
- **Optimistic locking exists only on `forecasts.version`** (`transition_status`, the sole `ConflictError` caller). `transition_artifact_status` and other status flips have **no CAS guard** — do not assume a `transition_*` name implies conflict detection; diff the specific method.
- **`store_forecast` classifies a re-run before inserting** (Plan 327). The table carries a partial unique index (`uq_forecasts_station_model_issued_param`, `WHERE status <> 'superseded'`), **reachable since Plan 328 T1 / migration `0058`** added `ForecastStatus.SUPERSEDED` and widened the `forecasts.status` CHECK (`ck_forecasts_status`). ⛔ The predicate itself was NOT changed — it became reachable, which is what lets a replacement occupy the natural key its predecessor held. A write whose natural key `(station_id, model_id, issued_at, parameter, data_use)` already exists is classified by `services/forecast_retry.py::classify_forecast_retry` (the ordered decision table, first match wins): **row 4 (identical)** returns the STORED `ForecastId`, writes nothing and raises nothing; **rows 1 and 2, plus TEST-only row 5** (`SUPERSEDING_ROWS`; see Plan 327's data-use amendment for ordering) mark the stored row `superseded` and insert the replacement IN THE SAME TRANSACTION, returning the replacement's id; **row 3** (`REFUSING_ROWS`) raises `ForecastRetryConflictError`. ⛔ Reference the rows BY NUMBER — Plan 327 § D1 and its data-use amendment are the canonical conditions, and every prose restatement of them so far has drifted. ⛔ Evidence state is NOT consulted — every forecast carries an incomplete-evidence marker, so classifying on it would refuse every resume. ⛔ The superseded row's evidence and blobs are NEVER touched: migration `0057`'s triggers reject `UPDATE`/`DELETE`/`TRUNCATE` on both evidence tables.
- **CURRENT reads exclude a superseded forecast; BY-ID reads keep it** (Plan 328 T3). `fetch_latest_forecast`, `fetch_forecasts_for_cycle`, `fetch_latest_uncombined_issued_at` and an unfiltered `fetch_forecasts_in_range` all filter on `status <> 'superseded'` — the first two had **no status filter at all** before this plan, and the Forecast Lab calls both and takes the first candidate (`services/forecast_lab/db_sources.py`). ⛔ `fetch_forecast`, `fetch_evidence` and `fetch_forecast_summaries` are DELIBERATELY unfiltered by lifecycle status (still bound to store `data_use`): the evidence is permanent, so the forecast carrying it must stay readable, and the record listing is where its id is discovered. A new reader of `forecasts` must state which side it is on.
- **`ForecastRetryConflictError` and `DeliveryCollisionError` are semantic pre-write refusals.** Plan 038 D5 still governs unrelated SQLAlchemy failures. The DHM curve-delivery delete also translates a dependent-record FK failure into an actionable error; the caller rolls back the complete replacement transaction.
- **A refused (row 3) forecast must not be alerted on — via TWO mechanisms, because one cannot reach a combination.** `store_forecast`'s return value is discarded by `flows/run_forecast_cycle.py` and Phase C alerts on the in-memory ensemble. A refused INDIVIDUAL model is dropped from `all_ensembles` (`_drop_refused_ensembles`). 🔴 A refused COMBINATION (`_pooled`/`_bma`) is **never a key in that dict** — it holds the contributors, and `PooledEnsembleStrategy` rebuilds the pool from them — so deleting it there is a silent no-op; instead the `(station, parameter)` pair is passed to `check_station_alerts(refused_combinations=...)`, which forces PRIMARY for it and logs `alert.strategy_degraded` with `reason="combination_refused"`. A new store-refusal path must cover both or the cycle acts on content the store would not keep.
- **A resumed contributor must be rebound before a combination's evidence is built.** `capture_combined_evidence` copies each contributor's in-memory `forecast_id` AND `evidence_sha256`, and `_combined_contributor_gap` checks both against PERSISTED evidence. The flow's `_persist_forecast` re-fetches the persisted evidence (fetching the forecast does not hydrate it) and rebinds both. Honest historical absence — a contributor predating migration `0057` — still yields `contributor_evidence_not_persisted`, correctly, and must not be suppressed.
- **Idempotency is uneven.** Some writers upsert on real natural-key constraints; others (`store_hindcast`, `store_state`) have **no natural-key dedup** and silently duplicate rows on re-run. Verify the target table's constraint in `metadata.py` before assuming a re-run is safe.
- **Pg stores normally propagate SQLAlchemy exceptions**; `PgRatingCurveStore.delete_delivery_curves` translates a dependent-record `IntegrityError` for the scoped DHM replacement. `PgObservationStore` preflights natural-key delivery collisions and raises `DeliveryCollisionError` before writing the batch. `StoreError` still belongs to Zarr or caller/service paths.
- **`ensure_utc` is applied on read, never re-asserted on write.** Correctness depends on `UtcDatetime` being normalized upstream (parse-at-boundary); there is no defense-in-depth at the write edge. Flag any write path that could receive a non-boundary-constructed datetime.
- **JSONB (de)serialization is hand-rolled and unguarded on read** (`_deserialize_flags` assumes fixed keys). Changing a JSONB shape is a silent cross-version compatibility hazard for existing rows.
- **The API acknowledge endpoint is removed from the v1.0 surface (Plan 147 Slice C, G4) — `POST /alerts/{id}/acknowledge` now unconditionally returns 501**, closing the previously-noted no-auth/self-asserted-`acknowledged_by`/race hazard by removing the endpoint rather than re-authoring it. It returns with the v1.x session-token/Flow-3 dashboard stack. The underlying `PgAlertStore.acknowledge_alert` store method and its non-atomic two-connection RO-then-RW pattern are UNCHANGED and still exist for that future reactivation — re-verify atomicity when the endpoint is reinstated.
- Declared Protocols `ForeignForecastStore` and `ForecastAdjustmentStore` have **no `Pg*` implementation**. `PgRatingCurveStore` and `PgObservationStore` implement delivery-scoped reads/deletes; the import and QC commands share one caller-owned transaction and lock the CHWRR tenant row before mutation.
- **`merge_namespaced_attributes`'s additive-only contract is deliberate, not an oversight.** A caller reaching for the correction branch (`update_basin_from_package`) to add Caravan attributes would wholesale-replace `attributes`/geometry/area and flag every incumbent artifact as `material_change` — exactly what Plan 155 T1 exists to avoid (incumbent CAMELS-CH-trained artifacts must see unchanged inputs). Do not "simplify" the two write paths into one.
- repo-specific Task Exit Gate still applies before PR approval

**Suggested verification:**

- store unit test for the changed write method: happy-path insert + the re-run case (upsert-dedup vs. duplicate vs. raised driver exception — whichever the table actually guarantees)
- optimistic-lock regression on `transition_status` (concurrent version mismatch → `ConflictError`) when touching version semantics
- round-trip test for any changed JSONB shape (serialize → deserialize → domain equality), including a legacy/malformed-row read if shape changed
- atomicity-intent test or explicit note for any new multi-statement flow-path write
- acknowledge-route test (400 / 404 / 409 branches) if touching that endpoint or `AlertStore` write behavior
- forecast-cycle integration test if the write is cycle-driven (cross-reference the **Forecast cycle** map's store-failure regressions)
- full Task Exit Gate for implementation PRs

**Context packet reminder:**

When this map applies, the context packet should name:

- which touch trigger applies, and whether the write is API-path or flow-path (transaction mode)
- which upstream constructor is trusted to have parsed/normalized the domain object
- which downstream consumers (flow callers, flow-side readers, API/dashboard readers, retry logic) are affected or explicitly unaffected
- which contracts (transaction asymmetry, version-guard scope, idempotency guarantee, exception surfacing, UTC-on-write, JSONB shape) are at risk
- which focused tests will prove the change

### Touchpoint map: Prefect / Docker / deployment

- Persistent installation preview: `tools/deployment_install.py` reuses the
  existing profile/rehearsal preparation checks, then verifies its own finite
  retained recipe. `tests/unit/tools/test_deployment_install.py` covers external
  CLI/Compose, private reports, credential aliases, source identity and transform
  drift. Preserve no-daemon/no-secret-read preview and the rehearsal's separate
  destructive-cleanup contract. Administrator instructions live in
  `docs/deployment/profile-installation.md`; credential delivery in
  `docs/secrets-bootstrap.md`. Retained runtime is in
  `tools/deployment_install_runtime.py`, private state/fingerprints in
  `tools/deployment_install_state.py`, and container checks in
  `cli/deployment_install.py`. Shared paused-state checks live in
  `cli/deployment_checks.py`; rehearsal and installation guards remain separate.
  Run installation runtime/state tests and both helper suites. Preserve stop
  availability without secrets, no init/recreation on start, original deliveries,
  read-only verify and no destructive persistent cleanup. Hosted real-container
  qualification is `tests/integration/test_deployment_install.py`; it reuses the
  existing CI images and has test-only owned-resource destruction. Keep its
  execution and safe-summary steps in `tools/ci_attest.py` producer inventory
  and refresh the reviewed workflow hash. Separate release/host reboot evidence
  is recorded in the persistent-installer guide; do not extend it to untested
  releases, host setups or credential-delivery mechanisms.

- Private rehearsal preview: `tools/deployment_rehearsal.py` consumes the existing
  checker's typed evaluated render; `tests/unit/tools/test_deployment_rehearsal.py`
  covers real external CLI/Compose, protected-input aliases, drift, source identity
  and the finite transform. Preserve no-daemon/no-secret-read preview, safe JSON,
  existing checker/smoke contracts and `docs/deployment/profile-rehearsal.md`.
  Runtime/recovery lives in that tool; guarded pool/job/history/API checks live in
  `src/sapphire_flow/cli/deployment_rehearsal.py`. Preserve paused pools before
  init/workers, in-process token confinement, finite transform, no-build/no-pull,
  bounded cleanup and daemon+label guards. Unit fault tests plus opt-in
  `tests/integration/test_deployment_rehearsal.py` cover the separate runtime gate;
  the hosted Aquacast CI job builds both variants and uploads only a safe summary.
  Existing registrar/auth/runtime recipes and synthetic forecast smoke stay unchanged.

Use this map when a task touches the **infra/ops** layer that *runs* the flows (not the flow logic): Prefect deployment registration / scheduling / work-pools / concurrency, the Docker build, the `docker-compose` topology + overlays, the Caddy edge, the entrypoint, DB migrations, the `VERSION` / `.env` deploy convention, or the Mac-mini launchd host. For *what a flow does* once it runs, use the **Forecast cycle / assignment selection** and **Persistence / API write path** maps. Authoritative detail lives in `docs/standards/orchestration.md`, `docs/standards/cicd.md`, `docs/standards/security.md` — this map routes into them, it does not restate them. **Aspirational-vs-real is this layer's core hazard:** several standards-doc items are not implemented (and a few implemented flows are undocumented) — flagged below; verify before depending on one. File paths are named directly here because they *are* the routing targets.

Before planning or implementation, inspect the relevant touchpoints below and include them in the task context packet.

**Common touch triggers:**

- Prefect deployment registration, schedules, work-pools, concurrency limits
- Dockerfile change (builder/runtime stage, base-image pin, non-root user, apt deps) — CI CVE-gate + wheel-guard live in `.github/workflows/ci.yml`
- `docker-compose.yml` service / volume / network / secret / capability / `mem_limit` change, or any overlay file
- public routing / domain / TLS / security headers — `caddy` service + `Caddyfile`
- container entrypoint (`docker/entrypoint.sh`) or DB init (`docker/init-db.sh`)
- Alembic migration sequencing at deploy (the one-shot `init` service)
- the `VERSION` / `.env` convention or the build-then-`up -d` flow
- the NWP on/off toggle — `SAPPHIRE_REQUIRE_NWP` (compose-overlay env) **and** `[adapters.weather_forecast].enabled` in the `SAPPHIRE_CONFIG_OVERLAY` TOML (e.g. `config/overlays/mac-mini.toml`) — two distinct layers
- Mac-mini host startup / watchdog (`scripts/launchd/*`, `scripts/bootstrap-mac-mini.sh`)
- a new flow that must be registered / scheduled / pool-routed

**Upstream inputs to inspect:**

- `docs/standards/orchestration.md` (pools, scheduling, concurrency — its v0-vs-v1 caveats decide what is real), `docs/standards/cicd.md` (compose, volumes, migrations, tagging, upgrade/rollback, per-pool limits), `docs/standards/security.md` (non-root, capabilities, secrets)
- `docs/deployment/mac-mini-staging.md` — the live-host runbook
- `.env` — operators persist the public Compose identity triple: `VERSION`, `SAPPHIRE_RELEASE_VERSION`, and `SAPPHIRE_SOURCE_REVISION`; secret bytes in the same file must not be printed, sourced by agent-authored scripts, or copied into rollback evidence

**Core implementation touchpoints:**

- **Deployment registration**: `register_deployments` (`src/sapphire_flow/cli/`) — a hand-rolled registrar (**no `prefect.yaml`**; uses `afrom_source().adeploy()`) that registers flows + creates pools + sets schedules/concurrency, run idempotently as the compose `init` service. Env options: `SAPPHIRE_SKIP_DEPLOYMENTS` (opt out; unknown name is an error), `SAPPHIRE_ONLY_DEPLOYMENTS` (register only these; unknown name is an error; rejected together with the skip list; logs `deployments.subset`), `SAPPHIRE_FLOW_SOURCE_ROOT` (flow source path, default `/app`; set to a checkout for sandbox registration). It, not the standards tables, is the source of truth for what is deployed. Plan 805 A5a: `forecast-cycle-shadow` (same flow, `model_ids` pinned on every registration, forecast overlay and job variables kept like `forecast-cycle`; the name-keyed set `FORECAST_DEPLOYMENTS`) is scheduled only by `SCHEDULE_FORECAST_CYCLE_SHADOW` (empty default = no schedule; `docker-compose.yml` `init` forwards it) and skipped by `docker-compose.nepal-cloud.yml`; its cron offset against the daily cron is held by `TestShadowForecastDeployment` (`orchestration.md` § Sub-daily shadow forecast deployment). Plan 805 A10c: `fill-bafu-hourly-gaps` (ingest pool, dry run by default) is scheduled only by `SCHEDULE_FILL_BAFU_HOURLY_GAPS` (empty default, forwarded by `docker-compose.yml` `init`, in `.env.example`) and skipped by `docker-compose.nepal-cloud.yml`; `TestFillBafuHourlyGapsDeployment` (`orchestration.md` § BAFU hourly gap fill deployment).
- **Work pools**: `default` and `ingest` only. The `ops`/`training`/`hindcast` split in `orchestration.md` is **aspirational**; conversely `ingest_weather_history_flow` and (Plan 146) `ingest_recap_reanalysis_flow` are implemented + scheduled but **absent from the main Flow-to-Prefect mapping table** — both are documented in their own `orchestration.md` § "Rolling-window ingest flows" subsection instead — drift runs both ways; verify which table you're reading before depending on it.
- **Schedules / concurrency**: cron + env overrides + `concurrency_limit` in `register_deployments`; the only implemented named-resource slot is `model_training:{model_id}`. The `db_bulk_write` / `observation_write` slots, `retries=`, and `ThreadPoolTaskRunner(max_workers=)` in `orchestration.md` are **aspirational** — Prefect 3 defaults apply.
- **Docker build**: two-stage `Dockerfile` (builder + slim non-root runtime; rationale in `cicd.md`). Net-new facts: **`git` is required in the builder** for the git-pinned `forecastinterface`; the current base image is **`python:3.14.11-slim`** in both stages; `Dockerfile` holds the authoritative digest and active standards describe that same base. **Plan 218**: the runtime stage also ships a CURATED set of operator scripts at `/app/scripts` (`import_caravan_attributes.py`, `onboard.py`, `backfill_meteoswiss_history.py`, `backfill_era5_land_history.py`, `validate_forcing_reference.py`, `create_station_group.py`) — **not** all of `scripts/`; adding a new operator script to that set is a deliberate Dockerfile edit, not automatic (`tests/unit/deploy/test_dockerfile_operator_scripts.py` locks the curated list).
- **Entrypoint**: `docker/entrypoint.sh` drops to non-root via `gosu` (rationale in `security.md`) and splices a password into the DB URLs. **Plan 147 Slice D**: the secret file it reads is now NAMED (`$DB_PASSWORD_SECRET`, default `/run/secrets/db_password`) — each service's compose entry points it at its OWN credential (owner / `sapphire_api` / `sapphire_worker`), so no app container can reconstruct another service's password. `docker/init-db.sh` still only creates the separate `prefect` DB (fresh-volume-only, `docker-entrypoint-initdb.d`) — it does NOT create the scoped app roles; that is `docker/bootstrap-roles.sh` (below), run by `init` on EVERY deploy, not just first boot.
- **DB role bootstrap** (Plan 147 Slice D): `docker/bootstrap-roles.sh` + `docker/bootstrap-roles.sql`, run by the `init` service AFTER `alembic upgrade head`, idempotently create/update the scoped `sapphire_api`/`sapphire_worker` roles + their per-table grants (`conventions.md` § Service users has the matrix; `cicd.md` § DB role bootstrap has the runbook). `sapphire_prefect` is UNCHANGED — `prefect-server` still connects with the owner credential.
- **Operator role for delivery replacement** (Plan 510): `sapphire_operator` — bootstrapped `NOLOGIN` by `docker/bootstrap-roles.sql`, login only from the overlay-only secret (`docker-compose.operator.yml`, which also defines the `operator` service and adds the secret to `init`); its rows are limited by the guard triggers of migration `0067` (`session_user`-keyed, schema-qualified, `search_path` pinned) and the bootstrap grants it nothing while any guard trigger is missing or not enabled. Routing: `docs/standards/security.md` § Three levels of database identity, `cicd.md` § Operator role for delivery replacement (activation, rotation, the `init`-independent emergency revoke, rollback), `tests/integration/db/test_operator_grant_matrix.py` (the measured grant matrix) + `test_operator_role.py`.
- **Compose topology**: `docker-compose.yml` — services (`postgres`, `prefect-server`, `prefect-worker`, `prefect-worker-ingest`, `api`, `caddy`, one-shot `init`), named volumes, `backend`/`frontend` nets, `cap_drop:[ALL]`, and `image: sapphire-flow:${VERSION:?…}` on every built service **except `prefect-worker`, which since Plan 262 T2 builds its OWN `sapphire-flow-aquacast:${VERSION}` tag** (the only image carrying the `aquacast` extra / torch) — so a deploy builds TWO images, and a change to the `x-app-build` anchor reaches the other four ONLY. The built services are `prefect-worker`, `prefect-worker-ingest`, `prefect-worker-backup`, `api` and one-shot `init`. **Three file-based DB password secrets** (Plan 147 Slice D): `db_password` (owner — mounted only into `postgres`/`prefect-server`/`init`), `sapphire_api_db_password` (mounted into `api` + `init`), `sapphire_worker_db_password` (mounted into both workers + `init`) — `api`/the workers mount ONLY their own role's secret. **All built services are `read_only: true`** — a new write path needs an explicit `tmpfs:` / volume or the container fails at start.
- **Caddy edge**: `caddy` + `Caddyfile` — 80/443, `SAPPHIRE_DOMAIN`-gated TLS, CSP + security headers (no HSTS). The Prefect UI is **not** proxied (SSH-tunnel only); new public routes go here.
- **Overlays**: `docker-compose.dev.yml`, `docker-compose.staging.yml`, `docker-compose.macmini.yml` — **not auto-merged**; the exact `-f` set is chosen per invocation.
- **Overlay-only secrets**: the operator secret (`docker-compose.operator.yml`) follows the recap-key precedent — never in the base file, where a missing `file:` secret stops the service. When merging overlays for `init` (declared tenants, Plan 513), keep the host overlay AND add the operator overlay; `test_compose_declared_tenants.py` merges base + Mac-mini + operator.
- **DB migrations**: `alembic/versions/` + `alembic.ini`, run as `alembic upgrade head` in the `init` service, as the DB OWNER role, before the role bootstrap and registration. `sapphire_api`/`sapphire_worker` have no DDL privilege — a migration run under a scoped role fails closed.
- **Host startup (Mac mini)**: `scripts/launchd/*.plist` → `start-sapphire.sh` (the sole `docker compose … up -d` per reboot), `install-launchd.sh`, `bootstrap-mac-mini.sh`; the watchdog surface = `src/sapphire_flow/ops/watchdog.py` + `scripts/launchd/watchdog.sh` + operator-created host secrets `secrets/slack_webhook_url` and (Plan 163) `secrets/deadman_url` + a manually-installed `newsyslog` log-rotation conf. The `cicd.md` systemd unit is an **illustration, not shipped**. Plan 163 adds an off-box dead-man's-switch heartbeat (Healthchecks.io) posted after every tick that completes and persists — feature-off when `secrets/deadman_url` is absent (dev/CI) — and hardens all four outbound HTTP call sites (health probe, BAFU-detail probe, Slack POST, dead-man POST) against `httpx.InvalidURL`/`OSError`/`UnicodeError`, none of which `httpx.HTTPError` alone covers; the guarded boundary also covers owned-`httpx.Client` cleanup (`finally`-block `close()`), not just the request. **Plan 116** adds a THIRD freshness block (`forecast_freshness_probe`, `consecutive_forecast_freshness_failures` hysteresis counter) probing `PipelineCheckType.FORECAST_FRESHNESS` — the forecast cycle (`flows/run_forecast_cycle.py`) emits that record itself (CRITICAL when a run persists zero forecasts, OK otherwise; a run invoked with an explicit `cycle_time`, i.e. backfill/replay, emits none; a group-path `StoreError` — total or mid-cycle-partial — emits a forced-CRITICAL record using `forecasts_stored` as it stands at that moment and then RE-RAISES, so the watchdog gets the record AND the fatal signal still propagates instead of the flow returning a false "successful" result). Deliberately a SEPARATE contract from `ForecastCycleHealth` — a DEGRADED-but-forecasts-stored cycle must not trip this alarm. Fixer round: uses a DEDICATED probe/result (`probe_forecast_freshness`/`ForecastFreshnessResult`), not `probe_bafu_freshness`/`BafuFreshnessResult` — it ages by the record's `cycle_time` (forecast production time), not `checked_at` (write time), so a delayed/long-running cycle can't refresh the heartbeat with a stale cycle. The HTTP-to-alert boundary itself is locked end-to-end via the real `probe_forecast_freshness` fed a `MockTransport` critical payload into `run_once` — not only via the hand-built `_forecast_freshness_critical_probe` fake. **Plan 223** adds an OPTIONAL `reason: str | None` field to `ForecastFreshnessResult`, parsed by `probe_forecast_freshness` from `detail.reason` when present (never invented when absent — a legacy record with no `reason` key parses to `None`), and `_format_forecast_freshness_critical_alert` appends `, cause: {reason}` to the Slack alert only when set — a healthy cycle's alert (there isn't one) and a legacy/reason-less CRITICAL alert both render byte-identical to before. **Plan 194** adds the backup-target DEVICE predicate (`backup_target_verified`/`default_backup_target_verifier` in `watchdog.py`, duplicated as a matching TRIO of shell functions — `_backup_target_device_id`, `_backup_mount_root_verified`, `backup_target_verified` — in both `bootstrap-mac-mini.sh` and `start-sapphire.sh` — not factored into a shared file; the plan's own exit gates shellcheck only those two scripts) at all three call sites: `bootstrap-mac-mini.sh` fails closed (interactive), `start-sapphire.sh` checks/warns-to-the-log/proceeds (D3; the marker file it originally wrote was dropped in PR #201 — nothing ever read it) — never trades a backup outage for a forecasting one), and the watchdog raises a FOURTH, DISTINCT freshness-independent condition (`consecutive_backup_device_unverified_ticks`/`backup_device_notification_pending`, evaluated BEFORE staleness) that alerts on TRANSITION only, never every tick — a permanently-diskless host would otherwise alert forever. The predicate compares `stat` device ids on the backup directory ITSELF (not its parent — fixer round 2: a parent-only check let a nested bind-mount, e.g. `pg_dumps/` itself bind-mounted back onto the boot disk, or a `pg_dumps` symlink resolving onto the data device, satisfy verification while still landing dumps on the wrong device; the Python predicate already checked `backup_dir` correctly — only the two shell copies had drifted to the parent) vs. the data path (`Path.home()` on the watchdog, `REPO_ROOT` in the shell scripts — never `/`) AND requires the backup path's parent be a real mount (`Path.is_mount()` / `mount` grep) — a plain directory Docker silently creates for a missing bind-mount host path satisfies neither. `_backup_mount_root_verified` (shell-only) is a NARROWER, separate helper that checks only the mount root, deliberately tolerating a not-yet-created backup directory — it exists solely to gate `bootstrap-mac-mini.sh`'s Step 6 `mkdir -p` of `pg_dumps/` on a freshly initialised volume (never unconditional — that would recreate the exact boot-disk-directory bug on an absent disk); it is never itself the verification predicate. Fixer round (Codex): `start-sapphire.sh`'s marker read/write is BEST-EFFORT under `set -e` (a directory collision or unwritable parent warns, never blocks `exec docker compose`); and the mac-mini-staging.md USB-disk-recovery runbook force-recreates `prefect-worker-backup` (the container the backup bind actually lives on, Plan 162 D2), not `prefect-worker`. Fixer round 2: the device-notification pending-retry/condition-reversal state machine (mirroring the staleness block's) is locked by `TestRunOnceBackupDeviceNotificationStateMachine`. **Plan 199** (salvaging two never-merged pieces of the abandoned Plan 158 branch) adds two more: T1 is a FIFTH, DISTINCT condition — free space on `config.disk_path` (default `/`), alerting below **5% of that volume's OWN total capacity** (`DISK_FREE_THRESHOLD_PCT`, D1 — NOT the source branch's absolute 20 GiB, which was 0.55% of the mac mini's 3.6 TB volume and would fire too late to matter), same transition-latched shape as the Plan 194 device check (`_disk_notification_kind`/`consecutive_disk_low_ticks`/`disk_notification_pending`, evaluated last, before `state.dump()`); `probe_disk_free`/`DiskSpaceResult` take `free`/`total` from ONE `shutil.disk_usage()` call so the ratio is never split across two instants. T2 adds `scripts/launchd/docker-endpoint.sh` — a SOURCED (not executed) contract defining `DOCKER_BIN`/`DOCKER_HOST`, consumed by all four launchd wrappers (`start-sapphire.sh`, `prune-docker.sh`, `run-recap-probe.sh`, `run-nepal-forcing.sh` — each resolves `DOCKER="${DOCKER_CMD:-${DOCKER_BIN}}"`, preserving the pre-existing `DOCKER_CMD` test-injection seam); both shellcheck gates (pre-commit + CI) now run `-x` so the `source` line doesn't trip SC1091, and CI's script list gained `prune-docker.sh`/`run-nepal-forcing.sh`/`docker-endpoint.sh`, previously omitted. Explicitly NOT salvaged: `install-launchd.sh`'s 382-line transactional expansion (unowned — Plan 164 deliberately rejected it) and `bootstrap-mac-mini.sh`'s branch-side fixes (deferred — Plan 194 already rewrote that script for a different concern). **Plan 195** adds a SIXTH condition, checking the launchd agents themselves rather than anything they produce: `probe_launchd_agents`/`parse_launchctl_list_output` read `launchctl list` (never `print`, whose output format Apple explicitly disclaims) for the installer-managed labels in `MONITORED_LAUNCHD_LABELS` (`install-launchd.sh`'s `PLISTS` minus the watchdog's own label, kept honest by a parity test), latched PER LABEL as the set of currently-failing labels (`failing_launchd_labels`/`launchd_notification_pending`) — FAILING (non-zero last exit status, including negative) and ABSENT (unloaded entirely) both count as failing, OK conflates never-run with succeeded deliberately. The probe being unreadable at all (timeout/missing executable/unparseable output, `LAUNCHD_PROBE_TIMEOUT_S = 5.0`) is a SEVENTH, separately-latched condition (`launchd_probe_unreadable_ticks`/`launchd_probe_notification_pending`) so "the monitor stopped monitoring" can never present as "no agents failing"; per-label state is held unchanged for the duration. Same injectable-probe/pending-retry/transition-latch shape as the backup-device block above (`launchd_probe` parameter on `run_once`, defaulting to the real `probe_launchd_agents`). **Plan 237 T3** moves the THIRD (forecast-freshness) block from `should_alert_health`'s 6th-consecutive-failure hysteresis to the SAME "alert once, then only on recovery" policy the backup-staleness block above already uses (`_forecast_freshness_notification_kind`/`forecast_freshness_notification_pending`, mirroring `_backup_notification_kind`/`backup_notification_pending` — including the delivery-retry semantics: a notification that fails to post is retried every tick until it lands) — the hysteresis is calibrated for this file's other checks' 5-min probe cadence, where the condition can genuinely change between alerts, but re-fired every ~30 min for one forecast-production incident spanning a 6-hourly cycle (15 Slack alerts in one day, measured 2026-09-03/04). `consecutive_forecast_freshness_failures` keeps its name but changes role, from feeding `should_alert_health` to feeding `was_fail` for the new kind function (the same role `consecutive_backup_stale_failures` already plays). The health and both BAFU freshness blocks are UNCHANGED — still `should_alert_health`, still 6th-consecutive-failure. **Plan 805 A9** adds an OPTIONAL SHADOW_ISSUE dead-man (`_check_shadow_issue`, `consecutive_shadow_issue_failures`/`shadow_issue_notification_pending`, the same alert-once kind function with `is_critical=False`): OFF unless `--shadow-issue-health-detail-url` is given (`WatchdogConfig.shadow_issue_health_detail_url` None = off, never derived from `--health-url`); `probe_forecast_freshness(pick="newest_cycle_time")` reads the item with the newest `cycle_time` of a `limit=100` page (the store orders by `checked_at`, so a manual rerun of an old issue can come first; the default `pick="first"` keeps the daily check byte-identical); stale when that age exceeds `SHADOW_ISSUE_STALE_THRESHOLD` (14 h + 1 h grace); a WARNING record is not an alarm. Ships by pulling the host checkout on the mini (the watchdog is a host `launchd` process, not a container), separately from T1/T2's image rebuild.

**Downstream consumers to inspect when behavior changes:**

- the host-restart entry points (`start-sapphire.sh`, `bootstrap-mac-mini.sh`) if you add/rename any overlay or `-f` flag — they must stay in lockstep
- the `init` service if a flow / pool / schedule / slot is added (must be registered *and* have a worker on its pool)
- `.github/workflows/ci.yml` if the FI git-pin or build deps change
- the affected standard / runbook doc (docs are an explicit consumer — a code change must update affected docs)
- runtime NWP behavior in the forecast-cycle flow (it reads the toggle this layer sets — see the **Forecast cycle** map)

**Contracts that must not change silently:**

- **Every host-restart path must bring up the identical overlay set.** `start-sapphire.sh` and `bootstrap-mac-mini.sh` must use the same `-f` set — an overlay in one but not the other silently diverges on the next reboot (the Plan-100 "restart dropped the NWP overlay → NWP silently off → feed dark while flows stayed green" incident). Grep both whenever an overlay changes.
- **No registry: `docker compose up -d` without `--build` reuses the existing `sapphire-flow:${VERSION}` image** — a code change deployed without `--build` is a **no-op that looks successful**. See `cicd.md` for the publish-gap + rollback procedure.
- **Release identity unset behavior is fail-closed**: `docker-compose.yml` requires the public identity variables, and `bootstrap-mac-mini.sh` / `start-sapphire.sh` validate the repo-root `.env` identity before Compose startup. Change one, check the other fresh-shell consumers.
- **The backup-target device predicate (Plan 194) is not a config surface.** `bootstrap-mac-mini.sh` / `start-sapphire.sh` derive the data path from `REPO_ROOT` (never `/`); the watchdog derives it from `Path.home()` and the mount root from `backup_dir.parent` — none of these are CLI flags or config fields, deliberately (the watchdog is a launchd HOST process reading CLI args only; `SAPPHIRE_CONFIG_OVERLAY` never reaches it — see `watchdog.py`'s `main()`). Don't reintroduce a `backup_mount_root` field/flag; it would duplicate a pure function of an existing value. The old sentinel file (`.sapphire-backup-volume`) is a human label only — no code path treats its presence as proof.
- **The operator's row limit lives in the database.** The literals in migration `0067` (`GUARDED_DELIVERY_ID`, `GUARDED_TENANT_CODE`) are tied to `DELIVERY_ID` / `DELIVERY_TENANT_CODE` by a unit test; the bootstrap's expected trigger set is tied to the migration's; the operator must never gain `UPDATE`/`DELETE`/`TRUNCATE` on `stations` or `tenants` (re-tenanting a Swiss station would make every Swiss row deletable); a second delivery is a new migration, not config. Guard-trigger ingest overhead was measured once, single laptop container (medians within about 0-10 % of the trigger-less runs, inside the run spread; `security.md`). The bootstrap ends operator sessions on every `init`. `lock_tenant` (advisory lock, one key mapping for every caller and role) is not undone by removing the role.
- **Non-root by contract** — root exists only during `entrypoint.sh` (drops via `gosu`); `prefect-server` is the single documented root exception. Don't add a `user:` override or widen `cap_add` outside `security.md`.
- **`mem_limit` is a tuned invariant**: `prefect-worker`'s `8g` bounds the NWP-tmpfs SIGKILL blast radius (Plan 086); `prefect-worker-ingest`'s `512m` must keep tmpfs headroom (the Plan-098 dead-feed mode). Re-check the tmpfs sizing before changing either.
- **The builder needs `git`** for the git-pinned `forecastinterface` (with the Plan-079 CI wheel-guard) — a temporary arrangement to delete once FI ships as a wheel (Plan 080).
- repo-specific Task Exit Gate still applies before PR approval

**Suggested verification:**

- `register_deployments` idempotent-re-registration test when adding/altering a deployment / schedule / pool / concurrency slot
- local `docker compose build` + `up -d` on the changed service: comes up non-root, health passes, any new write path has a `tmpfs` / volume, and (for a code change) the image was actually rebuilt
- migration dry-run through `init` (`alembic upgrade head`) with workers quiesced, if schema-adjacent
- overlay-parity grep of both restart scripts, and a `VERSION`-unset check on both, when touching the deploy convention
- doc-sync: update the affected standard / runbook in the same change, and correct any stale claim you touch
- full Task Exit Gate for implementation PRs

**Context packet reminder:**

When this map applies, name: which touch trigger (Prefect-layer, image/compose-layer, or host/deploy-layer); which standards doc(s) + sibling map(s) were consulted and which items are implemented vs aspirational; which downstream consumers (restart scripts, `init`, CI, affected docs) are impacted; which contracts (overlay-parity, stale-image, `VERSION`-unset, non-root, `mem_limit`, builder-`git`) are at risk; which build / migration / registration checks will prove the change.

### Touchpoint map: Training / hindcast / skill

**Declared grids (time MVP M1):** `types/time_grid.py` owns fixed step/phase
validation, nesting, physical bounds and the common-grid contract. Deployment
configuration parses UTC HH:MM origins and station UUID overrides; undeclared
legacy configs remain readable, but cannot resolve a grid. Nonzero activation is
rejected. M2a–M2c own consumer wiring; M2d owns historical skill-phase handling;
M2e owns replacing the activation restriction with artifact qualification.
Do not wire one live consumer to a nonzero grid independently, round legacy skill
phases, or derive a hydrological boundary from `default_display_timezone`.

**Dataset provenance (training, M-A1/M-A2; plan `2026-12-12-dataset-provenance.md`):**
`assemble_station_training_data` builds `target_provenance` (one row per `past_targets`
row: `value_source`, `delivery_id`, `sources`, `rating_curve_id`,
`rating_curve_version`, `correction_version`) from the SAME `observations` list, via
`services/dataset_provenance.py`; the mapping table lives in `types/dataset_provenance.py`
(not `TrainingProvenance`). `GroupTrainingData.target_provenance` is a dict keyed by
station id. Models never see it and `past_targets`/`past_dynamic`/artifact bytes must stay
byte-identical (`tests/unit/services/test_dataset_provenance.py`). The sidecar
`<artifact_id>.provenance.json` (schema_version 2: per-station hash over run-length periods + per-source counts, one file per
station or group artifact; a gap or field change splits a period) is written best-effort AFTER `store_artifact` in
`flows/train_models.py` and `flows/onboard_model.py`; a failure only logs
`dataset_provenance.sidecar_failed`. `services/model_onboarding.py::onboard_model` (caller: `services/onboarding.py`)
writes the sidecar too, but `onboarding.py` does not pass a rating curve store yet, so curve
versions are null on that path. Not wired: `store_and_promote_artifact` callers outside the
flows, forecast-side lineage, API.
The `correction_version` column is empty until level-correction M-D. The "delivered"
label comes only from `delivered_data_provider` in the deployment config (default
`delivered file`); never hard-code a provider name.

**Weather period helpers (M2a1):** `daily_weather_value` and the helpers in
`services/recap_daily_weather.py` accept an explicit daily grid, preserving the
midnight default. Check native interval edges and horizon limits, mixed-cadence
snapshot means, original source-cycle identity and strict supplied-sample membership.
No live caller opts into a nonzero grid yet. Keep v1 snapshots/receipts/gap evidence
unchanged until their own reviewed migration; the canonical v1 window fixture
in `tests/unit/store/test_operational_weather_codec.py` pins byte compatibility.

**Period windows (time MVP M2a2):**
`preprocessing/recap_operational_weather.py::reduce_weather_periods` groups native
samples on an explicit daily grid and returns in-memory `OperationalWeatherPeriod`
values. The existing UTC wrapper delegates to it. Preserve sample order, half-open
window selection and per-period failure ordering. V1 day/window constructors and
codecs stay unchanged. Check `tests/unit/preprocessing/test_recap_operational_weather.py`
for cross-date rain conservation and the pre-change mixed-window byte hash, plus
the Recap adapter, cache, projection and proof regressions. Do not pass the new
period type into v1 persistence or live model assembly.

**Hindcast FI station-code wiring:** after resolving its deployment-scoped station
store and model, the hindcast flow uses the shared
`model_registry.with_group_station_code_resolvers` helper before artifact loading.
The operational forecast cycle uses the same helper. Raw and discovered FI models
receive a store-backed mapping; an explicitly supplied adapter mapping wins.
Non-FI models pass through unchanged. Discovery itself stays store-independent.
No station codes, tenant IDs, or deployment names are hardcoded in this wiring.

**Hindcast output representation:** station and group hindcast writers preserve
`ensemble.representation`, just like operational forecasting. Native members keep
`member_id`; native quantiles keep their quantile levels and values. Do not label
quantiles as members or synthesize members during persistence. Skill scoring's
existing quantile-as-pseudo-member approximation is separate and unchanged; it is
not an exact conversion. This correction does not repair historical stored rows.

**Plan 399 — warm-start retrain and the training-config channel.** `train_models_flow`
now takes a `training_params` run parameter, threaded to `_train_model_task` and on to
`model.train`/`model.retrain`. ⛔ *Before this it was a hardcoded `{}`, so NO model could
receive configuration at all — the same empty mapping is STILL hardcoded at the four
ONBOARDING sites (`flows/onboard_model.py:368,375`, `services/model_onboarding.py:1453,1457` —
Flow 12's `# Step 3: Train`) and at the two synthetic smoke-test calls
(`model_onboarding.py:552,585`), deliberately: onboarding trains a NEW model as part of
onboarding it, where no caller supplies a fine-tuning config, and the smoke tests train on
synthetic data with no caller at all. ⛔ **NOT "at import time" — the IMPORT path
(`services/model_import.py`) never calls `train` (`:401-402`).** That distinction is
load-bearing: an IMPORTED artifact's external training params are unrecoverable here, which
is why warm-start provenance models them as UNKNOWN rather than absent.* Retrain support is read off the INNER model via
`services/training.py::supports_warm_start()` — never a structural `isinstance` on the
adapter, which defines `retrain` unconditionally. A refusal raises
`WarmStartUnsupportedError`; there is no fall-back to `train`. Provenance lands in
`model_artifact_warm_start` (migration 0060, `store/model_artifact_warm_start.py`), a side
table with a `RESTRICT` donor reference. ⚠️ **The flow also now attaches the station-code
resolver** (`services/model_registry.py::build_station_code_resolver`) to every discovered
model that accepts one — without it the adapter raises for EVERY group train/predict, which
is why group training had never produced an artifact.

**Plan 405 T1 — the warm-start ORDERING is load-bearing.** Resolving the donor's config and
REFUSING happen **before training** (`_resolve_donor_config_or_refuse`), the row is written
**after the store** (`_record_warm_start_provenance`), and the resolved `(path, sha, reason)`
triple is **threaded** from the first to the second. ⛔ **Do not re-resolve at the record
site**: the record's invariant would then be discovered after a successful train and a stored
artifact, which is the crash Plan 405 § 5 fixed — a `ValueError` costing the whole run and
leaving a saved model whose provenance was refused. ⛔ **Do not move the row earlier either**:
`model_artifact_warm_start.model_artifact_id` is both PK and FK to `model_artifacts.id`
(`alembic/versions/0060_model_artifact_warm_start.py:31-36`), so no warm-start row can
precede its artifact. The pre-training check applies
the SHARED invariant — `check_config_provenance` / `check_params_provenance`, the same
functions `WarmStartRecord.__post_init__` calls — never a hand-rolled copy, which would drift
and surface only as a late crash. ⚠️ The refusal sits **outside** the per-unit training guard
deliberately: unresolvable donor provenance is an integrity failure like the SHA-256 mismatch,
so it aborts the run loudly rather than being recorded as one failed unit and continued past.
⚠️ **Atomicity is NOT claimed** — `PgWarmStartWriter` holds its own connection and the store is
a separate Prefect task; moving the refusal earlier removes the failure mode without it. 🔴 **A failed provenance write leaves an ORPHAN artifact**: the bytes are written to
`<artifact_dir>/<model_id>/<artifact_id>.bin` and the `model_artifacts` row (status `training`,
never promoted) is committed by `_store_artifact_task` BEFORE the warm-start insert runs on
`PgWarmStartWriter`'s own connection, so an insert failure (first seen as a missing
`sapphire_worker` grant on the Mac-mini) leaves file + row and no warm-start row. Nothing cleans
it up; it is inert (not ACTIVE) and must be removed or re-provisioned by hand. 🔑 **A NEW table the
worker writes needs its own `GRANT` line in `docker/bootstrap-roles.sql`**.
Protected relations are excluded from automatic SELECT. `forecasts` and `rejected_forecasts`
use explicit safe-column SELECT grants: a new column requires deliberate projection and
bootstrap review plus a **new additive grant migration** after `0071` merges. Do not rewrite
historical `0071` or automatically grant every future column; unapproved columns fail closed.
Keep safe-column/projection parity tests current; `tests/integration/db/test_role_bootstrap.py::TestWarmStartProvenanceUnderScopedRole`
runs the real store write as `sapphire_worker`. The grant reaches a live DB only when `init`
re-runs the bootstrap on deploy; no migration is involved.

**Plan 405 T2 — a CHANGED TEMPLATE is refused, and the config path is now real.** The flow reads
`config_path` alongside `config_hash` off the model and passes BOTH; `resolve_donor_config`
compares the installed hash with the donor's recorded one and raises `ConfigurationError`
naming both when they differ. ⇒ Two refusals now happen before training: the mismatch and the
shared invariant, and 🔴 **the comparison is made BEFORE deciding what to record** — placed
after, a mismatch escaped whenever no path was supplied, because the refusal then depended on an
unrelated argument.

🔑 **WHICH donors are comparable** — the distinction is load-bearing and was first got wrong in
the PERMISSIVE direction:
- **imported** — its provenance `config_hash` is its own config's. Comparable.
- **a SAP3 retrain whose own record was VERIFIED** (`base_config_path` set, `base_config_unknown_reason`
  NULL) — comparable too, ⭐ *because this very check refused ITS retrain unless the template
  matched, so the carried-forward hash necessarily describes the config it was built with.*
- **a SAP3 retrain with a NULL path** (pre-T2, or never verifiable) — ⛔ NOT comparable: the
  carried hash describes an ANCESTOR, so refusing on it would refuse on evidence about a
  different artifact. Genuinely UNKNOWN ⇒ NULL-with-reason.

⛔ *Exempting the middle case — on the premise that a carried hash never describes its own donor,
which is true only of the last case — left a changed template unrefused from generation 2 onward
while the row still read as verified: a path, a hash the file no longer produces, and
`reason=None` meaning "nothing is missing".*

⛔ **An unverifiable path is NOT recorded — for an IMPORTED donor.** If the model declares no
hash, that donor's path stays NULL with a reason, because recording it would name a configuration
the donor may never have used (399 § 13's trap). ⚠️ **A VERIFIED RETRAIN differs**: its path was
already verified when its own row was written, so it carries forward even when the model declares
no hash to compare now. *Stated unqualified at first — false for that class, and the tenth
occurrence of [[feedback_sweep_by_value_not_by_site]] in this plan, in a file an earlier fold had
already opened to correct two other sentences in this same paragraph.* ⚠️ `config_path` must keep naming the same file `config_hash` digests — both
evaluate the same `_config_path(type(self).CONFIG_FILENAME)` expression in
`models/aquacast/_shim.py` (two call sites, one expression), and
`tests/unit/models/test_aquacast_shim_translation.py` asserts they cannot drift. ⚠️ What
production records is an ABSOLUTE, environment-specific path (`/app/...` in the container);
every test uses a relative literal, so the shape of the stored value is unasserted.


Use this map when a task touches the **offline model lifecycle** — training-data assembly, model training + artifact creation / registration / promotion, hindcast generation, skill computation, or retraining / recomputation. For the model boundary (`train` / `serialize_artifact` / `predict`, `ModelDataRequirements`) and for `_assemble_hindcast_inputs` + `resample_to_time_step`, use the **ForecastInterface / model execution** map — this map does not re-derive them. For the *write semantics* of `store_artifact` / `store_hindcast` / `register_model`, use the **Persistence / API write path** map. Verification-metric definitions are normative in `docs/standards/wmo.md` — cite it, do not restate it. **Aspirational-vs-real is a core hazard here** (several lifecycle automations are manual-trigger-only or DRAFT) — flagged below; verify before depending on one.

**Common touch triggers:**

- training-data assembly (`assemble_station_training_data` / `assemble_group_training_data`)
- training / serialization (`train_station_model` / `train_group_model`, `model.train` / `serialize_artifact`, `ModelParams` passthrough)
- artifact creation / integrity / promotion (`store_and_promote_artifact`, `promote_artifact`, SHA-256 verify, `ArtifactIntegrityError`)
- STATION vs GROUP artifact scope + assignment-priority ordering
- hindcast generation (`run_hindcast_flow`, `run_station_hindcast` / `run_group_hindcast`)
- skill computation (`compute_skills_task`, `compute_skill_for_station`, `compute_combined_skills_flow`)
- onboarding skill gate (`evaluate_skill_gate`) vs retrain (no gate)
- `model_training:{model_id}` concurrency, `clock` / `rng` injection
- retraining / recomputation triggers, staleness (`SkillStore.mark_stale`)
- tests exercising any lifecycle flow

**Upstream inputs to inspect:**

- scope resolution: `determine_training_scope` (retrain) / `determine_onboarding_scope` (onboarding) → `TrainingUnit` per station (STATION) or per group (GROUP); `ArtifactScope`
- observation / forcing sources feeding assembly (same sources as operational input — see the FI map)
- `DeploymentConfig.model_priorities` (operator-set assignment priority)
- persisted hindcast rows + observations that skill computation reads back
- injected `clock` / `rng` at each flow signature

**Core implementation touchpoints:**

- entry flows: `train_models_flow` (retrain/refresh, sequential per-unit loop) and `onboard_model_flow` (first-time onboarding: `adapt_if_fi` → register → per-unit compat → smoke → train → hindcast → skill-gate → promote → assignment). A *separate* Flow-5 flow, `onboard_stations_flow` / `onboard_from_camelsch`, also runs its own hindcast + skill wiring — it is not the only hindcast/skill producer
- Caravan-declared static resolution (Plan 155 T2, G8; gating = D16): `services/caravan_statics.py` (`resolve_caravan_static_key` / `available_declared_static_keys` / `project_declared_static_attributes` / `declared_static_naming` / `verify_static_coverage` / `resolve_shared_static_frame`) — a Caravan-trained model (e.g. `cmal_pool_PT`) declares statics under Caravan's own names, which live `caravan:`-namespaced in `Basin.attributes` (D15, no bare-name fallback). **Whether a model gets this resolution AT ALL is gated by `declared_static_naming(model)` reading a `static_naming` class attribute (`types/enums.py::StaticNaming`, `NATIVE` default vs `CARAVAN` opt-in) — every call site below branches on it BEFORE calling `available_declared_static_keys`/`project_declared_static_attributes`, and must NOT union their result with the model's raw bare key set for a `CARAVAN` model** (post-implementation-review BLOCKER fix: the original wiring unioned unconditionally, which silently re-admitted a stale CAMELS-CH `area` whenever `caravan:area` was absent). Wired into EVERY compatibility-and-frame boundary that used to read `basin.attributes` directly: `flows/onboard_model.py::_validate_compatibility_task`, `services/model_onboarding.py::onboard_model`'s own compatibility step, `services/training_data.py::assemble_station_training_data`'s missing-static gate + static-frame build, `services/hindcast.py::_load_static_attributes` (now takes `static_naming` too), `services/operational_inputs.py::assemble_station_operational_inputs`. Needs no change to `adapters/forecast_interface.py::_static_inputs` — the projection always resolves into the model's own declared BARE column name. T2's collision guard (`project_declared_static_attributes`) checks BOTH an aliased name's raw-HydroATLAS-code key and its bare Caravan-name key when both are present in a package — a single-valued resolver cannot observe that case; `verify_static_coverage` implements T1's exit gate (non-null AND `math.isfinite`) as a reusable, testable function over a `{station_code: attributes}` manifest, resolving through `project_declared_static_attributes` itself so it is collision-aware.
- **`static_naming` must survive `ForecastInterfaceAdapter` (Plan 155 fixer round 2 BLOCKER)** — `adapters/forecast_interface.py::ForecastInterfaceAdapter` has no `__getattr__` passthrough, so `declared_static_naming(model)` at every call site above would silently see the ADAPTED instance's un-forwarded default (`NATIVE`) for a real FI model, never the RAW model's own declaration. `services/model_registry.py::_assert_model_classification_declared` — already the place `model_tier`/`alert_eligibility` are copied from raw to adapted at discovery time — copies `static_naming` identically. Check this function when adding any new FI-boundary passthrough field.
- **Shared static frames across co-assigned models must resolve PER model, not per representative (Plan 155 fixer round 2 MAJOR)** — `services/operational_inputs.py::assemble_station_operational_inputs` can be asked to assemble ONE static frame shared across every model in a station's fallback chain (`run_forecast_cycle.py`'s `superset_reqs` unions `static_features` across `assigned_models`, threaded through as `static_naming_models`). `resolve_shared_static_frame(attributes, models, ...)` scopes Caravan resolution to only the names a `CARAVAN`-declaring co-assigned model itself asks for, leaves `NATIVE`-only names untouched, and raises `ConfigurationError` if the SAME bare name is declared under differing regimes by two co-assigned models — never gate this on a single representative model (e.g. `first_model`) while resolving against the cross-model superset; that silently hands one model's declared name the other's derivation.
- `onboard_stations_flow` (Plan 115b2) ALSO builds a `reanalysis_adapter` — but ONLY on the production DB-auto-setup path (`basin_store is None` at flow entry), never when a caller injects its own stores (tests/replay) — this is what makes the §2C promotion hold-out gate live for the real deployed flow; a test-injected-stores caller gets the binding write (§2B) but not the gate
- train/serialize service: `train_station_model` / `train_group_model`
- artifact store + promotion: `store_and_promote_artifact` (retrain), store-as-TRAINING then `promote_artifact` on passed gate (onboarding) — write semantics in the Persistence map
- `register_models` / `build_registry_entry` → `register_model` (model-class catalog row, distinct from artifacts)
- hindcast services (`run_station_hindcast` / `run_group_hindcast`) and their local typed GROUP partition-preserving stack (no legacy flatten/re-split shim)
- skill service: `compute_skill_for_station` (strata by lead-time / season / flow-regime; `SkillScore` + `SkillDiagram`), combined/BMA skill in `combined_skill`
- Quantile scoring uses `services/skill/quantiles.py` and computation version 3;
  quantile knots are not ensemble members. Removed metrics must be superseded
  through complete skill generations. BMA and onboarding gates exclude legacy
  scores until recomputation. See `docs/operations/quantile-skill-recomputation.md`
  for metric meaning, comparison limits and the production rescore sequence.
- skill gate: `evaluate_skill_gate` / `_evaluate_skill_gate_task` — an **automated threshold** compare against `config.skill_gate_thresholds` (no human step); onboarding-only

**Downstream consumers to inspect when behavior changes:**

- forecast cycle: an ACTIVE artifact + assignment is what the operational cycle loads (see the **Forecast cycle** map)
- skill computation consumes **persisted hindcast rows** — a hindcast schema / dedup change propagates here, not just to write-atomicity callers
- API / dashboard readers of skill scores, diagrams, artifact status
- `SkillStore.mark_stale` — **unwired today** (defined on the store, zero production callers; only tests exercise it). Its data-recovery / rating-curve consumers are unimplemented v1 designs — a design gap, not code to trace
- tests / fixtures asserting artifact status transitions, skill metrics, or scope

**Contracts that must not change silently:**

- **STATION trains one artifact per station; GROUP trains ONE artifact shared across the whole group** (`assemble_group_training_data` concatenates all group stations, tagged by `station_id`). Do not assume a per-station artifact for GROUP.
- **Assignment priority is config-driven for ordinary models but code-enforced for fallbacks.** Ordering among non-fallback models is a pure `model_priorities` convention an operator sets (the shipped default actually runs NWP/weather models *before* linear, not the reverse). The two fallbacks (`FALLBACK_MODEL_IDS`) DO have a code floor: `_assert_assignment_priority_invariant` raises `ConfigurationError` if their priority drops below `FALLBACK_PRIORITY_THRESHOLD` at assignment creation. Don't conflate the two.
- **Caravan static resolution scopes to a model's OWN declared names, never a blanket projection.** `project_declared_static_attributes` only overrides a bare attribute for names the calling model's `data_requirements.static_features` actually declares — an unconditional projection of every `caravan:` key would silently shadow an INCUMBENT (non-Caravan) model's same-named bare attribute (e.g. its own `area`) even though that model never asked for Caravan's derivation. Any refactor that hoists this outside the per-model call sites must preserve that scoping.
- **Caravan resolution is additionally gated by the model's `StaticNaming` declaration (D16) — never call it, nor union its output with the raw bare key set, for a model that has not opted into `StaticNaming.CARAVAN`.** The default is `NATIVE`: an incumbent model with no declaration must see `basin.attributes` completely unprojected, exactly as before Plan 155. A refactor that drops this branch (e.g. "simplify" the five call sites back to always resolving) reintroduces the exact BLOCKER the post-implementation review found: a bare-fallback leak for the seven colliding CAMELS-CH/Caravan names (`area` is the dangerous one — it drives the `m³/s ↔ mm/day` conversion).
- **A PRESENT-but-malformed `static_naming` declaration raises, it does not silently default to `NATIVE` (Plan 155 fixer round 2).** `declared_static_naming` only defaults when the attribute is genuinely ABSENT; a present value that is not a `StaticNaming` member (including the plausible near-miss of the bare string `"caravan"`) raises `ConfigurationError`. Do not reintroduce an `isinstance(...) else NATIVE` fallback — that silently downgrades a broken declaration into the strictest-looking-safe default, which is the opposite of what a misconfiguration should do.
- **`merge_namespaced_attributes` (`store/basin_store.py`) refuses a changed value under an already-merged `caravan:`-namespaced key.** It fetches current attributes and raises `ConfigurationError` BEFORE issuing any write if an existing key's value differs from the incoming one; an identical-value replay is still a no-op success. The `prefix` parameter was removed (hardcoded to `"caravan:"`) — do not reintroduce a caller-suppliable prefix, which previously let `prefix=""` defeat the structural guard entirely.
- **`replace_namespaced_attributes` (`store/basin_store.py`, Plan 188 T3/D4) is the ONE recovery primitive `merge_namespaced_attributes` deliberately lacks** — a targeted correction for a genuinely-changed `caravan:` value (a re-delivered, corrected parquet), never `update_basin_from_package`'s wholesale replace-and-flag-artifacts branch. Same hardcoded `"caravan:"`-prefix guard and `SELECT ... FOR UPDATE` row lock as `merge_namespaced_attributes`, but it REPLACES instead of refusing on a differing value, so two concurrent callers serialise (B blocks until A commits, then applies its own replacement) rather than one of them raising — the property proven is ORDERING (B's write lands on A's already-committed row), not "not last-write-wins" (unachievable once replacement is permitted at all). Unlike `merge_namespaced_attributes`, it calls `require_real_transaction` ITSELF (there is no `run_operational_...` wrapper in front of a direct recovery-primitive caller to enforce it upstream) — do not drop that call if refactoring.
- **The operator CLI, `scripts/import_caravan_attributes.py` (Plan 188 T1), is the only production caller of `run_operational_caravan_import`.** It derives the T0a manifest LIVE (`derive_swiss_caravan_manifest` — network `"bafu"`, `StationKind.RIVER`, the `sapphire` tenant (`DEFAULT_TENANT_ID`), `"discharge"` in both `forecast_targets` and `measured_parameters`, minus the one owner-dropped `2446` Gampelen-Zihlbrücke) and cross-checks it by SET IDENTITY (not cardinality) against a pinned literal, `SWISS_CARAVAN_MANIFEST_CODES` — **populated with the reviewed 148-code T0a roster (fixer round, 2026-08-27)**, derived from `config.toml`'s 169 `[onboarding] basin_ids` minus Plan 155's 20 published lake codes and the one dropped `2446` canal; a module-load `assert len(...) == 148` fails fast on a typo'd literal. Required statics are read from the DISCOVERED `cmal_pool_pt` adapter (`resolve_required_static_names`, keyed by the `AQUACAST_CMAL_POOL_PT_MODEL_ID` registry constant, never a hand-typed literal) — a missing `aquacast` extra fails the preflight naming the model id, not a bare `KeyError`. `--dry-run` runs the full gate inside `with engine.begin():` and rolls back structurally (a private sentinel exception raised inside the `with` block), never a flag the code must remember to honour.
- **`available_declared_static_keys` and `project_declared_static_attributes` (`services/caravan_statics.py`) share ONE collision-aware resolver (`_resolve_declared_value`), by design (Plan 155 round-2 review MAJOR fix).** Before the fix, compatibility checked only the primary (raw-HydroATLAS-code) key while the frame accepted the secondary (bare-Caravan-name) key too, so a station could pass compatibility and then raise at frame build, or the reverse. Do not reintroduce a second, divergent lookup for either boundary — extend `_resolve_declared_value` instead, so both call sites (and `verify_static_coverage`, which routes through `project_declared_static_attributes`) can never disagree again. `available_declared_static_keys` also takes an optional `station_code` (fixer round 4 minor fix), forwarded from `resolve_available_static_keys_for_stations`'s per-station loop, so a compatibility-time collision names the real station instead of `<unknown>` — do not drop that kwarg when calling it.
- **`_resolve_declared_value`'s collision guard distinguishes key PRESENCE from value USABILITY (Plan 155 fixer round 4 MAJOR fix) — presence is `key in attributes`, checked BEFORE any null/finite filtering.** The prior implementation filtered out a null/NaN candidate before checking whether both keys existed, so a delivered-but-null primary value alongside a valid secondary value (or vice versa) silently resolved to the non-null one instead of raising — the exact silent pick T2's collision guard exists to forbid. `_values_agree` additionally requires BOTH operands to pass `_is_finite_numeric` (numeric, non-boolean, finite) before comparing equality — two equal strings, two equal booleans, or a `True == 1` bool/int pair no longer silently "agree". Do not reintroduce a presence check that filters on value usability first.
- **`import_caravan_attributes`'s `required_static_names` exit gate is scoped to the caller-supplied `expected_codes` MANIFEST, never the raw parquet (Plan 155 round-2 review BLOCKER fix).** A real Caravan delivery legitimately carries hundreds of out-of-scope codes beyond our configured stations; gating on the parquet made the exit-gate either always raise (real data) or validate nothing (synthetic single-station tests). `required_static_names` without `expected_codes` now raises `ConfigurationError` immediately, before any read or write — do not decouple the two parameters. The function also refuses to run at all unless `basin_store.connection` is inside a real, non-AUTOCOMMIT transaction (`store/_helpers.py::require_real_transaction`). **`import_caravan_attributes` itself stays deliberately lenient (both parameters remain optional there, for its own reporting-only tests) — the mandatory, non-empty-enforced production entrypoint is `run_operational_caravan_import` (fixer round 4 BLOCKER fix); do not call `import_caravan_attributes` directly from a flow, and do not add defaults to `run_operational_caravan_import`'s two gate parameters.**
- **Train/serve/hindcast `past_dynamic`/`future_dynamic` assembly is NOT preprocessing-parity** — hindcast's independent assembly (`_assemble_hindcast_inputs`, owned by the FI map) still never calls `assemble_*_operational_inputs`; this map only flags the fallout: a skill/hindcast change must not assume the hindcast leg's forcing matches train/serve preprocessing. **`past_targets` IS parity as of Plan 228 (P1 fix)**: `resample_to_time_step` is now shared by training, operational, AND hindcast `past_targets` assembly — before the fix, hindcast delivered a model's declared `lookback_steps` count of RAW (e.g. ~10-minute cadence) rows against a declared daily `time_step`, a 144x lookback shortfall. Hindcast's fetch bounds are additionally ALIGNED and EXTENDED (`aligned_lookback_bounds`, Plan 228 D4) so a non-midnight `issue_time` still gets `lookback_steps` full COMPLETE UTC-calendar buckets, not a partial one at the boundary nearest `issue_time` — a short-lived intermediate version instead phase-aligned buckets to `issue_time`'s own phase (an `anchor` parameter on `resample_to_time_step`), which D4 retracted (rolling windows vs. training's calendar days, and alignment to `valid_time`, which Plan 226 exists to correct — no path aligns to a caller's own timestamp any more). `validate_time_step_cadence` (`services/training_data.py`) is a hard backstop shared by the three **operational/hindcast-facing** `past_targets` assemblers (`hindcast.py`, `operational_inputs.py`, `track_assembly.py`) — **strict for all of them except one policy (Plan 810):** `assemble_station_operational_inputs` takes `past_target_gaps` (`REFUSE` default = a hole returns `None`; `KEEP_NULL` reindexes `past_targets` to the expected UTC-calendar buckets BEFORE the unchanged cadence check), and only the daily station call in `run_forecast_cycle.py` passes `KEEP_NULL` (via `station_cycle_past_target_gaps`, daily `time_step` only); the provisional-rating call, the group call, hindcast and track assembly stay `REFUSE`/strict — **NOT** `training_data.py`'s own `assemble_station_training_data`, which resamples `past_targets` but deliberately does not additionally validate cadence: a real multi-year historical training window legitimately contains gaps a hard fail would need to reject rather than train around. It now checks **every** adjacent gap, not the median — a median-of-N check let an isolated missing bucket (e.g. days 1,2,3,5,6 — one 2-day gap among three 1-day gaps) pass silently, exactly the shape a model reading `.tail(n)`/`values[-n:]` positionally would misread as consecutive steps. **Every `skill_scores` row at `computation_version < 2` (the pre-Plan-228 P1/P2 algorithm) is invalid** — `computation_version`, not a calendar date, is the authoritative cutoff: the live process kept producing invalid v1 rows for as long as the pre-fix code was deployed, regardless of wall-clock date. Only the `hindcast_forecasts` rows from `linear_regression_daily`/`nwp_regression` (the two models with a `past_targets` lookback) predate the P1 fix and are invalid on that count — pending being marked superseded once the mac-mini's in-flight onboarding/hindcasting test run finishes (D3; do not mark or recompute against a live system before then).
- **Skill scoring compares a forecast step-mean against an observation resampled to the SAME step (Plan 228 P2 fix)** — `compute_skill_for_station` (`services/skill/service.py`) reads the ONE `time_step` the computation covers directly off the hindcast data itself (`validate_homogeneous_time_step_and_phase`, Plan 228 ALSO FIX #3 — reads `ForecastEnsemble.time_step`, a mandatory field every model sets at construction and migration 0050 persists losslessly, so this cannot fail to resolve once `hindcasts` is non-empty; RAISES `ConfigurationError` on a mixed `time_step` OR a mixed `valid_time` phase within one computation, rather than the earlier `min(...)`-based `_infer_forecast_time_step`'s silent coercion) and resamples observations to it (`_resample_observations_to_forecast_step`, reusing `resample_to_time_step` + `aggregation_method_for` — the SAME aggregation the model trains against, e.g. MEAN for discharge) before the `_build_strata` join. Before the fix, `_build_strata` looked a forecast's `valid_time` up in a dict keyed by RAW observation timestamps — comparing a daily-mean forecast against whichever single instantaneous reading happened to land exactly on `valid_time` (measured live: median 6.4%, p95 48.6%, max 78.8% error, present in every skill score regardless of forecast quality). Buckets are UTC-calendar-aligned (Plan 228 D4), never phase-aligned to the forecast's own `valid_time` — a short-lived intermediate version did the opposite (an `anchor` parameter pinning buckets to a `valid_time` drawn from the hindcasts themselves), which D4 retracted: a forecast whose `valid_time` is not itself calendar-aligned (a non-midnight daily cycle) legitimately produces NO score until Plan 226 fixes `valid_time` itself, rather than this function silently shifting the grid to paper over the mismatch. `compute_skills_task`/`compute_combined_skills_task`/onboarding's skill callback (Plan 228 ALSO FIX #2) derive their OBSERVATION FETCH bounds from `observation_fetch_bounds` (the ensembles' own `valid_time`s + step) — never from `hindcast_step` (the issue time), whose `min == max` for a single hindcast used to collapse to an EMPTY fetch range and silently score nothing. **Both flow-level tasks partition BEFORE calling `observation_fetch_bounds` (Plan 228 review fixer round, major)** — they fetch a station/model's ENTIRE unpartitioned history (no `hindcast_run_id` filter, 1970-2100 bounds), so a single differently configured hindcast run (a retraining, or Plan 226's future per-cycle anchoring) used to trip the mixed-`time_step`/phase `ConfigurationError` above uncaught, with no try/except like the three assembly paths have — permanently halting that station/model's skill scoring on every subsequent run. `partition_by_time_step_and_phase` (`services/skill/service.py`) splits the fetched hindcasts into homogeneous cohorts first; each task computes and stores skill once per cohort, and `compute_combined_skills_task` (the sharper case, since it used to union across every combined model before validating) only combines a cohort where >= 2 models are present.
- **A model's per-variable FI-declared aggregation now survives into SAP3 and wins over the name-keyed fallback (Plan 228 review fixer round, blocker).** `ModelDataRequirements.declared_aggregations` (new field, `types/model.py`) is populated by the FI adapter (`adapters/forecast_interface.py`, from `PastKnownVariable.aggregation`/`FutureKnownVariable.aggregation`, translated via `fi_aggregation_to_canonical` — a SEPARATE enum from SAP3's own `AggregationMethod`, never assumed interchangeable by value). `services/training_data.py::resolved_aggregation_methods` layers it over `_V0_AGGREGATION_FALLBACK` (declared wins) and feeds `resample_to_time_step` in `hindcast.py`, `operational_inputs.py`, and `track_assembly.py` — before this, all three matched purely on parameter NAME and would silently train/hindcast a model that legally declares e.g. `discharge: MAX` on the v0 MEAN fallback instead. Skill scoring's own `_resample_observations_to_forecast_step` still calls the simpler, per-parameter `aggregation_method_for` directly (a single-parameter join has no `ModelDataRequirements` in scope there) — do not conflate the two entry points when extending aggregation logic.
- **`skill_scores`/`skill_diagrams` recompute at a new `computation_version` was silently a no-op for as long as this table has existed (Plan 228 review fixer round, BLOCKER) — unconditionally, not specific to Plan 228.** The live `uq_skill_scores_natural_key`/`uq_skill_diagrams_natural_key` indexes never actually included `computation_version` — **correction (family review, 2026-09-03): this was NOT something migration 0016 "dropped"**; 0008's original index (`alembic/versions/0008_add_constraints_indexes_columns.py:50-62`) never contained it, and 0016 only added `parameter` on top of that same shape. `db/metadata.py`'s Python `sa.Index` objects declared `computation_version` as part of the key regardless, and were WRONG about the live schema from 0008 onward. Since `store_skill_scores`/`store_skill_diagrams` insert with `ON CONFLICT DO NOTHING`, ANY second write for an existing stratum — a version bump, or a routine re-score — collided with the first write on every column the live index actually checked and was silently dropped, regardless of a differing `computation_version`. Migration 0051 adds `computation_version` to both live indexes for the first time, matching what `db/metadata.py` already (and, until now, incorrectly) declared. `services/skill/service.py::_COMPUTATION_VERSION` is bumped 1→2 alongside it — necessary (a recompute needs a different version to even be a distinct key) but was NOT, by itself, sufficient before 0051. Proved by an integration test (`tests/integration/store/test_skill_store.py`) that stores a corrupted v1 score, marks it stale, recomputes via the real `compute_skill_for_station`, and confirms the corrected v2 score — not the stale one — is what `fetch_latest_scores` returns. `SkillStore.mark_stale` remains unwired into any production caller (`compute_skills_task` never calls it) — a SEPARATE, pre-existing design gap this fixer round does not close: a routine re-score at the SAME `computation_version` (no code change) still collides with its own prior run's rows and is silently dropped, now for a different reason (identical key including version, not a missing column) than before 0051.
- **`skill_scores`/`skill_diagrams` natural keys now include `(time_step_seconds, phase_offset_seconds)` (Plan 228 per-run scope, migration 0052, BLOCKER fix).** *(As of the 2026-09-03 per-run scope round below, this tightened key is a PARTIAL index applying only to `computation_version >= 2` — see that entry for why, and for the separate legacy index preserving 0051's guarantee for `< 2`.)* `partition_by_time_step_and_phase` (previous bullet) computes and stores skill once PER `(time_step, phase)` cohort — deliberately, so a heterogeneous history degrades to "fewer cohorts scored" rather than raising and scoring nothing. But migration 0051's natural keys still omitted both dimensions, so two cohorts producing an identical score row on every OTHER natural-key column (e.g. a daily cohort's 24h lead and an hourly cohort's 24h lead) collided under `ON CONFLICT DO NOTHING` and the second was silently dropped — latent under today's single-cadence config, live the moment heterogeneity appears (a retraining, or Plan 226's planned per-cycle anchoring). `SkillScore`/`SkillDiagram` (`types/skill.py`) gained matching fields, defaulted to `(86400, None)` so unrelated call sites need no changes; `compute_skill_for_station` threads the REAL resolved `(time_step, phase)` into every constructed row. `phase_offset_seconds` uses the same NULL-safe `COALESCE` index pattern migration 0051 already uses for `season`/`flow_regime`/`forcing_type`. Proved by a real-Postgres integration test (`tests/integration/store/test_skill_store.py::test_natural_key_disambiguates_cohorts_by_time_step_and_phase`) — `ON CONFLICT` cannot be exercised against an in-memory fake store.
- **`_valid_time_phase_us` now validates EVERY distinct `valid_time` within one ensemble, not just the first (Plan 228 per-run scope, major fix).** A previous version classified a WHOLE hindcast's phase from `vts[0]` alone — a single multi-step hindcast whose own `valid_time`s internally mix phase (daily leads at both midnight and 06:00 within one ensemble) was silently misclassified by whichever phase happened to be first, passed `validate_homogeneous_time_step_and_phase`'s homogeneity check, and then had its off-phase leads silently vanish downstream (they never land on a UTC-calendar bucket, so `_resample_observations_to_forecast_step`'s exact-key lookup never matches them). Now raises `ConfigurationError` on internal disagreement; `partition_by_time_step_and_phase` catches that per-hindcast and excludes (with a `structlog` warning) just the offending hindcast, matching the graceful-degradation principle the rest of that function already follows — one malformed ensemble degrades scoring by one hindcast, not the whole partitioning pass.
- **`partition_by_time_step_and_phase` now returns `(cohorts, rejected_count)`, not just `cohorts` (Plan 235 per-run scope, blocker #1).** The rejected count (hindcasts excluded by the previous bullet's internally-mixed-phase check) never reached any caller's completeness accounting before this — a run that silently dropped a malformed INPUT during partitioning still reported every partitioned cohort complete and published a SUBSET as if it were the whole generation. `compute_skills_task`, `compute_combined_skills_task` (summed across every combined model), and `services.onboarding._compute_skill` all fold this into their own completeness gate alongside `cohorts_missing`/`cohorts_combined` — do not call this function and discard the second element. **Generation identity is now content-derived, not the raw flow-minted id (Plan 235 per-run scope, blocker #3, reopens `docs/decisions/plan-235-skill-generations.md`'s D1):** `services.skill.service.resolve_generation_id(invocation_id, scores, diagrams)` hashes the actually-computed score/diagram VALUES and combines that with the flow-minted invocation id (`uuid5`) to derive the row identity actually stored — an unchanged-input Prefect retry re-derives the SAME id (safe collision), a changed-input retry (e.g. a corrected observation) derives a DIFFERENT one, so it can never lose to `ON CONFLICT DO NOTHING` against an earlier, orphaned attempt's stale rows. **Generation-tagged writes are gated by `DeploymentConfig.enable_skill_generations` (default `false` — corrected by the independent-review fixer round; a `true` default would have Release A silently emitting generation-tagged writes before every rollback image understands them) for a two-release rollout (Plan 235 per-run scope, blocker #4)** — `false` (Release A) keeps `compute_skills_task`/`compute_combined_skills_task`/`services.onboarding._compute_skill` on the pre-235 baseline shape (`generation_id=NULL`, no `skill_generations` publish) so a rollback mid-rollout never serves mixed generations to a generation-unaware reader; an operator opts INTO generation-tagged writes only for Release B, once every rollback image in the fleet is generation-aware. Every test that exercises the generation-aware write path must now pass `deployment_config=make_deployment_config(enable_skill_generations=True)` explicitly — a bare `deployment_config=None`/omitted no longer implies it.
- **`compute_generation_fingerprint` (`services/skill/service.py`) now covers every persisted semantic field, not just a score's scalar `score` (independent-review fixer round, blocker).** It previously omitted `flow_regime_config_id` (on both scores and diagrams) and a diagram's own `data` JSONB blob entirely — a retry whose only difference was a corrected diagram or a reconfigured flow-regime boundary re-derived the SAME `resolve_generation_id` output and silently lost to `ON CONFLICT DO NOTHING` against the earlier attempt's stale row. `d.data` is now folded in via `json.dumps(..., sort_keys=True, default=str)` so key order never perturbs the digest. Do not drop either field when extending the fingerprint — anything a reader can observe on a published row belongs in it.
- **A BMA cohort requires BOTH cross-validation folds to produce output (independent-review fixer round, blocker).** `compute_bma_skill_cross_validated` (`services/skill/combined_skill.py`) checks `fold1_complete`/`fold2_complete` (each `bool(scores or diagrams)`) BEFORE calling `_average_skill_scores`/`_merge_fold_diagrams` — previously, one fold legitimately returning `([], [])` (e.g. no usable BMA weights from that fold's training half) let the OTHER fold's single, un-cross-validated result publish as if two-fold CV had succeeded. On an incomplete fold the function returns `([], [])`, which the existing flow-level completeness gate (`compute_combined_skills_task`'s `cohorts_combined` count) already treats as "this cohort did not combine" — no separate flow-level wiring needed.
- **An orphan `hindcast_forecasts` header (no matching `hindcast_values` rows) now RAISES `StoreError` for a run-scoped fetch, not just a log-and-skip (independent-review fixer round, blocker).** `PgHindcastStore.fetch_hindcasts`/`fetch_hindcasts_by_station` still log-and-skip an orphan header for an UNSCOPED fetch (`hindcast_run_id`/`hindcast_run_ids` omitted) — but every production caller through `compute_skills_task`/`compute_combined_skills_task` (T3: both required) is ALWAYS scoped, and a silent drop there happens upstream of every rejected-hindcast completeness gate (blocker #1 above), so a real storage-layer gap would otherwise publish an undercounted "complete" generation. Do not add a broad `except StoreError` around either fetch in the flow layer — the failure is meant to surface loudly.
- **`uq_skill_scores_natural_key`/`uq_skill_diagrams_natural_key` now include `model_id` and a NULL-safe `model_artifact_id` (fixer round, BLOCKER fix, migration 0052 amended in place).** *(Same partial-index caveat as the previous bullet: this tightened shape applies only to `computation_version >= 2`.)* Migration 0052 (previous two bullets) widened both natural keys to include `(time_step_seconds, phase_offset_seconds)` but still indexed `model_artifact_id` RAW (no `COALESCE`) and never indexed `model_id` at all. `services/skill/combined_skill.py::compute_combined_skill` always computes pooled/BMA scores with `model_artifact_id=None` — PostgreSQL treats every `NULL` as distinct from every other `NULL`, so (a) two repeated pooled/BMA computations for the identical stratum never collided under `ON CONFLICT DO NOTHING` and inserted a duplicate row on every re-run, defeating idempotency entirely, and (b) without `model_id` in the key, `POOLED_MODEL_ID` and `BMA_MODEL_ID` scores would have collided with each other the moment `model_artifact_id` was made NULL-safe. `model_id` is now part of both natural keys and `model_artifact_id` is compared via `COALESCE(model_artifact_id::text, '')`. Proved by two real-Postgres integration tests (`tests/integration/store/test_skill_store.py`): `test_repeated_pooled_computation_with_null_artifact_is_idempotent` and `test_pooled_and_bma_null_artifact_scores_do_not_collide` — both proven RED against the pre-fix schema (the first via unbounded duplicate inserts, the second specifically against a COALESCE-but-no-`model_id` half-fix).
- **The tightened natural key is a PARTIAL index (`computation_version >= 2`), with a second, separate legacy index preserving 0051's guarantee below it (Plan 228 per-run scope, 2026-09-03, BLOCKER fix, migration 0052 amended in place, no new migration).** An intermediate version of this migration added `eval_period_end` to both keys as a manufactured per-run recompute identity — **that approach is RETRACTED** (independent design check, 2026-09-03): a safe recompute identity also requires every consumer to read the newest generation and an atomic mark-and-replace covering diagrams (there was none), which is a bigger, interconnected design now owned by **Plan 235** (must land before Plan 228's D3 recompute executes). `PgSkillStore.fetch_latest_scores`/`fetch_latest_diagrams` and their `FakeSkillStore` mirror are back to the plain `max(computation_version)` selection; a later, same-version recomputation of the same stratum again collides under `ON CONFLICT DO NOTHING` — a known, accepted gap until Plan 235 closes it. What this round actually fixes: a plain (non-partial) `CREATE UNIQUE INDEX` over the tightened, `COALESCE`-NULL-safe key would **fail on deploy**, because the live mac-mini's ~115,000 `computation_version = 1` scores legitimately contain repeated NULL-`model_artifact_id` duplicates under 0051's looser (raw, non-`COALESCE`) guarantee. Both `uq_skill_scores_natural_key`/`uq_skill_diagrams_natural_key` are now partial (`WHERE computation_version >= 2`), grandfathering that legacy generation untouched — deletes nothing. Closing the hole this opens (a future `computation_version < 2` write, reachable via `docs/standards/cicd.md`'s one-version rollback compatibility, would otherwise have ZERO uniqueness protection): each table keeps a SECOND partial index, `uq_skill_scores_natural_key_legacy`/`uq_skill_diagrams_natural_key_legacy` (`WHERE computation_version < 2`), in EXACTLY 0051's original shape — a future v1 write is still deduplicated exactly as before, no better, no worse. Proved by `tests/integration/db/test_migration_0052_partial_index.py::test_upgrade_survives_legacy_null_artifact_duplicates` (RED: `UniqueViolation` against a plain tightened index; GREEN once partial) and `tests/integration/store/test_skill_store.py::test_legacy_version_writes_still_deduplicated_after_partial_index_cut` (RED with the legacy index removed: both v1 duplicates survive uncollided; GREEN with it present).
- **`onboarding.py::_make_skill_fn`'s `_compute_skill` now partitions by `(time_step, phase)` before scoring, matching the two `flows/compute_skills.py` tasks (major fix).** It fetches a station/model's ENTIRE `training_period_start..end` window unfiltered by `hindcast_run_id` — the same unsafe shape the flow tasks were fixed to avoid — and `store_hindcast` has no natural-key dedup (previous bullet: "a re-run is additive, not idempotent"), so a training window containing an earlier onboarding's hindcasts at a different `time_step`/phase used to hit `validate_homogeneous_time_step_and_phase`'s hard-raise and fail the ENTIRE onboarding unit (`FAILED_SKILL`) instead of degrading to "fewer cohorts scored at onboarding". Proved by `tests/unit/services/test_onboarding.py::TestMakeSkillFnMixedCadence`, proven RED against the pre-fix unpartitioned call.
- **Operational-input freshness (`observation_staleness_hours`) is now computed independently of the aligned `past_targets` window (fixer round, major fix).** `assemble_station_operational_inputs` and `assemble_assignment_inputs` (`operational_inputs.py`/`track_assembly.py`) both truncate `past_targets`'s fetch to `aligned_lookback_bounds`, which deliberately EXCLUDES the current, still-forming UTC-calendar bucket (Plan 228 D4) — correct for the data the model consumes. Before this fix, `latest_obs_ts`/`observation_staleness_hours` was derived from that SAME truncated `all_observations` collection, so a 06Z cycle with a 10-minute-old reading reported ~6.2h staleness (crossing the default warning threshold for no real reason), and 12Z/18Z cycles were worse. Both functions now fetch the trailing gap `[past_targets_end, issue_time)` separately, UNRESAMPLED, purely to find the latest raw observation — never mixed into `past_targets` itself. Locked by `TestOperationalInputsPastTargetsAreCompleteUtcCalendarBuckets::test_freshness_reflects_the_partial_bucket_not_the_aligned_window` and the equivalent `test_track_assembly.py` test, both proven RED (measured exactly 6.1667h, matching the D4 arithmetic) against the pre-fix code.
- **`_resample_observations_to_forecast_step` now excludes any bucket whose end has not elapsed as of `clock()` (fixer round, major fix).** `observation_fetch_bounds` fetches observations through `valid_time + time_step`, which does NOT guarantee those rows exist yet — a still-forming bucket (e.g. today's daily mean, built from whatever hours happen to have landed so far) would otherwise exact-match a forecast's `valid_time` in `_build_strata`'s lookup and silently score a partial mean as a complete one. The function now takes an explicit `now: UtcDatetime` (`compute_skill_for_station` passes `clock()`) and drops any resampled bucket where `bucket_start + time_step > now`. Locked by `TestIncompleteCurrentBucketExcludedFromScoring` (`tests/unit/services/skill/test_service.py`), proven RED (score 75.0, exactly the average of a 0-error completed pair and a 150-error partial-bucket pair) against the pre-fix code. **Two pre-existing stratification tests** (`TestSeasonStratification`, `TestFlowRegimeStratification`) used hindcast dates AFTER the fixture `clock`'s `_EPOCH` — an unrealistic fixture shape (you cannot hindcast a future date) that this correct filter now catches; their dates were moved to before `_EPOCH` rather than the filter being weakened.
- **`evaluate_skill_gate` now considers only CURRENT rows at the highest `computation_version` (fixer round, major fix).** Migrations 0051/0052 and `_COMPUTATION_VERSION = 2` deliberately let a stale (pre-Plan-228) score and its corrected recompute coexist — `mark_stale` flips `freshness` without deleting the row. `fetch_skill_scores` returns every version/freshness combination, so before this fix a re-evaluation could let a stale v1 value decide the worst score and wrongly reject or promote an artifact whose CURRENT v2 scores said otherwise. `evaluate_skill_gate` (`services/model_onboarding.py`) now filters to `freshness == CURRENT`, then to `computation_version == max(...)` among those, before the sample-size/threshold logic runs. Locked by `TestEvaluateSkillGate::test_stale_v1_score_never_overrides_current_v2` (opposing stale-v1/current-v2 rows, proven RED against the pre-fix code) and `::test_current_v1_score_still_used_when_no_v2_exists` (guards against over-restricting when no recompute has happened yet).
- **Skill scores/diagrams now carry a `generation_id` and a `skill_generations` publication ledger (Plan 235, migration 0054) — the recompute-identity gap the previous bullet's `Plan 235` retraction pointed to.** `latest_generation_predicate` (`store/skill_store.py`) is the ONE rule every reader now applies (store methods AND the three raw-SQL API readers in `api/routes/models.py`/`api/routes/stations.py`, which previously used no filter at all or a THIRD, independent `freshness == "current"` rule) — unifying three incompatible "what is current" definitions the plan's audit found. `generation_id` is deliberately NOT a foreign key (score/diagram rows are written WHILE their generation is still being computed; the ledger row is inserted LAST, by `PgSkillStore.publish_generation`, only after every expected write already succeeded — this IS the completeness gate, since publish is a single, atomic `INSERT`). `mark_stale` is now documented as production-unsafe (D2c: a real `UPDATE`, `sapphire_worker` holds `INSERT` only, no grant added) and `publish_generation` with `score_count=diagram_count=0` is its INSERT-only replacement. `compute_skills_task`/`compute_skills_flow`'s `hindcast_run_id`, and the new `compute_combined_skills_task`/`compute_combined_skills_flow`'s `hindcast_run_ids: dict[ModelId, UUID]`, are now REQUIRED (T3) — omitting either is a `TypeError`, not a silent 1970–2100 unscoped fetch. Station onboarding's own `fetch_hindcasts` call (`services/onboarding.py::_compute_skill`) was ALSO fixed opportunistically (plan-scoped as non-blocking, but contained enough to do here): `onboard_model` (`services/model_onboarding.py`) now mints ONE `hindcast_run_id` shared between its Step 5 (`_run_hindcast`) and Step 6 (`_compute_skill`) calls, so the skill leg scopes its own fetch instead of reading this station/model's entire training-period history. See `docs/decisions/plan-235-skill-generations.md` for the full design record, and `docs/plans/228-hindcast-and-skill-on-wrong-data.md` D3 (now unblocked — mark via `publish_generation`, then recompute, as one operation).
- **Skill depends on hindcast rows already being persisted** — `compute_skills` is fan-out over `(station_id, parameter)` that reads stored hindcasts + observations. Because `store_hindcast` has no natural-key dedup (Persistence map), a re-run is additive, not idempotent — skill callers must key off `hindcast_run_id`.
- **Three lifecycle flows re-verify SHA-256 after the store already did** (store raises `ArtifactIntegrityError` on read — Persistence map): `onboard_model`, `train_models`, and `run_hindcast` each re-hash and raise a plain `ValueError` instead — an exception-type inconsistency; do not standardize one without the rest.
- **The training call itself is a scoped `except Exception` carve-out (Plan 130), not the flow's general exception policy.** `train_models_flow`'s `_train_model_task` (T.3) and `onboard_model_flow`'s `_train_onboarding_model_task` (M.3) each wrap ONLY that call — any raise (including a model's bare `TypeError`/`ValueError` for an anticipated missing-input condition, e.g. `nwp_regression`'s reanalysis-tail gap) is recorded as a failed unit (`TrainingResult.error` / `FAILED_TRAINING`) and the run continues. The SHA-256 re-verify immediately after (previous bullet) and every other phase (hindcast, skill, assignment, smoke test) are UNGUARDED here and still abort the run on raise — do not widen the try/except beyond the training call without re-checking `docs/conventions.md`'s carve-out note.
- **Retrain promotes without a skill gate; onboarding gates first.** `store_and_promote_artifact` moves a retrained artifact straight to ACTIVE, whereas onboarding stores as TRAINING and promotes only on `evaluate_skill_gate(...).passed`. A bad retrain has no skill floor — confirm this asymmetry is intended.
- **`ModelParams` is always `{}` at both call sites** — hyperparameter passthrough is aspirational; do not assume tuned params flow into `train`.
- **`clock` / `rng` are injectable on the core lifecycle flows** (train / onboard-model / hindcast) for determinism, but they **default to live `datetime.now(UTC)` / `random.Random()`**, and *station* onboarding is an exception (no `rng` param; hard-codes `Random(42)` + a `datetime.now` skill callback). Don't assume determinism is enforced everywhere.
- **Concurrency gap**: the `model_training:{model_id}` slot is acquired **only in onboarding**. Deployment-level `concurrency_limit=1` serializes repeated runs of the *same* deployment (Prefect/Docker map), so two retrains queue — but a retrain and a concurrent onboarding for the same `model_id` (two deployments, independent scopes) are NOT mutually exclusive.
- **Lifecycle automation is largely manual-trigger.** `run-hindcast` runs as a subflow and `compute-skills` as a `compute_skills_task.map()` task fan-out, from `train_models_flow` / `onboard_model_flow`; `compute-combined-skills` and `train_models_flow` are cron-less registered deployments with **no automated caller** (trigger-only). **Automated skill-decay-triggered retraining does not exist** (deferred). The hindcast window cap (Plan 094) is **DRAFT** — the wide 1980–2030 default lives in *station onboarding* (`onboard_from_camelsch`), not `onboard_model_flow` (which already bounds to `now.year - 2`); apply the fix to the right module.
- repo-specific Task Exit Gate still applies before PR approval

**Suggested verification:**

- training test per scope: STATION one-artifact-per-station and GROUP one-shared-artifact (concatenation tagged by `station_id`)
- artifact integrity regression: corrupt bytes → `ArtifactIntegrityError` on read; fallback below `FALLBACK_PRIORITY_THRESHOLD` → `ConfigurationError`
- promotion regression: onboarding gates on skill (TRAINING→ACTIVE only on pass) vs retrain promotes unconditionally
- hindcast → skill round-trip proving skill reads persisted rows, plus a re-run-duplication check keyed on `hindcast_run_id`
- skill-metric test against `wmo.md` definitions
- determinism test injecting a seeded `rng` + fake `clock` on a core flow
- full Task Exit Gate for implementation PRs

**Context packet reminder:**

When this map applies, the context packet should name: which touch trigger and lifecycle stage apply; which upstream inputs (scope resolution, sources, `model_priorities`, persisted hindcasts) were inspected; which downstream consumers (forecast cycle, skill-from-hindcast, API readers) are affected or explicitly not; which contracts are at risk and which are aspirational vs real; and which focused tests will prove the change.

### Touchpoint map: Alerting / alert-state

Use this map when a task touches alert **evaluation, state, or delivery** — ensemble/observation threshold checking, the danger-level model, the `Alert` lifecycle (`RAISED` → `ACKNOWLEDGED` → `RESOLVED`), dedup/resolve semantics, or the notification boundary. For **where** alert evaluation attaches to a forecast run (Phase C, the `AlertEligibility` partition, the single all-or-nothing guard), use the **Forecast cycle / assignment selection** map. For `PgAlertStore.upsert_alert` / `acknowledge_alert` write semantics and the (v1.0-removed, 501) `POST /alerts/{id}/acknowledge` route, use the **Persistence / API write path** map. Danger-level / severity definitions are normative in `docs/standards/wmo.md` (WMO-1150 impact-based warnings) — cite it, do not restate. **Aspirational-vs-real is a core hazard here** — much of the notification and state surface is enum/type-only; flagged below.

**Common touch triggers:**

- ensemble threshold checking (`check_station_alerts`, `alert_checker`, `_compute_exceedance` in `alert_strategy`)
- observation threshold checking (`check_observation_alerts`, `observation_alert_checker`)
- danger-level config (`DangerLevelDefinition`, `DeploymentConfig.get_danger_level_definitions`)
- multi-model alert combination (`ModelCombinationStrategy` enum + the `ModelAlertStrategy` Protocol — `PrimaryModelStrategy` / `PooledEnsembleStrategy`)
- ensemble-adequacy / representation gates (`_ensemble_size_adequate`, MEMBERS vs QUANTILES)
- the `Alert` lifecycle / `AlertStatus` / `AlertSource`
- notification delivery (`NotificationChannel`, `NotificationAdapter`, `Alert.notified_at`)
- tests exercising alert raise / resolve / acknowledge

**Upstream inputs to inspect:**

- the alert-eligibility partition that gates which ensembles reach the checker (owned by the **Forecast cycle** map — models declared `CURRENT_OBS_PROXY` / `NO_EVENT_INFORMATION` never raise)
- forecast path: `config.enable_forecast_alerts`, `config.threshold_check_mode`, `config.alert_model_strategy` (the alert combination-strategy knob — **not** `config.forecast_combination_strategy`, which is the unrelated forecast-cycle output-combination field owned by the **Forecast cycle** map), ensemble-size floors
- observation path: `config.enable_observation_alerts` (its on/off gate), plus the latest `QC_PASSED` observation within lookback
- `DangerLevelDefinition`s (name, `trigger_probability`, `direction`) from deployment config

**Core implementation touchpoints:**

- forecast path: `check_station_alerts` → per-danger-level exceedance vs `trigger_probability`; `_compute_exceedance` reduces across lead times
- observation path: `check_observation_alerts` — a **separate, fully-wired** point-threshold checker (latest value vs threshold, no probability, no direction), invoked from the observation-ingest flow
- combination: `ModelCombinationStrategy` selection in `alert_checker` + `alert_strategy`
- state writes: `PgAlertStore.upsert_alert` (write semantics owned by the **Persistence** map); `resolve_alert` is a trivial in-place status flip to `RESOLVED`
- acknowledge: `POST /alerts/{id}/acknowledge` → `acknowledge_alert` (owned by the **Persistence** map)
- delivery boundary: `NotificationChannel` / `NotificationAdapter` Protocol (**no concrete implementation exists**)

**Downstream consumers to inspect when behavior changes:**

- the acknowledge route + any `AlertStatus` reader if the state set or transitions change (**Persistence** map)
- API / dashboard alert readers if `Alert` shape, `alert_level` string domain, or `AlertSource` changes
- pipeline monitoring — `DATA_UNAVAILABLE` and `AlertSource.PIPELINE` belong to Flow 4, **not** this subsystem (see contracts)
- tests / fixtures asserting raise/resolve/dedup or acknowledge branches

**Contracts that must not change silently:**

- **The threshold statistic is reduced by MAX across lead times** ("alert if any lead time exceeds") — not mean/single-quantile. Changing the reduction silently shifts trigger sensitivity across the whole subsystem. See `_compute_exceedance`'s docstring for the MEMBERS/QUANTILES computation.
- **Dedup is by active rows only: a `RESOLVED` row never blocks a fresh raise for the same station/level/source** (resolution is final per row). The active-row unique index is owned by the **Persistence** map.
- **Danger levels are independent, concurrently-active rows — there is no supersede/auto-resolve between them.** One station can simultaneously hold `RAISED` at two levels; each clears only when its own probability drops. `DangerLevelDefinition.display_order` is display ordering, **not** precedence.
- **`Alert.first_detected_at` is NOT preserved across re-raises** — `upsert_alert`'s ON CONFLICT resets it to the new trigger time every cycle. Do not build duration-based logic on the assumption it is stable.
- **Auto-resolve is completeness-gated and never fires on missing data.** A level resolves only when no longer exceeded **and** every configured parameter was evaluated this cycle; on missing sensors/models active alerts **persist silently** (deferred, Plan 039). There is **no hysteresis**: `resolve_probability`, `min_trigger_duration`, `min_resolve_duration` on `DangerLevelDefinition` (the `*_hours` names are the deployment-config boundary equivalents) are validated but **never read** — aspirational.
- **`BELOW`-direction is aspirational in the forecast path only.** `check_station_alerts` evaluates only `ThresholdDirection.ABOVE`; the observation path has no direction concept (`StationThreshold` has no `direction` field, always compares `>=`). A non-`raw` `threshold_check_mode` is **rejected — the check skips and logs `alert.check_mode_rejected`** (it does not fall back to raw). `BMA` / `CONSENSUS` are not implemented: **multi-model input degrades to POOLED / PRIMARY with an `alert.strategy_degraded` warning**, while single-model input resolves straight to PRIMARY. Only PRIMARY and POOLED are real.
- **Alert delivery is not implemented — "webhook-only" is convention, not enforcement.** `NotificationChannel` lists `EMAIL`/`SMS`/`WEBHOOK` and `NotificationAdapter` is a Protocol, but **no concrete adapter exists** and `Alert.notified_at` is hard-coded `None`. Nothing sends, retries, or enforces webhook-exclusivity. (The Slack poster in `ops.watchdog` is pipeline-health, **not** flood-alert delivery.)
- **The flood-alert state model excludes `DATA_UNAVAILABLE`** (only `RAISED`/`ACKNOWLEDGED`/`RESOLVED`). `AlertSource.PIPELINE` exists but no `PIPELINE`-sourced `Alert` is produced — station-dark detection writes a `PipelineHealthRecord`. Pipeline alerting is Flow-4 deferred (Plan 039).
- **`alert_level` is a free-form string keyed to deployment `DangerLevelDefinition`s** — not a fixed enum, not yet WMO tri-color-locked (a v1 item per `wmo.md`).
- **Acknowledge-route atomicity (the RESOLVED-guard TOCTOU race) is a Persistence-map contract** — do not re-derive or duplicate the fix here.
- repo-specific Task Exit Gate still applies before PR approval

**Suggested verification:**

- exceedance-reduction test proving MAX-across-lead-time on both MEMBERS and QUANTILES paths
- combination-strategy test per reachable branch (PRIMARY, POOLED, and BMA/CONSENSUS → documented fallback)
- resolve regression: exceeded→cleared resolves only when all parameters evaluated; missing-data leaves the alert active (Plan 039)
- dedup regression: re-raise merges the active row; a `RESOLVED` row does not block a fresh raise
- observation-path test (point threshold, latest `QC_PASSED` value)
- full Task Exit Gate for implementation PRs

**Context packet reminder:**

When this map applies, the context packet should name: which touch trigger applies (evaluation, state, or delivery); which upstream inputs (eligibility partition, config flags, danger-level defs) were inspected; which downstream consumers (acknowledge route, API/dashboard readers, pipeline monitoring) are affected or explicitly not; which contracts are at risk and which are aspirational vs real; and which focused tests will prove the change.

---

### Touchpoint map: LINDAS / BAFU observation ingest

Latest-timestamp lookup retains a correlated authority EXISTS with literal
`OFFSET 0` so PostgreSQL can use the existing observation timestamp index rather
than globally scanning the security-barrier authority view (issue 549). Only
`PgObservationStore.fetch_latest_timestamp` uses this planning boundary. It shares
all purpose validation and eligibility rules with ordinary readers; never remove
the authority predicate or apply the planning boundary to other reads by default.
Verify held/canonical fallback semantics and worker-role PostgreSQL query plans
when changing this path.

**Lockstep copy.** `flows/ingest_observations.py::_evaluate_qc_window` (with `_aggregate_qc_status`) has a deliberate copy in `services/station_observation_qc.py::run_stage1_qc` (Plan 540 M3b, used by `cli/load_station_observations.py`); a change to either must be made in both, and `tests/unit/services/test_station_observation_qc.py::TestParityWithLiveIngest` must still pass.

**D1 unit-safe dispatch (build only, inactive by default).**
`flows/bafu_ingest.py` carries complete station outcomes, including failed or
all-quarantined captures, into `BafuStationCaptureBatch`. The injected immutable
registry must match the live adapter. `PgBafuUnitWriter` owns admission and
reconciliation; generic raw writes exclude the whole captured station. Other
parameters share the atomic transaction. UNKNOWN/SUPERSEDED do not trigger split
writes or automatic retries. QC receives only currently proven canonical outputs.
The existing capture cursor remains separate from trusted-read visibility.

`SAPPHIRE_BAFU_UNIT_INGEST_CONFIG` is an optional JSON file path. Its only top-level
keys are `registry` (the existing versioned registry schema) and `quota` (required
positive integers: `max_station_events`, `max_station_receipts`,
`max_station_evidence_bytes`, `max_batch_bytes`). No defaults or station policies
are seeded. Absent config retains legacy/replay behavior; config cannot override
injected dependencies. Activation still needs approved evidence, quota/retention,
refresh ownership and cutover holds. The dedicated factory uses NullPool, fresh
READ COMMITTED transactions and a 5-second connect timeout; existing journal locks
set 5-second lock and 30-second statement timeouts. It never changes the shared
AUTOCOMMIT connection. Test injection requires both registry and writer.

Flow results retain typed unit outcomes. `observations_stored` counts acknowledged
new canonical inserts/restatements (including other parameters), not evidence-only
changes or replayed receipts. Reconciled receipts expose their historical counts
in `bafu_unit_results`; they do not claim a new write. Skipped includes unchanged,
withheld and unacknowledged attempted canonical rows. Source-native quarantine is
not counted as a canonical observation. Fetch-health details include partial
parameter diagnostics and a second post-dispatch record for capture persistence
outcomes. Failed quarantine capture remains a station failure. Health reads order
by `checked_at DESC, id DESC`, so final dispatch records win same-time ties.
Fetch counts remain fetch-only; combined fetch/dispatch failure severity is
CRITICAL when all stations fail, WARNING for partial failures. Due registry
refresh appears as `unit_refresh_due_station_ids` and WARNING without withholding.
In unit mode, non-finite ancillary values quarantine the original discharge
capture as `SUBJECT_MALFORMED`; batch validation failures are station-local and
never trigger generic fallback. The shipped worker URL uses `postgresql+psycopg`;
production store setup does not rewrite its driver.
Historical migration rollback tests use fresh disposable clusters pinned to the
migration's own upper revision, with SQL-era seeds instead of current stores.
They must not downgrade current head through the 0076/0078 recovery barriers;
those guards remain fail-closed. Current-head role/bootstrap checks stay separate.
Observation lineage snapshots retain the existing persistent source/QC fields,
not ephemeral `qc_read_token`, `qc_context_segment` or `qc_context_requirement`.
Strict snapshot validation still rejects unknown fields. Isolation fixtures check
the original 13 persistent fields and independently require ordinary QC context.


**Unit-normalization build:** strict parsing/conversion, versioned source-unit
registry, source captures and station-batch identity are implemented locally in
`adapters/bafu_discharge_units.py`, `adapters/bafu_discharge_capture.py`,
`config/bafu_units.py` and the `types/bafu_*` modules. `HydroScraperAdapter` has an
opt-in capture path; no live constructor is switched. `store/bafu_batch_journal.py`
and migration 0074 provide private admission/receipt records, not capture success.
Migration 0075 adds immutable evidence and additive named read holds/releases;
`store/bafu_unit_read_filter.py` supplies the tested trusted-read SQL predicate.
The atomic value writer is locally implemented but unwired; complete reader/QC
wiring remains unfinished. Migration 0076 adds empty approved protection scopes,
invoker-rights mutation-boundary/deferred write guards and safe worker projections;
`tests/integration/db/test_bafu_unit_guards.py` covers real-role commit boundaries.
`test_bafu_guard_regressions.py` additionally covers caller float precision,
adjacent doubles, altered-session writer commits, database admission locking,
stale isolation and same-transaction event/receipt supersession. PostgreSQL checks
may run early: verify SET CONSTRAINTS IMMEDIATE→DEFERRED and savepoint rollback
against BOTH later admission and OLD/NEW observation mutation boundaries. Only
current-transaction receipts seal captured states; historical receipts do not.
Verify the ordinary AFTER ROW seal against later BEFORE rewrites. Any admitted
or rejected identity pins station network/code/kind even with empty scopes;
check same-transaction toggles and concurrent station updates without widening grants. Changes to
row proofs must keep native float bits separate from Python document digests;
changes to admission must preserve rejected-ID binding and rejected-not-fence rules.
See the schema lock-order limitations; direct SQL is not claimed deadlock-free.
No scope/hold or runtime path is activated. The immutable journal also records
rejected identities; only admitted dispositions may order work or authorize future
database-guarded effects. Reconciliation without a receipt is a snapshot, not proof
of rollback. Per-batch quotas include event and receipt bytes. Review `docker/bootstrap-roles.sql` and `api/routes/tables.py` whenever
adding these private records. No unit is inferred from `isLiter`, and existing
canonical replay must not be converted again. Follow the
[bounded implementation plan](plans/2026-10-28-bafu-observation-unit-normalization.md).

**DHM observation ingest (Plan 300) shares Flow 2's integration boundary.** When
editing selection, watermarks, per-station outcomes or QC intervals also inspect:
`config/river_stations.py` (merged source selection), `config/dhm.py` (typed
configuration/bindings), `adapters/dhm.py` (history parsing, pagination, pacing),
`flows/ingest_observations.py` (DHM construction/fetch client lifetime,
`_cursor_parameter_for_station`, `_run_qc_task` recovered timestamps),
`types/enums.py::FetchOutcomeCause`, and `tools/record_fixtures.py` (BAFU type guard).
Focused checks are `tests/unit/adapters/test_dhm.py`,
`tests/unit/config/test_dhm.py`, `tests/unit/config/test_river_stations.py`,
`tests/unit/flows/test_ingest_observations_dhm.py`, and the existing ingest,
weather, fetch-health, restatement, derivation and recorder tests. DHM shares the
outcome protocols, not LINDAS's rate limiter or snapshot-empty policy. Plan 272
also owns a candidate change to the QC-window site: reconcile both regression
sets when its cadence-reachability implementation lands. See the
[DHM activation procedure](requirements/dhm-api-examples/README.md).

Use this map when a task touches anything that calls `lindas.admin.ch` — the shared
rate limiter, either LINDAS-caller adapter, the operational ingest's per-station
fetch-failure reporting, or either LINDAS-caller cron schedule. See
`docs/decisions/bafu-lindas-rate-limit.md` (Plan 175) for the measured rate-limit
contract this subsystem exists to respect, and `docs/decisions/bafu-lindas-monday-window.md`
for the separate Monday-publish transient this subsystem must not be confused with.

**Common touch triggers:**

- the shared limiter (`adapters/lindas_rate_limiter.py` — `TokenBucketLindasLimiter`,
  `LindasLimiterConfig`, the `LindasRateLimiter` Protocol)
- either LINDAS-caller adapter (`adapters/bafu_observation.py`,
  `adapters/hydro_scraper.py`)
- the shared query layer (`adapters/lindas_hydro_query.py`, Plan 186 T1/D2) — SPARQL
  query text/constants (`build_whole_graph_query`, `QUERY_LIMIT`, the dimension/graph
  URIs) and the non-raising `parse_subject_key` helper. Both callers import from here;
  grouping, validation and failure policy stay adapter-local (see D2 below)
- `HydroScraperAdapter.fetch_observations_batch` / `StationFetchOutcome` /
  `FetchOutcomeCause` — the ingest flow's per-station failure reporting. Since Plan
  186, this issues ONE whole-graph fetch per call (not one request per station) and
  filters locally to the passed `station_configs`
- `ingest_observations_flow`'s `PipelineCheckType.OBSERVATION_INGEST_FETCH` health
  record
- either LINDAS-caller cron schedule (`SCHEDULE_INGEST_OBSERVATIONS`,
  `SCHEDULE_COLLECT_BAFU_OBSERVATIONS`) in `docker-compose.yml` or
  `cli/register_deployments.py`
- `tools/record_fixtures.py`'s BAFU path, `tests/integration/live/test_lindas_live_schema.py`,
  `tests/integration/live/test_lindas_publish_lag.py` (Plan 176 T7 — extended publish-lag
  measurement; `live_lindas_lag` marker, NOT swept by the `live_lindas` weekly workflow)
- `cli/bafu_observation_audit.py` (Plan 176 T8) reads the archive only — it is
  NOT a LINDAS caller and carries no limiter

**Upstream inputs to inspect:**

- the measured rate-limit contract (burst 3, ~1 slot refill per 3-4 s, no
  `Retry-After`) — do not re-derive it from a fresh probe without updating
  `bafu-lindas-rate-limit.md`
- `config.toml` / overlay `[adapters.river_stations].endpoint` and
  `[adapters.bafu_observation].archive_base_path` (the Plan 136 collector's
  quarantine gate — unrelated to this subsystem's limiter, but shares the
  endpoint)
- the onboarded station roster feeding `ingest_observations_flow` (D5's scaling
  ceiling on the OLD per-station design; Plan 186 made ingest cost flat in station
  count, so this is no longer a scaling risk — see below)

**Core implementation touchpoints:**

- `TokenBucketLindasLimiter.call` — pacing (token-bucket acquire, once per HTTP
  attempt, including retries — round 2) + bounded 429/5xx/transport retry (attempt
  cap AND wall-clock deadline, independently). `send` runs on the calling
  thread; the deadline gates when a new attempt or retry sleep may START, and
  each attempt is bounded by the HTTP client's own phase timeouts
- `BafuObservationAdapter._post_with_retries` / `HydroScraperAdapter.
  fetch_observations_batch` — both translate `LindasRateLimitExhausted` into their
  own error shape (`AdapterError` for the collector; `StationFetchOutcome.
  failure_cause` for ingest, broadcast to every eligible station — D4)
- `HydroScraperAdapter._group_by_requested_subject` / `._extract_one` (Plan 186 T2)
  — the ingest-local grouping/extraction split D2 requires: bindings are grouped by
  *usable subject only* (non-raising `parse_subject_key`, dropped silently if
  unattributable or not one of the requested `(code, station_kind)` keys), then each
  requested station's OWN group is validated independently via `_parse_bindings_typed`
  — a malformed binding for a station not in this batch is never looked at, and one
  station's malformed/absent data cannot fail another (subject-local, D4)
- `protocols/adapters.py`'s `BatchStationDataSource` — narrow capability Protocol
  for `fetch_observations_batch`; `HydroScraperAdapter` and `ReplayStationAdapter`
  both satisfy it (round 2 — `ingest_observations_flow`'s `adapter=` parameter is
  typed against this, not the concrete `HydroScraperAdapter`)
- `ingest_observations_flow` — fetch → `_append_fetch_health_record` (BEFORE
  store/QC) → store → QC → result union of fetch + QC failures
- Plan 317 T1 (the owner's decision in 272 T2b item 8): `_run_qc_task`'s
  **in-memory** pick-up set is `_QC_PICKUP_STATUSES` = `{RAW, QC_UNCHECKED}`, so
  a row stored unchecked is re-judged (and its verdict overwritten, 272:847)
  once a later window holds enough context. ⛔ The fetch above it stays
  **unfiltered** — it is what supplies the already-checked neighbours that
  cadence inference and the temporal rules need; narrowing it would degrade QC
  silently. `IngestResult.qc_rechecked` / `.qc_newly_checked`, the
  `ingest.qc_complete` event and the `OBSERVATION_QC_UNCHECKED` health record
  split the judged rows by what they were before the run. Asserted in
  `tests/unit/flows/test_ingest_observations_recheck.py`
- Plan 323 T4 (D4, D5): a reading is `QC_PASSED` only if some selected rule actually
  **judged** it — `Stage1QualityChecker.check_with_coverage` returns the flags and the
  `judged` set, taken from the rule functions themselves (no neighbour, no value, no
  baseline, a short `frozen_sensor` stretch ⇒ not judged). A pending reading nothing
  judged is stored `QC_UNCHECKED` and reported in a separate
  `OBSERVATION_QC_UNJUDGED` health record (`reason = "no_check_could_run"`, observation
  ids as strings) that the watchdog does **not** probe; it is counted as
  `IngestResult.qc_unjudged`, apart from the zero-rule `qc_unchecked` (zero-rule wins).
  Reach: datum-less water level — every Swiss river station today — after any gap.
  Asserted in `tests/unit/flows/test_ingest_observations_unjudged.py`
- Plan 323 T2: observation QC declares **eleven 3600 s rows** (discharge, water_level:
  `range_check`, `rate_of_change`, `spike`, `gross_outlier`; water_temperature: no `spike`; no
  `frozen_sensor` — D2), so an hourly group no longer selects zero rules. They are network-less
  rows, `rule_version` `"1.0.0"`, and must stay identical across `config.toml`,
  `docs/spec/config-reference.toml` and `_default_swiss_qc_rules()` (rule-set `version`
  `1.2.0` in the two TOML files; the fallback keeps `1.0.0`). Two values are derived from 26.9 days
  of hourly history and are provisional (water_temperature `max_rate` 2.358, discharge `spike`
  `tolerance` 0.75); the rest copy the 600 s row. Asserted in
  `tests/unit/config/test_qc_rules.py::TestHourlyRules`
- Plan 323 T3 — **why a QC group can select zero rules, and where each cause is answered**
  (the `OBSERVATION_QC_UNCHECKED` health record and the watchdog alarm on it). ⚠️ The record's
  `reason` does **not** separate the two causes cleanly — read the inferred step as well:
  - **A cadence the rule set does not declare** — a station whose readings steadily arrive at a
    step no `[[qc_rules.rules]]` row carries (900 s, 1200 s, 3600 s before Plan 323 T2). Recorded as
    `reason = "no_rule_declares_it"` with the station's usual step. Answer: add rule rows under the
    loose-first posture — range bounds and `k_sigma` copied from an existing cadence, change
    limits (`rate_of_change`, `spike`) the larger of 2 × the 99.9th percentile of the series' own
    measured statistic and the shorter cadence's value; **not** a factor applied to another row.
    Selection matches the cadence exactly (Plan 272 D1) and **no plan commissions nearest-cadence
    matching**. Example: Plan 323 T2 (eleven 3600 s rows).
  - **A gap inside a known cadence** — a missing or late reading leaves the 2 h QC window with too
    few readings, or an off-grid median. It is recorded under **either** reason:
    `no_cadence_inferable` when fewer than two distinct readings are in the window (no step at
    all), or `no_rule_declares_it` at an off-grid step (5400 s or 7200 s at an hourly station).
    ⛔ For the second, **do not add rule rows**: the station's real cadence is declared and the step
    is a symptom of the gap. Answer: **Plan 400's** inference change (a separate bounded look-back
    used for cadence only). Until Plan 400 lands, these checks stay `QC_UNCHECKED` and the watchdog
    reports them. How to tell the two causes apart: is the recorded step the station's usual
    cadence (steady, add rows) or a multiple / odd value of it (a gap, Plan 400)?
  - ⚠️ The zero-rule entries **count runs, not readings** (unchecked readings are re-picked on
    every 5-minute run), so their share is not a per-reading coverage figure — measure that per
    reading (Plan 323 T5).
  - **A rule WAS selected but could not judge a reading** (no neighbour, no value, no baseline —
    datum-less water level after a gap, above all) is a third, different case: the reading stays
    `QC_UNCHECKED`, recorded as `no_check_could_run` in `OBSERVATION_QC_UNJUDGED`, which is
    **not** alarmed on (T4, D4, D5) — never a pass. Datums (Plan 403) remove most of these for
    water level.
- Plan 217 (M-G1): the fetch now also pulls `StationKind.WEATHER` (joining
  RIVER/LAKE, D1). Weather stations gate on `station_status` alone — the
  `GaugingStatus.GAUGED` filter is RIVER/LAKE-only (D2), since `gauging_status`
  *defaults* to GAUGED and is a discharge (rating-curve) concept, not a weather
  one. The `fetch_latest_timestamp` cursor parameter comes from an explicit
  `_cursor_parameter_for_kind` mapping (D3, WEATHER → `"precipitation"`) that
  raises `ConfigurationError` on an unhandled `StationKind` rather than
  defaulting; calculated-station derivation stays RIVER/LAKE-only regardless of
  a WEATHER station's `gauging_status` (D4). No adapter maps `WEATHER` yet
  (`HydroScraperAdapter` drops it, D5) — weather stations are eligible and
  cursor-correct but unserved until M-G2, and no QC rule matches
  `"precipitation"` yet (M-I4). See
  `docs/design/dhm-precipitation-milestones.md` § M-G1 and
  `docs/plans/archive/217-weather-station-observation-ingest.md`.
- the two cron defaults, each living in TWO places (compose init env + the Python
  fallback) — see the Prefect/Docker/deployment map for the general pattern
- Plan 176 D2/D3: `collect_bafu_observations_flow`'s `cycle_at` is now DATA-derived
  (the response's modal `measurement_time`, truncated to the 10-minute grid) —
  the flow FETCHES BEFORE it can dedup (the key is unknowable from the clock
  alone). A dedup skip still appends a freshness heartbeat using `run_at`; only
  the archive WRITES are skipped (D3 — the trap inside D2)
- Plan 176 D5: `collect-bafu-observations` now shares the `ingest` pool with
  `ingest-observations` — this does **not** create implicit rate-limit
  coordination between them (see "Pacing is process-local" below); it is
  insurance against worker-side poll-cycle starvation, unrelated to the
  schedule-separation contract this map otherwise documents

**Downstream consumers to inspect when behavior changes:**

- the watchdog (`ops/watchdog.py`) if `BAFU_OBSERVATION_FRESHNESS` semantics change
  (it queries that check type directly; `OBSERVATION_INGEST_FETCH` has **no** probe
  wired yet — Plan 175 § Residual forks #1)
- `/api/v1/health/detail` and the dashboard health page, the only current visibility
  for `OBSERVATION_INGEST_FETCH`
- `tools/record_fixtures.py` constructs `HydroScraperAdapter`/`BafuObservationAdapter`
  directly and gets the default limiter by construction; changing the default
  limiter config changes its behavior too. The live LINDAS schema test
  (`test_lindas_live_schema.py`) instead shares ONE `TokenBucketLindasLimiter`
  instance (a module-scoped fixture) across every adapter it builds (round 2) — a
  fresh-per-class limiter let one test's real upstream consumption go unseen by
  the next, producing a predictable 429 the zero-429 assertion could not survive

**Contracts that must not change silently:**

- **All in-process production LINDAS callers go through the shared limiter.** The
  verified caller set (Plan 175 D6): `adapters/bafu_observation.py`,
  `adapters/hydro_scraper.py` (**every** public method, including
  `verify_gauge_reachable` — fixer-round hardening closed a gap where that probe
  POSTed directly), `tools/record_fixtures.py` (constructs `HydroScraperAdapter`
  and calls `fetch_observations`), `tests/integration/live/test_lindas_live_schema.py`,
  and `tests/integration/live/test_lindas_publish_lag.py` (Plan 176 T7). A new
  LINDAS caller that builds its own `httpx.Client` POST instead of going
  through one of these two adapters silently re-opens the collision this
  subsystem exists to close.
- **Pacing is process-local, not cluster-wide.** A token bucket inside one process
  cannot enforce a shared budget across two different Prefect work-pool processes —
  cross-process safety rests on schedule separation (the two cron minutes), not on
  the limiter. **Still true after Plan 176 D5 moved both LINDAS-calling
  deployments onto the SAME `ingest` pool**: `ProcessWorker` submits each flow
  run as its own OS subprocess, so co-location on one pool does not give the
  two deployments a shared limiter instance either — do not assume the pool
  move bought any pacing coordination it did not have before. Do not treat
  the limiter as a substitute for schedule separation.
- **`Retry-After` is untrusted input.** Any change to the limiter's parsing must keep
  the clamp (`LINDAS_MAX_DELAY_S`), the floor (`LINDAS_RETRY_FLOOR_S` — a
  `Retry-After` value BELOW the floor is clamped UP, not honoured verbatim), and the
  total wall-clock deadline (`LINDAS_TOTAL_DEADLINE_S`) — both delay bounds
  independent of the attempt-count bound. This includes a numeric value large
  enough to overflow `float()` or exceed CPython's int-string-conversion digit
  limit (round 2) — both must clamp to `LINDAS_MAX_DELAY_S`, never raise past
  `_parse_retry_after`.
- **The 120 s deadline covers bucket wait too, and bounds when work STARTS.**
  `TokenBucketLindasLimiter.call` starts its clock BEFORE token acquisition, not
  after, and re-checks the remaining budget before every attempt. The guarantee
  is: **no new attempt and no retry sleep starts past the deadline.** It does
  NOT abort an in-flight request — each attempt is bounded by the HTTP client's
  own configured connect/read/write/pool timeouts. An earlier version ran `send`
  on a daemon thread joined with a hard timeout to get a stricter bound; that
  bounded the caller's wait but abandoned the thread and its live request, so
  repeated timeouts leaked both while reporting the call exhausted. The thread
  was removed in favour of the weaker, honest bound.
- **The fetch health record is written IMMEDIATELY after fetch reconciliation, before
  store/QC.** Moving it later would let a downstream storage/QC failure suppress the
  one signal this subsystem exists to guarantee.
- **`StationDataSource.fetch_observations` keeps its locked list-only shape.** The
  typed per-station outcome (`fetch_observations_batch`, captured by the narrow
  `BatchStationDataSource` Protocol) is an ADDITION any `StationDataSource`
  implementation may also offer — `HydroScraperAdapter` and (round 2)
  `ReplayStationAdapter` both do — not a `StationDataSource` Protocol change;
  widening that Protocol itself was the explicit rejected alternative (see
  `docs/spec/types-and-protocols.md` § StationDataSource).
- **`ReplayStationAdapter` requires a UNIQUE `station_code` across a requested
  batch's `station_configs` (Plan 217 fixer round).** The fixture keys rows by
  `station_code` alone (`docs/plans/archive/020-phase3-replay-recording.md`),
  but `code` is only unique per `(network, code)` in the DB
  (`uq_stations_network_code`) — Plan 217 made this reachable for the first
  time in practice by adding WEATHER to the same fetch as RIVER/LAKE, so a
  weather station and a river station on different networks can now
  legitimately share a bare code in one replay batch. `fetch_observations`/
  `fetch_observations_batch` raise `ConfigurationError` on any such collision
  rather than silently routing a matching row (e.g. discharge) to whichever
  config happened to be last in the list. Do not "fix" this by reverting to
  last-write-wins; if fixture identity ever needs to be more than
  `station_code`, that is a fixture-schema change (adds a `network` column),
  not a lookup-order fix.
- **The per-station fan-out was replaced by a whole-graph fetch (D5, RESOLVED —
  Plan 186).** `HydroScraperAdapter.fetch_observations_batch` issues ONE SPARQL
  request per call regardless of station count, indexed by `(gauge_code,
  lindas_kind)` and filtered locally — see `bafu-lindas-rate-limit.md` for the
  before/after arithmetic. Do not reintroduce a per-station request loop; the
  `flat_in_station_count` test in `tests/unit/adapters/test_hydro_scraper.py`
  locks this with `max_retries=0`.
- **Whole-batch vs subject-local failure semantics (D4) — do not blur these.** A
  transport/HTTP fault on the one request (429/5xx/connect error) fails EVERY
  eligible station in the batch with the same cause — a deliberate change in kind
  from the old per-station isolation (Q1, accepted). A malformed binding or an
  absent/incomplete subject stays SUBJECT-LOCAL — it must never touch another
  station's outcome. A mutant that broadcasts a subject-local fault, or that
  emits a single outcome instead of one-per-eligible-station on a whole-batch
  fault, is the one most likely to survive a thin test suite — see the "Subject-
  local isolation" / "Whole-batch causes" test classes for the lock.
- **An unmatched/invalid station code is now a lookup MISS (`NO_DATA`), not a
  pre-request `MALFORMED_RESPONSE` (Q2).** Ingest no longer interpolates
  `site_code` into SPARQL at all, so `_SITE_CODE_RE`'s injection guard has no
  surface left in this path and does not fire here. The guard survives ONLY in
  `_build_sparql_query` / `verify_gauge_reachable` (the onboarding-time probe,
  still one-request-per-gauge). Do not "fix" a NO_DATA-on-bad-code result back to
  MALFORMED_RESPONSE by reflex — that would be reintroducing a guard this design
  deliberately removed from the ingest path.
- **The quarantine boundary is query-sharing only, not adapter-sharing (D2).**
  `adapters/lindas_hydro_query.py` shares SPARQL text/constants and the
  non-raising `parse_subject_key` key helper — nothing else. `BafuObservationAdapter`
  keeps its own raising, fail-the-whole-fetch grouping (`_SparqlTriple`,
  correct for an archive snapshot); `HydroScraperAdapter` keeps its own
  non-raising, subject-local grouping. Do not lift `BafuObservationAdapter`'s
  grouping loop into the shared module and call it from ingest — it raises on a
  malformed binding anywhere in the graph, which would fail every station in one
  batch and destroy the D4 isolation guarantee above. This is a WEAKER structural
  guarantee than Plan 136's separate-adapter quarantine (DC-2) — a separate
  mapper, not a separate adapter — flagged deliberately in Plan 186, not an
  oversight.
- **A cron default lives in TWO places; the compose fallback is the one that
  deploys.** See the Prefect/Docker/deployment map's general version of this
  contract; `tests/unit/test_compose_schedule_default.py` locks both
  LINDAS-relevant schedules.

**Suggested verification:**

- limiter unit tests with a fake clock + recording sleeper (never real time, never
  the network) — retry-after clamp, total-deadline abort, bucket-pacing, exhaustion
- exhaustion test asserting the EXACT HTTP attempt count (a success-path retry test
  cannot detect a retained/duplicated outer retry loop)
- a real-adapter-over-`httpx.MockTransport` regression test for the incident itself
  (transient 429 → 200 → OK heartbeat, not CRITICAL)
- `stations_failed` / `OBSERVATION_INGEST_FETCH` detail-key tests: mixed
  success/failure, all-failure (must not read as success), and a storage failure
  AFTER fetch (the health record must still have persisted)
- the compose + registration cron-schedule lock tests (non-divisible-by-5, disjoint
  from the other LINDAS/BAFU crons)
- full Task Exit Gate for implementation PRs

**Context packet reminder:**

When this map applies, the context packet should name: which LINDAS caller(s) are
touched; whether the change affects pacing, retry, or schedule separation (or more
than one); which downstream consumers (watchdog, health API, fixture recorder, live
test) are affected or explicitly not; which contracts are at risk (especially the
process-local-pacing and D5-scaling-ceiling caveats); and which focused tests will
prove the change.

## Plan 340 T2 — forecast-evidence preservation touchpoints

- `alembic/versions/0059_forecast_preservation.py`, `db/metadata.py` and
  `docker/bootstrap-roles.sql` add append-only preservation attestations and block
  cleanup of evidence-linked forecasts, values and model artifact metadata. The
  worker can insert attestations; the API cannot.
- `ops/evidence_backup_host.py` runs on the host against a distinct protected
  volume; `ops/evidence_backup_worker.py` uses the existing backup read role for
  describe/dump/assessment input and the worker role for attestation.
  `scripts/restore-rehearsal.sh` verifies the restored evidence chain, including
  output-value digest, in a disposable PostgreSQL instance. The host `assess`
  command exposes immutable capture and derived preservation status to operators;
  `reconcile` restores the newest dump's own attestation after disaster recovery.
- `ops/protected_evidence_backup.py` verifies backup and image hashes, freshness,
  device separation and the publication gate. `services/forecast_preservation.py`
  derives effective status from immutable capture status plus a matching verified
  attestation; backup freshness is a separate live condition.
- `docker-compose.yml` passes `SAPPHIRE_IMAGE_DIGEST` to the forecast worker.
  Operators must set it to the running image ID. `config.toml` sets the six-year
  evidence floor and 36-hour backup freshness limit. See `standards/cicd.md`
  § Protected forecast-evidence backup for the host procedure and open DHM
  deployment inputs.
- `scripts/launchd/prune-docker.sh` asks the backup worker whether evidence
  exists and then skips all image pruning once it does; an unreadable inventory
  fails closed. Build-cache pruning remains enabled. This protects the Mac mini's
  captured image bytes until a separate backup target exists.
- Plan 805 A5b: shadow-model forecasts carry `evidence_incomplete` rows with
  reason `shadow_model` (plus the store's `thresholds_unavailable` when unbound).
  Assessment treats them as an ordinary incomplete capture; the worker's backup
  sample needs a snapshot and its pending set needs a publication decision, so
  neither ever selects one (tests: `test_evidence_backup_host.py`,
  `test_forecast_evidence_store.py`).

## Plan 340 T3 — evidence handoff touchpoints

- `architecture-context.md` and `spec/types-and-protocols.md` separate the
  immutable capture result, later preservation assessment and live backup
  health; none is a hydrologist publication decision or a completed replay.
- `standards/security.md`, `standards/logging.md` and `standards/cicd.md` define
  the host-only protected target, safe status/health reporting and activation
  check. `handover/it-operations.md` names the deployment inputs and recovery
  steps; `handover/hydrology-operations.md` explains what evidence a reviewer
  can inspect and which review/API steps remain future work.

### Protected provisional storage and generic table browsing

When adding protected conversion/reference relations, review both
`docker/bootstrap-roles.sql`'s ordinary-table grant enumeration and
`api/routes/tables.py::SAPPHIRE_TABLES`. The four dormant provisional relations are
excluded from both: no transient bootstrap SELECT grants, no generic inventory COUNT,
and no by-name detail/rows access. Check failed-bootstrap real-session access with a
protected canary, plus ordinary API-role table-list success and protected-name 404s.
Do not repair a permission error by granting protected reads. SQL insertion checks
snapshot/identity/QC/domain consistency; only the typed store re-converts Q. Later
writer grants/activation must review that numerical authority boundary explicitly.

- Protected writers require READ COMMITTED. Test committed and lock-wait changes to
  both activation state and newest curve; a table/advisory lock alone does not refresh
  a REPEATABLE READ/SERIALIZABLE snapshot. Attestation and permission guards share the
  write-isolation restriction; immutable historical reads do not.
- Conversion refuses readings before the newest curve's original `valid_from`, with
  no older-curve fallback. Within-validity readings remain provisional/test-purpose
  when converted using a curve expired at actual capture; never silently upgrade them.

- The D5 observation-read inventory includes the protected append store's unfiltered
  locked evidence reload. This is not a forecast-input consumer: strict reconversion
  refuses QC_UNCHECKED and all other nonpassing statuses, missing QC generation,
  empty rule flags or any nonpassing flag. SQL independently rejects the same states.
  Keep this exact inventory entry and the persisted-versus-caller QC matrix together;
  do not exclude store modules from the scanner or widen accepted forecasting statuses.


### Ordinary consumer forecast boundary

Inspect the modern `api_forecasts`, `api_stations`, `api_rejected_forecasts` routes,
`api/forecast_read.py`, `services/forecast_read.py`, and Forecast Lab sources/builder
and HTTP/CLI callers together. Reject unknown/TEST store purpose before any forecast
count/page/detail or selected-ID/lock read; preserve existing known-station permission,
tenant, date and existence ordering. By-ID purpose refusal is uniform safe 503 before
a fetch can resolve station scope. Healthy missing/out-of-scope/wrong-class detail is
404. Check every returned page class before rendering any item/metadata; never filter
an unsafe page while retaining its total. Preserve STANDARD superseded history.

Keep `ForecastLabStores` passive: the third production constructor in `skill_read`
uses assignment-only reads. Shared snapshot and direct forecast-source guards protect
HTTP/CLI without changing eligibility, publication-gated 403 or partial-source rules.
Exercise empty snapshots, scalar markers, whole-result refusal and unchanged CLI files.
Include real TEST-purpose Pg rejection stores at offsets beyond the last page (station
lookup may run, rejected queries must not), per-model latest snapshot failures, and
STANDARD-before/after-unsafe cycle candidates before model/QC selection.
Rejected store purpose is a read-only Protocol/Pg/Fake property; write/capture behavior
is unchanged. Run the three route tests, Forecast Lab route/source/snapshot/CLI tests,
store purpose/data-use tests, publication/history/auth regressions and schema drift.
Human review/publication/latest/history use the explicit guards and batch checks
in the publication consumer boundary below; shared serialization is only a backstop.
Other T1d/T1c/T3 holds remain.

### Publication and rejection data-use boundary

Review `types/rejected_forecast.py`, both Pg/FakeRejectedForecastStore implementations,
the store protocol, publication store/API and migration `0070` together. Rejection payloads
remain non-throwing; capture validates every purpose/lineage before encoding the batch.
Keep mixed parameter verdicts, nonfinite values and abandonment atomicity. TEST requires a
QC-failed assignment, not merely scientific invalidity. Default reads/counts are STANDARD.

Publication checks remain inside the existing locked transaction. SQL guards cover all
current/replaced forecast IDs, selection INSERT/UPDATE, immutable decision/event writes
and TEST reviewed/published lifecycle changes. Preserve selected superseded STANDARD reads,
authorization, replay, withdrawal and concurrency tests. Run the new publication/rejection
data-use store, real-role and migration tests plus existing API/store/concurrency gates.
Downgrade must refuse either retained TEST class, not just rejection columns.
Review list tests must inject TEST and unknown-purpose dependencies before any count
or row read; include pagination past the last page, no-grant/foreign-tenant refusal,
and unchanged STANDARD counts/pages. Keep `ForecastStore.data_use` read-only with
Pg/Fake parity. Reader tests cover coherent TEST primary references and superseded
STANDARD history; replaced/event-reference safety relies on database invariants.
Preflight tests use legacy SQL at `0069` for statuses and every current/replaced
reference, checking unchanged revision/history. Shape tests distinguish CHECK, shape
trigger and dormant refusal, without implying stronger lineage authority.

No activation capability is added. Revision `0071` protects both raw lineage columns
through explicit safe-column runtime SELECT grants and STANDARD projections; legacy,
dashboard and generic browser queries exclude TEST. This is partial T1d: remaining
reader/evaluation/state holds still apply beyond
the [bounded input canaries](standards/security.md#ordinary-input-isolation-canaries);
the named operator tools follow the [tooling contract](standards/security.md#operator-forecast-tooling-isolation).
SQL source/tenant linkage and actual-consumption completeness for rejection lineage remain
held. The two unconditional TEST write refusals are necessary until those closures and
verified deployment/rollback coverage exist. Backup still covers the full database.

### Forecast data-use storage boundary

When changing forecast identity, consult `types/forecast_lineage.py`,
`services/forecast_retry.py`, `store/forecast_store.py`, `forecast_input_stations`,
migration `0069`, the ForecastStore protocol and FakeForecastStore together.
Every store method is purpose-bound, including evidence, by-ID, explicit-status,
superseded history, summaries/counts and cycle markers. Never rely on `_is_current`
alone. STANDARD behavior is unchanged; classification is not validity certification.

Verify `test_forecast_data_use_retry.py`, `test_forecast_data_use.py`,
`test_migration_forecast_data_use.py`, existing retry/supersession/evidence tests and
the migration-head gate. Deployed guard tests use the unmodified SQL refusal and
actual runtime logins. Structural tests transactionally remove only that refusal
in disposable PostGIS; all integrity/immutability triggers remain active.
No test-mode activation, runtime grants, direct-reader sweep, public lineage exposure,
FI/state or alert changes are provided here. Publication/rejection guards are covered
by the preceding publication and rejection boundary. Full downstream consumption
lineage and reviewed inventory-backed activation remain prerequisites.

For the protected lineage join, include `docker/bootstrap-roles.sql`'s early stale
ACL revokes/catalog exclusion and `api/routes/tables.py`'s inventory exclusion.
Run protected-role failed-preflight/stale-column tests and generic inventory/detail/rows
404 tests with real API/worker logins; preserve operator safe-state ordering and backup
coverage. Distinguish strict Python canonical parsing from bounded SQL shape/available
identity checks and T3 consumption completeness. Contributor station protection is
retained through the contributor's own join, not a copied transitive closure.

Migration roundtrip fixtures must seed/read historical forecast schemas through
explicit legacy SQL or reflection, not the current PgForecastStore/current forecast
metadata. The publication migration regression compares the complete legacy header,
member values and incomplete-evidence row through `0062 → 0063 → 0062`; newer store
columns must not be required to test an older additive migration. Do not add production
fallbacks for historical schemas to satisfy migration fixtures.

### Bounded publication consumer isolation

For `api/routes/forecast_publication.py`, preserve the
[publication consumer contract](spec/types-and-protocols.md#bounded-publication-consumer-isolation).
Run wrong-purpose/no-query canaries, early/late unsafe summary/detail batches,
mixed missing/unsafe details, review omission/total, withdrawn no-fetch and
selected-superseded STANDARD history tests. Include real Pg purpose refusal,
auth ordering, publication replay/concurrency and modern API/Lab regressions.
Do not add a forecast dependency to the publication change feed.

The publication slice alone does not close ordinary-input/evaluation canaries;
see the [bounded input evidence](standards/security.md#ordinary-input-isolation-canaries). Mixed
backup/restore proof now has [bounded local canaries](standards/security.md#mixed-backup-restore-canaries);
T3 state/health/alert/actual-consumption work and activation remain held.
The named tooling projections follow the tooling contract below.
Full backups must continue to preserve both forecast classes and protected lineage.

## Release identity changes touch

Changes to root package versioning, `tools/release_identity.py`, Docker release build args, or release receipts touch packaging, CI/CD, security, Docker Compose, and operator runbooks.
Verify dynamic SCM version generation, CI no-tag overrides, Docker labels, compose build args for both default and Aquacast images, and credential-free receipt behavior together.
Do not reintroduce automatic tag publication in GitHub Actions.
Fresh-ref batching must retain two complete matching remote maps, exact local OID/peel
checks, state-chain rules and the shared 600-second snapshot deadline. Exercise actual
transport-group cancellation, partial/stale fetch refusal and descriptor-level timing
privacy. Ancestry validation remains outside the snapshot budget.


### Bounded private build-report receipt

`tools/receive_build_report.py` changes require matching
`tests/unit/tools/test_receive_build_report.py`,
[security prerequisites](standards/security.md#bounded-build-report-upload-not-installed)
and [CI receipt protocol](standards/cicd.md#private-build-report-receipt-local-helper-only).
Keep fixed-command/config ownership, no-follow paths, private directory flock,
length/EOF/deadline bounds, no-clobber publication and quiet fixed statuses together.
Check real file/pipe/socket behavior plus deterministic error/cancellation cases;
focused offline tests do not establish full-suite or Linux/SSH qualification.
Local `REPORT_RECEIVED` is not independent accepted custody: administrator-owned
new-inode handoff remains separate. No release ledger, workflow/credential setup,
application-image packaging, deployment, backup or source-data change belongs here.

### Forecast operator tooling

Follow the [operator tooling contract](standards/security.md#operator-forecast-tooling-isolation) for the loose domain script, legacy
wrapper and standing snapshot class/audit counters. Verify actual runtime-role
projection, historical/superseded rows, window boundaries, CLI compatibility and
operator JSON/render labels. Keep both scripts excluded from the runtime image.
No grant, backup, state or activation change is implied.


### Ordinary training and observation-alert isolation

Follow the [bounded ordinary-input canary contract](standards/security.md#ordinary-input-isolation-canaries).
The actual factory/store, station/group target assembly and observation-alert paths
have mixed-storage controls. Preserve legitimate manual/rating history and the
protected provisional boundary. The [bounded hindcast canaries](standards/security.md#hindcast-input-isolation-canaries)
separately exercise station/group ordinary-input consumption. The later bounded
skill checks are routed below; components/onboarding/calibration and T1c/T3 remain held. Separate [mixed restore canaries](standards/security.md#mixed-backup-restore-canaries)
cover local preservation/publication-health proof, not off-box recovery.

### Local human sign-in (Keycloak overlay)

Touches `docker-compose.keycloak.yml`, the `KEYCLOAK_*` Caddy env in `docker-compose.yml`,
the `{$KEYCLOAK_HOST...}` block in `Caddyfile` (and the Tailscale-only copy in `Caddyfile.nepal`), `config/keycloak/sapphire-realm.json`, `scripts/idp_ca_bundle.sh`, the Keycloak
section of `docker/bootstrap-roles.sql`/`.sh` plus the unconditional
`REVOKE CONNECT ON DATABASE sapphire FROM PUBLIC`, and the Keycloak dump in
`flows/backup.py`, `scripts/idp_admin.py`, `scripts/idp_realm_lint.py` and `docs/runbooks/sign-in-operations.md` (restore order). Must not change: the base stack needs no Keycloak secret and `init`
skips the role/database when the password file is unset; the Caddy block allowlists realm
paths and answers 404 to everything else (admin console, master realm, account console,
registration, health, metrics never routed); `caddy_data` is mounted only into `caddy`
(the API gets ONE bundle file); issuer, `KC_HOSTNAME`, JWKS URL and the Caddy alias come
from one host name; a new database role that must reach `sapphire` gets an explicit
`GRANT CONNECT`. Verify: `tests/unit/deploy/test_compose_keycloak_overlay.py`,
`tests/unit/deploy/test_idp_realm_lint.py`, `tests/integration/test_idp_proxy_allowlist.py`,
`tests/integration/db/test_sapphire_connect_matrix.py`,
`tests/integration/db/test_keycloak_provisioning_optional.py`, the whole
`tests/integration/db` directory (the PUBLIC revoke touches every role) and
`tests/unit/flows/test_backup.py`. Station-board HTTPS host (2026-12-15): the `{$DQ_BOARD_HOST...}` and `{$DQ_API_HOST...}` blocks in `Caddyfile`, the
`DQ_BOARD_*`/`DQ_API_*` Caddy env in `docker-compose.yml`, `docker-compose.dq-board.yml`, `.env.example`. Must not change:
board host serves only private-IP `GET /` and `/board`; the API host only private-IP `/api/v1/*`; board origin, realm
placeholder `${SAPPHIRE_HUMAN_DASHBOARD_ORIGIN}` and API CORS origin derive from one host (no realm wildcard). Verify:
`tests/integration/test_dq_board_proxy_allowlist.py`, `tests/unit/deploy/test_compose_dq_board_overlay.py`,
`scripts/idp_realm_lint.py`. Docs: `standards/security.md` § Local human sign-in,
`standards/cicd.md` § Local human sign-in (Keycloak), `conventions.md` service users.

### Mixed backup and publication-health isolation

Follow the [mixed restore canary contract](standards/security.md#mixed-backup-restore-canaries).
Full dumps retain both classes and protected lineage; ordinary readers exclude TEST.
Rebootstrap roles after no-ACL restore before asserting runtime denial. Publication
health uses its dedicated narrow principal and guarded references, never a broad
forecast join or backup credentials. Local synthetic proof is not deployment recovery.


Hindcast input-isolation regression gate:
`tests/integration/services/test_hindcast_data_use_isolation.py` plus its scoped fixture.
Keep real factory ordinary observation reads and same-connection worker savepoint writes;
do not replace observation readers or infer input sensitivity from reference model outputs.
See the [canonical scope](standards/security.md#hindcast-input-isolation-canaries).

Group hindcast partition regression: run `tests/unit/services/test_hindcast_group_partitions.py`
with the hindcast, statics, ensemble, legacy type and FI adapter input/predict/NaN/output
suites. Preserve both split frames, metadata/evidence identity, optional statics and
healthy-member assembly behavior. Static stacking casts exact Null columns only
when peers agree on one concrete dtype; all-null columns stay Null and strict
concrete/schema conflicts still refuse. Preserve missing values and station order;
this does not change downstream model missing-static policy. The synthetic left-label matrix is convention-bound;
do not change scientific labels or historical scores as part of stacking maintenance.

### Skill diagram JSON boundary coupling

Changes to reliability/ROC producer or merge output keys/container shapes must
review store/skill_diagram_codec.py and run actual producer AND merge outputs
through its tests and real worker JSONB tests. Exact whole-shape recognition
protects legacy null semantics; it is not input QC. WMO does not prescribe null.
Fingerprinting remains on computed pre-store values, never JSON-null wire data.

Bypasses: models.model_detail reflects rows -> models/detail.html tojson ->
Plotly traces/layout or x/y. Canonical diagrams now persist but their headings
can have empty 300px plot regions; rendering support is not added. Generic admin
table detail/rows use 120-character JSON previews, not full-payload proof; admin
can preview unpublished orphans. Full JSON proof uses raw DB/model script.

Plan 235 D3 publish-last remains unchanged and ON orphan rows are intentional.
OFF defaults to no publication gate and first-write-wins, which can mix earlier
scores/new diagrams after changed-input reruns. Same-ID ON replay is not a fresh
flow invocation; no automatic self-healing or durable atomicity claim.

### Clean skill task acceptance gate

The earlier PR380 checkpoint used
`tests/integration/services/test_skill_data_use_isolation.py::TestCleanSkillBaseline`
for six clean task cases. Preserve its complete independent oracles and strict
NaN/null, metadata and same-source readback checks. It preceded the paired and
sensitivity evidence below; it was not itself a mixed-input isolation proof.

### Stored-hindcast skill isolation regression

Run the isolation module (the original three classes contain 24 cases; the
additional replay class is described below):

```sh
uv run --no-sync pytest tests/integration/services/test_skill_data_use_isolation.py -o addopts= -vv
```

Its classes are `TestCleanSkillBaseline` (6), `TestProtectedSkillIsolation` (6)
and `TestProtectedSkillSensitivity` (12). Follow the
[canonical measured scope and holds](standards/security.md#stored-hindcast-skill-isolation-canaries)
and [oracle/metadata contract](spec/types-and-protocols.md#paired-stored-hindcast-skill-isolation-contract).
Preserve all-field ordinary manifests, frozen protected lineage, every-bucket
chronology in both halves, real worker factory stores and rollback savepoints.
Keep measured-level parameter exclusion distinct from protected-relation ACLs.

Reuse `skill_persistence_engine` unchanged. Keep the ordered scoped API → skill
API → module → Caravan regression and passive database-URL equality checks;
do not copy the older hindcast fixture's yield-spanning URL override. Clean up
only owned disposable resources. No codec, scientific algorithm, publication
policy or operational-setting change belongs to this test-only boundary.

### Sequential skill replay regression

The six replay cases passed all thirty task calls:

```sh
uv run --no-sync pytest tests/integration/services/test_skill_data_use_isolation.py::TestSkillReplayPublication -o addopts= -vv
```

Preserve the [replay contract](spec/types-and-protocols.md#sequential-skill-replay-acceptance-contract).
Do not consume caller RETURNING results in the observer, infer insertions from
submitted rows, or confuse source-level reconciliation applicability with measured
calls. The replay checkpoint preserved the original 24 cases and expanded the
module to 30; the protected-only slice below adds six more.

### Protected-only skill-input regression

The focused P3a gate passed six pairs/twelve calls:

```sh
uv run --no-sync pytest tests/integration/services/test_skill_data_use_isolation.py::TestProtectedOnlySkillInput -o addopts= -vv
```

Preserve all prior 30 cases and 84 task calls. The new six-case class adds twelve
calls, making the module 36 cases/96 calls. Keep the unchanged positive helpers,
independent scalar/full-diagram oracles and strict same-source comparator.
Follow the [contract](spec/types-and-protocols.md#protected-only-skill-input-acceptance-contract)
and [security scope](standards/security.md#protected-only-skill-input-acceptance-status).

Do not weaken `protected_scenario` to accept missing Q: the negative uses its own
context. Owner login/role, exact ordinary IDs, disjoint measured IDs and all three
composite-FK zero-reference checks precede DELETE and worker handoff. Protected
proof is owner-only; worker inventories/ACL denial are separate. The fixture
caller, never the observer, consumes the DELETE RETURNING IDs. Preserve positive
INSERT nonvacuity, negative zero writes/results/readers, finally-based listener
removal, savepoint rollback and exact-owned-resource cleanup.

The ordered API/skill/module/Caravan group and related regressions overlap this
module; their counts are not additive. Distinguish expected structlog empty-input
events from pytest warnings. No other P3 case, runtime/science/FI behavior,
production setting, history remediation or activation is covered by this route.

### First-bucket skill regression

The focused `TestFirstCompletedSkillBucket` gate passed six cases/fourteen calls:

```sh
uv run --no-sync pytest tests/integration/services/test_skill_data_use_isolation.py::TestFirstCompletedSkillBucket -o addopts= -vv
```

Preserve all previous36 cases/96 calls. The expanded module has42 cases/110 calls;
ordered API/skill/module/Caravan and related groups overlap, not additive coverage.
Keep unchanged full-C positive helpers, all64Q/48protected inputs, microsecond
BEFORE precision, SINGLE-only AT oracle, strict NaN/null/readback comparisons,
real worker stores, passive observer nonvacuity and finally-based removal.
Follow the [measured contract](spec/types-and-protocols.md#first-completed-skill-bucket-acceptance).

Keep evidence-only typedNaN tags/path manifests separate from asserted outputs;
never weaken fixture_json, replace domainNaN withNone, or infer wire semantics
from compiled parameters. Expected empty-input structlog events are distinct from
pytest warnings. Preserve the original2FAIL4PASS evidence and later6PASS gate as
separate runs. Ambient database checks target the common db_engine, not the
separate skill container. Clean only owned resources and verify exact-ID absence.
No POOLED AT/BMA usable-boundary/density/as-of/fullP3 or scientific-policy approval
follows; the trailing100-score case and other holds require separate review.

Earlier held-case lists are historical checkpoints. The later absent-requested-run
and trailing-bucket sections below supersede those two named holds only; they do
not close whole P3 or the other remaining work.

### BMA missing-half retention regression

Focused gate (four cases/eight calls):

```sh
uv run --no-sync pytest tests/integration/services/test_skill_data_use_isolation.py::TestMissingHalfSkillRetention -o addopts= -vv
```

Preserve the prior 42 cases/110 calls, strict comparators and independent oracles.
The expanded module has 46 cases/118 calls; regression groups overlap.
Check actual full prior capture/rehydration, live catalog names, both new-run
fetch paths, retained 32×13-field manifests, empty candidate versus nonempty public
prior, passive observers and exact owned cleanup. Do not weaken NaN/null identity.

See the [canonical contract](spec/types-and-protocols.md#bma-missing-half-retention-acceptance),
[security boundary](standards/security.md#bma-missing-half-retention-boundary) and
[checkpoint/holds](plans/519-nepal-current-forecast-data.md#bma-missing-half-retention-checkpoint).
This gate does not certify durable history, one-surviving-fold handling or
SINGLE/POOLED half-result persistence.

### Absent requested-run retention regression

Focused gate (four cases/eight calls):

```sh
uv run --no-sync pytest tests/integration/services/test_skill_data_use_isolation.py::TestAbsentRequestedRunSkillRetention -o addopts= -vv
```

Preserve the prior 46 cases/118 calls and independent oracles. Check seven fixed
before/after fetch inventories, both retrievable decoys, nonempty prior retention,
complete live-catalog raw keys, protected/ordinary manifests and passive cleanup.
Use narrow 98/104-score and 48/96-hindcast assertions, not weakened old helpers.

See the [canonical contract](spec/types-and-protocols.md#absent-requested-run-retention-acceptance),
[security boundary](standards/security.md#absent-requested-run-retention-boundary) and
[checkpoint/holds](plans/519-nepal-current-forecast-data.md#absent-requested-run-retention-checkpoint).
Regression groups overlap. Ordered ambient checks target common db_engine, not
only the isolated skill container. This route is not whole-consumer closure.

### Trailing-bucket SINGLE regression

Historical checkpoint: its surviving-half/mixed-OFF hold is resolved only by the
named surviving-half checkpoint below. Other listed holds remain open.

Focused gate (two cases/four calls):

```sh
uv run --no-sync pytest tests/integration/services/test_skill_data_use_isolation.py::TestTrailingBucketSkillIsolation -o addopts= -vv
```

Preserve old50 cases/126 calls, helpers and independent oracles. Check complete
100-row/24-payload oracle identity, fresh scenario separation, fixed inputs,
full raw/public metadata, catalog/ledger and passive cleanup. Do not substitute
same-scenario OFF/ON replay or a new exact-last-end claim.

See the [canonical contract](spec/types-and-protocols.md#trailing-bucket-single-acceptance),
[security boundary](standards/security.md#trailing-bucket-single-boundary) and
[checkpoint/holds](plans/519-nepal-current-forecast-data.md#trailing-bucket-single-checkpoint).
Regression counts overlap. Ordered ambient checks target common db_engine;
independent exact-ID cleanup remains required. No whole-consumer closure follows.

### Surviving-half persistence regression

Focused gate (eight cases/sixteen calls):

```sh
uv run --no-sync pytest tests/integration/services/test_skill_data_use_isolation.py::TestSurvivingHalfSkillPersistence -o addopts= -vv
```

Preserve old52 cases/130 calls and their helpers/comparators/numerics. Verify the
complete candidate and mixed-origin oracles, actual-prior all-column retention,
fixed half/new-run inventories, passive visibility and owned cleanup. Do not
replace the OFF mixed-state check with candidate equality or an empty result.

See the [canonical contract](spec/types-and-protocols.md#surviving-half-singlepooled-acceptance),
[security boundary](standards/security.md#surviving-half-persistence-boundary) and
[checkpoint/holds](plans/519-nepal-current-forecast-data.md#surviving-half-persistence-checkpoint).
Regression counts overlap. Ordered ambient checks target common db_engine;
catalog names are not full schema proof. No whole-consumer closure follows.


### Direct component-bootstrap regression

Route: `tests/integration/services/test_forecast_data_use_isolation.py::TestComponentBootstrapIsolation`
(three non-slow cases/four calls), with `component_isolation_fixture.py` and the
unchanged owned `skill_persistence_engine`. The class-only gate avoids mixing the
legacy module role fixture with the session-owned engine. Existing six module cases
and nine formula-store cases remain regression obligations in final full-suite CI.

Check owner-before-worker setup, READ COMMITTED, relation-specific SELECT denial,
full protected/input inventories, generated-ID bijection, submitted/raw/public
flag-layer distinction, zero attempted writes on refusal and per-call cleanup.
Record session resource cleanup separately. See the
[canonical contract](spec/types-and-protocols.md#direct-component-bootstrap-ordinary-input-acceptance).
Separately released build/provenance, class collection, bounded 3-test/4-call
runtime and partition collection passed. See the canonical contract for the
3 disclosed warnings, source-ratchet limit and failed local unit gate (116 passed,
8 Prefect initialization failures). The eight unchanged flow cases and full suite
must pass in final CI; counts are nonadditive and model discovery is not coverage.
Recurring ingest, full onboarding, durable history and all broader readiness holds
remain. Commit, push and deployment still need their own authority.

### Bounded Nepal qualification regression

Route: `tests/integration/services/test_nepal_readiness_input_isolation.py` →
`TestNepalReadinessInputIsolation`, with
`tests/integration/services/nepal_readiness_isolation_fixture.py`.
The [canonical contract](spec/types-and-protocols.md#bounded-nepal-qualification-input-isolation)
defines three non-slow cases/four public qualification calls. Preserve the real
assembler pass-through, independent literals, owned `skill_persistence_engine`
lifecycle and per-call rollback. Retain the separate engine-acquisition observer
receipts and join them with an explicitly released native setup trace before any
fresh setup-envelope restoration claim; cached acquisition is not migration.
The focused candidate passed three tests: four calls, 23 assembler returns and
24 UPDATE attempts;
the canonical checkpoint records its exact runtime source and cleanup attribution.
Final review, committed-build/slow and normal CI gates remain separate.
Do not substitute the ambient integration DB fixture, add role grants or infer
runtime/production acceptance from implementation.

## A1 private verification changes touch

- `.github/workflows/private-verification.yml`: existing same-repo PR bootstrap and
  main push route; one environment-gated verifier, pinned public setup, no cache or
  private artifact publication. Keep legacy `ci.yml` behavior untouched until A2.
- `tools/private_verification.py`: exact source/attempt admission, private process
  and workflow-file capture, full gate-set assertion, bounded private report and
  strict fixed-command SSH acknowledgement. `receive_build_report.py` is unchanged.
- `tools/qualify_deployment_smoke.py`: twice-clean CLI execution, isolated sentinel
  identity/state/content checks, bounded recovery and curated public summary only.
  Mirror the named default-image gate in CI attestation and private verification;
  no image export or provider credentials enter this runtime proof.
- `tools/private_verification_gates.sh`: all eight CI jobs mapped to retained logical
  gates, existing shard selectors/coverage merge, wheel guard, image identity probes
  and scan/SBOM policy. No missing-token degradation or skipped-green aggregate.
- `tests/unit/tools/test_private_verification.py`: missing/stale binding, missing or
  failed gates, failure canaries, report limits, transport acknowledgement and
  workflow/mapping contract. Use synthetic inputs; no real private fetches.
- `docs/standards/{security,cicd,logging}.md`: trust, private output, retained mapping
  and unproven operational holds. No receiver-custody or live-provider claim from
  these local tests; full final suite and actual image/channel verification remain.


## Manual canonical staging delivery

- Route: `.github/workflows/private-verification.yml`, `tools/staging_release.py`,
  `tools/staging_release_transfer.py`, existing release/image/report tools and
  `src/sapphire_flow/ops/image_archive.py` (shared unchanged legacy archive checks).
- Preserve: owner-only publisher; strict canonical origin/history/state; same-ID
  single production/export; complete gate and private failure evidence; old receipt
  compatibility; package-key placement/consumers; protected originals and runtime holds.
- Verify: approved tag/state/source/workflow/attempt drift, explicit variants and
  tag-to-ID checks, failed scans without receipt, bounded wire/EOF/digest/archive
  rejection, no-clobber/idempotent seals, separate load approval, fixed late SSH and
  allowlisted owner receipt. Use synthetic fixtures; no live keys/builds in tests.
- Docs: [route/configuration](deployment/actions-staging-release.md), security/CI/
  logging standards and `planning/nepal21/m1-direct-transfer-runtime.md` exception.
- Local tests do not establish provider controls, private post-job behaviour,
  cold capacity, target identity or independently accepted custody. Final patch
  review/full tests and separate live approvals remain mandatory.

Manual staging exporter preparation also touches
`tools/qualify_image_exporter.py` and its unit tests: strict public dispatch/source
validation, stock hosted daemon configuration and a bounded two-image smoke.
Keep strict release-event/profile parsing, v1 binding compatibility, raw-ID
capture/save and archive equality rejection. `require_untagged_pair` is shared without predicate
changes; the save helper's optional smoke timeout preserves production defaults.
The workflow's eight-key preparation gate and private-step route predicates must
be tested together. Legacy CI, dependencies, receiver/load boundaries and private
image gates remain unchanged. Hosted smoke-only success is not delivery evidence.

The raw save helper also accepts an optional smoke observer (default `None`).
Only the opt-in path samples during bounded readiness waits and sustained output;
observer failure uses the existing owned-save-process cleanup and stderr capture.
The original production wait/deadline/byte-cap path is unchanged.

FULL source-CI reuse also touches `tools/ci_attest.py`, `tools/ci_provenance.py`,
`.github/workflows/ci.yml`, the private gate shell and their tool tests. Review the
whole-workflow hash and all 12 legs with the current enforcing predicates together.
The Aquacast leg includes the default rehearsal build, host environment/dependency
setup, infrastructure preload, mandatory real qualification and safe summary upload;
update variant-separation tests and producer inventory when these gates change. Preserve
exact merged-main push identity, same/latest attempt, inclusive precise 30-day
age, bounded credential-separated transport, final API check before atomic proof
freeze, and no subsequent CI refresh. Retain the admitted proof digest through
fresh image gates; recheck before sealing without rebinding changed bytes. The
terminal producer is push/main-only; PR test gates stay unchanged. Consumer job
names come from the single producer inventory. New events require both route and profile;
`full` retains v1/no API work. V2 custody adds only frozen `ci-proof.json`, binds
its hash and CI identity through owner receipts and local receiver/load checks,
and distinguishes source gates reused from fresh local image gates. Diagnostics
stay report-only. Test hostile TLS/DNS/HTTP/ZIP inputs, every mandatory predicate,
proof mutation, old-v1 compatibility, idempotence and separately approved load.
No source patch authorizes receiver rollout, publication, deployment or measured
acceleration claims.

### Evaluation API addendum

Route: `api/routes/api_evaluation_forecasts.py`; selection:
`services/evaluation_forecasts.py`; boundary: `api/evaluation_schemas.py`.
`api/deps.py` provides the request-transaction daily reader, injected clock and
validated configuration-backed fallback declarations (empty when undeclared).
Changes must preserve scope-before-read, STANDARD-only purpose checks, whole-summary
authority, both-source publication redaction, no other-member roster and no bypass
URLs. Keep exact-route GET-only credentialed CORS and no-store errors/preflights in
`api/cors.py` and `api/publication_cache.py`. Update auth matrix, map contract
version/schema and `test_api_evaluation_forecasts.py`; run rejected/publication
regressions too. Never couple read activation to scheduling.

### Evaluation per-model latest diagnostics

`EvaluationForecasts.models` is independent of preferred/fallback selection.
Route serialization must apply publication withholding to its accepted/rejected
records too. Daily attempt-status diagnostics cover two days. Latest CMAL result
metadata also uses bounded accepted/rejected history queries with exact issue-day
summary checks; stored-only unverified rows never become scheduled authority or
current selection. Active model assignments union all station groups within the
authorized tenant. Ordinary
`fetch_latest_forecast_at` uses a purpose-bound ID-only LIMIT 1 projection before
protected exact hydration; preserve existing latest-reader semantics and test
future-row shadowing, stale diagnostics and no selection promotion.

### Owner-assumed-zero reference changes

Canonical provenance serialization must preserve historical bytes and fingerprints.
`canonical_content` rejects dataclasses by default; measurement/curve snapshots and
rating derivation explicitly encode declared dataclass fields without deep copying
immutable values. Preserve their distinct QC exclusions, nonfinite-source encoding,
all evidence checks and the frozen rating-derivation/historical reference fixtures.

Route changes through `types/rating_reference.py`, the strict reference parser,
`RatingReferenceStore`, reference-only owner writer, provisional converter/store,
metadata and migration 0073 together. Preserve legacy verified bytes and no-default
explicit SQL basis. Test direct SQL as well as typed writes, unit/mapping authority,
expired-only conversion, wrong scope, concurrent append, downgrade refusal and
ordinary-role denials. Do not add feed/permission writers or operational lookback
assembly here; no scientific activation or ordinary observation path changes.


### Touchpoint map: DHM bounded observation ingestion

- `config/dhm.py`: required explicit batch bounds, strict boundary/direct validation;
  `config/river_stations.py` parses only the selected provider.
- `adapters/dhm.py`: all-local preflight, one shared budget, raw streamed bytes,
  cooperative deadline, station-atomic results and whole-batch stop.
- `types/enums.py` and `types/observation.py`: resource/unattempted causes are not
  provider faults; failed outcomes never carry observations.
- `flows/ingest_observations.py`: one batch call; storage/QC only after return.
  Preserve total availability counts; categorize cause details independently.
- Test config loading, adapter raw streams/closure/deadline/header ordering,
  preflight parity, cross-station aborts, health categories and flow integration.
- Live operation separately requires exact feed identity, explicit budgets,
  zero retries, production read-ahead evidence and tested hard process containment.
  See `docs/requirements/dhm-api-examples/README.md`. No cursor truncation or Q
  conversion belongs in this safety path.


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

QC reads use `QcContextWindow` (station, parameter, optional source, and half-open
time window) and a shared immutable dependency digest. Migration 0078 materializes
the bounded cohort and its excluded/absent/partial-release boundary markers once.
Migration 0107 derives each row's segment with a running window sum over one combined
timeline instead of joining two materialized CTEs: the join was planned from pre-load row
estimates and became a quadratic nested loop on a fresh bulk load. Segment values are
unchanged; `tests/integration/store/test_observation_qc_window_scaling.py` compares the 0078
definition with the current one and bounds the 20,000-row read. Likewise
`services/qc.py::_require_shared_context` must stay linear in the cohort (hoisted cohort count;
`tests/unit/services/test_station_observation_qc.py::TestBulkLoad`). QC rules are matched on the
exact inferred time step (`QcRuleSet.rules_for`); a step no `[[qc_rules.rules]]` declares (for
example 300 s) leaves rows `qc_unchecked` by design (Plan 272/323) -- declare rules, do not widen
the match.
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
All neighbours in a bounded group must share its snapshot and supplied cohort size.
QC_CONTEXT status filters are rejected; select targets only after full-context QC.
Prior target QC has its own CAS hash, separate from scientific/context evidence.
Skipped/rewritten final QC updates abort the whole batch (PQC01), never partial success.
Hand-built ordinary DHM/manual inputs retain their prior contract. QC cannot release holds; historical
hidden RAW/UNCHECKED rows await D2. Snapshot tokens, context requirements and segments
remain transient and are excluded from rating-reference measurement digests.

Scope approval remains a paused-cutover operation. The observation guard rejects
BAFU measured-discharge candidates under non-READ-COMMITTED isolation before scope
lookup. This is defense in depth, not support for concurrent activation. DHM and
other parameters retain their existing guard paths.


#### Reader/QC review corrections (build only)

Canonical eligibility for new unit-evidenced rows requires a covering approved
write scope matching the admitted registry hash. Conflicting covering scopes still
exclude the row. This uses existing immutable approval records, not a second unit
registry. Unheld legacy rows without evidence and independent manual imports retain
their eligibility.

Source-filtered QC segmentation uses only that source's persisted and absent
boundaries. Unfiltered station/parameter groups retain mixed-source segmentation.
Dashboard observation count, date range and parameter totals use the same trusted
predicate. Conditional writes bind empty flags as SQL NULL. The conditional-write
function is public-schema-qualified, denies NULL tokens and missing state, and is
executable by the worker role, not PUBLIC or the API role.

Bounded-context follow-up is implemented in unreleased 0077/0078, not approved
for activation. Verify the actual reader and internal EXPLAIN plans, real-role
mutable-neighbour/absent-boundary races, stale batch counts, rollback/savepoints,
and unrelated-source/window stability. Include the normal unit writer, API privacy,
DHM delivery operator, rating snapshots, onboarding and recheck gates. Independent
review and the full final-code suite remain release gates. Scope activation remains
a paused-cutover operation. See the database-schema serialization contract.

### Explicit operational ERA5 group admission

- Runtime scope: `types/nepal_onboarding.py::OperationalWeatherScope` and
  `WeatherStationPolygon`; no dataset-specific IDs or station count in source.
- Admission: `services/nepal_onboarding.py::operational_weather_stations`.
  Keep `chwrr_stations` and six-site onboarding semantics unchanged.
- Flow: `flows/ingest_recap_era5_reanalysis.py`, optional keyword-only `scope`.
  Exact group/tenant/status/source/polygon preflight precedes any provider call.
- Must not change: station/model/group state, source-package provenance, native
  ERA5 source/version handling or default six-site admission. Runtime rebinding
  of the overlapping six is an explicit migration, not unchanged behavior.
- Verify: `tests/unit/flows/test_ingest_recap_era5_reanalysis.py` (native adapter
  and store-backed resolver alias test plus admission rejection),
  `tests/unit/types/test_nepal_onboarding.py`, existing readiness/store tests.
- Operations: `docs/operations/recap-gateway-runbook.md`, operational group ERA5.

### Native ERA5 history routing

Weather/onboarding: `config/nepal_weather.py` → `types/nepal_onboarding.py` →
`services/nepal_onboarding.py::admit_weather_bindings` → native polygon/weather stores.
It writes the three bindings (reanalysis `era5_land`, forecast `ifs_ecmwf`, operational
`recap_ecmwf_operational`; names in `types/nepal_onboarding.py`, drift-guarded against the
adapter and `OperationalWeatherConfig` in `tests/unit/types/test_nepal_onboarding_sources.py`).
`operational_weather_stations` stays reanalysis-only (the live ERA5 flow calls it). The CLI
`weather-bindings` is a dry run unless `--apply` (`--dry-run` kept as a no-op alias);
`--tenant` is a free tenant code here (`operational_weather_stations` and
`admit_weather_bindings` take `tenant_code`; the live ERA5 flow passes `chwrr`); chwrr keeps
the strict CHWRR-only identity rule, other tenants use the normal resolver. `--confirm-t8` is
chwrr-only. `basins`/`history`/`qualify` stay chwrr-only.
Coordinate membership edits through the existing tenant lock in all three
`PgStationGroupStore` membership mutators. Preserve package provenance and unrelated data.
Prefect/deployment: `cli/onboard_nepal.py` submits the registered three-string
`flows/ingest_recap_era5_reanalysis.py::ingest_operational_era5_history_flow`;
`cli/register_deployments.py` owns registration, and the Nepal compose skip list
holds activation. Verify config overlays, actual worker grants, roster races,
batch rollback, SDK cleanup, real parameter schema and legacy CLI behavior.


### Swiss overview read boundary

Changes touch `api/routes/api_swiss_overview.py`, `api/swiss_overview_schemas.py`,
`services/swiss_overview.py`, shared `services/evaluation_forecasts.py`, exact-ID
forecast store readers, and bounded observation reads. The packaged roster and
`config/swiss_overview.py` own admission, never frontend assets. Keep
`map_contract.py`, maintained OpenAPI, auth matrix, publication cache/error paths,
and GET-only CORS in sync. Verify station-panel CURRENT parity and fallback/history
regressions, Nepal latest discharge/water-level semantics, native lineage isolation,
four observation queries, constant group/day reads, and one BAFU directory listing.
See `spec/api-v1-review.md` for the version 2.6 wire contract and disabled default.

Retained result (#581, contract 3.11): `read_day` fills `DailyDaySnapshot.earlier`
(older same-day attempts with outcomes, newest first; `read_days_bounded` leaves it
empty). `select_current_daily_retained` and, since contract 3.12 (T2), the network
overview use it; the network overview reads it with
`PgDailyForecastStore.read_earlier_attempts` only for the keys whose authoritative
member failed (a healthy day adds no query). Evaluation selection keeps its
behaviour until a follow-up (T3). Scope and
not-in-the-future validation of `earlier` lives in `daily_day_available`.

Swiss overview review corrections: current candidate maps are keyed by the frozen
`DailyClaim` and `DailyOutputReference`, preserving group/attempt/contract authority.
Exact STANDARD batch record construction raises `StoredForecastDecodeError`
(`ValueError`) for malformed persisted values; protected and database errors remain
fatal. Overview alone validates bounded same-stem raw BAFU unit/axis, issue and
trace evidence. Omitted Plotly trace `yaxis` uses primary `"y"`; explicit axis
values and discharge-unit evidence remain checked. Keep synthetic raw fixtures
faithful to the checked-in BAFU payload, which omits axes on all five traces.
Snapshot parsing and latest-observation defaults are unchanged.

## CI performance and hosted-runner capacity touchpoint

Changes to integration selection must preserve public `heavy`/`mid`/`rest` jobs, private
`integration-heavy` and `integration-<leg>` (from `CATCH_ALL_SHARD_IDS`) gates (and the staging-release
`GATE_NAMES` inventory), and exactly-once coverage. Keep the
production node
`tests/integration/store/test_swiss_overview_performance.py::TestSwissOverviewPerformance::test_134_station_bounded_reads`
in the required performance-first fresh process. Keep the sustained node
`tests/integration/store/test_swiss_overview.py::TestSwissOverviewIsolated::test_134_station_bounded_reads`
in the following heavy process. Do not merge them. Production p95 must stay below
1.25 seconds; raw payload remains <=393216 bytes and stable queries <=12/request.
Update the benchmark producer, diagnostic validator and boundary tests together.

The Aquacast capacity step is exclusive to its disposable GitHub-hosted job. Never
broaden its two SDK roots, move it to a self-hosted or deployment host, or target Docker,
caches, credentials, the checkout, or `/opt/hostedtoolcache`. Verify changes with the
shard, workflow, private-verification, and capacity-script contract tests.


### Swiss observation-history boundary

`api/routes/api_swiss_observation_history.py`, `api/swiss_observation_history_schemas.py`, `services/observation_history.py` and `types/observation_history.py` own the separate default-off mixed-resolution read. Follow the [API contract](spec/api-v1-review.md#swiss-observation-history-map-contract-27-disabled-build). Changes must keep protocol/store/fake parity, auth-first query parsing, exact scope/trust/exclusion-before-cap, one observation snapshot, timeout rollback, no-store errors/CORS, map contract drift tests and full-precision exact means aligned. Preserve overview payload/defaults and its independent cost gates. Dense synthetic route qualification is in `tests/integration/api/test_observation_history_performance.py` (explicit slow tier); this is not deployed admission. Nepal parity is a named follow-up in the plan index, not enabled here.


### Selected operational-weather route

For the explicit `recap_combined` route, trace configuration and provider decoding
through `operational_weather_prepare.py`/`operational_weather_refresh.py`, then
`operational_weather_cache.py`, `operational_weather_codec.py` and
`operational_weather_proof.py`. Native station/per-track/group/scheduled dispatch
consumes terminal views through `operational_weather_projection.py` and
`selected_weather_inputs.py`; pending, fatal or unattempted consumed legs block reuse.

Capture/store/API touchpoints include `selected_weather_evidence.py`,
`forecast_evidence.py`, `forecast_store.py`, `api/weather_evidence.py`,
`api/map_contract.py`, migrations 0081/0082 and `docker/bootstrap-roles.sql`. Preserve
pre-predict validation, immutable parent markers, authoritative retry hydration,
station-only summaries and the existing authorization/publication boundaries.

Issuance changes also trace `config/operational_weather.py`, the forecast-worker
TOML overlay chain, `run_station_forecast.py`, `run_group_forecast.py`,
`daily_forecast_execution.py`, `daily_forecast_completion.py` and
`cli/register_deployments.py`. Preserve frozen issue/hash compatibility, exact
creation timestamps, member-local refusal and QC diagnostic persistence, and
operator deployment parameters. Test both actual configuration loaders, real
`adeploy` kwargs, native flow writes and serial committed daily completion.

Verification includes native selected station/group/FI/default-off tests, cache
CAS/archive-proof tests, combined UTC/Kathmandu restoration, committed scheduled
runs, actual worker/API-role checks, native/legacy API isolation and the committed
map-contract/version guard. Focused checks do not replace the final offline suite.
See [configured operational daily weather](spec/types-and-protocols.md#configured-operational-daily-weather).

### Shared provisional forecast reads

`api/provisional_forecasts.py`, shared station/forecast routes and schemas own
explicit provisional reads and nullable station availability. Preserve header
authorization before SECURITY DEFINER lineage, exact authorized IDs, immutable
identity checks, shared ForecastSummaryRow QC/input-quality mapping, and canonical
lineage parse. Do not compare mutable status/version across the two reads. Test
STANDARD route byte equivalence, actual provisional DTO serialization, actual API
role grants/denials and constant per-page query counts. No derived-table grant.

The exact shared-read cache predicate is OR-ed with existing classifications in
publication_cache.py, errors.py and cors.py cache-wrapper selection. Exercise
outer500, configured preflight/slash307, existing forecast/deeper classifications
and unrelated station-path negatives without broadening CORS. Regenerate map2.9
and communicate nullable availability/not_exposed empty curves to frontend users;
backend qualification does not establish frontend adoption or live acceptance.

## Forecast-specific frozen rating history

Route `api/routes/api_forecast_rating_history.py` → safe scoped reader
`api/forecast_rating_history.py` → migration0083 `forecast_rating_input_history(uuid)`
→ boundary-parsed `types/forecast_rating_history.py` →
`services/forecast_rating_history.py`. Protect scope-before-projection, exact frozen
byte and curve digest identity, v1/v2 capture/QC binding, timestamp-order daily math,
seven completed issue-anchored UTC slots, no false missing-input claim, and closed
outward codes. The old lineage function, ordinary observations, provisional1120
fields and scientific conversion policy must not change.

Touchpoints: bootstrap optional-signature ACL reset/definer allowlist/API-only grant;
route registration/auth matrix; CORS outer path cache wrapper and error500 handler;
API map contract and generated spec. Tests: unit/api and unit/services
`test_*forecast_rating_history.py`; integration/store `test_forecast_rating_history.py`
and integration/db `test_forecast_rating_history_roles.py`. Qualify all caps and
real-role upgrade/downgrade/restore paths locally before operational acceptance.

## Synthetic station preparation preflight

| Touchpoint | Contract | Verification |
|---|---|---|
| `types/station_preparation.py` | Frozen synthetic request and visibility-safe evidence. Distinct text station identity, gauge/basin/HRU/polygon, package ID/canonical/source/derived fingerprints; finite metadata, unique bounded expected bindings | `tests/unit/types/test_station_preparation.py` |
| `services/station_preparation.py` | Injected read-only repository, no production adapter. Existing station holds; unknown is not absent; exact identity/binding comparison; opaque conflicts and no mismatched payload in results | `tests/unit/services/test_station_preparation.py`, including foreign identity/binding sentinels |
| `services/station_preparation_report.py` | Escaped bounded HTML string only; caller-supplied synthetic scenario, NOT ASSESSED operational state, no permissions | `tests/unit/services/test_station_preparation_report.py` |

Do not route these results into station creation, observation publication, assignment
or activation. No CLI/DB/schema/role/provider/API/Gateway/parser/model path is changed.
`StationConfig`, imported binding records and `ApprovedHandover` are not proposed
request types; no internal station ID or import timestamps are fabricated. Eventual
integration needs complete OFF/currentness/tenant/privacy guards and separate proof.
Current shared restore/control-plane and registrar preservation blockers remain held;
this pure seam does not implement recovery or clear deployment/Gateway acceptance.


### Short daily weather gaps

Policy: `config/weather_gap.py`; shared filling and per-model isolation:
`services/weather_gap_fill.py`; support evidence: `types/weather_gap.py`.
Station and group runners apply the policy before existing model admission gates.
The selected Recap route retains authentic partial samples/null daily values and
fills in `services/selected_weather_inputs.py`, using verified retained forecast
receipts for a bounded missing tail. Raw snapshot hashes remain unchanged.
`PastWeatherUse.gap_fills` and `StationSourceEvidence.weather_gap_fills` record the
estimates; `services/input_quality.py` adds warnings only for fills newer than D-5.
Older filled gaps do not suppress independent freshness/observation warnings.

Preserve FI tolerances/horizons, source identity failures, original missing-run
bounds, partial-rainfall lower bounds and per-assignment inputs. Long gaps remain
for the model's normal admission decision. No regression/fallback model is added.
Verify helper, selected-input, adapter, FI-cycle, evidence and station/group tests;
see `plans/2026-11-14-nepal-weather-gap-filling.md` and the config reference.

### Network overview read projection

Admission permits all models within request-wide budgets: 3,200 assignments and
3,200 forecast/absence entries per purpose. There is no four-model station cap.
Keep projected/final/header counts and the purpose-scaled header sentinel aligned.
The 200-station and shared 250000-value caps remain. Never silently truncate or
interpret assignment priority as a skill ranking. See the 2026-11-26 model-admission plan.

Route/schema: `api/routes/api_network_overview.py`, `api/network_overview_schemas.py`;
scoped assembly: `api/network_overview.py`; semantic conditional headers:
`api/network_overview_cache.py`, route-only `api/cors.py`. Pure series/freshness:
`services/network_overview.py`, deployment-boundary `config/network_overview.py`.
Batched reads remain in observation, forecast and daily stores; observation trust
composes `unit_read_predicate`. Future preparation currentness must compose at this
same store boundary, not copy a private predicate into the API.

Models in `config.shadow_model_ids` (evaluation-only, Plan 805 A5e) are filtered out of
the assignment set in `_assignments`, so they get neither a forecast nor an absence entry.
Preserve daily whole-summary/publication-before-value authority, scoped native
lineage, consumer protected-delivery exclusion, all old routes and frozen evidence.
Reviewer-only `manual_gauge_check` (map contract 3.24): `store/manual_check_store.py`
reads `manual_stage_readings` and the gauge link in one extra statement, skipped for
non-reviewers; the board (`dq_board/status.py`) reads it from the overview JSON only.
Run network overview unit/native API/store tests, daily-reader parity, security/CORS
and map-contract drift tests. Native capacity tests measure21/160/200 admitted
nonempty shapes; performance receipts do not authorize deployment or live reads.
# Shared discharge-history boundary

Route `api/routes/api_station_history.py` → `api/station_history.py` → ordinary
trusted observation selection plus migration0085 `station_rating_history` →
`types/station_history.py` and `services/station_history.py`. Preserve scope before
counts, one statement snapshot, newest-before-filter semantics, full source/QC
agreement, frozen curve/capture identity, native timestamps and source separation.
Keep bootstrap optional ACL handling, no-store middleware/error/CORS predicates,
map schema/version and [client guide](api/README.md#shared-nativehourly-discharge-history) aligned.
Ordinary history uses the observation store's scalar-correlated trust predicate
and materializes bounded result rows before aggregation. Preserve both: flattening
the trust check or rejoining observations can cause repeated scans under stale
planner estimates. The five-second timeout and candidate/response caps still apply.
Tests: unit API/service `test_station_history.py`, integration store
`test_station_history.py`, integration DB `test_station_history_roles.py`, and
integration API `test_access_token_auth.py` for the real-token route inventory,
in-scope/out-of-scope reads and ordinary consumer/reviewer parity.
Overview output, legacy Swiss history and forecast-specific rating history remain
independent and unchanged; overview integration is a later scoped change.


### Declared-grid weather evidence (M2a3)

When changing selected-weather temporal identity, trace both persisted versions:
`types/operational_weather{,_v2}` → `store/weather_period_wire` and
`operational_weather_codec` → cache/refresh → proof/projection →
`selected_weather_inputs` → capture/restore → forecast store/API summary. Include
`weather_gap_fill`, `input_quality`, candidate walk-back and future-frame bucketing.
The v1 dataclasses (including nested attempt/key fields) are hashed recursively;
adding a default field changes old bytes. Keep v2 decoding at the boundary and
reuse shared algorithms. Do not activate a nonzero grid in model preparation.

Verify `test_weather_v1_compatibility`, `test_weather_period_wire`,
`test_period_weather_evidence` and the PostgreSQL `test_weather_period_pipeline`,
alongside existing selected-weather regressions. Candidate acceptance must cover
the entire declared period/member/feature scope before persistence. Retained gap
donors must still verify their original receipts; longer snapshots may project
exact subwindows but future issue/cutoff evidence must not leak backward.
Explicit-grid gap filling validates every supplied timestamp before its no-fill
return; empty frames remain empty, while off-grid rows are rejected, never shifted.
The PostgreSQL route fixture covers complete and short-gap 18:00 windows, including
zero artificial fills and persisted/restored quality flags for complete input.

### External import with unknown training provenance

Migration 0088 permits null training dates only with `training_provenance=unknown`;
known requires all three dates. Keep domain record, store/protocol/fake, import
flow/service, skill classifier and API schema consistent. The deployed FI artifact
contract does not mandate training dates. Import time, hashes, tenant/scope and
deserialization checks remain required. Unknown skill exposure must never be
classified as outside training. Event-review already permits null training bounds.

### Recap interval radiation extension

The selected-weather route admits `solar_net_radiation` and
`thermal_net_radiation` only with qualified normalized source intervals.
`types/recap_intervals.py` owns duration/conversion semantics; construction roots
must propagate `RecapGatewayConfig.interval_qualification`. Daily support,
sample validation and daily reduction share its
`qualified_ifs_horizon_hours`: 00z/12z through 360h, conservatively 06z/18z through
72h. A terminal temperature state cannot create another accumulation interval
or complete a partial day. Actual source coverage remains a separate gate.
Requested station channel unions flow through preparation, refresh, adapter batching and both
fingerprint variants. Daily consumers use `period_weather_value`; never select
all non-precipitation features as temperature. Future weighting applies only to
complete qualified Recap support. Preserve old fingerprints/codec bytes, source
receipts and the existing gap-fill allowlist. See the net-radiation plan and
model-onboarding qualification gates before activation.

### Audited daily operator retry

`types/daily_operator_retry.py`, `store/daily_forecast_store.py`, migration0090,
`flows/daily_forecast_context.py`, `flows/daily_forecast_execution.py`, the existing
forecast-cycle parameter boundary and `cli/operator_daily_retry.py` jointly own
request identity/admission/execution. Same request UUID means status-only redelivery;
active-owner exclusion covers scheduled and operator triggers. Scheduled ordinals
stay1/2. Preserve parent-chain authority in both daily readers, as-of redaction,
verified exact output references, and operations-only actor/reason privacy in the
evaluation serializer/contract. Run operator store/flow, daily recovery/one-shot,
evaluation API and contract tests. See operations/operator-daily-retry.md.

### Bounded selected group horizon

`flows/operational_weather_horizon` negotiates an exact daily prefix before cache
begin, using FI per-feature floors and the existing candidate walk-back. Trace
prepare/resolver identity, group discovery, deferred fatal-attempt recording,
accepted-candidate handoff, exact receipt commit, group adequacy and capture.
Do not change persisted v1/v2 dataclasses or weaken receipt coverage. Tests:
`test_operational_weather_horizon`, `test_selected_weather_fi_cycle`, selected
cycle/failure boundaries, track resolution and v1 compatibility. Only uniform
ceiling, single-member, all-AT_MOST group tracks negotiate; other routes retain
strict requests. Require all group members by default, or all explicitly selected
station/model pairs when the cycle passes eligibility to both preparation and
negotiation. Never derive selection from weather availability or bindings. Missing
eligible pairs or out-of-selection projections leave strict requests unchanged
without negotiation or candidate acquisition. Overlapping models cannot satisfy
each other's missing assignments. Require a contiguous issue-start prefix.

### Configured fine-tuning (issue 538)

`config/fine_tuning.py` parses explicit requests into `types/fine_tuning.py`;
`cli/fine_tune.py` uses Prefect idempotency and refuses conflicting request content
or older deployment schemas. `services/fine_tuning.py` qualifies the model/group,
tenant and donor; the optional `train_models_flow.fine_tuning` branch reuses normal
training with explicit historical-source and evaluation-window selection.
Ordinary callers retain their prior source, scope and evaluation behavior.
Candidate retraining remains inactive. Config preview is not live preflight;
worker authorization must remain independent of CLI checks. `store/fine_tuning.py`
retains append-only receipts and scope locks; `flows/fine_tuning_evaluation.py`
reuses hindcasts/skill with separate donor/candidate runs. `services/fine_tuning_review.py`
checks the reviewed digest, tenant, roster and incumbent inside the CLI transaction.
Never auto-promote, refit during evaluation retry, or broaden host grants. Source
recording preserves returned provenance without filling missing weather. Shared
`services/static_frames.py` aligns only null-typed static columns with an unambiguous
peer type, for both group training and hindcasts; concrete conflicts stay errors.

### Standard scoped FI group runs

`run_forecast_cycle_flow.model_ids` filters installed models and active assignments
before weather preparation and execution; raw drift-check assignments remain
intact. Preserve unscoped defaults and reject provisional selection. Daily FI group
past-discharge alignment in `operational_inputs` uses the FI adapter's declared
target lookback and leaves NaNs to the existing gate. `run_group_forecast` keeps
missing-discharge quality flags without provisional lineage. Test absent/partial
history, strict tolerance, unequal weather/target lookbacks, unrelated assignments,
invalid selection before writes, existing selected-weather receipts and rating
hard failures. Future weather must never be padded by this target alignment.

### Multi-issue group hindcasts

`services/hindcast.py` buffers a configurable number of prepared issues (default seven) for models implementing
`BatchGroupHindcastModel` and advertising inner capability. Unsupported models and
an explicit size of one retain per-issue prediction. Station-scoped hindcasts are
unchanged. `flows/run_hindcast.py` exposes `issue_batch_size` (any positive integer); fine-tuning
receipts record the effective size alongside each hindcast run ID.

`adapters/forecast_interface.py` applies the NaN gate per station/issue, partitions
eligible cohorts, rejects conflicting overlapping input rows, and calls FI
`BatchHindcastModel.hindcast`. It splits output by row issue time before existing
ensemble conversion. Missing/failed station-issue products remain failures; no
forecast is relabelled with the batch's scalar issue time. FI 0.1.20's UTC boundary
convention applies equally to issue and valid timestamps. The Aquacast shim checks
inner capability; its unconditional forwarding method alone is not evidence.

Batch size changes stochastic draw allocation. Fixed inputs, ordering, size and
seed are repeatable, but quantiles need not be identical across sizes. Preserve
batch size and run identities when comparing scientific results. Full-period
input prefetch remains; only the additional prepared-issue buffer is bounded.
See `docs/operations/batched-hindcast-qualification.md` for qualification limits.


Availability metadata is per variable (`available_at_us:<parameter>`) through
past-known FI projection, including training and group hindcasts. Unknown becomes
nullable Int64 null; do not substitute `Observation.created_at`, forecast issue,
or measurement time. Keep future-known series separate. Test absent/all-null and
known metadata, sorted/null-preserving conversion, mixed batch schemas, and
conflicting overlaps in the FI adapter tests. Larger batch requests (including
years of daily issues) retain the existing context and uniqueness guards.

### Declared forecast output periods

`types/forecast_period.py` and the boundary codec define immutable period metadata.
The FI adapter validates the declaration and output labels; forecast storage,
summary/detail and network overview preserve it. Migration 0091 adds nullable
JSONB, read grants and immutable-header protection. Null remains legacy/unknown.
Check the ensemble/adapter tests, forecast-store PostgreSQL round-trip and
network-overview physical-support tests when changing this boundary. Legacy
hindcast, skill and event review must not silently score these periods; ensemble
combination requires identical definitions. Input evidence includes the delivered
grid only for declared-grid inputs, preserving legacy snapshot bytes.

## Authority threshold import (#630)

`adapters/bafu_thresholds.py` parses labelled station pages; the historical
colour-derived reference is not an authority import. The operator CLI and BAFU
onboarding composition share `services/bafu_threshold_import.py`; generic
`services/threshold_import.py` checks station/tenant identity and existing values.
`PgStationStore.import_thresholds` requires a real transaction and serializes with
legacy writes using a table lock held only during the small write transaction.
Source retrieval occurs before that lock. Apply preserves conflicts and writes
all missing compatible bounds with an audit entry, or none. Canonical station
API reads and compute-skills already consume these rows. Never infer permissions
to enable alerts or promote models from a successful import. See the
[operator procedure](operations/bafu-threshold-import.md).

## Per-time threshold probability review

`services/threshold_probability.py` is the representation-aware pure converter;
`types/probability.py` preserves nullable point estimates and bounds. Event review
uses it only after its existing scoped source/QC selection, with current canonical
station thresholds supplied after route authorization. The snapshot key includes
source, not only level. `api/event_review_schemas.py` and contract 3.3 expose these
fields on the existing bulk route. No forecast alerts, skill generations, FI or
publication decisions change. Skill conversion must reuse this helper rather than
count quantiles as members or use the maximum-over-time alert helper.

Verify `tests/unit/services/test_threshold_probability.py`,
`tests/unit/services/test_event_review.py`, `tests/unit/api/test_event_review.py`
and `tests/unit/api/test_map_contract.py`; retain integration event-review scope
and publication regressions before merge.

### Threshold skill context and probability inputs

`services/skill/thresholds.py` applies the shared threshold converter to paired
samples; `metrics.py` and `diagrams.py` expose probability-input cores while
retaining member wrappers. `service.py` version 4 emits threshold scores/diagrams
with `types/threshold_skill.py` context and includes it in generation fingerprints.
Migration 0093 and the boundary codec/store preserve it; skill_read and api_review
expose it on existing scoped reads. BMA CV omits context-bearing fold results;
the existing gate allowlist excludes threshold-specific metric names. No alert change.

Run skill unit tests, model-onboarding gates, API review/contract tests, skill-store
roundtrips, migration 0093 and ordinary/provisional skill isolation regressions.
Threshold metadata must not be added inside diagram.data: its NaN codec has an
exact schema. Context belongs in its separate column.

### Model display metadata (2026-11-25)

Label changes touch `types/model.py`, model discovery/registration/import,
`models` metadata + migrations, ModelStore and its fake, API display-name batching,
forecast summary/detail/publication routes, and network overview schemas. Preserve
stable IDs, scope checks, publication gates and ETag body hashing. Regenerate the
map OpenAPI contract when response fields change. Verify nullable legacy labels,
FI wrapping, existing-row migration, bounded lookup and standard/provisional API
responses. See [label contract](spec/network-overview.md#model-display-labels).

### Forecast detail weather-summary performance

Trace `selected_weather_evidence.validate_selected_forecast` → pure
`services/weather_summary` reducer → `store/weather_summary_codec` and
`forecast_weather_summary` → `api/weather_evidence`. Migration 0094 and role
bootstrap protect immutable projections; the generic table browser must retain
its standard-purpose filter. The backfill CLI uses tenant write-principal checks
and preflights all explicit IDs. Test cached/fallback parity, no weather replay on
projected reads, evidence corruption, purpose isolation, atomicity and role grants.
Keep API/map schemas unchanged; update the projection version if reduction changes.

### Hindcast history window (2026-11-25)

`services/hindcast.py` resolves an omitted lookback to the model's declared
maximum before prefetch and per-issue assembly, for station and group runs.
Explicit overrides keep their existing meaning. No FI/Aquacast change is needed.
Check `TestDeclaredHindcastLookback`, flow/batch tests and hindcast data-use
isolation. Preserve bucket alignment and model-owned short-history validation;
never fill a missing edge bucket with older out-of-window observations.

### Candidate stored skill and bounded writes (2026-11-25)
`GET /api/v1/stations/{id}/skill?artifact_id=...` retains station reviewer scope
and active model-assignment restrictions while selecting an inactive artifact's
latest stored generation. Preserve explicit response selection, model ownership,
actual evaluation dates and nullable threshold results. Verify via
`test_api_review_skill.py` and the generated map contract.
`PgSkillStore` inserts scores/diagrams in 500-row statements on the caller's
transaction, retaining conflict counts and publication only after reconciliation.
Verify large batches, duplicate replay and rollback in `test_skill_store.py`.

### Model-declared native runoff input days

Route model FI requirements → `operational_inputs` → `rating_inputs` → group
projection → FI `available_at_us:discharge`. `RatingPeriodInputLineage` v2 retains
physical daily periods and conservative database availability; legacy v1 bytes
must remain identical. Migration 0095 updates the native lineage insert guard and
safe forecast-history projection, preserving purpose/tenant scope, immutable
source evidence and ACLs. `recorded_at` is database-assigned, unlike validation
`captured_at`. Existing rows get a migration-time upper bound. Ordinary daily
means remain excluded where their support is incompatible; no automatic model
opt-in, publication or hindcast guard removal. Check reducer/assembly/FI tests,
v1 golden fixtures, forecast history/store/role tests and migration guards.

### Skill baseline/generation correlation (2026-11-25)
The nested higher-version baseline check in `latest_generation_predicate`
correlates its scope against `g_self` (its immediate SELECT parent), not the
outer score/diagram table. Referencing that outer table implicitly adds an
uncorrelated self-join and lets unrelated baselines hide valid generations.
Keep station/artifact/forcing isolation regressions for scores and diagrams,
same-scope version precedence, and reflected-table reader coverage.

Forecast-detail contract changes also require the standard-route byte fixtures
(`test_standard_route_bytes.py`) and direct dependency-call tests
(`test_provisional_forecasts.py`); these fixtures must supply the station store
used to read threshold snapshots.

Include the API integration callers when checking forecast-detail dependencies:
consumer isolation, selected-weather corruption, large legacy weather isolation,
and native selected-weather tests all read detail directly with PostgreSQL stores.


### Declared-grid hindcasts and skill (2026-11-26)

`services/hindcast_inputs.py` qualifies native support and prepares observations
and forcing once; `services/hindcast.py` projects issue views and uses the existing
FI batch contract. Native source declarations and target availability must survive
batch union. Never use import time as historical publication time. Tests cover
START/END, another phase, leap day, partial batches, known-late inputs and the
18:05 issue versus accepted 18:15 closure. Retrospective unknown-discharge closure
is explicit; legacy no-declaration behavior is retained.

Migration 0097, `store/hindcast_period_codec.py`, `store/hindcast_store.py` and
`types/hindcast_inputs.py` retain immutable source/period/policy evidence.
Conflicting same-key writes raise StoreError before replacing values; concurrent
writers are covered. Downgrade refuses after any declared evidence is stored.
`services/hindcast_verification.py` matches physical reference support, including
explicit +900-second comparison, without nearest timestamp joins. Periods must
close before scoring. `types/skill.py`, `store/skill_period_codec.py` and the six
skill indexes retain evaluation context. Latest baselines/generations compare
only compatible contexts; publish complete cohort sets, never partial results.

All skill readers (including reflected admin readers), diagram scalar joins and
event-review sources must expose/partition context. Keep null legacy and exact/
approximate identities distinct. Declared event-review periods must fit wholly
inside the requested window; signed elapsed leads retain label semantics. Legacy
operational period exclusion and publication/purpose/tenant guards remain.
Tests: declared sections in test_hindcast, FI adapter predict, hindcast/skill store,
compute_skills, event_review and skill_diagrams; new hindcast_inputs/verification,
period codec and migration 0097 tests. The runbook is operations/model-onboarding.md.

Review fixes: source catalogues are retained in skill context and fingerprint/cohort identity; the derived SHA256 bounds natural indexes without dropping native evidence. Require `enable_skill_generations` for every declared skill run. The FI boundary refuses conflicting/unknown variable label overrides and applies each variable's own physical eligibility window; do not drop genuine null slots while slicing. Preserve legacy no-grid gating.

### Provisional forecast peak equivalents

- `services/forecast_peaks.py` reduces remaining stored support to independent
  pointwise P50/P90 discharge maxima. Preserve period labels/bounds, exact stored
  percentile identity and member type-7 meaning; this is not trajectory-max P90.
  Reuse the weighted `network_overview.empirical_quantile_type7` helper; never
  serialize a nonfinite peak from finite-member interpolation.
- `services/rating_conversion.py::inverse` never changes the existing forward
  clamp/extrapolation policies. Plateaus refuse only the ambiguous discharge;
  outside-domain outputs have no invented level.
- `api/forecast_peak_comparison.py` uses the exact configured provisional binding
  and one station-scoped ordinary curve lookup. Snapshot/time/reference checks,
  explicit expiry/assumption labels and private-field allowlisting are mandatory.
- `api_forecasts` enriches only admitted reviewer opt-in detail responses. Preserve
  all standard/provisional publication/scope branches; default, 404 and 410 do no
  added curve reads. No overview, observation or protected-history scans.
- Verify inverse numerics, statistical/period semantics, nonzero reference offset,
  real store snapshot mapping, all admission branches and generated map contract.
  Update the standard-route byte fixture for the additive default-null comparison
  field; all existing detail/list bytes must otherwise remain identical.

### Rated water-level threshold skill (2026-11-28)

`types/rated_threshold_skill.py` and its boundary codec freeze provider/reference
evidence and dated rating snapshots. `services/skill/rated_thresholds.py` retains
physical supports and compares discharge to each in-range forward rating crossing;
never discard extreme flows merely because their inverse stage is out of range.
`flows/compute_skills.py` gates schema-2 writes, checks the input inventory and
publishes complete ordinary-plus-threshold generations. Migration 0098 stores the
frozen evidence separately from the unchanged period-context list. Score/diagram
readers accept both threshold schemas; the reviewer generation-context route
exposes bounded provenance and unavailable-stratum diagnostics. Check the rated
unit/flow tests, skill-store and migration tests, scoped API and map contract.
Pin migration 0098 in the head, downgrade-refusal and Nepal isolation checks;
ordinary skill-generation isolation must retain a null threshold manifest. Include
the new reviewer route in the exhaustive authorization matrix.
See `docs/operations/rated-threshold-skills.md` for rollout/rollback restrictions.

### Shared overview response views

`OverviewView` crosses route → reader → observation store. Summary excludes hourly
SQL; compact reduces existing authorized slots through `compact_observation_slots`.
Keep latest and six recent slots intact, including failed/ambiguous markers.
`api/overview_probabilities.py` summarizes existing forecast probability semantics,
not chart points. Comparator flags reuse Swiss archive reads after publication scope.
Update network-overview schemas, map contract and view-aware ETags together. Verify
unit reduction/probability cases and native-role overview/store/conditional tests.
# October restricted discharge onboarding (1 December 2026)

`cli/import_dhm_discharge.py` validates original hashes and station headers;
`services/dhm_discharge_delivery.py` appends and applies configured daily QC.
Migration 0099 retains the operator trigger identities and limits October writes
to exact station-scope observation inserts and QC-only updates. All exclusions in
station history, latest/overview observation stores and API routes use
`RESTRICTED_DELIVERY_IDS`, including fakes and collection-based history contracts.
Verify real operator-role import/retry/rollback, altered evidence/cross-scope
denials, manifest integrity, local-day offsets and both deliveries' API visibility.
No forecast status, model assignment or September replacement change is involved.

### Manual stage import (level-correction Stage 1, M0)

`cli/import_manual_stage.py` (operator role, dry run unless `--apply`) calls
`services/manual_stage_import.py`, which writes only `manual_stage_readings`
through `store/manual_stage_store.py` (Protocol `protocols/manual_stage.py`). It
must never write `observations`, the polling cursor, QC, readers, training or
forecast code. Stage is stored untransformed; the parser
(`adapters/dhm_files.py::parse_staff_gauge`) converts local clock time with
`nepal_local_instant`. A station-keyed advisory lock is taken, never the tenant
lock. Every delivery stores all its rows (a value repeating the current row is stored
as superseded history); replay is judged against the delivery's own rows only, a
delivery id is immutable, and a different value for an existing timestamp is refused
unless `--supersede`. Operator row triggers (migration 0103) limit writes to `chwrr`. Any new table, restricted
read path or operator grant must be added to the bootstrap exclusion list, the
table-browser `_PROTECTED_INPUT_TABLES`, and `test_operator_grant_matrix.py` /
`test_operator_role.py`. Verify `tests/unit/services/test_manual_stage_import.py`,
`tests/integration/db/test_manual_stage_import.py` and the grant-matrix and
protected-table tests.

### CHWRR daily-discharge reference (level-correction Stage 1, M0b)

`cli/import_reference_discharge.py` (operator role, dry run unless `--apply`) calls
`services/reference_discharge_import.py`, which writes only `reference_daily_discharge`
through `store/reference_discharge_store.py` (Protocol `protocols/reference_discharge.py`).
CHWRR daily discharge is the TRAINING TRUTH; this table is a read-only comparison copy and must
never be read by training, QC, forecast, polling, onboarding or any worker-role code (the worker
has no grant; the only reader is the M3 diagnose path as `sapphire_api`). It must never write
`observations`. The file parser is `adapters/dhm_files.py::parse_daily_flow` (shared with the
October delivery); the file name must be `DFL_<station>.txt` of its own station; `day` is the
Nepal civil date. Insert-only: an identical stored day is skipped, a different value is refused
(no supersede), a delivery id is bound to one file digest. Station-keyed advisory lock, never the
tenant lock. Migration 0105 operator guard triggers: insert and truncate on the day table and on the
delivery ledger `reference_discharge_deliveries` (20 guards in all; an all-overlap delivery still
writes its ledger row). A
change here must keep the bootstrap exclusion list, `_PROTECTED_INPUT_TABLES`,
`test_operator_grant_matrix.py`, `test_tables_protected_storage.py` and the isolation oracle
table count (78) in step. Verify `tests/unit/services/test_reference_discharge_import.py`,
`tests/integration/db/test_reference_discharge_import.py` and the protected-table tests.

### Level-correction diagnosis (level-correction Stage 1, M3; Stage 2 M2-read)

Stage 2 M2-read adds, on the same router and REVIEW class, `GET .../level-correction/records` and
`.../records/{record_id}` (`api/level_correction_records.py` response models over
`PgLevelCorrectionStore` reads; open and ended records, free-text reasons visible to every
reviewer-class caller of the station; a record of another station is 404). With neither `from` nor
`to`, the diagnosis uses the overlap of the manual and automatic series (`DiagnosisReader.overlap`,
four edge lookups that walk the station/timestamp index and filter per row (bounded by the 20 s statement timeout, not measured at production size); no overlap or an overlap over 400 days is 422, a statement timeout is an
explicit 503, never an empty window; the reading caps stay 422 with a narrow-the-window message).
The new gap code `unchecked_inputs` appears when RAW or QC_UNCHECKED readings are read. The contract
`docs/api/level-correction-openapi.json` is `app.openapi()` filtered to the level-correction prefix
(`api/level_correction_contract.py`, regenerate with `tools/generate_level_correction_contract.py`);
it holds only routes that exist, so every milestone that adds a route regenerates it; verify
`tests/unit/api/test_level_correction_contract.py` and
`tests/integration/api/test_level_correction_records.py`.

`api/routes/api_level_correction.py` (REVIEW class, `require_reviewer`) calls
`api/level_correction_diagnosis.py` (bounded reads as `sapphire_api`, response models) over the
pure `services/level_correction_diagnosis.py` (pairing, median / Theil-Sen, proposal, discharge
preview and comparison). It is the only reader of `reference_daily_discharge`, and the
only reader of `manual_stage_readings` apart from the reviewer-only overview check
(`store/manual_check_store.py`, plan M3: one batched read, never for consumers)
(`tests/unit/test_restricted_reference_readers.py`). Must-not-change:
it writes nothing and stores nothing; `apply_level_correction` (M1) is used only on an in-memory
preview record; nothing in forecasting, rating conversion, training, QC, polling or readers may
call the diagnosis or read either table. CHWRR daily discharge is the training truth, so the
comparison reports differences and never replaces or fills a CHWRR value. A new route needs the
route-matrix entry in `tests/unit/api/test_security.py`; it is not in the map contract
(`api/map_contract.py::_MAP_ROUTES`), so no contract version bump. The feed-to-curve binding is
restricted evidence the API role cannot read: the preview uses the stored stage (offset 0) and
says so in `gaps`. Verify `tests/unit/services/test_level_correction_diagnosis.py` and
`tests/integration/api/test_level_correction_diagnosis.py`.

Administrator (A1, plan 2026-12-16): `users.role = 'org_admin'` marker, `HumanPrincipal.is_administrator`,
`PgHumanIdentityStore.authorize_administrator_action` / `grant_administrator` / `revoke_administrator` (last-admin
check under `FOR UPDATE`), the `actor` + `reason` path of `cli/hydrologists.py` (`change_hydrologist_grant`,
`disable_hydrologist`; revoke only) and the withdraw-only administrator path in
`PgForecastPublicationStore._authorize`. Must-not-change: no in-app grant, create or admin-marker change; publish never
accepts the marker; withdraw keeps the tenant check and the `FOR SHARE` lock on the actor's `users` row; the audit
actor is the verified person. Verify `tests/integration/store/test_hydrologist_identity_store.py` and
`test_forecast_publication_store.py`.

Administrator routes (A2): `api/routes/api_administrator.py` (`/api/v1/admin/users`, `.../users/{id}/disable`,
`.../users/{id}/grants/revoke`, `.../level-corrections`, `.../publications`; matrix class HUMAN; a signed-in non-Administrator
gets 404, a disabled or unauthenticated caller 401), `PgLevelCorrectionStore.fetch_open_for_tenant`, `_correcting_station(allow_administrator=)`
(only the end route sets it) and `_human_forecast(allow_administrator=)` (only withdraw). Must-not-change: add, change,
preview and publish refuse the Administrator; the writer login, grants and guards are unchanged; no `/admin/` path on
`@public_read` in `Caddyfile.nepal` (refused list in `tests/unit/deploy/test_compose_nepal_cloud.py`); revoke and
disable stay reduce-only with a mandatory reason. Verify `tests/integration/db/test_administrator_api.py`,
`tests/integration/api/test_forecast_publication_api.py` and the matrix in `tests/unit/api/test_security.py`.

Audit export (A3): `cli/export_admin_audit.py` and `scripts/export-admin-audit.sh` (hourly, off-host, backup-worker
container and `sapphire_backup` login, read-only; no role grant changes). Must-not-change: the event types it
selects and the ENDED/ADDED pairing, since runbook section 6 replays from them; no secret in the repo
(`AUDIT_EXPORT_DEST` is host environment). Verify `tests/integration/cli/test_export_admin_audit_pg.py`.

Stage 2 M2-write adds the write routes `POST .../level-correction/records/preview`, `.../records` (add),
`.../records/{record_id}/end` and `.../records/{record_id}/change` (end plus add, one writer transaction), in
`api/routes/api_level_correction_write.py` (matrix class HUMAN: `require_human_principal`, then the station
`correct` grant, 403 without it; 404 for every route except preview while the writer login is disabled).
Models are in `api/level_correction_write.py`, the preview digest in `api/level_correction_digest.py` (SHA-256
over the proposal, rating-curve and reference-delivery ids, and the exact `(timestamp, value, qc_status)` rows of
the fit window and checked range; recomputed on the API connection because the writer cannot read observations).
Writes use their own pool (`db/correction_writer.py`) as the LOGIN role `sapphire_correction_writer`, never SET ROLE;
migration `0112` adds the operator-or-writer predicate to the two 0104 row guards and the `correct` grant (CHECK and
the 0062 deferred trigger). Touchpoints: `docker/bootstrap-roles.sql` (the writer block, guard-predicate column,
role lists), `docker/bootstrap-roles.sh`, `docker-compose.correction-writer.yml`, `store/human_identity_store.py` and
`cli/hydrologists.py` (revoking `review` also deletes `correct`), the contract file and the route matrix. Must-not-change:
the writer's grant set, the writer being NOLOGIN without the overlay, the API role staying read-only, the operator-only
predicate on every other guard, `requested_by` and the audit actor coming from the verified person
(`attribution: application_asserted`). Nothing applies a record (M6b). Verify
`tests/integration/db/test_correction_writer_role.py`, `test_level_correction_write_api.py`,
`test_migration_0112_correction_writer.py`, `test_operator_role.py`, `test_role_bootstrap.py` and
`tests/unit/deploy/test_compose_correction_writer_overlay.py`.

Stage 2 M2c (migration `0113`, PROTECTED: replaces the evidence validator `level_correction_validate(...)` that the
capture/history guard triggers call, and loosens `ck_level_corrections_bounds`): the record offset limit is 4.0 m
(`MAX_OFFSET_M`; the suggestion keeps `MAX_SUGGESTED_OFFSET_M` = 1.0; the apply clamp `MAX_RESIDUAL_M` followed it to 4.0 in M2d, migration `0114`, which replaces `level_correction_apply` in SQL, converges its ACL, and refuses on captured evidence above 1 m; one curve read per request and a 23503 on `fk_level_corrections_rating_curve` is the stale-preview 409),
and `level_corrections.rating_curve_id` (nullable, composite FK to `rating_curves (id, station_id)`, NO ACTION) records
the station's active rating table, set server-side by `_paired` in `api/routes/api_level_correction_write.py` and shown
(with `rating_review_needed`, computed on read) by the shared `to_record(record, curves)` mapper. Must-not-change: the
validator's signature, owner, `search_path` and grants (PUBLIC revoked, worker EXECUTE), the writer's grant set (the
column is unwritable after insert), the station FEED offset limit (`feed_offset_m <= 1.0`, a different quantity). Verify
`test_migration_0113_level_correction_offset_and_pairing.py`, `test_level_correction_write_api.py`,
`test_level_correction_store.py` and `tests/unit/api/test_level_correction_contract.py`.

Stage 2 M4a adds `GET .../level-correction/suggestion` (REVIEW class, same router and window helper
`_requested_window` as the diagnosis). `api/level_correction_suggestion.py` (response models, gaps)
calls the pure `services/level_correction_suggestion.py` (named provisional constants, bucket
rule) over the same pairs the diagnosis builds; it reads the tables only through `DiagnosisReader`.
Must-not-change: on demand, nothing stored, nothing activated, no auto-apply. Changing a constant
changes buckets; the bucket order is a contract (see `docs/spec/api-v1-review.md`). Regenerate the
contract file; verify `tests/unit/services/test_level_correction_suggestion.py`,
`tests/integration/api/test_level_correction_suggestion.py` and the contract and route-matrix tests.

### Level corrections (level-correction Stage 1, M1)

`cli/level_corrections.py` (operator role, dry run unless `--apply`) calls
`services/level_correction.py` (add, end, change = end plus add in one transaction),
which writes only `level_corrections` through `store/level_correction_store.py` (Protocol
`protocols/level_correction.py`) and one SYSTEM audit row per change. The pure apply and
remove functions live in `types/level_correction.py`; the only callers are the Stage 2 M6a seam
(see below), which no live path feeds a record: nothing may apply a record in forecasting, rating
conversion, training, observations, QC, polling or readers until M6b. The record is in the rating frame (raw stage plus the
effective offset). Half-open `[valid_from, valid_to)` intervals; the overlap check and the
operator trigger both take the station advisory lock (namespace `0x4C564343`), never the tenant
lock or a row lock. Migration 0104 also adds `stations.discharge_source` and
`stations.level_correction_active` (stored, unused until Stage 2). A new operator-written table
needs: guard triggers plus the bootstrap guard count and `operator_guard_ok` grants,
`test_operator_grant_matrix.py` (a command and its grants), `test_operator_role.py` column-ACL set,
and the blanket-SELECT exclusion, `_PROTECTED_INPUT_TABLES` and `test_tables_protected_storage.py` (this table is
excluded: free-text names and reasons). Lock order is station advisory lock first, then the row. Verify
`tests/unit/types/test_level_correction.py`, `tests/unit/services/test_level_correction.py`,
`tests/integration/db/test_level_correction_store.py` and the grant-matrix and operator-role tests.

### Level-correction seam (level-correction Stage 2, M6a; nothing activated)

Every site that turns a measured stage into discharge (or back) takes an explicit optional
`correction` argument, default `None` = no record: `services/rating_derived.py::derive_rating_sample`,
`services/provisional_discharge.py::convert_reference_discharge` (and the protected writer
`store/provisional_discharge_store.py::store_provisional_discharge`), `services/station_rating.py::derive_discharge`
(offline; `effective_offset_m` gives it the live offset frame) and the inverse
`api/forecast_peak_comparison.py::_convert_peak`. The shared step is
`services/level_correction_apply.py::correct_frame_level` (frame stage = raw + effective offset, then the record
that covers the measurement instant). NO live path passes a record until M6b: with `None`, or a record that does
not cover the instant, rows and fingerprints are byte-identical to before (pinned in
`tests/unit/services/test_level_correction_seam.py`, computed on the pre-seam code). Do not add a conversion
site without classifying it in `tests/unit/test_level_correction_conversion_sites.py` (AST scan keyed by
file and function; corrected sites must have a `correction` parameter).

Lineage lives in the evidence JSON, not in a column. A site that applied a record adds ONE top-level key
`level_correction` to the derived-discharge evidence (`rating_derived_discharge.content`) or to the protected
provisional row's `content` (both bound by the content digest/fingerprint): record id, method, numeric
parameters, validity, and `effective_offset_m`. It carries no free text or names
(`types/level_correction.py::FrozenLevelCorrection`). The frozen state is what the peak inverse must read
(`services/level_correction_apply.py::frozen_correction_from_content`); ending or changing the live record later
cannot change it. Migration 0108 teaches three protected functions the key, all through ONE stored-row validation,
`public.level_correction_validate(...)` (exactly the 11 fields, or 12 for `linear_time` which adds `offset_end_m`, also in the raw text; float8 and bounds; slope 0 or at
least 1e-12; pivot/range within 1e6 m; embedded rating validity equal to the stored curve at insert; linear needs pivot and range; `linear_time` needs slope 0, no pivot or range, a `valid_to` and `offset_end_m` within +-4 (+-1 until 0113); validity and the embedded rating both cover the measurement instant; station;
effective offset equal to the bound reference): the insert guard `native_rating_capture_guard()`, the SECURITY DEFINER
reader `forecast_rating_input_history(uuid)` (every sample, also rejected ones; then recomputes the corrected level
through `level_correction_apply(float8, jsonb, timestamptz)` (migration 0110 added the instant for the time-linear method); vocabulary gains `correction_rating_gap`) and the 0073 provisional
trigger `provisional_discharge_insert()` (same validation, and the corrected level is range-checked). The two helpers
have no PUBLIC EXECUTE (worker only; `docker/bootstrap-roles.sql` re-narrows after a restore). `station_rating_history(...)`
(0085) is NOT patched: it never reads the level and projects `correction_rating_gap` as `conversion_rejected`; shape is
enforced at insert and by the 0095 reader. 0108 patches stored function bodies in place (like 0106), so SECURITY DEFINER,
`search_path`, `TimeZone`, owner and grants are untouched; the upgrade locks both evidence tables and refuses over
rows that already carry the key; the downgrade locks them, restores the exact bodies, drops the helpers and refuses
while any evidence carries the key. Open for M6b:
the live peak reader reads config bindings, not frozen evidence, so M6b must route the frozen record to
`_convert_peak` and call the expiry gate. Inside the seam, a record that covers the instant on an expired or not
yet started rating is a gap at every site (`RatingGapError`; native derive stores the rejection
`correction_rating_gap`; offline derive counts `skipped_gap`), a record or curve of another station is a `ValueError`,
and a frozen record is applied only in the offset frame it was frozen in. The peak INVERSE is not under the gap rule
(it keeps `rating_expired_at_peak`; M6b decides). The key has 11 fields (it includes `station_id`).
`services/rating_derived.py::select_rating_for_corrected_level` and
`services/level_correction_apply.py::check_stacks_on_proof_offset` (pure activation check, finite offset) are for
M6b. Verify `tests/integration/store/test_level_correction_evidence.py`,
`tests/integration/db/test_migration_0108_level_correction_evidence.py`, the role-bootstrap and
forecast-rating-history role tests.

### Gauge link and zero points (gauge-link plan M1 read side; M2a operator command)

Migration 0109 adds `gauge_locations` (one per station; composite FK `(station_id, tenant_id)` to
`stations`) and `gauge_zero_points` (one row per `automatic`/`manual` gauge: zero point, `assumed`/`confirmed`
status, `feed_offset_m` on the automatic row only, `|offset| <= 1`). The SQL backfill is idempotent: a location for
every station with a datum or any manual reading; the automatic row copies `stations.water_level_datum_masl`
(`assumed`, offset NULL); the manual row copies it too and is `confirmed` only with at least one current reading and
every current label `confirmed_same_as_rating`. The tables are NOT protected storage (elevations and labels only), so
the bootstrap blanket SELECT gives `sapphire_api` and `sapphire_worker` read access; PUBLIC is revoked and NOBODY
holds a write grant except the operator command (M2a, below); there is no route and no writer role other than the operator. The only
reader is `store/gauge_link_store.py` (Protocol `protocols/gauge_link.py`), used by the diagnosis field `gauge_link`
(null without a location). Must not change: QC datum, rating conversion, suggestion, diagnosis provisional/assumption
text, forecasting, training; the station column stays the rating datum. Verify
`tests/integration/db/test_migration_0109_gauge_link.py`, `tests/integration/api/test_level_correction_diagnosis.py`
and the drift test for `docs/api/level-correction-openapi.json`.

M2a (migration 0111, `cli/gauge_zero_points.py` `set` over `services/gauge_zero_points.py` and
`PgGaugeLinkWriter` in `store/gauge_link_store.py`, Protocol `GaugeLinkWriter`): the operator sets or confirms a
zero point or the feed offset (dry run unless `--apply`, one SYSTEM `gauge_zero_point_set` audit row with old and new
values and the operator handle; the row is inserted when none exists for that kind, otherwise updated; a missing
location is created). Grants (`docker/bootstrap-roles.sql`, inside the `operator_guard_ok` gate, `to_regclass` and
guard-function guarded): `SELECT, INSERT` on both tables, table `UPDATE` on `gauge_zero_points` only; no DELETE,
TRUNCATE or UPDATE on `gauge_locations`. Guard triggers (`WHEN (session_user = 'sapphire_operator')`): insert and
update on both tables refuse a station outside tenant `chwrr`; an update may not change `id`, `location_id`,
`gauge_kind` (zero points) or `id`, `station_id`, `tenant_id` (locations); `BEFORE TRUNCATE` via the shared
`operator_guard_truncate`. The bootstrap count is 10 + 3 + 3 + 4 + 6 (the six gauge guards are expected while
`operator_guard_gauge_zero_point_row()` exists, so a downgrade of 0111 does not leave the unguarded tables expected to
carry guards; the gauge rows are counted only while that function exists, so a surviving gauge TRUNCATE guard cannot offset a missing older one). The 0111 downgrade revokes the operator's gauge-table grants before dropping the guards. The command takes a station advisory lock (namespace `0x475A5054`) before reading the row it merges into. Rules: `confirmed` needs a zero point; the feed offset is for `--kind automatic` only and `|x| <= 1.0`;
confirming an automatic zero point that differs from `stations.water_level_datum_masl` (or a station without a datum)
needs `--note` (an offset-only update does not). M2b (read use, preview only): `services/gauge_link_datum.py` is the one rule home. The diagnosis adds a
CONFIRMED automatic row's non-null `feed_offset_m` to the automatic series (rating-frame stage = stored stage + offset,
the same frame as `forecast_peak_comparison`: level = frame level - effective offset) before pairing and the discharge
comparison, and then drops `feed_offset_assumed_zero`, the `provisional` flags and the offset caveat in the
`binding_not_read` gap; an `assumed` row or a null offset leaves the output byte-identical. `build_suggestion` reads the
link and raises `mixed_manual_datums` only for an unexplained difference (`zero_points_unexplained`: both zero points
known, differ by more than 1 cm, and the manual row `assumed` or the automatic row not confirmed or without an offset);
M3 reuses that helper for `datum_state`. Verify `tests/unit/services/test_gauge_link_datum.py`,
`tests/unit/api/test_level_correction_feed_offset.py` and the diagnosis/suggestion integration tests.
Must not change: forecasts, training, `check_stacks_on_proof_offset`, the board and the overview API (M3), QC datum,
rating conversion, `check_stacks_on_proof_offset` (not wired). Verify `tests/unit/services/test_gauge_zero_points.py`,
`tests/unit/cli/test_gauge_zero_points.py`, `tests/integration/db/test_gauge_zero_point_operator.py`,
`tests/integration/db/test_migration_0111_gauge_zero_point_guard.py`, `test_operator_grant_matrix.py` and
`test_operator_role.py` (guard counts 26 triggers, 8 functions).

### Bounded skill windows and grid persistence

Migration0100, `types/skill_evaluation.py` and `store/skill_period_codec.py` retain
window/reference/purpose/knowledge identity. Full native reference intervals decide
membership; no issue-date split. `latest_generation_predicate` preserves legacy
null contexts and excludes explicit bounded cohorts by default, including ordinary
skill gates/weights. Catalogue opt-in and scalar/diagram keys are reviewer-scoped;
only bounded selection admits unassigned evaluation models. Preserve all three
readers and denied-station tests, natural indexes, atomic generations and downgrade
refusal. API contract3.18 and operations/nepal-skill-evaluation.md describe usage.

`persistence_daily_grid` is FI-compliant, with ten daily 18:00 START periods. Adapter
output-horizon configuration supports past-only models without future placeholders.
Default discovery excludes it. Artifact import, hindcast resolution and the
explicit Nepal persistence invocation opt in. The latter uses scoped native
rating inputs and declared-period lineage with a null weather cycle. Keep it
out of group weather preparation, alerts, combination and automatic onboarding.
The historical comparison pairs completed issues and freezes one qualified
reference snapshot before publishing both bounded generations. It accepts matching
ten-period and historical fifteen-period pairs. Test the −6-hour straddling period
separately from the nine future bins, source availability, reuse of v1 artifacts
and default discovery isolation.

### Station model priority projection

`api/routes/api_stations.py::get_station` reads direct assignments and same-tenant
group assignments through the existing stores. Preserve inactive rows and cadence;
lower active priority sorts first in clients. Scope the station before memberships,
reject mismatched tenant/membership/assignment identity without exposing metadata.
Tests: `tests/unit/api/test_api_stations.py::TestGetStation`. This read-only inventory
does not change station/group forecast execution or live priority configuration.

### Provisional hindcast and skill evidence

Native evaluation reuses `services/provisional_hindcast.py` with the existing
rating reader/aggregation; `types/provisional_hindcast.py` retains source and
conversion clocks separately. Touch `flows/run_hindcast.py`, hindcast purpose
selectors, skill reference lookup and generation manifests together. Preserve
ordinary defaults, strict-as-of conversion gating, exact native capture identity,
and API station/artifact authorization. See
[operator parameters](operations/nepal-skill-evaluation.md#provisional-native-evaluation).

### Forecast detail page level labels (plan 2026-12-19 M7)

`api/routes/forecasts.py::forecast_detail` passes the same `ForecastLevelReader` block as the JSON API to `api/templates/forecasts/detail.html` (partial `_level_section.html`): one notice, a three-way level/discharge/both control, per-value text badges. With no block the page is byte-identical (golden `tests/unit/api/golden/forecast_detail_no_level.html`). Re-run `tests/unit/api/test_forecast_detail_level_labels.py` and `tests/integration/api/test_dashboard_forecasts.py`. M6-lite follow-up (page only, JSON contract unchanged): with the block present, two side-by-side panels in `_level_section.html`, "Old peak comparison (config table, now)" (`ForecastPeakReader` via `peak_block`, same bindings as the level reader, unchanged comparison) and "New thresholds (table at issue, sensor scale)" (`level_forecast.thresholds`, both scales, per-quantile results, visible `THRESHOLDS DISAGREE` flag, `thresholds_notice`); per-value `paired_range` badges (`not_evaluated` is neutral text, never styled as inside); amber "correction ambiguous" note. Mode off stays byte-identical to the golden file.
