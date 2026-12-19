---
status: DRAFT   # the orchestrator sets READY after one independent review; the planning agent never does
created: 2026-12-19
plan: 810
title: Daily models tolerate observation gaps — keep the grid regular with explicit nulls, let each model decide, label the forecast
scope: Daily per-station forecast path only. A hole in the runoff observations must no longer silence the whole station. Observation values are NEVER filled, interpolated or carried forward; missing days stay missing and each model refuses or forecasts at reduced quality on its own terms. Training, hindcast and skill stay strict and unchanged.
depends_on: []
blocks: []
related: [228, 239, 261, 805]
open_decisions: [D1, D2, D3]
risk: medium   # touches input assembly of every daily forecast; no-gap output must stay byte-identical (tested)
source: Owner 2026-12-19: "we do not fill any runoff or water level observation gaps. what we need is models that tolerate observation gaps so we can still produce a forecast, even at reduced quality because of missing inputs. we need a pragmatic solution." Trigger: station 2433 (Allaman), no discharge 2026-12-14 01:40 to 12-16 08:20 UTC.
---

# Daily models tolerate observation gaps (Plan 810)

## Why

`assemble_station_operational_inputs` raises on any missing daily bucket inside the 7-day window (`validate_time_step_cadence`), logs `operational_inputs.cadence_mismatch_skip` and returns `None`; the cycle logs `station_skipped_no_nwp` and the station gets NO forecast from ANY model, although persistence needs one day and climatology none. The skip is silent for health (not a failure, info log only). Fix: keep the grid regular by marking missing days as nulls (a value that is not there stays not there), and let each model decide.

## Facts (code at origin/main; numbers measured on the mini 2026-12-19, read-only SELECTs)

- **Only an interior hole skips the station.** `operational_inputs.py:927-939` (cadence check on resampled past_targets) -> `return None`; `run_forecast_cycle.py:3337` continues silently. A hole at the TAIL does not trip it (the frame is just shorter): `nwp_regression` returns ModelFailure `insufficient lag history` (`nwp_regression.py:420-432`), `linear_regression_daily` raises (`linear_regression_daily.py:44-49`), `nwp_rainfall_runoff` and persistence still run. So 2433 forecast normally until observations resumed on 12-16, then lost every model until the hole left the window.
- The same strict check is in `hindcast.py:270` (skips one step) and `track_assembly.py:320` (INCOMPLETE_AT_CYCLE, candidate-aware sources only, `run_forecast_cycle.py:1974`). `assemble_station_training_data` deliberately does not validate cadence (`touchpoint-maps.md:1065`). The group path calls the same station assembler (`run_group_forecast.py:138`) and drops a skipped station from its group.
- Assignments on the mini (operational stations): nwp_regression 10 (145), nwp_rainfall_runoff 20 (145), linear_regression_daily 30 (145), persistence_fallback 90 (179), climatology_fallback 100 (179); PRIMARY chain = first success in priority order.
- Per model, past discharge needed and what it does with a missing day: nwp_regression 7 lags, `max_nan=0` (`nwp_regression.py:204`), no NaN check of its own on lags (`_initial_lags` :499); nwp_rainfall_runoff declares lookback 1 / `max_nan=0` only so training gets its target, **predict never reads it** (`_n_lags=0`, :586); linear_regression_daily 7 lags, no NaN check (a null lag would flow into the matrix product); persistence 1 value, takes `past_targets[param][-1]` with **no staleness bound** and a spread that ignores how old the value is (`persistence_fallback.py:88-95`); climatology reads no observations (`climatology_fallback.py:140`).
- `max_nan` is a SAP3 pre-`predict` gate: `forecast_interface.py:1167-1180` raises `ModelOutputError`; the cycle catches any predict exception per assignment as `PREDICT_FAILED` (`run_station_forecast.py:531-543`), never a station failure. The gate counts nulls over the WHOLE delivered `past_targets` frame (7 rows in the superset frame), not the model's own declared lookback (`forecast_interface.py:1022-1033`).
- Quality vocabulary that exists: `InputQualityFlag(category, level)` with `OBSERVATION` / `FORCING` categories and `FULL/PARTIAL/DEGRADED` levels, folded into the forecast's `input_quality` (`run_station_forecast.py:465-476`, `:606-619`); the forecasts API filters it (`degraded_only`, `forecast_store.py:469`). Plan 239 T1b already labels gaps in past FORCING by where they sit (`assess_past_forcing_gaps`, `input_quality.py`; last `forcing_recent_steps=2` buckets = DEGRADED, older = PARTIAL) and never refuses. Observation gaps have no such label (only staleness hours).
- Cycle health: `stations_failed` counts only assembly exceptions and "all models failed"; an input-quality flag never touches it (`run_forecast_cycle.py:1281-1293`). Evidence capture is already try/except -> `incomplete_evidence` (`forecast_evidence.py:254`), never blocks a forecast. Skill scores come from hindcast rows (`skill/service.py`), not operational forecasts.
- **Measured, 172 operational stations with discharge in the last 30 days, 5160 station-windows (7 complete days before each of 30 issue days):** 4928 (95.5%) have no missing day; 6 stations had any missing day (2356 and 2327 mostly dark, 2488 five days, 2433/2251/2602 one day each). Of the 232 windows with a gap: 13 interior holes (the silent-skip case), 41 tail-only (1-6 days stale), 15 all 7 missing. Stale last value by days: 1: 10, 2: 7, 3: 7, 4: 6, 5: 6, 6: 5 windows.
- **Measured, persistence error vs age** (daily means, 2026-09-19..12-18, operational stations, flow above 0.5 m3/s; median / 90th percentile of |Q(t+k)/Q(t) - 1|): 1 d 0.08 / 0.49, 2 d 0.13 / 0.69, 3 d 0.16 / 0.79, 4 d 0.19 / 0.98, 7 d 0.24 / 1.54. The model's own spread is 5% per step (15% at step 3).
- Partial days: a day counts today however few readings it has. 2433 on 12-14 had 11 readings (2 hours), 12-17 had 1 (2 hours), 12-16 had 83 (15 hours). Across 5103 station-days only 19 (5 stations) had under 12 hours covered.

## Decisions

- **N1 (decided):** nothing is ever filled, interpolated or carried forward. A missing bucket is a null row on the regular daily grid. A test asserts the non-null values equal the daily aggregates of the stored observations and the null count equals the missing days.
- **N2 (decided): strict where it is evidence, tolerant where it is operation.** `validate_time_step_cadence` stays unchanged and strict for hindcast, track assembly and the group path. The operational station assembler gets an explicit policy (enum, default REFUSE = today); only the daily station call in `run_forecast_cycle.py:3307` passes KEEP_NULL. Skill/hindcast cannot change.
- **N3 (decided):** reindex to `expected_past_buckets(issue_time, step, lookback)` after resampling (same UTC-calendar grid, so a gapless frame is byte-identical); an empty frame stays empty (models refuse as today, climatology still runs). The cadence check then runs unchanged as a backstop.
- **N4 (decided): each model decides.** Lag models (nwp_regression and subclasses, linear_regression_daily) refuse when any of their own 7 lags is null, no replacement. nwp_rainfall_runoff is the gap-tolerant NWP model: it declares `max_nan=1` on its unread target and the gate counts only the last `lookback` rows of a past target (the model's own window). Persistence uses the newest non-null value if it is at most `PERSISTENCE_MAX_STALE_STEPS = 3` days old, widens its spread by the age (`spread = |v| * pct * (step + 1 + stale)`), else refuses. Climatology unchanged. Constant 3: the median error at 3 days (0.16) matches the 15% spread the model already states at step 3, beyond that the stated spread is too narrow and climatology is the more honest answer. Cost: 17 of 5160 windows (0.3%) fall back to climatology that today get an unbounded stale persistence value. Anticipated failure: FI models return `ModelFailure`; native models (persistence, linear) raise `InsufficientObservationsError`, caught per assignment (existing contract, they are not FI models).
- **N5 (decided): label, do not invent.** `past_forcing_flags` gets a `category` argument (default FORCING, so nothing changes) and `_run_single_model` calls it on `past_targets` with `InputQualityCategory.OBSERVATION`, per model on the model's own `target_parameters` and lookback, same `forcing_recent_steps` rule (newest 2 days missing = DEGRADED, older = PARTIAL). A gap never counts as a station failure.
- **D1 (owner, recommended yes): a day with far too few readings counts as missing.** Rule: fewer than 50% of the station's own median daily reading count in the window (cadence-agnostic: Nepal daily-reading stations are untouched). Today a day with 1-2 readings is averaged as a full day (2433 on 12-14 and 12-17). Not a fill: it refuses to call two readings a daily mean. Drop T4 if declined.
- **D2 (owner, recommended yes): accept that lag models refuse on any missing lag.** The reduced-quality NWP answer during a gap is nwp_rainfall_runoff (weather only, no discharge memory), then persistence (at most 3 days old), then climatology. Alternative (a lag-tolerant retrained variant) is a new model, not pragmatic.
- **D3 (owner, recommended yes): persistence bound of 3 days with widened spread** (alternatives 2 or 5 days; at 5 days the median error is 0.22 against a stated 25%).

## Tasks

- **T1 Assembler policy and reindex.** `PastTargetGaps` enum {REFUSE, KEEP_NULL}; `reindex_to_expected_buckets` (pure, in `services/training_data.py`, left join onto the expected grid, timestamp dtype preserved); parameter on `assemble_station_operational_inputs`; the single station call passes KEEP_NULL. Red-first tests (fake stores, `test_operational_inputs.py`): the 2433 shape (interior 2-day hole), tail-only, newest-only, 4 trailing, empty; assembler returns inputs with null rows (never `None`); gapless frame identical to today; group call still returns `None` on a hole; hindcast test unchanged. Mutation: drop the reindex -> interior-hole test goes red; flip default -> gapless identity test or group test goes red.
- **T2 Models.** persistence (bound + widened spread + trailing-null age), `linear_regression_daily` and `nwp_regression._initial_lags` null check (ModelFailure for FI, `InsufficientObservationsError` for native), nwp_rainfall_runoff `max_nan=1`, adapter gate sliced to the declared lookback for the `past_targets` frame only (`forecast_interface.py:1022`, past_dynamic untouched). Check the FI contract text (`docs/model_interface.md`, `input_requirement.md`) for `max_nan` against `lookback` BEFORE changing the declaration; if it does not allow it, file the FI issue instead. Tests: one outcome table over the five models x scenarios of T1 (the table below is the spec); mutations: bound 3 -> 4 goes red, remove the lag null check -> NaN forecast test goes red, remove the gate slice -> rainfall-runoff-with-null-target test goes red.
- **T3 Label.** `category` argument + call in `_run_single_model`; tests: DEGRADED when the newest 2 days are missing, PARTIAL for older, nothing for a model whose own lookback window is complete, `stations_failed` unchanged, evidence status still COMPLETE with a null row, forecast visible under `degraded_only`.
- **T4 (D1) Thin-day rule.** In the operational assembler before resampling; tests incl. a daily-reading station (1 reading/day) and 2433's 12-14/12-17 readings.
- **T5 End-to-end + docs + version.** Forecast-cycle test (assignment -> assembly -> models -> store) with the 2433 shape: station gets nwp_rainfall_runoff (DEGRADED/PARTIAL), not skipped. Update `docs/touchpoint-maps.md` (forecast-cycle map: the no-imputation bullet gains "null rows on the grid are not imputation"; the `validate_time_step_cadence` bullet at :1065 names the new operational policy), `docs/conventions.md` input-quality section if present, `docs/architecture-context.md` model rows (persistence bound). Patch version bump (`uv run bump-my-version bump patch`) folded into the code commit.
- **T6 Staging check after the owner merges and the orchestrator deploys to the mini:** read-only one-off in the deployed image assembles 2433 at issue 2026-12-17 06Z and 2488 at 2026-12-01 06Z, prints each model's outcome and the flags; record in this plan. Numbers measured above are re-run for the 30 days after deploy.

Outcome table (spec for T2 tests; `ok*` = forecast with flag):

| Scenario (7-day window) | nwp_regression | nwp_rainfall_runoff | linear_regression_daily | persistence | climatology |
|---|---|---|---|---|---|
| no gap | ok | ok | ok | ok | ok |
| interior 2-day hole, newest day present | refuse | ok* PARTIAL/none | refuse | ok, age 0 | ok |
| newest day missing | refuse | ok* DEGRADED | refuse | ok*, age 1 | ok |
| newest 3 missing | refuse | ok* DEGRADED | refuse | ok*, age 3 | ok |
| newest 4 missing | refuse | ok* DEGRADED | refuse | refuse | ok |
| window empty | refuse | refuse (no column) | refuse | refuse | ok |

## Risks and out of scope

- Persistence loses 17 of 5160 windows (4-6 days stale) to climatology; stations with `nwp_regression` previously refused on short frames anyway, so lag-model behaviour only changes from "silent skip" to "refuse alone".
- The adapter gate slice and the `nwp_rainfall_runoff` declaration touch the FI boundary: FI check first (T2), one independent review with FI and numerics focus.
- Out of scope: the 7 stations whose last discharge is years old (2130, 2068, 2239, 2462, 2613, 2269, 2486) and the 4 with no discharge at all (2116, 2392, 2615, 2623); group models (cmal_small keeps today's strict behaviour); track assembly; training positional lags across historical holes; water-level targets (same path, no separate work); sub-daily (Plan 805 A10f has its own bound).
- Size: about 150 lines of code and 300 of tests, one PR, three focused commits at most. Estimate one implementer session plus one review round.

## Gate

ruff, pyright ratchet, the full unit suite (assembler is shared by station and group paths, adapter by every FI model), the T5 forecast-cycle test, mutation checks above recorded in the PR, one independent review (numerics + FI contract), owner merges, deploy to the mini only after the merge, T6 recorded.

```json
{
  "tasks": ["T1", "T2", "T3", "T4", "T5", "T6"],
  "dependencies": {"T1": [], "T2": ["T1"], "T3": ["T1"], "T4": ["T1"], "T5": ["T2", "T3"], "T6": ["T5"]},
  "phases": [
    { "id": "phase-1", "tasks": ["T1"] },
    { "id": "phase-2", "tasks": ["T2", "T3", "T4"], "parallel": true, "depends_on": ["phase-1"] },
    { "id": "phase-3", "tasks": ["T5"], "depends_on": ["phase-2"] },
    { "id": "phase-4", "tasks": ["T6"], "depends_on": ["phase-3"] }
  ]
}
```
