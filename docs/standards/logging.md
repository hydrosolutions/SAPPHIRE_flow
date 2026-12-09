# Logging Standards

> This document extends `docs/architecture-context.md` and `docs/standards/cicd.md`. It defines the logging strategy for all SAPPHIRE Flow code. For container log driver settings and retention, see `cicd.md` § Container logging. For audit log schema, see `docs/spec/types-and-protocols.md` § AuditEntry. For OWASP A09 compliance requirements, see `docs/standards/security.md`.
>
> **v0 note**: This standard applies from v0. All sections are implemented unless marked (v1+).

## Framework and configuration

structlog is the single logging framework. No stdlib `logging.getLogger()` in application code.

Logger acquisition at module level:

```python
import structlog

log = structlog.get_logger(__name__)
```

No logger dependency injection. No Protocol accepts a logger parameter.

### Shared processor chain

```python
import logging
import os
import structlog


def _shared_processors() -> list[structlog.types.Processor]:
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]
```

### `configure_prefect_logging()`

Called once at Prefect worker startup. Adds the Prefect context auto-processor.

```python
def configure_prefect_logging(config_level: str = "INFO") -> None:
    processors = [_shared_processors()[0], _add_prefect_context, *_shared_processors()[1:]]
    _apply_structlog_config(processors, config_level)


def _add_prefect_context(
    logger: structlog.types.WrappedLogger,
    method_name: str,
    event_dict: structlog.types.EventDict,
) -> structlog.types.EventDict:
    from prefect.runtime import flow_run, task_run

    if (frid := flow_run.id) is not None:
        event_dict.setdefault("flow_run_id", str(frid))
    if (fname := flow_run.flow_name) is not None:
        event_dict.setdefault("flow_name", fname)
    if (tname := task_run.task_name) is not None:
        event_dict.setdefault("task_name", tname)
    return event_dict
```

### `configure_api_logging()`

Called once in the FastAPI app factory. No Prefect processor — request context comes from middleware instead.

```python
def configure_api_logging(config_level: str = "INFO") -> None:
    _apply_structlog_config(_shared_processors(), config_level)
```

### `configure_cli_logging()`

Called once at entry in CLI tools (e.g., `record_fixtures.py`). No Prefect processor. Uses `_apply_structlog_config()` with the shared renderer selection (JSON in prod, console in dev).

```python
def configure_cli_logging(config_level: str = "INFO") -> None:
    _apply_structlog_config(_shared_processors(), config_level)
```

Functionally identical to `configure_api_logging()` — both delegate to `_apply_structlog_config()` with the shared processor chain. Kept as a separate entry point for semantic clarity (CLI tools vs API server). `configure_test_logging()` is intentionally excluded from this refactor — it hardcodes `ConsoleRenderer` and `DEBUG` level without going through `_apply_structlog_config()`.

### `configure_test_logging()`

Called in test fixtures or `conftest.py`. Uses shared processors (no Prefect), always console, DEBUG level.

```python
def configure_test_logging() -> None:
    processors = _shared_processors()

    structlog.configure(
        processors=[*processors, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        wrapper_class=structlog.stdlib.BoundLogger,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=False,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.dev.ConsoleRenderer(),
        ],
        foreign_pre_chain=processors,
    )

    root = logging.getLogger()
    root.handlers.clear()
    handler = logging.StreamHandler()
    handler.setFormatter(formatter)
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
```

### Shared configuration helper

```python
def _apply_structlog_config(processors: list[structlog.types.Processor], config_level: str) -> None:
    renderer = (
        structlog.dev.ConsoleRenderer()
        if os.environ.get("SAPPHIRE_ENV") == "dev"
        else structlog.processors.JSONRenderer()
    )

    structlog.configure(
        processors=[*processors, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        wrapper_class=structlog.stdlib.BoundLogger,
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            renderer,
        ],
        foreign_pre_chain=processors,
    )

    root = logging.getLogger()
    root.handlers.clear()
    handler = logging.StreamHandler()
    handler.setFormatter(formatter)
    root.addHandler(handler)
    # Config level read at startup; runtime level changes use env vars
    root.setLevel(getattr(logging, config_level.upper(), logging.INFO))

    # Per-module level overrides: SAPPHIRE_LOG_ADAPTERS=DEBUG etc.
    for key, val in os.environ.items():
        if key.startswith("SAPPHIRE_LOG_"):
            module = key[len("SAPPHIRE_LOG_"):].lower().replace("__", "\x00").replace("_", ".").replace("\x00", "_")
            module_logger = logging.getLogger(f"sapphire_flow.{module}")
            module_logger.setLevel(getattr(logging, val.upper(), logging.INFO))
```

**Underscore encoding:** Single `_` maps to `.` (package separator). Double `__` maps to a literal `_` (for module names like `forecast_interface`). Example: `SAPPHIRE_LOG_ADAPTERS_FORECAST__INTERFACE=DEBUG` targets `sapphire_flow.adapters.forecast_interface`. Leading or trailing `__` in a component produces a leading or trailing `_` in the module name — this is almost always a typo.

**Warning**: Enabling DEBUG on a high-frequency adapter in production can generate 10K+ events/day at ~50 stations (scaling linearly — ~34K+/day at ~170 stations, ~200K+/day at ~1000 stations). Use targeted module overrides (e.g., `SAPPHIRE_LOG_ADAPTERS_METEOSWISS=DEBUG`), not root-level DEBUG.

`SAPPHIRE_ENV=prod` (default) selects `JSONRenderer`. `SAPPHIRE_ENV=dev` selects `ConsoleRenderer`.

Ruff rule `T201` bans `print()` — no exceptions.

## Mandatory context fields

| Field | Bound at | Description |
|---|---|---|
| `flow_run_id` | Auto-processor (Prefect only) | Prefect flow run UUID. Correlation ID for the pipeline run. |
| `flow_name` | Auto-processor (Prefect only) | Prefect flow name (e.g., `ingest_weather`) |
| `task_name` | Auto-processor (Prefect only) | Prefect task name |
| `station_id` | Per-station task (explicit) | Station being processed. Only in station-scoped operations. |
| `component` | `add_logger_name` | Auto-set from `__name__` (e.g., `sapphire_flow.adapters.meteoswiss`) |
| `request_id` | FastAPI middleware (explicit) | UUID per HTTP request. Only in API context. |
| `parent_flow_run_id` | Sub-flow caller (explicit) | Parent flow's run ID. Only when calling sub-flows. |

### Recommended context fields

| Field | Bound at | Description |
|---|---|---|
| `parameter` | `bind_contextvars(parameter=...)` in `compute_skills_task` | The forecast parameter being scored (e.g., `discharge`, `water_level`). Not mandatory globally — most flows operate on a single implicit parameter. |
| `model_id` | `bind_contextvars(model_id=str(model_id))` at flow entry in `onboard_model_flow`, and per-station-per-model iteration in `run_forecast_cycle` | Model being processed. In Flow 13 (`onboard_model_flow`), bound at flow entry for the duration of the run. In Flow 1, bound within the per-station-per-model loop so all events in that iteration (including `forecast.input_quality_assessed`) include it automatically. |
| `group_id` | `bound_contextvars(group_id=str(group_id))` in per-unit loop (group-scoped units) | Station group being processed. Scoped to the per-unit iteration. |

## Context binding protocol

1. **Flow entry**: Auto-processor reads `prefect.runtime`. No manual binding.
2. **Task entry**: Auto-processor reads `prefect.runtime`. No manual binding.
3. **Per-station fan-out**: Use `bound_contextvars()` when possible (scopes the binding, restores parent context on exit):
   ```python
   with structlog.contextvars.bound_contextvars(station_id=str(station_id)):
       result = process_station(station_id)
   ```
   When a context manager doesn't fit (e.g., Prefect task functions where the body IS the scope), use `bind_contextvars` WITHOUT clearing first — parent context (e.g., `nwp_cycle_reference_time`) is useful for debugging:
   ```python
   structlog.contextvars.bind_contextvars(station_id=str(station_id))
   ```
   The auto-processor handles `flow_run_id`/`flow_name`/`task_name` regardless.
   Prefect's `ThreadPoolTaskRunner` copies contextvars per submission, so sibling tasks are isolated.
4. **FastAPI middleware**: `clear_contextvars()` IS correct here — each request starts fresh, no parent context to preserve:
   ```python
   structlog.contextvars.clear_contextvars()
   structlog.contextvars.bind_contextvars(
       request_id=str(uuid4()), method=request.method, path=request.url.path
   )
   ```
5. **Sub-flows**: Before calling the sub-flow:
   ```python
   structlog.contextvars.bind_contextvars(
       parent_flow_run_id=str(prefect.runtime.flow_run.id)
   )
   ```
   The sub-flow's own `flow_run_id` is set by the auto-processor.
6. **Services/stores/adapters**: Do NOT bind context. They inherit context from the calling flow/task/request. Service code calls `log.info(...)` with event-specific keyword args only.

## Event naming

Pattern: `{entity}.{action}` — entity is the domain object, action is what happened.

Developers create new event names following this pattern. Core-subsystem events (observation QC, forecast QC, alerting) are canonicalized in the table below for discoverability.

Examples:

| Entity | Example events |
|---|---|
| `nwp` | `fetch_started`, `fetch_completed`, `fetch_failed`, `archive_started`, `archive_completed`, `archive_loaded`, `archive_not_found` |
| `extraction` | `started`, `completed`, `station_skipped` |
| `observation` | `ingested`, `qc_passed`, `qc_failed`, `qc_suspect` |
| `forecast` | `run_started`, `run_completed`, `stored`, `qc_passed`, `qc_failed`, `qc_suspect` |
| `alert` | `raised`, `resolved`, `suppressed` |
| `model` | `loaded`, `prediction_completed` |
| `station` | `onboarding_started`, `status_changed`, `fetch_completed` |
| `fixture` | `loaded`, `recording_started`, `fetch_completed`, `file_written`, `recording_failed` |
| `pipeline` | `health_check_completed` |
| `request` | `started`, `completed` |

### Group-member input outcomes

`run_group_forecast.station_inputs_unavailable` is a WARNING with `group_id`,
`model_id`, `station_id`, `issue_time` and a closed `reason`: `cadence_mismatch`,
`missing_declared_static`, `declared_static_not_representable`,
`insufficient_future`, `inputs_unavailable`, `missing_forecast_binding`, or
`missing_required_target`.
These describe an input exclusion, not a forecast/QC verdict. Anticipated assembly
recovery catches `InsufficientDataError` only, as a defensive service contract;
no current operational assembler raiser is claimed. Configuration/schema/programming
errors still reach the existing group assembly failure event. `StoreError` and
errors classified connection-fatal by the shared policy (including raw driver
failures) are fatal; other database errors remain visible group failures. `nwp.insufficient_coverage` retains its per-station coverage detail.

The structured `GroupInputAssembly` and `GroupForecastOutcome` retain expected
station IDs separately from prediction inputs/results and carry input exclusions.
They do not add persisted attempt state or group-health telemetry. Missing past
forcing is conformed to declared null columns, not excluded here. Only absent
columns or empty frames materialize the expected time grid; a nonempty frame with
all declared columns retains its rows. Its missing-row quality flags remain, and
length/shape shortfalls remain the model's responsibility, not invented NaNs.
Target history is never null-grid-filled: an absent frame or column is a member
shortfall only for explicitly declared past-known targets. Output target names
alone imply no history requirement; weather-only declarations are unaffected.
The FI adapter emits `forecast_interface.station_input_nan_tolerance_exceeded`
once per excluded station during input assessment, with `station_id` and offending
`variables` (counts/tolerances, never input arrays). This applies to ordinary and
daily runs and direct adapter calls. The runner emits WARNING
`run_group_forecast.all_members_input_excluded` with group/model IDs, exclusion
count and forcing-gap details when no member can run; this is not a model failure.
Gate configuration/contract errors emit ERROR `run_group_forecast.input_gate_failed`
with group/model IDs and `error_type`. They are contained in the runner outcome's
`failure` for typed daily-controller classification, not converted to input exclusions.
Deserialize/predict exceptions also retain their original type in `failure`.
The FI adapter uses `ModelPredictionFailure` only for a returned native FI
`ModelFailure` or explicitly failed variables, not malformed output. The runner
contains that anticipated result without setting `failure`; missing outputs remain
model failures in daily completion. Native FI models still return, never raise,
anticipated failures.
The ordinary forecast-cycle caller currently ignores the `failure` carrier and
keeps the existing empty-result containment. A gate fault is logged but does not
add a cycle error or degrade health there. Changing that health policy requires
an owner decision; this carrier does not implement it.
Store and connection-fatal errors still propagate.

`daily_forecast.failure` is an ERROR with bounded `group_id`, `attempt_id`,
`phase`, `error_type`, typed `failure_reason`, and `ownership_uncertain`.
`attempt_id` is `None` before admission or the submitted UUID; a submitted UUID
alone is not proof of ownership. `admission_refused` denotes a definite
validation refusal; `admission_uncertain` denotes an unknown acknowledgement
and sets `ownership_uncertain` even without an executable owned claim. A proven
first-write rollback clears uncertainty before the failure event is logged.
It does not log exception messages, stacks, or raw payloads.

Pre-conformance frames preserve per-station forcing-gap quality in both successful
results and `predict_batch_failed` / `batch_missing_station_outputs` diagnostics.

### Canonical model onboarding events (Flow 13)

All `*_completed` / `*_failed` events include `duration_ms`. Fast sub-steps (compatibility, smoke test, skill gate) emit only `_completed`/`_failed` — `_started` omitted since these complete in <1s.

| Event | Level | Notes |
|---|---|---|
| `forecast_evidence.capture_failed` | WARNING | Plan 340 T1: snapshot serialization failed; the forecast remains available but stores `evidence_incomplete` with the exception class. `error` records the failure detail; never log the observation or artifact payload. |
| `evidence_backup.protected` | INFO | Plan 340 T2: a restored protected bundle and its append-only attestation were committed; record only `backup_id`, never payloads or credentials. |
| `evidence_backup.attestation_pending` | ERROR | A restored bundle still needs one or more append-only attestations; record only `backup_id`. The pending manifest is reconciled on the next run. |
| `forecast_publication.overdue_health_write_failed` | ERROR | Plan 341 T2: a backup-pending publication exceeded its proof window and the separate operations-health insert failed. Never log forecast evidence or credentials. |
| `model.onboarding_started` | INFO | Flow entry; bind `model_id` at this point |
| `model.onboarding_unit_started` | INFO | Per-unit; with `station_id` (station-scoped) or `group_id` (group-scoped) |
| `model.onboarding_unit_completed` | INFO | Per-unit timing summary |
| `model.onboarding_unit_result` | INFO | Prefect model-onboarding final summary, once per returned unit: `model_id`, `station_id` or `group_id`, `outcome`, nullable `artifact_id`. Includes skipped and failed units. Detailed events carry reasons; a fatal run emits no complete final summary. Existing promotion events are unchanged. |
| `model.compatibility_completed` | INFO | Expected outcome; include `is_compatible` field |
| `model.compatibility_failed` | INFO | Expected per-unit skip (incompatible station) — not an error condition |
| `model.smoke_test_completed` | INFO | Function returned normally |
| `model.smoke_test_failed` | ERROR | Unexpected exception; use `error=str(exc)` — not `passed=False` |
| `model.skill_gate_completed` | INFO if `passed=True`, WARNING if `passed=False` | Level-conditional. Include `passed`, `failing_metrics` (list[str]) |
| `model.skill_gate_failed` | ERROR | Unexpected exception during gate evaluation; use `error=str(exc)` |
| `model.promotion_completed` | INFO | Artifact transitioned TRAINING → ACTIVE |
| `model.assignment_skipped_inactive` | WARNING | Operator deliberately disabled this model for station/group |
| `model.onboarding_completed` | INFO | Flow exit; include `promoted_count`, `failed_count`, `skipped_count`, `gate_rejected_count`. Completion does not mean every unit succeeded. |

Rules:

- Past tense for completed events (`completed`, `stored`, `failed`). Use `_started` / `_completed` pairs.
- Always use `{entity}.{action}` pattern — no f-string messages.
- Additional context goes in keyword arguments, not the event string.
- **List-of-dicts kwargs** are accepted when an event carries variable-length structured sub-items. Example: `forecast.input_quality_assessed` passes `flags` as `list[dict]` with keys `category`, `level`, and `detail`. Use this pattern sparingly — prefer flat kwargs for simple scalar context.

The host backup CLI also returns JSON status and a nonzero exit code for missing,
stale or invalid backup health. Monitor the scheduled command's result as an
operations signal; `evidence_backup.protected` confirms the representative
forecast and all pending published decisions in that dump were attested. It
does not prove every captured but unpublished forecast. `forecast_evidence.capture_failed` is a
forecast-specific diagnosis signal: inspect the immutable evidence reason,
rather than logging input arrays or treating the forecast as reproducible.
Plan 341 T2 also writes a CRITICAL `pipeline_health` record with
`check_type=publication_proof_overdue`, backlog count and oldest pending time
when an overdue proof blocks a new publication. The database event and
append-only publication feed carry decision IDs and actor UUIDs, not input
snapshots or model bytes. The host health JSON and restricted database
projection expose pending and overdue counts, oldest pending time, failed forecast IDs,
last backup attempt and retry due time; monitor a nonzero host exit as an
operations failure. T2b
attests every pending ID in the restored dump, including replaced or withdrawn
publications.

### Canonical forecast cycle events (Flow 1)

| Event | Level | Notes |
|---|---|---|
| `forecast.input_quality_assessed` | INFO if `input_quality == "partial"`, WARNING if `input_quality == "degraded"` | **Specified, not implemented** (Plan 253 T4b, 2026-09-04): neither forecast path (`services/run_station_forecast.py`, `services/run_group_forecast.py`) emits this event -- `assess_input_quality()` runs and the result is now persisted and served (Plan 253 T1a-T1c), but nothing logs it. Level-conditional as designed: emitted when input quality is not FULL, not emitted when quality is FULL. Kwargs: `input_quality` (str), `flags` (list of dicts: `{"category": str, "level": str, "detail": str}`). Bind `model_id` and `station_id` via `bind_contextvars` before this event so both appear automatically. Emitting it is outside Plan 253's persist-and-serve scope. |
| `run_station_forecast.warm_up_load_failed` | WARNING | Plan 148: `load_warm_up_state`'s store read (`model_state_store.fetch_latest_state`) raised for THIS assignment, inside `_run_single_model`, after the eligibility gates. Assignment-local — recorded in `failed_models`, does NOT abort the station; a higher-priority assignment that already succeeded is kept as primary. Kwargs: `station_id`, `model_id`, `error`. |
| `run_station_forecast.unsupported_stateful_ensemble` | WARNING | Plan 148: either stateful-ensemble reject-guard fired for THIS assignment — `reject_prior_state_for_fanout` (input-side: this assignment's own persisted `prior_state` is non-`None` on an `ENSEMBLE`-mode model) or `reject_stateful_ensemble_states` (output-side: a per-member `predict` returned non-`None` state). Both catch `ModelOutputError` ONLY, at the two guard call sites — never widened to span `predict`, so an FI `ModelFailure` mapped to the same exception class still logs `predict_failed` instead. Assignment-local — recorded in `failed_models`, does NOT abort the station (deliberate correction of the pre-148 behaviour, where either guard's raise escaped the loop and discarded an already-succeeded primary). Kwargs: `station_id`, `model_id`, `error`. |
| `run_station_forecast.unexpected_exception` | ERROR | Plan 150 D3: SAP3 loop-level backstop in `run_all_station_forecasts` for an *unanticipated* exception escaping `_run_single_model` OUTSIDE its guarded regions (e.g. `artifact_store.fetch_active_artifact_for_station`, `model.data_requirements`/`assess_future_coverage`, `OperationalForecast`/`StationForecastResult` construction). Assignment-local — recorded in `failed_models` as `AssignmentFailure(cause=AssignmentFailureCause.UNEXPECTED_EXCEPTION, ...)`, advances the fallback chain, does NOT darken a station whose higher-priority assignment already succeeded. ERROR (not WARNING) because it is genuinely unanticipated, unlike the eight anticipated causes above. Kwargs: `station_id`, `model_id`, `error`. |
| `run_station_forecast.qc_failed` / `run_group_forecast.qc_failed` | WARNING | Plan 404 T2: emitted once per rejected assignment (member or group station), AFTER every parameter of the assignment has been checked — never per parameter. `parameters` lists every parameter whose own verdict was `QC_FAILED` (there can be more than one). The assignment's/station's full parameter set — every parameter's own verdict and flags — is recorded in the separate append-only `rejected_forecasts` record (Plan 404 D1/D2), never in `forecasts`. Kwargs: `station_id`, `model_id`, `parameters` (list of str); the group event also carries `group_id`. |
| `run_station_forecast.qc_parameter_unchecked` / `run_group_forecast.qc_parameter_unchecked` | ERROR | Plan 404 T2: once a parameter of the SAME assignment has already failed, an error anywhere in a REMAINING parameter's block (datum shift, skipped-rules lookup, QC, datum detail) is caught here and that parameter is recorded `qc_unchecked` in the rejected-forecast record — never turned into `UNEXPECTED_EXCEPTION`, never escaping the assignment (member path) or the group call (group path). An error in a parameter checked BEFORE any failure still propagates as `UNEXPECTED_EXCEPTION`/`GroupForecastError` exactly as before this plan. Kwargs: `station_id`, `model_id`, `parameter`, `error`. |
| `rejected_forecast.write_failed` | WARNING | Plan 404 D5/D6: the end-of-run rejected-forecast capture write failed (the store raised, or the whole flow-side capture itself raised — the one deliberate broad `except` on this path, `docs/conventions.md` § Flow-level strategy). Logged once per buffered rejected assignment, on the flow thread (so it carries the run's `attempt_id` via structlog context), never counted in `forecasts_stored`, never goes through the group path's fatal store call. Best-effort: never aborts the cycle. Kwargs: `attempt_id` (via context), `station_id`, `model_id`, `group_id` (may be absent/`None`), `error`. |
| `rejected_forecast.write_timed_out` | WARNING | Plan 404 D6: the capture write did not finish within `REJECTED_CAPTURE_DEADLINE_S` (10s) — the flow set the shared `threading.Event` and stopped waiting; the store checks it just before `COMMIT` and rolls back if set, so a merely-slow write never lands after being logged as timed out (a commit already sent has an unknown-but-atomic outcome, reconciled by `attempt_id`). Logged once per run, never combined with `write_failed` for the same attempt. Kwargs: `attempt_id` (via context), `assignment_count`. |

### Per-track forcing resolution events (Plan 151, Nepal v1 / Recap Gateway only)

Emitted while resolving a per-`(track,station)` cycle for a candidate-aware, non-group-member station
(D6/D12/D30) — a legacy MeteoSwiss/group-CONTROL station never reaches these. `nwp.candidate_rejected` and
`nwp.track_resolved` are emitted by `services/track_resolution.py` (T5); `forecast.assignment_failed` and
`forecast.fallback_advanced` are emitted by `services/run_station_forecast.run_all_station_forecasts_per_track`
(T7). `forecast_cycle.cross_cycle_mismatch` is the one event the flow layer itself adds (T8b) — see D11.

| Event | Level | Notes |
|---|---|---|
| `nwp.candidate_rejected` | WARNING | One walk-back candidate cycle was rejected — either `reason="transient_error"` (the source's own retry budget exhausted, walk-back continues), `reason="no_station_complete"` (every in-scope station failed the per-station completeness predicate, D8.2), or `reason="absent_at_cycle"` (the adapter reported the whole candidate absent). Kwargs: `track_features`, `candidate_cycle`, `reason`, and `detail` where applicable. |
| `nwp.track_resolved` | INFO | A candidate was ACCEPTED — at least one in-scope station passed the per-station completeness predicate (D8.2). Kwargs: `track_features`, `resolved_cycle`, `complete_stations`, `incomplete_at_cycle` (counts). |
| `nwp.track_walkback_exhausted` | WARNING | `max_cycle_age_hours` was exhausted with no candidate ever accepted — the caller reports `MISSING_CONTEXT` for every assignment on this track (D3-mapping). Kwargs: `track_features`, `nominal_cycle`, `max_cycle_age_hours`. |
| `forecast.assignment_failed` | WARNING | The per-track runner (`run_all_station_forecasts_per_track`) found no resolved run input at all for this assignment (defensive — should not occur if the flow's own orchestration populated every projected assignment). Kwargs: `station_id`, `model_id`, `cause="MISSING_CONTEXT"`, `detail`. |
| `forecast.fallback_advanced` | WARNING | This assignment failed locally — either `cause="MISSING_CONTEXT"` (the track never resolved, D3-mapping) or `cause="TRACK_UNAVAILABLE"` (the track resolved, but this station is unavailable at the accepted cycle, carrying `reason` — one of `StationUnavailableReason`'s members). The station's fallback chain advances; a lower-priority assignment may still succeed. Kwargs: `station_id`, `model_id`, `cause`, `reason` (TRACK_UNAVAILABLE only). |
| `forecast_cycle.cross_cycle_mismatch` | ERROR | Flow-level (D11): the cross-cycle combination preflight found >= 2 distinct non-null forcing cycles among a station's combinable per-track results. NO forecast or state write happens for this station this cycle — it is recorded as failed, `forecasts_stored` is unaffected by it, and the normal end-of-cycle `FORECAST_FRESHNESS` accounting reports CRITICAL if this was the cycle's only station. Kwargs: `station_id`, `cycles` (sorted ISO-8601 strings). |

### Snow-forecast (JSNOW) events (Plan 145, Nepal v1 / Recap Gateway only)

| Event | Level | Notes |
|---|---|---|
| `recap.snow_variable_unavailable` | WARNING | One `(hru, variable)` gap contained inside `fetch_snow_forecast` (Gateway `source_data_missing`/`subscription_not_found`). Kwargs: `hru_name`, `variable` (canonical name), `code`. Rows for OTHER variables in the same HRU are preserved — this is not a fetch abort. |
| `nwp.snow_fetch_completed` | INFO | Snow-forecast fetch succeeded (with or without partial `unavailable` gaps). Kwargs: `records_stored`, `stations`, `unavailable_hru_count`. |
| `nwp.snow_fetch_failed` | ERROR | An uncontained exception escaped `fetch_snow_forecast` (not one of the two contained codes above). Degrades this cycle's snow channel only (`snow_unavailable=True`) — never a cycle-wide abort. |
| `nwp.snow_unknown_forecast_type` | WARNING | `fetch_snow_forecast` returned a `WeatherForecastResult` variant `_fetch_nwp_task` does not know how to convert to storable records (defensive; unreached on the current Recap adapter, which only ever returns `BasinAverageForecast`). |
| `nwp.snow_required_station_missing_binding` | WARNING | A station appears in the pre-submission `required_snow` map (>=1 active assignment needs a future snow variable) but has NO matching forecast binding in this cycle's `station_configs` (config gap — e.g. no active FORECAST-role weather source). Sets `snow_unavailable=True` so the gap surfaces as `DEGRADED` rather than silently `HEALTHY`. Kwargs: `station_ids` (list of str). |
| `nwp.snow_required_coverage_missing` | WARNING | Post-fetch reconciliation (review fold-in, major): `_reconcile_snow_coverage` compares what was REQUIRED (`required_snow`) against what the snow fetch actually returned (`snow_result.forecasts`), per bound station. Catches two silent gaps neither `unavailable` nor the resolver's all-unmappable check ever sees: (1) a required station the resolver skipped while resolving OTHERS (`_require_some_resolved` only fails when ALL are unmappable); (2) a successful, no-exception response that accumulated zero rows for a required parameter (or one parameter succeeded while a sibling one did not). Sets `snow_unavailable=True`. Kwargs: `gaps` (dict of `str(station_id)` -> sorted list of missing canonical variable names). |
| `operational_inputs.no_nwp` | WARNING | Unchanged event name, changed semantics (Plan 145 D3.2d): logged whenever the future-NWP read is empty while the station's requirements declare `future_dynamic_features` — but assembly no longer returns `None` on this condition. It continues with an empty `future_dynamic` frame; the per-model `assess_future_coverage` gate (not this log line) is what suppresses the affected model. |

A snow outage is surfaced as cycle `health=DEGRADED` (never `nwp_unavailable`, which stays reserved for a cycle-wide IFS/NWP outage) — see `_forecast_cycle_health`'s `snow_unavailable` parameter.

### Per-HRU IFS fetch containment events (Plan 154, Nepal v1 / Recap Gateway only)

`RecapGatewayForecastAdapter.fetch_forecasts` contains a `RecapDataUnavailableError` from an HRU's control (`fc`) fetch **per HRU** (D1) instead of letting it propagate out of the whole batch — a discarded HRU contributes nothing, but every other HRU is still served. `_fetch_nwp_task` separately reconciles what it requested against what a dict-return adapter delivered, so a resulting partial delivery is diagnosed loudly instead of silently read as "those stations have no NWP forcing this cycle" (D4).

| Event | Level | Notes |
|---|---|---|
| `recap.hru_unavailable_contained` | WARNING | Adapter-level (`fetch_forecasts`): one HRU's control (`fc`) fetch raised `RecapDataUnavailableError` — the whole HRU (both IFS variables, all members) is discarded; every OTHER HRU is still attempted and served. Mirrors the existing `recap.pf_unavailable_control_only` precedent. Kwargs: `hru_name`, `variable` (canonical name of the variable being fetched when the raise happened), `ifs_type` (always `"fc"` — a `pf` gap never re-raises past its own contained loop). |
| `nwp.delivery_partial` | ERROR | Flow-level (`_fetch_nwp_task`): a dict-return adapter delivered forecasts for a non-empty PROPER SUBSET of the requested stations this cycle (`0 < returned < requested`) — an ANOMALY, since IFS publication is global and per-HRU divergence signals a fault in that HRU or the Data Gateway, not a routine gap. Paired with a CRITICAL `pipeline_health` record (`PipelineCheckType.NWP_DELIVERY`, `subject="nwp_delivery"`) naming the affected stations. An EMPTY mapping (`returned == 0`) is today's legitimate no-op-NWP success and is explicitly excluded — it never fires this event or the paired record. Kwargs: `missing_station_ids` (list of str), `requested`, `returned` (counts). |

A partial delivery is surfaced as cycle `health=DEGRADED` (never `nwp_unavailable`, which stays reserved for a total cycle-wide IFS outage) — see `_forecast_cycle_health`'s `nwp_delivery_partial` parameter. The healthy stations' forecasts are stored and used normally; only the affected stations fall back to their non-NWP models for this cycle.

### Antecedent snow-reanalysis ingest events (Plan 146, Nepal v1 / Recap Gateway only)

The dedicated `ingest-recap-reanalysis` flow (`flows/ingest_recap_reanalysis.py`) is **model-agnostic** — it fetches the full snow ceiling for every in-scope HRU every run and classifies health by EFFECT (a `HistoricalForcingStore.fetch_covered_days` readback per `(station_id, parameter)`, never a fetch-success/`rows_stored` counter). Emits one `PipelineHealthRecord` per run keyed `PipelineCheckType.RECAP_SNOW_REANALYSIS_INGEST` — a DEDICATED check type, never conflated with `WEATHER_HISTORY_INGEST`.

| Event | Level | Notes |
|---|---|---|
| `recap_snow_reanalysis.no_stations` | INFO | Zero in-scope recap-reanalysis-bound stations this run — the benign no-op (D5a step 3). Emitted BEFORE any `[adapters.recap_gateway]` config is read; the concrete proof a Swiss deployment never touches Recap config. Health record: `OK`, `reason=no_stations_bound`. |
| `recap_snow_reanalysis.starting` | INFO | Kwargs: `stations`, `start`, `end`, `variables` (the ceiling actually attempted this run). |
| `recap_snow_reanalysis.subscription_not_found` | INFO | Once per run, summarizing every `(hru, variable)` key classified `subscription_not_found` (permanent/structural — e.g. a basin subscribed to `swe` but not `snow_depth`). Excluded from WARNING entirely — this is expected, not alarming; the adapter's own `recap.snow_reanalysis_variable_unavailable` WARNING (below) is the per-fetch signal, this is the flow's once-per-run summary. Kwargs: `keys` (list of `"{hru}/{variable}"` strings). |
| `recap.snow_reanalysis_variable_unavailable` | WARNING | Adapter-level: one `(hru, variable)` gap contained inside `fetch_snow_reanalysis` (Gateway `source_data_missing`/`subscription_not_found`). Kwargs: `hru_name`, `variable`, `code`. Rows for OTHER variables in the same HRU are preserved. |
| `recap_snow_reanalysis.fetch_complete` / `.store_complete` | INFO | Row counts only — NOT used for health (Plan 146 D5: `rows_stored` reports `len(records)` even on a pure-duplicate re-fetch). |
| `recap_snow_reanalysis.complete` | INFO | Kwargs: `stations_targeted`, `rows_fetched`, `rows_stored`, `status` (the classified `PipelineHealthStatus.value`). |
| `pipeline.health_record_write_failed` | WARNING | Shared best-effort event (also used by `ingest_weather_history`) — a `pipeline_health_store` write failure never fails the ingest run itself. |

**Classification → health status** (WARNING-only vocabulary; no `DEGRADED` member exists, Plan 146 D5):
- `subscription_not_found` keys → excluded from WARNING entirely (structural/permanent).
- `source_data_missing` keys, or any attempted non-`subscription_not_found` key whose `fetch_covered_days` snapshot shows no advance → `WARNING` `reason=no_horizon_advance`, naming the stalled `(hru, variable)` keys.
- A dropped in-scope station (present in neither the adapter's `resolved` nor `skipped` maps, or present in `skipped`) → at least `WARNING` `reason=station_resolution_dropped`, naming the station and drop reason.
- Config/auth/unanticipated errors → raised, the flow fails loudly (not contained, not logged as a health record).
- Otherwise (every attempted non-`subscription_not_found` key advanced, no dropped stations) → `OK`.

Deliberate divergence from `ingest_weather_history` (which classifies `no_horizon_advance` as `CRITICAL`): 146 uses `WARNING` because JSNOW's ~7-day reanalysis lag makes a no-advance window far more often normal lag than a true outage.

### LINDAS rate-limit events (Plan 175, `adapters/lindas_rate_limiter.py`)

The shared limiter every LINDAS caller routes through emits distinguishable
events so the mini's logs separate "endpoint busy" (self-resolving — a 429)
from "endpoint broken" (needs attention — a 5xx or transport failure) from
"giving up" (exhaustion):

| Event | Level | Notes |
|---|---|---|
| `lindas.throttled` | WARNING | A 429 specifically is about to be retried — "endpoint busy", matching the plan's own definition ("429 seen, retrying"). Kwargs: `attempt`, `status` (always `429`), `delay_s` (the computed backoff, already clamped per D7). Expected to appear routinely near the LINDAS-caller cron boundaries — this alone is NOT an incident. |
| `lindas.retrying` | WARNING | A 5xx or a transport failure (not a 429) is about to be retried — "endpoint/network trouble", deliberately distinct from `lindas.throttled` so an operator can tell rate limiting apart from an actual endpoint fault. Kwargs: `attempt`, `status` (`None` for a transport failure), `delay_s`. |
| `lindas.exhausted` | WARNING | The call gave up: either the attempt cap or the wall-clock deadline was hit first (see `bound` kwarg: `"attempts"` or `"deadline"`). Kwargs: `attempts`, `last_status`, `bound`, and (deadline bound only) `elapsed_s`. This is what a caller (`BafuObservationAdapter`, `HydroScraperAdapter`) turns into its own error/outcome shape — see `observation.fetch_failed` below and `bafu_observation`'s `AdapterError`. |

`HydroScraperAdapter.fetch_observations_batch` (Plan 186 — one whole-graph
request, not one per station; `_whole_batch_failure` / `_extract_one` are the
two internal emitters, replacing the old per-station `_fetch_one`) reuses the
pre-existing `observation.fetch_failed` event name for every per-station
failure path — a rate-limit/HTTP/transport exhaustion is now WHOLE-BATCH (one
`fetch_failed` per eligible station, same `failure_cause`), while a malformed
binding or an absent/incomplete subject stays subject-local (D4) — each now
additionally carrying a `failure_cause` kwarg (`FetchOutcomeCause.value`; see
`docs/spec/types-and-protocols.md` § `FetchOutcomeCause`). The request itself
logs `observation.whole_graph_fetch_started` (DEBUG) /
`observation.whole_graph_fetch_completed` (INFO), replacing the old
per-station `observation.fetch_started`. `ingest_observations_flow`'s
best-effort `OBSERVATION_INGEST_FETCH` health-record write reuses the generic
`pipeline.health_record_write_failed` pattern (Plan 136 precedent) if the store
itself is unreachable — that write failure never fails the ingest run.

### BAFU forecast station skip / schema-drift events (Plan 160, evaluation-only route-C collector)

`BafuForecastAdapter.fetch_station_inventory` (`adapters/bafu_forecast.py`) validates each of the ~54 GeoJSON features **individually** (Plan 160 D3) — a single feature that fails schema validation (most commonly an icon value BAFU has not documented yet) is skipped and counted, not fatal to the whole inventory. This is the class fix behind the 2026-08-12 outage, where BAFU's undocumented `river_missing` icon aborted collection for all 54 stations on one bad value.

| Event | Level | Notes |
|---|---|---|
| `bafu_forecast.station_skipped` | WARNING | Adapter-level: one feature failed `_StationFeatureModel` validation (most commonly an unrecognised icon — see `parse_bafu_icon`, `types/bafu_forecast.py`) or its station key failed the path-traversal shape check. Kwargs: `station_key` (best-effort — `None` if the feature was too malformed to carry one) and `error` (the pydantic/AdapterError message, which names the offending value). The station is excluded from the returned inventory; every OTHER station is still attempted. |
| `bafu_forecast.inventory_fetch_completed` / `bafu_forecast.inventory_resolved` | INFO | Carries `skipped_count` alongside `station_count` — the per-run drift signal at a glance. |
| `bafu_forecast.complete` | INFO | Carries `stations_skipped` (from `BafuForecastCollectionResult`) alongside the existing fetch/dedup/failure counts. |

A payload where **no** feature validates (not just one) still raises `AdapterError` and aborts the run — the same partial-vs-total distinction Plan 154 drew for per-HRU NWP containment. `stations_skipped > 0` folds into the Flow 4 `BAFU_FORECAST_FRESHNESS` heartbeat's `WARNING` status (alongside the pre-existing `variants_failed` trigger) and appears in its `pipeline_health` `detail` dict — per the "resilience events that affect operator trust must be queryable" rule above, drift is a WARNING an operator can see in `/api/v1/health/detail`, not only in application logs.

```python
# CORRECT
log.info("forecast.run_completed", lead_time_hours=120, ensemble_size=21, duration_ms=3400)

# WRONG — free-text event name
log.info(f"Forecast completed for {station_id} in {duration}ms")
```

## Log levels

**ERROR** — Unrecoverable failure. Requires human attention.
- Adapter connection failure after all retries exhausted
- Database write failure
- Model artifact not found or corrupted
- Unhandled exception propagating to Prefect

**WARNING** — Degraded state. Operation continues.
- NWP cycle older than expected (fallback used)
- Station skipped due to missing data (flow continues with remaining stations)
- Observation QC suspect
- Ensemble size below `min_operational_ensemble_size` (alert logic skipped)

**INFO** — Key operational events.
- Flow/task started and completed (with `duration_ms`)
- Per-step timing (D6 instrumentation)
- Observation batch ingested (with `record_count`)
- Forecast stored
- Alert raised/resolved
- Health check results

**DEBUG** — Diagnostic detail. Off in production by default.
- Adapter HTTP request metadata (URL, status code, response size — NOT response body)
- SQL query timing
- Individual ensemble member processing
- Config values loaded

## Debugging workflows

### Scenario 1: "Flow 1 failed overnight — which station?"

Production (JSON logs):
```bash
docker logs sapphire-worker --since 6h | jq 'select(.log_level == "error")'
# Shows: flow_run_id, station_id, component, event, exception
```

Dev (console logs):
```bash
docker logs sapphire-worker --since 6h | grep ERROR
```

Cross-reference: Prefect UI shows flow run state and task-level failures. Match the `flow_run_id` from logs to the Prefect UI run page.

### Scenario 2: "Dashboard shows stale forecast for station X"

1. Look up the station's most recent forecast in the DB:
   ```sql
   SELECT flow_run_id FROM forecasts WHERE station_id = '...' ORDER BY issue_time DESC LIMIT 1;
   ```
2. Use the `flow_run_id` to find all worker logs from that run:
   ```bash
   docker logs sapphire-worker | jq 'select(.flow_run_id == "abc-123")'
   ```
3. Cross-service tracing: the `forecasts` table records `flow_run_id` (set during Flow 1 step 1.11), linking API-visible data back to the producing flow run.
4. Prefect UI: search by flow run ID to see task states, durations, and retries.

### Scenario 3: "Observation QC flags too aggressive for station X"

```bash
docker logs sapphire-worker | jq 'select(.station_id == "X" and .event | startswith("observation.qc"))'
```

This shows every QC decision for the station: `observation.qc_passed`, `observation.qc_failed`, `observation.qc_suspect` with their attached context (observed value, threshold, check name). Cross-reference with Prefect UI to see the containing flow run's overall state.

**Calculated-station derivation (Plan 015 step 2.5)** emits `ingest.derivation_complete` (counts of `derived` / `missing`) and, per skipped timestamp, `observation.derivation_skipped` (with `calculated_station_id`, `parameter`, `timestamp`, and a `reason` naming the missing / failed / ineligible component). A skipped derivation is surfaced *only* via this event plus the stored `qc_status = 'missing'` placeholder — there is no component-freshness monitor in v0 (Flow 4 deferred).

**Provisional-rating reconciliation (post-QC, #759)** emits `ingest.rating_reconciliation_station` per bound station (`station_id`, `window_days`, `state`, `failed_chunks`, `duration_s`) and one `ingest.rating_reconciliation_complete` per call (`stations`, `duration_s`). It is the step between `ingest.qc_complete` and `ingest.complete`; read these to see where a slow run spent its time. Runs with no bindings emit neither.

## Per-step timing instrumentation (D6)

Mandatory from v0 for every Flow 1 step (see `v0-scope.md` D6).

```python
import time
import structlog

log = structlog.get_logger(__name__)

# Inside a @task:
t0 = time.perf_counter()
result = do_work()
duration_ms = (time.perf_counter() - t0) * 1000
log.info("nwp.fetch_completed", duration_ms=round(duration_ms, 1), record_count=len(result))
```

- `duration_ms` is mandatory on all `*.completed` events.
- Use `time.perf_counter()`, not `time.time()`.
- Round to one decimal place.

## Prefect-specific settings

- Use `log_prints=False` on any `@task` or `@flow` used in high-fan-out `task.map()` patterns, and on all tasks in Flows 1 and 2.
- Production: `PREFECT_LOGGING_LEVEL=WARNING` — suppresses Prefect's internal chatter. Our structlog events provide the operational picture.
- Dev: `PREFECT_LOGGING_LEVEL=INFO`.
- Prefect UI remains useful for flow run state inspection. Operational diagnostics come from structlog.

## Audit log vs application log

Three distinct destinations:

| Destination | Medium | Retention | Purpose | Decision rule |
|---|---|---|---|---|
| Application log | structlog -> stdout -> Docker `json-file` | Ephemeral (50 MB x 5 files per container; plan 013: increase `max-file` for worker at >300 stations — see cicd.md line 125) | Debugging, performance, incident response | "What happened and why?" |
| Audit log **(v1)** | `audit_log` DB table (INSERT-only) | Permanent | Security and compliance | "Who did what?" |
| Pipeline health | `pipeline_health` DB table | 30 days | Flow 4 watchdog, `/api/v1/health/detail` | "Is the system healthy?" |

The append-only `audit_log` is active (Plan 147 Slice B). Plan 341 T1 records
operator creation, disable, identity-link and station-grant changes there with
the operator handle in detail. It never logs OIDC access-token bytes. Verified
human publication decisions and their user UUIDs are added by Plan 341 T2.

Plan 100 forecast-feed resilience events that affect operator trust (for example fallback-only/suppressed forecast-alert conditions, dark station forecasts, and stale NWP grids) must have a queryable `pipeline_health` record in addition to any structlog event. These are operational health facts, not `AlertSource.PIPELINE` rows.

Different destinations serve different audiences. The same underlying problem (e.g., corrupted model artifact) may appear as an ERROR in application logs (with traceback, for developers) and as a `pipeline_health` record (status check, for ops). This is not duplication — each destination records the event for its own purpose. What to avoid: logging the same event twice to the *same* destination.

## Security: what NOT to log

- **Never**: secrets, API keys, passwords, tokens (even partially)
- **Never**: raw request/response bodies from external APIs (may contain credentials in headers)
- **Never**: database connection strings
- **IP addresses**: audit_log only, for failed logins (per `security.md`). Not in application logs.
- **Observation values**: OK at DEBUG level (public government data). Not at INFO (too verbose).
- **Exception tracebacks**: Use structlog's `format_exc_info` processor (already configured). Do not add custom redaction logic in v0. (v1+) Add secret redaction processor.

## Configuration

Add to `config-reference.toml`:

```toml
[logging]
level = "INFO"      # Root log level. Per-module override: env var SAPPHIRE_LOG_{MODULE}=DEBUG
```

Per-module level overrides via environment variables (e.g., `SAPPHIRE_LOG_ADAPTERS_METEOSWISS=DEBUG`), not config file.

## Testing

`structlog.testing.capture_logs()` bypasses processors entirely — it captures the raw event dict before any processing. This means tests don't need `configure_*_logging()` at all for simple assertions:

```python
import structlog

def test_logs_error_on_missing_artifact():
    with structlog.testing.capture_logs() as cap:
        load_model("nonexistent")
    assert any(e["log_level"] == "error" and e["event"] == "model.loaded" for e in cap)
```

For tests that exercise the full logging pipeline (e.g., verifying processor behavior), use `configure_test_logging()` — shared processors, console renderer, DEBUG level, no Prefect processor.

Integration tests running inside Prefect (e.g., end-to-end pipeline tests) use `configure_prefect_logging()` — same as production.

Do NOT assert on log messages as behavioral contracts — logs are diagnostics. Exception: asserting that ERROR-level events are emitted for specific failure modes is acceptable.

### `capture_logs()`'s bypass has one gap: a logger cached before it runs (Plan 201)

The claim above — "`capture_logs()` bypasses processors entirely" — holds only for a
module-level `log = structlog.get_logger(__name__)` proxy that has **not yet been
bound**. `structlog._config.BoundLoggerLazyProxy.bind()` permanently monkeypatches
its own `.bind` the first time it runs while the GLOBAL `cache_logger_on_first_use`
flag reads `True` — and that patch is **per-proxy, not global state**: no later
`structlog.configure()` call, including the one `capture_logs()` performs
internally, can undo it. If some earlier test called `configure_cli_logging()` /
`configure_api_logging()` / `configure_prefect_logging()` (all of which set
`cache_logger_on_first_use=True`, matching production) and left that as the live
global config when a module's logger is bound for the first time, that logger is
cached against the **pre-capture** processor chain for the rest of the process —
`capture_logs()` in a much later test then silently observes `[]` instead of the
event. This is exactly the three-way interaction Plan 201 traced through 13
sequential-run-only failures: a CLI test's `main()` call left the flag `True`, an
unrelated test was first to bind the skill-service module logger while it was
still `True`, and a third test's `capture_logs()` assertion came up empty.

**The fix is process-wide, not per-test**: `tests/conftest.py` has an autouse
`_reset_structlog_config_before_each_test` fixture that calls
`configure_test_logging()` (`cache_logger_on_first_use=False`) before every test,
so no logger can ever be first-bound while a leaked `True` is live. Do not
"solve" a future recurrence by adding `configure_test_logging()` calls to
individual tests — the autouse fixture already runs before every test's setup;
the defect is in *which test first binds a given logger*, not in any one test's
own setup, and per-test patching cannot close that window.

**A reset only at setup is not sufficient by itself (fixer round, 2026-08-28).**
It closes the window *between* tests, but nothing stops a test's own body from
calling a production configurator mid-test and first-binding a logger before
that same test (or the very next one) reads it back with `capture_logs()` — the
cache activates on that bind, not at the next fixture setup. The fixture
therefore also intercepts every `structlog.configure()` call for the duration
of each test (via `monkeypatch.setattr(structlog, "configure", ...)`) and
forces `cache_logger_on_first_use=False` on it, regardless of what the caller
passed — including calls production code issues through
`configure_cli_logging()` / `configure_api_logging()` / `configure_prefect_logging()`.
`structlog.testing.capture_logs()` is unaffected: it holds its own
`from structlog import configure` binding captured at import time, a different
name pointing at the same function, and it never passes
`cache_logger_on_first_use` anyway. See
`tests/unit/test_structlog_cache_isolation.py` for the locking regression
(production configure → first bind → reconfigure → capture, proven to fail
against the setup-only version of the fixture).

### Private-verification bootstrap status

`tools/private_verification.py` starts with the existing system Python before project
installation. Like the bounded report receiver, its fixed stdio protocol is not an
application logger: only `PRIVATE_VERIFICATION_COMPLETE` or
`PRIVATE_VERIFICATION_FAILED` reaches the public Actions log. Subprocess diagnostics
and all workflow-command files are captured privately; exception text/tracebacks are
not public fallback diagnostics. The private report includes failed gate evidence.
No change to application structlog conventions is implied. Synthetic canary tests
cover capture and failure paths, not live provider/post-job visibility.


### Manual staging release output

The standalone release/receiver bootstraps emit fixed phase failure/success status
and an explicitly projected digest-only owner receipt. The release controller also
emits a closed phase/checkpoint/outcome vocabulary through its saved public descriptor,
with one fixed-byte write per marker. This is a stdio protocol, not an application
logger; no structlog context or exception rendering is added. Repeated validations
inside payload preparation stay silent. Marker writes suppress only `OSError`; an
asynchronous transfer alarm can still interrupt emission. The reporter is disabled
before its saved descriptor closes. Coarse PASS markers are not delivery evidence.
Full subprocess logs,
SARIF, SBOM, test/coverage reports and exception details remain in private 0700
work directories. Source/attempt validation failures cannot enter SSH diagnostics.
Receipt fields are fixed typed identifiers/hashes/counts, never arbitrary labels,
package inventories or server error text. See [the staging route](../deployment/actions-staging-release.md).


### Observation-history bounded failures

`observation_history.read_failed` uses closed causes `disabled`, `config_drift`, `row_cap`, `byte_cap`, `timeout`, `database_fault`. Configuration drift/database faults use ERROR; bounded unavailability uses WARNING. Diagnostics may include the bound, capped eligible row count, encoded byte count and at most one validated in-scope station ID for a station overflow. Never emit values, excluded/protected counts, raw SQL/errors, payloads or credentials. HTTP errors remain generic.

### Local Gateway preparation transport boundary

The exclusive `prepare_gateway` CLI uses structured JSON operator reports, not raw
HTTP diagnostics. During a Gateway request, `quiet_gateway_transport` temporarily
suppresses stdlib transport emission through `sys.maxsize`, including custom
levels above CRITICAL, restoring the exact prior threshold on normal/exception
exit. This is the practical integer threshold, not mathematical suppression of
arbitrarily large Python integer levels. This narrowly contains HTTPX and requests/urllib3 query-key URLs before
handlers run; it is not a global redaction framework or a client monkey-patch.
Failures expose a closed `GatewayFailure` reason only; no raw exception chain,
request params or response body enters state/output. Upload warnings are bounded
and key/URL-sanitized, including query-encoded key forms, percent-escape case
variants and case-insensitive HTTP(S) schemes before truncation. Every ordinary HTTPX transport/response-processing
exception is contained by the external boundary; process interrupts still propagate. No new Prefect or operational events are introduced.
Subscription failure diagnostics persist only the shared typed category before
read-back. Operator JSON separates current outcome from prior typed failure
history; successful reconciliation does not delete that history. No raw transport
error/body/key becomes a diagnostic field.

### Selected-weather issuance events

- `selected_weather.issuance_policy` (INFO): resolved `max_age_hours`,
  `max_cycle_age_hours`, and the active automatic IANA timezone (or null).
- `selected_weather.issuance_refused` (WARNING): `station_id`, immutable
  `issue_time`/`cycle_time`, `checked_at`, `age_hours`, `max_age_hours`, and typed
  `reason` (`weather_expired` or `issue_day_mismatch`). No provider response,
  credentials or evidence payload is logged. Flow errors retain the same reason.

These are execution diagnostics, not evidence of on-time publication, complete
provider coverage or hydrological forecast skill.
