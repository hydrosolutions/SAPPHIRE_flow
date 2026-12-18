# v0 Scope and Simplifications

> **Read this before implementing anything.** This document defines what v0 implements and how it
> differs from the full architecture in `architecture-context.md`. Implementation agents read this
> first, then `architecture-context.md` for details on specific flows.

## Guiding principles

- v0 = Swiss public data, up to ~170 stations (LINDAS-available BAFU gauges), single VM, 1-2 users. Architecture supports scaling to ~1000 stations across deployments. **Resolved (Plan 175 D5 -> Plan 186, `docs/decisions/bafu-lindas-rate-limit.md`):** the operational ingest's per-station LINDAS polling did NOT scale to that ceiling — LINDAS's measured burst limit is 3 requests, so one-request-per-station-per-poll was structurally impossible past a handful of stations. Plan 186 replaced it with one whole-graph SPARQL query per ingest run (the same approach the quarantined Plan 136 archive collector already used, sharing only the query text/a non-raising key helper — see D2), filtered locally to onboarded stations. Ingest cost is now flat in station count.
- As fast as possible: aggressive performance optimization on the forecast cycle
- Research-friendly: easy to add models, run experiments, export data. v0 includes multi-parameter forecasting experiments — river stations forecast discharge, lake stations (33 in CAMELS-CH) forecast water_level. This validates the multi-target pipeline (§A13) before Nepal v1 deployment, which requires both discharge and water_level stage.
- Professional enough for hydromet handover (clean types, documented APIs, reproducible results)
- `architecture-context.md` stays as the v1 north star — don't implement v1 complexity in v0

---

## Flows: what v0 implements

| Priority | Flow | v0 scope |
|----------|------|----------|
| 1 | **Flow 5/5w** — Station onboarding | Simplified bootstrap script (see A4 below). TOML import, historical obs, QC, baselines, model assignments. No dashboard, no progress tracking. |
| 2 | **Flow 2** — Observation ingest + QC | Stage 1 QC only. No rating curves (BAFU provides Q directly). Alerting steps optional (`enable_observation_alerts`). |
| 3 | **Flow 6 → 7 → 8** — Train → hindcast → skill | Auto-promote (no approval gate). Full skill metric suite (CRPS, CRPSss, BSS, POD/FAR/CSI, peak timing, NSE, KGE, PBIAS, MAE, diagrams). **Every `skill_scores` row at `computation_version < 2` is invalid** (P2, the observation join, ran unresampled for every model regardless of parameter) — this is a version cutoff, not the 2026-09-01 plan date: the in-flight mac-mini test run kept producing `computation_version = 1` scores past that date while the fix sat unmerged. **Only the `hindcast_forecasts` rows produced by `linear_regression_daily` and `nwp_regression`** predate the P1 lookback-resampling fix and are invalid on that count (a weather-only or no-`past_targets` model, e.g. `nwp_rainfall_runoff`/`climatology_fallback`, was never affected by P1; `persistence_fallback` has a smaller, related error — see the plan). `evaluate_skill_gate` only ever considers the highest `computation_version` among CURRENT rows, so a stale v1 score can no longer decide model promotion even before D3's mark-and-recompute runs. See `docs/decisions/plan-228-hindcast-skill-resampling.md`. |
| 3 | **Flow 13** — Model onboarding | Implemented as `onboard_model_flow` in code. Register + validate + smoke test + train + hindcast + skill gate + auto-promote. Sample model (LinearRegressionDaily). No approval gate (auto-promote). Reuses services from Flows 6/7/8 directly (does NOT call `train_models` flow — composes the underlying service layer to interpose the skill gate). **External-artifact import (Plan 157 T3)** is a SEPARATE, standalone `import-model-artifact` deployment (`flows/import_model_artifact.py`) for an artifact SAP3 did not train — it never enters Flow 13's train/hindcast/skill-gate path and records external provenance (`model_artifact_provenance`) instead. |
| 4 | **Flow 1** — Forecast cycle | Gridded NWP (ICON-CH2-EPS) via STAC API; steps 1.2–1.4 active from v0 onwards. Steps 1.5 (NWP post-process) and 1.9 (forecast post-process) are pass-through throughout v0. Step 1.10 (forecast QC) is active throughout v0. Alerting (1.12-1.14) controlled by `enable_forecast_alerts` (default `false`). |
| — | **API** | FastAPI with basic CRUD for stations, observations, forecasts, alerts. No auth. Health endpoint. |
| — | **Flow 12B** — Manual CSV import | Branch B only (validate CSV, ingest with `source = 'manual_import'`, run QC). Branches A (rating curve reprocessing) and C (QC re-evaluation) deferred. |

### Deferred beyond v0

| Flow | Earliest | Why |
|------|----------|-----|
| Flow 3 — Forecast review | v1 | No dashboard |
| Flow 4 — Pipeline monitoring | v0c or v1 | **→ DECISION (plan 013, amended by Plan 100)**: Manual supervision suffices at Swiss v0 scale (~170 stations). Health endpoint (`/api/v1/health`) does lightweight live checks (DB ping, Prefect heartbeat) independently — does not require Flow 4. Plan 100 adds a minimal `/api/v1/health/detail` read endpoint and dashboard page for any `pipeline_health` records written by forecast resilience checks before full Flow 4 exists. **Plan 116** adds one such resilience check ahead of full Flow 4: `PipelineCheckType.FORECAST_FRESHNESS`, a v0 CYCLE-LEVEL contract — a forecast cycle that persists zero forecasts (in `forecast_values`) emits a CRITICAL record (`detail={"forecasts_stored": int}`, `subject="forecast_cycle"`), OK otherwise. **Plan 223** adds an optional `detail.reason` — present only on an NWP-fetch-abort CRITICAL record, a short sanitised code (never a raw exception) naming the cause, e.g. `"nwp_file_count_exceeded: 501 > 500"` — rendered by the watchdog's Slack alert when present. A fatal mid-cycle group `store_forecast` failure (Plan 116 fixer round) also forces CRITICAL even when `forecasts_stored > 0` — some forecasts stored before the cycle crashed, but the cycle did not complete normally, so it must not read as healthy — immediately before the exception re-propagates out of the flow. Backfill/replay runs (explicit `cycle_time`) emit none. This answers only "did the cycle produce ANYTHING" — the per-(station, model, parameter) coverage ledger `docs/architecture-context.md`'s `forecast_freshness` detail schema still names as the v1-vision target shape is EXPLICITLY DEFERRED (a coverage ledger of that shape drew blockers across two independent reviews on the Plan 158 branch; a separate, later decision), not built by Plan 116. |
| Flow 9 — Model retraining (comparison) | v1 | Only initial training needed |
| Flow 10 — Skill recomputation (broad) | v1 | Flow 8 (narrow) covers v0 |
| Flow 11 — NWP gap recovery | v0c or v1 | Gaps accepted and logged |
| Flow 12 — Observation reprocessing | Branch B ad-hoc only | Branch A (rating curves) requires v1 |
| NWP lateness fallback | v1 | Manual monitoring suffices for initial v0 deployment; **high priority** — revisit before production scaling. Three-stage strategy (wait → fallback cycle → skip) is the target design. |
| Flow 13 approval gate | v1 | Auto-promote sufficient for v0; PENDING_APPROVAL + human review added in v1 |

---

## A. Simplifications

### A1. No table partitioning

**Full design**: 4 tables partitioned (observations yearly, forecast_values monthly, hindcast_values monthly, weather_forecasts monthly) with pg_partman, pg_cron, dead letter queue, DLQ drain task.

**v0**: Plain unpartitioned tables. **→ DECISION (plan 013)**: At the Swiss v0 ceiling of ~170 stations with 1 forecast parameter/station and 4 cycles/day, forecast_values grows at ~0.1 GB/day raw (~0.2–0.4 GB/day with PostgreSQL overhead). At the architectural ceiling of ~1000 stations across deployments: ~0.6 GB/day raw (~1.2–2.4 GB/day with overhead) for 120-step hourly models (v0b+); ~25 MB/day raw (~50–100 MB/day with overhead) for v0a 5-step daily models, producing ~3.7B forecast_values rows/year (assuming 120-step hourly models; v0a daily models: ~153M rows/year). Partitioning deferral remains defensible for Swiss v0 (~170 stations); revisit when a deployment exceeds ~300 stations or when cumulative forecast_values exceeds ~500M rows. Migration to partitioned tables is a one-time operation but no longer on "small data" at the 1000-station ceiling.

**Removes**: pg_partman, pg_cron extension, `dead_letter_queue` table, `drain_dlq` Prefect task, `PartitionMissingError` handling, all DLQ-related logic in stores.

### A2. No tiered data retention

**Full design**: Hot (PostgreSQL) → cold (Parquet) → delete at max_retention_days. Cold storage layout, archival task, hot/cold dispatch in stores, Parquet schema versioning.

**v0**: Everything stays in PostgreSQL. No cold storage, no archival task, no Parquet export. **→ DECISION (plan 013)**: At ~170 Swiss stations, daily storage growth is ~0.2–0.4 GB/day; the 548-day hot window (architecture-context.md line 2595) accumulates ~0.11–0.22 TB — well within a 1 TB SSD. At the ~1000-station architectural ceiling: 1.2–2.4 GB/day, accumulating ~0.64–1.28 TB in the hot window. Retention deferral is defensible for Swiss v0; revisit when total DB size approaches 500 GB. **Exception**: Resolved `alerts` rows are deleted on a schedule (default 90 days) to prevent unbounded growth — these have no analytical value and no cold-storage path.

**Removes**: `archive_cold_data` flow, cold storage directory layout, Parquet read/write in stores, hot/cold dispatch logic, schema version metadata.

### A3. No PgBouncer

**Full design**: PgBouncer in transaction mode, separate `DATABASE_URL_DIRECT` for migrations.

**v0**: Direct PostgreSQL connections. One API process + two Prefect workers (general `default` + dedicated `ingest`, Plan 098). Use asyncpg's built-in pool or SQLAlchemy's pool. **→ DECISION (plan 013)**: PgBouncer deferral remains safe for v0. At ~1000 stations with sub-daily ingest, connection pressure increases (particularly GridExtractor subflow concurrency), but asyncpg's built-in pool with 5-10 connections is sufficient. Revisit if connection pool exhaustion is observed or if multiple worker processes are introduced. **Plan 098 evaluation**: introducing the second (`ingest`) worker literally trips the "multiple worker processes" trigger, so it was evaluated — PgBouncer deferral **remains safe**. The ingest worker adds only a small SPARQL-fetch + PG-write footprint (~5-10 connections), well below connection-exhaustion on the single Postgres, so no PgBouncer is required in v0 despite the second worker.

**Removes**: PgBouncer container, dual connection string config, transaction-mode gotchas.

### A4. Simplified station onboarding

**Full design**: Flow 5 is a 12-step Prefect flow with 7 phases, progress tracking, failure handling per station, model readiness branches (A/B/C/D).

**v0**: A Python script (or simple Prefect flow) that:
1. Reads TOML with station definitions (v0 defaults: `network = "bafu"`, `ownership = "own"`)
2. Inserts stations, basins (with `network`), weather source mappings
3. Imports historical observations (bulk CSV/API)
4. Runs QC (reuses same QC service)
5. Computes climatology quantiles (CRPSss reference), persistence baseline, and flow regime boundaries (Q50/Q90)
6. Configures model assignments (**Prerequisite**: Model types must be onboarded via Flow 13 before they can be assigned to stations in this step.)
7. Triggers training (Flow 6 → 7 → 8). Station remains in `onboarding` status.
8. Marks new non-weather stations `operational` only after an active
   `climatology_fallback` floor artifact exists; weather stations still become
   operational after QC

Training is triggered as part of onboarding (step 7), not as a separate workflow. No onboarding dashboard, no progress tracking, no model readiness branches.

Plan 100 tightens the fallback floor without adding station schema: existing stations
that lack an active `climatology_fallback` artifact remain in their current station
status but the API/dashboard derives a `no_floor` badge at query time. New onboarding
uses the active climatology floor as the operational floor gate in the implementation
slice that owns onboarding.

For `station_kind = 'weather'` stations (Flow 5w), steps 5–8 are skipped — weather stations provide forcing data, not forecasts. They become `operational` after QC (step 4).

**v0a** skips catchment attribute fetching (step 5.2) — the initial linear regression model does not require static attributes. **v0b** adds catchment attribute fetching when ML models with `data_requirements.static_features` are introduced.

### A5. Full skill metrics (keep as designed)

Implement the full skill metric suite: CRPS, CRPSss (climatology + persistence baselines), BSS per danger level, POD/FAR/CSI, peak timing error, NSE, KGE, PBIAS, MAE, sharpness (mean prediction interval width, mean ensemble range) — per lead time, per season, per flow regime. Plus reliability diagrams, ROC curves, rank histograms.

**Rationale**: Pure computation, high research value. CRPS and all metrics are implemented from scratch (~20 lines of numpy each) — `properscoring` is abandoned (last release 2015, numpy compatibility risk) and `xskillscore` adds a heavy xarray dependency. The effort is wiring, not algorithms.

### A6. Single Prefect work pool

**Full design**: Three work pools (ops, training, hindcast) with per-pool concurrency and resource limits.

**v0**: General `default` pool for all heavy flows. **→ DECISION (plan 013)**: Resource isolation remains unnecessary for v0. Training runs are infrequent and manual. At ~170 Swiss stations, training does not compete materially with the forecast cycle. Operational note: avoid running `train_models` concurrently with `run_forecast_cycle` on resource-constrained VMs. Pool separation (three-pool topology) is warranted when training becomes scheduled/frequent or when a deployment exceeds ~500 stations.

**Plan 098 addition (v0b)**: v0 also runs a second `ingest` pool served by a dedicated `prefect-worker-ingest` container, purely to isolate the `*/5` observation ingest from the shared `default` pool. This is an obs-feed-isolation measure, not a change to the general-worker model. **Plan 176 addition**: `collect-bafu-observations` also routes to `ingest` — insurance against a cadence regression rather than a repair, since T0 measured pickup latency at ≤3 s even on `default` (see `docs/plans/archive/176-lindas-archive-completeness.md` § Execution isolation). Every other flow (including `ingest-weather-history`) stays on `default`. The three-pool ops/training/hindcast topology remains a v1 concern.

### A7. Simplified model artifact lifecycle

**Full design**: 5 statuses (training → pending_approval → active → superseded → rejected), approval gate.

**v0**: The PostgreSQL enum and Python `ModelArtifactStatus` define all 5 values (`training`, `pending_approval`, `active`, `superseded`, `rejected`) for forward compatibility — `ALTER TYPE ... ADD VALUE` cannot run inside a transaction, so adding values later is painful. v0 wires only 3 transition paths: `training` → `active` (auto-promote after skill gate), `active` → `superseded` (replaced by newer artifact), and `training` stays on gate rejection. The `pending_approval` and `rejected` statuses are defined but not reachable in v0.

Flow 13 (model onboarding) uses the same auto-promote path: `training` → `active`. The approval gate (skill comparison, human review, `pending_approval` → `active`/`rejected` transitions) is a v1 addition. Flow 13 adds a skill gate evaluation step that in v0 does not block promotion by default (`skill_gate_thresholds = {}`); configuring thresholds activates blocking (gate rejection leaves artifact in `training` status).

**Worst-across-strata aggregation**: The skill gate evaluates the worst score across all strata (lead time × season × flow regime) against each threshold. "Worst" is direction-aware: `min(scores)` for `higher_is_better` metrics (e.g. CRPSS, NSE — higher is better, so the minimum is the worst), and `max(scores)` for `lower_is_better` metrics (e.g. CRPS, RMSE — lower is better, so the maximum is the worst). A model must meet the threshold in every stratum to pass. Strata with fewer than `min_skill_samples` forecast-observation pairs are excluded before aggregation to prevent noisy low-sample strata from producing spurious rejections.

**`SKIPPED_INSUFFICIENT_EVAL`**: If **zero** strata survive the `min_skill_samples` filter (i.e. no stratum has enough pairs to be evaluated), the unit outcome is `SKIPPED_INSUFFICIENT_EVAL` rather than `GATE_REJECTED`. This distinguishes "model failed quality bar" from "insufficient observation data to evaluate the model." `GATE_REJECTED` is reserved for cases where scores exist but fall below thresholds.

**v0 model inventory**: The following model types are active or planned in v0:

| Model | Type | Priority | Phase |
|-------|------|----------|-------|
| `LinearRegressionDaily` | `StationForecastModel` | 0 | v0a |
| ML model (ForecastInterface-wrapped) | `StationForecastModel` or `GroupForecastModel` | 1 | v0b |
| Conceptual (HBV, etc.) | `StationForecastModel` | 2 | v1 |
| `ClimatologyFallbackModel` | `StationForecastModel` | 90 | v0 |
| `PersistenceFallbackModel` | `StationForecastModel` | 99 | v0 |

`ClimatologyFallbackModel` and `PersistenceFallbackModel` are real `StationForecastModel` implementations — they train, predict, pass QC, and accumulate skill. They are assigned to all stations as guaranteed last-resort fallbacks. Plan 100 makes fallback membership a categorical `ModelTier` fact (`skill` or `fallback`) derived from the model ID, not from mutable assignment priority. Fallback-tier models are excluded from multi-model combination (§A8e); assignment priority remains the run-order/tie-break value within the tier.

### A8. No notification system

**Full design**: 3 channels (email, SMS, webhook), routing config, recipient management, retry sweep.

**v0**: Alerts logged to alerts table. Visible via API. No notification dispatch.

### A8a. Alert thresholds: ABOVE direction only

**Full design**: `ThresholdDirection.ABOVE` (flood) and `BELOW` (low-flow/drought). Direction is a field on `DangerLevelDefinition`.

**v0**: All danger levels use `ABOVE` (flood alerting). `BELOW` is supported by the type system but not exercised.

### A8b. Threshold checking on raw forecasts only

**Full design**: Configurable — check on raw forecasts, published forecasts, or both (see architecture-context.md).

**v0**: Raw only. Flow 3 (forecast review) is deferred, so no `reviewed`→`published` transition exists. All forecasts stay `raw`. Threshold checks (1.12-1.14) run immediately after model output, when enabled via `enable_forecast_alerts`.

### A8c. Per-source alert enablement

**Full design**: All alert sources active by default.

**v0**: Three independent flags in `DeploymentConfig`, all default `false`:
- `enable_forecast_alerts` — gates Flow 1 Phase C (steps 1.12–1.14)
- `enable_observation_alerts` — gates Flow 2 steps 2.8–2.10
- `enable_pipeline_alerts` — gates Flow 4 steps 4.6–4.7

Rationale: per-source flags allow incremental activation during testing — pipeline alerts first (ops team, low risk), then observation alerts (simple value-vs-threshold), then forecast alerts (probability-based, needs hysteresis tuning). Aligns with the three `AlertSource` enum values (`forecast`, `observation`, `pipeline`).

### A8d. Multi-model alert strategy

**Full design**: Four strategies (primary, pooled, bma, consensus) selectable per deployment via `alert_model_strategy` config. BMA is the recommended default for mature multi-model deployments. Cascading fallback: bma → pooled → primary.

**v0**: `alert_model_strategy` config field exists with default `primary`. The strategy enum, config field, convergence structure, and type traceability (`model_ids` on `ExceedanceResult` and `Alert`) are implemented from day one. Only `PrimaryModelStrategy` is exercised at runtime.

**v0b**: `pooled` strategy implemented when second model is onboarded per station. Deployers with multiple models per station switch config to `pooled`.

**v1**: `bma` strategy implemented with weight training pipeline (linked to Flow 8/10 skill recomputation). Deployers switch config to `bma` once weights are trained. `consensus` strategy implemented if stakeholder demand exists.

### A8e. Multi-model forecast combination strategy

**Full design**: A `forecast_combination_strategy` config field (reusing the `ModelCombinationStrategy` enum, independent from `alert_model_strategy`) controls whether a blended combined forecast is stored alongside individual model forecasts. The four strategies mirror the alert enum: `PRIMARY` (no combination), `POOLED` (grand ensemble), `BMA` (skill-weighted), `CONSENSUS` (vote-based). Combined forecasts are stored in the same `forecasts` table with sentinel `model_id` values (`_pooled`, `_bma`, `_consensus`) and discriminator columns (`combination_strategy`, `source_model_ids`). Combined skill is computed via step S.4b using the same verification metrics as individual models.

**v0**: `forecast_combination_strategy` config field exists with default `PRIMARY`. No combination step runs. Schema columns for `combination_strategy` and `source_model_ids` exist to support future migration.

**v0b**: `POOLED` strategy implemented (Plan 026). Step 1.8b is active when `forecast_combination_strategy = POOLED`. `run_all_station_forecasts()` runs every assigned model and returns a `MultiModelForecastResult`; its `combinable_results` property excludes models whose categorical `ModelTier` is `fallback`. `build_combined_forecasts()` constructs the pooled ensemble and stores it with `combination_strategy="pooled"`, `source_model_ids`, sentinel `model_id = "_pooled"`, and `model_artifact_id = NULL`. DB migration added `combination_strategy` (TEXT NULL) and `source_model_ids` (JSONB NULL) columns to `forecasts`; `model_artifact_id` is now nullable on `forecasts`, `skill_scores`, and `skill_diagrams`. Sentinel rows `_pooled`, `_bma`, `_consensus` inserted into `models` table with `artifact_scope = 'virtual'`. `ArtifactScope` enum gains `VIRTUAL` value. Combined skill computed via step S.4b using `compute_combined_skill()` and stored with `model_artifact_id = NULL`. The API/dashboard exposes sentinel IDs and renders `model_tier` badges for forecast and assignment surfaces.

**v0c**: `BMA` strategy implemented (Plan 026, Tasks 9–11). `compute_bma_weights()` derives per-model weights from skill scores via inverse-CRPS normalization. `combine_ensembles_bma()` samples 100 members weight-proportionally. Cross-validated skill is computed by `compute_bma_skill_cross_validated()`: splits hindcast period in half, trains on each half, evaluates on the other, averages results. BMA weights are ephemeral (not stored). `build_combined_forecasts()` accepts an optional `weights` parameter and falls back to `POOLED` when weights are unavailable.

**v1**: `CONSENSUS` strategy implemented if stakeholder demand exists. Flow 3 (forecast review UI) integration for combined forecast display.

### A9. No forecast adjustments

**Full design**: forecast_adjustments table with 4 adjustment types, audit trail, envelope operations.

**v0**: Deferred entirely. No dashboard = no forecaster adjustments. Table schema can exist but no service logic needed.

### A10. Simple backup

**Full design**: restic with encryption, 7/4/12 retention, monthly automated restore rehearsal, 12-step recovery.

**v0**: `pg_dump` to local disk (cron or Prefect task). No restic, no encrypted backup chain, no restore rehearsal. Document a manual restore procedure.

### A11. Gridded NWP with basin-average extraction

**Full design**: `WeatherForecastSource` returns either `GriddedForecast` (raw NWP grid) or `dict[StationId, WeatherForecastResult]` (pre-extracted). Gridded sources go through `GridExtractor` for bulk spatial extraction (steps 1.2–1.4).

**v0**: Use ICON-CH2-EPS gridded NWP (GRIB2 via STAC API) with `GridExtractor` for basin-average extraction. Steps 1.2 (grid archive), 1.3 (spatial extraction), and 1.4 (extraction archive) are active from v0 onwards. This is consistent with training forcing (CAMELS-CH basin-averaged gridded data — see §A12): both training and operational inference use basin-averaged spatial representation. The `eccodes`/`cfgrib` libraries ship pre-built wheels. `numcodecs>=0.16.1` is also required for its linux/arm64 wheel; earlier versions fall back to sdist. `exactextract` publishes no linux/arm64 wheel at any version, so on arm64 the Dockerfile builder stage installs `build-essential`, `cmake`, and `libgeos-dev` to compile the sdist — the runtime image copies only the compiled `.venv` and stays slim (see Plan 056 D3).

ICON-CH2-EPS is an **unstructured triangular mesh** (parsed dims `(valid_time, member, values)`, 283 876 cells, no `latitude`/`longitude` dims), so basin extraction uses the `MeshBasinExtractor` (Plan 087): per-cell coords ship as a static package asset (`sapphire_flow/data/icon_ch2_eps_grid.npz`, attached as `values`-dim coords in `convert_raw_dataset`), and each cell centre is assigned to a basin by point-in-polygon with an unweighted per-basin mean over the finite cells (NaN skipped) — **no regrid**. Plan 809: the means for all stations are computed together, not per station — a stations-by-cells 0/1 indicator matrix (scipy sparse) is applied to the grid one slab of valid_times at a time (default 8 steps, so memory does not grow with the forecast length), as a sum and a count of finite cells in float64. This replaced one lazy `.mean().values` per station and parameter, which re-decoded the whole GRIB forecast every time (about 1528 s of the 06 UTC cycle on 2026-12-18). Output is the same up to float noise (the old float32 accumulation differs from the float64 result by up to about 2e-4). The `[adapters.weather_forecast].grid_extractor` config flag (default `"mesh"`) selects it; `"exactextract"` retains the regular lat/lon raster path. Elevation-band extraction (the shipped `h`/orography coord) remains a Plan 047 (Nepal v1) follow-up.

The v0a/v0b distinction for NWP is collapsed by Plan 021. Remaining v0a/v0b references in this document are model-onboarding gates, not NWP-related.

**Compatibility**: Service and flow signatures accept `WeatherForecastResult` (the full union type) from day one. Only the adapter implementation changes between deployment targets (Swiss v0 vs Nepal v1).

### A11a. Future-snow (JSNOW) forecast forcing channel (Nepal v1, Recap Gateway)

**Full design**: a station's future-snow forcing (`swe`, `snow_depth`, `snowmelt`) is fetched, stored, and broadcast alongside the IFS ensemble exactly like precipitation/temperature — deterministic (`member_id=None`) rows broadcast across every real IFS member present in the batch.

**v0/Swiss**: not applicable — MeteoSwiss/ICON-CH2-EPS carries no snow-forecast channel; `SnowForecastSource` is a capability Protocol only the Recap Gateway adapter satisfies, so this is inert on Swiss deployments.

**Nepal v1 (Plan 145)**: `RecapGatewayForecastAdapter.fetch_snow_forecast` is wired into the Flow-1 Phase-A task (`_fetch_nwp_task`), capability-gated via `isinstance(adapter, SnowForecastSource)` — never a concrete-class import, so MeteoSwiss/replay/test doubles are unaffected. Station-level scoping is pre-computed by the flow (`_compute_required_snow`) from the ACTIVE station assignments' resolved models' own `future_dynamic_features`, intersected with `RECAP_VARIABLES`' `SNOW_CANONICAL_PARAMETERS` — a station with no snow-requiring active assignment triggers zero `snow.forecast` calls. The snow fetch rides the SAME resolved IFS cycle (`WeatherForecastResult.cycle_time` from the just-completed IFS fetch), never a second `resolve_latest_cycle` probe. A `(hru, canonical variable)` gap (Gateway `source_data_missing`/`subscription_not_found`) is contained inside `fetch_snow_forecast` — rows for other variables in the same HRU are preserved, and the gap is folded into the typed `SnowForecastFetchResult.unavailable` map, which surfaces as the `snow_unavailable` cycle outcome (DEGRADED health, never a cycle-wide `nwp_unavailable` abort). Post-fetch, `_reconcile_snow_coverage` (review fold-in) additionally compares what was REQUIRED against what actually arrived per bound station — catching a resolver-skipped required station (the resolver only fails loud when ALL stations are unmappable) and a successful-but-zero-row/partial response (no exception, empty `unavailable`) that neither of the above signals can see on its own; either gap also sets `snow_unavailable=True`. The `assemble_station_operational_inputs` `return None` trap on an empty future-NWP read is relaxed to log-and-continue with an empty `future_dynamic` frame, so the existing per-model `assess_future_coverage` gate — not this assembly guard — is what suppresses a snow-fed (or IFS-fed) model while a non-NWP fallback still forecasts. Snow units are SET as of Plan 219 (`hs` m->cm, `rof`/`swe` mm identity), replacing `convert=None`. **Units CONFIRMED by the snow modeller's own specification (2026-09-07):** every NetCDF variable carries CF metadata — `swe: mm`, `hs: m`, `rof: mm` — plus `cell_methods` (`time: point` for the SWE/depth STATES, `time: sum` for runoff, i.e. `rof` is the hourly increment and a daily total is the sum of 24). Our converters (`hs` m→cm ×100, `rof`/`swe` identity) and our aggregation (`swe`/`snow_depth` MEAN, `snowmelt` SUM) both match that spec. Time axes are UTC throughout. **Residual risk, narrowed:** the source files carry the units, but whether the Gateway's parquet extraction preserves that attribute end-to-end is not something we can see from our side — the modeller flagged the same. Our factors assume the Gateway serves the source units unchanged. A later factor change would still NOT correct rows already stored — the store ignores repeats and `value` is not part of the natural key. The antecedent/PAST snow channel (reanalysis-fed) is a separate, later plan (146).

### A11b. Antecedent (past) snow reanalysis channel (Nepal v1, Recap Gateway)

**Full design**: a station's antecedent/lookback snow forcing (`swe`, `snow_depth`, `snowmelt`) is fetched from the recap-Gateway JSNOW reanalysis endpoint by a **dedicated ingest flow/deployment** (`ingest-recap-reanalysis`, Plan 146 D1/D2), persisted to `HistoricalForcingStore` under the `ForcingSource.RECAP_SNOW_REANALYSIS` provenance tag (Plan 146 D3), and read-routed into `past_dynamic` for training/hindcast/live inference via the hybrid reanalysis chain (Plan 146 D4).

**v0/Swiss**: not applicable — the deployment registers the flow unconditionally, but on a Swiss deployment (no recap-reanalysis-bound stations, no `[adapters.recap_gateway]` section) it resolves zero in-scope stations every run and returns a benign no-op before ever touching Recap config — see docs/standards/orchestration.md § Rolling-window ingest flows.

**Nepal v1 (Plan 146)**: `RecapGatewayReanalysisAdapter.fetch_snow_reanalysis` (a NEW non-Protocol method, mirroring `fetch_snow_forecast`'s reasoning on the reanalysis side) fetches the FULL snow-variable ceiling (`swe`/`snow_depth`/`snowmelt`) for every in-scope recap-reanalysis HRU, unconditionally — the ingest flow is **model-agnostic**, with per-HRU *subscription* discovered at RUNTIME via `RecapSnowUnavailableError.code` (`subscription_not_found` = permanent/structural, excluded from WARNING; `source_data_missing` = transient, contributes to WARNING). No `ModelStore`/`StationGroupStore` injection, no requirement resolution. The ingest flow runs on a **fixed rolling window** (`window_days` default 21, no persisted watermark) with health measured by EFFECT via `HistoricalForcingStore.fetch_covered_days` per `(station_id, parameter)` — finer than the sibling's `fetch_latest_valid_time` because all three snow variables share ONE `source` literal. Read-side: `swe`/`snow_depth`/`snowmelt` are added as single-source chains (`RECAP_SNOW_REANALYSIS`) to the hybrid reader's `_PRIORITY_CHAINS` **and** `DEFAULT_PARAMETERS` — the latter is required, not optional, since every real construction-time caller (training/hindcast/live + six more) relies on the default scope. Snow units are SET as of Plan 219 (shared with A11a — the SAME converters, so this reanalysis path converts too) — 146 verifies the read-path PLUMBING with an injected test model; it does **not** itself onboard a real snow-fed FI model (canonical-schema expansion + unit resolution + onboarding feature-availability is an explicit Plan 139 dependency). Backfill for a newly-bound station is the SAME flow run with a wide `window_days` + an explicit `station_ids` subset (mechanism shipped by 146; depth-sufficiency/before-operational enforcement is a Plan 139/onboarding-flow follow-on).

### A12. ML lookback forcing: MeteoSwiss self-derived, basin-averaged gridded data (CAMELS-CH retired as the live source)

**Full design**: Configurable forcing source for ML model lookback windows — station observations, gridded reanalysis, or archived NWP (see architecture-context.md).

**v0a/early v0b (plan 021)**: Used basin-averaged forcing extracted from gridded data — CAMELS-CH for training, ICON-CH2-EPS (via GridExtractor) for operational inference. **→ DECISION (Plan 115b4 §5B/§5D/§5E, supersedes Plan 021's CAMELS-CH-for-training decision)**: past-dynamic (training/hindcast/live) forcing now resolves through the `hybrid` reader's per-parameter priority chain over **self-derived MeteoSwiss products on SAP3's own basin polygons** — `RhiresD → RprelimD` (precipitation), `TabsD` (temperature), `TminD`/`TmaxD` (temperature min/max), `SrelD` (relative sunshine duration) — with **no CAMELS-CH tier**. `DeploymentConfig.reanalysis_source` defaults to `"hybrid"`. CAMELS-CH is now a **validation reference + audit trail** (Plan 115b3) — its `historical_forcing` rows are retained and readable via a direct source-keyed fetch, and no live forecast/training/hindcast path reads it (the hybrid chain never wires a camels-ch tier). The `camels-ch` weather-source *binding* itself is retired (row deleted, migration `0033`) by Plan 115b5, as a SEPARATE, LATER release gated on Release A's staging deploy-gate — not in the same deploy as this flip. CAMELS-CH remains the v0 **runoff/discharge**, **static-attribute**, and **basin-polygon** source — only the *weather* (forcing) role moved. The forcing source is injected via adapter dependency, not hardcoded — `prepare_model_inputs()` and training data assembly accept a forcing source parameter (see §I2). **v1**: Switch to ERA5-Land via `WeatherReanalysisSource` Protocol for Nepal (Plan 183 §I2 has the first concrete implementation, `Era5LandReanalysisAdapter` — reading `sloth-dynamic` directly for v0 Swiss validation, not yet the Data-Gateway-mediated production Nepal path).

### A13. Generalized model input container

**Full design**: 4-slot data contract (past_targets, past_dynamic, future_dynamic, static) with ModelDataRequirements declaring per-slot feature needs. GroupModelInputs uses stacked DataFrames for batch ML inference.

**v0**: Implemented (plan 008). `GroupModelInputs` provides the stacked DataFrame container with `for_station()` slicing. Group hindcast stacks already separated `StationModelInputs` partitions directly; the legacy `stack_model_inputs()` helper retains its separate instant-split contract. `predict_batch()` accepts `GroupModelInputs` in the hindcast path and the operational Flow 1 GROUP path. past_dynamic and future_dynamic use the same reanalysis source in training/hindcast (future_dynamic filled from reanalysis as teacher forcing). Multi-target predictions supported from day one. v0 exercises this with discharge (river) and water_level (lake) forecasting — skill computation, store filtering, and training orchestration are all parameter-scoped.

**A14. ForecastInterface adapter**

**v0a**: Not needed — `LinearRegressionDaily` implements `StationForecastModel` directly.

**v0b**: Implemented (plan 076). The `ForecastInterfaceAdapter` bridges
`hydrosolutions/ForecastInterface` types to SAPPHIRE Flow internals — converting
`ModelOutput` → `ForecastEnsemble` on output, and `GroupModelInputs` /
`StationModelInputs` → FI `ModelInputs` on input. FI-compatible models are adapted at
discovery/onboarding via `adapt_if_fi`, checked by FI-specific onboarding gates
(unit match, supported spatial type, station-code resolvability, runtime `max_nan`,
and integration-time operational floors), and can run through the operational GROUP
path in Flow 1. External dependency: `forecastinterface==0.1.17`, guarded by the
adapter version check.

---

## B. Deferred schemas (don't create tables)

These are deferred in architecture-context.md. For v0, don't create their tables until needed — add via Alembic migrations when actually implemented:

| Item | Tables/types to skip |
|------|---------------------|
| Auth (v1) | `users`, `access_tokens`, `refresh_tokens`, UserRole — enforcement (access-token auth, DB roles, write-isolation call sites) deferred to v1. `audit_log` + `AuditEventType`/`AuditActorType` land early in v0 (Plan 147 Slice B) as an unused append-only substrate — see §C |
| Flow 3 — Forecast review | `forecast_adjustments`, AdjustmentType |
| Rating curves (v1) | `rating_curves`, `rating_curve_id` on observations, Stage 2 QC |
| Notification routing | `notification_routing`, `notification_recipients` |
| Bulletin generation | `bulletin/` module |
| Bikram Sambat calendar | Calendar enum, nepali-datetime dependency |
| Manual observation correction | Override columns on observations |
| Inferred thresholds | Flood frequency analysis service |
| Dead letter queue | `dead_letter_queue` table (no partitioning = no DLQ needed) |
| Foreign forecast tables (v1) | `foreign_forecasts`, `foreign_forecast_values` — types/protocols defined, DB tables deferred |

Calculated-station formulas and their component eligibility triggers are implemented under Plan 015; they are not deferred schemas.

**Rationale**: Empty "for later" tables add migration maintenance burden and clutter the schema.

---

## C. Database schema (v0 subset)

27 tables. No partitioning, no DLQ, no auth enforcement, no cold storage dispatch.
(`tenants` and `audit_log` land early as data-model/substrate foundations —
Plan 147 Slices A and B — ahead of auth enforcement itself; see the notes
below and §B.)

### Reference data
- `parameters` — as designed (canonical parameter names, units, aggregation methods). Seeded via Alembic migration with the 10 canonical parameters defined in `architecture-context.md`.
- `tenants` — as designed (Plan 147 Slice A); `tenant_id` FK added to `stations`, `station_groups`, `station_group_members` for write-path isolation. A single `DEFAULT_TENANT_ID` row is seeded; auth enforcement (access-token auth, DB roles, per-request tenant scoping) is deferred to v1.

### Core entities
- `stations` — as designed (without override columns); includes `network`, `ownership`, `wigos_id`, `gauging_status`, `water_level_datum_masl`, and `water_level_unit` columns; unique constraint is `(network, code)`; `forecast_targets` is JSONB nullable (NULL for weather stations; e.g. `["discharge"]` or `["discharge","water_level"]`). Water-level QC preserves raw absolute values and subtracts the station datum before relative-stage rules; if the datum is missing, datum-dependent rules are skipped until metadata is filled and baselines can be recomputed. ⛔ **Consequence for anyone adding `water_level` to `forecast_targets`:** exactly three forecast QC rules can REJECT a forecast — `negative_value`, `range_check` and `quantile_crossing` (`services/forecast_qc.py:39,61,224`). Two of them are the datum-dependent ones (`services/qc_datum.py:15-17`), and the third fires only on a QUANTILES-representation ensemble (`forecast_qc.py:209`). So at a station with **no datum on file, a member-ensemble water-level forecast can be passed or flagged suspect but never rejected.** Other rules still run, but ⛔ **a `QC_PASSED` verdict there means only that the APPLICABLE rules raised no flag — it does not establish physical plausibility**, because an ensemble with no remaining flags is explicitly assigned `QC_PASSED` (`services/run_station_forecast.py:134-136`). 'We quality-check water level' and 'we can reject an implausible water-level forecast' are different claims, and only the first holds there. No station forecasts water level today (all 148 target discharge alone, measured 2026-09-04), so this is latent; fill the datum before enabling the target.
- `basins` — as designed; includes `network` column; unique constraint is `(network, code)`
- `station_thresholds` — as designed; the store has no production writer for
  alert danger levels. This is separate from observation QC threshold overrides.
- `flow_regime_configs` — as designed

### Observations
- `observations` — as designed but **not partitioned**, drop `rating_curve_id` and `rating_curve_correction_version` columns (v1)

### Models
- `models` — as designed
- `station_groups` — as designed
- `station_group_members` — as designed
- `model_artifacts` — as designed; status enum has all 5 values (`training | pending_approval | active | superseded | rejected`) for forward compatibility, v0 wires 3 transition paths only (see §A7); includes `sha256_hash TEXT NOT NULL` column (OWASP A08 integrity control — see `security.md`)
- `model_assignments` — as designed. Plan 100 adds no station/model-assignment schema column for fallback visibility; API/dashboard `model_tier` badges are derived from model ID.
- `group_model_assignments` — as designed; records (`group_id`, `model_id`, `time_step`, `status`, `priority`, `created_at`); unique on `(group_id, model_id)`
- `model_states` — as designed
- `station_weather_sources` — as designed

### Forecasts
- `forecasts` — as designed; includes `qc_status` and `qc_flags` columns (migration 0012)
- `forecast_values` — as designed but **not partitioned**
- `forecast_qc_overrides` — per-station **forecast** QC threshold table; unique on
  `(station_id, rule_id, parameter, time_step_seconds)` (migration 0012). It is
  schema-only: every forecast QC call still supplies `qc_overrides=[]`.

### Hindcast
- `hindcast_forecasts` — as designed but **not partitioned**; includes `qc_status` and `qc_flags` columns (migration 0012)
- `hindcast_values` — as designed but **not partitioned**

### Weather archive
- `weather_forecasts` — as designed but **not partitioned**, drop gap recovery fields (`is_gap`, `gap_status`)
- `historical_forcing` — as designed; permanent retention (no cold-storage tiering in v0)

### Skill
- `skill_scores` — as designed
- `skill_diagrams` — as designed

### Operational support
- `alerts` — as designed, plus `model_ids` (JSONB, `[]` for observation/pipeline alerts) and `alert_model_strategy` (TEXT, NULL for observation/pipeline alerts) for forecast alert traceability (see §A8d). Keep `notified_at` as always-NULL.
- `pipeline_health` — as designed. Plan 100 exposes a minimal read endpoint and dashboard page for recent records.

### Auth substrate (unused pending v1 enforcement)
- `audit_log` — as designed (Plan 147 Slice B); append-only, enforced by a role-independent DB trigger rejecting UPDATE/DELETE/TRUNCATE for every role, including the table owner (defense-in-depth ahead of Slice D's scoped DB roles). No call site writes to it in **v0** — v0 itself stays auth-free by definition. Slice C (REALIZED, v1.0 headless — CLI token create/revoke + create-admin) now wires the first writers, layered on top of v0, not inside it; Slice E (onboarding/promotion/assignment + rejections) is still pending.

### Not created in v0
`dead_letter_queue`, `forecast_adjustments`, `users`, `access_tokens`, `refresh_tokens`, `rating_curves`, `notification_routing`, `notification_recipients`

---

## D. Performance: fast forecast cycle

Target: full forecast cycle in < 60 seconds at Swiss v0 scale (~170 stations). At the ~1000-station architectural ceiling, the target shifts to per-station budget (< 60 ms/station wall-clock with parallelism) pending benchmarks — see plan 013 Task 3.

### D1. Pre-load model artifacts

Load model artifacts into memory at worker startup (or LRU cache on first use). ML model deserialization can take 10-30s — do it once. `ModelArtifactCache` singleton keyed by `(model_id, artifact_id)`. Pre-warm on startup. Invalidate on artifact promotion.

### D2. Batch database operations

- **Writes**: PostgreSQL `COPY` protocol (asyncpg `copy_to_table()` or Polars `write_database()`) for forecast_values. At ~170 Swiss stations: 170 × 21 members × 120 timesteps = ~429K rows/cycle (hourly v0b+); 170 × 21 × 5 = ~17,850 rows/cycle (daily v0a). At ~1000-station ceiling: 1000 × 21 × 120 = 2.52M rows/cycle (hourly v0b+); 1000 × 21 × 5 = ~105K rows/cycle (daily v0a). **→ BENCHMARK (plan 013)**: COPY performance at 2.52M rows/cycle is untested; verify before deploying at >500 stations. COPY is 10-50x faster than INSERT.
- **Reads**: `WHERE station_id = ANY($1)` for batch observation fetch. ConnectorX or Polars `read_database_uri()` for bulk reads into DataFrames.
- **Pool**: asyncpg connection pool (5-10 connections) in the worker process.

### D3. Parallel execution

- NWP fetch + observation fetch overlap completely (`asyncio.gather()`)
- Phase B: `task.map()` across (model, station) pairs, `max_workers` matching CPU cores
- Group-scoped models: deserialize artifact once, share via `unmapped()`
- Station-scoped models: parallelize `predict()` across stations

### D4. Minimize Prefect overhead

- `persist_result=False` on tasks passing large objects (NWP DataFrames)
- `unmapped()` for shared data
- `log_prints=False` on high-frequency tasks
- Consider plain function calls within a single task when per-station task overhead dominates

### D5. Memory-efficient data flow

- Single Polars DataFrame for NWP data indexed by station_id (copy-on-write slicing)
- Slice per station at the last moment (inside `prepare_model_inputs()`)
- Polars lazy evaluation (`.lazy()` → chain → `.collect()`) to avoid intermediate materialization

### D6. Per-step instrumentation (mandatory from day one)

Every Flow 1 step instrumented with `time.perf_counter()` + structured logging.

Target per-step budgets (~170 Swiss stations; scale linearly for larger deployments — see plan 013 Task 3 for ~1000-station re-derivation):

| Step | Target (~170 stations) | Target (~1000 stations) | Bottleneck | Scaling |
|------|----------------------|------------------------|-----------|---------|
| 1.1 NWP fetch | 15-30s | 15-30s | Network | Fixed (one grid fetch) |
| 1.3 Spatial extraction | 5s | 5-15s | CPU | O(n) but bulk-extracted in one pass (ICON mesh: Plan 809 batch extraction; target to be confirmed by the Plan 809 T3 measurement on the mini) |
| 1.6 Observation fetch | 2s | 5-10s | DB read | O(n) with batch `ANY($1)` |
| 1.7 Prepare inputs | 3s | 10-15s | In-memory | O(n) per station |
| 1.8 Run models (all) | 10-30s | 10-30s | CPU (parallel) | Parallelized via `task.map()` — wall-clock ~ constant if threads available |
| 1.10 Forecast QC | < 1s | 2-5s | In-memory | O(n) per station |
| 1.11 Store results | 3s | 10-30s | DB write (COPY) | O(n) rows; **→ BENCHMARK**: 2.52M rows/cycle (120-step hourly v0b+; ~105K rows/cycle for v0a daily) via COPY untested. Bottlenecked by `db_bulk_write` slot (see orchestration.md DECISION) |
| 1.12–1.14 Alert checking | < 5s | 5-15s | In-memory | O(n) per station |
| **Total** | **< 60s** | **~60-150s (pending benchmarks)** | | |

**Plan 013 Task 3 notes**: At ~1000 stations, the < 60s headline target is unlikely without chunked fan-out and `max_workers` tuning. The per-station budget target (< 60 ms/station) is a better framing for larger deployments. Steps 1.8 and 1.11 are the binding constraints — 1.8 depends on `ThreadPoolTaskRunner` `max_workers` tuning (see orchestration.md BENCHMARK), 1.11 depends on `db_bulk_write` slot width and COPY throughput. The `db_bulk_write` single-slot bottleneck (orchestration.md lines 164-169) directly constrains step 1.11. Network-bound step 1.1 remains fixed-cost regardless of station count (one grid fetch, bulk extraction).

### D7. API response speed

- TTL cache (30-60s) for station metadata, latest forecast summaries, alert status
- Pre-computed ensemble summary statistics (mean, P10, P25, P50, P75, P90) stored alongside raw members
- `orjson` for serialization (3-10x faster than stdlib json)
- Cursor-based pagination
- gzip/brotli compression in Caddy

---

## E. Testing and CI/CD

> Full CI pipeline, Docker topology, log management, and deployment procedures are in [`docs/standards/cicd.md`](standards/cicd.md). This section covers v0 simplifications only.

### E1. Two-tier test datasets

**Tier 1 — Synthetic (unit tests, no I/O)**: Programmatic generators in `tests/conftest.py`:
`make_observations()`, `make_nwp_forecast()`, `make_station_config()`. Deterministic (seeded RNG), in-memory. Factory variants for edge cases.

**Tier 2 — Synthetic realistic (integration/e2e)**: 7 BAFU reference stations, 2 years hourly discharge + water_level (5 stations), deterministic generator (`tests/fixtures/reference/generate_fixtures.py`, seeded RNG). Realistic seasonal/diurnal patterns with injected QC anomalies (spikes, frozen sensor, range violations). ~1.7 MB in `tests/fixtures/reference/bafu_observations.parquet`. **Deviation from original spec**: replaces "Real CAMELS-CH" and "recorded ICON-CH2-EPS" — CAMELS-CH provides only daily data (pipeline needs hourly), BAFU LINDAS serves real-time only (no historical archive). NWP fixtures deferred to v0b alongside gridded pipeline. When operational deployment accumulates 6+ months of real observations, re-record with actual data (see `docs/plans/archive/058-bafu-lindas-archive-collection.md` for the collection + promotion plan). **Plan 176 (2026-08-18)**: the quarantined BAFU LINDAS observation archive collector (`flows/collect_bafu_observations.py`, Plan 136) now captures the network's real **10-minute publish grid** (not hourly — Plan 176 D1/D2 fixed the collector's cadence and dedup key after both were found to be measuring/matching the wrong interval), gzipped. This is a **forward-only** archive — LINDAS serves no history, so sub-daily real observations exist starting from this plan's deployment date, not retroactively; relevant to v0b sub-daily model R&D once enough real history accumulates. Still quarantined (keyed on `(gauge_code, lindas_kind)`, no `station_id`), still not a source for the Tier-2 synthetic fixture above.

### E2. Replay adapters

Every external dependency goes through an adapter Protocol. Test replay adapters serve recorded data (gating mechanism is adapter-specific: `ReplayStationAdapter` uses a `simulated_time` callback for upper-bound filtering; `ReplayNwpAdapter` uses presence-based gating — if no fixture exists for the requested `cycle_time`, it raises `AdapterError`):
- `ReplayNwpAdapter` → recorded Zarr fixtures (`GriddedForecast` path only — v0 has only gridded NWP; matches "each adapter returns one concrete type" principle). Plan 021.
- `ReplayStationAdapter` → recorded observation Parquet from fixtures. Plan 020.
- `ReplayForecastInterfaceLoader` → recorded `ModelOutput` fixtures (Parquet + JSON sidecar) for FI-wrapped model testing (test utility, not a Protocol implementor — see Plan 020 Step 3)

Full forecast cycle runs in seconds using recorded data — no network, no waiting.

### E3. Scenario-based integration tests

| Scenario | Edge cases |
|----------|-----------|
| Normal cycle | Happy path baseline |
| Late NWP | Fallback to previous cycle |
| Missing observations | Staleness warning, forecast proceeds (Plan 023 — `assess_input_quality()`) |
| QC failures | Spikes flagged, excluded from model inputs |
| Model failure | Fallback to next priority model |
| Threshold exceedance | Alert raised at correct level |
| Empty ensemble | Skip threshold check, metadata flag |
| Full onboarding → forecast | End-to-end init → operational path |
| Model onboarding (Flow 13) | Register → compatibility → smoke test → train → hindcast → skill gate → promote → assign. Cover: incompatible unit skipped (SKIPPED_COMPAT), smoke test failure (FAILED_SMOKE_TEST), gate rejection (GATE_REJECTED), insufficient eval data (SKIPPED_INSUFFICIENT_EVAL), successful promotion (PROMOTED). |

### E4. Test database

`testcontainers-python` for PostgreSQL + PostGIS per session (~3s startup). Transaction rollback per test for isolation. Real PostgreSQL — no SQLite, no mocks of PostGIS/JSONB/partial indexes.

Target: full integration suite < 60s locally. Individual tests < 5s.

### E5. CI pipeline (GitHub Actions)

Four parallel jobs:
- **lint**: ruff + pyright src/ (< 30s)
- **unit**: pytest tests/unit/ --cov (< 30s, no DB)
- **integration**: real PostgreSQL, replay adapters, scenario tests (< 2 min)
- **e2e**: full pipeline, golden answer comparison (< 5 min)

Total CI wall time: < 5 min.

### E6. Adapter recording tool

CLI to refresh reference dataset from public APIs:
```bash
uv run python -m sapphire_flow.tools.record_fixtures \
  --source bafu \
  --stations tests/fixtures/reference/stations.toml \
  --start 2025-01-01 --end 2025-12-31 \
  --output tests/fixtures/reference/
```

### E7. Performance regression detection

CI records Flow 1 execution time per step. Warns (doesn't fail) on > 50% regression vs baseline in `tests/fixtures/reference/performance_baseline.json`.

---

## F. Infrastructure (v0)

> Full service topology, health checks, volume layout, and systemd integration: [`docs/standards/cicd.md`](standards/cicd.md). Container privilege model and secrets management: [`docs/standards/security.md`](standards/security.md).

**Local development**: Internal service ports (postgres, Prefect UI, API) are not exposed in the base `docker-compose.yml`. Use the dev overlay:
```
docker compose -f docker-compose.yml -f docker-compose.dev.yml up
```

Docker Compose with simplified topology:

| Service | Image | Notes |
|---------|-------|-------|
| `postgres` | postgis/postgis:16-3.4 | No pg_partman, no pg_cron |
| `prefect-server` | prefecthq/prefect:3-python3.11 | |
| `prefect-worker` | custom (sapphire-flow) | General `default`-pool worker (no ops/training/hindcast pool separation) |
| `prefect-worker-ingest` | custom (sapphire-flow) | **v0b** — dedicated `ingest`-pool worker isolating the `*/5` obs ingest from `default` (Plan 098) |
| `api` | custom (sapphire-flow) | FastAPI, no auth |
| `caddy` | caddy:2 | Reverse proxy |
| `init` | custom (sapphire-flow) | One-shot: migrations + deployment registration |

**Not in v0**: PgBouncer, separate training/hindcast workers, restic backup, restore rehearsal. (A dedicated `prefect-worker-ingest` **does** exist in v0 — but only for obs-feed isolation, not for training/hindcast pool separation, which stays v1.)

### F1. Config profiles

Switch deployment configuration via `SAPPHIRE_CONFIG` environment variable pointing to a TOML
file. Default `config.toml` at repo root (Swiss profile). Other profiles in `config/` directory
(e.g., `config/uk.toml`). `load_config()` reads `SAPPHIRE_CONFIG` when no path argument is
provided.

---

## G. Types and Protocols (full implementation)

Implement the **full** type system and Protocol definitions from `types-and-protocols.md`. Types are cheap, catch bugs early, and define the contract for all downstream implementation. This includes:

- All ID NewTypes, UtcDatetime, GeoCoord
- All enums (minus deferred ones: UserRole, AuditEventType, AdjustmentType, Calendar), including implemented `ObservationSource.COMPONENT_DERIVED` calculated-station derivation (Plan 015).
- All entity dataclasses (frozen)
- All store Protocols (minus RatingCurveStore, ForecastAdjustmentStore)
- All adapter Protocols (minus NotificationAdapter). v0b adds `ForecastInterfaceAdapter` for FI-wrapped ML models.
- ForecastModel Protocol (both StationForecastModel and GroupForecastModel)

---

## H. Implementation phases

```
Phase 1a: Types, Protocols, config loading, DB schema (Alembic)     ─┐
Phase 1b: Test infra (testcontainers, conftest, replay Protocols, CI) ├─ parallel
Phase 10: Docker Compose (simplified)                                 ─┘
          │
Phase 2: Store implementations (PostgreSQL) + integration tests  ─┐  ✓ done
Phase 3: Adapters (production + replay, includes recording tool +  ├─ parallel  ✓ done
          reference dataset — obs fixtures: Plan 020, NWP fixtures:│
          Plan 021)                                                 │
Phase 4: Services (QC, threshold, alert, skill, forecast input, input quality)  ─┘  ✓ done
          │
Phase 5: Station onboarding (simplified)           ─┐ ✓ done
Phase 6: Observation ingest (Flow 2)               ├─ parallel  ✓ done
Phase 7: Model framework + training                │  ✓ done
Phase 7b: Model onboarding (Flow 13) + sample model─┤  ✓ done
Phase 9: FastAPI REST API                          ─┘  ✓ done (Plan 041)
          │
Phase 8: Forecast cycle (Flow 1) + scenario tests  ✓ done
          │
Phase 11: End-to-end test (onboard → train → hindcast → skill → forecast → API)
```

Key principles:
- Test infrastructure built alongside production code from day one
- Every phase includes its tests — no separate testing phase
- Replay adapters built alongside production adapters (same Protocol)
- Phase 11 is the capstone: proves full pipeline against golden answers

---

## I. v1 compatibility risks

v0 is deliberately scoped down from `architecture-context.md`. The Protocol-first architecture makes most v1 additions purely additive (partitioning, PgBouncer, dashboard, notifications, forecast adjustments, Bikram Sambat calendar). Four areas require active guarding during v0 implementation to avoid dead ends:

### I1. Keep spatial type unions in service signatures

v0 uses basin-average extraction from gridded NWP (ICON-CH2-EPS via GridExtractor) from the start. Nepal v1 needs elevation-band extraction (ECMWF IFS). The `GridExtractor` Protocol already returns `BasinAverageForecast | ElevationBandForecast`, but implementations may be tempted to narrow signatures to just one concrete type.

**Rule**: Any service or flow function that handles weather forecast data must accept the full `WeatherForecastResult` union type (`PointForecast | BasinAverageForecast | ElevationBandForecast`), even if the current v0 phase only produces one variant. Test fakes should exercise multiple variants where feasible.

### I2. Keep forcing source injectable in training and inference

v0 uses basin-averaged gridded forcing for ML model lookback windows — CAMELS-CH for training, ICON-CH2-EPS via GridExtractor for operational inference (resolved — see §A12). Nepal v1 will use ERA5-Land via `WeatherReanalysisSource`. If `prepare_model_inputs()` or training data assembly hardcodes a specific data source rather than accepting a forcing source dependency, the entire training/inference pipeline needs rework for v1.

**Rule**: Training data gathering (Flow 6 step T.2) and forecast input preparation (Flow 1 step 1.7) must accept a forcing source dependency (adapter), not directly query a specific data source. The `WeatherReanalysisSource` Protocol exists but is not wired into v0's training/inference pipeline — the injection point must still be present.

**Plan 183 (2026-08-18)**: `WeatherReanalysisSource` now has a concrete implementation — `Era5LandReanalysisAdapter` (`adapters/era5_land_reanalysis.py`) reads ERA5-Land basin-averaged forcing directly from `s3://sloth-dynamic/v1/era5/`, the SAME store aquacast's training lineage (`aquaire`) reads. This exists to **validate** v0 Swiss models against the training-lineage forcing (Plan 183 T3, Caravan climate-index parity) — it is selectable via `DeploymentConfig.reanalysis_source = "era5_land"` (`select_reanalysis_source`, Plan 183 T4) but v0 (Swiss, MeteoSwiss `hybrid` default) has no reason to select it. It is **distinct** from the Data-Gateway-mediated ERA5-Land path this section and `architecture-context.md` describe for production Nepal ingest (CDS API via SAPPHIRE Data Gateway) — that remains a separate, later integration; Plan 183 does not implement it.

### I3. Decouple alert-selection priority from fallback priority

`ModelAssignment.priority` is extended in v0 from "fallback order" to also mean "alert-selection priority" (whose ensemble drives alerts when all models succeed). These semantics are consistent today (priority 0 = run first = use for alerts) but could diverge in v1 if a fast-but-less-accurate model gets priority 0 for fallback speed but should not drive alert decisions.

**v1 action:** Add `alert_priority: int | None` to `ModelAssignment` (and `group_model_assignments`). When set, overrides `priority` for alert selection. When NULL, falls back to `priority`. This is an additive, nullable column — safe migration on small data.

### I4. Keep `future_dynamic` extensible for ensemble-aware models

v0 models receive NWP forcing as a 2D DataFrame in the `future_dynamic` slot of `ModelInputs` (timesteps × features). For NWP ensemble propagation (Paradigm A), the flow runs N forward passes through the same model — one per NWP member. This works but precludes **permutation-invariant ensemble processing** (Hohlein et al., AIES 2024), where the model ingests all NWP members simultaneously and learns inter-member relationships (e.g. ensemble agreement as a signal for forecast confidence).

Permutation-invariant processing requires `future_dynamic` to carry a member dimension (members × timesteps × features) — a 3D tensor. If `prepare_model_inputs()` or `ModelInputs` is locked to 2D DataFrames, adding this later requires rework across input preparation, training data assembly, and model Protocols.

**Rule**: Do not add validation that rejects a `member_id` column in `future_dynamic`. When ensemble-aware models are introduced (v0b+ or v1), `ModelDataRequirements` gains an `ensemble_input: bool` field; input preparation passes raw NWP members when `True`, collapsed statistics when `False`. This is an additive change — but only if v0 doesn't accidentally close the door.

**Context**: Paper 0 lit review (§3.7) confirms no ML streamflow model has used permutation-invariant NWP input yet — Hohlein et al. demonstrated it for weather post-processing only. This is a research opportunity, not an immediate need.

### I5. Do not hard-code "all stations are GAUGED" in flow code

v0 operates exclusively with BAFU automatic gauging stations (`gauging_status = GAUGED`). It is tempting to skip the `gauging_status` check and write flow logic that assumes continuous observations are always available.

**Rule**: Flow code that gates on observation availability (e.g. QC dispatch, alert evaluation, model inference scheduling) must branch on `station.gauging_status`, not assume `GAUGED`. Manual stations (per-station `AutomationLevel`, plan 017) and ungauged stations (plan 015) will be introduced in v1. If v0 flow code never consults `gauging_status`, every such code path needs retrofitting before these plans can land.

### Not risks (safe to defer)

| v1 feature | Why safe |
|------------|----------|
| Table partitioning | Additive migration — small data at Swiss v0 scale (~170 stations). At the ~1000-station architectural ceiling (~3.7B forecast_values rows/year assuming 120-step hourly models; v0a daily models produce ~153M rows/year — the 500M threshold is not approached until v0b hourly models are introduced), migration is no longer trivial; plan partitioning before exceeding ~500M cumulative rows. See §A1 DECISION (plan 013). |
| Rating curve columns on observations | Nullable column addition (metadata-only in PostgreSQL) |
| Stage 2 QC (2.5–2.7) | Independent flag set, does not change Stage 1 interface |
| Notification dispatch | Reads alerts, does not change alert model |
| Forecast adjustments / Flow 3 | New table + service + API endpoints, no v0 schema conflicts |
| Tiered retention / cold storage | Additive archival task, no schema changes |
| Zarr on-disk format migration (v2→v3) | Additive migration via read-v2/write-v3 pass (zarr-python 3 supports both); plan before Nepal v1 if sharding or variable-length chunks become useful. See Plan 056 §D1/D4. |

---

## J. v0 API endpoints

v0 subset of the full API routes in `conventions.md`. No auth, no forecast adjustments,
no review/publish workflow. Request/response Pydantic schemas are Phase 9 work —
derived from domain dataclasses at implementation time.

```
# v0 API endpoints (no auth, no forecast adjustments)

GET    /api/v1/stations                    # ✓ Plan 041 — paginated, kind/status filters
GET    /api/v1/stations/{id}               # ✓ Plan 041 — detail with thresholds/assignments
GET    /api/v1/stations/{id}/observations  # ✓ Plan 041 — by parameter and time range
GET    /api/v1/stations/{id}/forecasts     # ✓ Plan 041 — metadata-only summaries, paginated

GET    /api/v1/forecasts/{id}              # ✓ Plan 041 — detail with ensemble serialization
GET    /api/v1/alerts                      # ✓ Plan 041 — filterable by status/source/level/station
POST   /api/v1/alerts/{id}/acknowledge     # ✓ Plan 041 — 404/409 checks, RW transaction

POST   /api/v1/flows/{flow}/trigger        # deferred to v0b (needs auth; users have Prefect CLI)
GET    /api/v1/health                      # ✓ Plan 041 — DB ping + Prefect heartbeat
GET    /api/v1/health/detail               # ✓ Plan 100 — recent pipeline_health records
# Health checks are live (DB ping, Prefect worker heartbeat) — independent of Flow 4

# Deferred to v1:
# POST   /api/v1/forecasts/{id}/adjust     (no Flow 3)
# PATCH  /api/v1/forecasts/{id}/status     (no review/publish workflow)
# POST   /api/v1/users                     (no auth)
# GET    /api/v1/users                     (no auth)
# PATCH  /api/v1/users/{id}               (no auth)
# POST   /api/v1/access-tokens            (no auth)
# GET    /api/v1/access-tokens            (no auth)
# DELETE /api/v1/access-tokens/{id}       (no auth)
# POST   /api/v1/access-tokens/{id}/regenerate (no auth)
```

### Bounded skill-diagram persistence prerequisite

The Effort354 T1d skill-consumer canary requires legitimate undefined diagram
rates to cross JSONB. A narrow store codec represents proven zero-support rates
as null and restores domain NaN; formulas, IDs, transactions and publication
stay unchanged. This is not historical skill research, delivery, operational
generation activation, or complete ordinary/provisional isolation evidence.
The model-detail page can expose headings/empty chart areas for canonical
diagrams; this patch does not add their chart renderer. Durable AUTOCOMMIT
consequences and deployed mode remain unmeasured.
