---
status: READY   # Track B (B0-B4) READY since 2026-12-12. Track A: READY only for PRs A2a, A2b, A3, A8a, set by the orchestrator 2026-12-15 after the independent Track A review (final text commit 4dad7ec4a; D5 must be answered by the owner before A8a merges). Every other Track A task stays DRAFT: D2/D3/D4/D7 undecided, needs a re-check after A2b lands
created: 2026-12-12
plan: 805
title: Run the sub-daily model `cmal_global_subdaily_PT` as an evaluation-only shadow model on the Swiss gauges
scope: Issue forecasts four times a day (00/06/12/18Z) for the 35 Swiss gauges with the multi-resolution checkpoint, store them, and let the Plan 804 scoreboard score them against BAFU. Evaluation only: no alerts, no review or publication, no user-facing display, no flood use. Not fine-tuning (806), not a general sub-daily capability for every model, not a dashboard, not Nepal.
depends_on: [802, 804]   # 802 supplies the discharge history; 804 reads the forecasts
blocks: [806, 800 M6]
related: [800, 807, 156, 153]
open_decisions: [D4, D5]   # D1 decided 2026-12-12 (Route B first); D2 and D3 are resolved for Track B below and stay open for A; D4/D5 apply to A only. Route A is NOT READY-scoped: only Track B (B0-B4) is covered by READY.   # see "Decisions for the owner"
source: Plan 800 M5a/M5. Owner decision 2026-12-12 after the M3 result (accuracy bar met against BAFU on a dry window, flood part not decidable).
---

# Sub-daily shadow model (Plan 800 M5a + M5, evaluation only)

## Why, and the size warning up front

M3 ran the model offline and it beat BAFU on error (median per-gauge MAE ratio 0.83, 35 gauges, dry window).
The floods could not be judged (9 events). The only way to get more events is time: forecasts must be
issued live and accumulate through spring/summer 2027. This plan makes that happen.

**The audit (T1 below, done 2026-12-12) shows that running it inside SAP3 is a large change, not a
configuration.** The live forecast path is daily from end to end: the model adapter refuses two time
resolutions, input assembly only aggregates ICON to UTC-midnight days, the cycle assumes one issue per day,
and the Swiss observation record is only about 100 days long. Estimated size: 8 implementation tasks,
roughly 3-4 weeks of one implementer, two of them touching the central forecast-cycle flow.

**Two routes. D1 decided by the owner 2026-12-12: Route B now ("we go directly with B now, as anyway we'll onboard sub-daily models"); Route A follows as the general sub-daily onboarding and is not part of the first delivery of this plan.**

| | Route B: shadow runner outside SAP3 (stopgap) | Route A: inside SAP3 (the asked-for onboarding) |
|---|---|---|
| What | A scheduled script on the mini that reuses `scripts/m3_core.py`, `m3_extract_inputs.py`, `m3_run_model.py` to issue the four daily forecasts and write the Plan 804 long table to parquet | The model is a registered SAP3 model with an artifact, assignments, and a sub-daily cycle storing forecasts in the database |
| Size | About 1 week (B1-B3) | 3-4 weeks (A1-A8) |
| Forecasts accumulate from | About 1 week from go | About a month from go |
| Cost | Scripts live outside the tested product; reads the DB read-only, writes files; no SAP3 skill, API, or evidence; must be re-done as A if the model is promoted | Product change in the central flow; slower; but it is the real path to promotion and reuses cycle monitoring |
| Decision | **B now (owner 2026-12-12)**; A follows later as the general sub-daily onboarding and needs its own go and a re-review before it is READY-scoped. | |

Tracks B and A are independent; B does not block A. Sections below are tagged [A], [B] or [A+B].

## Decisions already taken

- Evaluation only (owner 2026-12-12). Flood use needs a re-run of the Plan 800 bar on a spring/summer 2027 window.
- ForecastInterface adherence is mandatory (AGENTS.md): an anticipated failure (short or gappy inputs) returns
  `ModelFailure`, never raises. The FI already expresses the two branches (Plan 800 M0 item 2): no FI issue is
  filed unless A2 finds a gap; no SAP3-side patching of the contract.
- Issue hours 00/06/12/18 UTC, 72 h horizon, 3-hourly steps (the ICON cycle cadence; Plan 800 M0 item 2).

## T1 Audit of non-daily code paths [A] (done 2026-12-12; findings are the contract for A)

Paths that block the multi-resolution, four-per-day model (file:line on `main` at 191d97c21):

| # | Where | Finding | Needed |
|---|---|---|---|
| 1 | `adapters/forecast_interface.py:777-787` (`_project_requirements`) | Refuses a requirement with future-known inputs in more than one `time_step` branch ("Plan 153"). The checkpoint has a 3-hourly and a daily branch, both future-forced (4 d daily, 72 h 3-hourly). | A2 |
| 2 | `adapters/forecast_interface.py:1912-1936` (`_assert_single_deliverable_dynamic_branch`) | Refuses more than one branch at predict/train time; delivery builds only one `dynamic={time_step: ...}` entry. Archived Plan 156 added both as fail-loud guards until multi-resolution delivery exists; this plan is that delivery. | A2 |
| 3 | `adapters/forecast_interface.py:1016` (`_input_grid`), `types/model.py:227`, `services/hindcast.py:505`, `services/run_group_forecast.py:196` | Inputs carry one `time_step` and one time grid per model call. | A2 |
| 4 | `models/aquacast/_shim.py:157, 354` | Precipitation unit translation refuses any non-daily step ("mm/day over a non-daily step", Plan 181). The checkpoint's precipitation and target are per 3-hour step. | A3 |
| 5 | `models/aquacast/_shim.py:938-992` + `configs/*.yaml` + entry point `pyproject.toml:224` | A model is a shim subclass plus a packaged yaml whose SHA-256 must match the artifact manifest. No sub-daily class or yaml exists. | A3 |
| 6 | `services/operational_inputs.py:204, 481, 498, 906` (and `:408`, `:807-819`) | NWP-to-model aggregation, past-gap fill and the 'complete bucket' check accept `time_step == 1 day` only, on UTC-midnight buckets; the 3-hourly native-step logic exists only for IFS-to-daily. | A4 |
| 7 | `services/training_data.py` (`aligned_lookback_bounds`, `resample_to_time_step`, `floor_to_time_step`) | Generic in `time_step`, so the 10-minute store can be binned to 3 h and to days; verify with tests, no change expected. | A4 test |
| 8 | `flows/run_forecast_cycle.py:1117-1124, 2567-2575`, `_fetch_nwp_task` (`:1596`) | The cycle takes one `cycle_time` and is cron-scheduled once a day; the run name is hourly (`forecast-%H`), so four runs per day are nameable. The NWP fetch and grid-staleness checks key on the cycle, not on the day. Whether the daily cycle can be run with a model filter four times a day without double-writing needs T-A5. | A5 |
| 9 | `flows/operational_weather_prepare.py:167, 196`, `flows/operational_weather_horizon.py:169`, `types/operational_weather*.py` (`require_midnight`), `adapters/recap_operational.py:313` | The Plan 261 selected-weather machinery (Nepal/gateway route) is daily and midnight-only. **Not used for this model**; Swiss ICON runs through the older `_fetch_nwp_task` path. Do not extend it. | none |
| 10 | `types/daily_output.py:54`, `types/daily_evaluation.py:40`, `services/daily_forecast_*`, `services/evaluation_forecasts.py`, `config/evaluation_forecasts.py` | The daily-evaluation/one-shot stack hard-codes daily and the literal `cmal_small`. **Out of scope**; the sub-daily model must not enter it. | none |
| 11 | `config/deployment.py:172-186` (`phase if time_step == 1 day else 0`) | Time-grid phase for non-daily steps is already zero: no change. | none |
| 12 | Observation store | The live record is 10-minute; most Swiss gauges start 2026-08-29 (Plan 804 T1c), about 103 days, **shorter than the 210-day daily lookback**. Plan 802 history exists only as parquet files on the mini. | A6 |
| 13 | `forecasts` / `forecast_values` (`db/metadata.py:1238, 1393`) | `time_step_seconds` is stored per forecast; the natural key includes `issued_at`, so four issues a day do not collide. One row per member per valid time; evidence blobs are the large cost (mini: 142 GB, excluded from dumps). | A7 |
| 14 | Alerts and API | `AlertEligibility.NO_EVENT_INFORMATION` already suppresses alerting for a model (`flows/run_forecast_cycle.py:1274-1330`, `types/ids.py:64`; the `cmal_small`/`cmal_pool_pt` precedent at `_shim.py:957`). A new forecast is `RAW`; `GET /api/v1/forecasts` has no status filter, so RAW rows may be served. | A8 |
| 15 | `scripts/m3_core.py`, `m3_extract_inputs.py`, `m3_run_model.py` | Working reference for: past leg from the freshest earlier ICON cycles (stitched, at most 12 h lead), 3-hour binning (bin start t holds t+1h..t+3h), CET-day daily binning, 50 statics, daily past from MeteoSwiss reanalysis plus hourly discharge, dense quantile pooling. Reuse by moving the pure parts into `src/` (A4), not by copying. | A4 |

## What SAP3 must deliver to the checkpoint (per gauge, per issue)

- 3-hourly branch: past 56 steps (168 h) of P and T2m and discharge; future 24 steps (72 h) of P and T2m (ICON
  hourly, 21 members, binned to 3 h). Discharge target in mm per 3-hour step, converted to m3/s with the area.
- Daily branch: past 210 CET days of P, T and discharge; future 4 days of P and T from the same ICON series.
- 50 static attributes (as in `m3_core.STATIC_FEATURES`; the Swiss statics already exist for `cmal_small`/`cmal_pool_pt`).
- Past weather is a stitched forecast (ICON has no analysis); lead-0 differences are known and accepted (M3).

## Policy for gaps (failure path) [A+B]

The model returns `ModelFailure` (never raises, never fills) for an issue when any required input is
missing: a missing 3-hourly past step in the 56, any missing day in the 210, a future step not delivered, an
NaN in a declared input, an unknown static. M3 showed one missing day in 210 drops the issue; **the same hard
rule is kept** (no interpolation) so the shadow forecasts stay comparable to M3. **Exception, Track B only:** the newest daily-past days that have no MeteoSwiss reanalysis yet (1 to 2 measured, never more than 3) come from the stitched ICON series and are flagged `icon_filled_days`; more than 3 is a `past_weather` failure. Rows with filled days are not strictly M3-comparable and are always reported split by that flag.
Each failure is stored as a failed attempt with a reason code (`past_discharge`, `past_weather`, `future_weather`,
`statics`, `late_icon_cycle`) and counted on the scoreboard (A8). A late or missing ICON cycle is a recorded
failure, not a silent skip (Plan 800 M5). `max_nan` is a SAP3 pre-predict gate only; shape/length shortfalls
are the model's responsibility.

## Gauges [A+B]

Start with the 35 gauges that had complete inputs in M3. The five lost in M3 (2024: no daily reanalysis rows in 2026;
2029, 2034, 2085, 2181: one or more missing truth days inside the 210-day daily past; names from the M3 extraction drop
log) stay in the roster and are expected to fail with a reason until their gaps fill. The roster file is produced by B0
for Track B (A1 for Track A). Gauges 2251, 2252, 2206, 2414 (LINDAS litres/s labelling) are not among the 40 and stay excluded.

## Tasks

Gates are tests-first (write the failing test, then code). "Review" = one independent reviewer of the diff.

### Track B (stopgap, outside SAP3; the only track covered by READY)

**Where it runs.** On the mini only (tailscale-only host), in the `sapphire-flow-aquacast` image through
`docker compose run` with both overlays, as the M3 extract did; one script, read-only DB session. The model code
and torch run in that image (CPU). The checkpoint (`best.pt` + `config.yaml`) is copied once onto the mini
(D3 for B: the owner or modeller confirms it is the file frozen in M3; SHA-256 of both recorded in this plan; the
original is never written to). Missed issues are never run late: an issue whose ICON cycle is older than 12 h when
the runner starts is recorded `missed`, so the scoreboard never mixes live and late issues.

**Live differences from the M3 replay (measured 2026-12-12 on the mini):** (1) MeteoSwiss daily reanalysis lags:
at 15:00 UTC on 12-12 the newest stored day is 12-10 (preliminary products RprelimD/TabsD, written about 06:17 UTC
each day; the final RhiresD is about 12 days behind). The model's daily past runs to the day before the issue, so
**the newest 1 to 3 days have no reanalysis live.** Decision (orchestrator, owner to overrule): those days are
taken from the same stitched ICON series the 3-hourly branch uses (daily CET-day sums and means) and the measured
discharge, flagged per row (`icon_filled_days`); not interpolated, not guessed. B0 replays M3 with the same
substitution to measure what it costs (replay on all M3 issues, 35 gauges, with 1, 2 and 3 substituted days, reported separately; the frozen Plan 800 bar is applied in full to each; if the grade falls below A, or the median ratio R rises by more than 0.10 against the M3 value 0.83, the owner decides before B2 starts; if M3 used final reanalysis products, the newest 12 days are also replayed with preliminary values, the only kind live has). (2) Past 3-hourly legs use only cycles already delivered
at the issue time (the M3 rule already did, with at most 12 h lead); the future leg needs the issuing cycle with all
21 members: **no fallback to an older cycle for the future leg** (reason `late_icon_cycle`, after waiting up to 45 min
past the usual delivery time, measured from `weather_forecasts` ingest timestamps in B2).

B0 (2026-12-12 status: **passed with a corrected gate**; the mini image reproduces the M3 table once observed discharge carries `available_at_us` and the series are tz-aware UTC, runner PR #786; mean |dq50| 1.1 m3/s at 2009, 0.11 at 2056; the first failure was a silent aquacast behaviour, see Plan 800 M3 correction) Environment and equality check, before anything else. On the mini, in the aquacast image, run `m3_run_model.py`
on three archived M3 bundles (gauge 2009 at issue 2026-11-13 12Z; one issue at a month seam, 2026-11-01 00Z or
2026-10-01 00Z; one issue at gauge 2056) and compare with the stored M3 output (path and SHA-256 recorded here):
**Gate (as corrected after the sampling-noise measurement: the pooled forecast uses random draws, 1e-5 cannot hold):** per gauge, mean |q50 − M3| at most 2 % of the gauge's mean flow and the 0 to 24 h MAE against observations within 2 % of M3's. This settles by measurement whether the image's aquacast revision
(one commit behind the clone used in M3, horizon semantics) matters; if it does not match, stop and escalate. Also
here: the checkpoint copy and hashes (D3), and the `icon_filled_days` replay above.
B1 Shadow runner `scripts/subdaily_shadow_run.py` (operator script, `uv run`/in the image, structlog); the M3 logic
moves into a shared module (not duplicated). For one issue time it builds inputs, runs the checkpoint and appends to a
parquet long table in the Plan 804 schema, plus a failure table (reason codes `past_discharge`, `past_weather`,
`future_weather`, `statics`, `late_icon_cycle`, `missed`), never an exception. Discharge for the past legs:
the Plan 802 hourly files up to their end, then hourly means of the stored 10-minute readings (same 5-of-6 rule as
Plan 802, observation stamps made end-of-interval), joined at the seam; the live newest readings lag 1 to 2 h so the
last 3 h bin before the issue must be complete or the issue fails (`past_discharge`). Completeness: strict for the 56
three-hour bins; the daily branch accepts a CET day with 23 of 24 hours (the month-seam gap of Plan 802: the hour
ending 00:00 on the 1st of some months is missing; same rule M3 used) and nothing less. The 802 files cover complete months; the current month's open bulk file (published hourly values about 1.5 h behind now, measured 2026-12-12) is downloaded once a day by a small job on the mini into a separate folder `~/bafu_hourly_live/` and never over the 802 files; the runner reads the 802 files, then that live file, then the stored 10-minute readings (order of precedence), **with no gap filling at all (owner decision 2026-12-12: this is the model's weakness and is kept)**: a hole in the 56 three-hour bins or in the daily past is a `past_discharge` failure. A stale file shows the same way. Measured expectation with the live file and no fill: about 87 % of gauge-issues run. The DB session sets `SET TRANSACTION READ ONLY` (the repo has
no dedicated read-only role; this is a session flag and is stated as the limit); the script writes only under one
output directory.
**Gate (tests first):** over the overlap of the Plan 802 files and the stored 10-minute readings (from 2026-08-29) the hourly means agree within 2 % (median) at every gauge, the Plan 802 value wins in the overlap, and the four l/s-labelled stations (2251, 2252, 2206, 2414) are excluded from the roster; replaying the B0 issues reproduces M3 (within the B0 bounds); `issued_at` is the nominal cycle time (00/06/12/18Z), every input is cut at that time not at run time (a leakage test feeds data stamped after it and expects no change), and 'older than 12 h' (the missed cutoff) is measured against the nominal cycle time; a missing day in the 210 gives
a failure row; a 23-of-24 day is accepted and a 22-of-24 day fails (month-seam test); the seam between 802 files
and 10-minute readings is covered by a test; a test shows every statement of the run is issued inside the read-only
transaction and that nothing is written outside the output directory.
**Overlap check result (2026-12-14, read-only, 40 gauges, 2026-08-29 to 2026-12-01):** the 2 % median gate is MET at 30 of 40 gauges (median of per-gauge median differences 0.4 %) and NOT met at 10 (2091, 2155, 2210, 2243, 2265, 2457, 2473, 2494, 2602, 2634; 2.2 % to 20.7 %). The differences are systematic and drift by month (for example gauge 2210: stored 10-minute readings are 0.78 of the Plan 802 value in September and 1.04 in December), so stored real-time readings differ from BAFU's hourly files at those gauges. Consequence: the runner's third layer (stored readings) can disagree with the first two at those gauges; it is only used where neither file covers the hour. Owner decision 2026-12-14: the stored 10-minute readings are raw; the hourly files have very likely passed first QC and may have been corrected, so the differences are expected. Policy: use the hourly data where available and the 10-minute readings only as the operational real-time input (the existing precedence); no change to the runner. The 2 % gate is therefore a documented, understood difference at 10 gauges, not a defect.
B2 Four-per-day schedule (host cron or a Prefect deployment on the existing worker; orchestrator decides at B2),
started 7 h after the nominal cycle (the ICON cycle is stored about 6 h 32 min after nominal today; owner decision 2026-12-12: the central cycle schedule is changed by `docs/plans/2026-12-12-forecast-cycle-schedule.md`, and this runner then moves to that plan's measured delivery time plus margin); every forecast table carries the caveat that a run is available about 7 h after its stamped time; Each issue writes a heartbeat row; a daily check
fails loudly (message to the owner's usual channel, sent from the orchestrator's laptop or a separate scheduled job, not from the runner's own cron) if the newest issue is more than 7 h old; the 95 % disk alarm goes to the same place (otherwise a dead schedule would pass the exit gate).
**Gate:** the ICON delivery delay is measured from `weather_forecasts` ingest timestamps and recorded here before the schedule is fixed; 8 issues over 48 h, each with a forecast row or a failure row with its reason; the withheld ICON cycle is injected by pointing one run at a copy of the inputs without it (no DB writes); heartbeat check green and
shown red when the schedule is stopped for one cycle (injected).
B3 Scoreboard hand-off. Output path `~/subdaily_shadow/` on the mini (about a few MB per day; no retention rule
because the files are the record; copy weekly to the laptop; alarm when the volume passes 95 % used). `extract` reads
the long table; the runner writes valid_time as interval END (start + 3 h), asserted in a test, as Plan 804 expects.
**Gate:** one scoreboard run on the first week prints rows for the model, BAFU and persistence with sample sizes, split by `icon_filled_days`, with failure counts by reason.
B4 Exit review: one independent reader recomputes one gauge-week by hand from raw files (as Plan 804 T6).
Reviews: B1 (inputs, units, read-only claim) and B2 (schedule, dead-man).

### Track A (inside SAP3) — not READY-scoped; needs its own go and a re-review

Owner go 2026-12-15: hold fine-tuning until sub-daily onboarding exists. Re-verified against `main` (1b29d26f8) on
2026-12-15. Rules: reuse existing flows/CLIs, no custom scripts, minimal, FI adherence (anticipated failure returns
`ModelFailure`), shadow-only. Fine-tuning is Plan 806: **no training-side types, hooks or `FINETUNE_STRATEGIES` here**;
806 adds them. The one rule 806 depends on: the complete-bucket helper (A4a) is the only bucketing code both paths use.

**Verified findings that shape the plan.**
1. **Two branches do not fit the requirement type.** `ModelDataRequirements.__post_init__` demands
   `supported_time_steps == {time_grid.grid.step}` (`types/model.py:350-354`). `_project_requirements`
   (`adapters/forecast_interface.py:777-980`) takes `lookback_steps` as a max over branches (3 h and daily steps mixed)
   and checks unit, aggregation and `max_nan` conflicts by variable name across branches (`:882-902`, `_declared_fi_units`
   `:1049`, `_record_conflict_checked` `:2192`), so the same name `precip` with a per-3 h and a per-day unit raises
   `ConfigurationError`, which `discover_models` re-raises for the whole registry (`model_registry.py:281-284`). Consumers assume one step:
   `track_assembly._single_time_step` (`:161`), `station_readiness.lookback_days_for` (`:356`, uses one step times
   lookback: 56 x 3 h = 7 days against a 210-day daily branch), `model_onboarding` (`:150`).
   **Decision:** project the PRIMARY branch (the 3 h one, the assignment's step) into `ModelDataRequirements` exactly as
   today (single step, single `time_grid`, lookback 56, horizon 24); keep each secondary branch as a separate frozen
   `BranchRequirement` (step, anchor/grid, lookbacks, horizon, variables, units, `max_nan`) on the adapter, with the
   conflict checks run per branch, never across. `lookback_days_for` takes the max with each secondary branch.
2. **Grid.** FI anchors are per branch (`:990`); `time_grid` stays the single primary grid, and `_validate_artifact_grid` (`:1034`)
   should pass (unverifiable without the checkpoint). If provenance needs the daily grid too, file this FI issue, do not patch: *"A model
with several `dynamic` branches declares one anchor per branch but consumers record one training
   grid per artifact; add a per-branch training-grid declaration (or state that the primary branch is the grid of record)."*
3. **Discovery route (read from the repo, mini private config unverified).** `config/overlays/mac-mini.toml` has no
   `aquacast_models`, so the mini uses the legacy route (all entry points, packaged yaml, `cls()`);
   `discover_models` then only logs and skips a model with an unsupported requirement (`:271-280`). Under the
   deployment-owned route (`config.aquacast_models`, `config_path` + `config_sha256`, Plan 2026-12-06) the same
   model raises `ConfigurationError` and darkens the registry (`:271-275`). So the entry point may ship before A2 merges only in the legacy
mode,
   and **no deployment config may list the model before A2 is merged**. A3 gates run under both modes.
4. **The daily cycle would run the model.** It runs every ACTIVE station assignment and every GROUP model with a group
   (`run_forecast_cycle.py:2877`, `:5088`) with the assignment's own step (`:5214`); the omitted-models block
   (`:3855-3880`, deployment route only) loops `fetch_groups_for_model` regardless of assignment status; a
   configured `daily_evaluation` forces its model into any `model_ids` run (`:2854`) and `prepare_daily_execution`
   needs it in `models` (`daily_forecast_execution.py:757-790`). Whether the mini sets `daily_evaluation`: not verifiable (no overlay
mentions it).
5. **Heartbeats.** A run without an explicit `cycle_time` writes `FORECAST_FRESHNESS`; the watchdog reads `limit=1`
   (`run_forecast_cycle.py:1187`, `ops/watchdog.py:55-64`), so a shadow run would overwrite the daily heartbeat. Runs
   with an explicit `cycle_time` write none (`:1187`); `FORECAST_STATION_DARK` is written only in the station loop (`:4540, 4847, 4927`).
6. **Failures are not stored today** (unavailable group members are only logged, `:5305-5314`); `resample_to_time_step` sums a
   partial bucket (`training_data.py:365-372`) and has no phase, so the M3 fixed UTC+1 day cannot come from it: leave it untouched, add a
helper (A4a).
7. **Readers of stored forecasts**: API list (no model filter), Forecast Lab (`is_primary` = first renderable by assignment priority,
   `forecast_lab/snapshot.py:339-350`), network overview (`api/network_overview.py:779-786`, every model of 168 h), pooled combination
   (enabled in the mini overlay). `fetch_latest_forecast(model_id=None)` has no other caller in `src`.
8. **Evidence is append-only** (`alembic/versions/0057_forecast_evidence.py:84-95`: UPDATE, DELETE, TRUNCATE raise):
   anything stored stays. Forecasts with no evidence are accepted (`store/forecast_store.py:287`).
9. **Output**: M3 ran 21 ICON members through the model one by one, pooled 99 dense quantiles per member (equal-weight mixture,
   `m3_run_model.py:283`, `m3_core.pool_member_quantiles`) and read five levels. SAP3 cannot store five: `ForecastEnsemble.from_quantiles`
   needs at least 7 levels spanning 0.05 to 0.95 (`types/ensemble.py:122-125`) and `min_operational_quantile_levels` is at least 7
   (`config/deployment.py:407-414`). This model stores the 7 levels {0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95} (the Forecast Lab set,
   `forecast_lab/snapshot.py:133`) read from the same pooled sample, so Track B's five levels are a subset with identical values and the two
   tracks stay comparable. Who splits the 21 member columns: the shim, per `ensemble_mode` (the adapter delivers member-suffixed future
   columns); not verified in the vendored aquacast.

**Gates for every PR:** failing test first; patch version bump; read the cycle (`touchpoint-maps.md:639`) and FI (`:249`)
maps. These pass **unchanged** unless named: `tests/unit/adapters/test_forecast_interface_adapter*.py`,
`tests/unit/types/test_model*.py`, the group-input tests, `tests/unit/models/test_aquacast_*.py`,
`tests/unit/services/{test_operational_inputs,test_training_data,test_run_group_forecast,test_model_registry,test_hindcast*}.py`,
`tests/unit/flows/{test_run_forecast_cycle*,test_train_models,test_import_model_artifact_flow}.py`,
`tests/unit/cli/test_register_deployments.py`.

#### Decisions (plain language)
- **D5 scope: DECIDED by the owner 2026-12-15: accept.** The staging host is a development deployment, nothing in production; the link has been shared but nobody is expected to use it now. No hiding is built; it must be built (display-boundary work) before any real user gets the host. Original text: owner decision, before A8a. Stored RAW shadow forecasts are visible in the staging API, Forecast Lab and the network
  overview unless hiding is built; your rule was no user display. **Plainly: with the seven recognised levels this model will be RENDERABLE
  in Forecast Lab (recognised-set rule, `snapshot.py:126-133`), as a 3-hour panel next to the daily models.** Hiding means touching every
  reader in finding 7 (large). *Recommend: accept visibility only if the staging host has no external users (yours to confirm), mark the
  model `shadow` in one place, and set its assignment priority lowest so it is never `is_primary`; build hiding before any user sees the
  host.*
- **D4 evidence: DECIDED yes by the owner 2026-12-16 (recommendation accepted); was: before A5.** Evidence cannot be removed once written (finding 8), so "leave on and measure" is irreversible.
  *Recommend: skip capture for this model by default* (a model attribute checked at `run_group_forecast.py:1281`, stores
  `incomplete_evidence("shadow_model")`, about 10 lines); the inputs stay reproducible from the archives. If capture is
  ever enabled, `capture_group_evidence` (`forecast_evidence.py:429-462`) must record the daily branch first.
- **D3 checkpoint: DECIDED yes by the owner 2026-12-16 (recommendation accepted); was: before A1.** Copy once under the staged-incoming folder, record both SHA-256, original untouched;
  owner or modeller confirms it is the M3 file. *Recommend yes* (Track B already does it; reuse its hashes).
- **D2 history: DECIDED yes by the owner 2026-12-16 (recommendation accepted); was: before A6.** Load the Plan 802 hourly history into the observation store. *Recommend yes*, with the A6 gates.
- **D7 switch-over: DECIDED yes by the owner 2026-12-16 (recommendation accepted); was: before A9.** One source per (gauge, issue) on the scoreboard: Track B until the switch date, Track A after;
  the overlap window (7 days) is only an A-versus-B comparison, never counted twice. *Recommend yes.*

#### Tasks (PR order)
**A2a Types and projection (PR 1, review yes, high risk, ~350 lines + 350 tests).** `adapters/forecast_interface.py`
(`_project_requirements`, `_iter_dynamic_specs`, conflict checks per branch, remove the two refusals at construction only), `types/model.py`
(new `BranchRequirement`; `ModelDataRequirements` unchanged), consumers in finding 1. **Primary branch rule: the finest future-forced step**
(`_future_forced_time_steps` sorts ascending, `:672-680`; take the first), every other branch is secondary. **Assignment refusal:**
`group_model_assignment.py:69` checks only `time_step > 0` and `plan_group_assignment` (`:57-70`) gets only the stored model row, so the caller
(the assign CLI or flow) passes `discover_models()[model_id].data_requirements.supported_time_steps` (the station-level precedent is
`station_readiness.py:597`); for a model with secondary branches, an assignment whose step is not the primary step is refused (a 24 h assignment for this model must fail), with a test; single-branch models are untouched. Gate: a two-branch fake
constructs; primary requirements equal what a single-branch model with the same primary declares; a unit conflict inside one branch still
raises, across branches does not; `lookback_days_for` covers the daily branch; the delivery guard (`:1911`) stays until A2b. **As merged (PR 813):** secondary branches exist only for a model with several future-forced
branches; a past-only branch next to ONE future-forced branch stays folded into the primary lookback as before, so A2b must read `req.dynamic`
directly for delivery; `BranchRequirement.declared_units` drops unmapped units unrecorded, so **A2b/A4 gate: onboarding compatibility
(`model_onboarding.py` ~227-284) must cover `secondary_branches` (unit and feature checks), with a test**. Must NOT
change: single-branch projection, the `supported_time_steps`/`time_grid` invariant.
**A2b Delivery (PR 2, review yes, high risk, ~450 lines + 450 tests).** Adapter `predict`/`predict_batch` deliver every
declared branch (`dynamic={step: ...}`, `:1940-2000`); `secondary_dynamic: tuple[BranchFrames, ...] = ()` on
`StationModelInputs`/`GroupModelInputs` only; sites: `_select_group_members` (`run_group_forecast.py:396-416`) filters
secondary frames, `for_station` (`types/model.py:114`), `_stack_station_frames`, constructors (`types/model.py:264`,
`run_group_forecast.py:653`, `hindcast.py:528`, `model_onboarding.py:561`: default empty). `train` still refuses a
multi-branch model (806). Gate: a two-branch fake gets both branches complete at `predict` and `predict_batch`; a short
secondary branch returns `ModelFailure`; a station-filtered group keeps secondary rows aligned; all single-branch tests
unchanged except the Plan-156 tests (`test_forecast_interface_adapter.py:320-400`, `..._inputs.py:526`), rewritten.
FI conformance check against `interface/protocol.py`, `input/requirement.py`, `interface/result.py`.
**A8a Shadow exclusion (PR 3, review yes, ~150 lines + 200 tests; before A1).** `config/deployment.py` `shadow_model_ids`; ONE seam in
`_select_cycle_models` (`:2849`): drop shadow ids from `models` unless explicitly selected; subtract them from the omitted-models set
(`:3855`); a run whose selection is all-shadow skips `daily_evaluation` preparation instead of requiring the daily model (`:2854`). Gate:
the default cycle with the model listed and an ACTIVE assignment never loads it and records no error (deployment and legacy routes);
`model_ids=[shadow]` runs only it; with the field empty the cycle is byte-identical; a run that is given an explicit `cycle_time` writes none of `FORECAST_FRESHNESS`,
`FORECAST_STATION_DARK`, the `NWP_DELIVERY` staleness record (`_check_nwp_grid_staleness`, `:1326-1373`, measured against `clock()`, the real time of the run, so a shadow run
late after the nominal issue could read stale and write the daily deployment's `NWP_DELIVERY` record; A8a passes `daily_heartbeat_store=None` for an all-shadow run, merged in #815), `FLOW_RUN_HEALTH` (enum only, no writer found; the test pins that), a `_pooled` or combined forecast; fetch-outcome
`NWP_DELIVERY` records inside `_fetch_nwp_task` (`:1717-1935`) are real events and stay. Every other use of an explicit `cycle_time` is
audited and listed in the PR (`:233, 2566, 2573, 2663, 3440, 3493, 4182, 4246, 4355, 5390, 5538`). The same assertions for an all-shadow run
without an explicit `cycle_time` (the cron case) are an A5 gate, because the entry derivation that makes them true is built in A5.
**A2b review notes that A3/A4 must honour (from PR 816 review, 2026-12-15):** (a) the assemblers must give the secondary branch schema-complete frames or omit the `BranchFrames`; (b) one station missing a daily row makes the model return `ModelFailure` for the whole batch (`max_nan` counts only rows present), so A4 adds a per-member coverage check for the secondary branch, or the owner accepts that blast radius; (c) `ensemble_fanout.py:155-230` fans members out over the primary `future_dynamic` only, so the secondary (daily) future leg is shared by all 21 members: A3 confirms that is intended and where the 21 members are split; (d) the real shim must read every `station.dynamic` step (`_shim.py:415-434`) incl. the daily unit translation (`:139-160`); (e) onboarding does not yet check secondary aggregations or feature availability at the secondary resolution. **FI issue draft (owner files it; not blocking):** "ForecastInterface validates only the primary grid: `ModelInputs.grid` is a single `TimeGrid` and `input/bundle.py:117-123` checks only `grid.step`, so a two-time-step model's secondary branch cannot be grid-validated by FI. SAP3 validates it itself with the unexported `forecast_interface.common.temporal.validate_on_grid`. Request: export that helper or validate every branch against its declared anchor."
**A3 Shim and import (PR 4, review yes, ~200 lines + yaml + 250 tests).** `CmalGlobalSubdailyPT` beside `CmalSmall` (`_shim.py:950`),
`alert_eligibility = NO_EVENT_INFORMATION`, entry point `pyproject.toml:224`, packaged yaml. Units per step (mm per 3 h = m3/s x 10.8 /
area_km2) in `_translate_declared_unit` (:139), the data path (:339), `_discharge_scale` (:317), `_translate_target_unit` (:133) and
`_variable_output_outbound` (:511), which are keyed on mm/day with no time step. Output: the shim splits the 21 member columns per
`ensemble_mode`, runs the members, pools equal-weight and returns the 7 levels of finding 9 as quantile rows (7 x 24 per gauge-issue); if
the vendored model cannot do that, the loop lives in the shim, not the adapter. Gate: round-trips at 3 h and 24 h; the daily-only refusal
tests (`test_aquacast_shim_translation.py:825, 835`) pass; a 5-level output is refused; the artifact imports into a test DB through
`import_model_artifact_flow` under the legacy AND the deployment-owned discovery route (yaml hash equals the manifest; if larger than the
flow's size limit, change the limit here, not in the flow). Local venv lacks aquacast: use the CI shard.
**A4a Pure helpers (PR 5, review yes, ~500 lines + goldens).** In `services/` (next to `resample_to_time_step`, which is
unchanged): `complete_bucket_resample(frame, step, *, phase, rule)` (sum needs every native slot; mean the stated
minimum; else the bucket is absent), the end-stamp to start-stamp conversion in one place, ICON hourly to 3 h bins,
stitched past leg, CET day (+1 h phase), moved from `scripts/m3_*.py`. Gate: goldens equal the M3 bundles for 3 issues at 2
gauges (values); a 3 h bin with one missing hour and a SUM partial day are absent.
**A4b Assembly and failure mapping (PR 6, review yes, ~500 lines + tests).** Secondary-branch builder used only for
two-branch models in `services/operational_inputs.py`; mixed discharge cadence: hourly means first (5-of-6), 3 h bins need
3 of 3 hours, CET days 23 of 24; failures raised as `GroupMemberInputReason` (past discharge `MISSING_REQUIRED_TARGET`,
weather `INPUTS_UNAVAILABLE`/`INSUFFICIENT_FUTURE`, statics `MISSING_DECLARED_STATIC`, wrong or late cycle `WEATHER_EXPIRED`), never a
silent skip
(`operational_inputs.py:1590-1640` returns `None` today for a gap). Gate: each rule gives its reason; leakage test (data stamped after issue
changes nothing); daily tests unchanged.
**A5 Deployment, stamp, failure record (PR 7, review yes, ~350 lines + 300 tests).** `register_deployments.py:163`: a second deployment,
`model_ids=[subdaily]`, own pool, concurrency 1, cron 6 to 12 h after nominal. **Two times, separated:** the stored `issued_at` is the
nominal issue `floor(scheduled_start_time, 6 h) - 6 h` (run-name source `:2561-2575`; a retry keeps it); the NWP "now" given to the fetch is
`floor(scheduled_start_time, 6 h)` (07:30 gives 06:00, whose 210-minute age guard skips the 06Z slot and resolves the 00Z cycle = the issue;
handing the fetch the nominal time itself would make 00Z "too_recent" and fall back to 18Z, `meteoswiss_nwp.py:635, 724`). Only
`_fetch_nwp_task`'s `cycle_time` (`:4297`) takes the second value, in shadow-only runs; nothing else is added. Both are derived at flow
entry from `scheduled_start_time` when the selection is all-shadow, and the nominal issue is assigned to the flow's own `cycle_time`, so the
explicit-`cycle_time` heartbeat carve-out (`:1142, 1187`) holds although a cron deployment cannot pass a computed parameter. The resolved
cycle must equal the issue, else `WEATHER_EXPIRED` (no fallback to an older cycle). The walk-back sets `fallback_used = (step > 0)`
(`meteoswiss_nwp.py:657`), true on every shadow run, so in an all-shadow run "resolved cycle == issue" must map to `NwpCycleSource.PRIMARY`
(`run_forecast_cycle.py:4415-4420`), not FALLBACK, with a test (else every shadow forecast is mislabelled in `forecasts.nwp_cycle_source`). One `pipeline_health` record per run, new
`PipelineCheckType.SHADOW_ISSUE` (text column, no DB check), status OK or WARNING, detail = reasons by gauge; a missed run is caught by the
A9 dead-man. **Concurrency:** the adapter's scratch sweep deletes every other child directory (`meteoswiss_nwp.py:740-754`) and assumes one
fetch at a time, so the shadow cron is offset from the daily cron by more than the daily run's measured maximum duration (value written
here), with a test over both cron strings in `register_deployments.py`; the DB insert of a cycle both runs fetch is safe
(`on_conflict_do_nothing`, `weather_forecast_store.py:46`). A rerun of an issue hour does not replace the stored row:
`forecast_store.py:269-283` hands it to `_resolve_retry` (`:891`), which resumes the stored forecast or refuses (the Plan 327 table was not
read in full), so the first stored forecast stands even if inputs changed. Gate: fake clock, four issues a day; a rerun does not duplicate;
daily deployment not blocked; an all-shadow cron run (no explicit `cycle_time`) writes none of `FORECAST_FRESHNESS`, `FORECAST_STATION_DARK`,
the `NWP_DELIVERY` staleness record, `_pooled` or combined forecasts; **pre-activation equivalence: through the SAP3 path in a scratch DB, forecasts for the B0 issues at 2 gauges
equal the Track B/M3 output within the B0 bounds**; the assignment is created INACTIVE and activated by hand only after that gate, with
priority lowest (never `is_primary`; test it in Forecast Lab).
**A1 Roster (ops, after A8a and A3).** Record hashes; import with the existing flow; 35-gauge group and 3 h group assignment
via the existing onboarding flows (name them; if none fits, stop and say so). Check that assignment creation
(`services/group_model_assignment.py`) accepts the model.
**A6 Discharge history (ops, after D2).** No CLI turns the 802 parquet into the per-station CSV the loader reads
(`cli/load_station_observations.py:766-781`: one station, time and value columns, m3/s, source MEASURED). One-time conversion by an
AGENTS-style heredoc, shown in the PR and not kept as a script; output hashes recorded. Gates: dry run per gauge; loaded
values equal the files in m3/s; stamps line up with the first live day (end-of-interval); load only before each gauge's first live row
(unique key
`db/metadata.py:690-697`, with a conflict test); rows flagged `QC_SUSPECT`/`QC_FAILED` are excluded from model input
(`MODEL_INPUT_QC_STATUSES = QC_PASSED, QC_UNCHECKED`, `input_quality.py:46`), so a flagged flood peak becomes a `past_discharge` failure:
count them per gauge and
stop for the owner if more than 0.5 % of rows are flagged; 2251, 2252, 2206, 2414 excluded.
**A9 Scoreboard and dead-man (PR 8, review yes, ~250 lines + tests).** `services/scoreboard/shadow.py` reads Track B's
parquet and failure table; add a reader for stored forecasts plus `SHADOW_ISSUE` failures and the D7 source rule; a watchdog
check for the age of the newest `SHADOW_ISSUE` record (pattern of `probe_forecast_freshness`). Gate: no gauge-issue counted twice; stopped
schedule shows red.
**Switch-over.** After A5 and A6 and 7 days of both tracks issuing, A-versus-B comparison on identical issues; then switch the scoreboard
source (D7), stop Track B and its dead-man the same day.
**A7 Measure (after switch-over starts).** One day of rows (35 x 4 x 24 x 7 = 23,520 quantile rows; member rows would be 70,560, 99 dense
levels about 332,000) and the growth per year written here; check `extract sap3` returns issue, valid time, quantiles, `model_artifact_id`.
Readers to test with the model present: the API list, Forecast Lab (not `is_primary`; renderable), the network overview
(`api/network_overview.py:779-786`), `compute_skills` and the `pooled` combination flows ignore or handle a 3 h model (the last two not
verified).

#### Implementation order and gates
1. A2a, then A2b; A8a in parallel; D5 answered before A8a merges. 2. A3 (both discovery modes). 3. A4a, A4b.
4. A5 PR with its equivalence gate; A1 import (assignment INACTIVE); D3, D4 answered before. 5. D2, then A6.
6. Activate by hand: one manual issue, inspect the row, the failure record and Forecast Lab. 7. A9 + switch-over; A7; then the exit gate
   below.
8. No PR merges with a daily-path test edited (other than the named Plan-156 tests); full suite after the last PR.

```json
{
  "B": {"B0": [], "B1": ["B0"], "B2": ["B1"], "B3": ["B1", "B2"], "B4": ["B3"]},
  "A": {"A2a": [], "A2b": ["A2a"], "A8a": [], "A3": ["A2b"], "A1": ["A3", "A8a"], "A6": [],
        "A4a": [], "A4b": ["A2b", "A4a"], "A5": ["A3", "A4b", "A8a"], "A9": ["A5"], "A7": ["A9", "A1", "A6"]},
  "after": {"exit": ["A7"], "806": ["exit"]}
}
```

Exit gate (A): below. Exit gate (B): see the end of this section.

## Exit gate (Track A)

On the mini, with the model issuing live: at least one stored forecast per issue hour (00/06/12/18Z) for every
gauge that has complete inputs, for 7 consecutive days, **a forecast row, not a green cycle**; the Plan 804
scoreboard prints one row for the model against BAFU and persistence on those issues, with sample sizes; the
failure path is exercised by a real or injected gap (a deleted day of discharge and a withheld ICON cycle),
showing a failure with its reason and no forecast, never an exception; the shadow-only tests (A8) pass in CI.

## Risks and open decisions (plain language, with recommendation)

- **D1 (decided 2026-12-12): Route B now**, Route A later as the general sub-daily onboarding.
- **D2 The 210-day daily window cannot be filled from the live record until about March 2027.** **Track B: resolved**, the runner reads the Plan 802 files and the stored 10-minute readings, no import. **Track A (open):** we can load the open BAFU hourly history into the observation store for the 35 gauges, a one-time import of historical measured values, or wait. *Recommend: load it, labelled as imported history, with the unit and stamp convention checked at the first gauge (end-of-interval, m3/s).*
- **D3 Where the checkpoint lives.** M3 used a Dropbox copy. **Track B: resolved**, copy once to a fixed folder on the mini (B0). *Track A recommend: copy once onto the mini under the
  staged-incoming folder, record SHA-256 in this plan, and keep the original untouched; no image or git
  storage (file size and no need).* The owner or modeller confirms the file is the one frozen in M3.
- **D4 (evidence) and D5 (scope drift)** apply to Track A only; restated with recommendations and timing under Track A, Decisions.
- **Late ICON cycles.** An issue may be impossible when its cycle is late; counted as failures and printed with
  the scoreboard so the model is not flattered by only scoring easy issues.
- **Seen-basin and pooling caveats from M3 carry over** (observed past discharge as an input; the past weather is
  stitched). The scoreboard labels them; no claim beyond "evaluation, dry-season window".
- **Floods remain undecidable until spring/summer 2027**; nothing here changes how the bar is applied.
- **The mini is a staging host** without separate backups: scoreboard outputs must stay reproducible from the
  archives, and the forecast table is not the record.

## Exit gate for Track B (the READY scope)

On the mini, for 7 consecutive days: for every gauge with complete inputs a forecast row per issue hour (00/06/12/18Z) in the parquet table (**at least 80 % of 35 gauges x 28 issues** produce a forecast), and every other issue a failure row with its reason (a green cron is not evidence); the Plan 804 scoreboard prints one row for the model against BAFU and persistence with sample sizes (7 days is only about 28 issues per gauge: **no number is read as a result before the sample reaches at least 3 months or 10 independent events**; the 7 days only prove the pipeline); the failure path is shown by an injected gap and a withheld ICON cycle; the heartbeat check is green. The A8 shadow-only tests are not part of B's gate; B is shadow by construction (files only).

## Delivery [A+B]

One PR per task (A2-A5 are the high-risk ones), patch version bump with each code commit as AGENTS.md requires (script-only PRs too; tags come from main automatically, never by hand or on a branch), one independent review per the list
above, full test suite after the last code change. Docs updated with each (`docs/touchpoint-maps.md`, the
model interface note, `docs/standards/orchestration.md` for the new deployment). No deployment to a
production environment exists; staging (the mini) deployment is by the orchestrator.
